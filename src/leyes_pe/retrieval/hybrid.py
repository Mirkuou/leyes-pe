"""Une la búsqueda por palabras y por vectores (RRF)."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy.orm import Session

from leyes_pe.db.models import Article, ArticleStatus
from leyes_pe.indexing.full_text import (
    EXACT_MATCH_SCORE,
    cited_article,
    search_text,
)
from leyes_pe.retrieval.embeddings import Embedder, Variant, search_vector

# El valor del artículo original; no se ajustó a nuestras consultas.
K_RRF = 60

DEPTH_PER_PATH = 50


def merge_rrf(
    lists: Sequence[Sequence[Article]],
    k: int = K_RRF,
) -> list[tuple[Article, float]]:
    scores: dict[int, float] = {}
    best_rank: dict[int, int] = {}
    articles: dict[int, Article] = {}

    for items in lists:
        for rank, article in enumerate(items, start=1):
            articles.setdefault(article.id, article)
            scores[article.id] = scores.get(article.id, 0.0) + 1.0 / (k + rank)
            best_rank[article.id] = min(best_rank.get(article.id, rank), rank)

    ordered = sorted(
        articles.values(),
        key=lambda a: (-scores[a.id], best_rank[a.id], a.id),
    )
    return [(a, scores[a.id]) for a in ordered]


def search_hybrid(
    session: Session,
    embedder: Embedder,
    query: str,
    limit: int = 10,
    include_repealed: bool = False,
    variant: Variant = Variant.ONLY,
    k: int = K_RRF,
    depth: int = DEPTH_PER_PATH,
) -> list[tuple[Article, float]]:
    depth = max(limit, depth)

    cited = cited_article(session, query, include_repealed=include_repealed)

    lexical = [
        article
        for article, _ in search_text(
            session, query, limit=depth, include_repealed=include_repealed
        )
    ]
    vector_based = [
        article
        for article, _ in search_vector(
            session,
            embedder,
            query,
            variant,
            limit=depth,
            include_repealed=include_repealed,
        )
    ]

    results: list[tuple[Article, float]] = []
    already_set: set[int] = set()
    if cited is not None:
        results.append((cited, EXACT_MATCH_SCORE))
        already_set.add(cited.id)

    for article, score in merge_rrf((lexical, vector_based), k=k):
        if article.id not in already_set:
            results.append((article, score))

    if not include_repealed:
        results = [
            (article, score)
            for article, score in results
            if article.status != ArticleStatus.REPEALED
        ]

    return results[:limit]
