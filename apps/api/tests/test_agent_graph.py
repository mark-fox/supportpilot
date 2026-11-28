import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.graph import support_workflow
from app.models import KnowledgeArticle, KnowledgeCategory, Ticket, TicketPriority, TicketStatus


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
async def test_support_workflow_produces_classification_severity_and_knowledge(
    monkeypatch: pytest.MonkeyPatch,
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

    session = AsyncMock(spec=AsyncSession)
    knowledge_search_mock = AsyncMock(return_value=[article])

    monkeypatch.setattr(
        "app.agent.graph.search_knowledge_articles",
        knowledge_search_mock,
    )

    result = await support_workflow.ainvoke(
        {
            "agent_run_id": agent_run_id,
            "ticket": ticket,
            "session": session,
            "classification": None,
            "severity": None,
            "knowledge_articles": [],
            "completed_nodes": [],
        },
    )

    assert result["agent_run_id"] == agent_run_id

    assert result["classification"] == {
        "issue_type": "billing",
        "confidence": 0.9,
        "rationale": "Matched support keywords: charge, charged.",
    }

    assert result["severity"] == {
        "severity": "high",
        "confidence": 0.9,
        "rationale": "The ticket is explicitly marked high priority.",
    }

    assert result["knowledge_articles"] == [article]

    assert result["completed_nodes"] == [
        "classification",
        "severity_assessment",
        "knowledge_search",
        "order_lookup",
        "evidence_assessment",
        "response_draft",
        "escalation_decision",
    ]

    knowledge_search_mock.assert_awaited_once_with(
        session=session,
        query=ticket.subject,
    )
