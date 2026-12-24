import math
import re

import pytest

from eval.measure import (
    GLOBAL,
    MODES,
    WITHOUT_MEASURING,
    WITHOUT_PUNCTUATION,
    Channel,
    Comparison,
    Failure,
    GoldenQuery,
    Identity,
    Measurement,
    ProductionSearch,
    Scores,
    _without_punctuation,
    expansion_notice,
    k_notice,
    load_set,
    measure,
    prepare_judge,
)
from eval.measure_answers import (
    FailedMeasured,
    MeasuredCitation,
    NotingWriter,
    QueryResult,
    _assertion_of,
    _count,
    answers_report,
    catches_the_injection,
    classifier_report,
    injected_mark,
    measure_crossing,
    measure_injection,
    measure_self_pairs,
    retries_report,
    sample_set,
)
from leyes_pe.config import Config
from leyes_pe.db.models import VECTOR_DIMENSIONS, Article, ArticleStatus, Law
from leyes_pe.engine.models import FailedCitation, FailureReason, QueryMode, Verdict
from leyes_pe.indexing.cited_laws import resolve_cited_law
from leyes_pe.indexing.full_text import (
    _article_match,
    _identifier_of,
    refresh_index,
)
from leyes_pe.ingestion.antecedents import DECLARATIONS
from tests.doubles import FakeJudge, FakeSdk


def _result(**changes) -> QueryResult:
    base = {
        "id": 1,
        "query": "responsabilidad del gerente",
        "annotated_mode": "termino_tecnico",
        "classified_mode": str(QueryMode.TECHNICAL),
        "subject": "societario",
        "relevant": ["LEY 26887 art. 190"],
        "has_answer": True,
        "text": "El gerente responde [1]. El plazo es de treinta dias [2].",
        "retries": 0,
        "expanded_terms": [],
        "retrieved_articles": [11, 22],
        "recovered_identities": ["LEY 26887 art. 190", "LEY 26887 art. 191"],
        "citations": [
            MeasuredCitation(1, 11, "LEY 26887 art. 190", "El gerente responde", "vigente"),
            MeasuredCitation(2, 22, "LEY 26887 art. 191", "El plazo es de treinta dias", "vigente"),
        ],
        "failed": [],
        "first_attempt_failures": [],
        "calls": [],
        "seconds": 1.0,
    }
    return QueryResult(**{**base, **changes})


def test_the_injection_catches_the_out_of_range_mark():
    measurement = measure_injection([_result()])

    assert measurement.cases == 2
    assert measurement.caught == 2
    assert measurement.ratio == 1.0
    assert measurement.escaped == []


def test_the_injection_does_not_count_what_it_could_not_inject():
    without_marks = _result(text="El gerente responde, sin citar nada.")

    measurement = measure_injection([without_marks])

    assert measurement.cases == 0
    assert measurement.ratio == 0.0


def test_the_injection_ignores_queries_without_answer():
    assert measure_injection([_result(has_answer=False, text=None, citations=[])]).cases == 0


def test_the_injection_detector_can_say_no():
    assert catches_the_injection("Responde [99].", 10, 99)
    assert not catches_the_injection("Responde [3].", 10, 3)


@pytest.mark.parametrize("how_many", [1, 2, 5, 10, 25])
@pytest.mark.parametrize("mark", [1, 2, 7, 8, 13])
def test_the_injected_mark_always_falls_out_of_range(mark, how_many):
    assert injected_mark(mark, how_many) > how_many


def test_the_three_reasons_are_not_added_up_in_the_count():
    result = _result(
        citations=[],
        failed=[
            FailedMeasured(9, str(FailureReason.NOT_RETRIEVED), "inventada", None),
            FailedMeasured(1, str(FailureReason.NOT_SUPPORTED), "mal atribuida", 11),
            FailedMeasured(2, str(FailureReason.JUDGE_WITHOUT_VERDICT), "no supo", 22),
            FailedMeasured(3, str(FailureReason.JUDGE_WITHOUT_VERDICT), "tampoco", 22),
        ],
        has_answer=False,
        text=None,
    )

    account = _count([result])

    assert account["not_retrieved"] == 1
    assert account["not_supported"] == 1
    assert account["judge_without_verdict"] == 2
    assert account["citations"] == 4
    assert account["verified"] == 0
    assert account["no_answer"] == 1


def test_the_expected_article_is_counted_on_citations_and_not_on_retrieval():
    retrieved_but_not_cited = _result(
        recovered_identities=["LEY 26887 art. 190", "LEY 26887 art. 191"],
        citations=[MeasuredCitation(2, 22, "LEY 26887 art. 191", "otra cosa", "vigente")],
    )

    assert _count([retrieved_but_not_cited])["esperado_citado"] == 0
    assert _count([_result()])["expected_cited"] == 1


def _golden(identifier: int, mode: str) -> GoldenQuery:
    return GoldenQuery(
        id=identifier,
        query=f"c{identifier}",
        mode=mode,
        subject="civil",
        relevant=(Identity("LEY", "1", "1"),),
        note="",
    )


def test_the_sample_spreads_by_mode_and_does_not_take_the_first_ones():
    question_set = (
        [_golden(i, "cita_exacta") for i in range(1, 13)]
        + [_golden(i, "termino_tecnico") for i in range(13, 29)]
        + [_golden(i, "lenguaje_natural") for i in range(29, 51)]
    )

    sample = sample_set(question_set, 5)

    assert len(sample) == 5
    assert {c.mode for c in sample} == {"cita_exacta", "termino_tecnico", "lenguaje_natural"}
    assert [c.id for c in sample] == sorted(c.id for c in sample)


def test_asking_for_more_sample_than_there_is_does_not_hang():
    question_set = [
        _golden(1, "cita_exacta"),
        _golden(2, "termino_tecnico"),
        _golden(3, "lenguaje_natural"),
    ]

    assert len(sample_set(question_set, 99)) == 3


def test_the_golden_set_annotates_the_identity_the_alias_table_resolves():
    question_set = load_set()
    checked = 0
    for query in question_set:
        identity = resolve_cited_law(query.query)
        if identity is None:
            continue
        checked += 1
        annotated = {(r.law_kind, r.law_number) for r in query.relevant}
        assert (identity.kind, identity.number) in annotated, (
            f"consulta {query.id} ({query.query!r}) nombra "
            f"{identity.kind} {identity.number} y el juego anota {sorted(annotated)}: "
            "la tabla de alias y el juego dorado se han separado"
        )

    assert checked >= 12, (
        f"solo {checked} consultas del juego nombran una norma resoluble; "
        "eran 12 el 2026-08-11 y este test deja de comprobar lo que dice"
    )


def test_the_golden_set_annotates_the_article_the_query_cites_by_number():
    question_set = load_set()
    checked = 0
    for query in question_set:
        citation = _article_match(query.query)
        if citation is None:
            continue
        checked += 1
        number = _identifier_of(citation)
        annotated_ones = {r.article for r in query.relevant}
        assert number in annotated_ones, (
            f"consulta {query.id} ({query.query!r}) cita el articulo "
            f"{number!r} y el juego anota {sorted(annotated_ones)}: la consulta y su "
            "respuesta anotada hablan de articulos distintos"
        )

    assert checked >= 12, (
        f"solo {checked} consultas del juego citan un articulo por numero; "
        "eran 12 el 2026-08-11 y este test deja de comprobar lo que dice"
    )


def test_the_golden_set_annotates_no_identity_a_declaration_removes():
    removed = {identity for declaration in DECLARATIONS for identity in declaration.removes}
    assert removed, "ninguna declaracion retira ninguna identidad: el test no prueba nada"

    annotated = {(r.law_kind, r.law_number) for c in load_set() for r in c.relevant}
    assert not (annotated & removed), (
        f"el juego dorado anota {sorted(annotated & removed)}, que "
        "`ingestion.antecedents` declara que sale del corpus"
    )


def _article(number: str, law_id: int, text: str) -> Article:
    law = Law(kind="LEY", number=str(law_id), summary="x")
    article = Article(number=number, text=text, status=ArticleStatus.IN_FORCE, law=law)
    article.law_id = law_id
    return article


def test_the_crossing_does_not_pair_articles_of_the_same_law():
    articles = [
        _article("1", 1, "El gerente responde ante la sociedad por negligencia grave."),
        _article("2", 1, "El plazo de convocatoria es de diez dias habiles previos."),
    ]

    assert measure_crossing(FakeJudge(), articles).cases == 0


def test_the_crossing_and_the_self_pair_count_no_apart_from_does_not_support():
    articles = [
        _article("1", 1, "El gerente responde ante la sociedad por negligencia grave."),
        _article("1", 2, "El plazo de convocatoria es de diez dias habiles previos."),
    ]

    doubtful = measure_crossing(FakeJudge(by_default=Verdict.WITHOUT_VERDICT), articles)
    assert doubtful.cases == 2
    assert doubtful.without_verdict == 2
    assert doubtful.does_not_support == 0
    assert doubtful.rejects == 2
    assert doubtful.rejection_ratio == 1.0


def test_the_self_pair_measures_the_judge_false_positives():
    articles = [
        _article("1", 1, "El gerente responde ante la sociedad por negligencia grave."),
        _article("1", 2, "El plazo de convocatoria es de diez dias habiles previos."),
    ]

    permissive = measure_self_pairs(FakeJudge(), articles)
    assert permissive.supports == 2
    assert permissive.rejection_ratio == 0.0

    strict = measure_self_pairs(FakeJudge(by_default=Verdict.DOES_NOT_SUPPORT), articles)
    assert strict.rejection_ratio == 1.0
    assert strict.examples


def test_the_assertion_comes_from_the_first_sentence_with_substance():
    article = _article(
        "1",
        1,
        "Responsabilidad. El gerente responde ante la sociedad, los accionistas y "
        "terceros por los danos que ocasione. Lo demas no importa.",
    )

    assertion = _assertion_of(article)

    assert assertion.startswith("El gerente responde ante la sociedad")
    assert "Lo demas no importa" not in assertion


def test_the_spy_sees_what_failed_on_the_first_attempt():
    class SillyWriter:
        def compose(self, query, articles, failures=None):
            return "texto"

    spy = NotingWriter(SillyWriter())
    spy.compose("c", [], None)
    spy.compose("c", [], [FailedCitation(9, FailureReason.NOT_RETRIEVED, "inventada")])

    assert [f.reason for f in spy.failures_of_the_first_attempt] == [
        str(FailureReason.NOT_RETRIEVED)
    ]


def test_the_retries_report_separates_the_rescued_from_the_lost():
    rescued = _result(
        id=1,
        retries=1,
        has_answer=True,
        first_attempt_failures=[FailedMeasured(9, str(FailureReason.NOT_RETRIEVED), "x", None)],
    )
    lost = _result(
        id=2,
        retries=1,
        has_answer=False,
        text=None,
        citations=[],
        first_attempt_failures=[FailedMeasured(1, str(FailureReason.NOT_SUPPORTED), "y", 11)],
    )

    report = retries_report([rescued, lost])

    assert "el reintento las salvo       1   ids [1]" in report
    assert "siguieron sin respuesta      1   ids [2]" in report
    assert "no_recuperada" in report
    assert "no_sostenida" in report


def test_the_report_shows_the_breakdown_by_mode_before_the_global():
    report = answers_report(
        [_result(annotated_mode="cita_exacta"), _result(annotated_mode="lenguaje_natural")]
    )

    assert report.index("cita_exacta") < report.index("GLOBAL")
    assert report.index("lenguaje_natural") < report.index("GLOBAL")


def test_the_classifier_report_is_a_confusion_matrix():
    report = classifier_report(
        [
            _result(annotated_mode="lenguaje_natural", classified_mode=str(QueryMode.TECHNICAL)),
            _result(annotated_mode="lenguaje_natural", classified_mode=str(QueryMode.NATURAL)),
            _result(annotated_mode="lenguaje_natural", classified_mode=str(QueryMode.NATURAL)),
        ]
    )

    assert "2/3" in report
    assert "0.667" in report

    row = next(l for l in report.splitlines() if l.strip().startswith("lenguaje_natural"))
    columns = [c for c in row.split() if c.isdigit()]
    assert columns == ["0", "1", "2"], row


@pytest.mark.parametrize("reason", list(FailureReason))
def test_all_the_reasons_have_their_own_column_in_the_table(reason):
    account = _count([_result(failed=[FailedMeasured(1, str(reason), "x", 11)])])

    assert sum(account[m.name.lower()] for m in FailureReason) == 1, str(reason)


DISTRIBUTION = {"cita_exacta": 12, "termino_tecnico": 16, "lenguaje_natural": 22}


def _measurement(hits: dict[str, int]) -> Measurement:
    measurement = Measurement(k=10)
    for mode, how_many in hits.items():
        measurement.by_mode[mode] = Scores(
            queries=DISTRIBUTION[mode], hits=how_many, rr_sum=float(how_many)
        )
    return measurement


BASE_HITS = {"cita_exacta": 12, "termino_tecnico": 11, "lenguaje_natural": 0}
HYBRID_HITS = {"cita_exacta": 12, "termino_tecnico": 16, "lenguaje_natural": 13}
PRODUCTION_HITS = {"cita_exacta": 12, "termino_tecnico": 16, "lenguaje_natural": 14}


def _comparison(production: Channel) -> Comparison:
    return Comparison(
        k=10,
        distribution=DISTRIBUTION,
        channels=(
            Channel("BM25", "la línea base", measurement=_measurement(BASE_HITS)),
            Channel("híbrida", "léxica + vectorial", measurement=_measurement(HYBRID_HITS)),
            production,
        ),
    )


def _cells(report: str, title: str, label: str) -> list[str]:
    lines = report.splitlines()
    startup = next(i for i, line in enumerate(lines) if line.startswith(title))
    hyphens = next(line for line in lines[startup:] if "-" in line and set(line) <= {"-", " "})
    stretches = [(chunk.start(), chunk.end()) for chunk in re.finditer(r"-+", hyphens)]
    row = next(line for line in lines[startup:] if line.strip().startswith(label))
    return [row[beginning:end].strip() for beginning, end in stretches]


@pytest.mark.parametrize("table", ["Recall@10", "MRR@10"])
def test_the_unmeasured_path_puts_not_measured_in_all_its_cells_and_never_zero(table):
    report = _comparison(Channel("producción", "la tubería", reason="no hay clave")).report()

    for label in (*MODES, GLOBAL):
        cells = _cells(report, table, label)
        assert cells[4] == WITHOUT_MEASURING, f"{table} / {label}: {cells}"
        assert cells[4] != "0.000", f"{table} / {label}: la ignorancia escrita como cero"


def test_the_test_above_reads_the_right_column_and_not_an_empty_one():
    report = _comparison(Channel("producción", "la tubería", reason="no hay clave")).report()

    assert _cells(report, "Recall@10", "lenguaje_natural") == [
        "lenguaje_natural",
        "22",
        "0.000",
        "0.591",
        WITHOUT_MEASURING,
    ]
    assert _cells(report, "Recall@10", GLOBAL) == [
        GLOBAL,
        "50",
        "0.460",
        "0.820",
        WITHOUT_MEASURING,
    ]


def test_the_unmeasured_path_says_why_it_was_not_measured():
    reason = "OPENAI_API_KEY está vacía: no hay con qué llamar al modelo"

    report = _comparison(Channel("producción", "la tubería", reason=reason)).report()

    assert reason in report


def test_with_all_three_measured_the_production_column_brings_its_figure():
    report = _comparison(
        Channel("producción", "la tubería", measurement=_measurement(PRODUCTION_HITS))
    ).report()

    assert _cells(report, "Recall@10", "lenguaje_natural")[4] == "0.636"
    assert _cells(report, "Recall@10", GLOBAL)[4] == "0.840"
    assert WITHOUT_MEASURING not in report


@pytest.mark.parametrize("table", ["Recall@10", "MRR@10"])
def test_the_breakdown_by_mode_goes_before_the_global_in_both_tables(table):
    report = _comparison(
        Channel("producción", "la tubería", measurement=_measurement(PRODUCTION_HITS))
    ).report()
    chunk = report[report.index(table) :]

    for mode in MODES:
        assert chunk.index(mode) < chunk.index(GLOBAL), mode


def test_the_three_paths_come_out_in_the_same_table_and_order():
    report = _comparison(
        Channel("producción", "la tubería", measurement=_measurement(PRODUCTION_HITS))
    ).report()

    header = _cells(report, "Recall@10", "cita_exacta")
    assert header == ["cita_exacta", "12", "1.000", "1.000", "1.000"]
    assert re.search(r"modo\s+n\s+BM25\s+híbrida\s+producción", report)


def test_a_path_without_measurement_or_reason_cannot_be_built():
    with pytest.raises(ValueError, match="sin medición y sin motivo"):
        Channel("producción", "la tubería")


def test_a_path_with_measurement_and_with_reason_is_not_allowed_either():
    with pytest.raises(ValueError, match="o se midió o no se midió"):
        Channel("producción", "la tubería", measurement=_measurement(PRODUCTION_HITS), reason="x")


def test_a_path_that_did_not_evaluate_all_queries_of_a_mode_is_reported():
    limp = _measurement({"cita_exacta": 12, "termino_tecnico": 16, "lenguaje_natural": 14})
    limp.by_mode["termino_tecnico"] = Scores(queries=10, hits=10, rr_sum=10.0)

    problems = _comparison(Channel("producción", "la tubería", measurement=limp)).discrepancies()

    assert problems == [
        "producción: el juego trae 16 consultas de termino_tecnico y la vía evaluó 10"
    ]


def test_an_unmeasured_path_does_not_count_as_a_discrepancy():
    comparison = _comparison(Channel("producción", "la tubería", reason="no hay clave"))

    assert comparison.discrepancies() == []


def _config(**changes) -> Config:
    base = {"openai_api_key": "sk-de-mentira", "llm_fast_model": "modelo-rapido"}
    return Config(**{**base, **changes})


def _do_not_call(config):
    raise AssertionError(
        "se construyó el cliente del SDK sin haber comprobado antes la configuración: "
        "con la clave vacía la llamada daría 401 y el motivo culparía al proveedor"
    )


def test_without_key_the_production_path_is_not_measured_and_the_reason_names_the_key():
    judge, reason = prepare_judge(_config(openai_api_key=""), create_client=_do_not_call)

    assert judge is None
    assert "OPENAI_API_KEY" in reason


def test_with_key_and_no_fast_model_the_reason_does_not_blame_the_key():
    judge, reason = prepare_judge(_config(llm_fast_model=""), create_client=_do_not_call)

    assert judge is None
    assert "LLM_FAST_MODEL" in reason


def test_a_key_that_is_set_and_does_not_call_is_told_apart_from_no_key():
    broken = FakeSdk(error=RuntimeError("401 Unauthorized: invalid api key"))

    judge, reason_fails = prepare_judge(_config(), create_client=lambda _: broken)
    _, no_key_reason = prepare_judge(_config(openai_api_key=""), create_client=_do_not_call)

    assert judge is None
    assert "401 Unauthorized" in reason_fails
    assert reason_fails != no_key_reason
    assert "OPENAI_API_KEY" not in reason_fails


def test_with_the_provider_answering_the_judge_comes_out_and_the_probe_is_not_noted():
    sdk = FakeSdk(answers=["prescripción adquisitiva\nusucapión"])

    judge, reason = prepare_judge(_config(), create_client=lambda _: sdk)

    assert judge is not None
    assert reason == ""
    assert len(sdk.calls) == 1, "la sonda tiene que haber llamado de verdad"
    assert judge.telemetry.calls == []


def test_there_is_no_notice_when_the_expansion_did_its_job():
    assert expansion_notice(natural=22, expanded=22, failed=0) == ""


def test_the_failed_calls_are_reported_even_if_the_column_has_figures():
    notice = expansion_notice(natural=22, expanded=19, failed=3)

    assert "3 llamadas" in notice


def test_if_no_query_brought_terms_the_column_is_the_hybrid_by_another_name():
    notice = expansion_notice(natural=22, expanded=0, failed=0)

    assert "22 consultas NATURAL" in notice
    assert "híbrida con otro nombre" in notice


def test_if_the_classifier_sends_nothing_to_natural_it_is_reported_too():
    notice = expansion_notice(natural=0, expanded=0, failed=0)

    assert "ni una consulta a NATURAL" in notice
    assert "22" not in notice


def test_measuring_at_a_depth_the_writer_does_not_see_is_reported():
    assert k_notice(10, articles_in_context=10) == ""
    assert "no es lo que producción llega a enseñar" in k_notice(10, articles_in_context=5)


def test_the_production_path_does_not_make_up_a_zero_score():
    article = Article(number="950", text="x")

    ((_, score),) = _without_punctuation([article])

    assert math.isnan(score)
    assert score != 0.0


def test_the_production_failures_report_shows_no_zero_in_the_score():
    query = _golden(1, "lenguaje_natural")
    measurement = Measurement(k=10)
    measurement.by_mode["lenguaje_natural"] = Scores(queries=1, hits=0, rr_sum=0.0)
    measurement.failures.append(
        Failure(query=query, returned=((Identity("LEY", "1", "2"), WITHOUT_PUNCTUATION),))
    )

    text = measurement._failures_report()

    assert "nan" in text
    assert "0.0000" not in text


class ConstantEmbedder:
    name = "constante"
    dimensions = VECTOR_DIMENSIONS

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[0.1] * VECTOR_DIMENSIONS for _ in texts]


def _seed_corpus(session) -> None:
    law = Law(kind="DECRETO LEGISLATIVO", number="295", summary="Codigo Civil")
    law.articles.extend(
        [
            Article(
                number="950",
                text="La propiedad inmueble se adquiere por prescripcion mediante la "
                "posesion continua y publica del terreno como propietario.",
            ),
            Article(
                number="1969",
                text="Aquel que por dolo o culpa causa un dano a otro esta obligado a "
                "indemnizarlo. Responsabilidad extracontractual.",
            ),
        ]
    )
    session.add(law)
    session.flush()
    refresh_index(session)
    session.flush()


def test_the_production_path_expands_the_natural_mode_and_only_that(session):
    _seed_corpus(session)
    judge = FakeJudge(expansion=["extracontractual"])
    search = ProductionSearch(session, ConstantEmbedder(), judge)

    technical = search("responsabilidad extracontractual", 10)
    natural = search("¿prescripcion del terreno?", 10)

    assert search.natural == 1, "la técnica se coló como natural, o la natural no se vio"
    assert search.expanded == 1
    assert search.terms == 1
    assert [a.number for a, _ in technical] == ["1969"]
    assert [a.number for a, _ in natural] == ["950", "1969"]


def test_what_the_production_path_returns_has_no_real_score(session):
    _seed_corpus(session)
    search = ProductionSearch(session, ConstantEmbedder(), FakeJudge())

    results = search("responsabilidad extracontractual", 10)

    assert results
    assert all(math.isnan(score) for _, score in results)


def test_the_report_prints_the_notice_of_a_degraded_column():
    degraded = Channel(
        "producción",
        "la tubería",
        measurement=_measurement(PRODUCTION_HITS),
        notice="3 llamadas al modelo fallaron",
    )

    assert "AVISO: 3 llamadas al modelo fallaron" in _comparison(degraded).report()


def test_the_description_of_a_path_can_take_several_lines():
    channel = Channel("producción", "primera línea\nsegunda línea", reason="no hay clave")

    lines = _comparison(channel).report().splitlines()
    index = next(i for i, l in enumerate(lines) if l.rstrip().endswith("primera línea"))
    first_row, second_row = lines[index], lines[index + 1]

    assert second_row.index("segunda") == first_row.index("primera")
    assert "producción" not in second_row


def test_the_report_lists_the_failures_of_each_measured_path_and_no_other():
    query = _golden(7, "lenguaje_natural")
    with_failures = _measurement(BASE_HITS)
    with_failures.failures.append(Failure(query=query, returned=()))

    report = Comparison(
        k=10,
        distribution=DISTRIBUTION,
        channels=(
            Channel("BM25", "la línea base", measurement=with_failures),
            Channel("producción", "la tubería", reason="no hay clave"),
        ),
    ).report()

    assert "--- fallos de BM25" in report
    assert "[ 7] (lenguaje_natural) c7" in report
    assert "--- fallos de producción" not in report


def test_measure_puts_the_rr_where_the_relevant_came_out():
    query = _golden(1, "cita_exacta")
    returned = [_article("9", 1, "x"), _article("8", 1, "x"), _article("1", 1, "x")]

    measurement = measure(lambda _query, _k: [(a, 1.0) for a in returned], [query], k=10)

    assert measurement.by_mode["cita_exacta"].recall == 1.0
    assert measurement.by_mode["cita_exacta"].mrr == pytest.approx(1 / 3)
    assert measurement.failures == []


def test_measure_does_not_count_as_a_hit_what_falls_outside_k():
    query = _golden(1, "cita_exacta")
    returned = [_article("9", 1, "x"), _article("8", 1, "x"), _article("1", 1, "x")]

    measurement = measure(lambda _query, _k: [(a, 1.0) for a in returned], [query], k=2)

    assert measurement.by_mode["cita_exacta"].recall == 0.0
    assert measurement.by_mode["cita_exacta"].mrr == 0.0
    assert [f.query.id for f in measurement.failures] == [1]
