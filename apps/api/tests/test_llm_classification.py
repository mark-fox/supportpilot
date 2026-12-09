import json
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.agent.classification import ClassificationResult, IssueType
from app.agent.llm_classification import (
    CLASSIFICATION_INSTRUCTIONS,
    LLMClassificationError,
    classify_ticket_with_llm,
)
from app.models import Ticket, TicketPriority, TicketStatus


def create_ticket() -> Ticket:
    """Create an isolated ticket for classification tests."""

    return Ticket(
        id=uuid.uuid4(),
        customer_id=uuid.uuid4(),
        subject="Duplicate charge",
        description="My card was charged twice for the same purchase.",
        priority=TicketPriority.NORMAL,
        status=TicketStatus.OPEN,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )


def configure_mock_client(
    monkeypatch: pytest.MonkeyPatch,
    response: MagicMock,
) -> AsyncMock:
    """Configure a mocked OpenAI client and application settings."""

    settings = MagicMock()
    settings.openai_model = "test-model"

    monkeypatch.setattr(
        "app.agent.llm_classification.get_settings",
        lambda: settings,
    )

    parse_mock = AsyncMock(return_value=response)

    client = MagicMock()
    client.responses.parse = parse_mock

    @asynccontextmanager
    async def mock_openai_client(settings):
        yield client

    monkeypatch.setattr(
        "app.agent.llm_classification.openai_client",
        mock_openai_client,
    )

    return parse_mock


@pytest.mark.asyncio
async def test_classify_ticket_with_llm_returns_structured_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ticket = create_ticket()

    expected_classification = ClassificationResult(
        issue_type=IssueType.BILLING,
        confidence=0.95,
        rationale="The customer reports a duplicate payment.",
    )

    response = MagicMock()
    response.status = "completed"
    response.output_parsed = expected_classification

    parse_mock = configure_mock_client(
        monkeypatch,
        response,
    )

    result = await classify_ticket_with_llm(ticket)

    assert result == expected_classification
    assert result.issue_type == IssueType.BILLING
    assert result.confidence == 0.95

    parse_mock.assert_awaited_once_with(
        model="test-model",
        instructions=CLASSIFICATION_INSTRUCTIONS,
        input=json.dumps(
            {
                "subject": ticket.subject,
                "description": ticket.description,
            },
            ensure_ascii=False,
        ),
        text_format=ClassificationResult,
        max_output_tokens=1000,
        store=False,
    )


@pytest.mark.asyncio
async def test_classify_ticket_with_llm_rejects_incomplete_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = MagicMock()
    response.status = "incomplete"
    response.output_parsed = None

    configure_mock_client(monkeypatch, response)

    with pytest.raises(
        LLMClassificationError,
        match="did not complete successfully",
    ):
        await classify_ticket_with_llm(create_ticket())


@pytest.mark.asyncio
async def test_classify_ticket_with_llm_rejects_missing_parsed_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = MagicMock()
    response.status = "completed"
    response.output_parsed = None

    configure_mock_client(monkeypatch, response)

    with pytest.raises(
        LLMClassificationError,
        match="did not produce a structured classification",
    ):
        await classify_ticket_with_llm(create_ticket())


@pytest.mark.asyncio
async def test_classify_ticket_with_llm_propagates_execution_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parse_mock = configure_mock_client(
        monkeypatch,
        MagicMock(),
    )

    parse_mock.side_effect = RuntimeError(
        "Simulated API failure",
    )

    with pytest.raises(
        RuntimeError,
        match="Simulated API failure",
    ):
        await classify_ticket_with_llm(create_ticket())
