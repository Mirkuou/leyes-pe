"""Mide cuántos de los artículos necesarios llegan en preguntas de desarrollo."""

from __future__ import annotations

import argparse
import sys
import tomllib
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from sqlalchemy import select
from sqlalchemy.orm import Session

from eval.measure import Identity, _identity_of
from leyes_pe.cli import _session
from leyes_pe.config import Config
from leyes_pe.db.models import Article, Law
from leyes_pe.engine.models import FailureReason
from leyes_pe.engine.pipeline import (
    ARTICLES_IN_CONTEXT,
    ARTICLES_IN_CONTEXT_WITH_SUBQUESTIONS,
    _retrieve,
    respond,
)
from leyes_pe.llm import LlmCall, Telemetry
from leyes_pe.llm.openai import check_credentials, create_writer_and_judge, total_cost
from leyes_pe.retrieval.embeddings import Bgem3Embedder, Embedder

SET_PATH = Path(__file__).resolve().parent / "trial.toml"

DOMAINS = ("sucesiones", "contratos", "laboral", "propiedad", "familia", "societario")

MINIMUM_KEY_ARTICLES = 4
MAXIMUM_KEY_ARTICLES = 8

RESULTS_IN_THE_FAILURE = ARTICLES_IN_CONTEXT


@dataclass(frozen=True)
class KeyArticle:
    identity: Identity
    because: str


@dataclass(frozen=True)
class TrialQuestion:
    id: int
    question: str
    domain: str
    key_articles: tuple[KeyArticle, ...]
    note: str

    @property
    def identities(self) -> tuple[Identity, ...]:
        return tuple(key.identity for key in self.key_articles)


def load_trial(route: Path = SET_PATH) -> list[TrialQuestion]:
    with route.open("rb") as file_path:
        raw = tomllib.load(file_path)

    entries = raw.get("pregunta", [])
    if not entries:
        raise ValueError(f"{route} no tiene ninguna entrada [[pregunta]]")

    question_set: list[TrialQuestion] = []
    seen: set[int] = set()
    for entry in entries:
        identifier = entry["id"]
        if identifier in seen:
            raise ValueError(f"id duplicado en el juego: {identifier}")
        seen.add(identifier)

        domain = entry["dominio"]
        if domain not in DOMAINS:
            raise ValueError(f"pregunta {identifier}: dominio desconocido {domain!r}")

        raw_rows = entry["articulos_clave"]
        if not raw_rows:
            raise ValueError(f"pregunta {identifier}: sin artículos clave")
        if not MINIMUM_KEY_ARTICLES <= len(raw_rows) <= MAXIMUM_KEY_ARTICLES:
            raise ValueError(
                f"pregunta {identifier}: {len(raw_rows)} artículos clave, y el juego "
                f"pide entre {MINIMUM_KEY_ARTICLES} y {MAXIMUM_KEY_ARTICLES}"
            )

        keys: list[KeyArticle] = []
        annotated: set[Identity] = set()
        for raw_row in raw_rows:
            identity = Identity(
                law_kind=raw_row["norma_tipo"],
                law_number=raw_row["norma_numero"],
                article=raw_row["articulo"],
            )
            if identity in annotated:
                raise ValueError(f"pregunta {identifier}: {identity} anotado dos veces")
            annotated.add(identity)
            keys.append(KeyArticle(identity=identity, because=raw_row["porque"]))

        question_set.append(
            TrialQuestion(
                id=identifier,
                question=entry["pregunta"],
                domain=domain,
                key_articles=tuple(keys),
                note=entry.get("nota", ""),
            )
        )

    missing = set(DOMAINS) - {p.domain for p in question_set}
    if missing:
        raise ValueError(f"el juego no cubre los dominios {sorted(missing)}")

    return question_set


def filter_by_id(question_set: list[TrialQuestion], identifier: int) -> list[TrialQuestion]:
    chosen = [question for question in question_set if question.id == identifier]
    if not chosen:
        raise ValueError(
            f"el juego no tiene ninguna pregunta con id {identifier}; "
            f"los ids son {[p.id for p in question_set]}"
        )
    return chosen


def verify_trial(session: Session, question_set: Iterable[TrialQuestion]) -> None:
    absent: list[str] = []
    for question in question_set:
        for identity in question.identities:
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
                absent.append(f"pregunta {question.id}: {identity} NO existe en la base")
    if absent:
        raise ValueError(
            "hay artículos clave que no existen en la base; la medición se aborta "
            "porque contarían como no cubiertos y no lo son:\n  " + "\n  ".join(absent)
        )


RetrieveFunction = Callable[[str, int], Sequence[Identity]]

NOTICE_WITHOUT_EXPANSION = (
    "ESTA VÍA BUSCA CON LA PREGUNTA TAL CUAL, sin expandir. El producto sí\n"
    "expande por la vía natural (una llamada al juez, `_expand`), así que\n"
    "esto es un SUELO y no lo que el producto enseña: lo que se puede\n"
    "recuperar sin ayuda del modelo. Se hace así para que sea gratis y, sobre\n"
    "todo, reproducible -- los términos los escribe el modelo y no salen\n"
    "iguales dos veces (medido en `measure.py`: 0,682 · 0,636 · 0,591 · 0,636).\n"
    "La expansión con sub-preguntas es lo que E3 añade, y contra este suelo\n"
    "tendrá que demostrar que aporta."
)


def k_declaration() -> str:
    return (
        f"K = {ARTICLES_IN_CONTEXT} artículos, leído de "
        f"`engine.pipeline.ARTICLES_IN_CONTEXT` -- el tope que la tubería le "
        f"entrega al redactor, no una copia de este arnés."
    )


@dataclass(frozen=True)
class Coverage:
    question: TrialQuestion
    retrieved: tuple[Identity, ...]

    @property
    def found(self) -> tuple[Identity, ...]:
        brought = set(self.retrieved)
        return tuple(i for i in self.question.identities if i in brought)

    @property
    def missing(self) -> tuple[Identity, ...]:
        brought = set(self.retrieved)
        return tuple(i for i in self.question.identities if i not in brought)

    @property
    def total(self) -> int:
        return len(self.question.identities)

    @property
    def covered(self) -> int:
        return len(self.found)

    @property
    def fraction(self) -> float:
        return self.covered / self.total if self.total else 0.0

    @property
    def complete(self) -> bool:
        return self.total > 0 and self.covered == self.total


@dataclass
class TrialMeasurement:
    k: int
    coverages: list[Coverage] = field(default_factory=list)

    @property
    def total_keys(self) -> int:
        return sum(c.total for c in self.coverages)

    @property
    def covered_keys(self) -> int:
        return sum(c.covered for c in self.coverages)

    @property
    def fraction(self) -> float:
        return self.covered_keys / self.total_keys if self.total_keys else 0.0

    @property
    def complete_rows(self) -> int:
        return sum(1 for c in self.coverages if c.complete)

    def report(self) -> str:
        lines: list[str] = [f"COBERTURA DE ARTÍCULOS CLAVE (top-{self.k})", ""]
        lines.append(NOTICE_WITHOUT_EXPANSION)
        lines.append("")
        header = f"  {'id':>2}  {'dominio':<12} {'cubiertos':>10} {'fracción':>9}  completa"
        lines.append(header)
        lines.append("  " + "-" * (len(header) - 2))
        for coverage in self.coverages:
            lines.append(
                f"  {coverage.question.id:>2}  {coverage.question.domain:<12} "
                f"{f'{coverage.covered}/{coverage.total}':>10} "
                f"{coverage.fraction:>9.3f}  {'sí' if coverage.complete else 'no'}"
            )
        lines.append("  " + "-" * (len(header) - 2))
        lines.append(
            f"  {'':>2}  {'GLOBAL':<12} "
            f"{f'{self.covered_keys}/{self.total_keys}':>10} "
            f"{self.fraction:>9.3f}  {self.complete_rows}/{len(self.coverages)} preguntas"
        )
        lines.append("")
        lines.append(self._report_of_what_is_missing())
        return "\n".join(lines)

    def _report_of_what_is_missing(self) -> str:
        incomplete = [c for c in self.coverages if not c.complete]
        if not incomplete:
            return (
                f"Sin huecos: las {len(self.coverages)} preguntas traen sus "
                f"{self.total_keys} artículos clave en el top-{self.k}."
            )

        lines = ["LO QUE NO LLEGÓ AL CONTEXTO, Y LO QUE OCUPÓ SU SITIO", ""]
        for coverage in incomplete:
            question = coverage.question
            lines.append(
                f"  [{question.id}] {question.domain} -- "
                f"{len(coverage.missing)} de {coverage.total} fuera"
            )
            lines.append(f"      {question.question}")
            for identity in coverage.missing:
                lines.append(f"      falta:  {identity}")
            if not coverage.retrieved:
                lines.append("      trajo:  NADA")
            for position, identity in enumerate(
                coverage.retrieved[:RESULTS_IN_THE_FAILURE], start=1
            ):
                mark = "*" if identity in set(question.identities) else " "
                lines.append(f"      trajo: {mark}{position:>2}. {identity}")
            lines.append("")
        lines.append("  (* = artículo clave; los demás son lo que ocupó las plazas)")
        return "\n".join(lines)


def measure_coverage(
    retrieve: RetrieveFunction,
    question_set: Iterable[TrialQuestion],
    k: int = ARTICLES_IN_CONTEXT,
) -> TrialMeasurement:
    measurement = TrialMeasurement(k=k)
    for question in question_set:
        retrieved = tuple(retrieve(question.question, k))[:k]
        measurement.coverages.append(Coverage(question=question, retrieved=retrieved))
    return measurement


def engine_retrieval(session: Session, embedder: Embedder) -> RetrieveFunction:
    def retrieve(query: str, k: int) -> list[Identity]:
        return [_identity_of(article) for article in _retrieve(session, embedder, query, [], k)]

    return retrieve


ESTIMATED_COST_PER_QUESTION_USD = 0.02


@dataclass
class Delivery:
    question_id: int
    domain: str
    has_answer: bool
    mode: str
    retries: int
    terms: tuple[str, ...]
    verified_citations: int
    failed: tuple[tuple[int, str, str], ...]
    total_keys: int
    retrieved_keys: int
    cited_keys: int
    input_tokens: int
    output_tokens: int
    dollars: float
    without_rate: int
    text: str | None
    subquestions: tuple[str, ...] = ()


def _delivery_of(question: TrialQuestion, answer, calls: list[LlmCall]) -> Delivery:
    retrieved = {_identity_of(a) for a in answer.retrieved_articles}
    cited = {_identity_of(c.article) for c in answer.citations}
    annotated = set(question.identities)
    dollars, without_rate = total_cost(calls)
    return Delivery(
        question_id=question.id,
        domain=question.domain,
        has_answer=answer.has_answer,
        mode=str(answer.mode),
        retries=answer.retries,
        terms=tuple(answer.expanded_terms),
        subquestions=tuple(answer.subquestions),
        verified_citations=len(answer.citations),
        failed=tuple((f.mark, str(f.reason), f.assertion) for f in answer.failed),
        total_keys=len(annotated),
        retrieved_keys=len(annotated & retrieved),
        cited_keys=len(annotated & cited),
        input_tokens=sum(ll.input_tokens for ll in calls),
        output_tokens=sum(ll.output_tokens for ll in calls),
        dollars=dollars,
        without_rate=without_rate,
        text=answer.text,
    )


def deliveries_report(deliveries: list[Delivery]) -> str:
    if not deliveries:
        return "ENTREGA: no se corrió ninguna pregunta."

    lines = ["ENTREGA POR PREGUNTA (el motor de verdad, con redactor y juez)", ""]
    header = (
        f"  {'id':>2} {'dominio':<12} {'modo':<8} {'resp':>5} {'citas':>6} {'fall':>5} "
        f"{'reint':>6} {'clave rec':>10} {'clave cit':>10} {'tok in':>8} {'tok out':>8} "
        f"{'$':>9}"
    )
    lines += [header, "  " + "-" * (len(header) - 2)]
    for delivery in deliveries:
        lines.append(
            f"  {delivery.question_id:>2} {delivery.domain:<12} {delivery.mode:<8} "
            f"{'sí' if delivery.has_answer else 'NO':>5} "
            f"{delivery.verified_citations:>6} {len(delivery.failed):>5} "
            f"{delivery.retries:>6} "
            f"{delivery.retrieved_keys:>6}/{delivery.total_keys:<3} "
            f"{delivery.cited_keys:>6}/{delivery.total_keys:<3} "
            f"{delivery.input_tokens:>8} {delivery.output_tokens:>8} "
            f"{delivery.dollars:>9.5f}"
        )
    lines.append("  " + "-" * (len(header) - 2))
    delivered = sum(1 for e in deliveries if e.has_answer)
    dollars = sum(e.dollars for e in deliveries)
    lines.append(
        f"  {'':>2} {'GLOBAL':<12} {'':<8} {delivered:>3}/{len(deliveries):<1} "
        f"{sum(e.verified_citations for e in deliveries):>6} "
        f"{sum(len(e.failed) for e in deliveries):>5} "
        f"{sum(e.retries for e in deliveries):>6} "
        f"{sum(e.retrieved_keys for e in deliveries):>6}"
        f"/{sum(e.total_keys for e in deliveries):<3} "
        f"{sum(e.cited_keys for e in deliveries):>6}"
        f"/{sum(e.total_keys for e in deliveries):<3} "
        f"{sum(e.input_tokens for e in deliveries):>8} "
        f"{sum(e.output_tokens for e in deliveries):>8} "
        f"{dollars:>9.5f}"
    )
    lines.append("")
    lines.append(f"  coste medido por consulta: {dollars / len(deliveries):.5f} $")
    without_rate = sum(e.without_rate for e in deliveries)
    if without_rate:
        lines.append(
            f"  AVISO: {without_rate} llamadas sin tarifa conocida; el coste está POR "
            f"DEBAJO del real."
        )
    return "\n".join(lines)


def decomposition_report(deliveries: list[Delivery]) -> str:
    with_parts = [e for e in deliveries if e.subquestions]
    if not with_parts:
        return (
            "DESCOMPOSICIÓN: el juez no partió ninguna pregunta, así que las "
            f"{len(deliveries)} corrieron con el tope de siempre."
        )

    header = (
        f"DESCOMPOSICIÓN: {len(with_parts)} de {len(deliveries)} preguntas partidas "
        f"(las partidas corren con {ARTICLES_IN_CONTEXT_WITH_SUBQUESTIONS} plazas "
        f"de contexto; las demás con {ARTICLES_IN_CONTEXT})"
    )
    lines = [header, ""]
    for delivery in deliveries:
        lines.append(f"  [{delivery.question_id}] {delivery.domain}")
        if not delivery.subquestions:
            lines.append("      (sin partir)")
        for sub in delivery.subquestions:
            lines.append(f"      - {sub}")
    return "\n".join(lines)


def outages_report(deliveries: list[Delivery]) -> str:
    outages = [(e, f) for e in deliveries for f in e.failed]
    if not outages:
        return "CITAS CAÍDAS: ninguna."

    by_reason: dict[str, int] = {}
    for _, (_, reason, _) in outages:
        by_reason[reason] = by_reason.get(reason, 0) + 1

    lines = [f"CITAS CAÍDAS: {len(outages)}", ""]
    for reason in (
        str(FailureReason.NOT_RETRIEVED),
        str(FailureReason.NOT_SUPPORTED),
        str(FailureReason.JUDGE_WITHOUT_VERDICT),
    ):
        lines.append(f"  {reason:<20} {by_reason.get(reason, 0)}")
    lines.append("")
    for delivery, (mark, reason, assertion) in outages:
        lines.append(f"  [{delivery.question_id}] ({reason}) marca [{mark}]")
        lines.append(f"      {assertion}")
    return "\n".join(lines)


def run_deliveries(
    session: Session,
    embedder: Embedder,
    question_set: list[TrialQuestion],
    writer,
    judge,
    telemetry: Telemetry,
) -> list[Delivery]:
    deliveries: list[Delivery] = []
    for number, question in enumerate(question_set, start=1):
        telemetry.empty_out()
        answer = respond(session, embedder, question.question, writer=writer, judge=judge)
        delivery = _delivery_of(question, answer, telemetry.empty_out())
        deliveries.append(delivery)
        print(
            f"  [{number}/{len(question_set)}] {'OK ' if delivery.has_answer else 'SIN'} "
            f"{delivery.domain:<12} citas={delivery.verified_citations:<3} "
            f"fall={len(delivery.failed):<3} {delivery.dollars:.5f} $"
        )
    return deliveries


def main() -> int:
    parts = argparse.ArgumentParser(description="Mide el juego de ensayo.")
    parts.add_argument(
        "--con-respuestas",
        dest="with_answers",
        action="store_true",
        help="además de la cobertura, corre el motor entero. CUESTA DINERO.",
    )
    parts.add_argument(
        "--con-texto",
        dest="with_text",
        action="store_true",
        help="con --con-respuestas, imprime también la respuesta redactada entera.",
    )
    parts.add_argument(
        "--solo",
        dest="only",
        type=int,
        metavar="ID",
        help=(
            "corre SOLO la pregunta con este id. Para la prueba de humo de un "
            "cambio del redactor: una pregunta de pago en vez de seis."
        ),
    )
    args = parts.parse_args()

    question_set = load_trial()

    print(f"Juego de ensayo: {SET_PATH}")
    print(f"Preguntas cargadas: {len(question_set)}")

    if args.only is not None:
        try:
            question_set = filter_by_id(question_set, args.only)
        except ValueError as failure:
            print(f"FILTRO INVÁLIDO: {failure}")
            return 1
        print(
            f"--solo {args.only}: se mide UNA pregunta ({question_set[0].domain}) y "
            f"las demás NO se corren."
        )
    for domain in DOMAINS:
        how_many_rows = sum(1 for p in question_set if p.domain == domain)
        keys = sum(len(p.key_articles) for p in question_set if p.domain == domain)
        print(f"  {domain:<14} {how_many_rows:>2} pregunta(s), {keys:>2} artículos clave")
    print(f"Artículos clave anotados: {sum(len(p.key_articles) for p in question_set)}")
    print(k_declaration())
    print()

    config = Config()

    writer = judge = None
    telemetry = Telemetry()
    if args.with_answers:
        if not config.openai_api_key:
            print("NO SE PUEDE CORRER LA VÍA (b): OPENAI_API_KEY está vacía.")
            print("  Sin clave no hay redactor ni juez, y este arnés no inventa una")
            print("  tabla de ceros: un cero de «no lo medí» y un cero medido se leen")
            print("  igual. Ponla en .env (ver .env.example) y vuelve a correrlo.")
            print("  La vía (a) no necesita clave: córrela sin --con-respuestas.")
            return 2
        print("VÍA (b) PEDIDA: esto CUESTA DINERO de verdad.")
        print(
            f"  {len(question_set)} pregunta(s) x ~{ESTIMATED_COST_PER_QUESTION_USD:.2f} $ "
            f"estimados = ~{len(question_set) * ESTIMATED_COST_PER_QUESTION_USD:.2f} $ "
            f"(estimación; el coste MEDIDO sale al final)."
        )
        print(f"  redactor: {config.llm_model}   juez: {config.llm_fast_model}")
        writer, judge = create_writer_and_judge(config, telemetry)
        problem = check_credentials(judge, writer)
        if problem is not None:
            print("CONTROL DE VALIDEZ FALLADO: la primera llamada al proveedor no funciona.")
            print(f"  {problem}")
            print("  La medición se aborta: saldrían 6 preguntas sin respuesta y no")
            print("  serían del motor.")
            return 1
        telemetry.empty_out()
        print("  control de validez: el proveedor responde.")
        print()

    embedder = Bgem3Embedder(config)

    with _session() as session:
        try:
            verify_trial(session, question_set)
        except ValueError as failure:
            print("CONTROL DE VALIDEZ FALLADO.")
            print(f"  {failure}")
            return 1
        print(
            f"Control de validez: los {sum(len(p.key_articles) for p in question_set)} "
            f"artículos clave anotados existen en la base."
        )
        print()

        print(f"Midiendo cobertura... (carga {embedder.name} la primera vez, ~48 s)")
        print()
        measurement = measure_coverage(
            engine_retrieval(session, embedder), question_set, k=ARTICLES_IN_CONTEXT
        )
        print("=" * 78)
        print(measurement.report())

        if not args.with_answers:
            return 0

        print()
        print("=" * 78)
        print("VÍA (b): el motor entero, una pasada")
        print()
        deliveries = run_deliveries(session, embedder, question_set, writer, judge, telemetry)
        print()
        print(deliveries_report(deliveries))
        print()
        print(decomposition_report(deliveries))
        print()
        print(outages_report(deliveries))
        if args.with_text:
            print()
            print("LAS RESPUESTAS, ENTERAS")
            for delivery in deliveries:
                print()
                print(f"  --- [{delivery.question_id}] {delivery.domain} " + "-" * 40)
                print(delivery.text if delivery.text else "  (sin respuesta)")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
