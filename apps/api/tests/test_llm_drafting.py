import json
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.agent.classification import IssueType
from app.agent.drafting import DraftResponseResult
from app.agent.llm_drafting import (
    DRAFTING_INSTRUCTIONS,
    LLMDraftingError,
    draft_support_response_with_llm,
)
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
    """Create a ticket for drafting tests."""

    return Ticket(
        id=uuid.uuid4(),
        customer_id=uuid.uuid4(),
        subject="Duplicate charge",
        description="My card was charged twice.",
        priority=TicketPriority.NORMAL,
        status=TicketStatus.OPEN,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )


def create_article() -> KnowledgeArticle:
    """Create an approved knowledge article."""

    return KnowledgeArticle(
        id=uuid.uuid4(),
        title="Duplicate card charges",
        category=KnowledgeCategory.BILLING,
        content="Pending authorizations may take several days to disappear.",
        is_active=True,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )


def create_order(customer_id: uuid.UUID) -> Order:
    """Create an order belonging to a customer."""

    return Order(
        id=uuid.uuid4(),
        customer_id=customer_id,
        order_number="SP-10482",
        status=OrderStatus.PROCESSING,
        total_cents=12999,
        tracking_number=None,
        created_at=datetime.now(UTC),
    )


def configure_mock_client(
    monkeypatch: pytest.MonkeyPatch,
    response: MagicMock,
) -> AsyncMock:
    """Configure a mocked OpenAI client."""

    settings = MagicMock()
    settings.openai_model = "test-model"

    monkeypatch.setattr(
        "app.agent.llm_drafting.get_settings",
        lambda: settings,
    )

    parse_mock = AsyncMock(return_value=response)

    client = MagicMock()
    client.responses.parse = parse_mock

    @asynccontextmanager
    async def mock_openai_client(settings):
        yield client

    monkeypatch.setattr(
        "app.agent.llm_drafting.openai_client",
        mock_openai_client,
    )

    return parse_mock


@pytest.mark.asyncio
async def test_drafting_uses_supplied_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ticket = create_ticket()
    article = create_article()
    order = create_order(ticket.customer_id)

    expected_draft = DraftResponseResult(
        drafted_response=(
            "Hello, pending authorizations may take several days "
            "to disappear.\n\nBest,\nSupport Team"
        ),
        was_drafted=True,
        rationale="The approved policy supports this response.",
    )

    response = MagicMock()
    response.status = "completed"
    response.output_parsed = expected_draft

    parse_mock = configure_mock_client(monkeypatch, response)

    result = await draft_support_response_with_llm(
        ticket=ticket,
        issue_type=IssueType.BILLING,
        knowledge_articles=[article],
        customer_orders=[order],
        evidence_is_sufficient=True,
    )

    assert result == expected_draft

    parse_mock.assert_awaited_once()

    arguments = parse_mock.call_args.kwargs

    assert arguments["model"] == "test-model"
    assert arguments["instructions"] == DRAFTING_INSTRUCTIONS
    assert arguments["text_format"] is DraftResponseResult
    assert arguments["max_output_tokens"] == 2000
    assert arguments["store"] is False

    payload = json.loads(arguments["input"])

    assert payload["ticket"] == {
        "subject": ticket.subject,
        "description": ticket.description,
        "issue_type": "billing",
    }

    assert payload["knowledge_articles"] == [
        {
            "title": article.title,
            "category": "billing",
            "content": article.content,
        },
    ]

    assert payload["customer_orders"] == [
        {
            "order_number": order.order_number,
            "status": "processing",
            "total_cents": order.total_cents,
            "tracking_number": None,
        },
    ]


@pytest.mark.asyncio
async def test_drafting_skips_api_when_evidence_is_insufficient(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client_factory = MagicMock()
    settings_factory = MagicMock()

    monkeypatch.setattr(
        "app.agent.llm_drafting.openai_client",
        client_factory,
    )

    monkeypatch.setattr(
        "app.agent.llm_drafting.get_settings",
        settings_factory,
    )

    result = await draft_support_response_with_llm(
        ticket=create_ticket(),
        issue_type=IssueType.BILLING,
        knowledge_articles=[],
        customer_orders=[],
        evidence_is_sufficient=False,
    )

    assert result.was_drafted is False
    assert result.drafted_response is None

    client_factory.assert_not_called()
    settings_factory.assert_not_called()


@pytest.mark.asyncio
async def test_drafting_filters_unapproved_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ticket = create_ticket()

    active_article = create_article()
    inactive_article = create_article()
    inactive_article.is_active = False
    inactive_article.title = "Inactive article"

    customer_order = create_order(ticket.customer_id)

    unrelated_order = create_order(uuid.uuid4())
    unrelated_order.order_number = "UNRELATED-ORDER"

    response = MagicMock()
    response.status = "completed"
    response.output_parsed = DraftResponseResult(
        drafted_response="A grounded support response.",
        was_drafted=True,
        rationale="Approved evidence was available.",
    )

    parse_mock = configure_mock_client(monkeypatch, response)

    await draft_support_response_with_llm(
        ticket=ticket,
        issue_type=IssueType.BILLING,
        knowledge_articles=[active_article, inactive_article],
        customer_orders=[customer_order, unrelated_order],
        evidence_is_sufficient=True,
    )

    payload = json.loads(parse_mock.call_args.kwargs["input"])

    assert len(payload["knowledge_articles"]) == 1
    assert payload["knowledge_articles"][0]["title"] == active_article.title

    assert len(payload["customer_orders"]) == 1
    assert payload["customer_orders"][0]["order_number"] == customer_order.order_number


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "parsed_output", "expected_error"),
    [
        (
            "incomplete",
            None,
            "did not complete successfully",
        ),
        (
            "completed",
            None,
            "did not produce a structured drafting result",
        ),
    ],
)
async def test_drafting_rejects_unusable_api_response(
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    parsed_output: DraftResponseResult | None,
    expected_error: str,
) -> None:
    ticket = create_ticket()

    response = MagicMock()
    response.status = status
    response.output_parsed = parsed_output

    configure_mock_client(monkeypatch, response)

    with pytest.raises(LLMDraftingError, match=expected_error):
        await draft_support_response_with_llm(
            ticket=ticket,
            issue_type=IssueType.BILLING,
            knowledge_articles=[create_article()],
            customer_orders=[create_order(ticket.customer_id)],
            evidence_is_sufficient=True,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("was_drafted", "drafted_response"),
    [
        (True, None),
        (True, ""),
        (True, "   "),
        (False, "An unexpected response."),
    ],
)
async def test_drafting_rejects_inconsistent_output(
    monkeypatch: pytest.MonkeyPatch,
    was_drafted: bool,
    drafted_response: str | None,
) -> None:
    ticket = create_ticket()

    response = MagicMock()
    response.status = "completed"
    response.output_parsed = DraftResponseResult(
        drafted_response=drafted_response,
        was_drafted=was_drafted,
        rationale="Test rationale.",
    )

    configure_mock_client(monkeypatch, response)

    with pytest.raises(LLMDraftingError):
        await draft_support_response_with_llm(
            ticket=ticket,
            issue_type=IssueType.BILLING,
            knowledge_articles=[create_article()],
            customer_orders=[create_order(ticket.customer_id)],
            evidence_is_sufficient=True,
        )


@pytest.mark.asyncio
async def test_drafting_accepts_model_abstention(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ticket = create_ticket()

    response = MagicMock()
    response.status = "completed"
    response.output_parsed = DraftResponseResult(
        drafted_response=None,
        was_drafted=False,
        rationale="The evidence does not establish a reliable resolution.",
    )

    configure_mock_client(monkeypatch, response)

    result = await draft_support_response_with_llm(
        ticket=ticket,
        issue_type=IssueType.BILLING,
        knowledge_articles=[create_article()],
        customer_orders=[create_order(ticket.customer_id)],
        evidence_is_sufficient=True,
    )

    assert result.was_drafted is False
    assert result.drafted_response is None


@pytest.mark.asyncio
async def test_drafting_propagates_execution_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ticket = create_ticket()

    parse_mock = configure_mock_client(
        monkeypatch,
        MagicMock(),
    )

    parse_mock.side_effect = RuntimeError("Simulated API failure")

    with pytest.raises(RuntimeError, match="Simulated API failure"):
        await draft_support_response_with_llm(
            ticket=ticket,
            issue_type=IssueType.BILLING,
            knowledge_articles=[create_article()],
            customer_orders=[create_order(ticket.customer_id)],
            evidence_is_sufficient=True,
        )
