"""Une todas las etapas de una consulta."""

from itertools import zip_longest

from sqlalchemy.orm import Session

from leyes_pe.db.models import Article
from leyes_pe.engine.citations import verify_attribution, verify_mechanically
from leyes_pe.engine.classify import classify
from leyes_pe.engine.models import Answer, Expansion, FailedCitation, QueryMode
from leyes_pe.engine.observer import NullObserver, Observer
from leyes_pe.engine.protocols import Judge, Writer
from leyes_pe.engine.repealed import notice_of_repeal
from leyes_pe.retrieval.embeddings import Embedder
from leyes_pe.retrieval.hybrid import search_hybrid

# También limita las citas válidas: de [1] a [10].
ARTICLES_IN_CONTEXT = 10

ARTICLES_IN_CONTEXT_WITH_SUBQUESTIONS = 18

MAXIMUM_RETRIES = 1


def respond(
    session: Session,
    embedder: Embedder,
    query: str,
    *,
    writer: Writer,
    judge: Judge,
    limit: int = ARTICLES_IN_CONTEXT,
    limit_with_subquestions: int = ARTICLES_IN_CONTEXT_WITH_SUBQUESTIONS,
    observer: Observer | None = None,
) -> Answer:
    observer = observer or NullObserver()

    # Un artículo derogado se avisa sin pasar por el modelo.
    repeal = notice_of_repeal(session, query)
    if repeal is not None:
        return Answer(
            text=None,
            citations=[],
            retrieved_articles=[],
            failed=[],
            mode=QueryMode.EXACT,
            expanded_terms=[],
            retries=0,
            repeal=repeal,
        )

    observer.stage("clasificando")
    mode = classify(session, query)

    expansion = _expand(judge, query) if mode is QueryMode.NATURAL else Expansion()
    terms = expansion.terms
    subquestions = expansion.subquestions
    if mode is QueryMode.NATURAL:
        data = {"terms": terms}
        if subquestions:
            data["subquestions"] = subquestions
        observer.stage("expandiendo", **data)

    observer.stage("recuperando")
    articles = _retrieve(
        session,
        embedder,
        query,
        terms,
        _context_cap(limit, limit_with_subquestions, subquestions),
        subquestions=subquestions,
    )
    observer.articles(articles, mode)

    if not articles:
        return Answer(
            text=None,
            citations=[],
            retrieved_articles=[],
            failed=[],
            mode=mode,
            expanded_terms=terms,
            retries=0,
            subquestions=subquestions,
        )

    attempt = 0
    failures: list[FailedCitation] | None = None

    for attempt in range(MAXIMUM_RETRIES + 1):
        observer.stage("redactando")

        # El reintento usa los mismos artículos: [n] es una posición en esa lista.
        text = writer.compose(query, articles, failures)

        citations, failed = verify_mechanically(text, articles)
        observer.stage("verificando", done=0, total=len(citations))
        good, failed_by_judge = verify_attribution(citations, judge)
        observer.stage("verificando", done=len(citations), total=len(citations))
        failed = failed + failed_by_judge

        # Sin citas no hay nada que comprobar, y eso no se muestra.
        if not good and not failed:
            break

        if not failed:
            return Answer(
                text=text,
                citations=good,
                retrieved_articles=articles,
                failed=[],
                mode=mode,
                expanded_terms=terms,
                retries=attempt,
                subquestions=subquestions,
            )

        failures = failed

    return Answer(
        text=None,
        citations=[],
        retrieved_articles=articles,
        failed=failures or [],
        mode=mode,
        expanded_terms=terms,
        retries=attempt,
        subquestions=subquestions,
    )


def _context_cap(limit: int, limit_with_subquestions: int, subquestions: list[str]) -> int:
    if not subquestions:
        return limit
    return max(limit, limit_with_subquestions)


def _expand(judge: Judge, query: str) -> Expansion:
    expansion = judge.expand(query)
    return Expansion(
        terms=[t.strip() for t in expansion.terms if t.strip()],
        subquestions=[s.strip() for s in expansion.subquestions if s.strip()],
    )


def _retrieve(
    session: Session,
    embedder: Embedder,
    query: str,
    terms: list[str],
    limit: int,
    subquestions: list[str] | None = None,
) -> list[Article]:
    lists = [
        [
            article
            for article, _ in search_hybrid(
                session, embedder, text, limit=limit, include_repealed=False
            )
        ]
        for text in [query, *terms, *(subquestions or [])]
    ]

    seen: dict[int, Article] = {}
    for pass_round in zip_longest(*lists):
        for article in pass_round:
            if article is not None:
                seen.setdefault(article.id, article)

    return list(seen.values())[:limit]
