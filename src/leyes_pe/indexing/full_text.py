"""Búsqueda por palabras en Postgres."""

import re

from sqlalchemy import (
    ColumnElement,
    and_,
    case,
    func,
    literal,
    literal_column,
    or_,
    select,
    text,
)
from sqlalchemy.orm import Session

from leyes_pe.db.models import Article, ArticleStatus, Law
from leyes_pe.indexing.cited_laws import LawIdentity, resolve_cited_law
from leyes_pe.ingestion.article_body import LEVELS_ORDER

STEMMER_SETTINGS = "spanish"

SETTINGS_WITHOUT_ACCENTS = "espanol_sin_tildes"

# Con y sin tildes: cada configuración cubre lo que la otra no encuentra.
TS_SETTINGS = (STEMMER_SETTINGS, SETTINGS_WITHOUT_ACCENTS)

NAME_KEYS = tuple(f"{level}_nombre" for level in LEVELS_ORDER)


def sql_document() -> str:
    chunks = [f"coalesce(articulo.jerarquia ->> '{key}', '')" for key in NAME_KEYS]
    chunks.append("coalesce(articulo.epigrafe, '')")
    chunks.append("articulo.texto")
    return " || ' ' || ".join(chunks)


def sql_vector_expression() -> str:
    document = sql_document()
    return " || ".join(f"to_tsvector('{c}', {document})" for c in TS_SETTINGS)


def _vector() -> ColumnElement:
    return literal_column(f"({sql_vector_expression()})")


def _question(query: str) -> ColumnElement:
    questions = [func.plainto_tsquery(literal_column(f"'{c}'"), query) for c in TS_SETTINGS]
    expression = questions[0]
    for following in questions[1:]:
        expression = expression.op("||")(following)
    return expression


# Una cita exacta va siempre primero.
EXACT_MATCH_SCORE = 1000.0

NUMBER_WITHOUT_LAW_SCORE = 500.0

LEGAL_HIERARCHY: tuple[tuple[str, ...], ...] = (
    ("CONSTITUCION POLITICA DEL PERU",),
    (
        "LEY",
        "DECRETO LEGISLATIVO",
        "DECRETO LEY",
        "DECRETO DE URGENCIA",
        "RESOLUCION LEGISLATIVA",
    ),
    ("DECRETO SUPREMO",),
)


def _legal_rank() -> ColumnElement:
    return case(
        {kind: rank for rank, kinds in enumerate(LEGAL_HIERARCHY) for kind in kinds},
        value=Law.kind,
        else_=len(LEGAL_HIERARCHY),
    )


PATTERN_EXPLICIT_REFERENCE = re.compile(
    r"\bart(?:\.|[ií]culo)?\.?\s+(?P<number>\d+(?:-[A-Za-z0-9]+)?|[IVXLCDM]{1,6})\b",
    re.IGNORECASE,
)

PATTERN_PURE_IDENTIFIER = re.compile(
    r"^\s*(?P<number>\d+(?:-[A-Za-z0-9]+)?|[IVXLCDM]{1,6})\s*$",
    re.IGNORECASE,
)


def _article_match(query: str) -> re.Match[str] | None:
    match = PATTERN_EXPLICIT_REFERENCE.search(query)
    if match is None:
        match = PATTERN_PURE_IDENTIFIER.fullmatch(query)
    return match


def _identifier_of(match: re.Match[str]) -> str:
    return match.group("number").upper()


def _rest_of_the_query(query: str, match: re.Match[str]) -> str:
    return query[: match.start()] + " " + query[match.end() :]


def _law_with_the_article(
    session: Session,
    identity: LawIdentity,
    article_number: str,
    include_repealed: bool,
) -> int | None:
    ruling = (
        select(Law.id)
        .join(Article, Article.law_id == Law.id)
        .where(
            Law.kind == identity.kind,
            Law.number == identity.number,
            Article.number == article_number,
        )
        .limit(1)
    )
    if not include_repealed:
        ruling = ruling.where(Article.status != ArticleStatus.REPEALED)
    return session.scalar(ruling)


def cited_article(
    session: Session,
    query: str,
    include_repealed: bool = False,
) -> Article | None:
    citation = _article_match(query)
    if citation is None:
        return None

    identity = resolve_cited_law(query)
    if identity is None:
        return None

    identifier = _identifier_of(citation)
    law_id = _law_with_the_article(session, identity, identifier, include_repealed)
    if law_id is None:
        return None

    ruling = select(Article).where(Article.law_id == law_id, Article.number == identifier)
    if not include_repealed:
        ruling = ruling.where(Article.status != ArticleStatus.REPEALED)
    return session.scalar(ruling)


INDEX_NAME = "ix_articulo_texto_gin"


def refresh_index(session: Session) -> None:
    expression = sql_vector_expression()
    seal = session.scalar(
        text("SELECT obj_description(to_regclass(:nombre), 'pg_class')"),
        {"nombre": INDEX_NAME},
    )
    if seal == expression:
        return

    session.execute(text(f"DROP INDEX IF EXISTS {INDEX_NAME}"))
    session.execute(text(f"CREATE INDEX {INDEX_NAME} ON articulo USING GIN (({expression}))"))
    seal_literal = "'" + expression.replace("'", "''") + "'"
    session.execute(text(f"COMMENT ON INDEX {INDEX_NAME} IS {seal_literal}"))


def search_text(
    session: Session,
    query: str,
    limit: int = 20,
    include_repealed: bool = False,
) -> list[tuple[Article, float]]:
    vector = _vector()
    question = _question(query)
    text_match = vector.op("@@")(question)
    relevance = func.ts_rank_cd(vector, question)

    citation = _article_match(query)
    identifier = None if citation is None else _identifier_of(citation)

    law_id = None
    if identifier is not None:
        identity = resolve_cited_law(query)
        if identity is not None:
            law_id = _law_with_the_article(session, identity, identifier, include_repealed)

    if citation is None:
        condition = text_match
        score = relevance.label("score")
    elif law_id is not None:
        exact_match = and_(Article.number == identifier, Article.law_id == law_id)
        condition = or_(text_match, exact_match)
        score = case(
            (exact_match, literal(EXACT_MATCH_SCORE)),
            else_=relevance,
        ).label("score")
    else:
        number_match = Article.number == identifier
        condition = or_(text_match, number_match)
        rest = _rest_of_the_query(query, citation)
        relevance_of_the_rest = func.ts_rank_cd(vector, _question(rest))
        score = case(
            (number_match, literal(NUMBER_WITHOUT_LAW_SCORE) + relevance_of_the_rest),
            else_=relevance,
        ).label("score")

    ruling = (
        select(Article, score)
        .join(Law, Article.law_id == Law.id)
        .where(condition)
        .order_by(score.desc(), _legal_rank().asc(), Article.id.asc())
        .limit(limit)
    )

    if not include_repealed:
        ruling = ruling.where(Article.status != ArticleStatus.REPEALED)

    return [(row[0], float(row[1])) for row in session.execute(ruling).all()]
