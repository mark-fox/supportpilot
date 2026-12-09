import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import KnowledgeArticle, KnowledgeCategory
from app.services.knowledge import search_knowledge_articles


@pytest.mark.asyncio
async def test_search_knowledge_articles_returns_matching_articles() -> None:
    article = KnowledgeArticle(
        id=uuid.uuid4(),
        title="Package marked delivered but missing",
        category=KnowledgeCategory.SHIPPING,
        content="Wait 24 hours before escalating for a carrier claim.",
        is_active=True,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )

    session = AsyncMock(spec=AsyncSession)
    result = MagicMock()
    result.scalars.return_value.all.return_value = [article]
    session.execute.return_value = result

    articles = await search_knowledge_articles(
        session=session,
        query="delivered",
    )

    assert len(articles) == 1
    assert articles[0].title == "Package marked delivered but missing"

    session.execute.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["", "   ", "!@#$%"])
async def test_search_knowledge_articles_returns_empty_for_invalid_query(
    query: str,
) -> None:
    session = AsyncMock(spec=AsyncSession)

    articles = await search_knowledge_articles(
        session=session,
        query=query,
    )

    assert articles == []
    session.execute.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [0, -1])
async def test_search_knowledge_articles_rejects_invalid_limit(
    limit: int,
) -> None:
    session = AsyncMock(spec=AsyncSession)

    articles = await search_knowledge_articles(
        session=session,
        query="duplicate charge",
        limit=limit,
    )

    assert articles == []
    session.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_search_knowledge_articles_uses_ranked_full_text_search() -> None:
    session = AsyncMock(spec=AsyncSession)

    result = MagicMock()
    result.scalars.return_value.all.return_value = []
    session.execute.return_value = result

    await search_knowledge_articles(
        session=session,
        query="Duplicate charge on my latest order",
        limit=2,
    )

    statement = session.execute.call_args.args[0]

    compiled = statement.compile(
        dialect=postgresql.dialect(),
    )

    sql = str(compiled).lower()
    parameters = list(compiled.params.values())

    assert "to_tsvector" in sql
    assert "to_tsquery" in sql
    assert "setweight" in sql
    assert "ts_rank_cd" in sql
    assert "@@" in sql
    assert "is_active is true" in sql
    assert "desc" in sql
    assert "limit" in sql

    assert "duplicate | charge | on | my | latest | order" in parameters
    assert 2 in parameters


@pytest.mark.asyncio
async def test_search_knowledge_articles_normalizes_search_terms() -> None:
    session = AsyncMock(spec=AsyncSession)

    result = MagicMock()
    result.scalars.return_value.all.return_value = []
    session.execute.return_value = result

    await search_knowledge_articles(
        session=session,
        query="Duplicate, CHARGE! duplicate",
    )

    statement = session.execute.call_args.args[0]

    compiled = statement.compile(
        dialect=postgresql.dialect(),
    )

    assert "duplicate | charge" in compiled.params.values()
