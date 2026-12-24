import math
import time
from dataclasses import replace
from datetime import date, timedelta

from leyes_pe.db.models import (
    VECTOR_DIMENSIONS,
    Article,
    ArticleStatus,
    FactScope,
    Law,
    Relation,
    RelationKind,
    ValidityAction,
    ValidityFact,
)
from leyes_pe.engine import respond
from leyes_pe.engine.citations import verify_attribution, verify_mechanically
from leyes_pe.engine.classify import classify
from leyes_pe.engine.models import (
    PROMULGATION_PREFIX,
    Answer,
    Citation,
    Expansion,
    FailedCitation,
    FailureReason,
    QueryMode,
    RepealProvenance,
    Verdict,
)
from leyes_pe.engine.repealed import notice_of_repeal
from leyes_pe.indexing.full_text import cited_article, search_text
from leyes_pe.ingestion.antecedents import DECLARATIONS
from leyes_pe.retrieval.embeddings import Variant, embed_corpus
from leyes_pe.retrieval.hybrid import search_hybrid
from tests.doubles import FakeJudge, FakeWriter


def _fake_article(number: str = "5") -> Article:
    law = Law(kind="LEY", number="26887", summary="Ley General de Sociedades")
    return Article(
        number=number,
        text="La sociedad responde por los actos de sus representantes.",
        status=ArticleStatus.IN_FORCE,
        law=law,
    )


def test_being_unable_to_answer_is_not_an_empty_answer():
    answer = Answer(
        text=None,
        citations=[],
        retrieved_articles=[_fake_article()],
        failed=[],
        mode=QueryMode.NATURAL,
        expanded_terms=["inasistencia injustificada"],
        retries=1,
    )

    assert answer.text is None
    assert answer.text != ""
    assert not answer.has_answer
    assert answer.retrieved_articles

    in_blank = replace(answer, text="")
    assert in_blank.has_answer


def test_the_three_failure_reasons_are_not_confused():
    assert len(FailureReason) == 3
    assert {m.value for m in FailureReason} == {
        "no_recuperada",
        "no_sostenida",
        "juez_sin_veredicto",
    }


def test_the_citation_carries_the_validity_status():
    citation = Citation(
        mark=1,
        article=_fake_article(),
        verdict=Verdict.SUPPORTS,
        assertion="La sociedad responde",
    )

    assert citation.status == "vigente"
    assert citation.reference == "LEY 26887, art. 5"

    repealed = _fake_article()
    repealed.status = ArticleStatus.REPEALED
    assert replace(citation, article=repealed).status == "derogado"


def _civil_code_citation(number: str) -> Citation:
    law = Law(kind="DECRETO LEGISLATIVO", number="295", summary="DECRETO SUPREMO")
    return Citation(
        mark=1,
        article=Article(
            number=number,
            text="El nuevo Codigo Civil entrara en vigencia el 14 de noviembre de 1984.",
            status=ArticleStatus.IN_FORCE,
            law=law,
        ),
        verdict=Verdict.SUPPORTS,
        assertion="El Codigo Civil entro en vigencia el 14 de noviembre de 1984",
    )


def test_the_promulgation_clause_is_cited_by_its_number_and_not_by_the_prefix():
    assert _civil_code_citation("PROM-2").reference == (
        "DECRETO LEGISLATIVO 295, art. 2 (cláusula promulgatoria)"
    )
    assert _civil_code_citation("PROM-1").reference == (
        "DECRETO LEGISLATIVO 295, art. 1 (cláusula promulgatoria)"
    )


def test_the_decree_article_is_told_apart_from_the_regulation_it_approves():
    citation = _civil_code_citation("PROM-2")
    citation.article.law = Law(kind="DECRETO SUPREMO", number="029-2018-PCM")

    assert citation.reference == "DECRETO SUPREMO 029-2018-PCM, art. 2 (del decreto aprobatorio)"


def test_the_promulgation_clause_is_not_confused_with_the_bare_article():
    promulgating = _civil_code_citation("PROM-2").reference
    from_the_code = _civil_code_citation("2").reference

    assert from_the_code == "DECRETO LEGISLATIVO 295, art. 2"
    assert promulgating != from_the_code


def test_a_number_that_is_only_the_prefix_produces_no_mutilated_citation():
    assert _civil_code_citation("PROM").reference == "DECRETO LEGISLATIVO 295, art. PROM"
    assert _civil_code_citation("PROM-").reference == "DECRETO LEGISLATIVO 295, art. PROM-"


def test_a_prefix_that_is_not_the_promulgation_one_comes_out_as_is():
    assert _civil_code_citation("DCF-Primera").reference == (
        "DECRETO LEGISLATIVO 295, art. DCF-Primera"
    )


def test_reference_translates_all_the_declared_promulgation_prefixes():
    declared_ones = [
        (host.promulgation_prefix, host.expected_promulgations)
        for declaration in DECLARATIONS
        for host in declaration.hosts
        if host.promulgation_prefix is not None
    ]
    assert declared_ones, "ninguna declaracion aplica prefijo promulgatorio: el test no prueba nada"

    for prefix, expected_ones in declared_ones:
        assert prefix == PROMULGATION_PREFIX, (
            f"la declaracion aplica el prefijo {prefix!r} y `engine.models` solo "
            f"traduce {PROMULGATION_PREFIX!r}: las citas saldrian crudas"
        )
        for number in expected_ones:
            reference = _civil_code_citation(number).reference
            assert prefix not in reference, f"{number!r} sale crudo: {reference!r}"
            assert reference.endswith("(cláusula promulgatoria)"), reference


def _seed_civil_code(session) -> Law:
    civil = Law(kind="DECRETO LEGISLATIVO", number="295", summary="DECRETO SUPREMO")
    civil.articles.append(
        Article(
            number="1969",
            text=("Aquel que por dolo o culpa causa un dano a otro esta obligado a indemnizarlo."),
        )
    )
    civil.articles.append(
        Article(number="1970", text="Aquel que mediante un bien riesgoso causa un dano.")
    )
    session.add(civil)
    session.flush()
    return civil


def test_classify_recognizes_the_three_modes(session):
    _seed_civil_code(session)

    assert classify(session, "articulo 1969 del Codigo Civil") is QueryMode.EXACT
    assert classify(session, "responsabilidad extracontractual") is QueryMode.TECHNICAL
    assert classify(session, "me pueden despedir por faltar tres dias?") is QueryMode.NATURAL


def test_a_citation_to_a_nonexistent_article_is_not_exact(session):
    _seed_civil_code(session)

    assert classify(session, "articulo 99999 del Codigo Civil") is not QueryMode.EXACT


def test_a_question_that_also_cites_an_article_is_exact(session):
    _seed_civil_code(session)
    query = "¿que dice el articulo 1969 del Codigo Civil?"

    assert classify(session, query) is QueryMode.EXACT


def test_the_fake_judge_notes_exactly_the_assertion_and_article_it_saw():
    judge = FakeJudge(verdicts={"6": Verdict.DOES_NOT_SUPPORT})

    assert judge.supports("La sociedad responde", _fake_article("5")) is Verdict.SUPPORTS
    assert (
        judge.supports("El plazo es de treinta dias", _fake_article("6"))
        is Verdict.DOES_NOT_SUPPORT
    )

    assert judge.seen_assertions == [
        ("La sociedad responde", "5"),
        ("El plazo es de treinta dias", "6"),
    ]
    assert judge.expand("me pueden despedir?") == Expansion()
    assert FakeJudge(expansion=["inasistencia injustificada"]).expand("x") == Expansion(
        terms=["inasistencia injustificada"]
    )
    programmed = FakeJudge(expansion=["orden sucesorio"], subquestions=["quien hereda?"]).expand(
        "x"
    )
    assert programmed == Expansion(terms=["orden sucesorio"], subquestions=["quien hereda?"])


def test_the_fake_writer_serves_one_answer_per_call_and_repeats_the_last():
    writer = FakeWriter(answers=["primera", "segunda"])
    articles = [_fake_article("5")]
    failure = FailedCitation(mark=9, reason=FailureReason.NOT_RETRIEVED, assertion="X")

    assert writer.compose("consulta", articles) == "primera"
    assert writer.compose("consulta", articles, [failure]) == "segunda"
    assert writer.compose("consulta", articles, [failure]) == "segunda"

    assert [f for _, _, f in writer.calls] == [None, [failure], [failure]]

    articles.append(_fake_article("6"))
    assert [len(a) for _, a, _ in writer.calls] == [1, 1, 1]


def test_an_out_of_range_mark_is_an_invention():
    articles = [_fake_article("5"), _fake_article("6")]
    text = "La sociedad responde [1]. El plazo es de treinta dias [3]."

    citations, failed = verify_mechanically(text, articles)

    assert [c.mark for c in citations] == [1]
    assert len(failed) == 1
    assert failed[0].reason is FailureReason.NOT_RETRIEVED
    assert failed[0].mark == 3
    assert failed[0].article is None
    assert "treinta dias" in failed[0].assertion


def test_mark_zero_does_not_point_to_the_last_article():
    articles = [_fake_article("5"), _fake_article("6")]

    citations, failed = verify_mechanically("La sociedad responde [0].", articles)

    assert citations == []
    assert [f.mark for f in failed] == [0]
    assert failed[0].reason is FailureReason.NOT_RETRIEVED


def test_a_year_in_brackets_is_not_a_mark():
    citations, failed = verify_mechanically(
        "La norma es del [2026] y la sociedad responde [1].", [_fake_article("5")]
    )

    assert [c.mark for c in citations] == [1]
    assert failed == []


def test_each_assertion_is_tied_to_its_citation():
    articles = [_fake_article("5"), _fake_article("6")]
    text = "La sociedad responde [1]. El plazo es de treinta dias [2]."

    citations, _ = verify_mechanically(text, articles)

    by_mark = {c.mark: c for c in citations}
    assert by_mark[1].assertion.strip() == "La sociedad responde"
    assert by_mark[2].assertion.strip() == "El plazo es de treinta dias"

    assert [c.verdict for c in citations] == [Verdict.WITHOUT_VERDICT] * 2


def test_a_text_without_marks_produces_no_citations():
    citations, failed = verify_mechanically("No encuentro nada.", [_fake_article("5")])

    assert citations == []
    assert failed == []


def test_the_assertion_is_not_cut_at_an_abbreviation_or_an_item():
    articles = [_fake_article("5")]
    cases = [
        (
            "El plazo es de treinta dias. Se aplica el art. II del Titulo Preliminar [1].",
            "Se aplica el art. II del Titulo Preliminar",
        ),
        (
            "El plazo es de treinta dias. Lo regula el D. S. N. 001-2020 vigente [1].",
            "Lo regula el D. S. N. 001-2020 vigente",
        ),
        (
            "El plazo es de treinta dias. Lo regula el D.S. N 001-2020 vigente [1].",
            "Lo regula el D.S. N 001-2020 vigente",
        ),
        (
            "El plazo es de treinta dias. Ver Cap. II del reglamento [1].",
            "Ver Cap. II del reglamento",
        ),
        (
            (
                "El plazo es de treinta dias. Son obligaciones: 1. Pagar el tributo. "
                "2. Presentar la declaracion [1]."
            ),
            "Son obligaciones: 1. Pagar el tributo. 2. Presentar la declaracion",
        ),
        (
            "El plazo es de treinta dias. Única responsable es la sociedad [1].",
            "Única responsable es la sociedad",
        ),
    ]

    for text, expected in cases:
        citations, _ = verify_mechanically(text, articles)
        assert [c.assertion for c in citations] == [expected], text


def test_an_article_number_does_close_a_sentence():
    citations, _ = verify_mechanically(
        "Lo dice el articulo 25. La sociedad responde [1].", [_fake_article("5")]
    )

    assert [c.assertion for c in citations] == ["La sociedad responde"]


def test_two_consecutive_marks_support_the_same_assertion():
    articles = [_fake_article("5"), _fake_article("6")]

    for text in ("La sociedad responde [1][2].", "La sociedad responde [1], [2]."):
        citations, _ = verify_mechanically(text, articles)
        assert [c.assertion for c in citations] == ["La sociedad responde"] * 2, text

    _, failed = verify_mechanically("La sociedad responde [1][9].", articles)
    assert [f.assertion for f in failed] == ["La sociedad responde"]


def test_two_marks_in_a_sentence_each_answer_for_their_stretch():
    articles = [_fake_article("5"), _fake_article("6")]
    text = "La sociedad responde [1] salvo pacto en contrario [2]."

    citations, _ = verify_mechanically(text, articles)

    assert [c.assertion for c in citations] == [
        "La sociedad responde",
        "salvo pacto en contrario",
    ]


def test_a_repeated_mark_is_judged_once_per_assertion():
    articles = [_fake_article("5")]
    text = "La sociedad responde [1]. El plazo es de treinta dias [1]."

    citations, failed = verify_mechanically(text, articles)

    assert [c.mark for c in citations] == [1, 1]
    assert [c.assertion for c in citations] == [
        "La sociedad responde",
        "El plazo es de treinta dias",
    ]
    assert failed == []


def test_a_mark_inside_the_sentence_takes_the_whole_sentence():
    articles = [_fake_article(str(n)) for n in range(1, 6)]
    text = (
        "La defensa posesoria no procede contra el propietario salvo que haya "
        "operado la prescripcion regulada en el articulo 950 [5]. El articulo "
        "[5] esta modificado por la Ley N. 30230, publicada el 12 de julio de 2014."
    )

    citations, _ = verify_mechanically(text, articles)

    assert [c.assertion for c in citations] == [
        (
            "La defensa posesoria no procede contra el propietario salvo que haya "
            "operado la prescripcion regulada en el articulo 950"
        ),
        "El articulo esta modificado por la Ley N. 30230, publicada el 12 de julio de 2014",
    ]


def test_the_markdown_bullet_does_not_hide_the_end_of_the_sentence():
    articles = [_fake_article("5")]
    text = (
        "El contenido del articulo 950 es este [1]:\n\n"
        "- La propiedad inmueble se adquiere por prescripcion mediante la "
        "posesion continua [1].\n"
        "- Se adquiere a los cinco anos cuando median justo titulo y buena fe [1]."
    )

    citations, _ = verify_mechanically(text, articles)

    assert [c.assertion for c in citations] == [
        "El contenido del articulo 950 es este",
        "La propiedad inmueble se adquiere por prescripcion mediante la posesion continua",
        "Se adquiere a los cinco anos cuando median justo titulo y buena fe",
    ]

    citations, _ = verify_mechanically(
        "- La propiedad inmueble se adquiere por prescripcion [1].", articles
    )
    assert [c.assertion for c in citations] == [
        "La propiedad inmueble se adquiere por prescripcion"
    ]


def test_the_line_break_closes_the_sentence_in_a_list_without_periods():
    articles = [_fake_article(str(n)) for n in range(1, 5)]
    text = (
        "El dinero de alimentos debe cubrir, como minimo:\n\n"
        "- sustento [4]  \n- habitacion [4]  \n- vestido [4]"
    )

    citations, _ = verify_mechanically(text, articles)

    assert [c.assertion for c in citations] == ["sustento", "habitacion", "vestido"]


def test_the_widening_stops_at_the_paragraph_and_does_not_eat_the_next_section():
    articles = [_fake_article(str(n)) for n in range(1, 9)]
    text = (
        "El articulo [7] esta modificado el 17 de abril de 2013\n\n"
        "**Reglas sobre descendientes**\n"
        "Todos los hijos tienen iguales derechos sucesorios [8]."
    )

    citations, _ = verify_mechanically(text, articles)

    assert [c.assertion for c in citations] == [
        "El articulo esta modificado el 17 de abril de 2013",
        "Todos los hijos tienen iguales derechos sucesorios",
    ]


def test_the_widening_passes_by_the_mark_it_meets_on_the_way():
    articles = [_fake_article("5"), _fake_article("6")]
    text = "El articulo [1] y el articulo [2] regulan la responsabilidad."

    citations, _ = verify_mechanically(text, articles)

    assert [c.assertion for c in citations] == [
        "El articulo y el articulo regulan la responsabilidad",
        "y el articulo regulan la responsabilidad",
    ]


def test_only_what_does_not_stand_alone_is_widened():
    articles = [_fake_article("5"), _fake_article("6")]

    citations, _ = verify_mechanically(
        "La sociedad responde [1] salvo pacto en contrario [2].", articles
    )
    assert [c.assertion for c in citations] == [
        "La sociedad responde",
        "salvo pacto en contrario",
    ]

    citations, _ = verify_mechanically(
        "Ademas, la lista incluye normas que desarrollan algunos numerales del "
        "[1] que regula la reforma constitucional.",
        articles,
    )
    assert [c.assertion for c in citations] == [
        (
            "Ademas, la lista incluye normas que desarrollan algunos numerales del "
            "que regula la reforma constitucional"
        )
    ]


def test_the_bold_of_the_label_does_not_travel_inside_the_assertion():
    articles = [_fake_article(str(n)) for n in range(1, 4)]
    text = (
        "**Ejemplo:** Si una persona fallece dejando un inmueble situado en el "
        "Perú, un testamento otorgado válidamente en el extranjero y dos hijos, "
        "la sucesión del inmueble se rige por la ley peruana en el supuesto "
        "previsto [1]."
    )

    citations, _ = verify_mechanically(text, articles)

    assert [c.assertion for c in citations] == [
        (
            "Si una persona fallece dejando un inmueble situado en el Perú, un "
            "testamento otorgado válidamente en el extranjero y dos hijos, la "
            "sucesión del inmueble se rige por la ley peruana en el supuesto previsto"
        )
    ]
    assert "*" not in citations[0].assertion


def test_emphasis_mid_sentence_does_not_reach_the_judge_either():
    articles = [_fake_article("5")]

    citations, _ = verify_mechanically(
        "El plazo es de **treinta días** y el `cómputo` es en días hábiles [1].",
        articles,
    )

    assert [c.assertion for c in citations] == [
        "El plazo es de treinta días y el cómputo es en días hábiles"
    ]


def test_the_hyphen_of_a_law_is_not_emphasis_and_is_left_alone():
    articles = [_fake_article("5")]

    citations, _ = verify_mechanically(
        "Lo regula el D.S. 003-97-TR y su plazo es de treinta días [1].", articles
    )

    assert [c.assertion for c in citations] == [
        "Lo regula el D.S. 003-97-TR y su plazo es de treinta días"
    ]


def test_the_bold_label_does_not_take_the_numbered_item_down():
    articles = [_fake_article("5")]

    citations, _ = verify_mechanically(
        "**Requisitos:** Son obligaciones: 1. Pagar el tributo. 2. Presentar la declaración [1].",
        articles,
    )

    assert [c.assertion for c in citations] == [
        "Son obligaciones: 1. Pagar el tributo. 2. Presentar la declaración"
    ]


def test_the_subordinate_hanging_from_the_previous_mark_still_comes_out_alone():
    articles = [_fake_article(str(n)) for n in range(1, 4)]

    for separator in (",", ";"):
        citations, _ = verify_mechanically(
            f"El heredero adquiere la herencia desde la muerte del causante [2]"
            f"{separator} salvo que exista una causal de indignidad aplicable [3].",
            articles,
        )
        assert [c.assertion for c in citations] == [
            "El heredero adquiere la herencia desde la muerte del causante",
            "salvo que exista una causal de indignidad aplicable",
        ], separator


def _citation(mark: int, number: str, assertion: str = "La sociedad responde") -> Citation:
    return Citation(
        mark=mark,
        article=_fake_article(number),
        verdict=Verdict.WITHOUT_VERDICT,
        assertion=assertion,
    )


class _SlowJudge:
    def __init__(
        self,
        wait_times: dict[str, float],
        verdicts: dict[str, Verdict] | None = None,
    ) -> None:
        self.wait_times = wait_times
        self.verdicts = verdicts or {}

    def expand(self, query: str) -> Expansion:
        return Expansion()

    def supports(self, assertion: str, article: Article) -> Verdict:
        time.sleep(self.wait_times.get(article.number, 0.0))
        return self.verdicts.get(article.number, Verdict.SUPPORTS)


def test_the_judge_sees_only_the_assertion_and_the_article():
    judge = FakeJudge()
    citations = [_citation(1, "5", "La sociedad responde")]

    verify_attribution(citations, judge)

    assert judge.seen_assertions == [("La sociedad responde", "5")]

    other = FakeJudge()
    verify_attribution(
        [*citations, _citation(2, "6", "El plazo es de treinta dias")],
        other,
    )

    assert sorted(other.seen_assertions) == [
        ("El plazo es de treinta dias", "6"),
        ("La sociedad responde", "5"),
    ]


def test_an_attribution_the_article_does_not_support_fails():
    judge = FakeJudge(verdicts={"6": Verdict.DOES_NOT_SUPPORT})
    citations = [_citation(1, "5"), _citation(2, "6", "El plazo es de treinta dias")]

    good, failed = verify_attribution(citations, judge)

    assert [c.mark for c in good] == [1]
    assert failed[0].reason is FailureReason.NOT_SUPPORTED
    assert failed[0].article is not None

    assert good[0].verdict is Verdict.SUPPORTS

    assert failed[0].article.number == "6"
    assert failed[0].assertion == "El plazo es de treinta dias"


def test_the_judge_without_verdict_is_not_counted_as_a_wrong_attribution():
    judge = FakeJudge(by_default=Verdict.WITHOUT_VERDICT)
    citations = [_citation(1, "5", "X")]

    good, failed = verify_attribution(citations, judge)

    assert good == []
    assert failed[0].reason is FailureReason.JUDGE_WITHOUT_VERDICT
    assert failed[0].reason is not FailureReason.NOT_SUPPORTED


def test_when_in_doubt_the_citation_does_not_pass():
    citations = [_citation(1, "5")]

    for verdict in Verdict:
        good, failed = verify_attribution(citations, FakeJudge(by_default=verdict))
        assert bool(good) is (verdict is Verdict.SUPPORTS), verdict
        assert bool(failed) is (verdict is not Verdict.SUPPORTS), verdict


def test_without_citations_the_judge_is_not_called():
    judge = FakeJudge()

    assert verify_attribution([], judge) == ([], [])
    assert judge.seen_assertions == []


def test_the_judge_calls_overlap():
    citations = [_citation(i, str(i)) for i in range(1, 5)]
    judge = _SlowJudge(wait_times={str(i): 0.1 for i in range(1, 5)})

    beginning = time.perf_counter()
    good, _ = verify_attribution(citations, judge)
    elapsed = time.perf_counter() - beginning

    assert len(good) == 4
    assert elapsed < 0.25, f"{elapsed:.3f}s: parece un bucle secuencial"


def test_the_citation_order_does_not_depend_on_completion_order():
    citations = [_citation(1, "5"), _citation(2, "6"), _citation(3, "7")]
    judge = _SlowJudge(
        wait_times={"5": 0.12, "6": 0.06, "7": 0.0},
        verdicts={"5": Verdict.DOES_NOT_SUPPORT},
    )

    good, failed = verify_attribution(citations, judge)

    assert [c.mark for c in good] == [2, 3]
    assert [f.mark for f in failed] == [1]
    assert failed[0].article.number == "5"


class _DirectedEmbedder:
    def __init__(self, angles: dict[str, float]) -> None:
        self.angles = angles
        self.queries: list[str] = []

    @property
    def name(self) -> str:
        return "dirigido"

    @property
    def dimensions(self) -> int:
        return VECTOR_DIMENSIONS

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.queries.extend(texts)
        vectors = []
        for text in texts:
            angle = next(
                (a for mark, a in self.angles.items() if mark in text),
                math.pi,
            )
            vector = [0.0] * VECTOR_DIMENSIONS
            vector[0] = math.cos(angle)
            vector[1] = math.sin(angle)
            vectors.append(vector)
        return vectors


NATURAL_QUERY = "me pueden despedir por faltar tres dias?"
EXPANDED_TERM = "inasistencia injustificada"
FILLERS = 12


def _seed_vocabulary_gap(session) -> tuple[Article, _DirectedEmbedder]:
    law = Law(kind="LEY", number="30057", summary="Ley del Servicio Civil")
    for i in range(1, FILLERS + 1):
        law.articles.append(
            Article(
                number=str(i),
                text=f"RELLENO_{i:02d}. El plazo para el pago de la remuneracion es de treinta.",
            )
        )
    law.articles.append(
        Article(
            number="25",
            text="Constituye causa justa de cese la inasistencia injustificada del trabajador.",
        )
    )
    session.add(law)
    session.flush()
    session.commit()

    angles: dict[str, float] = {f"RELLENO_{i:02d}": 0.01 * i for i in range(1, FILLERS + 1)}
    angles["inasistencia"] = 3.0
    angles["despedir"] = 0.0
    embedder = _DirectedEmbedder(angles)
    embed_corpus(session, embedder, Variant.ONLY, run_batch=FILLERS + 1)
    embedder.queries.clear()

    return _article_by_number(session, law, "25"), embedder


def _article_by_number(session, law: Law, number: str) -> Article:
    return session.query(Article).filter_by(law_id=law.id, number=number).one()


def _writer(*answers: str) -> FakeWriter:
    return FakeWriter(answers=list(answers))


def test_a_made_up_citation_triggers_a_retry(session):
    _, embedder = _seed_vocabulary_gap(session)
    writer = _writer(
        "La sociedad responde [1]. El plazo es de treinta dias [99].",
        "La sociedad responde [1].",
    )

    answer = respond(session, embedder, NATURAL_QUERY, writer=writer, judge=FakeJudge())

    assert answer.retries == 1
    assert answer.has_answer
    assert len(writer.calls) == 2
    _, articles_1, failures_1 = writer.calls[0]
    _, articles_2, failures_2 = writer.calls[1]
    assert failures_1 is None
    assert [a.id for a in articles_1] == [a.id for a in articles_2]
    assert embedder.queries == [NATURAL_QUERY]
    assert failures_2[0].reason is FailureReason.NOT_RETRIEVED
    assert failures_2[0].mark == 99
    assert answer.retries == len(writer.calls) - 1
    assert answer.text == "La sociedad responde [1]."
    assert answer.failed == []


def test_if_the_retry_fails_too_there_is_no_answer(session):
    _, embedder = _seed_vocabulary_gap(session)
    writer = _writer("Algo [99].", "Otra cosa [99].")

    answer = respond(session, embedder, NATURAL_QUERY, writer=writer, judge=FakeJudge())

    assert answer.text is None
    assert not answer.has_answer
    assert answer.retrieved_articles
    assert answer.retries == 1
    assert len(writer.calls) == 2
    assert answer.retries == len(writer.calls) - 1
    assert [f.reason for f in answer.failed] == [FailureReason.NOT_RETRIEVED]


def test_only_the_natural_mode_is_expanded(session):
    _seed_civil_code(session)
    session.commit()
    embedder = _DirectedEmbedder({"1969": 0.0})
    embed_corpus(session, embedder, Variant.ONLY, run_batch=2)
    judge = FakeJudge(expansion=[EXPANDED_TERM])

    exact = respond(
        session,
        embedder,
        "articulo 1969 del Codigo Civil",
        writer=_writer("Responde [1]."),
        judge=judge,
    )
    natural = respond(
        session,
        embedder,
        "me pueden despedir por faltar?",
        writer=_writer("Responde [1]."),
        judge=judge,
    )

    assert exact.mode is QueryMode.EXACT
    assert exact.expanded_terms == []
    assert natural.mode is QueryMode.NATURAL
    assert natural.expanded_terms == [EXPANDED_TERM]


def test_the_expansion_brings_what_the_original_query_does_not_find(session):
    target, embedder = _seed_vocabulary_gap(session)

    without_expanding = respond(
        session,
        embedder,
        NATURAL_QUERY,
        writer=_writer("X [1]."),
        judge=FakeJudge(),
    )
    with_expansion = respond(
        session,
        embedder,
        NATURAL_QUERY,
        writer=_writer("X [1]."),
        judge=FakeJudge(expansion=[EXPANDED_TERM]),
    )

    ids_without = [a.id for a in without_expanding.retrieved_articles]
    assert target.id not in ids_without
    assert len(ids_without) == 10

    ids_with = [a.id for a in with_expansion.retrieved_articles]
    assert target.id in ids_with
    assert len(ids_with) == 10
    assert ids_with[0] == ids_without[0]


def test_without_expansion_the_context_is_what_the_search_returns(session):
    _, embedder = _seed_vocabulary_gap(session)
    query = "inasistencia injustificada"

    expected = [a.id for a, _ in search_hybrid(session, embedder, query, limit=10)]
    answer = respond(
        session,
        embedder,
        query,
        writer=_writer("X [1]."),
        judge=FakeJudge(expansion=["ruido que no se pide"]),
    )

    assert answer.mode is QueryMode.TECHNICAL
    assert answer.expanded_terms == []
    assert expected, "la busqueda no devolvio nada: el test no compara nada"
    assert [a.id for a in answer.retrieved_articles] == expected


def test_the_articles_are_not_repeated_nor_exceed_the_limit(session):
    _, embedder = _seed_vocabulary_gap(session)

    without = respond(
        session,
        embedder,
        NATURAL_QUERY,
        writer=_writer("X [1]."),
        judge=FakeJudge(),
    )
    repeated = respond(
        session,
        embedder,
        NATURAL_QUERY,
        writer=_writer("X [1]."),
        judge=FakeJudge(expansion=[NATURAL_QUERY]),
    )

    ids = [a.id for a in repeated.retrieved_articles]
    assert len(ids) == len(set(ids))
    assert ids == [a.id for a in without.retrieved_articles]

    short = respond(
        session,
        embedder,
        NATURAL_QUERY,
        limit=3,
        writer=_writer("X [1]."),
        judge=FakeJudge(expansion=[EXPANDED_TERM]),
    )

    assert len(short.retrieved_articles) == 3


def test_a_blank_expansion_term_does_not_take_a_slot(session):
    _, embedder = _seed_vocabulary_gap(session)

    clean_one = respond(
        session,
        embedder,
        NATURAL_QUERY,
        writer=_writer("X [1]."),
        judge=FakeJudge(expansion=[EXPANDED_TERM]),
    )
    dirty = respond(
        session,
        embedder,
        NATURAL_QUERY,
        writer=_writer("X [1]."),
        judge=FakeJudge(expansion=["", "   ", EXPANDED_TERM, "\n"]),
    )

    assert dirty.expanded_terms == [EXPANDED_TERM]
    assert [a.id for a in dirty.retrieved_articles] == [a.id for a in clean_one.retrieved_articles]


SUBQUESTION = "que indemnizacion corresponde por despido arbitrario"


def _seed_question_with_parts(session) -> tuple[Article, Article, _DirectedEmbedder]:
    law = Law(kind="LEY", number="30057", summary="Ley del Servicio Civil")
    for i in range(1, FILLERS + 1):
        law.articles.append(
            Article(
                number=str(i),
                text=f"RELLENO_{i:02d}. El plazo para el pago de la remuneracion es de treinta.",
            )
        )
    for i in range(1, FILLERS + 1):
        law.articles.append(
            Article(
                number=f"1{i:02d}",
                text=f"CERCANO_{i:02d}. El registro de control de asistencia se conserva cinco.",
            )
        )
    law.articles.append(
        Article(
            number="25",
            text="Constituye causa justa de cese la inasistencia injustificada del trabajador.",
        )
    )
    law.articles.append(
        Article(
            number="40",
            text="El despido arbitrario da lugar al pago de una indemnizacion como reparacion.",
        )
    )
    session.add(law)
    session.flush()
    session.commit()

    angles: dict[str, float] = {f"RELLENO_{i:02d}": 0.01 * i for i in range(1, FILLERS + 1)}
    angles.update({f"CERCANO_{i:02d}": 3.0 + 0.01 * i for i in range(1, FILLERS + 1)})
    angles["inasistencia"] = 3.0
    angles["indemnizacion"] = 1.5
    angles["despedir"] = 0.0
    embedder = _DirectedEmbedder(angles)
    embed_corpus(session, embedder, Variant.ONLY, run_batch=2 * FILLERS + 2)
    embedder.queries.clear()

    return (
        _article_by_number(session, law, "25"),
        _article_by_number(session, law, "40"),
        embedder,
    )


def test_a_subquestion_brings_what_neither_the_query_nor_the_terms_reach(session):
    _, target, embedder = _seed_question_with_parts(session)

    without = respond(
        session,
        embedder,
        NATURAL_QUERY,
        limit=10,
        limit_with_subquestions=10,
        writer=_writer("X [1]."),
        judge=FakeJudge(expansion=[EXPANDED_TERM]),
    )
    with_it = respond(
        session,
        embedder,
        NATURAL_QUERY,
        limit=10,
        limit_with_subquestions=10,
        writer=_writer("X [1]."),
        judge=FakeJudge(expansion=[EXPANDED_TERM], subquestions=[SUBQUESTION]),
    )

    ids_without = [a.id for a in without.retrieved_articles]
    assert target.id not in ids_without
    assert len(ids_without) == 10

    ids_with = [a.id for a in with_it.retrieved_articles]
    assert target.id in ids_with
    assert len(ids_with) == 10
    assert ids_with[0] == ids_without[0]
    assert with_it.subquestions == [SUBQUESTION]


def test_the_subquestions_go_last_in_the_distribution(session):
    by_term, by_subquestion, embedder = _seed_question_with_parts(session)

    answer = respond(
        session,
        embedder,
        NATURAL_QUERY,
        limit=10,
        limit_with_subquestions=10,
        writer=_writer("X [1]."),
        judge=FakeJudge(expansion=[EXPANDED_TERM], subquestions=[SUBQUESTION]),
    )

    ids = [a.id for a in answer.retrieved_articles]
    assert ids.index(by_term.id) < ids.index(by_subquestion.id)
    assert ids.index(by_term.id) > 0


def test_the_context_cap_goes_up_only_with_subquestions(session):
    _, _, embedder = _seed_question_with_parts(session)

    without = respond(
        session,
        embedder,
        NATURAL_QUERY,
        limit=3,
        limit_with_subquestions=6,
        writer=_writer("X [1]."),
        judge=FakeJudge(expansion=[EXPANDED_TERM]),
    )
    with_it = respond(
        session,
        embedder,
        NATURAL_QUERY,
        limit=3,
        limit_with_subquestions=6,
        writer=_writer("X [1]."),
        judge=FakeJudge(expansion=[EXPANDED_TERM], subquestions=[SUBQUESTION]),
    )

    assert len(without.retrieved_articles) == 3
    assert len(with_it.retrieved_articles) == 6


def test_with_subquestions_never_fewer_articles_fit_than_without(session):
    _, _, embedder = _seed_question_with_parts(session)

    answer = respond(
        session,
        embedder,
        NATURAL_QUERY,
        limit=12,
        limit_with_subquestions=6,
        writer=_writer("X [1]."),
        judge=FakeJudge(expansion=[EXPANDED_TERM], subquestions=[SUBQUESTION]),
    )

    assert len(answer.retrieved_articles) == 12


def test_the_subquestions_do_not_put_the_same_article_twice(session):
    _, _, embedder = _seed_question_with_parts(session)

    answer = respond(
        session,
        embedder,
        NATURAL_QUERY,
        limit=10,
        limit_with_subquestions=10,
        writer=_writer("X [1]."),
        judge=FakeJudge(subquestions=[NATURAL_QUERY, NATURAL_QUERY]),
    )

    ids = [a.id for a in answer.retrieved_articles]
    assert len(ids) == len(set(ids))
    without = respond(
        session,
        embedder,
        NATURAL_QUERY,
        limit=10,
        limit_with_subquestions=10,
        writer=_writer("X [1]."),
        judge=FakeJudge(),
    )
    assert ids == [a.id for a in without.retrieved_articles]


def test_a_blank_subquestion_takes_no_slot_nor_widens_the_context(session):
    _, _, embedder = _seed_question_with_parts(session)

    answer = respond(
        session,
        embedder,
        NATURAL_QUERY,
        limit=3,
        limit_with_subquestions=6,
        writer=_writer("X [1]."),
        judge=FakeJudge(subquestions=["", "   ", "\n"]),
    )

    assert answer.subquestions == []
    assert len(answer.retrieved_articles) == 3


def test_the_answer_declares_the_subquestions_even_without_an_answer(session):
    _, _, embedder = _seed_question_with_parts(session)

    answer = respond(
        session,
        embedder,
        NATURAL_QUERY,
        writer=_writer("Prosa sin ninguna marca."),
        judge=FakeJudge(expansion=[EXPANDED_TERM], subquestions=[SUBQUESTION]),
    )

    assert answer.text is None
    assert answer.retrieved_articles
    assert answer.expanded_terms == [EXPANDED_TERM]
    assert answer.subquestions == [SUBQUESTION]


def test_the_modes_that_do_not_expand_are_not_decomposed(session):
    _, _, embedder = _seed_question_with_parts(session)
    query = "inasistencia injustificada"

    answer = respond(
        session,
        embedder,
        query,
        limit=3,
        limit_with_subquestions=6,
        writer=_writer("X [1]."),
        judge=FakeJudge(expansion=["ruido"], subquestions=["mas ruido"]),
    )

    assert answer.mode is QueryMode.TECHNICAL
    assert answer.expanded_terms == []
    assert answer.subquestions == []
    assert len(answer.retrieved_articles) == 3


def test_without_retrieved_articles_the_writer_is_not_called(session):
    writer = _writer("La sociedad responde [1].")

    answer = respond(
        session, _DirectedEmbedder({}), NATURAL_QUERY, writer=writer, judge=FakeJudge()
    )

    assert answer.retrieved_articles == []
    assert writer.calls == []
    assert answer.text is None
    assert answer.citations == []
    assert answer.retries == 0
    assert answer.mode is QueryMode.NATURAL


def test_prose_without_any_citation_is_not_an_answer(session):
    _, embedder = _seed_vocabulary_gap(session)
    writer = _writer("Los articulos no responden a esta pregunta.")

    answer = respond(session, embedder, NATURAL_QUERY, writer=writer, judge=FakeJudge())

    assert answer.text is None
    assert not answer.has_answer
    assert answer.retrieved_articles
    assert len(writer.calls) == 1
    assert answer.retries == 0
    assert answer.retries == len(writer.calls) - 1
    assert answer.failed == []


def test_a_retry_that_gives_up_keeps_the_reason_of_the_first_attempt(session):
    _, embedder = _seed_vocabulary_gap(session)
    writer = _writer(
        "La sociedad responde [99].",
        "No puedo responder con estos articulos.",
    )

    answer = respond(session, embedder, NATURAL_QUERY, writer=writer, judge=FakeJudge())

    assert answer.text is None
    assert len(writer.calls) == 2
    assert answer.retries == 1
    assert [f.reason for f in answer.failed] == [FailureReason.NOT_RETRIEVED]
    assert answer.retrieved_articles


def test_every_answer_with_text_has_at_least_one_verified_citation(session):
    _, embedder = _seed_vocabulary_gap(session)
    cases = [
        ("prosa sin marcas", "No encuentro nada en los articulos.", FakeJudge()),
        ("la marca inventada", "La sociedad responde [99].", FakeJudge()),
        (
            "la atribucion erronea",
            "La sociedad responde [1].",
            FakeJudge(by_default=Verdict.DOES_NOT_SUPPORT),
        ),
        (
            "el juez sin veredicto",
            "La sociedad responde [1].",
            FakeJudge(by_default=Verdict.WITHOUT_VERDICT),
        ),
        (
            "una buena y una inventada",
            "La sociedad responde [1] y el plazo es de treinta dias [99].",
            FakeJudge(),
        ),
        ("la que si vale", "La sociedad responde [1].", FakeJudge()),
    ]

    answered = 0
    for name, text, judge in cases:
        answer = respond(session, embedder, NATURAL_QUERY, writer=_writer(text), judge=judge)

        if answer.has_answer:
            answered += 1
            assert answer.citations, name
            assert all(c.verdict is Verdict.SUPPORTS for c in answer.citations), name
            assert answer.failed == [], name
        else:
            assert answer.text is None, name
            assert answer.citations == [], name
            assert answer.retrieved_articles, name

    assert answered == 1, "el barrido no llego a responder ni una vez: no prueba nada"


def test_nothing_changes_the_text_after_verifying_it(session):
    _, embedder = _seed_vocabulary_gap(session)
    composed_text = (
        "  La  sociedad **responde** por los actos de sus representantes [1].\n\n"
        "El plazo es de treinta dias [1].  "
    )
    writer = _writer(composed_text)

    answer = respond(session, embedder, NATURAL_QUERY, writer=writer, judge=FakeJudge())

    assert answer.text == composed_text
    assert answer.citations
    without_markup = answer.text.replace("**", "")
    for citation in answer.citations:
        assert citation.assertion in without_markup, citation.assertion
    assert answer.citations[0].assertion == (
        "La  sociedad responde por los actos de sus representantes"
    )


def test_the_engine_facade_exports_the_whole_pipeline(session):
    from leyes_pe import engine

    assert engine.respond is respond
    assert set(engine.__all__) == {
        "RepealNotice",
        "Citation",
        "FailedCitation",
        "RepealingClause",
        "Judge",
        "QueryMode",
        "FailureReason",
        "EditorNote",
        "Observer",
        "RepealProvenance",
        "Writer",
        "Answer",
        "Verdict",
        "notice_of_repeal",
        "respond",
    }
    for name in engine.__all__:
        assert hasattr(engine, name), name


def _seed_law_with_repealed(session) -> Law:
    law = Law(kind="LEY", number="27337", summary="Codigo de los Ninos")
    law.articles.append(
        Article(
            number="121",
            text="El adolescente infractor mayor de catorce anos.",
            status=ArticleStatus.REPEALED,
            in_force_until=date(2016, 12, 30),
        )
    )
    law.articles.append(
        Article(number="122", text="La internacion es una medida privativa de libertad.")
    )
    session.add(law)
    session.flush()
    repealed = _article_by_number(session, law, "121")
    session.add(
        ValidityFact(
            article_id=repealed.id,
            action=ValidityAction.REPEALED,
            scope=FactScope.FULL_ARTICLE,
            ambit="Articulo",
            source_law_kind="DECRETO LEGISLATIVO",
            source_law_number="1297",
            date_value=date(2016, 12, 30),
            note_text=(
                "(*) Articulo derogado por la primera disposicion complementaria "
                "derogatoria del Decreto Legislativo N 1297, publicado el 30 de "
                "diciembre de 2016."
            ),
            note_offset=0,
        )
    )
    session.flush()
    return law


def test_a_repealed_article_cited_by_its_number_stops_being_invisible(session):
    _seed_law_with_repealed(session)

    notice = notice_of_repeal(session, "articulo 121 de la Ley 27337")

    assert notice is not None
    assert notice.article.number == "121"
    assert notice.article.status is ArticleStatus.REPEALED
    assert notice.provenance is RepealProvenance.EDITOR_NOTE
    assert notice.repealing_law == "DECRETO LEGISLATIVO 1297"
    assert notice.date_value == date(2016, 12, 30)
    assert "Decreto Legislativo N 1297" in notice.note


def test_an_in_force_article_produces_no_notice(session):
    _seed_law_with_repealed(session)

    assert notice_of_repeal(session, "articulo 122 de la Ley 27337") is None
    assert notice_of_repeal(session, "articulo 99999 de la Ley 27337") is None
    assert notice_of_repeal(session, "responsabilidad extracontractual") is None


def _fact_of(session, article: Article) -> ValidityFact:
    return session.query(ValidityFact).filter_by(article_id=article.id).one()


def test_a_repeal_note_the_recomputation_did_not_apply_is_not_named(session):
    law = _seed_law_with_repealed(session)
    article = _article_by_number(session, law, "121")
    _fact_of(session, article).date_value = date(2021, 5, 2)
    session.flush()

    notice = notice_of_repeal(session, "articulo 121 de la Ley 27337")

    assert notice is not None
    assert notice.article.status is ArticleStatus.REPEALED
    assert notice.evidence is None
    assert notice.provenance is RepealProvenance.NOT_ON_RECORD
    assert notice.repealing_law is None
    assert notice.date_value is None
    assert notice.note is None


def test_without_an_applied_repeal_date_nobody_is_named_either(session):
    law = _seed_law_with_repealed(session)
    article = _article_by_number(session, law, "121")
    article.in_force_until = None
    _fact_of(session, article).date_value = None
    session.flush()

    notice = notice_of_repeal(session, "articulo 121 de la Ley 27337")

    assert notice is not None
    assert notice.article.status is ArticleStatus.REPEALED
    assert notice.evidence is None
    assert notice.provenance is RepealProvenance.NOT_ON_RECORD
    assert notice.repealing_law is None
    assert notice.note is None


def _repealed_by_the_graph(session) -> Article:
    law = _seed_law_with_repealed(session)
    article = _article_by_number(session, law, "121")
    article.in_force_until = None
    fact = _fact_of(session, article)
    fact.ambit = "Articulos"
    fact.date_value = date(1995, 8, 8)
    session.flush()
    return article


def _clause_that_repeals(
    session,
    destination: Article,
    *,
    number: str = "26520",
    article: str = "DT-Primera",
    kind: RelationKind = RelationKind.REPEALS,
    date_value: date | None = None,
) -> Article:
    law = Law(kind="LEY", number=number, summary="Ley del Defensor del Pueblo")
    law.articles.append(Article(number=article, text="Derogase el Decreto Legislativo 52."))
    session.add(law)
    session.flush()
    origin = _article_by_number(session, law, article)
    session.add(
        Relation(
            source_article_id=origin.id,
            destination_article_id=destination.id,
            kind=kind,
            date_value=date_value,
        )
    )
    session.flush()
    return origin


def test_one_repealed_by_the_graph_names_the_clause_and_not_the_rejected_note(session):
    article = _repealed_by_the_graph(session)
    live = session.query(Article).filter_by(law_id=article.law_id, number="122").one()
    _clause_that_repeals(session, live, number="30000", article="DCD-Unica")
    _clause_that_repeals(session, article)

    notice = notice_of_repeal(session, "articulo 121 de la Ley 27337")

    assert notice is not None
    assert notice.provenance is RepealProvenance.REPEALING_CLAUSE
    assert notice.repealing_law == "LEY 26520"
    assert notice.evidence.article.number == "DT-Primera"
    assert notice.note is None
    assert notice.date_value is None


def test_the_repealing_clause_travels_with_its_date_when_there_is_one(session):
    article = _repealed_by_the_graph(session)
    _clause_that_repeals(session, article, date_value=date(1996, 1, 2))

    notice = notice_of_repeal(session, "articulo 121 de la Ley 27337")

    assert notice.provenance is RepealProvenance.REPEALING_CLAUSE
    assert notice.date_value == date(1996, 1, 2)


def test_with_two_clauses_the_earliest_is_named(session):
    article = _repealed_by_the_graph(session)
    _clause_that_repeals(
        session, article, number="30000", article="DCD-Unica", date_value=date(2001, 1, 1)
    )
    _clause_that_repeals(session, article, date_value=date(1996, 1, 2))

    notice = notice_of_repeal(session, "articulo 121 de la Ley 27337")

    assert notice.repealing_law == "LEY 26520"
    assert notice.date_value == date(1996, 1, 2)


def test_a_repealing_clause_not_yet_effective_names_nobody(session):
    article = _repealed_by_the_graph(session)
    tomorrow = date.today() + timedelta(days=1)  # noqa: DTZ011
    _clause_that_repeals(session, article, date_value=tomorrow)

    notice = notice_of_repeal(session, "articulo 121 de la Ley 27337")

    assert notice is not None
    assert notice.evidence is None
    assert notice.provenance is RepealProvenance.NOT_ON_RECORD


def test_a_relation_that_is_not_a_repeal_is_not_a_cause_of_repeal(session):
    article = _repealed_by_the_graph(session)
    _clause_that_repeals(session, article, kind=RelationKind.AMENDS)

    notice = notice_of_repeal(session, "articulo 121 de la Ley 27337")

    assert notice is not None
    assert notice.evidence is None
    assert notice.provenance is RepealProvenance.NOT_ON_RECORD


def test_the_repeal_notice_spends_no_writer_or_judge(session):
    _seed_law_with_repealed(session)
    session.commit()
    embedder = _DirectedEmbedder({"adolescente": 0.0})
    embed_corpus(session, embedder, Variant.ONLY, run_batch=2)
    embedder.queries.clear()
    writer = _writer("Lo que sea [1].")
    judge = FakeJudge()

    answer = respond(session, embedder, "articulo 121 de la Ley 27337", writer=writer, judge=judge)

    assert writer.calls == []
    assert judge.seen_assertions == []
    assert embedder.queries == []
    assert answer.repeal is not None
    assert answer.repeal.article.number == "121"


def test_the_repeal_notice_is_not_a_composed_answer(session):
    _seed_law_with_repealed(session)
    session.commit()
    embedder = _DirectedEmbedder({"adolescente": 0.0})
    embed_corpus(session, embedder, Variant.ONLY, run_batch=2)

    answer = respond(
        session,
        embedder,
        "articulo 121 de la Ley 27337",
        writer=_writer("Lo que sea [1]."),
        judge=FakeJudge(),
    )

    assert answer.text is None
    assert not answer.has_answer
    assert answer.citations == []
    assert answer.retrieved_articles == []
    assert answer.retries == 0
    assert answer.mode is QueryMode.EXACT


def test_a_normal_answer_brings_no_repeal_notice(session):
    _, embedder = _seed_vocabulary_gap(session)

    answer = respond(
        session,
        embedder,
        NATURAL_QUERY,
        writer=_writer("La sociedad responde [1]."),
        judge=FakeJudge(),
    )

    assert answer.repeal is None
    assert answer.has_answer


def test_a_repealed_one_does_not_appear_in_a_normal_search(session):
    _seed_law_with_repealed(session)
    session.commit()
    embedder = _DirectedEmbedder({"adolescente": 0.0, "internacion": 0.01})
    embed_corpus(session, embedder, Variant.ONLY, run_batch=2)

    for query in ("articulo 121 de la Ley 27337", "adolescente infractor"):
        lexical = search_text(session, query, limit=10)
        hybrid = search_hybrid(session, embedder, query, limit=10)
        assert all(a.status is not ArticleStatus.REPEALED for a, _ in lexical), query
        assert all(a.status is not ArticleStatus.REPEALED for a, _ in hybrid), query
        assert "121" not in [a.number for a, _ in lexical], query
        assert "121" not in [a.number for a, _ in hybrid], query

    assert cited_article(session, "articulo 121 de la Ley 27337") is None


class _Spy:
    def __init__(self) -> None:
        self.milestones: list[tuple[str, dict]] = []

    def stage(self, name: str, **data) -> None:
        self.milestones.append((name, data))

    def articles(self, articles: list[Article], mode: QueryMode) -> None:
        self.milestones.append(("articulos", {"cuantos": len(articles), "modo": mode}))

    @property
    def names(self) -> list[str]:
        return [name for name, _ in self.milestones]

    def data_of(self, name: str) -> list[dict]:
        return [data for milestone, data in self.milestones if milestone == name]


class TestObserver:
    def test_without_observer_nothing_changes(self, session):
        _, embedder = _seed_vocabulary_gap(session)

        the_usual = respond(
            session,
            embedder,
            NATURAL_QUERY,
            writer=_writer("X [1]."),
            judge=FakeJudge(),
        )
        with_null = respond(
            session,
            embedder,
            NATURAL_QUERY,
            writer=_writer("X [1]."),
            judge=FakeJudge(),
            observer=None,
        )

        assert the_usual.text == with_null.text == "X [1]."
        assert the_usual.has_answer and with_null.has_answer
        assert [a.id for a in the_usual.retrieved_articles] == [
            a.id for a in with_null.retrieved_articles
        ]
        assert the_usual.mode is with_null.mode
        assert the_usual.retries == with_null.retries == 0

    def test_the_observer_sees_the_milestones_in_order(self, session):
        _, embedder = _seed_vocabulary_gap(session)
        spy = _Spy()

        respond(
            session,
            embedder,
            NATURAL_QUERY,
            writer=_writer("X [1]."),
            judge=FakeJudge(expansion=[EXPANDED_TERM]),
            observer=spy,
        )

        assert spy.names == [
            "clasificando",
            "expandiendo",
            "recuperando",
            "articulos",
            "redactando",
            "verificando",
            "verificando",
        ]
        assert spy.data_of("expandiendo") == [{"terms": [EXPANDED_TERM]}]
        assert spy.data_of("articulos") == [{"cuantos": 10, "modo": QueryMode.NATURAL}]

    def test_expanding_only_in_natural(self, session):
        _seed_civil_code(session)
        session.commit()
        embedder = _DirectedEmbedder({"1969": 0.0})
        embed_corpus(session, embedder, Variant.ONLY, run_batch=2)
        judge = FakeJudge(expansion=[EXPANDED_TERM])

        exact_spy = _Spy()
        exact = respond(
            session,
            embedder,
            "articulo 1969 del Codigo Civil",
            writer=_writer("Responde [1]."),
            judge=judge,
            observer=exact_spy,
        )
        natural_spy = _Spy()
        natural = respond(
            session,
            embedder,
            "me pueden despedir por faltar?",
            writer=_writer("Responde [1]."),
            judge=judge,
            observer=natural_spy,
        )

        assert exact.mode is QueryMode.EXACT
        assert "expandiendo" not in exact_spy.names
        assert "clasificando" in exact_spy.names
        assert exact_spy.data_of("articulos") == [{"cuantos": 2, "modo": QueryMode.EXACT}]

        assert natural.mode is QueryMode.NATURAL
        assert natural_spy.data_of("expandiendo") == [{"terms": [EXPANDED_TERM]}]

    def test_expanding_carries_the_subquestions_when_there_are_any(self, session):
        _, _, embedder = _seed_question_with_parts(session)

        with_it = _Spy()
        respond(
            session,
            embedder,
            NATURAL_QUERY,
            writer=_writer("X [1]."),
            judge=FakeJudge(expansion=[EXPANDED_TERM], subquestions=[SUBQUESTION]),
            observer=with_it,
        )
        without = _Spy()
        respond(
            session,
            embedder,
            NATURAL_QUERY,
            writer=_writer("X [1]."),
            judge=FakeJudge(expansion=[EXPANDED_TERM]),
            observer=without,
        )

        assert with_it.names.count("expandiendo") == 1
        assert with_it.data_of("expandiendo") == [
            {"terms": [EXPANDED_TERM], "subquestions": [SUBQUESTION]}
        ]
        assert without.data_of("expandiendo") == [{"terms": [EXPANDED_TERM]}]

    def test_verifying_counts_the_citations_there_are(self, session):
        _, embedder = _seed_vocabulary_gap(session)
        spy = _Spy()

        respond(
            session,
            embedder,
            NATURAL_QUERY,
            writer=_writer("Uno [1]. Dos [2]."),
            judge=FakeJudge(),
            observer=spy,
        )

        assert spy.data_of("verificando") == [
            {"done": 0, "total": 2},
            {"done": 2, "total": 2},
        ]

    def test_the_repealed_path_does_not_announce_what_it_did_not_do(self, session):
        _seed_law_with_repealed(session)
        session.commit()
        embedder = _DirectedEmbedder({"adolescente": 0.0})
        embed_corpus(session, embedder, Variant.ONLY, run_batch=2)
        spy = _Spy()

        answer = respond(
            session,
            embedder,
            "articulo 121 de la Ley 27337",
            writer=_writer("Lo que sea [1]."),
            judge=FakeJudge(),
            observer=spy,
        )

        assert answer.repeal is not None
        assert spy.milestones == []


def test_the_annex_article_says_it_belongs_to_the_annex():
    assert _civil_code_citation("ANX-4").reference == (
        "DECRETO LEGISLATIVO 295, art. 4 (del anexo)"
    )
