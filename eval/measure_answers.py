"""Mide las respuestas del motor y su verificador de citas. Gasta crédito del LLM."""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from eval.measure import MODES, GoldenQuery, Identity, load_set, verify_set
from leyes_pe.cli import _session
from leyes_pe.config import Config
from leyes_pe.db.models import Article, Law
from leyes_pe.engine.citations import verify_mechanically
from leyes_pe.engine.classify import classify
from leyes_pe.engine.models import FailureReason, QueryMode, Verdict
from leyes_pe.engine.pipeline import ARTICLES_IN_CONTEXT, _retrieve, respond
from leyes_pe.llm import STAGES, LlmCall, Telemetry
from leyes_pe.llm.openai import (
    check_credentials,
    create_writer_and_judge,
    total_cost,
)
from leyes_pe.retrieval.embeddings import Bgem3Embedder

DEFAULT_OUTPUT = ROOT / "eval" / ".ultima-medicion.json"

ANNOTATED_MODE_TO_MODE = {
    "cita_exacta": QueryMode.EXACT,
    "termino_tecnico": QueryMode.TECHNICAL,
    "lenguaje_natural": QueryMode.NATURAL,
}

BUILT_CASES = 120

SEED_VALUE = 20260805


@dataclass
class MeasuredCitation:
    mark: int
    article_id: int
    identity: str
    assertion: str
    status: str


@dataclass
class FailedMeasured:
    mark: int
    reason: str
    assertion: str
    article_id: int | None


@dataclass
class QueryResult:
    id: int
    query: str
    annotated_mode: str
    classified_mode: str
    subject: str
    relevant: list[str]
    has_answer: bool
    text: str | None
    retries: int
    expanded_terms: list[str]
    retrieved_articles: list[int]
    recovered_identities: list[str]
    citations: list[MeasuredCitation]
    failed: list[FailedMeasured]
    first_attempt_failures: list[FailedMeasured]
    calls: list[dict]
    seconds: float
    subquestions: list[str] = field(default_factory=list)


def _identity(article: Article) -> str:
    return f"{article.law.kind} {article.law.number} art. {article.number}"


@dataclass
class NotingWriter:
    writer: object
    failures_of_the_first_attempt: list[FailedMeasured] = field(default_factory=list)

    def compose(self, query, articles, failures=None):
        if failures:
            self.failures_of_the_first_attempt.extend(
                FailedMeasured(
                    mark=f.mark,
                    reason=str(f.reason),
                    assertion=f.assertion,
                    article_id=f.article.id if f.article is not None else None,
                )
                for f in failures
            )
        return self.writer.compose(query, articles, failures)


def run_answers(
    session: Session,
    embedder,
    question_set: list[GoldenQuery],
    writer,
    judge,
    telemetry: Telemetry,
) -> list[QueryResult]:
    results: list[QueryResult] = []
    for number, golden in enumerate(question_set, start=1):
        telemetry.empty_out()
        spy = NotingWriter(writer)
        startup = time.perf_counter()
        answer = respond(session, embedder, golden.query, writer=spy, judge=judge)
        seconds = time.perf_counter() - startup
        calls = telemetry.empty_out()

        results.append(
            QueryResult(
                id=golden.id,
                query=golden.query,
                annotated_mode=golden.mode,
                classified_mode=str(answer.mode),
                subject=golden.subject,
                relevant=[str(i) for i in golden.relevant],
                has_answer=answer.has_answer,
                text=answer.text,
                retries=answer.retries,
                expanded_terms=list(answer.expanded_terms),
                subquestions=list(answer.subquestions),
                retrieved_articles=[a.id for a in answer.retrieved_articles],
                recovered_identities=[_identity(a) for a in answer.retrieved_articles],
                citations=[
                    MeasuredCitation(
                        mark=c.mark,
                        article_id=c.article.id,
                        identity=_identity(c.article),
                        assertion=c.assertion,
                        status=c.status,
                    )
                    for c in answer.citations
                ],
                failed=[
                    FailedMeasured(
                        mark=f.mark,
                        reason=str(f.reason),
                        assertion=f.assertion,
                        article_id=f.article.id if f.article is not None else None,
                    )
                    for f in answer.failed
                ],
                first_attempt_failures=list(spy.failures_of_the_first_attempt),
                calls=[asdict(ll) for ll in calls],
                seconds=seconds,
            )
        )
        status = "OK " if answer.has_answer else "SIN"
        print(
            f"  [{number:>2}/{len(question_set)}] {status} {golden.mode:<16} "
            f"citas={len(answer.citations):<3} fall={len(answer.failed):<3} "
            f"{seconds:>5.1f}s  {golden.query[:52]}"
        )
    return results


@dataclass
class InjectionResult:
    cases: int = 0
    caught: int = 0
    escaped: list[str] = field(default_factory=list)

    @property
    def ratio(self) -> float:
        return self.caught / self.cases if self.cases else 0.0


def injected_mark(mark: int, how_many: int) -> int:
    return how_many + 1 + (mark % 7)


def catches_the_injection(text: str, how_many: int, false: int) -> bool:
    _, failed = verify_mechanically(text, [None] * how_many)  # type: ignore[arg-type]
    return any(f.mark == false and f.reason is FailureReason.NOT_RETRIEVED for f in failed)


def measure_injection(results: list[QueryResult]) -> InjectionResult:
    measurement = InjectionResult()
    for result in results:
        if not result.text or not result.citations:
            continue
        how_many = len(result.retrieved_articles)

        for citation in result.citations:
            false = injected_mark(citation.mark, how_many)
            injected_text = result.text.replace(f"[{citation.mark}]", f"[{false}]", 1)
            if injected_text == result.text:
                continue
            measurement.cases += 1

            if catches_the_injection(injected_text, how_many, false):
                measurement.caught += 1
            else:
                measurement.escaped.append(
                    f"consulta {result.id}: [{citation.mark}] -> [{false}] no se atrapo"
                )
    return measurement


@dataclass
class JudgeResult:
    cases: int = 0
    does_not_support: int = 0
    without_verdict: int = 0
    supports: int = 0
    examples: list[str] = field(default_factory=list)

    @property
    def rejects(self) -> int:
        return self.does_not_support + self.without_verdict

    @property
    def rejection_ratio(self) -> float:
        return self.rejects / self.cases if self.cases else 0.0

    @property
    def ratio_accepts(self) -> float:
        return self.supports / self.cases if self.cases else 0.0


def _sample_articles(session: Session, how_many: int) -> list[Article]:
    candidates = list(
        session.execute(
            select(Article)
            .join(Law, Article.law_id == Law.id)
            .where(
                Article.status == "vigente",
                func.length(Article.text).between(180, 450),
                Article.text.like("%.%"),
            )
            .order_by(Article.id)
        ).scalars()
    )
    generator = random.Random(SEED_VALUE)
    generator.shuffle(candidates)

    by_law: dict[int, Article] = {}
    for article in candidates:
        by_law.setdefault(article.law_id, article)
        if len(by_law) >= how_many:
            break
    return list(by_law.values())[:how_many]


def _assertion_of(article: Article) -> str:
    text = (article.text or "").replace("\n", " ")
    for chunk in text.split(". "):
        clean_one = chunk.strip()
        if len(clean_one) >= 60:
            return clean_one.rstrip(".") + "."
    return text[:200].strip()


def _judge_in_parallel(judge, couples: list[tuple[str, Article]]) -> list[Verdict]:
    if not couples:
        return []
    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(lambda p: judge.supports(p[0], p[1]), couples))


def measure_crossing(judge, articles: list[Article]) -> JudgeResult:
    couples: list[tuple[str, Article]] = []
    for position, article in enumerate(articles):
        other = articles[(position + len(articles) // 2) % len(articles)]
        if other.law_id != article.law_id:
            couples.append((_assertion_of(article), other))

    measurement = JudgeResult()
    for (assertion, other), verdict in zip(
        couples, _judge_in_parallel(judge, couples), strict=True
    ):
        _accumulate(measurement, verdict)
        if verdict is Verdict.SUPPORTS and len(measurement.examples) < 5:
            measurement.examples.append(
                f"ACEPTA el cruce: «{assertion[:90]}» contra {_identity(other)}"
            )
    return measurement


def measure_self_pairs(judge, articles: list[Article]) -> JudgeResult:
    couples = [(_assertion_of(a), a) for a in articles]

    measurement = JudgeResult()
    for (assertion, article), verdict in zip(
        couples, _judge_in_parallel(judge, couples), strict=True
    ):
        _accumulate(measurement, verdict)
        if verdict is not Verdict.SUPPORTS and len(measurement.examples) < 5:
            measurement.examples.append(
                f"RECHAZA ({verdict}) su propio articulo: «{assertion[:90]}» "
                f"en {_identity(article)}"
            )
    return measurement


def measure_review(judge, session: Session, results: list[QueryResult]) -> JudgeResult:
    couples: list[tuple[str, Article]] = []
    from_which_query: list[int] = []
    for result in results:
        for citation in result.citations:
            article = session.get(Article, citation.article_id)
            if article is not None:
                couples.append((citation.assertion, article))
                from_which_query.append(result.id)

    measurement = JudgeResult()
    for (assertion, _), verdict, query_id in zip(
        couples, _judge_in_parallel(judge, couples), from_which_query, strict=True
    ):
        _accumulate(measurement, verdict)
        if verdict is not Verdict.SUPPORTS and len(measurement.examples) < 5:
            measurement.examples.append(
                f"consulta {query_id}: ahora {verdict} sobre «{assertion[:80]}»"
            )
    return measurement


def _accumulate(measurement: JudgeResult, verdict: Verdict) -> None:
    measurement.cases += 1
    if verdict is Verdict.SUPPORTS:
        measurement.supports += 1
    elif verdict is Verdict.DOES_NOT_SUPPORT:
        measurement.does_not_support += 1
    else:
        measurement.without_verdict += 1


@dataclass
class ExpansionResult:
    queries: int = 0
    hit_count_with: int = 0
    hit_count_without: int = 0
    wins_with: list[int] = field(default_factory=list)
    loses_with: list[int] = field(default_factory=list)


def measure_expansion(
    session: Session, embedder, question_set: list[GoldenQuery], results: list[QueryResult]
) -> ExpansionResult:
    measurement = ExpansionResult()
    by_id = {r.id: r for r in results}

    for golden in question_set:
        result = by_id.get(golden.id)
        if result is None or not (result.expanded_terms or result.subquestions):
            continue
        measurement.queries += 1
        expected_ones = set(golden.relevant)

        with_it = _retrieve(
            session,
            embedder,
            golden.query,
            result.expanded_terms,
            ARTICLES_IN_CONTEXT,
            subquestions=result.subquestions,
        )
        without = _retrieve(session, embedder, golden.query, [], ARTICLES_IN_CONTEXT)

        hits_with = any(_to_identity(a) in expected_ones for a in with_it)
        hits_without = any(_to_identity(a) in expected_ones for a in without)
        measurement.hit_count_with += hits_with
        measurement.hit_count_without += hits_without
        if hits_with and not hits_without:
            measurement.wins_with.append(golden.id)
        if hits_without and not hits_with:
            measurement.loses_with.append(golden.id)
    return measurement


def _to_identity(article: Article) -> Identity:
    return Identity(
        law_kind=article.law.kind,
        law_number=article.law.number,
        article=article.number,
    )


def answers_report(results: list[QueryResult]) -> str:
    lines = ["RESPUESTAS POR MODO", ""]
    header = (
        f"  {'modo':<17} {'n':>3} {'resp':>5} {'None':>5} {'citas':>6} {'verif':>6} "
        f"{'inven':>6} {'no-sos':>7} {'juez?':>6} {'reint':>6} {'esperado':>9}"
    )
    lines += [header, "  " + "-" * (len(header) - 2)]

    totals = Counter()
    for mode in MODES:
        from_the_mode = [r for r in results if r.annotated_mode == mode]
        if not from_the_mode:
            continue
        row = _count(from_the_mode)
        totals.update(row)
        lines.append(_row(mode, row))
    lines.append("  " + "-" * (len(header) - 2))
    lines.append(_row("GLOBAL", _count(results)))
    return "\n".join(lines)


def _count(results: list[QueryResult]) -> Counter:
    reasons = Counter(f.reason for r in results for f in r.failed)
    hits = 0
    for result in results:
        expected_ones = set(result.relevant)
        if any(c.identity in expected_ones for c in result.citations):
            hits += 1
    return Counter(
        n=len(results),
        with_answer=sum(r.has_answer for r in results),
        no_answer=sum(not r.has_answer for r in results),
        citations=sum(len(r.citations) + len(r.failed) for r in results),
        verified=sum(len(r.citations) for r in results),
        not_retrieved=reasons.get(str(FailureReason.NOT_RETRIEVED), 0),
        not_supported=reasons.get(str(FailureReason.NOT_SUPPORTED), 0),
        judge_without_verdict=reasons.get(str(FailureReason.JUDGE_WITHOUT_VERDICT), 0),
        retries=sum(r.retries for r in results),
        expected_cited=hits,
    )


def _row(name: str, c: Counter) -> str:
    return (
        f"  {name:<17} {c['n']:>3} {c['with_answer']:>5} {c['no_answer']:>5} "
        f"{c['citations']:>6} {c['verified']:>6} {c['not_retrieved']:>6} "
        f"{c['not_supported']:>7} {c['judge_without_verdict']:>6} {c['retries']:>6} "
        f"{c['expected_cited']:>4}/{c['n']:<4}"
    )


def retries_report(results: list[QueryResult]) -> str:
    with_retry = [r for r in results if r.retries]
    if not with_retry:
        return f"REINTENTOS: ninguna de las {len(results)} consultas reintento."

    reasons = Counter(f.reason for r in results for f in r.first_attempt_failures)
    rescued = [r for r in with_retry if r.has_answer]
    lost = [r for r in with_retry if not r.has_answer]
    return "\n".join(
        [
            "REINTENTOS: que fallo en el PRIMER intento, y si el reintento lo arreglo",
            "",
            (
                f"  consultas que reintentaron   {len(with_retry)}/{len(results)}"
                f"   ({len(with_retry) / len(results):.1%})"
            ),
            f"  el reintento las salvo       {len(rescued)}   ids {[r.id for r in rescued]}",
            f"  siguieron sin respuesta      {len(lost)}   ids {[r.id for r in lost]}",
            "",
            "  motivos del primer intento:",
            *(f"    {reason:<20} {how_many}" for reason, how_many in sorted(reasons.items())),
        ]
    )


def classifier_report(results: list[QueryResult]) -> str:
    lines = ["CLASIFICADOR: modo anotado (fila) contra modo decidido (columna)", ""]
    columns = [str(m) for m in QueryMode]
    lines.append(f"  {'anotado':<17} " + " ".join(f"{c:>9}" for c in columns) + "     acierto")
    hits = 0
    for mode in MODES:
        from_the_mode = [r for r in results if r.annotated_mode == mode]
        if not from_the_mode:
            continue
        account = Counter(r.classified_mode for r in from_the_mode)
        expected = str(ANNOTATED_MODE_TO_MODE[mode])
        hits += account.get(expected, 0)
        lines.append(
            f"  {mode:<17} "
            + " ".join(f"{account.get(c, 0):>9}" for c in columns)
            + f"     {account.get(expected, 0)}/{len(from_the_mode)}"
        )
    lines.append("")
    lines.append(f"  acierto global: {hits}/{len(results)} = {hits / len(results):.3f}")
    return "\n".join(lines)


def cost_report(results: list[QueryResult]) -> str:
    calls = [LlmCall(**ll) for r in results for ll in r.calls]
    lines = ["COSTE Y LATENCIA POR ETAPA", ""]
    lines.append(
        f"  {'etapa':<10} {'llamadas':>9} {'tok in':>9} {'tok out':>8} "
        f"{'segundos':>9} {'$ total':>10} {'$/consulta':>11} {'fallos':>7} {'fuera voc':>10}"
    )
    lines.append("  " + "-" * 88)
    n = len(results) or 1
    for stage in STAGES:
        from_the_stage = [ll for ll in calls if ll.stage == stage]
        if not from_the_stage:
            continue
        dollars, without_rate = total_cost(from_the_stage)
        lines.append(
            f"  {stage:<10} {len(from_the_stage):>9} "
            f"{sum(ll.input_tokens for ll in from_the_stage):>9} "
            f"{sum(ll.output_tokens for ll in from_the_stage):>8} "
            f"{sum(ll.seconds for ll in from_the_stage):>9.1f} "
            f"{dollars:>10.4f} {dollars / n:>11.5f} "
            f"{sum(1 for ll in from_the_stage if ll.error):>7} "
            f"{sum(1 for ll in from_the_stage if ll.out_of_vocabulary):>10}"
            + (f"   SIN TARIFA: {without_rate}" if without_rate else "")
        )
    dollars, without_rate = total_cost(calls)
    lines.append("  " + "-" * 88)
    lines.append(
        f"  {'TOTAL':<10} {len(calls):>9} "
        f"{sum(ll.input_tokens for ll in calls):>9} "
        f"{sum(ll.output_tokens for ll in calls):>8} "
        f"{sum(ll.seconds for ll in calls):>9.1f} "
        f"{dollars:>10.4f} {dollars / n:>11.5f}"
    )
    clock = sorted(r.seconds for r in results)
    lines.append("")
    lines.append(
        f"  latencia de pared por consulta: mediana {clock[len(clock) // 2]:.1f}s   "
        f"max {clock[-1]:.1f}s   (el juez va en paralelo, asi que la suma de "
        f"etapas es mayor que el reloj)"
    )
    if without_rate:
        lines.append(
            f"  AVISO: {without_rate} llamadas sin tarifa conocida; el coste esta POR DEBAJO del real."
        )
    return "\n".join(lines)


def assertions_report(results: list[QueryResult]) -> str:
    all_rows = [c.assertion for r in results for c in r.citations]
    all_rows += [f.assertion for r in results for f in r.failed]
    if not all_rows:
        return "AFIRMACIONES: ninguna que revisar."
    starts_badly = [a for a in all_rows if a and not a[0].isalpha()]
    too_short = [a for a in all_rows if len(a) < 25]
    return "\n".join(
        [
            "SALUD DEL TROCEO EN AFIRMACIONES (lo que ve el juez)",
            "",
            f"  afirmaciones extraidas          {len(all_rows)}",
            (
                f"  empiezan por algo que no es letra {len(starts_badly):>5}"
                f"  ({len(starts_badly) / len(all_rows):.1%})"
            ),
            (
                f"  mas cortas de 25 caracteres       {len(too_short):>5}"
                f"  ({len(too_short) / len(all_rows):.1%})"
            ),
            "",
            *(f"    ej: {a[:100]!r}" for a in starts_badly[:4]),
        ]
    )


def judge_report(name: str, measurement: JudgeResult, target: str) -> str:
    total = measurement.cases or 1
    lines = [
        f"{name}   (objetivo: {target})",
        "",
        f"  casos                 {measurement.cases}",
        f"  SOSTIENE (acepta)     {measurement.supports:>4}  {measurement.ratio_accepts:>7.1%}",
        f"  NO_SOSTIENE           {measurement.does_not_support:>4}  {measurement.does_not_support / total:>7.1%}",
        f"  NO_SE (sin veredicto) {measurement.without_verdict:>4}  {measurement.without_verdict / total:>7.1%}",
        f"  RECHAZA (las dos)     {measurement.rejects:>4}  {measurement.rejection_ratio:>7.1%}",
    ]
    lines += [f"    {e}" for e in measurement.examples]
    return "\n".join(lines)


def sample_set(question_set: list[GoldenQuery], how_many_rows: int) -> list[GoldenQuery]:
    by_mode: dict[str, list[GoldenQuery]] = {m: [] for m in MODES}
    for query in question_set:
        by_mode[query.mode].append(query)

    sample: list[GoldenQuery] = []
    index = 0
    while len(sample) < how_many_rows and index < max(len(v) for v in by_mode.values()):
        for mode in MODES:
            if index < len(by_mode[mode]) and len(sample) < how_many_rows:
                sample.append(by_mode[mode][index])
        index += 1
    return sorted(sample, key=lambda c: c.id)


def main() -> int:
    parts = argparse.ArgumentParser(description=__doc__)
    parts.add_argument(
        "--muestra",
        dest="sample",
        type=int,
        default=0,
        help="correr solo las N primeras consultas (0 = las 50)",
    )
    parts.add_argument(
        "--solo", dest="only", choices=["respuestas", "verificador", "todo"], default="todo"
    )
    parts.add_argument("--salida", dest="output", type=Path, default=DEFAULT_OUTPUT)
    parts.add_argument("--casos", dest="cases", type=int, default=BUILT_CASES)
    args = parts.parse_args()

    question_set = load_set()
    complete_set = question_set
    if args.sample:
        question_set = sample_set(question_set, args.sample)
        print(
            f"MUESTRA de {len(question_set)} consultas de {len(complete_set)}, repartida por modo."
        )

    config = Config()
    print(f"redactor: {config.llm_model}   juez: {config.llm_fast_model}")
    print(f"consultas: {len(question_set)}   ids: {[c.id for c in question_set]}")
    print()

    telemetry = Telemetry()
    writer, judge = create_writer_and_judge(config, telemetry)

    problem = check_credentials(judge, writer)
    if problem is not None:
        print("CONTROL DE VALIDEZ FALLADO: la primera llamada al proveedor no funciona.")
        print(f"  {problem}")
        print("  La medición se aborta: saldrían 50 consultas sin respuesta y no")
        print("  serían del motor. Dos causas conocidas, las dos vistas aquí:")
        print("   - pydantic-settings da PRECEDENCIA a la variable de entorno")
        print("     OPENAI_API_KEY sobre el fichero .env.")
        print("   - cada modelo acepta unos parámetros: gpt-5.6-luna responde 400")
        print("     a temperature=0 salvo con reasoning_effort puesto, y")
        print("     gpt-4.1-mini responde 400 si recibe reasoning_effort.")
        return 1
    telemetry.empty_out()
    print("Control de validez: el proveedor responde.")
    print()

    embedder = Bgem3Embedder(config)

    with _session() as session:
        absent = verify_set(session, question_set)
        if absent:
            print("CONTROL DE VALIDEZ FALLADO: hay identidades anotadas que no existen.")
            for line in absent:
                print(f"  {line}")
            return 1

        results: list[QueryResult] = []
        if args.only in ("respuestas", "todo"):
            print("PASADA NORMAL")
            results = run_answers(session, embedder, question_set, writer, judge, telemetry)
            args.output.write_text(
                json.dumps([asdict(r) for r in results], ensure_ascii=False, indent=1),
                encoding="utf-8",
            )
            print(f"\n  guardado en {args.output}")
        elif args.output.exists():
            raw = json.loads(args.output.read_text(encoding="utf-8"))
            results = [
                QueryResult(
                    **{
                        **r,
                        "citations": [MeasuredCitation(**c) for c in r["citations"]],
                        "failed": [FailedMeasured(**f) for f in r["failed"]],
                        "first_attempt_failures": [
                            FailedMeasured(**f) for f in r["first_attempt_failures"]
                        ],
                    }
                )
                for r in raw
            ]
            print(f"Pasada normal leída de {args.output}: {len(results)} consultas.")

        print()
        print("=" * 90)
        print(answers_report(results))
        print()
        print(retries_report(results))
        print()
        print(classifier_report(results))
        print()
        print(assertions_report(results))
        print()
        print(cost_report(results))

        if args.sample:
            print()
            print("CLASIFICADOR SOBRE EL JUEGO ENTERO (no cuesta llamadas)")
            whole = [
                QueryResult(
                    id=c.id,
                    query=c.query,
                    annotated_mode=c.mode,
                    classified_mode=str(classify(session, c.query)),
                    subject=c.subject,
                    relevant=[],
                    has_answer=False,
                    text=None,
                    retries=0,
                    expanded_terms=[],
                    retrieved_articles=[],
                    recovered_identities=[],
                    citations=[],
                    failed=[],
                    first_attempt_failures=[],
                    calls=[],
                    seconds=0.0,
                )
                for c in complete_set
            ]
            print(classifier_report(whole))

        if args.only in ("verificador", "todo"):
            print()
            print("=" * 90)
            injection = measure_injection(results)
            print("INYECCION DE CITAS FALSAS   (objetivo: 100 % — es mecanico)")
            print()
            print(f"  casos      {injection.cases}")
            print(f"  atrapadas  {injection.caught}   {injection.ratio:.1%}")
            for line in injection.escaped[:5]:
                print(f"    ESCAPA: {line}")

            articles = _sample_articles(session, args.cases)
            print()
            print(
                f"  (parejas fabricadas sobre {len(articles)} articulos de {len({a.law_id for a in articles})} normas)"
            )
            print()
            print(
                judge_report(
                    "EMPAREJAMIENTO CRUZADO", measure_crossing(judge, articles), "rechaza >= 90 %"
                )
            )
            print()
            print(
                judge_report(
                    "AUTO-PAREJA: cuantas citas BUENAS rechaza el juez",
                    measure_self_pairs(judge, articles),
                    "rechaza <= 5 %",
                )
            )
            if results:
                print()
                print(
                    judge_report(
                        "REPASO de las citas que ya pasaron (instrumento debil: temperature=0)",
                        measure_review(judge, session, results),
                        "rechaza <= 5 %",
                    )
                )

        if results and any(r.expanded_terms or r.subquestions for r in results):
            print()
            print("=" * 90)
            expansion = measure_expansion(session, embedder, question_set, results)
            print("SIRVE DE ALGO LA EXPANSION? (recall del modo NATURAL, mismos terminos)")
            print()
            print(f"  consultas expandidas   {expansion.queries}")
            print(
                f"  acierta CON expansion  {expansion.hit_count_with}  "
                f"{expansion.hit_count_with / (expansion.queries or 1):.3f}"
            )
            print(
                f"  acierta SIN expansion  {expansion.hit_count_without}  "
                f"{expansion.hit_count_without / (expansion.queries or 1):.3f}"
            )
            print(f"  la expansion SALVA     {expansion.wins_with}")
            print(f"  la expansion ROMPE     {expansion.loses_with}")

    print()
    total_calls = [LlmCall(**ll) for r in results for ll in r.calls]
    dollars, _ = total_cost(total_calls + telemetry.calls)
    print(f"COSTE TOTAL DE ESTA EJECUCION: {dollars:.4f} $")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
