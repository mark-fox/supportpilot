import re

from sqlalchemy import func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import KnowledgeArticle

ENGLISH_SEARCH_CONFIG = literal_column("'english'::regconfig")


async def search_knowledge_articles(
    session: AsyncSession,
    query: str,
    limit: int = 3,
) -> list[KnowledgeArticle]:
    """Search active approved articles using ranked full-text search."""

    normalized_query = query.strip()

    if not normalized_query or limit <= 0:
        return []

    search_terms = re.findall(
        r"[a-zA-Z0-9]+",
        normalized_query.lower(),
    )

    if not search_terms:
        return []

    unique_terms = list(dict.fromkeys(search_terms))

    search_query = func.to_tsquery(
        ENGLISH_SEARCH_CONFIG,
        " | ".join(unique_terms),
    )

    title_vector = func.setweight(
        func.to_tsvector(
            ENGLISH_SEARCH_CONFIG,
            KnowledgeArticle.title,
        ),
        literal_column("'A'::\"char\""),
    )

    content_vector = func.setweight(
        func.to_tsvector(
            ENGLISH_SEARCH_CONFIG,
            KnowledgeArticle.content,
        ),
        literal_column("'B'::\"char\""),
    )

    document_vector = title_vector.op("||")(content_vector)

    relevance_score = func.ts_rank_cd(
        document_vector,
        search_query,
    )

    statement = (
        select(KnowledgeArticle)
        .where(
            KnowledgeArticle.is_active.is_(True),
            document_vector.bool_op("@@")(search_query),
        )
        .order_by(
            relevance_score.desc(),
            KnowledgeArticle.title.asc(),
        )
        .limit(limit)
    )

    result = await session.execute(statement)

    return list(result.scalars().all())
