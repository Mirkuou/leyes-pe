import textwrap

import pytest

from eval.measure import Identity
from eval.measure_trial import (
    ARTICLES_IN_CONTEXT,
    DOMAINS,
    MINIMUM_KEY_ARTICLES,
    Coverage,
    Delivery,
    KeyArticle,
    TrialQuestion,
    decomposition_report,
    filter_by_id,
    k_declaration,
    load_trial,
    measure_coverage,
    verify_trial,
)
from leyes_pe.db.models import Article, ArticleStatus, Law
from leyes_pe.engine import pipeline


def _key(article: str, law_number: str = "1") -> KeyArticle:
    return KeyArticle(
        identity=Identity(law_kind="LEY", law_number=law_number, article=article),
        because="lo dice",
    )


def _question(identifier: int, *articles: str, domain: str = "sucesiones") -> TrialQuestion:
    return TrialQuestion(
        id=identifier,
        question=f"p{identifier}",
        domain=domain,
        key_articles=tuple(_key(a) for a in articles),
        note="",
    )


def _article(number: str, law: Law) -> Article:
    return Article(number=number, text="x" * 40, status=ArticleStatus.IN_FORCE, law=law)


def _write(tmp_path, body: str):
    route = tmp_path / "trial.toml"
    route.write_text(textwrap.dedent(body), encoding="utf-8")
    return route


def _entry(identifier: int, domain: str, article: str = "1") -> str:
    keys = ", ".join(
        f'{{ norma_tipo = "LEY", norma_numero = "1", articulo = "{article}{i}", porque = "x" }}'
        for i in range(MINIMUM_KEY_ARTICLES)
    )
    return f"""
        [[pregunta]]
        id = {identifier}
        pregunta = "p{identifier}"
        dominio = "{domain}"
        articulos_clave = [{keys}]
        nota = "n"
        """


def _whole_set(**changes: str) -> str:
    parts = []
    for number, domain in enumerate(DOMAINS, start=1):
        parts.append(changes.get(domain) or _entry(number, domain, article=str(number)))
    return "".join(parts)


def test_the_real_trial_set_loads_with_its_six_questions():
    question_set = load_trial()

    assert len(question_set) == 6
    assert [p.id for p in question_set] == [1, 2, 3, 4, 5, 6]
    assert {p.domain for p in question_set} == set(DOMAINS)


def test_the_first_question_of_the_set_is_the_successions_one_that_ordered_the_train():
    first_row = load_trial()[0]

    assert first_row.domain == "sucesiones"
    assert "transmisión sucesoria" in first_row.question
    annotated_ones = {c.identity.article for c in first_row.key_articles}
    assert annotated_ones == {"660", "815", "816", "667", "681", "725"}


def test_each_question_of_the_real_set_annotates_between_four_and_eight_key_articles():
    for question in load_trial():
        assert MINIMUM_KEY_ARTICLES <= len(question.key_articles) <= 8, (
            f"pregunta {question.id} anota {len(question.key_articles)}"
        )


def test_each_key_article_of_the_real_set_says_why_it_is_annotated():
    for question in load_trial():
        for key in question.key_articles:
            assert len(key.because) >= 40, f"pregunta {question.id}: {key.identity}"


def test_a_file_without_any_question_does_not_load(tmp_path):
    with pytest.raises(ValueError, match="ninguna entrada"):
        load_trial(_write(tmp_path, "# vacío\n"))


def test_a_repeated_id_does_not_load(tmp_path):
    body = _whole_set(sucesiones=_entry(2, "sucesiones"))

    with pytest.raises(ValueError, match="id duplicado en el juego: 2"):
        load_trial(_write(tmp_path, body))


def test_an_unknown_domain_does_not_load_and_the_message_names_the_entry(tmp_path):
    body = _whole_set(sucesiones=_entry(1, "cocina"))

    with pytest.raises(ValueError, match="pregunta 1: dominio desconocido 'cocina'"):
        load_trial(_write(tmp_path, body))


def test_a_question_without_key_articles_does_not_load(tmp_path):
    body = _whole_set(
        sucesiones="""
        [[pregunta]]
        id = 1
        pregunta = "p1"
        dominio = "sucesiones"
        articulos_clave = []
        nota = "n"
        """
    )

    with pytest.raises(ValueError, match="pregunta 1: sin artículos clave"):
        load_trial(_write(tmp_path, body))


def test_fewer_key_articles_than_the_minimum_does_not_load(tmp_path):
    body = _whole_set(
        sucesiones="""
        [[pregunta]]
        id = 1
        pregunta = "p1"
        dominio = "sucesiones"
        articulos_clave = [
          { norma_tipo = "LEY", norma_numero = "1", articulo = "1", porque = "x" },
        ]
        nota = "n"
        """
    )

    with pytest.raises(ValueError, match="pregunta 1: 1 artículos clave"):
        load_trial(_write(tmp_path, body))


def test_the_same_key_article_twice_in_a_question_does_not_load(tmp_path):
    body = _whole_set(
        sucesiones="""
        [[pregunta]]
        id = 1
        pregunta = "p1"
        dominio = "sucesiones"
        articulos_clave = [
          { norma_tipo = "LEY", norma_numero = "1", articulo = "7", porque = "x" },
          { norma_tipo = "LEY", norma_numero = "1", articulo = "8", porque = "x" },
          { norma_tipo = "LEY", norma_numero = "1", articulo = "9", porque = "x" },
          { norma_tipo = "LEY", norma_numero = "1", articulo = "7", porque = "x" },
        ]
        nota = "n"
        """
    )

    with pytest.raises(ValueError, match="pregunta 1: LEY 1 art. 7 anotado dos veces"):
        load_trial(_write(tmp_path, body))


def test_a_set_leaving_a_domain_uncovered_does_not_load(tmp_path):
    body = "".join(
        _entry(number, domain, article=str(number))
        for number, domain in enumerate(DOMAINS[:-1], start=1)
    )

    with pytest.raises(ValueError, match=r"no cubre los dominios \['societario'\]"):
        load_trial(_write(tmp_path, body))


def test_only_lets_the_requested_question_run():
    question_set = [_question(1, "1"), _question(2, "2"), _question(3, "3")]

    assert [p.id for p in filter_by_id(question_set, 2)] == [2]


def test_an_id_not_in_the_set_does_not_measure_zero_questions():
    question_set = [_question(1, "1"), _question(2, "2")]

    with pytest.raises(ValueError, match="7"):
        filter_by_id(question_set, 7)

    with pytest.raises(ValueError, match=r"\[1, 2\]"):
        filter_by_id(question_set, 7)


def _seed(session, number: str, *articles: str) -> Law:
    law = Law(kind="LEY", number=number, summary="sembrada")
    for article in articles:
        _article(article, law)
    session.add(law)
    session.flush()
    return law


def test_verify_trial_stays_silent_when_all_the_keys_exist(session):
    _seed(session, "1", "10", "11")

    verify_trial(session, [_question(1, "10", "11")])


def test_verify_trial_refuses_to_measure_and_names_the_missing_entry(session):
    _seed(session, "1", "10")

    with pytest.raises(ValueError) as failure:
        verify_trial(session, [_question(3, "10", "99")])

    assert "pregunta 3" in str(failure.value)
    assert "LEY 1 art. 99" in str(failure.value)
    assert "art. 10" not in str(failure.value)


def test_verify_trial_does_not_accept_the_same_number_of_another_law(session):
    _seed(session, "2", "10")

    with pytest.raises(ValueError, match="LEY 1 art. 10"):
        verify_trial(session, [_question(1, "10")])


def _coverage(question: TrialQuestion, *retrieved: Identity) -> Coverage:
    return Coverage(question=question, retrieved=tuple(retrieved))


def test_coverage_counts_the_keys_that_arrived_and_names_the_missing():
    question = _question(1, "10", "11", "12", "13")
    coverage = _coverage(
        question,
        Identity("LEY", "1", "11"),
        Identity("LEY", "9", "99"),
        Identity("LEY", "1", "13"),
    )

    assert coverage.covered == 2
    assert coverage.total == 4
    assert coverage.fraction == pytest.approx(0.5)
    assert not coverage.complete
    assert [str(i) for i in coverage.missing] == ["LEY 1 art. 10", "LEY 1 art. 12"]


def test_an_article_with_the_same_number_of_another_law_is_not_a_key():
    question = _question(1, "10", "11", "12", "13")
    coverage = _coverage(
        question,
        Identity("LEY", "2", "10"),
        Identity("DECRETO LEGISLATIVO", "1", "11"),
        Identity("LEY", "1", "120"),
    )

    assert coverage.covered == 0
    assert coverage.fraction == 0.0


def test_a_question_with_all_its_keys_is_complete():
    question = _question(1, "10", "11")
    coverage = _coverage(question, Identity("LEY", "1", "11"), Identity("LEY", "1", "10"))

    assert coverage.complete
    assert coverage.missing == ()
    assert coverage.fraction == 1.0


def test_the_global_adds_the_keys_and_does_not_average_the_fractions():
    easy = TrialQuestion(
        id=1,
        question="p1",
        domain="sucesiones",
        key_articles=(_key("10"),),
        note="",
    )
    hard = _question(2, "20", "21", "22", "23", domain="laboral")

    measurement = measure_coverage(
        lambda query, _k: {
            "p1": [Identity("LEY", "1", "10")],
            "p2": [Identity("LEY", "1", "20")],
        }[query],
        [easy, hard],
        k=10,
    )

    assert measurement.covered_keys == 2
    assert measurement.total_keys == 5
    assert measurement.fraction == pytest.approx(0.4)
    assert measurement.complete_rows == 1


def test_measure_coverage_trims_to_k_what_the_searcher_returned_in_excess():
    question = _question(1, "10", "11", "12", "13")
    returned = [Identity("LEY", "1", str(n)) for n in (99, 98, 10, 11)]

    measurement = measure_coverage(lambda _query, _k: returned, [question], k=2)

    assert measurement.covered_keys == 0
    assert measurement.coverages[0].retrieved == tuple(returned[:2])


def test_the_report_names_the_missing_keys():
    question = _question(1, "10", "11", "12", "13")

    report = measure_coverage(
        lambda _query, _k: [Identity("LEY", "1", "11")], [question], k=10
    ).report()

    assert "LEY 1 art. 10" in report
    assert "1/4" in report


def test_the_report_declares_that_this_path_does_not_expand_the_query():
    report = measure_coverage(lambda _c, _k: [], [_question(1, "10")], k=10).report()

    assert "sin expandir" in report
    assert "E3" in report or "expansión" in report


def test_the_context_cap_is_read_from_the_engine_and_not_copied():
    assert ARTICLES_IN_CONTEXT is pipeline.ARTICLES_IN_CONTEXT
    assert "engine.pipeline.ARTICLES_IN_CONTEXT" in k_declaration()
    assert str(pipeline.ARTICLES_IN_CONTEXT) in k_declaration()


def _delivery(identifier: int, subquestions: tuple[str, ...]) -> Delivery:
    return Delivery(
        question_id=identifier,
        domain="sucesiones",
        has_answer=True,
        mode="natural",
        retries=0,
        terms=(),
        verified_citations=0,
        failed=(),
        total_keys=6,
        retrieved_keys=0,
        cited_keys=0,
        input_tokens=0,
        output_tokens=0,
        dollars=0.0,
        without_rate=0,
        text=None,
        subquestions=subquestions,
    )


def test_the_decomposition_report_shows_the_parts_and_both_caps():
    report = decomposition_report(
        [
            _delivery(1, ("¿cuándo se transmite la herencia?", "¿quién hereda?")),
            _delivery(2, ()),
        ]
    )

    assert "¿cuándo se transmite la herencia?" in report
    assert "1 de 2" in report
    assert "(sin partir)" in report
    assert str(pipeline.ARTICLES_IN_CONTEXT_WITH_SUBQUESTIONS) in report
    assert str(pipeline.ARTICLES_IN_CONTEXT) in report


def test_without_any_decomposition_the_report_says_so_instead_of_staying_silent():
    report = decomposition_report([_delivery(1, ()), _delivery(2, ())])

    assert "no partió ninguna" in report
    assert "2" in report
