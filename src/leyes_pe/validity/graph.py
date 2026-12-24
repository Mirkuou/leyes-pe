"""Calcula el estado de cada artículo."""

from dataclasses import dataclass
from datetime import date

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from leyes_pe.db.models import (
    Article,
    ArticleStatus,
    FactScope,
    Law,
    Relation,
    RelationKind,
    ValidityAction,
    ValidityFact,
)
from leyes_pe.ingestion.article_body import PROVISION_PREFIXES
from leyes_pe.normalization import normalize_law_kind, normalize_law_number
from leyes_pe.validity.detector import LegalReference
from leyes_pe.validity.notes import (
    invisible_heading_numbers,
    ordinals_of_inner_provisions,
    plural_block_numbers,
    plural_subject,
)

PREFIXES_OF_PROVISION = frozenset({prefix for _, prefix in PROVISION_PREFIXES} | {"D"})

PRIORITY = {
    RelationKind.REPEALS: ArticleStatus.REPEALED,
    RelationKind.REPLACES: ArticleStatus.AMENDED,
    RelationKind.AMENDS: ArticleStatus.AMENDED,
}

STATUS_BY_ACTION = {
    ValidityAction.AMENDED: ArticleStatus.AMENDED,
    ValidityAction.REPLACED: ArticleStatus.AMENDED,
    ValidityAction.REPEALED: ArticleStatus.REPEALED,
}

BRANCH_REPEALED_BY_NOTE = True

FACT_COUNTERS = (
    "facts_applied_amended",
    "facts_applied_repealed",
    "facts_discordant",
    "facts_future",
    "facts_informative",
    "facts_repealed_partial",
    "facts_repealed_conditioned",
    "facts_repealed_plural_subject",
    "facts_repealed_row_with_foreign_text",
    "facts_repealed_branch_off",
    "facts_on_repealed",
)

IDS_BATCH = 5000

RelationKey = tuple[int, int, RelationKind]


@dataclass(frozen=True)
class ResolutionResult:
    created: int
    absent_law: int
    articles_not_found: int
    law_without_text: int
    supported: frozenset[RelationKey]


def resolve_references(
    session: Session,
    origin_article: Article,
    references: list[LegalReference],
    date_value: date | None,
) -> ResolutionResult:
    created = 0
    absent_law = 0
    articles_not_found = 0
    law_without_text = 0

    rows: dict[tuple[int, int, RelationKind], dict] = {}

    for reference in references:
        destination_law = session.scalar(
            select(Law).where(
                Law.kind == normalize_law_kind(reference.law_kind),
                Law.number == normalize_law_number(reference.law_number),
            )
        )
        if destination_law is None:
            absent_law += 1
            continue

        if not destination_law.articles:
            law_without_text += 1
            continue

        if reference.scope == "norma_completa":
            destinations = list(destination_law.articles)
        else:
            by_number = {a.number: a for a in destination_law.articles}
            destinations = [by_number[n] for n in reference.articles if n in by_number]
            articles_not_found += sum(1 for n in reference.articles if n not in by_number)

        for destination in destinations:
            if destination.id == origin_article.id:
                continue
            rows.setdefault(
                (origin_article.id, destination.id, reference.kind),
                {
                    "source_article_id": origin_article.id,
                    "destination_article_id": destination.id,
                    "kind": reference.kind,
                    "date_value": date_value,
                },
            )

    if rows:
        inserted = session.execute(
            pg_insert(Relation)
            .values(list(rows.values()))
            .on_conflict_do_nothing(
                index_elements=["origen_articulo_id", "destino_articulo_id", "tipo"]
            )
            .returning(Relation.id)
        ).all()
        created = len(inserted)

    return ResolutionResult(
        created=created,
        absent_law=absent_law,
        articles_not_found=articles_not_found,
        law_without_text=law_without_text,
        supported=frozenset(rows),
    )


def count_unsupported(session: Session, supported: set[RelationKey]) -> int:
    keys = session.execute(
        select(Relation.source_article_id, Relation.destination_article_id, Relation.kind)
    )
    return sum(1 for key in keys if tuple(key) not in supported)


def empty_relations(session: Session) -> int:
    total = session.scalar(select(func.count()).select_from(Relation)) or 0
    session.execute(delete(Relation))
    return total


def _row_ordinal(number: str) -> str:
    prefix, separator, rest = number.partition("-")
    if separator and prefix in PREFIXES_OF_PROVISION:
        return rest
    return number


@dataclass(frozen=True)
class RowRisks:
    with_foreign_text: frozenset[int]
    with_plural_without_row: frozenset[int]

    @classmethod
    def from_the_database(cls, session: Session) -> "RowRisks":
        numbers_by_law: dict[int, set[str]] = {}
        ordinals_by_law: dict[int, set[str]] = {}
        for law_id, number in session.execute(select(Article.law_id, Article.number)):
            numbers_by_law.setdefault(law_id, set()).add(number)
            ordinals_by_law.setdefault(law_id, set()).add(_row_ordinal(number))

        with_foreign: set[int] = set()
        with_plural: set[int] = set()
        rows = session.execute(select(Article.id, Article.law_id, Article.text))
        for article_id, law_id, text in rows:
            own_ones = numbers_by_law.get(law_id, frozenset())
            foreign_ones = any(
                foreign_one not in own_ones for foreign_one in invisible_heading_numbers(text)
            ) or any(
                foreign_one not in ordinals_by_law.get(law_id, frozenset())
                for foreign_one in ordinals_of_inner_provisions(text)
            )
            if foreign_ones:
                with_foreign.add(article_id)
            if any(foreign_one not in own_ones for foreign_one in plural_block_numbers(text)):
                with_plural.add(article_id)
        return cls(
            with_foreign_text=frozenset(with_foreign),
            with_plural_without_row=frozenset(with_plural),
        )


SCOPES_NAMING_THE_ROW = frozenset({FactScope.FULL_ARTICLE, FactScope.CHAPTER_AND_ARTICLES})


def rejected_repeal_cause(fact: ValidityFact, risks: RowRisks) -> str | None:
    if fact.scope not in SCOPES_NAMING_THE_ROW:
        return "facts_repealed_partial"
    if fact.condition is not None:
        return "facts_repealed_conditioned"
    if plural_subject(fact.ambit) and fact.article_id in risks.with_plural_without_row:
        return "facts_repealed_plural_subject"
    if fact.article_id in risks.with_foreign_text:
        return "facts_repealed_row_with_foreign_text"
    if not BRANCH_REPEALED_BY_NOTE:
        return "facts_repealed_branch_off"
    return None


def census_repeals(session: Session) -> dict[str, int]:
    tally = dict.fromkeys(
        (
            "declared_rows",
            "facts_repealed_partial",
            "facts_repealed_conditioned",
            "facts_repealed_plural_subject",
            "facts_repealed_row_with_foreign_text",
            "facts_repealed_branch_off",
            "applicable",
        ),
        0,
    )
    risks = RowRisks.from_the_database(session)
    facts = session.scalars(
        select(ValidityFact).where(ValidityFact.action == ValidityAction.REPEALED)
    )
    for fact in facts:
        tally["declared_rows"] += 1
        cause = rejected_repeal_cause(fact, risks)
        tally["applicable" if cause is None else cause] += 1
    return tally


def _apply_facts(
    session: Session,
    today: date,
    status_by_article: dict[int, ArticleStatus],
) -> tuple[dict[str, int], dict[int, date], dict[int, date]]:
    rows = session.execute(
        select(ValidityFact, Article.number).join(Article, Article.id == ValidityFact.article_id)
    ).all()

    tally = dict.fromkeys(FACT_COUNTERS, 0)
    risks = RowRisks.from_the_database(session)
    survivors: dict[int, list[tuple[ValidityFact, ArticleStatus]]] = {}

    for fact, number in rows:
        if fact.declared_article is not None and fact.declared_article != number:
            tally["facts_discordant"] += 1
            continue

        # Una derogación futura todavía no cuenta.
        if fact.date_value is not None and fact.date_value > today:
            tally["facts_future"] += 1
            continue

        new_one = STATUS_BY_ACTION.get(fact.action)
        if new_one is None:
            tally["facts_informative"] += 1
            continue

        if new_one is ArticleStatus.REPEALED:
            cause = rejected_repeal_cause(fact, risks)
            if cause is not None:
                tally[cause] += 1
                continue

        survivors.setdefault(fact.article_id, []).append((fact, new_one))

    since_by_article: dict[int, date] = {}
    until_by_article: dict[int, date] = {}

    for article_id, facts in survivors.items():
        # Nada revive un artículo derogado.
        if status_by_article.get(article_id) is ArticleStatus.REPEALED:
            tally["facts_on_repealed"] += len(facts)
            continue

        repeals = [h for h, status in facts if status is ArticleStatus.REPEALED]
        if repeals:
            status_by_article[article_id] = ArticleStatus.REPEALED
            tally["facts_applied_repealed"] += len(repeals)
            tally["facts_on_repealed"] += len(facts) - len(repeals)
            dates = [h.date_value for h in repeals if h.date_value is not None]
            if dates:
                until_by_article[article_id] = min(dates)
            continue

        status_by_article[article_id] = ArticleStatus.AMENDED
        tally["facts_applied_amended"] += len(facts)
        dates = [h.date_value for h, _ in facts if h.date_value is not None]
        if dates:
            since_by_article[article_id] = max(dates)

    tally["facts"] = len(rows)
    tally["facts_with_declared_number"] = sum(
        1 for fact, _ in rows if fact.declared_article is not None
    )
    return tally, since_by_article, until_by_article


def recompute_statuses(session: Session) -> dict[str, int]:
    session.execute(
        update(Article).values(
            status=ArticleStatus.IN_FORCE,
            in_force_from=None,
            in_force_until=None,
        )
    )

    # Fecha local: la vigencia se cuenta en días de Perú.
    today = date.today()  # noqa: DTZ011
    relations = session.scalars(select(Relation)).all()

    status_by_article: dict[int, ArticleStatus] = {}
    for relation in relations:
        new_one = PRIORITY.get(relation.kind)
        if new_one is None:
            continue
        if relation.date_value is not None and relation.date_value > today:
            continue
        current = status_by_article.get(relation.destination_article_id)
        if current == ArticleStatus.REPEALED:
            continue
        status_by_article[relation.destination_article_id] = new_one

    tally, since_by_article, until_by_article = _apply_facts(session, today, status_by_article)

    ids_by_values: dict[tuple[ArticleStatus, date | None, date | None], list[int]] = {}
    for article_id, status in status_by_article.items():
        key = (
            status,
            since_by_article.get(article_id),
            until_by_article.get(article_id),
        )
        ids_by_values.setdefault(key, []).append(article_id)

    articles_by_status: dict[ArticleStatus, int] = {}
    for (status, since, until), ids in ids_by_values.items():
        articles_by_status[status] = articles_by_status.get(status, 0) + len(ids)
        for beginning in range(0, len(ids), IDS_BATCH):
            session.execute(
                update(Article)
                .where(Article.id.in_(ids[beginning : beginning + IDS_BATCH]))
                .values(
                    status=status,
                    in_force_from=since,
                    in_force_until=until,
                )
            )

    return {
        ArticleStatus.REPEALED.value: articles_by_status.get(ArticleStatus.REPEALED, 0),
        ArticleStatus.AMENDED.value: articles_by_status.get(ArticleStatus.AMENDED, 0),
        **tally,
    }
