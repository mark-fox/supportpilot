import uuid
from typing import Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.classification import ClassificationResult
from app.agent.drafting import DraftResponseResult
from app.agent.escalation import decide_escalation
from app.agent.evidence import EvidenceAssessmentResult
from app.agent.llm_classification import classify_ticket_with_llm
from app.agent.llm_drafting import draft_support_response_with_llm
from app.agent.llm_evidence import assess_evidence_with_llm
from app.agent.severity import SeverityResult, assess_ticket_severity
from app.agent.timing import NodeTiming, timed_node
from app.models import KnowledgeArticle, Order, Ticket
from app.services.knowledge import search_knowledge_articles
from app.services.orders import lookup_customer_orders


class SupportWorkflowState(TypedDict):
    """Shared state passed between SupportPilot workflow nodes."""

    agent_run_id: uuid.UUID
    ticket: Ticket
    session: AsyncSession
    classification: dict | None
    severity: dict | None
    knowledge_articles: list[KnowledgeArticle]
    customer_orders: list[Order]
    evidence_assessment: dict | None
    response_draft: dict | None
    escalation_decision: dict | None
    completed_nodes: list[str]
    node_timings: dict[str, NodeTiming]


async def run_classification(
    state: SupportWorkflowState,
) -> dict[str, dict | list[str]]:
    """Classify the support ticket using structured LLM output."""

    classification = await classify_ticket_with_llm(
        state["ticket"],
    )

    return {
        "classification": classification.model_dump(mode="json"),
        "completed_nodes": [
            *state["completed_nodes"],
            "classification",
        ],
    }


def run_severity_assessment(
    state: SupportWorkflowState,
) -> dict[str, dict | list[str]]:
    """Assess severity using the classification result."""

    classification_data = state["classification"]

    if classification_data is None:
        raise ValueError(
            "Classification must complete before severity assessment.",
        )

    classification = ClassificationResult.model_validate(
        classification_data,
    )

    severity = assess_ticket_severity(
        ticket=state["ticket"],
        issue_type=classification.issue_type,
    )

    return {
        "severity": severity.model_dump(mode="json"),
        "completed_nodes": [
            *state["completed_nodes"],
            "severity_assessment",
        ],
    }


async def run_knowledge_search(
    state: SupportWorkflowState,
) -> dict[str, list]:
    """Search approved support knowledge for the ticket."""

    articles = await search_knowledge_articles(
        session=state["session"],
        query=state["ticket"].subject,
    )

    return {
        "knowledge_articles": articles,
        "completed_nodes": [
            *state["completed_nodes"],
            "knowledge_search",
        ],
    }


async def run_order_lookup(
    state: SupportWorkflowState,
) -> dict[str, list[Order] | list[str]]:
    """Retrieve orders belonging to the ticket's customer."""

    customer_orders = await lookup_customer_orders(
        session=state["session"],
        customer_id=state["ticket"].customer_id,
    )

    return {
        "customer_orders": customer_orders,
        "completed_nodes": [
            *state["completed_nodes"],
            "order_lookup",
        ],
    }


async def run_evidence_assessment(
    state: SupportWorkflowState,
) -> dict[str, dict | list[str]]:
    """Evaluate whether collected evidence supports a grounded response."""

    classification_data = state["classification"]

    if classification_data is None:
        raise ValueError(
            "Classification must complete before evidence assessment.",
        )

    classification = ClassificationResult.model_validate(
        classification_data,
    )

    evidence_assessment = await assess_evidence_with_llm(
        ticket=state["ticket"],
        issue_type=classification.issue_type,
        knowledge_articles=state["knowledge_articles"],
        customer_orders=state["customer_orders"],
    )

    return {
        "evidence_assessment": evidence_assessment.model_dump(mode="json"),
        "completed_nodes": [
            *state["completed_nodes"],
            "evidence_assessment",
        ],
    }


def route_after_evidence_assessment(
    state: SupportWorkflowState,
) -> Literal["response_draft", "escalation_decision"]:
    """Determine whether the workflow should draft or escalate."""

    evidence_assessment = EvidenceAssessmentResult.model_validate(
        state["evidence_assessment"],
    )

    if evidence_assessment.is_sufficient:
        return "response_draft"

    return "escalation_decision"


async def run_response_draft(
    state: SupportWorkflowState,
) -> dict[str, dict | list[str]]:
    """Draft a support response using an evidence-grounded LLM."""

    classification_data = state["classification"]
    evidence_assessment_data = state["evidence_assessment"]

    if classification_data is None:
        raise ValueError(
            "Classification must complete before response drafting.",
        )

    if evidence_assessment_data is None:
        raise ValueError(
            "Evidence assessment must complete before response drafting.",
        )

    classification = ClassificationResult.model_validate(
        classification_data,
    )

    evidence_assessment = EvidenceAssessmentResult.model_validate(
        evidence_assessment_data,
    )

    response_draft = await draft_support_response_with_llm(
        ticket=state["ticket"],
        issue_type=classification.issue_type,
        knowledge_articles=state["knowledge_articles"],
        customer_orders=state["customer_orders"],
        evidence_is_sufficient=evidence_assessment.is_sufficient,
    )

    return {
        "response_draft": response_draft.model_dump(mode="json"),
        "completed_nodes": [
            *state["completed_nodes"],
            "response_draft",
        ],
    }


def run_escalation_decision(
    state: SupportWorkflowState,
) -> dict[str, dict | list[str]]:
    """Determine the final recommendation for the support ticket."""

    severity_data = state["severity"]
    evidence_assessment_data = state["evidence_assessment"]
    response_draft_data = state["response_draft"]

    if severity_data is None or evidence_assessment_data is None:
        raise ValueError(
            "Severity and evidence assessment must complete before escalation decisions.",
        )

    severity = SeverityResult.model_validate(severity_data)

    evidence_assessment = EvidenceAssessmentResult.model_validate(
        evidence_assessment_data,
    )

    if response_draft_data is None:
        if evidence_assessment.is_sufficient:
            raise ValueError(
                "Response drafting must complete when evidence is sufficient.",
            )

        response_was_drafted = False
    else:
        response_draft = DraftResponseResult.model_validate(
            response_draft_data,
        )
        response_was_drafted = response_draft.was_drafted

    escalation_decision = decide_escalation(
        severity=severity.severity,
        evidence_is_sufficient=evidence_assessment.is_sufficient,
        response_was_drafted=response_was_drafted,
    )

    return {
        "escalation_decision": escalation_decision.model_dump(mode="json"),
        "completed_nodes": [
            *state["completed_nodes"],
            "escalation_decision",
        ],
    }


def build_support_workflow():
    """Build and compile the SupportPilot workflow graph."""

    builder = StateGraph(SupportWorkflowState)

    builder.add_node(
        "classification",
        timed_node("classification", run_classification),
    )
    builder.add_node(
        "severity_assessment",
        timed_node("severity_assessment", run_severity_assessment),
    )
    builder.add_node(
        "knowledge_search",
        timed_node("knowledge_search", run_knowledge_search),
    )
    builder.add_node(
        "order_lookup",
        timed_node("order_lookup", run_order_lookup),
    )
    builder.add_node(
        "evidence_assessment",
        timed_node("evidence_assessment", run_evidence_assessment),
    )
    builder.add_node(
        "response_draft",
        timed_node("response_draft", run_response_draft),
    )
    builder.add_node(
        "escalation_decision",
        timed_node("escalation_decision", run_escalation_decision),
    )

    builder.add_edge(START, "classification")
    builder.add_edge("classification", "severity_assessment")
    builder.add_edge("severity_assessment", "knowledge_search")
    builder.add_edge("knowledge_search", "order_lookup")
    builder.add_edge("order_lookup", "evidence_assessment")
    builder.add_conditional_edges(
        "evidence_assessment",
        route_after_evidence_assessment,
        {
            "response_draft": "response_draft",
            "escalation_decision": "escalation_decision",
        },
    )
    builder.add_edge("response_draft", "escalation_decision")
    builder.add_edge("escalation_decision", END)

    return builder.compile()


support_workflow = build_support_workflow()
