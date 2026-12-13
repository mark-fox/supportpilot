import logging
import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.agent.classification import ClassificationResult
from app.agent.drafting import DraftResponseResult
from app.agent.escalation import EscalationDecisionResult
from app.agent.evidence import EvidenceAssessmentResult
from app.agent.graph import support_workflow
from app.agent.severity import SeverityResult
from app.agent.timing import NodeExecutionError
from app.models import (
    AgentRun,
    AgentRunStatus,
    AgentStep,
    AgentStepStatus,
    AgentStepType,
)

logger = logging.getLogger(__name__)


class AgentRunNotExecutableError(Exception):
    """Raised when an agent run cannot be executed."""


async def persist_failed_run(
    session: AsyncSession,
    agent_run_id: uuid.UUID,
    run_started_at: datetime,
    error: NodeExecutionError,
) -> AgentRun:
    """Persist a failed run and its available execution trace."""

    await session.rollback()

    statement = (
        select(AgentRun)
        .options(
            selectinload(AgentRun.steps),
            selectinload(AgentRun.reviews),
        )
        .where(AgentRun.id == agent_run_id)
    )

    result = await session.execute(statement)
    agent_run = result.scalar_one()

    failed_steps = []

    for sequence_number, (node_name, timing) in enumerate(
        error.completed_timings.items(),
        start=1,
    ):
        failed_steps.append(
            AgentStep(
                agent_run=agent_run,
                sequence_number=sequence_number,
                step_type=AgentStepType(node_name),
                status=AgentStepStatus.COMPLETED,
                started_at=timing["started_at"],
                completed_at=timing["completed_at"],
            ),
        )

    failed_steps.append(
        AgentStep(
            agent_run=agent_run,
            sequence_number=len(failed_steps) + 1,
            step_type=AgentStepType(error.node_name),
            status=AgentStepStatus.FAILED,
            error_message=str(error),
            started_at=error.started_at,
            completed_at=error.completed_at,
        ),
    )

    agent_run.status = AgentRunStatus.FAILED
    agent_run.started_at = run_started_at
    agent_run.completed_at = error.completed_at
    agent_run.error_message = str(error)

    session.add_all(failed_steps)
    await session.commit()

    refreshed_result = await session.execute(statement)

    return refreshed_result.scalar_one()


async def execute_agent_run(
    session: AsyncSession,
    agent_run_id: uuid.UUID,
) -> AgentRun | None:
    """Execute and persist the conditional support-agent workflow."""

    statement = (
        select(AgentRun)
        .options(
            selectinload(AgentRun.ticket),
            selectinload(AgentRun.steps),
        )
        .where(AgentRun.id == agent_run_id)
    )

    result = await session.execute(statement)
    agent_run = result.scalar_one_or_none()

    if agent_run is None:
        return None

    if agent_run.status != AgentRunStatus.PENDING:
        raise AgentRunNotExecutableError(
            f"Agent run with status '{agent_run.status}' cannot be executed.",
        )

    run_started_at = datetime.now(UTC)

    agent_run.status = AgentRunStatus.RUNNING
    agent_run.started_at = run_started_at

    try:
        graph_result = await support_workflow.ainvoke(
            {
                "agent_run_id": agent_run.id,
                "ticket": agent_run.ticket,
                "session": session,
                "classification": None,
                "severity": None,
                "knowledge_articles": [],
                "customer_orders": [],
                "evidence_assessment": None,
                "response_draft": None,
                "escalation_decision": None,
                "completed_nodes": [],
                "node_timings": {},
            },
        )

    except NodeExecutionError as exc:
        logger.exception(
            "Agent run %s failed at node %s",
            agent_run_id,
            exc.node_name,
        )

        return await persist_failed_run(
            session=session,
            agent_run_id=agent_run_id,
            run_started_at=run_started_at,
            error=exc,
        )

    node_timings = graph_result["node_timings"]

    classification_data = graph_result["classification"]
    severity_data = graph_result["severity"]

    if classification_data is None or severity_data is None:
        raise RuntimeError(
            "LangGraph did not produce classification and severity results.",
        )

    classification = ClassificationResult.model_validate(
        classification_data,
    )
    severity = SeverityResult.model_validate(severity_data)

    classification_step = AgentStep(
        agent_run=agent_run,
        sequence_number=1,
        step_type=AgentStepType.CLASSIFICATION,
        status=AgentStepStatus.COMPLETED,
        input_data={
            "subject": agent_run.ticket.subject,
            "description": agent_run.ticket.description,
        },
        output_data=classification.model_dump(mode="json"),
        evidence=[],
        confidence=classification.confidence,
        started_at=node_timings["classification"]["started_at"],
        completed_at=node_timings["classification"]["completed_at"],
    )

    severity_step = AgentStep(
        agent_run=agent_run,
        sequence_number=2,
        step_type=AgentStepType.SEVERITY_ASSESSMENT,
        status=AgentStepStatus.COMPLETED,
        input_data={
            "ticket_priority": agent_run.ticket.priority.value,
            "issue_type": classification.issue_type.value,
        },
        output_data=severity.model_dump(mode="json"),
        evidence=[],
        confidence=severity.confidence,
        started_at=node_timings["severity_assessment"]["started_at"],
        completed_at=node_timings["severity_assessment"]["completed_at"],
    )

    knowledge_query = agent_run.ticket.subject
    knowledge_articles = graph_result["knowledge_articles"]

    knowledge_evidence = [
        {
            "article_id": str(article.id),
            "title": article.title,
            "category": article.category.value,
            "content": article.content,
        }
        for article in knowledge_articles
    ]

    knowledge_step = AgentStep(
        agent_run=agent_run,
        sequence_number=3,
        step_type=AgentStepType.KNOWLEDGE_SEARCH,
        status=AgentStepStatus.COMPLETED,
        input_data={
            "query": knowledge_query,
            "active_articles_only": True,
            "result_limit": 3,
        },
        output_data={
            "result_count": len(knowledge_articles),
            "article_titles": [article.title for article in knowledge_articles],
        },
        evidence=knowledge_evidence,
        confidence=1.0 if knowledge_articles else 0.0,
        started_at=node_timings["knowledge_search"]["started_at"],
        completed_at=node_timings["knowledge_search"]["completed_at"],
    )

    customer_orders = graph_result["customer_orders"]

    order_evidence = [
        {
            "order_id": str(order.id),
            "order_number": order.order_number,
            "status": order.status.value,
            "total_cents": order.total_cents,
            "tracking_number": order.tracking_number,
            "created_at": order.created_at.isoformat(),
        }
        for order in customer_orders
    ]

    order_lookup_step = AgentStep(
        agent_run=agent_run,
        sequence_number=4,
        step_type=AgentStepType.ORDER_LOOKUP,
        status=AgentStepStatus.COMPLETED,
        input_data={
            "customer_id": str(agent_run.ticket.customer_id),
            "order_number": None,
            "result_limit": 5,
        },
        output_data={
            "result_count": len(customer_orders),
            "order_numbers": [order.order_number for order in customer_orders],
        },
        evidence=order_evidence,
        confidence=1.0 if customer_orders else 0.0,
        started_at=node_timings["order_lookup"]["started_at"],
        completed_at=node_timings["order_lookup"]["completed_at"],
    )

    evidence_assessment_data = graph_result["evidence_assessment"]

    if evidence_assessment_data is None:
        raise RuntimeError(
            "LangGraph did not produce an evidence assessment result.",
        )

    evidence_assessment = EvidenceAssessmentResult.model_validate(
        evidence_assessment_data,
    )

    evidence_assessment_step = AgentStep(
        agent_run=agent_run,
        sequence_number=5,
        step_type=AgentStepType.EVIDENCE_ASSESSMENT,
        status=AgentStepStatus.COMPLETED,
        input_data={
            "issue_type": classification.issue_type.value,
            "knowledge_result_count": len(knowledge_articles),
            "order_result_count": len(customer_orders),
        },
        output_data=evidence_assessment.model_dump(mode="json"),
        evidence=[
            {
                "source": "knowledge_search",
                "result_count": len(knowledge_articles),
            },
            {
                "source": "order_lookup",
                "result_count": len(customer_orders),
            },
        ],
        confidence=evidence_assessment.confidence,
        started_at=node_timings["evidence_assessment"]["started_at"],
        completed_at=node_timings["evidence_assessment"]["completed_at"],
    )

    response_draft_data = graph_result["response_draft"]

    response_draft: DraftResponseResult | None = None

    steps = [
        classification_step,
        severity_step,
        knowledge_step,
        order_lookup_step,
        evidence_assessment_step,
    ]

    if response_draft_data is not None:
        response_draft = DraftResponseResult.model_validate(
            response_draft_data,
        )

        response_draft_step = AgentStep(
            agent_run=agent_run,
            sequence_number=len(steps) + 1,
            step_type=AgentStepType.RESPONSE_DRAFT,
            status=AgentStepStatus.COMPLETED,
            input_data={
                "issue_type": classification.issue_type.value,
                "evidence_is_sufficient": evidence_assessment.is_sufficient,
                "knowledge_article_ids": [str(article.id) for article in knowledge_articles],
                "order_ids": [str(order.id) for order in customer_orders],
            },
            output_data=response_draft.model_dump(mode="json"),
            evidence=[
                {
                    "source": "knowledge_article",
                    "id": str(article.id),
                    "title": article.title,
                }
                for article in knowledge_articles
            ]
            + [
                {
                    "source": "customer_order",
                    "id": str(order.id),
                    "order_number": order.order_number,
                }
                for order in customer_orders
            ],
            confidence=0.9 if response_draft.was_drafted else 0.0,
            started_at=node_timings["response_draft"]["started_at"],
            completed_at=node_timings["response_draft"]["completed_at"],
        )

        steps.append(response_draft_step)

    elif evidence_assessment.is_sufficient:
        raise RuntimeError(
            "LangGraph did not produce a required response drafting result.",
        )

    response_was_drafted = response_draft.was_drafted if response_draft is not None else False

    escalation_decision_data = graph_result["escalation_decision"]

    if escalation_decision_data is None:
        raise RuntimeError(
            "LangGraph did not produce an escalation decision.",
        )

    escalation_decision = EscalationDecisionResult.model_validate(
        escalation_decision_data,
    )

    escalation_step = AgentStep(
        agent_run=agent_run,
        sequence_number=len(steps) + 1,
        step_type=AgentStepType.ESCALATION_DECISION,
        status=AgentStepStatus.COMPLETED,
        input_data={
            "severity": severity.severity.value,
            "evidence_is_sufficient": evidence_assessment.is_sufficient,
            "response_was_drafted": response_was_drafted,
        },
        output_data=escalation_decision.model_dump(mode="json"),
        evidence=[],
        confidence=escalation_decision.confidence,
        started_at=node_timings["escalation_decision"]["started_at"],
        completed_at=node_timings["escalation_decision"]["completed_at"],
    )

    agent_run.drafted_response = (
        response_draft.drafted_response if response_draft is not None else None
    )
    agent_run.recommendation = escalation_decision.recommendation
    agent_run.confidence = escalation_decision.confidence
    agent_run.status = AgentRunStatus.COMPLETED
    agent_run.completed_at = datetime.now(UTC)

    steps.append(escalation_step)

    session.add_all(steps)
    await session.commit()

    refreshed_statement = (
        select(AgentRun)
        .options(
            selectinload(AgentRun.steps),
            selectinload(AgentRun.reviews),
        )
        .where(AgentRun.id == agent_run_id)
    )

    refreshed_result = await session.execute(refreshed_statement)

    return refreshed_result.scalar_one()
