"""Mide las búsquedas con las consultas anotadas de golden.toml."""

from __future__ import annotations

import sys
import tomllib
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from sqlalchemy import select
from sqlalchemy.orm import Session

from leyes_pe.cli import _session
from leyes_pe.config import Config
from leyes_pe.db.models import Article, Law
from leyes_pe.engine.classify import classify
from leyes_pe.engine.models import QueryMode
from leyes_pe.engine.pipeline import ARTICLES_IN_CONTEXT, _expand, _retrieve
from leyes_pe.engine.protocols import Judge
from leyes_pe.indexing.full_text import search_text
from leyes_pe.llm import Telemetry
from leyes_pe.llm.openai import JudgeOpenAi, create_sdk_client
from leyes_pe.retrieval.embeddings import Bgem3Embedder, Embedder
from leyes_pe.retrieval.hybrid import search_hybrid

SET_PATH = Path(__file__).resolve().parent / "golden.toml"

DEFAULT_K = 10

MODES = ("cita_exacta", "termino_tecnico", "lenguaje_natural")

RESULTS_IN_THE_FAILURE = 5


@dataclass(frozen=True)
class Identity:
    law_kind: str
    law_number: str
    article: str

    def __str__(self) -> str:
        return f"{self.law_kind} {self.law_number} art. {self.article}"


@dataclass(frozen=True)
class GoldenQuery:
    id: int
    query: str
    mode: str
    subject: str
    relevant: tuple[Identity, ...]
    note: str


def load_set(route: Path = SET_PATH) -> list[GoldenQuery]:
    with route.open("rb") as file_path:
        raw = tomllib.load(file_path)

    entries = raw.get("consulta", [])
    if not entries:
        raise ValueError(f"{route} no tiene ninguna entrada [[consulta]]")

    question_set: list[GoldenQuery] = []
    seen: set[int] = set()
    for entry in entries:
        identifier = entry["id"]
        if identifier in seen:
            raise ValueError(f"id duplicado en el juego: {identifier}")
        seen.add(identifier)

        mode = entry["modo"]
        if mode not in MODES:
            raise ValueError(f"consulta {identifier}: modo desconocido {mode!r}")

        relevant = entry["relevantes"]
        if not relevant:
            raise ValueError(f"consulta {identifier}: sin artículos relevantes")

        question_set.append(
            GoldenQuery(
                id=identifier,
                query=entry["consulta"],
                mode=mode,
                subject=entry.get("materia", "sin_materia"),
                relevant=tuple(
                    Identity(
                        law_kind=r["norma_tipo"],
                        law_number=r["norma_numero"],
                        article=r["articulo"],
                    )
                    for r in relevant
                ),
                note=entry.get("nota", ""),
            )
        )

    missing = set(MODES) - {c.mode for c in question_set}
    if missing:
        raise ValueError(f"el juego no cubre los modos {sorted(missing)}")

    return question_set


def verify_set(session: Session, question_set: Iterable[GoldenQuery]) -> list[str]:
    absent: list[str] = []
    for query in question_set:
        for identity in query.relevant:
            exists = session.scalar(
                select(Article.id)
                .join(Law, Article.law_id == Law.id)
                .where(
                    Law.kind == identity.law_kind,
                    Law.number == identity.law_number,
                    Article.number == identity.article,
                )
                .limit(1)
            )
            if exists is None:
                absent.append(f"consulta {query.id}: {identity} NO existe en la base")
    return absent


SearchFunction = Callable[[str, int], list[tuple[Article, float]]]


@dataclass
class Scores:
    queries: int = 0
    hits: int = 0
    rr_sum: float = 0.0

    @property
    def recall(self) -> float:
        return self.hits / self.queries if self.queries else 0.0

    @property
    def mrr(self) -> float:
        return self.rr_sum / self.queries if self.queries else 0.0


@dataclass(frozen=True)
class Failure:
    query: GoldenQuery
    returned: tuple[tuple[Identity, float], ...]


@dataclass
class Measurement:
    k: int
    by_mode: dict[str, Scores] = field(default_factory=dict)
    failures: list[Failure] = field(default_factory=list)

    @property
    def total(self) -> Scores:
        aggregate = Scores()
        for scores in self.by_mode.values():
            aggregate.queries += scores.queries
            aggregate.hits += scores.hits
            aggregate.rr_sum += scores.rr_sum
        return aggregate

    def report(self) -> str:
        lines: list[str] = []
        lines.append(f"Recall@{self.k} y MRR por modo")
        lines.append("")
        lines.append(f"  {'modo':<18} {'n':>4} {'recall@' + str(self.k):>10} {'MRR':>8}")
        lines.append(f"  {'-' * 18} {'-' * 4} {'-' * 10} {'-' * 8}")
        for mode in MODES:
            scores = self.by_mode.get(mode, Scores())
            lines.append(
                f"  {mode:<18} {scores.queries:>4} {scores.recall:>10.3f} {scores.mrr:>8.3f}"
            )
        total = self.total
        lines.append(f"  {'-' * 18} {'-' * 4} {'-' * 10} {'-' * 8}")
        lines.append(f"  {'GLOBAL':<18} {total.queries:>4} {total.recall:>10.3f} {total.mrr:>8.3f}")
        lines.append("")
        lines.append(self._failures_report())
        return "\n".join(lines)

    def _failures_report(self) -> str:
        if not self.failures:
            return f"Sin fallos: las {self.total.queries} consultas traen un relevante en el top-{self.k}."

        lines = [f"Consultas falladas: {len(self.failures)} de {self.total.queries}", ""]
        for failure in sorted(self.failures, key=lambda f: (f.query.mode, f.query.id)):
            query = failure.query
            lines.append(f"  [{query.id:>2}] ({query.mode}) {query.query}")
            expected = " | ".join(str(i) for i in query.relevant)
            lines.append(f"       esperaba: {expected}")
            if not failure.returned:
                lines.append("       devolvió: NADA")
            else:
                for position, (identity, score) in enumerate(
                    failure.returned[:RESULTS_IN_THE_FAILURE], start=1
                ):
                    lines.append(f"       devolvió {position}. [{score:8.4f}] {identity}")
                remaining = len(failure.returned) - RESULTS_IN_THE_FAILURE
                if remaining > 0:
                    lines.append(f"       ... y {remaining} más")
            lines.append("")
        return "\n".join(lines)


def _identity_of(article: Article) -> Identity:
    return Identity(
        law_kind=article.law.kind,
        law_number=article.law.number,
        article=article.number,
    )


def measure(
    search: SearchFunction,
    question_set: Iterable[GoldenQuery],
    k: int = DEFAULT_K,
) -> Measurement:
    measurement = Measurement(k=k)
    for query in question_set:
        bucket = measurement.by_mode.setdefault(query.mode, Scores())
        bucket.queries += 1

        results = search(query.query, k)
        returned = tuple((_identity_of(a), p) for a, p in results[:k])

        expected_ones = set(query.relevant)
        hit_position = next(
            (i for i, (identity, _) in enumerate(returned, start=1) if identity in expected_ones),
            None,
        )
        if hit_position is None:
            measurement.failures.append(Failure(query=query, returned=returned))
        else:
            bucket.hits += 1
            bucket.rr_sum += 1.0 / hit_position

    return measurement


BASE_NAME = "BM25"
HYBRID_NAME = "híbrida"
PRODUCTION_NAME = "producción"

PRODUCTION_DESCRIPTION = "engine.pipeline: classify -> _expand (NATURAL) -> _retrieve"

NOTE_NOT_REPRODUCIBLE = (
    "OJO: los términos los escribe el modelo, así que esta columna NO es\n"
    "reproducible. Cuatro pasadas seguidas del 2026-08-11, mismo corpus y\n"
    "mismo código, dieron 0,682 · 0,636 · 0,591 · 0,636 en lenguaje_natural\n"
    "(15, 14, 13 y 14 aciertos de 22); las columnas de BM25 y de la híbrida\n"
    "salieron idénticas las cuatro veces. DOS consultas de diferencia aquí\n"
    "están dentro del ruido: para decidir con menos margen, varias pasadas."
)

WITHOUT_MEASURING = "NO MEDIDA"

GLOBAL = "GLOBAL"

MODE_WIDTH = 18
N_WIDTH = 4
PATH_WIDTH = 11

PROBE = "ping"

WITHOUT_PUNCTUATION = float("nan")


def _without_punctuation(articles: list[Article]) -> list[tuple[Article, float]]:
    return [(article, WITHOUT_PUNCTUATION) for article in articles]


@dataclass
class ProductionSearch:
    session: Session
    embedder: Embedder
    judge: Judge
    natural: int = 0
    expanded: int = 0
    terms: int = 0
    subquestions: int = 0

    def __call__(self, query: str, limit: int) -> list[tuple[Article, float]]:
        mode = classify(self.session, query)

        terms: list[str] = []
        subquestions: list[str] = []
        if mode is QueryMode.NATURAL:
            self.natural += 1
            expansion = _expand(self.judge, query)
            terms = expansion.terms
            subquestions = expansion.subquestions
            self.terms += len(terms)
            self.subquestions += len(subquestions)
            if terms or subquestions:
                self.expanded += 1

        return _without_punctuation(
            _retrieve(
                self.session,
                self.embedder,
                query,
                terms,
                limit,
                subquestions=subquestions,
            )
        )


def prepare_judge(
    config: Config,
    create_client: Callable[[Config], object] = create_sdk_client,
) -> tuple[JudgeOpenAi | None, str]:
    if not config.openai_api_key:
        return None, (
            "OPENAI_API_KEY está vacía: no hay con qué llamar al modelo que expande "
            "la consulta. Ponla en .env (ver .env.example)."
        )
    if not config.llm_fast_model:
        return None, (
            "LLM_FAST_MODEL está vacío: la clave está puesta, pero no hay a qué "
            "modelo llamar. Está vacío a propósito en el código; se rellena en .env."
        )

    telemetry = Telemetry()
    judge = JudgeOpenAi(
        client=create_client(config),
        model=config.llm_fast_model,
        telemetry=telemetry,
        max_article_characters=config.llm_max_article_characters,
        effort=config.llm_judge_effort,
    )
    judge.expand(PROBE)

    error = telemetry.calls[0].error
    if error:
        return None, (f"la clave está puesta y la llamada falla -- juez ({judge.model}): {error}")

    telemetry.empty_out()
    return judge, ""


def expansion_notice(natural: int, expanded: int, failed: int) -> str:
    parts: list[str] = []
    if failed:
        parts.append(
            f"{failed} llamadas al modelo fallaron: esas consultas se buscaron sin "
            "expandir y esta columna no es entera la de producción"
        )
    if not natural:
        parts.append(
            "el clasificador no mandó ni una consulta a NATURAL: no se expandió nada, "
            "así que esta columna es la híbrida con otro nombre"
        )
    elif not expanded:
        parts.append(
            f"ninguna de las {natural} consultas NATURAL trajo términos: la expansión "
            "no aportó nada y esta columna es la híbrida con otro nombre"
        )
    return "; ".join(parts)


def k_notice(k: int, articles_in_context: int = ARTICLES_IN_CONTEXT) -> str:
    if k == articles_in_context:
        return ""
    return (
        f"k = {k} y la tubería entrega {articles_in_context} artículos al redactor: "
        f"recall@{k} de la columna de producción no es lo que producción llega a enseñar"
    )


@dataclass(frozen=True)
class Channel:
    name: str
    description: str
    measurement: Measurement | None = None
    reason: str = ""
    notice: str = ""

    def __post_init__(self) -> None:
        if self.measurement is None and not self.reason:
            raise ValueError(
                f"vía {self.name!r} sin medición y sin motivo: '{WITHOUT_MEASURING}' sin decir "
                "por qué no se pudo medir no es más informativo que un cero"
            )
        if self.measurement is not None and self.reason:
            raise ValueError(
                f"vía {self.name!r} con medición y con motivo {self.reason!r}: "
                "o se midió o no se midió"
            )


@dataclass(frozen=True)
class Comparison:
    k: int
    distribution: dict[str, int]
    channels: tuple[Channel, ...]

    def discrepancies(self) -> list[str]:
        problems: list[str] = []
        for channel in self.channels:
            if channel.measurement is None:
                continue
            for mode in MODES:
                expected_rows = self.distribution.get(mode, 0)
                evaluated = channel.measurement.by_mode.get(mode, Scores()).queries
                if evaluated != expected_rows:
                    problems.append(
                        f"{channel.name}: el juego trae {expected_rows} consultas de {mode} "
                        f"y la vía evaluó {evaluated}"
                    )
        return problems

    def cell(self, channel: Channel, mode: str, metric: str) -> str:
        if channel.measurement is None:
            return WITHOUT_MEASURING
        scores = (
            channel.measurement.total
            if mode == GLOBAL
            else channel.measurement.by_mode.get(mode, Scores())
        )
        return f"{getattr(scores, metric):.3f}"

    def _row(self, label: str, n: str, cells: list[str]) -> str:
        return f"  {label:<{MODE_WIDTH}} {n:>{N_WIDTH}}" + "".join(
            f" {cell:>{PATH_WIDTH}}" for cell in cells
        )

    def _separator(self) -> str:
        return f"  {'-' * MODE_WIDTH} {'-' * N_WIDTH}" + "".join(
            f" {'-' * PATH_WIDTH}" for _ in self.channels
        )

    def _table(self, title: str, metric: str) -> list[str]:
        lines = [title, ""]
        lines.append(self._row("modo", "n", [channel.name for channel in self.channels]))
        lines.append(self._separator())
        for mode in MODES:
            lines.append(
                self._row(
                    mode,
                    str(self.distribution.get(mode, 0)),
                    [self.cell(channel, mode, metric) for channel in self.channels],
                )
            )
        lines.append(self._separator())
        lines.append(
            self._row(
                GLOBAL,
                str(sum(self.distribution.values())),
                [self.cell(channel, GLOBAL, metric) for channel in self.channels],
            )
        )
        return lines

    def report(self) -> str:
        lines = self._table(f"Recall@{self.k} por vía y por modo", "recall")
        lines.append("")
        lines += self._table(f"MRR@{self.k} por vía y por modo", "mrr")
        lines.append("")
        lines.append("Qué es cada vía, y qué se pudo medir de ella:")
        for channel in self.channels:
            for number, paragraph in enumerate(channel.description.split("\n")):
                label = channel.name if number == 0 else ""
                lines.append(f"  {label:<{PATH_WIDTH}}  {paragraph}")
            if channel.measurement is None:
                lines.append(f"  {'':<{PATH_WIDTH}}  {WITHOUT_MEASURING}: {channel.reason}")
            elif channel.notice:
                lines.append(f"  {'':<{PATH_WIDTH}}  AVISO: {channel.notice}")
        for channel in self.channels:
            if channel.measurement is None:
                continue
            lines.append("")
            lines.append(f"--- fallos de {channel.name} " + "-" * (60 - len(channel.name)))
            lines.append(channel.measurement._failures_report())
        return "\n".join(lines)


def main() -> int:
    question_set = load_set()

    print(f"Juego dorado: {SET_PATH}")
    print(f"Consultas cargadas: {len(question_set)}")
    distribution = {mode: sum(1 for c in question_set if c.mode == mode) for mode in MODES}
    for mode, how_many_rows in distribution.items():
        print(f"  {mode:<18} {how_many_rows:>3}")
    relevant = sum(len(c.relevant) for c in question_set)
    print(f"Identidades relevantes anotadas: {relevant}")
    print()

    config = Config()

    judge, reason = prepare_judge(config)
    if judge is None:
        print(f"Vía de producción: {WITHOUT_MEASURING}.")
        print(f"  {reason}")
        print("  Las otras dos vías no necesitan el modelo y se miden igual.")
    else:
        print(f"Vía de producción: juez {judge.model}, y el proveedor responde a la sonda.")
    print()

    embedder = Bgem3Embedder(config)

    with _session() as session:
        absent = verify_set(session, question_set)
        if absent:
            print("CONTROL DE VALIDEZ FALLADO: hay identidades que no existen en la base.")
            print("La medición se aborta: contarían como fallos y no lo son.")
            for line in absent:
                print(f"  {line}")
            return 1
        print(f"Control de validez: las {relevant} identidades anotadas existen en la base.")
        print()

        def bm25(query: str, limit: int) -> list[tuple[Article, float]]:
            return search_text(session, query, limit)

        def hybrid(query: str, limit: int) -> list[tuple[Article, float]]:
            return search_hybrid(session, embedder, query, limit=limit)

        print(f"Midiendo {BASE_NAME}...")
        channels = [
            Channel(
                BASE_NAME,
                "indexing.full_text.search_text",
                measurement=measure(bm25, question_set, k=DEFAULT_K),
            )
        ]
        print(f"Midiendo {HYBRID_NAME}... (carga BGE-M3 la primera vez, ~48 s)")
        channels.append(
            Channel(
                HYBRID_NAME,
                f"retrieval.hybrid.search_hybrid con {embedder.name}",
                measurement=measure(hybrid, question_set, k=DEFAULT_K),
            )
        )

        if judge is None:
            channels.append(Channel(PRODUCTION_NAME, PRODUCTION_DESCRIPTION, reason=reason))
        else:
            print(f"Midiendo {PRODUCTION_NAME}... (una llamada al modelo por consulta NATURAL)")
            production = ProductionSearch(session, embedder, judge)
            measurement = measure(production, question_set, k=DEFAULT_K)
            calls = judge.telemetry.calls
            channels.append(
                Channel(
                    PRODUCTION_NAME,
                    f"{PRODUCTION_DESCRIPTION}; {production.natural} consultas a NATURAL, "
                    f"{production.expanded} expandidas, {production.terms} términos, "
                    f"{production.subquestions} sub-preguntas, "
                    f"{len(calls)} llamadas a {judge.model}"
                    f"\n{NOTE_NOT_REPRODUCIBLE}",
                    measurement=measurement,
                    notice=expansion_notice(
                        production.natural,
                        production.expanded,
                        sum(1 for call_made in calls if call_made.error),
                    ),
                )
            )

    comparison = Comparison(k=DEFAULT_K, distribution=distribution, channels=tuple(channels))
    problems = comparison.discrepancies()
    if problems:
        print("ERROR DEL INSTRUMENTO: alguna vía no evaluó el juego que se cargó.")
        for problem in problems:
            print(f"  {problem}")
        return 1

    mismatch = k_notice(DEFAULT_K)
    if mismatch:
        print(f"AVISO: {mismatch}")
        print()

    print("=" * 78)
    print("LAS TRES VÍAS, SOBRE EL MISMO CORPUS Y EN LA MISMA SESIÓN")
    print("=" * 78)
    print()
    print(comparison.report())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
