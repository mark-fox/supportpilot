import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.timing import NodeExecutionError
from app.models import (
    AgentRecommendation,
    AgentRun,
    AgentRunStatus,
    AgentStepStatus,
    AgentStepType,
    KnowledgeArticle,
    KnowledgeCategory,
    Order,
    OrderStatus,
    Ticket,
    TicketPriority,
    TicketStatus,
)
from app.services.agent_workflow import (
    AgentRunNotExecutableError,
    execute_agent_run,
)


def create_agent_run() -> AgentRun:
    """Create an in-memory pending run with its ticket."""

    ticket = Ticket(
        id=uuid.uuid4(),
        customer_id=uuid.uuid4(),
        subject="Duplicate charge on my order",
        description="My card was charged twice.",
        status=TicketStatus.OPEN,
        priority=TicketPriority.HIGH,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )

    agent_run = AgentRun(
        id=uuid.uuid4(),
        ticket_id=ticket.id,
        ticket=ticket,
        status=AgentRunStatus.PENDING,
        created_at=datetime.now(UTC),
    )
    agent_run.steps = []

    return agent_run


def create_knowledge_article() -> KnowledgeArticle:
    """Create an approved article for workflow tests."""

    return KnowledgeArticle(
        id=uuid.uuid4(),
        title="Pending and duplicate card charges",
        category=KnowledgeCategory.BILLING,
        content=(
            "Pending duplicate authorizations normally disappear within "
            "three to five business days."
        ),
        is_active=True,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )


def create_order(customer_id: uuid.UUID) -> Order:
    """Create an order for workflow tests."""

    return Order(
        id=uuid.uuid4(),
        customer_id=customer_id,
        order_number="SP-10482",
        status=OrderStatus.PROCESSING,
        total_cents=12999,
        tracking_number=None,
        created_at=datetime.now(UTC),
    )


def create_graph_result(
    agent_run: AgentRun,
    knowledge_articles: list[KnowledgeArticle],
    customer_orders: list[Order],
    evidence_assessment: dict,
    response_draft: dict | None,
    escalation_decision: dict,
) -> dict:
    """Create the LangGraph output used by workflow service tests."""

    completed_nodes = [
        "classification",
        "severity_assessment",
        "knowledge_search",
        "order_lookup",
        "evidence_assessment",
    ]

    if response_draft is not None:
        completed_nodes.append("response_draft")

    completed_nodes.append("escalation_decision")

    base_time = datetime(2026, 1, 1, tzinfo=UTC)

    node_timings = {
        node_name: {
            "started_at": base_time + timedelta(seconds=index * 2),
            "completed_at": base_time + timedelta(seconds=index * 2 + 1),
        }
        for index, node_name in enumerate(completed_nodes)
    }

    return {
        "agent_run_id": agent_run.id,
        "ticket": agent_run.ticket,
        "classification": {
            "issue_type": "billing",
            "confidence": 0.9,
            "rationale": "Matched support keywords: charge, charged.",
        },
        "severity": {
            "severity": "high",
            "confidence": 0.9,
            "rationale": "The ticket is explicitly marked high priority.",
        },
        "knowledge_articles": knowledge_articles,
        "customer_orders": customer_orders,
        "evidence_assessment": evidence_assessment,
        "response_draft": response_draft,
        "escalation_decision": escalation_decision,
        "completed_nodes": completed_nodes,
        "node_timings": node_timings,
    }


@pytest.mark.asyncio
async def test_execute_agent_run_completes_seven_step_workflow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent_run = create_agent_run()
    article = create_knowledge_article()
    order = create_order(agent_run.ticket.customer_id)

    initial_result = MagicMock()
    initial_result.scalar_one_or_none.return_value = agent_run

    session = AsyncMock(spec=AsyncSession)
    refreshed_result = MagicMock()

    def return_refreshed_run() -> AgentRun:
        added_steps = session.add_all.call_args.args[0]
        agent_run.steps = list(added_steps)
        return agent_run

    refreshed_result.scalar_one.side_effect = return_refreshed_run

    session.execute.side_effect = [
        initial_result,
        refreshed_result,
    ]

    evidence_assessment = {
        "is_sufficient": True,
        "confidence": 0.95,
        "missing_evidence": [],
        "rationale": (
            "The workflow found a supported classification, "
            "approved policy, and customer-specific order context."
        ),
    }

    response_draft = {
        "drafted_response": (
            f"Thank you for contacting us about order {order.order_number}. {article.content}"
        ),
        "was_drafted": True,
        "rationale": (
            "The response was drafted using approved knowledge and customer-specific order context."
        ),
    }

    escalation_decision = {
        "recommendation": "human_review",
        "confidence": 0.95,
        "rationale": ("Sufficient evidence and a grounded draft support human review."),
    }

    graph_mock = AsyncMock(
        return_value=create_graph_result(
            agent_run,
            [article],
            [order],
            evidence_assessment,
            response_draft,
            escalation_decision,
        ),
    )

    monkeypatch.setattr(
        "app.services.agent_workflow.support_workflow.ainvoke",
        graph_mock,
    )

    result = await execute_agent_run(
        session=session,
        agent_run_id=agent_run.id,
    )

    assert result is agent_run
    assert len(agent_run.steps) == 7

    expected_timings = graph_mock.return_value["node_timings"]

    for step in agent_run.steps:
        timing = expected_timings[step.step_type.value]

        assert step.started_at == timing["started_at"]
        assert step.completed_at == timing["completed_at"]

    classification_step = agent_run.steps[0]
    severity_step = agent_run.steps[1]
    knowledge_step = agent_run.steps[2]
    order_lookup_step = agent_run.steps[3]
    evidence_assessment_step = agent_run.steps[4]
    response_draft_step = agent_run.steps[5]
    escalation_step = agent_run.steps[6]

    assert classification_step.step_type == AgentStepType.CLASSIFICATION
    assert classification_step.output_data["issue_type"] == "billing"

    assert severity_step.step_type == AgentStepType.SEVERITY_ASSESSMENT
    assert severity_step.output_data["severity"] == "high"

    assert knowledge_step.step_type == AgentStepType.KNOWLEDGE_SEARCH
    assert knowledge_step.output_data["result_count"] == 1

    assert order_lookup_step.step_type == AgentStepType.ORDER_LOOKUP
    assert order_lookup_step.output_data["result_count"] == 1
    assert order_lookup_step.output_data["order_numbers"] == ["SP-10482"]

    assert evidence_assessment_step.step_type == AgentStepType.EVIDENCE_ASSESSMENT
    assert evidence_assessment_step.output_data == evidence_assessment
    assert evidence_assessment_step.confidence == 0.95

    assert response_draft_step.step_type == AgentStepType.RESPONSE_DRAFT
    assert response_draft_step.output_data == response_draft
    assert response_draft_step.confidence == 0.9

    assert escalation_step.sequence_number == 7
    assert escalation_step.step_type == AgentStepType.ESCALATION_DECISION
    assert escalation_step.output_data == escalation_decision
    assert escalation_step.confidence == 0.95

    assert agent_run.status == AgentRunStatus.COMPLETED
    assert agent_run.completed_at is not None
    assert agent_run.recommendation == AgentRecommendation.HUMAN_REVIEW
    assert agent_run.confidence == 0.95
    assert agent_run.drafted_response == response_draft["drafted_response"]

    graph_mock.assert_awaited_once_with(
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

    session.add_all.assert_called_once()
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_execute_agent_run_escalates_when_context_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent_run = create_agent_run()

    initial_result = MagicMock()
    initial_result.scalar_one_or_none.return_value = agent_run

    session = AsyncMock(spec=AsyncSession)
    refreshed_result = MagicMock()

    def return_refreshed_run() -> AgentRun:
        added_steps = session.add_all.call_args.args[0]
        agent_run.steps = list(added_steps)
        return agent_run

    refreshed_result.scalar_one.side_effect = return_refreshed_run

    session.execute.side_effect = [
        initial_result,
        refreshed_result,
    ]

    evidence_assessment = {
        "is_sufficient": False,
        "confidence": 0.9,
        "missing_evidence": [
            "approved knowledge article",
            "customer order context",
        ],
        "rationale": (
            "The workflow is missing required evidence: "
            "approved knowledge article, customer order context."
        ),
    }

    escalation_decision = {
        "recommendation": "escalate",
        "confidence": 0.95,
        "rationale": ("Insufficient grounded evidence requires escalation."),
    }

    graph_mock = AsyncMock(
        return_value=create_graph_result(
            agent_run,
            [],
            [],
            evidence_assessment,
            None,
            escalation_decision,
        ),
    )

    monkeypatch.setattr(
        "app.services.agent_workflow.support_workflow.ainvoke",
        graph_mock,
    )

    result = await execute_agent_run(
        session=session,
        agent_run_id=agent_run.id,
    )

    assert result is agent_run
    assert len(result.steps) == 6

    assert [step.step_type for step in result.steps] == [
        AgentStepType.CLASSIFICATION,
        AgentStepType.SEVERITY_ASSESSMENT,
        AgentStepType.KNOWLEDGE_SEARCH,
        AgentStepType.ORDER_LOOKUP,
        AgentStepType.EVIDENCE_ASSESSMENT,
        AgentStepType.ESCALATION_DECISION,
    ]

    assert [step.sequence_number for step in result.steps] == [
        1,
        2,
        3,
        4,
        5,
        6,
    ]

    expected_timings = graph_mock.return_value["node_timings"]

    for step in result.steps:
        timing = expected_timings[step.step_type.value]

        assert step.status == AgentStepStatus.COMPLETED
        assert step.started_at == timing["started_at"]
        assert step.completed_at == timing["completed_at"]

    order_lookup_step = result.steps[3]
    evidence_assessment_step = result.steps[4]
    escalation_step = result.steps[5]

    assert order_lookup_step.output_data["result_count"] == 0

    assert evidence_assessment_step.output_data == evidence_assessment
    assert evidence_assessment_step.confidence == 0.9

    assert escalation_step.sequence_number == 6
    assert escalation_step.input_data["response_was_drafted"] is False
    assert escalation_step.output_data == escalation_decision
    assert escalation_step.confidence == 0.95

    assert result.status == AgentRunStatus.COMPLETED
    assert result.recommendation == AgentRecommendation.ESCALATE
    assert result.confidence == 0.95
    assert result.drafted_response is None
    assert result.completed_at is not None

    graph_mock.assert_awaited_once_with(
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

    session.add_all.assert_called_once()
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_execute_agent_run_rejects_non_pending_run() -> None:
    agent_run = create_agent_run()
    agent_run.status = AgentRunStatus.RUNNING

    result = MagicMock()
    result.scalar_one_or_none.return_value = agent_run

    session = AsyncMock(spec=AsyncSession)
    session.execute.return_value = result

    with pytest.raises(AgentRunNotExecutableError):
        await execute_agent_run(
            session=session,
            agent_run_id=agent_run.id,
        )

    session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_execute_agent_run_returns_none_when_missing() -> None:
    result = MagicMock()
    result.scalar_one_or_none.return_value = None

    session = AsyncMock(spec=AsyncSession)
    session.execute.return_value = result

    agent_run = await execute_agent_run(
        session=session,
        agent_run_id=uuid.uuid4(),
    )

    assert agent_run is None
    session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_execute_agent_run_persists_failed_node(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent_run = create_agent_run()
    agent_run.reviews = []

    base_time = datetime.now(UTC)

    classification_timing = {
        "started_at": base_time,
        "completed_at": base_time + timedelta(seconds=1),
    }

    severity_timing = {
        "started_at": base_time + timedelta(seconds=2),
        "completed_at": base_time + timedelta(seconds=3),
    }

    error = NodeExecutionError(
        node_name="knowledge_search",
        started_at=base_time + timedelta(seconds=4),
        completed_at=base_time + timedelta(seconds=5),
        completed_timings={
            "classification": classification_timing,
            "severity_assessment": severity_timing,
        },
    )

    initial_result = MagicMock()
    initial_result.scalar_one_or_none.return_value = agent_run

    failure_result = MagicMock()
    failure_result.scalar_one.return_value = agent_run

    session = AsyncMock(spec=AsyncSession)
    refreshed_result = MagicMock()

    def return_refreshed_run() -> AgentRun:
        added_steps = session.add_all.call_args.args[0]
        agent_run.steps = list(added_steps)
        return agent_run

    refreshed_result.scalar_one.side_effect = return_refreshed_run

    session.execute.side_effect = [
        initial_result,
        failure_result,
        refreshed_result,
    ]

    graph_mock = AsyncMock(side_effect=error)

    monkeypatch.setattr(
        "app.services.agent_workflow.support_workflow.ainvoke",
        graph_mock,
    )

    result = await execute_agent_run(
        session=session,
        agent_run_id=agent_run.id,
    )

    assert result is agent_run
    assert result.status == AgentRunStatus.FAILED
    assert result.started_at is not None
    assert result.completed_at == error.completed_at
    assert result.error_message == str(error)

    assert result.recommendation is None
    assert result.drafted_response is None

    assert len(result.steps) == 3

    classification_step = result.steps[0]
    severity_step = result.steps[1]
    failed_step = result.steps[2]

    assert classification_step.step_type == AgentStepType.CLASSIFICATION
    assert classification_step.status == AgentStepStatus.COMPLETED
    assert classification_step.started_at == classification_timing["started_at"]
    assert classification_step.completed_at == classification_timing["completed_at"]

    assert severity_step.step_type == AgentStepType.SEVERITY_ASSESSMENT
    assert severity_step.status == AgentStepStatus.COMPLETED

    assert failed_step.sequence_number == 3
    assert failed_step.step_type == AgentStepType.KNOWLEDGE_SEARCH
    assert failed_step.status == AgentStepStatus.FAILED
    assert failed_step.error_message == str(error)
    assert failed_step.started_at == error.started_at
    assert failed_step.completed_at == error.completed_at

    graph_mock.assert_awaited_once()
    session.rollback.assert_awaited_once()
    session.add_all.assert_called_once()
    session.commit.assert_awaited_once()
