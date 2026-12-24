"""Las órdenes `leyes …`."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import typer
from sqlalchemy import delete, func, or_, select
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session, object_session

from leyes_pe.catalog.spij_csv import URL_CSV_SPIJ, parse_spij_csv, synchronize_catalog
from leyes_pe.config import Config
from leyes_pe.db.base import create_engine_for, create_session_factory
from leyes_pe.db.models import (
    TEXT_SURFACES,
    Article,
    ArticleStatus,
    BillLaw,
    CitedProvision,
    DiscardByClash,
    DiscardCategory,
    FactScope,
    Law,
    Relation,
    TextStatus,
    User,
    ValidityAction,
    ValidityFact,
)
from leyes_pe.diagnostics import DEEP_SAMPLE, Verdict
from leyes_pe.indexing.full_text import (
    NAME_KEYS,
    refresh_index,
    search_text,
)
from leyes_pe.ingestion import antecedents
from leyes_pe.ingestion.antecedents import AntecedentNotApplicable, Reproductions
from leyes_pe.ingestion.approving import split_off_the_annex, split_off_the_approving
from leyes_pe.ingestion.article_body import ParsedArticle, parse_article_body
from leyes_pe.ingestion.client import Download, DownloadResult, IngestionClient
from leyes_pe.ingestion.compendium import ParsedLaw, split_laws
from leyes_pe.ingestion.cover import (
    DeclaredLaw,
    extract_consolidation_date,
    identify_declared_laws,
)
from leyes_pe.ingestion.pdf import InvalidPdf, PdfWithoutText, extract_text
from leyes_pe.ingestion.provisions import detect_partial
from leyes_pe.validity import graph
from leyes_pe.validity.detector import detect_references
from leyes_pe.validity.graph import (
    RelationKey,
    census_repeals,
    count_unsupported,
    empty_relations,
    recompute_statuses,
    resolve_references,
)
from leyes_pe.validity.notes import (
    MarkCause,
    census_marks,
    extract_notes,
    trace_of_date,
)

app = typer.Typer(help="Corpus normativo peruano")

DOCUMENT_URL = "https://diariooficial.elperuano.pe/Normas/obtenerDocumento?idNorma={id}"

EXCERPT_LENGTH = 160

OWN_ENGINE_KEY = "leyes_pe.cli.engine_propio"

SQLSTATE_UNDEFINED_TABLE = "42P01"


def _open_session() -> Session:
    engine = create_engine_for()
    session = create_session_factory(engine)()
    session.info[OWN_ENGINE_KEY] = engine
    return session


@contextmanager
def _session() -> Iterator[Session]:
    session = _open_session()
    try:
        yield session
    except ProgrammingError as error:
        if getattr(error.orig, "sqlstate", None) != SQLSTATE_UNDEFINED_TABLE:
            raise
        typer.echo(
            "La base de datos no está inicializada (falta alguna tabla del esquema). "
            "Ejecuta `alembic upgrade head` y vuelve a intentarlo."
        )
        raise typer.Exit(1) from error
    finally:
        engine = session.info.pop(OWN_ENGINE_KEY, None)
        if engine is not None:
            session.close()
            engine.dispose()


def _client() -> IngestionClient:
    config = Config()
    return IngestionClient(
        cache_dir=config.ingestion_cache_dir,
        rate_limit_sec=config.ingestion_rate_limit_sec,
        user_agent=config.ingestion_user_agent,
    )


def _relations(quantity: int) -> str:
    return "1 relación" if quantity == 1 else f"{quantity} relaciones"


SINCE_BY_DEFAULT = 1
UNTIL_BY_DEFAULT = 50


def _parse_ids(raw: str) -> list[int]:
    ids: list[int] = []
    seen: set[int] = set()
    duplicates: list[int] = []
    unreadable: list[str] = []

    for chunk in raw.split(","):
        clean_one = chunk.strip()
        if not clean_one:
            continue
        try:
            external_id = int(clean_one)
        except ValueError:
            unreadable.append(clean_one)
            continue
        if external_id in seen:
            duplicates.append(external_id)
            continue
        seen.add(external_id)
        ids.append(external_id)

    if unreadable:
        typer.echo(
            "--ids solo admite identificadores numéricos separados por comas. "
            f"No son números: {', '.join(unreadable)}"
        )
        raise typer.Exit(2)
    if not ids:
        typer.echo("--ids no trae ningún identificador.")
        raise typer.Exit(2)
    if duplicates:
        detail = ", ".join(str(i) for i in sorted(set(duplicates)))
        typer.echo(
            f"--ids trae {len(duplicates)} repeticiones que se ignoran. "
            f"Identificadores duplicados: {detail}"
        )

    return ids


def _documents_to_walk(ids: str | None, since: int | None, until: int | None) -> list[int]:
    if ids is not None:
        rank = [
            option
            for option, value in (("--desde", since), ("--hasta", until))
            if value is not None
        ]
        if rank:
            typer.echo(
                f"--ids y el rango contiguo son excluyentes, y se han pasado los dos: "
                f"--ids junto a {' y '.join(rank)}."
            )
            typer.echo(
                "  Usa --ids para una lista de identificadores dispersos, o "
                f"--desde/--hasta para un rango. Por defecto el rango es "
                f"{SINCE_BY_DEFAULT}..{UNTIL_BY_DEFAULT}."
            )
            raise typer.Exit(2)
        return _parse_ids(ids)

    first = SINCE_BY_DEFAULT if since is None else since
    last = UNTIL_BY_DEFAULT if until is None else until
    return list(range(first, last + 1))


def _trim(text: str) -> str:
    flat = " ".join(text.split())
    if len(flat) <= EXCERPT_LENGTH:
        return flat
    return f"{flat[:EXCERPT_LENGTH].rstrip()}..."


@dataclass(frozen=True)
class DiscardsByNumber:
    index: int = 0
    lost: int = 0
    unclassified: int = 0

    @property
    def total(self) -> int:
        return self.index + self.lost + self.unclassified

    @property
    def loss_or_doubt(self) -> int:
        return self.lost + self.unclassified

    def __add__(self, other: DiscardsByNumber) -> DiscardsByNumber:
        return DiscardsByNumber(
            index=self.index + other.index,
            lost=self.lost + other.lost,
            unclassified=self.unclassified + other.unclassified,
        )


@dataclass(frozen=True)
class KeptCitations:
    with_origin: int = 0
    in_catalog: int = 0
    from_the_backup: int = 0
    without_resolvable_identity: int = 0

    @property
    def total(self) -> int:
        return self.with_origin + self.from_the_backup + self.without_resolvable_identity

    def __add__(self, other: KeptCitations) -> KeptCitations:
        return KeptCitations(
            with_origin=self.with_origin + other.with_origin,
            in_catalog=self.in_catalog + other.in_catalog,
            from_the_backup=self.from_the_backup + other.from_the_backup,
            without_resolvable_identity=self.without_resolvable_identity
            + other.without_resolvable_identity,
        )


MAXIMUM_CAPTION_LENGTH: int = Article.__table__.c.epigrafe.type.length


def _section_names(hierarchy: Mapping[str, str] | None) -> frozenset[str]:
    if not hierarchy:
        return frozenset()
    return frozenset(value for key, value in hierarchy.items() if key in NAME_KEYS)


@dataclass(frozen=True)
class LawVocabulary:
    articles: int = 0
    with_name: int = 0
    with_caption: int = 0
    with_both_of_them: int = 0
    skipped_by_duplicate: int = 0
    skipped_by_length: int = 0
    only_change_the_text: int = 0

    @property
    def with_vocabulary(self) -> int:
        return self.with_name + self.with_caption - self.with_both_of_them

    @property
    def to_recompute(self) -> int:
        return self.with_vocabulary + self.only_change_the_text

    @property
    def written(self) -> int:
        return self.with_name + self.with_caption

    @property
    def skipped(self) -> int:
        return self.skipped_by_duplicate + self.skipped_by_length

    @property
    def found(self) -> int:
        return self.written + self.skipped

    def __add__(self, other: LawVocabulary) -> LawVocabulary:
        return LawVocabulary(
            articles=self.articles + other.articles,
            with_name=self.with_name + other.with_name,
            with_caption=self.with_caption + other.with_caption,
            with_both_of_them=self.with_both_of_them + other.with_both_of_them,
            skipped_by_duplicate=self.skipped_by_duplicate + other.skipped_by_duplicate,
            skipped_by_length=self.skipped_by_length + other.skipped_by_length,
            only_change_the_text=self.only_change_the_text + other.only_change_the_text,
        )


PATTERN_PAGE_FURNITURE = re.compile(
    r"\d*\s*Inicio\s+NORMAS\s+LEGALES\s+ACTUALIZADAS.*", re.IGNORECASE | re.DOTALL
)

PATTERN_ARABIC_NUMBER = re.compile(r"(\d+)(?:-[A-Za-zÑñ])?")

CAPTION_LENGTH = 200

MINIMUM_INDEX_HEADINGS = 5

PATTERN_END_OF_SENTENCE = re.compile(r"[.;:!?]")

NOTE_MARK = "(*)"


def _body_key(text: str) -> str:
    flat = re.sub(r"\s+", " ", unicodedata.normalize("NFC", text)).strip().lower()
    flat = PATTERN_PAGE_FURNITURE.sub("", flat)
    flat = re.sub(r"-\s+", "", flat)
    without_accents = "".join(
        c for c in unicodedata.normalize("NFD", flat) if unicodedata.category(c) != "Mn"
    )
    return re.sub(r"[^a-z0-9]+", "", without_accents)


def _positions_in_index_run(parsed_articles: list[ParsedArticle]) -> set[int]:
    inside: set[int] = set()
    beginning = 0
    while beginning < len(parsed_articles):
        end = beginning
        previous: int | None = None
        while end < len(parsed_articles) and len(parsed_articles[end].text) < CAPTION_LENGTH:
            match = PATTERN_ARABIC_NUMBER.fullmatch(parsed_articles[end].number)
            if match is not None:
                value = int(match.group(1))
                if previous is not None and value <= previous:
                    break
                previous = value
            end += 1
        if end - beginning >= MINIMUM_INDEX_HEADINGS:
            inside.update(range(beginning, end))
        beginning = max(end, beginning + 1)
    return inside


def _is_bare_caption(text: str) -> bool:
    return PATTERN_END_OF_SENTENCE.search(text) is None and NOTE_MARK not in text


def _orphan_captions(
    parsed_articles: list[ParsedArticle], chosen_ones: list[ParsedArticle]
) -> list[str]:
    winners = {id(parsed) for parsed in chosen_ones}
    in_round = _positions_in_index_run(parsed_articles)
    return [
        parsed.number
        for position, parsed in enumerate(parsed_articles)
        if position in in_round and id(parsed) in winners and _is_bare_caption(parsed.text)
    ]


DEFAULT_CRITERION = "referencias_y_longitud"


def _best_by_number(
    parsed_articles: list[ParsedArticle],
) -> tuple[list[ParsedArticle], list[ParsedArticle], list[tuple[DiscardCategory, ParsedArticle]]]:
    citations = [parsed for parsed in parsed_articles if parsed.cited]
    own_ones = [parsed for parsed in parsed_articles if not parsed.cited]

    groups: dict[str, list[int]] = {}
    for position, parsed in enumerate(own_ones):
        groups.setdefault(parsed.number, []).append(position)

    def _rank(position: int) -> tuple[int, int]:
        parsed = own_ones[position]
        return (1 if detect_references(parsed.text) else 0, len(parsed.text))

    has_duplicates = any(len(positions) > 1 for positions in groups.values())
    in_round = _positions_in_index_run(own_ones) if has_duplicates else set()

    chosen_ones: list[ParsedArticle] = []
    losers: list[tuple[DiscardCategory, ParsedArticle]] = []
    for positions in groups.values():
        if len(positions) == 1:
            chosen_ones.append(own_ones[positions[0]])
            continue
        winner = max(positions, key=_rank)
        winning_key = _body_key(own_ones[winner].text)
        for position in positions:
            if position == winner:
                continue
            key = _body_key(own_ones[position].text)
            if key and key != winning_key and winning_key.startswith(key):
                category = DiscardCategory.INDEX
            elif position in in_round:
                category = DiscardCategory.UNCLASSIFIED
            else:
                category = DiscardCategory.LOST
            losers.append((category, own_ones[position]))
        chosen_ones.append(own_ones[winner])

    return chosen_ones, citations, losers


def _vocabulary_taken_by_the_discard(
    parsed_articles: list[ParsedArticle], chosen_ones: list[ParsedArticle]
) -> int:
    winners = {id(parsed) for parsed in chosen_ones}
    winner_of = {parsed.number: parsed for parsed in chosen_ones}
    skipped = 0
    for parsed in parsed_articles:
        if id(parsed) in winners:
            continue
        winner = winner_of[parsed.number]
        names = _section_names(parsed.hierarchy)
        if names and not names <= _section_names(winner.hierarchy):
            skipped += 1
        if parsed.caption is not None and parsed.caption != winner.caption:
            skipped += 1
    return skipped


def _write_the_citations(
    law: Law, citations: Sequence[ParsedArticle], *, provenance: dict
) -> KeptCitations:
    session = object_session(law)
    if law.id is not None:
        session.execute(delete(CitedProvision).where(CitedProvision.law_id == law.id))

    kept = KeptCitations()
    for citation in citations:
        origin_id = None
        origin_kind = origin_number = None
        if citation.origin is not None and citation.reliable_origin:
            origin_id = session.scalar(
                select(Law.id).where(
                    Law.kind == citation.origin[0], Law.number == citation.origin[1]
                )
            )
            if origin_id is None:
                origin_kind, origin_number = citation.origin
            kept += KeptCitations(with_origin=1, in_catalog=1 if origin_id is not None else 0)
        elif citation.origin is not None:
            kept += KeptCitations(from_the_backup=1)
        else:
            kept += KeptCitations(without_resolvable_identity=1)

        session.add(
            CitedProvision(
                law=law,
                cited_number=citation.number,
                text=citation.text,
                caption=citation.caption,
                hierarchy=citation.hierarchy or None,
                order=citation.order,
                partial=detect_partial(citation.text),
                origin_law_id=origin_id,
                origin_kind=origin_kind,
                origin_number=origin_number,
                provenance=provenance,
            )
        )
    return kept


def _write_the_discards(
    law: Law,
    losers: Sequence[tuple[DiscardCategory, ParsedArticle]],
    *,
    criterion: str,
) -> None:
    session = object_session(law)
    if law.id is not None:
        session.execute(delete(DiscardByClash).where(DiscardByClash.law_id == law.id))

    for category, loser in losers:
        session.add(
            DiscardByClash(
                law=law,
                number=loser.number,
                text=loser.text,
                hierarchy=loser.hierarchy or None,
                order=loser.order,
                caption=loser.caption,
                category=category,
                criterion=criterion,
            )
        )


@dataclass(frozen=True)
class SynchronizationResult:
    new: int
    updated_ones: int
    removed_ones: int
    discards: DiscardsByNumber
    vocabulary: LawVocabulary
    orphan_captions: list[str]
    citations: KeptCitations


def _synchronize_article_body(
    law: Law, parsed_articles: list[ParsedArticle], *, provenance: dict
) -> SynchronizationResult:
    existing = {article.number: article for article in law.articles}
    new = 0
    updated_ones = 0

    chosen_ones, citations, losers = _best_by_number(parsed_articles)
    seen = {parsed.number for parsed in chosen_ones}

    kept = _write_the_citations(law, citations, provenance=provenance)

    _write_the_discards(law, losers, criterion=DEFAULT_CRITERION)

    discarded = DiscardsByNumber(
        index=sum(1 for category, _ in losers if category == DiscardCategory.INDEX),
        lost=sum(1 for category, _ in losers if category == DiscardCategory.LOST),
        unclassified=sum(1 for category, _ in losers if category == DiscardCategory.UNCLASSIFIED),
    )

    set_aside = {id(citation) for citation in citations}
    own_ones = [parsed for parsed in parsed_articles if id(parsed) not in set_aside]

    with_name = 0
    with_caption = 0
    with_both_of_them = 0
    skipped_by_length = 0
    only_change_the_text = 0

    for parsed in chosen_ones:
        caption = parsed.caption
        if caption is not None and len(caption) > MAXIMUM_CAPTION_LENGTH:
            caption = None
            skipped_by_length += 1
        names = _section_names(parsed.hierarchy)
        with_name += 1 if names else 0
        with_caption += 1 if caption else 0
        with_both_of_them += 1 if names and caption else 0

        article = existing.get(parsed.number)
        if article is None:
            law.articles.append(
                Article(
                    number=parsed.number,
                    text=parsed.text,
                    hierarchy=parsed.hierarchy,
                    caption=caption,
                    order=parsed.order,
                    provenance=provenance,
                )
            )
            new += 1
        else:
            if article.text != parsed.text and not (names or caption):
                only_change_the_text += 1
            article.text = parsed.text
            article.hierarchy = parsed.hierarchy
            article.caption = caption
            article.order = parsed.order
            article.provenance = provenance
            updated_ones += 1

    leftovers = [article for number, article in existing.items() if number not in seen]
    for article in leftovers:
        law.articles.remove(article)

    vocabulary = LawVocabulary(
        articles=len(chosen_ones),
        with_name=with_name,
        with_caption=with_caption,
        with_both_of_them=with_both_of_them,
        skipped_by_duplicate=_vocabulary_taken_by_the_discard(own_ones, chosen_ones),
        skipped_by_length=skipped_by_length,
        only_change_the_text=only_change_the_text,
    )

    return SynchronizationResult(
        new=new,
        updated_ones=updated_ones,
        removed_ones=len(leftovers),
        discards=discarded,
        vocabulary=vocabulary,
        orphan_captions=_orphan_captions(own_ones, chosen_ones),
        citations=kept,
    )


FURNITURE = {"NORMAS LEGALES ACTUALIZADAS", "INICIO", "TABLA DE CONTENIDO", "EDITORA PERU"}

UNIDENTIFIED_KIND = "NO IDENTIFICADA"


@dataclass(frozen=True)
class RemovedOrphan:
    law_id: int
    label: str
    articles: int
    facts: int


@dataclass(frozen=True)
class KeptOrphan:
    law_id: int
    label: str
    reason: str


def _is_citable(law: Law) -> bool:
    return law.kind != UNIDENTIFIED_KIND


def _classify_orphan_identities(
    session: Session,
    orphans: Sequence[Law],
    produced: Sequence[Law],
) -> tuple[list[RemovedOrphan], list[KeptOrphan]]:
    removed: list[RemovedOrphan] = []
    kept: list[KeptOrphan] = []

    def pairs(laws: Sequence[Law]) -> set[tuple[str, str]]:
        return {(a.number, a.text) for n in laws for a in n.articles}

    coverage = pairs(produced)
    citable_coverage = pairs([n for n in produced if _is_citable(n)])

    for old in orphans:
        label = f"{old.kind} {old.number}"
        its_own = pairs([old])

        if not its_own:
            kept.append(
                KeptOrphan(
                    old.id,
                    label,
                    "no tiene articulado: no hay nada que comparar, y una comparación "
                    "vacía sale cierta sin haber comprobado nada",
                )
            )
            continue

        missing = its_own - coverage
        if missing:
            kept.append(
                KeptOrphan(
                    old.id,
                    label,
                    f"{len(missing)} de sus {len(its_own)} artículos guardan un texto que "
                    "ninguna identidad que este documento produce hoy tiene",
                )
            )
            continue

        if _is_citable(old) and its_own - citable_coverage:
            kept.append(
                KeptOrphan(
                    old.id,
                    label,
                    "es citable y su texto solo está duplicado bajo una identidad NO "
                    "IDENTIFICADA: retirarla cambiaría texto citable por texto que "
                    "ninguna cláusula derogatoria puede nombrar",
                )
            )
            continue

        if old.grouping is not None or old.sector is not None or old.publication_date is not None:
            kept.append(
                KeptOrphan(
                    old.id,
                    label,
                    "trae metadatos del catálogo del SPIJ (agrupación, sector o fecha de "
                    "publicación) que ningún reparseo reconstruye: sobra su articulado, "
                    "no su identidad",
                )
            )
            continue

        ids = [a.id for a in old.articles]
        edges = session.scalar(
            select(func.count())
            .select_from(Relation)
            .where(
                or_(
                    Relation.source_article_id.in_(ids),
                    Relation.destination_article_id.in_(ids),
                )
            )
        )
        if edges:
            kept.append(
                KeptOrphan(
                    old.id,
                    label,
                    f"{_relations(edges)} de vigencia apuntan a sus artículos y se "
                    "irían por cascada; no se pueden reconstruir desde el texto de ésta",
                )
            )
            continue

        bills = session.scalar(
            select(func.count()).select_from(BillLaw).where(BillLaw.law_id == old.id)
        )
        if bills:
            kept.append(
                KeptOrphan(
                    old.id,
                    label,
                    f"{bills} filas de `norma_proyecto` cuelgan de ella",
                )
            )
            continue

        lost_facts = (
            session.scalar(
                select(func.count())
                .select_from(ValidityFact)
                .where(ValidityFact.article_id.in_(ids))
            )
            or 0
        )
        removed.append(RemovedOrphan(old.id, label, len(ids), lost_facts))

    return removed, kept


def _remove_orphan_identities(
    session: Session,
    orphans: Sequence[Law],
    produced: Sequence[Law],
) -> tuple[list[RemovedOrphan], list[KeptOrphan]]:
    removed, kept = _classify_orphan_identities(session, orphans, produced)
    by_id = {n.id: n for n in orphans}
    for removed_row in removed:
        session.delete(by_id[removed_row.law_id])
    return removed, kept


def _keeps_its_text(law: Law, external_id: int, incoming_date: date | None) -> bool:
    if law.text_status != TextStatus.AVAILABLE:
        return False
    if law.external_document_id is None or law.external_document_id == external_id:
        return False
    if incoming_date is None:
        return True
    if law.consolidation_date is None:
        return False
    return law.consolidation_date >= incoming_date


def _summary(part: ParsedLaw) -> str:
    for line in part.text.splitlines():
        clean = line.strip()
        if not clean or clean.upper() in FURNITURE or clean.isdigit():
            continue
        return clean[:500]
    return "Sin titulo"


def _group_by_identity(
    parts: Sequence[ParsedLaw], external_id: int
) -> list[tuple[tuple[str, str], list[ParsedLaw]]]:
    groups: list[tuple[tuple[str, str], list[ParsedLaw]]] = []
    position_of: dict[tuple[str, str], int] = {}

    for index, part in enumerate(parts):
        if part.kind is None or part.number is None:
            groups.append(((UNIDENTIFIED_KIND, f"EP-{external_id}-{index}"), [part]))
            continue
        key = (part.kind, part.number)
        if key in position_of:
            groups[position_of[key]][1].append(part)
            continue
        position_of[key] = len(groups)
        groups.append((key, [part]))

    return groups


def _group_article_body(group: Sequence[ParsedLaw]) -> list[ParsedArticle]:
    parsed_articles: list[ParsedArticle] = []
    for part in group:
        articles = parse_article_body(part.text)
        if part.number_prefix is None:
            articles = split_off_the_annex(split_off_the_approving(articles))
        for article in articles:
            number = (
                article.number
                if part.number_prefix is None
                else f"{part.number_prefix}-{article.number}"
            )
            parsed_articles.append(replace(article, number=number, order=len(parsed_articles)))
    return parsed_articles


def _check_declared_consequence(
    reproductions: Reproductions | None,
    article_body: Mapping[tuple[str, str], list[ParsedArticle]],
) -> None:
    if reproductions is None:
        return

    for declared in reproductions.hosts:
        numbers = [a.number for a in article_body.get(declared.identity, [])]
        repeated = sorted({n for n in numbers if numbers.count(n) > 1})
        if repeated:
            raise AntecedentNotApplicable(
                f"documento {reproductions.document}: {declared.kind} "
                f"{declared.number} tiene los números {repeated} repetidos. Con la "
                "declaración aplicada no puede haber ninguno: o el prefijo "
                f"{declared.promulgation_prefix!r} no se aplicó, o el reparto cambió"
            )
        missing = [n for n in declared.expected_promulgations if n not in set(numbers)]
        if missing:
            raise AntecedentNotApplicable(
                f"documento {reproductions.document}: {declared.kind} "
                f"{declared.number} no trae {missing}, que es lo que el prefijo "
                f"{declared.promulgation_prefix!r} tiene que producir"
            )

    for antecedent in reproductions.antecedents:
        own_ones = len(article_body.get(antecedent.identity, []))
        if own_ones != antecedent.own_article_body:
            raise AntecedentNotApplicable(
                f"documento {reproductions.document}: {antecedent.kind} "
                f"{antecedent.number} parsea {own_ones} artículos propios y la declaración "
                f"dice {antecedent.own_article_body}. `compendio` cuenta sobre el texto "
                "crudo y esto sobre el normalizado (NFC, espacios duros, ligaduras): si "
                "los dos no dan lo mismo, el antecedente se lleva una fila que la "
                f"declaración manda retirar. Razón declarada: {antecedent.rationale}"
            )


@dataclass(frozen=True)
class _Distribution:
    groups: list[tuple[tuple[str, str], list[ParsedLaw]]]
    article_body: dict[tuple[str, str], list[ParsedArticle]]
    merged: list[tuple[tuple[str, str], int]]
    without_explaining: list[tuple[tuple[str, str], int]]


def _distribute(
    text: str,
    declared_rows: list[DeclaredLaw],
    reproductions: Reproductions | None,
    external_id: int,
) -> _Distribution:
    parts = split_laws(text, declared_rows, reproductions)
    groups = _group_by_identity(parts, external_id)
    article_body = {key: _group_article_body(group) for key, group in groups}
    _check_declared_consequence(reproductions, article_body)

    merged = [(key, len(group)) for key, group in groups if len(group) > 1]
    explained = {h.identity for h in reproductions.hosts} if reproductions is not None else set()
    without_explaining = [(key, n) for key, n in merged if key not in explained]
    return _Distribution(groups, article_body, merged, without_explaining)


@app.command("catalogo", help="Descarga el catálogo de normas del SPIJ y actualiza la tabla.")
def catalog() -> None:
    with _client() as client:
        # El SPIJ actualiza el archivo sin cambiar la dirección: la caché quedaría vieja.
        content = client.fetch(URL_CSV_SPIJ, force=True)

    records = parse_spij_csv(content)
    typer.echo(f"Registros leídos del CSV: {len(records)}")

    with _session() as session:
        created, updated = synchronize_catalog(session, records)
        session.commit()

    typer.echo(f"Normas creadas: {created}, actualizadas: {updated}")


def _mark(date_value: date | None) -> str:
    return "sin marca" if date_value is None else date_value.isoformat()


def _report_source(
    *,
    targets: int,
    already_ingested: int,
    without_bytes: int,
    source: dict[DownloadResult, int],
    reconsolidated: list[tuple[int, date | None, date | None]],
) -> None:
    with_bytes = sum(source.values())
    total = already_ingested + without_bytes + with_bytes
    typer.echo(f"\nDe dónde salieron los bytes: {with_bytes} documentos con bytes en la mano")
    for label, result in (
        ("no se volvieron a pedir, se sirvió la caché:", DownloadResult.CACHE),
        ("se pidieron y vinieron IGUALES a lo cacheado:", DownloadResult.EQUAL),
        ("se pidieron y vinieron DISTINTOS:", DownloadResult.DIFFERENT),
        ("se pidieron por primera vez, no había caché:", DownloadResult.NEW),
    ):
        typer.echo(f"  {label:<48} {source[result]}")
    typer.echo(
        f"  cuadre: {already_ingested} omitidos + {without_bytes} sin bytes + {with_bytes} con bytes "
        f"= {total} de {targets} recorridos"
        f"    {'CUADRA' if total == targets else 'NO CUADRA'}"
    )
    typer.echo(
        "  «no se volvieron a pedir» NO es «no han cambiado»: de esos documentos esta "
        "pasada no sabe nada, sirvió los bytes de la última descarga."
    )

    if reconsolidated:
        typer.echo(
            f"\nDocumentos cuyos bytes CAMBIARON desde la última descarga: {len(reconsolidated)}"
        )
        for external_id, before, now in reconsolidated[:20]:
            note = "la marca ACTUALIZADA no se mueve" if before == now else "reconsolidado"
            typer.echo(
                f"  id={external_id}: consolidación {_mark(before)} -> {_mark(now)}  ({note})"
            )
        if len(reconsolidated) > 20:
            typer.echo(f"  ... y {len(reconsolidated) - 20} más")


UNBALANCED_LAWS_THAT_ARE_NAMED = 10


def _report_vocabulary(
    vocabulary_by_law: Mapping[tuple[str, str], tuple[int, LawVocabulary]],
    articles_in_the_database: int,
) -> None:
    total = LawVocabulary()
    for _, recount in vocabulary_by_law.values():
        total += recount

    typer.echo(
        f"\nArtículos que ganan vocabulario: {total.with_vocabulary} "
        f"de {total.articles} escritos en esta pasada"
    )
    typer.echo(
        f"  con nombre de sección: {total.with_name}     "
        f"con epígrafe: {total.with_caption}     "
        f"con los dos: {total.with_both_of_them}"
    )
    typer.echo(
        f"  y las que solo cambian de texto, sin ganar nada: {total.only_change_the_text}     "
        f"suman {total.to_recompute} con las de arriba, que es lo que `leyes embeber` tiene que "
        "dar en `recalculados`"
    )
    without_looking = articles_in_the_database - total.articles
    if without_looking > 0:
        typer.echo(
            f"  `articulo` tiene {articles_in_the_database} filas, así que esta pasada NO ha mirado "
            f"{without_looking}. En ésas `epigrafe` sigue a NULL desde el ALTER TABLE y ese NULL no "
            "dice «no trae epígrafe», dice «nadie lo ha mirado»: en SQL son el mismo valor y "
            "esta línea es lo único que los separa. Solo `--reingerir` sobre el corpus entero "
            "la cierra."
        )
    else:
        typer.echo(
            f"  No queda ninguna fila sin mirar: `articulo` tiene {articles_in_the_database} y esta "
            "pasada las ha escrito todas, así que un `epigrafe` a NULL ya significa lo que la "
            "columna dice."
        )

    unbalanced = [
        (label, external_id, recount)
        for label, (external_id, recount) in vocabulary_by_law.items()
        if recount.skipped
    ]
    typer.echo(f"Normas donde el recuento NO cuadra y su vocabulario se salta: {len(unbalanced)}")
    if unbalanced:
        typer.echo(
            "  El parseo trae más contextos de los que llegan a la fila, y los que faltan NO "
            "están en el corpus por ninguna otra vía. Se cuentan y se nombran; no se saltan "
            "en silencio."
        )
        worst = sorted(unbalanced, key=lambda row: row[2].skipped, reverse=True)
        for (kind, number), external_id, recount in worst[:UNBALANCED_LAWS_THAT_ARE_NAMED]:
            typer.echo(
                f"    {kind} {number} (id={external_id}): {recount.articles} artículos y "
                f"{recount.found} contextos, de los que se escriben {recount.written}"
            )
            typer.echo(
                f"      {recount.skipped} se saltan: {recount.skipped_by_duplicate} con el "
                f"artículo que pierde el desempate por número repetido, "
                f"{recount.skipped_by_length} por no caber en los "
                f"{MAXIMUM_CAPTION_LENGTH} caracteres de `epigrafe`"
            )
        if len(unbalanced) > UNBALANCED_LAWS_THAT_ARE_NAMED:
            typer.echo(f"    ... y {len(unbalanced) - UNBALANCED_LAWS_THAT_ARE_NAMED} normas más")


@app.command(
    "ingerir", help="Descarga documentos de El Peruano y guarda sus normas, artículo por artículo."
)
def ingest(
    since: int | None = typer.Option(
        None,
        "--desde",
        help=f"Primer id del rango contiguo (por defecto {SINCE_BY_DEFAULT}).",
    ),
    until: int | None = typer.Option(
        None,
        "--hasta",
        help=f"Último id del rango contiguo (por defecto {UNTIL_BY_DEFAULT}).",
    ),
    ids: str | None = typer.Option(
        None,
        "--ids",
        help=(
            "Lista de identificadores separada por comas (--ids 1,2,92,10001). "
            "Excluyente con --desde/--hasta. Se procesan en el orden dado y las "
            "repeticiones se ignoran avisando."
        ),
    ),
    reingest: bool = typer.Option(False, "--reingerir/--no-reingerir"),
    force_download: bool = typer.Option(
        False,
        "--forzar-descarga",
        help=(
            "Vuelve a pedir el documento a El Peruano aunque esté en `data/cache`. Sin "
            "esto, --reingerir reparsea los bytes de la descarga anterior y no puede ver "
            "una reconsolidación."
        ),
    ),
) -> None:
    targets = _documents_to_walk(ids, since, until)
    typer.echo(f"Documentos a recorrer: {len(targets)}")

    documents = 0
    without_text = 0
    invalid = 0
    already_ingested = 0
    without_article_body = 0
    persistence_failures = 0
    reingested_from_source = 0
    reingested_from_cache = 0
    source: dict[DownloadResult, int] = dict.fromkeys(DownloadResult, 0)
    without_bytes = 0
    reconsolidated: list[tuple[int, date | None, date | None]] = []
    identified = 0
    not_identified = 0
    discarded_articles = 0
    discards = DiscardsByNumber()
    citations_by_law: dict[tuple[str, str], KeptCitations] = {}
    orphan_captions: list[tuple[int, str, list[str]]] = []
    laws_with_losses: list[tuple[int, int]] = []
    vocabulary_by_law: dict[tuple[str, str], tuple[int, LawVocabulary]] = {}
    removed_identities: list[tuple[int, RemovedOrphan]] = []
    kept_identities: list[tuple[int, KeptOrphan]] = []
    laws_of_another_document: list[tuple[int, str]] = []
    kept_texts: list[tuple[int, str]] = []
    checked_exceptions: set[int] = set()
    broken_exceptions: list[tuple[int, str, str, date | None, date | None]] = []
    parsing_failures: list[tuple[int, str]] = []
    parsed_documents = 0
    explained_merges = 0
    unexplained_merges = 0
    merges_without_explanation: list[tuple[int, list[tuple[tuple[str, str], int]]]] = []
    antecedents_without_row: list[tuple[int, str, str]] = []

    with _session() as session, _client() as client:
        for external_id in targets:
            url = DOCUMENT_URL.format(id=external_id)
            previous_rows = session.scalars(
                select(Law).where(Law.external_document_id == external_id)
            ).all()

            if any(n.text_status == TextStatus.AVAILABLE for n in previous_rows) and not reingest:
                already_ingested += 1
                continue

            previous_date = next(
                (n.consolidation_date for n in previous_rows if n.consolidation_date is not None),
                None,
            )

            download: Download | None = None
            try:
                download = client.fetch_with_trace(url, force=force_download)
                text = extract_text(download.content)
            except InvalidPdf:
                try:
                    download = client.fetch_with_trace(url, force=True)
                    text = extract_text(download.content)
                except (InvalidPdf, PdfWithoutText) as error:
                    invalid += 1
                    typer.echo(f"  id={external_id}: contenido no utilizable ({error})")
                    continue
                except Exception as error:  # noqa: BLE001
                    typer.echo(f"  id={external_id}: error al redescargar {error}")
                    continue
            except PdfWithoutText:
                without_text += 1
                typer.echo(f"  id={external_id}: sin capa de texto, se omite")
                continue
            except Exception as error:  # noqa: BLE001
                typer.echo(f"  id={external_id}: error {error}")
                continue
            finally:
                if download is None:
                    without_bytes += 1
                else:
                    source[download.result] += 1

            declared_rows = identify_declared_laws(text)
            reproductions = antecedents.document_reproductions(external_id)
            consolidation_date = extract_consolidation_date(text)

            if download.result is DownloadResult.DIFFERENT:
                reconsolidated.append((external_id, previous_date, consolidation_date))

            try:
                distribution = _distribute(text, declared_rows, reproductions, external_id)
            except AntecedentNotApplicable as error:
                rationale = (
                    reproductions.rationale
                    if reproductions is not None
                    else (
                        "ninguna: la excepción salió de un documento SIN declaración escrita, "
                        "que hoy no puede pasar; si aparece esta línea, la guarda que lo "
                        "impedía se ha relajado"
                    )
                )
                broken_exceptions.append(
                    (external_id, str(error), rationale, previous_date, consolidation_date)
                )
                typer.echo(f"  id={external_id}: EXCEPCIÓN DECLARADA NO APLICABLE — {error}")
                continue
            except Exception as error:  # noqa: BLE001
                parsing_failures.append((external_id, f"{type(error).__name__}: {error}"))
                typer.echo(f"  id={external_id}: ERROR AL PARSEAR, no se ingiere — {error}")
                continue
            parsed_documents += 1
            if reproductions is not None:
                checked_exceptions.add(external_id)

            groups = distribution.groups
            article_body = distribution.article_body
            if distribution.without_explaining:
                unexplained_merges += sum(n - 1 for _, n in distribution.without_explaining)
                merges_without_explanation.append((external_id, distribution.without_explaining))
                typer.echo(
                    f"  id={external_id}: FUSIÓN SIN EXPLICAR, no se ingiere: "
                    f"{[f'{t} {n} en {c} fragmentos' for (t, n), c in distribution.without_explaining]}"
                )
                continue
            explained_merges += sum(n - 1 for _, n in distribution.merged)

            new_identities: set[tuple[str, str]] = set()
            produced_laws: list[Law] = []
            document_laws = 0
            kept_from_the_document = 0
            document_vocabulary: dict[tuple[str, str], tuple[int, LawVocabulary]] = {}
            document_citations: dict[tuple[str, str], KeptCitations] = {}

            for group_index, ((kind, number), group) in enumerate(groups):
                parsed_articles = article_body[(kind, number)]
                if not parsed_articles:
                    declared_antecedent = (
                        reproductions is not None
                        and reproductions.antecedent_of((kind, number)) is not None
                    )
                    if declared_antecedent:
                        antecedents_without_row.append((external_id, kind, number))
                    else:
                        without_article_body += 1
                    continue

                if kind != UNIDENTIFIED_KIND:
                    identified += 1
                    mechanism = "reparto_por_identidad"
                else:
                    not_identified += 1
                    mechanism = "sin_identidad_declarada"

                law = session.scalar(select(Law).where(Law.kind == kind, Law.number == number))
                if law is None:
                    law = Law(kind=kind, number=number, summary=_summary(group[0]))
                    session.add(law)
                else:
                    dates = f"{law.consolidation_date} frente a {consolidation_date}"
                    if _keeps_its_text(law, external_id, consolidation_date):
                        notice = (
                            f"{kind} {number} conserva el texto de "
                            f"{law.external_document_id} ({dates})"
                        )
                        kept_texts.append((external_id, notice))
                        kept_from_the_document += 1
                        continue
                    if law.text_status == TextStatus.AVAILABLE:
                        if download.was_requested:
                            reingested_from_source += 1
                        else:
                            reingested_from_cache += 1
                    if (
                        law.external_document_id is not None
                        and law.external_document_id != external_id
                    ):
                        notice = f"{kind} {number} venía de {law.external_document_id} ({dates})"
                        laws_of_another_document.append((external_id, notice))
                    if not law.summary:
                        law.summary = _summary(group[0])

                law.source_url = url
                law.external_document_id = external_id
                law.consolidation_date = consolidation_date
                law.text_status = TextStatus.AVAILABLE
                new_identities.add((kind, number))
                produced_laws.append(law)
                document_laws += 1

                result = _synchronize_article_body(
                    law,
                    parsed_articles,
                    provenance={
                        "documento": external_id,
                        "grupo": group_index,
                        "mecanismo": mechanism,
                    },
                )
                discarded_articles += result.removed_ones
                discards += result.discards
                document_vocabulary[(kind, number)] = (external_id, result.vocabulary)
                document_citations[(kind, number)] = result.citations
                if result.orphan_captions:
                    orphan_captions.append(
                        (external_id, f"{kind} {number}", result.orphan_captions)
                    )
                if result.discards.loss_or_doubt:
                    laws_with_losses.append((external_id, result.discards.loss_or_doubt))

            if not document_laws:
                if kept_from_the_document:
                    typer.echo(
                        f"  id={external_id}: sus {kept_from_the_document} normas ya tenían "
                        "un texto consolidado igual o más reciente, no se escribe nada"
                    )
                else:
                    typer.echo(f"  id={external_id}: el texto no produjo ningún artículo, se omite")
                continue

            document_orphans = [
                n for n in previous_rows if (n.kind, n.number) not in new_identities
            ]
            doc_removed: list[RemovedOrphan] = []
            doc_kept: list[KeptOrphan] = []
            if document_orphans:
                session.flush()
                doc_removed, doc_kept = _remove_orphan_identities(
                    session, document_orphans, produced_laws
                )

            try:
                session.commit()
            except Exception as error:  # noqa: BLE001
                session.rollback()
                persistence_failures += 1
                typer.echo(f"  id={external_id}: no se pudo guardar ({error})")
                continue

            removed_identities.extend((external_id, r) for r in doc_removed)
            kept_identities.extend((external_id, c) for c in doc_kept)
            vocabulary_by_law.update(document_vocabulary)
            citations_by_law.update(document_citations)

            documents += 1

        articles_in_the_database = session.scalar(select(func.count()).select_from(Article)) or 0

    typer.echo(f"\nDocumentos ingeridos: {documents}")
    typer.echo(f"Ya estaban ingeridos y se omitieron: {already_ingested}")
    typer.echo(f"Sin capa de texto: {without_text}, contenido inválido: {invalid}")
    typer.echo(f"Fragmentos sin artículos tras el parseo: {without_article_body}")
    typer.echo(f"Fallos al guardar: {persistence_failures}")

    _report_source(
        targets=len(targets),
        already_ingested=already_ingested,
        without_bytes=without_bytes,
        source=source,
        reconsolidated=reconsolidated,
    )

    typer.echo(f"\nNormas identificadas:    {identified}")
    typer.echo(f"  reingeridas desde la fuente, recién pedida:      {reingested_from_source}")
    typer.echo(f"  reingeridas desde la caché, sin volver a pedir:  {reingested_from_cache}")
    typer.echo(f"Normas NO identificadas: {not_identified}  <- texto buscable, no citable")
    typer.echo(
        "Normas que conservan su texto porque otro documento traía "
        f"un texto más reciente: {len(kept_texts)}"
    )
    typer.echo(f"Artículos descartados por número duplicado: {discards.total}")
    for label, account in (
        ("ruido de índice, su texto ya está en el artículo que gana:", discards.index),
        ("PIERDEN TEXTO, no está en el artículo que gana:", discards.lost),
        ("sin clasificar, no se pudo comprobar; cuentan como pérdida:", discards.unclassified),
    ):
        typer.echo(f"  {label:<60} {account}")

    citations = sum(citations_by_law.values(), KeptCitations())
    typer.echo(f"Citas de otras normas conservadas aparte (no citables): {citations.total}")
    for label, account in (
        ("con su norma de origen resuelta desde la cláusula:", citations.with_origin),
        ("  de esas, las que el catálogo tiene (van por FK):", citations.in_catalog),
        ("descartada por venir del propio texto citado (no fiable):", citations.from_the_backup),
        ("sin identidad resoluble en el documento:", citations.without_resolvable_identity),
    ):
        typer.echo(f"  {label:<60} {account}")

    total_orphans = sum(len(numbers) for _, _, numbers in orphan_captions)
    typer.echo(f"Artículos que en la base son solo su epígrafe: {total_orphans}")
    if orphan_captions:
        typer.echo(
            "  Son entradas del índice del PDF cuyo artículo real no aparece detrás, así que "
            "no hay contra quién perder y el rótulo se guarda como si fuera la norma."
        )
        typer.echo(
            "  NO se borran: la señal que los distingue de un artículo corto de verdad se mide "
            "en el corpus, no se demuestra, y borrar por señal es irreversible y mudo."
        )
        for external_id, affected_law, numbers in orphan_captions[:10]:
            sample = ", ".join(numbers[:6])
            rest = f" (+{len(numbers) - 6})" if len(numbers) > 6 else ""
            typer.echo(f"    id={external_id} {affected_law}: {sample}{rest}")

    if discarded_articles:
        typer.echo(
            f"Artículos que desaparecieron del parseo y se borraron: {discarded_articles} "
            "(sus relaciones de vigencia se fueron con ellos)"
        )

    _report_vocabulary(vocabulary_by_law, articles_in_the_database)

    if discards.loss_or_doubt:
        typer.echo(
            f"\nAtención: {discards.loss_or_doubt} artículos NO se guardaron porque su número "
            "ya estaba usado en la misma norma, y su texto no está en el que se guardó "
            f"({discards.lost} con pérdida comprobada, {discards.unclassified} "
            "sin clasificar)."
        )
        typer.echo(
            "  Causa habitual: la norma trae un anexo (un reglamento, un TUO) que no se "
            "separa porque no tiene identidad propia, y su articulado reinicia en 'Artículo 1'."
        )
        worst = sorted(laws_with_losses, key=lambda pair: pair[1], reverse=True)[:10]
        detail = ", ".join(f"id={external_id} ({n})" for external_id, n in worst)
        typer.echo(f"  Documentos más afectados: {detail}")

    if removed_identities:
        removed_articles = sum(r.articles for _, r in removed_identities)
        removed_facts = sum(r.facts for _, r in removed_identities)
        typer.echo(
            f"\n{len(removed_identities)} identidades viejas se retiran, con sus "
            f"{removed_articles} artículos: el documento ya no las produce y **cada uno "
            "de sus artículos, número y texto, está bajo una identidad que sí produce**."
        )
        typer.echo(
            "  Comprobado por diferencia de conjuntos, no por conteo, y con 0 relaciones "
            "de vigencia y 0 filas de `norma_proyecto` colgando de ellas."
        )
        if removed_facts:
            typer.echo(
                f"  Se van por cascada {removed_facts} hechos de vigencia. Son dato "
                "derivado del texto: `leyes hechos --reconstruir` los rehace, y es "
                "OBLIGATORIO después de esta pasada."
            )
        for external_id, removed_row in removed_identities[:10]:
            typer.echo(
                f"    id={external_id} norma={removed_row.law_id} ({removed_row.label}): "
                f"{removed_row.articles} artículos"
            )

    if kept_identities:
        typer.echo(
            f"\nAtención: {len(kept_identities)} normas quedan huérfanas, con su "
            "articulado, bajo una identidad que este documento ya no produce."
        )
        typer.echo(
            "  NO se han retirado, y el motivo va al lado de cada una: retirarlas perdería "
            "texto o se llevaría por cascada relaciones que otras normas crearon."
        )
        for external_id, kept_row in kept_identities[:10]:
            typer.echo(
                f"    id={external_id} norma={kept_row.law_id} ({kept_row.label}): "
                f"{kept_row.reason}"
            )

    if laws_of_another_document:
        typer.echo(
            f"\nAtención: {len(laws_of_another_document)} normas ya venían de otro documento "
            "del portal y su texto se ha reemplazado por el de este, que está más al día."
        )
        detail = ", ".join(f"id={i} ({notice})" for i, notice in laws_of_another_document[:10])
        typer.echo(f"  {detail}")

    if kept_texts:
        typer.echo(
            f"\nAtención: {len(kept_texts)} normas de este rango ya estaban ingeridas "
            "desde otro documento con un texto consolidado igual o más reciente, y se ha "
            "conservado el que tenían."
        )
        typer.echo(
            "  El texto de este documento NO está en el corpus. Es lo correcto —citar una "
            "redacción superada por otra que sí teníamos es el peor fallo posible aquí— pero "
            "conviene comprobar que las dos son de verdad la misma norma."
        )
        detail = ", ".join(f"id={i} ({notice})" for i, notice in kept_texts[:10])
        typer.echo(f"  {detail}")

    if reingested_from_cache:
        typer.echo(
            f"\nAtención: {reingested_from_cache} normas se han reparseado desde bytes que "
            "NADIE ha vuelto a pedir a la fuente en esta pasada."
        )
        typer.echo(
            "  La clave de caché es `sha256(url)` y la URL de un documento de El Peruano no "
            "cambia nunca, así que `--reingerir` a secas reparsea la descarga anterior. Si "
            "El Peruano reconsolidó la norma, ese reparseo no puede cambiar una coma."
        )
        typer.echo("  Añade `--forzar-descarga` para volver a pedir los documentos.")

    if force_download and already_ingested:
        typer.echo(
            f"\nAtención: --forzar-descarga NO ha pedido nada de los {already_ingested} documentos "
            "que ya estaban ingeridos: se omiten antes de tocar el portal."
        )
        typer.echo(
            "  Reingerir es destructivo (borra los artículos que desaparecen del parseo y con "
            "ellos sus relaciones), así que hay que pedirlo: añade `--reingerir`."
        )

    if documents:
        typer.echo("\nEjecuta `leyes vigencia` para incorporar lo nuevo al grafo.")

    declared_ones = {d.document for d in antecedents.DECLARATIONS}
    broken = {doc_id for doc_id, *_ in broken_exceptions}
    unchecked = sorted(declared_ones - checked_exceptions - broken)
    typer.echo(
        f"\nExcepciones declaradas: {len(declared_ones)}; comprobadas en esta "
        f"pasada: {len(checked_exceptions)}; NO comprobadas: {len(unchecked)}; "
        f"rotas: {len(broken_exceptions)}"
    )
    for doc_id in unchecked:
        typer.echo(
            f"  id={doc_id}: su documento no llegó al parseo en esta pasada, así que su "
            "excepción NO se ha comprobado. El motivo, si el documento entró en el "
            "recorrido, está en su propia línea más arriba; si no hay ninguna, es que "
            "quedó fuera de --ids o del rango, o ya estaba ingerido y no se pidió "
            "--reingerir. `leyes excepciones` la comprueba sin red y sin reingerir."
        )

    typer.echo(
        f"De los {len(targets)} documentos recorridos, {parsed_documents} llegaron al "
        "parseo; las dos cifras siguientes SOLO miran esos."
    )
    typer.echo(f"Antecedentes declarados que no producen fila: {len(antecedents_without_row)}")
    for doc_id, kind_prev, number_prev in antecedents_without_row:
        typer.echo(f"  doc {doc_id}: {kind_prev} {number_prev} — su articulado propio no se parsea")

    typer.echo(
        f"Fragmentos fundidos por compartir identidad: "
        f"{explained_merges + unexplained_merges} "
        f"({explained_merges} explicados por una excepción declarada, "
        f"{unexplained_merges} SIN explicar)"
    )

    if broken_exceptions:
        typer.echo(
            "\nEXCEPCIONES DECLARADAS QUE YA NO ENCAJAN. Ningún documento de esta lista "
            "se ha reingerido: el corpus conserva lo que tenía, que salió de la "
            "declaración cuando todavía encajaba."
        )
        for doc_id, message, rationale, previous_row, new_row in broken_exceptions:
            typer.echo(f"  id={doc_id}: {message}")
            typer.echo(f"      consolidación: de {_mark(previous_row)} a {_mark(new_row)}")
            typer.echo(f"      la declaración decía: {rationale}")

    if merges_without_explanation:
        typer.echo(
            "\nFRAGMENTOS QUE COMPARTEN IDENTIDAD Y NINGUNA DECLARACIÓN LO EXPLICA. Ningún "
            "documento de esta lista se ha ingerido: no se sabe soldar dos trozos de la "
            "misma norma, y fundirlos en silencio sería afirmar que lo son sin haberlo "
            "comprobado. MEDIDO: 0 de los 158 documentos producían esto."
        )
        for doc_id, doc_merged in merges_without_explanation:
            detail = ", ".join(
                f"{kind} {number} en {n} fragmentos" for (kind, number), n in doc_merged
            )
            typer.echo(f"  id={doc_id}: {detail}")

    if parsing_failures:
        typer.echo(
            "\nDOCUMENTOS QUE EL PARSER NO SUPO PARSEAR. No es basura del portal —eso se "
            "cuenta como «contenido inválido»— sino un defecto nuestro: el documento se "
            "queda fuera del corpus por un motivo que todavía nadie entiende. Ninguno se "
            "ha escrito, y la pasada ha seguido con los demás."
        )
        for doc_id, message in parsing_failures:
            typer.echo(f"  id={doc_id}: {message}")

    if broken_exceptions or merges_without_explanation or parsing_failures:
        raise typer.Exit(1)


def _bytes_mark(route: Path, content: bytes) -> str:
    sha = hashlib.sha256(content).hexdigest()[:12]
    dated = (
        datetime.fromtimestamp(route.stat().st_mtime, tz=UTC)
        .astimezone()
        .strftime("%Y-%m-%d %H:%M")
    )
    return f"[bytes {sha}, cacheados el {dated}]"


def _resolve_declaration_against_the_cache(
    client: IngestionClient, declaration: Reproductions
) -> Verdict:
    url = DOCUMENT_URL.format(id=declaration.document)
    content = client.read_from_cache(url)
    if content is None:
        typer.echo(
            f"[NO COMPROBADO] doc {declaration.document}: no hay bytes en caché. "
            f"Tráelos con `leyes ingerir --ids {declaration.document}` y repite. "
            "NO se ha comprobado nada de esta declaración."
        )
        return Verdict.NOT_CHECKED
    mark = _bytes_mark(client.cached_path(url), content)
    try:
        text = extract_text(content)
    except (InvalidPdf, PdfWithoutText) as error:
        typer.echo(
            f"[NO COMPROBADO] doc {declaration.document}: hay {len(content)} bytes en "
            f"caché y no dan texto ({type(error).__name__}: {error}) {mark}. Vuelve a "
            f"pedirlos con `leyes ingerir --ids {declaration.document} --reingerir "
            "--forzar-descarga`. NO se ha comprobado nada de esta declaración."
        )
        return Verdict.NOT_CHECKED

    try:
        distribution = _distribute(
            text, identify_declared_laws(text), declaration, declaration.document
        )
        host_counts = [
            (h.kind, h.number, len(distribution.article_body[h.identity]), h.minimum_article_body)
            for h in declaration.hosts
        ]
        antecedent_counts = [
            (a.kind, a.number, len(distribution.article_body[a.identity]))
            for a in declaration.antecedents
        ]
    except AntecedentNotApplicable as error:
        typer.echo(f"[FALLA] doc {declaration.document}: {error} {mark}")
        typer.echo(f"        la declaración decía: {declaration.rationale}")
        return Verdict.IT_FAILS
    except Exception as error:  # noqa: BLE001
        typer.echo(
            f"[NO COMPROBADO] doc {declaration.document}: ERROR INESPERADO al repartir el "
            f"documento ({type(error).__name__}: {error}) {mark}. No es la declaración: es "
            "un defecto del parseo, y por eso no cuenta como rota. La declaración se queda "
            "SIN comprobar."
        )
        return Verdict.NOT_CHECKED

    if distribution.without_explaining:
        detail = ", ".join(
            f"{kind} {number} en {n} fragmentos"
            for (kind, number), n in distribution.without_explaining
        )
        typer.echo(
            f"[FALLA] doc {declaration.document}: FUSIÓN SIN EXPLICAR ({detail}) {mark}. "
            "La declaración puede estar bien: lo que no se puede es ingerir este documento, "
            "porque no se sabe soldar dos fragmentos de la misma norma. `leyes ingerir` lo "
            "rechaza y sale 1, así que la ventana de mantenimiento se para aquí."
        )
        return Verdict.IT_FAILS

    for kind, number, articles, floor in host_counts:
        typer.echo(
            f"[OK] doc {declaration.document}: {kind} {number} acaba con {articles} "
            f"artículos (el suelo declarado es {floor}) {mark}"
        )
    for kind, number, own_ones in antecedent_counts:
        typer.echo(
            f"[OK] doc {declaration.document}: {kind} {number} se queda con {own_ones} "
            f"artículos propios, que son exactamente los declarados {mark}"
        )
    return Verdict.OK


@app.command(
    "excepciones",
    help="Comprueba las excepciones declaradas contra los documentos ya descargados. Sale 0 si encajan, 1 si alguna no, 2 si alguna no se pudo comprobar.",
)
def exceptions() -> None:
    declarations = antecedents.DECLARATIONS
    tally: dict[Verdict, int] = dict.fromkeys(Verdict, 0)

    with _client() as client:
        for declaration in declarations:
            tally[_resolve_declaration_against_the_cache(client, declaration)] += 1

    typer.echo(
        f"\nExcepciones declaradas: {len(declarations)}; comprobadas y encajan: "
        f"{tally[Verdict.OK]}; NO comprobadas: {tally[Verdict.NOT_CHECKED]}; "
        f"rotas o con fusión sin explicar: {tally[Verdict.IT_FAILS]}"
    )
    if declarations:
        typer.echo(
            "Comprobado contra los BYTES CACHEADOS, que NO se han vuelto a pedir: de la "
            "fuente no se afirma nada. El paso 3 de la ventana descarga con "
            "`--forzar-descarga`; si El Peruano ha reconsolidado, los bytes que se "
            "ingieren no son éstos y esto hay que volver a correrlo después."
        )

    if not declarations:
        typer.echo(
            "La tabla de `ingestion.antecedents` está VACÍA: no hay ninguna excepción "
            "escrita, así que no se ha comprobado nada. Sale 2 y no 0, porque «todas las "
            "declaradas encajan» sobre cero declaradas es cierto por vacuidad y se lee "
            "igual que «he mirado el documento 60 y está bien». Si la tabla se ha vaciado "
            "a propósito, el Código Civil vuelve a colgar del DECRETO SUPREMO 95 en la "
            "próxima ingesta."
        )
        raise typer.Exit(2)
    if tally[Verdict.IT_FAILS]:
        raise typer.Exit(1)
    if tally[Verdict.NOT_CHECKED]:
        raise typer.Exit(2)


@app.command(
    "vigencia", help="Detecta cláusulas derogatorias y recalcula el estado de cada artículo."
)
def validity(
    rebuild: bool = typer.Option(
        False,
        "--reconstruir",
        help=(
            "Borra el grafo antes de recalcularlo, en la misma transacción. Es seguro: "
            "`relacion` es dato derivado y se reconstruye entero desde el texto de los "
            "artículos en esta misma pasada. Hace falta cuando el detector ha cambiado, "
            "porque una pasada normal solo añade y nunca retira."
        ),
    ),
) -> None:
    with _session() as session:
        created = 0
        absent_law = 0
        law_without_text = 0
        articles_not_found = 0
        deleted = 0
        supported: set[RelationKey] = set()

        if rebuild:
            deleted = empty_relations(session)
            typer.echo(
                "Reconstruyendo el grafo desde el texto. "
                f"Se borra lo que había: {_relations(deleted)}."
            )

        articles = session.scalars(select(Article)).all()
        typer.echo(f"Artículos analizados: {len(articles)}")

        for article in articles:
            references = detect_references(article.text)
            if not references:
                continue
            result = resolve_references(session, article, references, article.law.publication_date)
            created += result.created
            absent_law += result.absent_law
            law_without_text += result.law_without_text
            articles_not_found += result.articles_not_found
            supported |= result.supported

        not_supported_rows = 0 if rebuild else count_unsupported(session, supported)

        summary_report = recompute_statuses(session)
        session.commit()

        if rebuild:
            typer.echo(f"Relaciones escritas: {created} (borradas antes: {deleted})")
        else:
            typer.echo(f"Relaciones nuevas: {created}")
        typer.echo(
            f"Derogados: {summary_report['derogado']}, modificados: {summary_report['modificado']}"
        )

        typer.echo(f"\nHechos declarados en las notas: {summary_report['facts']} leídos")
        typer.echo(
            f"  aplicados:  modificado {summary_report['facts_applied_amended']}"
            f"    derogado {summary_report['facts_applied_repealed']}"
        )
        typer.echo("  no aplicados, por causa:")
        for label, key in (
            ("informativos (incorporado, rectificado, otro)", "facts_informative"),
            ("fecha aún no eficaz (vacatio legis)", "facts_future"),
            ("sobre un artículo ya derogado (no revive)", "facts_on_repealed"),
            ("discordancia declarado/atribuido", "facts_discordant"),
            ("derogación de alcance parcial", "facts_repealed_partial"),
            ("derogación condicionada", "facts_repealed_conditioned"),
            ("derogación de sujeto plural (habla de otros)", "facts_repealed_plural_subject"),
            ("la fila arrastra artículos ajenos en vigor", "facts_repealed_row_with_foreign_text"),
            ("derogación con la rama apagada", "facts_repealed_branch_off"),
        ):
            typer.echo(f"    {label:<46} {summary_report[key]}")

        typer.echo(
            f"  discordancia: solo {summary_report['facts_with_declared_number']} de "
            f"{summary_report['facts']} hechos traen número declarado con el que discrepar, "
            "porque la nota casi nunca se numera a sí misma. Cero discordancias NO "
            "significa que la atribución sea correcta."
        )
        if not graph.BRANCH_REPEALED_BY_NOTE:
            typer.echo(
                "  la rama `derogado` por nota está APAGADA: la medición del 2026-08-03 dio "
                "7,6 % de falso positivo leído a mano (23 de 302), todos por notas plurales "
                "que caen en el artículo anterior, que está vivo. Ver "
                "`grafo.BRANCH_REPEALED_BY_NOTE`."
            )
            typer.echo(
                "  los dos mecanismos de encabezado invisible ya no dependen de la rama: la "
                "cuarta regla rechaza las notas plurales "
                f"({summary_report['facts_repealed_plural_subject']} en esta pasada) y la quinta las "
                "derogaciones cuya FILA arrastra artículos en vigor sin ficha propia "
                f"({summary_report['facts_repealed_row_with_foreign_text']}), así que la cifra de la rama "
                "es la de las derogaciones que el día que se encienda SÍ se aplicarían."
            )

        if not_supported_rows:
            typer.echo(
                f"\nAtención: el grafo tiene {_relations(not_supported_rows)} que ya no "
                "sostiene ninguna cláusula del corpus."
            )
            typer.echo(
                "  Es lo que deja un arreglo del detector, o un texto que se reingirió y ya "
                "no trae la cláusula. Siguen contando para el estado de los artículos, así "
                "que pueden estar ocultando artículos vigentes."
            )
            typer.echo(
                "  Ejecuta `leyes vigencia --reconstruir` para rehacer el grafo solo con lo "
                "que el texto sostiene."
            )

        typer.echo("\nReferencias sin resolver:")
        typer.echo(f"  norma no está en el catálogo:     {absent_law}")
        typer.echo(f"  norma sin texto ingerido todavía: {law_without_text}")
        typer.echo(f"  artículo citado no existe:        {articles_not_found}  <- revisar parseo")


FACTS_BATCH = 1000


def _more_restrictive(note) -> tuple[bool, bool]:
    return (note.condition is not None, note.scope is FactScope.PARTIAL)


@app.command(
    "hechos",
    help="Lee las notas (*) de los artículos y las guarda como hechos de vigencia. No cambia el estado de ningún artículo.",
)
def facts(
    rebuild: bool = typer.Option(
        False,
        "--reconstruir",
        help=(
            "Borra los hechos antes de reextraerlos, en la misma transacción. Es seguro: "
            "`hecho_vigencia` es dato derivado y se rehace entero desde `articulo.texto` en "
            "esta misma pasada. Hace falta cuando el extractor ha cambiado, porque una "
            "pasada normal solo añade y nunca retira."
        ),
    ),
) -> None:
    with _session() as session:
        deleted_ones = 0
        if rebuild:
            deleted_ones = session.scalar(select(func.count()).select_from(ValidityFact)) or 0
            session.execute(delete(ValidityFact))
            typer.echo(
                f"Reconstruyendo desde el texto. Se borra lo que había: {deleted_ones} hechos."
            )

        articles = session.scalars(select(Article)).all()
        typer.echo(f"Artículos analizados: {len(articles)}")

        read = 0
        with_note = 0
        duplicate = 0
        new = 0
        unread_date = 0
        without_visible_date = 0
        with_condition = 0
        by_action: dict[ValidityAction, int] = dict.fromkeys(ValidityAction, 0)
        by_cause: Counter[MarkCause] = Counter(dict.fromkeys(MarkCause, 0))
        unknown_participles: Counter[str] = Counter()
        pending: list[dict] = []

        def dump_to() -> int:
            if not pending:
                return 0
            # RETURNING da solo lo insertado de verdad, sin los duplicados.
            inserted = session.execute(
                pg_insert(ValidityFact)
                .values(pending)
                .on_conflict_do_nothing(constraint="uq_hecho_identidad")
                .returning(ValidityFact.id)
            ).all()
            pending.clear()
            return len(inserted)

        for article in articles:
            notes = extract_notes(article.text)
            census = census_marks(article.text, notes)
            by_cause.update(census.by_cause)
            unknown_participles.update(census.unknown_participles)
            if not notes:
                continue
            with_note += 1

            groups: dict[tuple, list] = {}
            for note in notes:
                read += 1
                by_action[note.action] += 1
                if note.date_value is None:
                    if trace_of_date(note.text) is None:
                        without_visible_date += 1
                    else:
                        unread_date += 1
                if note.condition is not None:
                    with_condition += 1
                key = (
                    article.id,
                    note.action,
                    note.scope,
                    note.source_law_kind,
                    note.source_law_number,
                    note.date_value,
                )
                groups.setdefault(key, []).append(note)

            for group in groups.values():
                duplicate += len(group) - 1
                note = max(group, key=_more_restrictive)
                pending.append(
                    {
                        "article_id": article.id,
                        "action": note.action,
                        "scope": note.scope,
                        "ambit": note.ambit,
                        "source_law_kind": note.source_law_kind,
                        "source_law_number": note.source_law_number,
                        "date_value": note.date_value,
                        "note_text": note.text,
                        "note_offset": note.offset,
                        "declared_article": note.declared_article,
                        "condition": note.condition,
                    }
                )
            if len(pending) >= FACTS_BATCH:
                new += dump_to()

        new += dump_to()
        session.commit()

        already_existing = read - duplicate - new

        typer.echo(f"Artículos con al menos una nota: {with_note}")
        typer.echo(f"Notas leídas: {read}")

        marks = sum(by_cause.values())
        typer.echo(f"\nMarcas «(*)» vistas en el texto de los artículos: {marks}")
        typer.echo(f"  leídas como nota:                            {by_cause[MarkCause.READ]}")
        typer.echo("  no leídas, por causa:")
        for label, cause in (
            ("dentro de una nota ya leída", MarkCause.ABSORBED),
            ("anti-nota (dice lo contrario que una nota)", MarkCause.ANTI_NOTE),
            ("verbo conocido, norma origen no alcanzable", MarkCause.ORIGIN_NOT_REACHABLE),
            ("verbo fuera del mapa de participios", MarkCause.UNKNOWN_PARTICIPLE),
            ("sin forma de nota detrás de la marca", MarkCause.WITHOUT_NOTE_FORM),
        ):
            typer.echo(f"    {label:<46} {by_cause[cause]}")
        not_read = marks - by_cause[MarkCause.READ]
        typer.echo(
            f"  cuadre: {by_cause[MarkCause.READ]} leídas + {not_read} no leídas = {marks}"
            f"    {'CUADRA' if by_cause[MarkCause.READ] == read else 'NO CUADRA'}"
        )
        if by_cause[MarkCause.READ] != read:
            typer.echo(
                f"    ATENCION: 'leídas' del censo ({by_cause[MarkCause.READ]}) y notas "
                f"leídas ({read}) tienen que ser el mismo número y no lo son."
            )
        typer.echo(
            "  «sin forma de nota» no dice que esas marcas no sean nada: dice que detrás no "
            "hay un participio seguido de «por»/«mediante». Qué son está clasificado a "
            "mano."
        )
        if rebuild:
            typer.echo(
                f"Hechos escritos: {new}    borrados antes: {deleted_ones}    "
                f"duplicados dentro del mismo artículo: {duplicate}"
            )
        else:
            typer.echo(
                f"Hechos nuevos: {new}    ya existentes: {already_existing}    "
                f"duplicados dentro del mismo artículo: {duplicate}"
            )

        distribution = ", ".join(f"{a.value} {by_action[a]}" for a in ValidityAction)
        typer.echo(f"Por accion: {distribution}")

        other_ones = by_action[ValidityAction.OTHER]
        typer.echo(
            f"Sin fecha: {unread_date + without_visible_date}        "
            f"con condicion: {with_condition}        "
            f"inclasificables: {other_ones} de {read}"
        )
        typer.echo(
            "  sin fecha  = de esa nota NO se obtuvo fecha; no se inventa ninguna, "
            "y esos hechos no pueden fechar la vigencia."
        )
        typer.echo(f"       la nota imprime una fecha que no se supo leer: {unread_date}")
        typer.echo(f"       no se ve ninguna fecha en el texto de la nota: {without_visible_date}")
        typer.echo(
            "       (lo segundo es lo que se ve, no lo que la nota trae: la cola "
            "pudo cortarse antes de la fecha.)"
        )
        typer.echo(
            "  condicion  = la cola de la nota supedita su eficacia a un evento futuro. "
            "Guardada verbatim para poder leerla."
        )
        typer.echo(
            f"  inclasificables = accion `otro`, y vale {other_ones} **por construcción**: "
            "`PATTERN_NOTE` solo reconoce los participios del mapa, así que una nota con "
            "otro verbo no llega a leerse y no puede salir clasificada como `otro`. "
            "Un cero aquí no mide nada."
        )
        unknown = unknown_participles.total()
        typer.echo(
            f"  verbos perdidos = {unknown} marcas con forma de nota y un participio "
            "fuera del mapa. Estas SÍ se descartan: no hay hecho, el artículo se queda "
            "como estaba. Es la cifra que `inclasificables` aparentaba dar."
        )
        if unknown_participles:
            sample = ", ".join(f"{p} {n}" for p, n in unknown_participles.most_common(10))
            typer.echo(f"       los más frecuentes: {sample}")
        typer.echo(
            "\nLas notas que este comando NO lee son falsos negativos medidos y "
            "clasificados: ver `validity.notes.extract_notes`."
        )
        typer.echo("Ejecuta `leyes vigencia` para que los hechos lleguen al estado.")


@app.command("indexar", help="Crea (si falta) el índice de búsqueda por texto.")
def index_it() -> None:
    with _session() as session:
        refresh_index(session)
        session.commit()

    typer.echo("Índice de texto completo listo.")


@app.command(
    "embeber",
    help="Calcula los vectores que faltan o cuyo texto cambió. Se puede cortar y volver a lanzar.",
)
def embed(
    variant: str = typer.Option(
        "solo",
        "--variante",
        help="'solo' = texto del articulo; 'ctx' = con encabezamiento de norma",
    ),
    limit: int | None = typer.Option(
        None, "--limite", help="Embeber como mucho N articulos y parar. Para medir el ritmo."
    ),
) -> None:
    from leyes_pe.retrieval.embeddings import Bgem3Embedder, Variant, embed_corpus

    try:
        which = Variant(variant)
    except ValueError:
        options = ", ".join(v.value for v in Variant)
        typer.echo(f"Variante desconocida: {variant!r}. Opciones: {options}")
        raise typer.Exit(code=1) from None

    config = Config()
    embedder = Bgem3Embedder(config)

    with _session() as session:
        total = session.scalar(select(func.count()).select_from(Article)) or 0
        typer.echo(f"Artículos en el corpus: {total}")
        typer.echo(f"Modelo: {embedder.name}  variante: {which.value}")
        typer.echo("Cargando el modelo (la primera vez tarda ~50 s)...")

        facts = 0

        def advance(how_many: int) -> None:
            nonlocal facts
            facts += how_many
            if facts % 500 < how_many:
                typer.echo(f"  ... {facts} artículos embebidos en esta pasada")

        coverage = embed_corpus(
            session,
            embedder,
            variant=which,
            run_batch=config.embeddings_round,
            limit=limit,
            on_progress=advance,
        )

    typer.echo("")
    typer.echo(coverage.report())


@app.command(
    "buscar", help="Busca artículos por texto. Deja fuera los derogados salvo que se pidan."
)
def search(
    query: str = typer.Argument(..., metavar="CONSULTA"),
    limit: int = typer.Option(10, "--limite"),
    include_repealed: bool = typer.Option(False, "--incluir-derogados/--no-incluir-derogados"),
    hybrid: bool = typer.Option(
        False,
        "--hibrido",
        help="Fusiona la búsqueda léxica con la vectorial (RRF). Carga BGE-M3: ~8 s.",
    ),
) -> None:
    with _session() as session:
        if hybrid:
            from leyes_pe.retrieval.embeddings import Bgem3Embedder
            from leyes_pe.retrieval.hybrid import search_hybrid

            results = search_hybrid(
                session,
                Bgem3Embedder(Config()),
                query,
                limit=limit,
                include_repealed=include_repealed,
            )
        else:
            results = search_text(session, query, limit=limit, include_repealed=include_repealed)

        if not results:
            total = session.scalar(select(func.count()).select_from(Article)) or 0
            if total == 0:
                typer.echo(
                    "El corpus está vacío: todavía no hay artículos ingeridos. "
                    "Ejecuta `leyes catalogo`, `leyes ingerir` y `leyes indexar`."
                )
            else:
                typer.echo(f"Sin resultados para: {query}")
            return

        for article, score in results:
            law = article.law
            typer.echo(
                f"[{score:.4f}] {law.kind} {law.number} - art. {article.number} ({article.status})"
            )
            typer.echo(f"    {_trim(article.text)}")


@app.command(
    help="Comprueba que el corpus está sano. Sale 0 si todo se comprobó, 1 si algo falla, 2 si algo no se pudo comprobar."
)
def doctor(
    fix_value: bool = typer.Option(
        False,
        "--fijar",
        help=(
            "Reescribe eval/baseline.toml con los valores de HOY. Es una decisión "
            "deliberada y nunca ocurre en una pasada normal: una línea base que se "
            "actualiza sola no detecta ninguna deriva."
        ),
    ),
    deep: bool = typer.Option(
        False,
        "--profundo",
        help=(
            "Reembebe una muestra de artículos y exige coseno ~1 contra el vector "
            "guardado. Carga el modelo (2,2 GB), por eso no va en la pasada normal. "
            "Es la ÚNICA forma de ver un desalineamiento de lote: los tres invariantes "
            "de embeddings se cumplen todos con los vectores desplazados una posición."
        ),
    ),
    sample: int = typer.Option(
        DEEP_SAMPLE,
        "--muestra",
        help=(
            "Cuántos artículos reembebe `--profundo`. El valor por defecto es el barato, "
            "no el suficiente: con la desalineación medida en este corpus (~0,25% de las "
            "filas) una muestra de 24 sale limpia el 94% de las veces, así que «0 "
            "desalineados de 24» no es evidencia de que no los haya. ~0,35 s por artículo."
        ),
    ),
) -> None:
    from leyes_pe.diagnostics import (
        BASELINE_PATH,
        active_model,
        diagnose,
        reference_values,
        write_baseline,
    )

    with _session() as session:
        if fix_value:
            previous_base = None
            if BASELINE_PATH.is_file():
                from leyes_pe.diagnostics import load_baseline

                previous_base = load_baseline(BASELINE_PATH)
            values = reference_values(session, active_model())
            write_baseline(
                BASELINE_PATH,
                values=values,
                date_value=date.today().isoformat(),  # noqa: DTZ011
                commit=_current_commit(),
                registered=previous_base.registered if previous_base else {},
            )
            typer.echo(f"Línea base reescrita: {BASELINE_PATH}")
            typer.echo(f"Valores fijados: {len(values)}")
            return

        diagnostics = diagnose(session, deep=deep, sample=sample)

    typer.echo(diagnostics.report())
    raise typer.Exit(diagnostics.exit_code)


def _current_commit() -> str:
    import subprocess

    from leyes_pe.diagnostics import REPOSITORY_ROOT

    try:
        output = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(REPOSITORY_ROOT),
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
    except Exception:  # noqa: BLE001
        return "desconocido"
    return output.stdout.strip() or "desconocido"


@app.command("estado", help="Resume el tamaño del corpus y el estado de vigencia de sus artículos.")
def status() -> None:
    with _session() as session:
        laws = session.scalar(select(func.count()).select_from(Law)) or 0
        articles = session.scalar(select(func.count()).select_from(Article)) or 0

        by_status = dict(
            session.execute(select(Article.status, func.count()).group_by(Article.status)).all()
        )
        by_text = dict(
            session.execute(select(Law.text_status, func.count()).group_by(Law.text_status)).all()
        )

        without_provenance = (
            session.scalar(
                select(func.count()).select_from(Article).where(Article.provenance.is_(None))
            )
            or 0
        )
        citations = session.scalar(select(func.count()).select_from(CitedProvision)) or 0
        citations_without_provenance = (
            session.scalar(
                select(func.count())
                .select_from(CitedProvision)
                .where(CitedProvision.provenance.is_(None))
            )
            or 0
        )

        typer.echo(f"Normas: {laws}")
        typer.echo(f"Artículos: {articles}")
        typer.echo(f"Artículos sin procedencia (anteriores a la reingesta): {without_provenance}")
        typer.echo(
            f"Citas sin procedencia (de {citations} citas conservadas): {citations_without_provenance}"
        )

        typer.echo(
            f"\nSuperficies de texto ({len(TEXT_SURFACES)} columnas del censo de "
            "`db/models.py`, que dice de cada una si entra en las operaciones de corpus):"
        )
        for table, column in TEXT_SURFACES:
            account = session.execute(sql_text(f"SELECT count({column}) FROM {table}")).scalar_one()
            typer.echo(f"  {table}.{column}: {account} filas con texto")

        typer.echo("\nArtículos por estado:")
        for value in ArticleStatus:
            typer.echo(f"  {value.value}: {by_status.get(value, 0)}")

        census = census_repeals(session)
        if census["declared_rows"]:
            typer.echo(
                f"\n  Ese `derogado` NO dice «no hay derogaciones»: las notas declaran "
                f"{census['declared_rows']} derogaciones y ninguna llega a ese contador por sí "
                "sola. Qué las frena:"
            )
            for label, key in (
                ("alcance parcial (un trozo no mata el artículo)", "facts_repealed_partial"),
                ("condicionada a un evento no certificado", "facts_repealed_conditioned"),
                (
                    "sujeto plural: la nota habla de OTROS artículos",
                    "facts_repealed_plural_subject",
                ),
                (
                    "la FILA arrastra OTROS artículos en vigor",
                    "facts_repealed_row_with_foreign_text",
                ),
                ("la rama `derogado` por nota, apagada", "facts_repealed_branch_off"),
                ("nada: se aplicarían", "applicable"),
            ):
                typer.echo(f"    {label:<48} {census[key]}")
            if not graph.BRANCH_REPEALED_BY_NOTE:
                typer.echo(
                    "    La rama está apagada desde la medición del 2026-08-03 (7,6 % de falso "
                    "positivo leído a mano, 23 de 302)."
                )
            typer.echo(
                "    Las cuatro primeras causas valen con la rama encendida y con la rama "
                "apagada; solo la quinta desaparece el día que se encienda."
            )
        else:
            typer.echo(
                "\n  No hay ninguna derogación declarada en `hecho_vigencia`. Si el corpus "
                "tiene texto, lo que falta es correr `leyes hechos`."
            )

        typer.echo("\nNormas por estado del texto:")
        for text in TextStatus:
            typer.echo(f"  {text.value}: {by_text.get(text, 0)}")


@app.command(
    "sesion-local",
    help="Abre una sesión local sin pasar por Google e imprime SOLO su cookie. Es una credencial: no la compartas.",
)
def local_session(
    email: str = typer.Option(..., help="El correo del operador. Es la identidad local."),
    name: str | None = typer.Option(
        None,
        "--nombre",
        help="Cómo llamarle. Por defecto, la parte del correo anterior a la arroba.",
    ),
) -> None:
    from leyes_pe.api.auth import (
        COOKIE_NAME,
        LOCAL_SUB_PREFIX,
        IdTokenClaims,
        SubTooLong,
        check_that_the_sub_fits,
        open_session,
        sign_in_or_register,
    )

    sub = f"{LOCAL_SUB_PREFIX}{email}"
    try:
        check_that_the_sub_fits(sub)
    except SubTooLong as error:
        typer.echo(str(error))
        raise typer.Exit(2) from error

    with _session() as session:
        user = sign_in_or_register(
            session,
            IdTokenClaims(
                sub=sub,
                email=email,
                name=name or email.split("@", 1)[0],
                photo_url=None,
            ),
        )
        token = open_session(session, user, Config())
        session.commit()

    typer.echo(f"{COOKIE_NAME}={token}")


CEILING_DEPOSIT_USD = Decimal(1000)


@app.command("deposito", help="Acredita un depósito a una cuenta y dice el saldo que le queda.")
def deposit(
    email: str = typer.Option(..., help="El correo de la CUENTA que recibe el depósito."),
    amount_usd: str = typer.Option(
        ...,
        "--monto-usd",
        help="Dólares, con PUNTO decimal y como mucho seis decimales. Por ejemplo 10 o 12.50.",
    ),
) -> None:
    from leyes_pe.api.sessions import (
        MICROS_PER_DOLLAR,
        amount_as_text,
        balance,
        balance_as_text,
        deposit_credit,
    )

    try:
        amount = Decimal(amount_usd)
    except InvalidOperation as error:
        typer.echo(
            "--monto-usd tiene que ser un número con PUNTO decimal (10 o 12.50); "
            f'llegó "{amount_usd}".'
        )
        raise typer.Exit(2) from error

    if not 0 < amount <= CEILING_DEPOSIT_USD:
        typer.echo(
            f"--monto-usd tiene que estar entre 0 (excluido) y {CEILING_DEPOSIT_USD} dólares; "
            f"llegó {amount}. El techo es del producto, no de la base: una recarga son ~10 US$ "
            "y un importe mayor es más probablemente un dedazo."
        )
        raise typer.Exit(2)

    # Decimal exacto: una fracción de micro se rechaza, no se redondea.
    micros = amount * MICROS_PER_DOLLAR
    if micros != micros.to_integral_value():
        typer.echo(
            f"--monto-usd no puede tener fracciones de micro (1 US$ = {MICROS_PER_DOLLAR} micros); "
            f"llegó {amount}, que son {micros} micros."
        )
        raise typer.Exit(2)

    with _session() as session:
        accounts = list(session.scalars(select(User).where(User.email == email)))
        if not accounts:
            typer.echo(
                f"No hay ninguna cuenta con el correo {email}. Este comando ACREDITA, no da de "
                "alta: la cuenta nace al entrar por Google (o con `leyes sesion-local`). "
                "Comprueba el correo antes de volver a intentarlo."
            )
            raise typer.Exit(2)
        if len(accounts) > 1:
            typer.echo(
                f"Hay {len(accounts)} cuentas con el correo {email} (ids "
                f"{', '.join(str(c.id) for c in accounts)}). El saldo es de una CUENTA y no de un "
                "correo, y este comando no puede elegir por ti."
            )
            raise typer.Exit(2)

        account = accounts[0]
        deposit_credit(session, account.id, int(micros))
        resulting = balance(session, account.id)
        session.commit()

    typer.echo(
        f"Depositado {amount_as_text(int(micros))} a {email} — saldo: {balance_as_text(resulting)}"
    )


if __name__ == "__main__":
    app()
