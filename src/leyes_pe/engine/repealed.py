"""El aviso de que un artículo existe pero está derogado."""

from datetime import date

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from leyes_pe.db.models import (
    Article,
    ArticleStatus,
    Relation,
    RelationKind,
    ValidityAction,
    ValidityFact,
)
from leyes_pe.engine.models import EditorNote, RepealingClause, RepealNotice
from leyes_pe.indexing.full_text import cited_article


def _applied_note(session: Session, article: Article) -> EditorNote | None:
    if article.in_force_until is None:
        return None
    fact = session.scalar(
        select(ValidityFact)
        .where(
            ValidityFact.article_id == article.id,
            ValidityFact.action == ValidityAction.REPEALED,
            ValidityFact.date_value == article.in_force_until,
        )
        .order_by(ValidityFact.id)
        .limit(1)
    )
    return None if fact is None else EditorNote(fact=fact)


def _repealing_clause(session: Session, article: Article) -> RepealingClause | None:
    today = date.today()  # noqa: DTZ011
    row = session.execute(
        select(Relation, Article)
        .join(Article, Article.id == Relation.source_article_id)
        .where(
            Relation.destination_article_id == article.id,
            Relation.kind == RelationKind.REPEALS,
            or_(Relation.date_value.is_(None), Relation.date_value <= today),
        )
        .order_by(Relation.date_value, Relation.id)
        .limit(1)
    ).first()
    if row is None:
        return None
    relation, origin = row
    return RepealingClause(article=origin, date_value=relation.date_value)


def notice_of_repeal(session: Session, query: str) -> RepealNotice | None:
    article = cited_article(session, query, include_repealed=True)
    if article is None or article.status is not ArticleStatus.REPEALED:
        return None
    evidence = _applied_note(session, article)
    if evidence is None:
        evidence = _repealing_clause(session, article)
    return RepealNotice(article=article, evidence=evidence)
