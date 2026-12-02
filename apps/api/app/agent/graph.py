import uuid
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.classification import ClassificationResult, classify_ticket
from app.agent.evidence import assess_evidence
from app.agent.severity import assess_ticket_severity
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
    completed_nodes: list[str]


def run_classification(
    state: SupportWorkflowState,
) -> dict[str, dict | list[str]]:
    """Classify the support ticket and update workflow state."""

    classification = classify_ticket(state["ticket"])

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


def run_evidence_assessment(
    state: SupportWorkflowState,
) -> dict[str, dict | list[str]]:
    """Determine whether collected evidence supports a grounded response."""

    classification_data = state["classification"]

    if classification_data is None:
        raise ValueError(
            "Classification must complete before evidence assessment.",
        )

    classification = ClassificationResult.model_validate(
        classification_data,
    )

    evidence_assessment = assess_evidence(
        issue_type=classification.issue_type,
        knowledge_result_count=len(state["knowledge_articles"]),
        order_result_count=len(state["customer_orders"]),
    )

    return {
        "evidence_assessment": evidence_assessment.model_dump(mode="json"),
        "completed_nodes": [
            *state["completed_nodes"],
            "evidence_assessment",
        ],
    }


def record_response_draft(
    state: SupportWorkflowState,
) -> dict[str, list[str]]:
    """Temporarily record the response-draft node."""

    return {
        "completed_nodes": [
            *state["completed_nodes"],
            "response_draft",
        ],
    }


def record_escalation_decision(
    state: SupportWorkflowState,
) -> dict[str, list[str]]:
    """Temporarily record the escalation-decision node."""

    return {
        "completed_nodes": [
            *state["completed_nodes"],
            "escalation_decision",
        ],
    }


def build_support_workflow():
    """Build and compile the SupportPilot workflow graph."""

    builder = StateGraph(SupportWorkflowState)

    builder.add_node("classification", run_classification)
    builder.add_node(
        "severity_assessment",
        run_severity_assessment,
    )
    builder.add_node("knowledge_search", run_knowledge_search)
    builder.add_node("order_lookup", run_order_lookup)
    builder.add_node(
        "evidence_assessment",
        run_evidence_assessment,
    )
    builder.add_node("response_draft", record_response_draft)
    builder.add_node(
        "escalation_decision",
        record_escalation_decision,
    )

    builder.add_edge(START, "classification")
    builder.add_edge("classification", "severity_assessment")
    builder.add_edge("severity_assessment", "knowledge_search")
    builder.add_edge("knowledge_search", "order_lookup")
    builder.add_edge("order_lookup", "evidence_assessment")
    builder.add_edge("evidence_assessment", "response_draft")
    builder.add_edge("response_draft", "escalation_decision")
    builder.add_edge("escalation_decision", END)

    return builder.compile()


support_workflow = build_support_workflow()
