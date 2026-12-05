import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    AgentRun,
    AgentRunStatus,
    HumanReviewAction,
    Ticket,
    TicketPriority,
    TicketStatus,
)
from app.services.reviews import (
    AgentRunNotReviewableError,
    create_human_review,
)


def create_completed_agent_run() -> AgentRun:
    """Create a completed agent run with its ticket."""

    ticket = Ticket(
        id=uuid.uuid4(),
        customer_id=uuid.uuid4(),
        subject="Duplicate charge",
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
        status=AgentRunStatus.COMPLETED,
        drafted_response=("Thank you for contacting us about your duplicate charge."),
        created_at=datetime.now(UTC),
        completed_at=datetime.now(UTC),
    )

    agent_run.reviews = []

    return agent_run


def create_mock_session(agent_run: AgentRun | None) -> AsyncMock:
    """Create a mock database session for review tests."""

    query_result = MagicMock()
    query_result.scalar_one_or_none.return_value = agent_run

    session = AsyncMock(spec=AsyncSession)
    session.execute.return_value = query_result

    async def refresh_review(review) -> None:
        review.id = uuid.uuid4()
        review.created_at = datetime.now(UTC)

    session.refresh.side_effect = refresh_review

    return session


@pytest.mark.asyncio
async def test_create_human_review_approves_run_and_resolves_ticket() -> None:
    agent_run = create_completed_agent_run()
    session = create_mock_session(agent_run)

    review = await create_human_review(
        session=session,
        agent_run_id=agent_run.id,
        action=HumanReviewAction.APPROVE,
    )

    assert review is not None
    assert review.action == HumanReviewAction.APPROVE
    assert agent_run.ticket.status == TicketStatus.RESOLVED

    session.add.assert_called_once_with(review)
    session.commit.assert_awaited_once()
    session.refresh.assert_awaited_once_with(review)


@pytest.mark.asyncio
@pytest.mark.parametrize("drafted_response", [None, "", "   "])
async def test_create_human_review_rejects_approval_without_draft(
    drafted_response: str | None,
) -> None:
    agent_run = create_completed_agent_run()
    agent_run.drafted_response = drafted_response

    session = create_mock_session(agent_run)

    with pytest.raises(
        AgentRunNotReviewableError,
        match="There is no drafted response to approve",
    ):
        await create_human_review(
            session=session,
            agent_run_id=agent_run.id,
            action=HumanReviewAction.APPROVE,
        )

    assert agent_run.ticket.status == TicketStatus.OPEN

    session.add.assert_not_called()
    session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_create_human_review_requests_revision() -> None:
    agent_run = create_completed_agent_run()
    session = create_mock_session(agent_run)

    review = await create_human_review(
        session=session,
        agent_run_id=agent_run.id,
        action=HumanReviewAction.REQUEST_REVISION,
        reviewer_note="  Clarify the expected refund timeline.  ",
    )

    assert review is not None
    assert review.reviewer_note == "Clarify the expected refund timeline."
    assert agent_run.ticket.status == TicketStatus.IN_REVIEW

    session.commit.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("reviewer_note", [None, "", "   "])
async def test_create_human_review_requires_revision_note(
    reviewer_note: str | None,
) -> None:
    agent_run = create_completed_agent_run()
    session = create_mock_session(agent_run)

    with pytest.raises(
        AgentRunNotReviewableError,
        match="reviewer note is required",
    ):
        await create_human_review(
            session=session,
            agent_run_id=agent_run.id,
            action=HumanReviewAction.REQUEST_REVISION,
            reviewer_note=reviewer_note,
        )

    assert agent_run.ticket.status == TicketStatus.OPEN

    session.add.assert_not_called()
    session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_create_human_review_escalates_without_draft() -> None:
    agent_run = create_completed_agent_run()
    agent_run.drafted_response = None

    session = create_mock_session(agent_run)

    review = await create_human_review(
        session=session,
        agent_run_id=agent_run.id,
        action=HumanReviewAction.ESCALATE,
        reviewer_note="Insufficient supporting evidence.",
    )

    assert review is not None
    assert review.action == HumanReviewAction.ESCALATE
    assert review.reviewer_note == "Insufficient supporting evidence."
    assert agent_run.ticket.status == TicketStatus.ESCALATED

    session.commit.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "run_status",
    [
        AgentRunStatus.PENDING,
        AgentRunStatus.RUNNING,
        AgentRunStatus.FAILED,
    ],
)
async def test_create_human_review_rejects_incomplete_run(
    run_status: AgentRunStatus,
) -> None:
    agent_run = create_completed_agent_run()
    agent_run.status = run_status

    session = create_mock_session(agent_run)

    with pytest.raises(
        AgentRunNotReviewableError,
        match="Only completed agent runs can be reviewed",
    ):
        await create_human_review(
            session=session,
            agent_run_id=agent_run.id,
            action=HumanReviewAction.APPROVE,
        )

    assert agent_run.ticket.status == TicketStatus.OPEN

    session.add.assert_not_called()
    session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_create_human_review_rejects_duplicate_review() -> None:
    agent_run = create_completed_agent_run()
    agent_run.reviews = [MagicMock()]

    session = create_mock_session(agent_run)

    with pytest.raises(
        AgentRunNotReviewableError,
        match="already has a human review",
    ):
        await create_human_review(
            session=session,
            agent_run_id=agent_run.id,
            action=HumanReviewAction.APPROVE,
        )

    session.add.assert_not_called()
    session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_create_human_review_normalizes_optional_note() -> None:
    agent_run = create_completed_agent_run()
    session = create_mock_session(agent_run)

    review = await create_human_review(
        session=session,
        agent_run_id=agent_run.id,
        action=HumanReviewAction.APPROVE,
        reviewer_note="   ",
    )

    assert review is not None
    assert review.reviewer_note is None

    session.commit.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("revised_response", ["", "   "])
async def test_create_human_review_rejects_blank_revised_response(
    revised_response: str,
) -> None:
    agent_run = create_completed_agent_run()
    session = create_mock_session(agent_run)

    with pytest.raises(
        AgentRunNotReviewableError,
        match="The revised response cannot be blank",
    ):
        await create_human_review(
            session=session,
            agent_run_id=agent_run.id,
            action=HumanReviewAction.APPROVE,
            revised_response=revised_response,
        )

    session.add.assert_not_called()
    session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_create_human_review_returns_none_for_missing_run() -> None:
    session = create_mock_session(None)

    review = await create_human_review(
        session=session,
        agent_run_id=uuid.uuid4(),
        action=HumanReviewAction.ESCALATE,
    )

    assert review is None

    session.add.assert_not_called()
    session.commit.assert_not_awaited()
