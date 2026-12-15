import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.agent.classification import IssueType
from app.agent.evidence import EvidenceAssessmentResult
from app.agent.llm_evidence import (
    EVIDENCE_ASSESSMENT_INSTRUCTIONS,
    LLMEvidenceAssessmentError,
    assess_evidence_with_llm,
)
from app.models import (
    KnowledgeArticle,
    KnowledgeCategory,
    Order,
    OrderStatus,
    Ticket,
)


@pytest.fixture
def ticket() -> Ticket:
    return Ticket(
        id=uuid.uuid4(),
        customer_id=uuid.uuid4(),
        subject="Duplicate charge on my order",
        description="My card was charged twice.",
    )


@pytest.fixture
def article() -> KnowledgeArticle:
    return KnowledgeArticle(
        id=uuid.uuid4(),
        title="Pending and duplicate card charges",
        category=KnowledgeCategory.BILLING,
        content="Pending authorizations may take several days to disappear.",
        is_active=True,
    )


@pytest.fixture
def order(ticket: Ticket) -> Order:
    return Order(
        id=uuid.uuid4(),
        customer_id=ticket.customer_id,
        order_number="SP-10482",
        status=OrderStatus.PROCESSING,
        total_cents=12999,
        tracking_number=None,
    )


@pytest.fixture
def parse_mock(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    parse = AsyncMock()

    client = MagicMock()
    client.responses.parse = parse

    client_context = MagicMock()
    client_context.__aenter__ = AsyncMock(return_value=client)
    client_context.__aexit__ = AsyncMock(return_value=False)

    monkeypatch.setattr(
        "app.agent.llm_evidence.openai_client",
        MagicMock(return_value=client_context),
    )

    monkeypatch.setattr(
        "app.agent.llm_evidence.get_settings",
        MagicMock(
            return_value=SimpleNamespace(
                openai_model="test-model",
            ),
        ),
    )

    return parse


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("scenario", "expected_missing"),
    [
        ("inactive_article", "approved knowledge article"),
        ("foreign_order", "customer order context"),
        ("unsupported_issue", "supported issue classification"),
    ],
)
async def test_deterministic_guard_prevents_llm_request(
    ticket: Ticket,
    article: KnowledgeArticle,
    order: Order,
    parse_mock: AsyncMock,
    scenario: str,
    expected_missing: str,
) -> None:
    issue_type = IssueType.BILLING

    if scenario == "inactive_article":
        article.is_active = False
    elif scenario == "foreign_order":
        order.customer_id = uuid.uuid4()
    elif scenario == "unsupported_issue":
        issue_type = IssueType.OTHER

    result = await assess_evidence_with_llm(
        ticket=ticket,
        issue_type=issue_type,
        knowledge_articles=[article],
        customer_orders=[order],
    )

    assert result.is_sufficient is False
    assert expected_missing in result.missing_evidence

    parse_mock.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("is_sufficient", [True, False])
async def test_returns_structured_semantic_assessment(
    ticket: Ticket,
    article: KnowledgeArticle,
    order: Order,
    parse_mock: AsyncMock,
    is_sufficient: bool,
) -> None:
    expected = EvidenceAssessmentResult(
        is_sufficient=is_sufficient,
        confidence=0.92,
        missing_evidence=(
            [] if is_sufficient else ["Relevant policy for the reported billing dispute"]
        ),
        rationale=(
            "The approved policy supports a grounded response."
            if is_sufficient
            else "The retrieved policy does not address the actual issue."
        ),
    )

    parse_mock.return_value = SimpleNamespace(
        status="completed",
        output_parsed=expected,
    )

    inactive_article = KnowledgeArticle(
        title="Inactive policy",
        category=KnowledgeCategory.BILLING,
        content="Outdated instructions.",
        is_active=False,
    )

    foreign_order = Order(
        customer_id=uuid.uuid4(),
        order_number="FOREIGN-ORDER",
        status=OrderStatus.DELIVERED,
        total_cents=5000,
        tracking_number=None,
    )

    result = await assess_evidence_with_llm(
        ticket=ticket,
        issue_type=IssueType.BILLING,
        knowledge_articles=[article, inactive_article],
        customer_orders=[order, foreign_order],
    )

    assert result == expected

    parse_mock.assert_awaited_once()

    kwargs = parse_mock.call_args.kwargs

    assert kwargs["model"] == "test-model"
    assert kwargs["instructions"] == EVIDENCE_ASSESSMENT_INSTRUCTIONS
    assert kwargs["text_format"] is EvidenceAssessmentResult
    assert kwargs["max_output_tokens"] == 2000
    assert kwargs["store"] is False

    payload = json.loads(kwargs["input"])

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
            "total_cents": 12999,
            "tracking_number": None,
        },
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "assessment"),
    [
        (
            "incomplete",
            None,
        ),
        (
            "completed",
            None,
        ),
        (
            "completed",
            EvidenceAssessmentResult(
                is_sufficient=True,
                confidence=0.9,
                missing_evidence=[],
                rationale=" ",
            ),
        ),
        (
            "completed",
            EvidenceAssessmentResult(
                is_sufficient=True,
                confidence=0.9,
                missing_evidence=["Relevant policy"],
                rationale="The evidence is sufficient.",
            ),
        ),
        (
            "completed",
            EvidenceAssessmentResult(
                is_sufficient=False,
                confidence=0.9,
                missing_evidence=[],
                rationale="The evidence is insufficient.",
            ),
        ),
        (
            "completed",
            EvidenceAssessmentResult(
                is_sufficient=False,
                confidence=0.9,
                missing_evidence=[" "],
                rationale="The evidence is insufficient.",
            ),
        ),
    ],
)
async def test_rejects_unusable_assessment(
    ticket: Ticket,
    article: KnowledgeArticle,
    order: Order,
    parse_mock: AsyncMock,
    status: str,
    assessment: EvidenceAssessmentResult | None,
) -> None:
    parse_mock.return_value = SimpleNamespace(
        status=status,
        output_parsed=assessment,
    )

    with pytest.raises(LLMEvidenceAssessmentError):
        await assess_evidence_with_llm(
            ticket=ticket,
            issue_type=IssueType.BILLING,
            knowledge_articles=[article],
            customer_orders=[order],
        )
