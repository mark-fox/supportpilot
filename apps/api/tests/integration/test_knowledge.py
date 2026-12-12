import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import KnowledgeArticle, KnowledgeCategory
from app.services.knowledge import search_knowledge_articles

pytestmark = pytest.mark.integration


@pytest_asyncio.fixture
async def knowledge_articles(
    database_session: AsyncSession,
) -> list[KnowledgeArticle]:
    """Insert controlled knowledge articles for retrieval tests."""

    articles = [
        KnowledgeArticle(
            title="Pending and duplicate card charges",
            category=KnowledgeCategory.BILLING,
            content=(
                "Pending authorizations normally disappear within three to five business days."
            ),
            is_active=True,
        ),
        KnowledgeArticle(
            title="Package marked delivered but missing",
            category=KnowledgeCategory.SHIPPING,
            content=(
                "Customers should check nearby delivery locations "
                "before requesting a carrier investigation."
            ),
            is_active=True,
        ),
        KnowledgeArticle(
            title="Updating an account billing address",
            category=KnowledgeCategory.ACCOUNT,
            content=("Customers can update their billing address through their account settings."),
            is_active=True,
        ),
        KnowledgeArticle(
            title="Archived duplicate charge policy",
            category=KnowledgeCategory.BILLING,
            content="This outdated policy must never be retrieved.",
            is_active=False,
        ),
    ]

    database_session.add_all(articles)
    await database_session.flush()

    return articles


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "expected_title"),
    [
        (
            "duplicate charge",
            "Pending and duplicate card charges",
        ),
        (
            "Duplicate charge on my latest order",
            "Pending and duplicate card charges",
        ),
        (
            "Package marked delivered but not received",
            "Package marked delivered but missing",
        ),
        (
            "How do I update my billing address?",
            "Updating an account billing address",
        ),
    ],
)
async def test_search_returns_relevant_article_first(
    database_session: AsyncSession,
    knowledge_articles: list[KnowledgeArticle],
    query: str,
    expected_title: str,
) -> None:
    results = await search_knowledge_articles(
        session=database_session,
        query=query,
    )

    assert results
    assert results[0].title == expected_title


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query",
    ["charge", "charged", "charges"],
)
async def test_search_supports_word_stemming(
    database_session: AsyncSession,
    knowledge_articles: list[KnowledgeArticle],
    query: str,
) -> None:
    results = await search_knowledge_articles(
        session=database_session,
        query=query,
    )

    assert any(article.title == "Pending and duplicate card charges" for article in results)


@pytest.mark.asyncio
async def test_search_excludes_inactive_articles(
    database_session: AsyncSession,
    knowledge_articles: list[KnowledgeArticle],
) -> None:
    results = await search_knowledge_articles(
        session=database_session,
        query="duplicate charge",
        limit=10,
    )

    assert results

    assert all(article.is_active for article in results)

    assert all(article.title != "Archived duplicate charge policy" for article in results)


@pytest.mark.asyncio
async def test_search_returns_no_unrelated_articles(
    database_session: AsyncSession,
    knowledge_articles: list[KnowledgeArticle],
) -> None:
    results = await search_knowledge_articles(
        session=database_session,
        query="astronomy telescope",
    )

    assert results == []


@pytest.mark.asyncio
async def test_search_enforces_result_limit(
    database_session: AsyncSession,
    knowledge_articles: list[KnowledgeArticle],
) -> None:
    results = await search_knowledge_articles(
        session=database_session,
        query="charge package billing",
        limit=1,
    )

    assert len(results) == 1


@pytest.mark.asyncio
async def test_search_handles_stop_words(
    database_session: AsyncSession,
    knowledge_articles: list[KnowledgeArticle],
) -> None:
    results = await search_knowledge_articles(
        session=database_session,
        query="the and is",
    )

    assert results == []
