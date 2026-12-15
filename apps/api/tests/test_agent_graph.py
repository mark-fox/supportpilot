import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.classification import ClassificationResult, IssueType
from app.agent.drafting import DraftResponseResult
from app.agent.evidence import EvidenceAssessmentResult
from app.agent.graph import support_workflow
from app.models import (
    KnowledgeArticle,
    KnowledgeCategory,
    Order,
    OrderStatus,
    Ticket,
    TicketPriority,
    TicketStatus,
)


def create_ticket() -> Ticket:
    """Create a ticket for LangGraph workflow tests."""

    return Ticket(
        id=uuid.uuid4(),
        customer_id=uuid.uuid4(),
        subject="Duplicate charge on my order",
        description="My card was charged twice.",
        status=TicketStatus.OPEN,
        priority=TicketPriority.HIGH,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("has_context", "is_sufficient"),
    [
        (True, True),
        (False, False),
        (True, False),
    ],
)
async def test_support_workflow_produces_final_recommendation(
    monkeypatch: pytest.MonkeyPatch,
    has_context: bool,
    is_sufficient: bool,
) -> None:
    agent_run_id = uuid.uuid4()
    ticket = create_ticket()

    article = KnowledgeArticle(
        id=uuid.uuid4(),
        title="Pending and duplicate card charges",
        category=KnowledgeCategory.BILLING,
        content="Pending authorizations may take several days to disappear.",
        is_active=True,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )

    order = Order(
        id=uuid.uuid4(),
        customer_id=ticket.customer_id,
        order_number="SP-10482",
        status=OrderStatus.PROCESSING,
        total_cents=12999,
        tracking_number=None,
        created_at=datetime.now(UTC),
    )

    articles = [article] if has_context else []
    orders = [order] if has_context else []

    if has_context and not is_sufficient:
        article.title = "Updating an account billing address"
        article.category = KnowledgeCategory.ACCOUNT
        article.content = "Customers can update their billing address online."

    session = AsyncMock(spec=AsyncSession)

    classification_mock = AsyncMock(
        return_value=ClassificationResult(
            issue_type=IssueType.BILLING,
            confidence=0.95,
            rationale="The customer reports a duplicate payment.",
        ),
    )

    if is_sufficient:
        missing_evidence = []
        assessment_rationale = "The approved policy supports a grounded response."
    elif not has_context:
        missing_evidence = [
            "approved knowledge article",
            "customer order context",
        ]
        assessment_rationale = "The required evidence was not retrieved."
    else:
        missing_evidence = [
            "Relevant policy for duplicate card charges",
        ]
        assessment_rationale = (
            "The retrieved article concerns account changes, not duplicate payments."
        )

    expected_assessment = EvidenceAssessmentResult(
        is_sufficient=is_sufficient,
        confidence=0.95 if is_sufficient else 0.9,
        missing_evidence=missing_evidence,
        rationale=assessment_rationale,
    )

    assessment_mock = AsyncMock(
        return_value=expected_assessment,
    )

    expected_draft = DraftResponseResult(
        drafted_response=(
            f"Hello,\n\nRegarding order {order.order_number}, "
            "pending card authorizations may take several days "
            "to disappear.\n\nBest,\nSupport Team"
        ),
        was_drafted=True,
        rationale="The approved evidence supports a response.",
    )

    drafting_mock = AsyncMock(return_value=expected_draft)

    knowledge_search_mock = AsyncMock(return_value=articles)
    order_lookup_mock = AsyncMock(return_value=orders)

    monkeypatch.setattr(
        "app.agent.graph.classify_ticket_with_llm",
        classification_mock,
    )

    monkeypatch.setattr(
        "app.agent.graph.assess_evidence_with_llm",
        assessment_mock,
    )

    monkeypatch.setattr(
        "app.agent.graph.draft_support_response_with_llm",
        drafting_mock,
    )

    monkeypatch.setattr(
        "app.agent.graph.search_knowledge_articles",
        knowledge_search_mock,
    )

    monkeypatch.setattr(
        "app.agent.graph.lookup_customer_orders",
        order_lookup_mock,
    )

    result = await support_workflow.ainvoke(
        {
            "agent_run_id": agent_run_id,
            "ticket": ticket,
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

    assert result["agent_run_id"] == agent_run_id

    assert result["classification"] == {
        "issue_type": "billing",
        "confidence": 0.95,
        "rationale": "The customer reports a duplicate payment.",
    }

    assert result["severity"] == {
        "severity": "high",
        "confidence": 0.9,
        "rationale": "The ticket is explicitly marked high priority.",
    }

    assert result["knowledge_articles"] == articles
    assert result["customer_orders"] == orders

    assert result["evidence_assessment"] == (expected_assessment.model_dump(mode="json"))

    escalation_decision = result["escalation_decision"]

    assert escalation_decision["confidence"] == 0.95

    expected_nodes = [
        "classification",
        "severity_assessment",
        "knowledge_search",
        "order_lookup",
        "evidence_assessment",
    ]

    if is_sufficient:
        assert result["response_draft"] == (expected_draft.model_dump(mode="json"))

        assert escalation_decision["recommendation"] == "human_review"

        expected_nodes.append("response_draft")

        drafting_mock.assert_awaited_once_with(
            ticket=ticket,
            issue_type=IssueType.BILLING,
            knowledge_articles=articles,
            customer_orders=orders,
            evidence_is_sufficient=True,
        )
    else:
        assert result["response_draft"] is None
        assert escalation_decision["recommendation"] == "escalate"

        drafting_mock.assert_not_called()

    expected_nodes.append("escalation_decision")

    assert result["completed_nodes"] == expected_nodes

    node_timings = result["node_timings"]

    assert list(node_timings) == expected_nodes

    previous_completed_at = None

    for node_name in expected_nodes:
        timing = node_timings[node_name]

        assert timing["started_at"].tzinfo is not None
        assert timing["completed_at"].tzinfo is not None
        assert timing["started_at"] <= timing["completed_at"]

        if previous_completed_at is not None:
            assert previous_completed_at <= timing["started_at"]

        previous_completed_at = timing["completed_at"]

    classification_mock.assert_awaited_once_with(ticket)

    knowledge_search_mock.assert_awaited_once_with(
        session=session,
        query=ticket.subject,
    )

    order_lookup_mock.assert_awaited_once_with(
        session=session,
        customer_id=ticket.customer_id,
    )

    assessment_mock.assert_awaited_once_with(
        ticket=ticket,
        issue_type=IssueType.BILLING,
        knowledge_articles=articles,
        customer_orders=orders,
    )
