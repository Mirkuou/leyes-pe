import json
from datetime import date

from leyes_pe.api.events import (
    answer_event,
    articles_event,
    error_event,
    final_events,
    format_sse,
    no_answer_event,
    repealed_event,
    serialize_article,
    stage_event,
)
from leyes_pe.db.models import (
    Article,
    ArticleStatus,
    FactScope,
    Law,
    ValidityAction,
    ValidityFact,
)
from leyes_pe.engine.models import (
    Answer,
    Citation,
    EditorNote,
    FailedCitation,
    FailureReason,
    QueryMode,
    RepealingClause,
    RepealNotice,
    Verdict,
)

ARTICLE_KEYS = {
    "id",
    "number",
    "order",
    "text",
    "status",
    "hierarchy",
    "in_force_from",
    "law",
    "reference",
}
LAW_KEYS = {
    "kind",
    "number",
    "summary",
    "publication_date",
    "consolidation_date",
    "source_url",
}


def _article(
    number: str = "1969", text: str = "El que por dolo o culpa causa un daño a otro..."
) -> Article:
    law = Law(
        kind="DECRETO LEGISLATIVO",
        number="295",
        summary="CÓDIGO CIVIL",
        source_url="https://spij.example/295",
    )
    return Article(
        number=number,
        text=text,
        order=1,
        status=ArticleStatus.IN_FORCE,
        hierarchy={"libro": "LIBRO VII"},
        law=law,
    )


def _answer_with_text() -> Answer:
    article = _article()
    return Answer(
        text="Según el artículo 1969 [1]...",
        citations=[
            Citation(
                mark=1,
                article=article,
                verdict=Verdict.SUPPORTS,
                assertion="El que causa un daño está obligado a indemnizarlo",
            )
        ],
        retrieved_articles=[article],
        failed=[
            FailedCitation(
                mark=2,
                reason=FailureReason.NOT_SUPPORTED,
                assertion="El plazo de prescripción es de dos años",
                article=article,
            )
        ],
        mode=QueryMode.EXACT,
        expanded_terms=[],
        retries=0,
    )


class TestSerializeArticle:
    def test_carries_the_contract_fields(self):
        d = serialize_article(_article())
        assert d["number"] == "1969"
        assert d["text"].startswith("El que por dolo")
        assert d["status"] == "vigente"
        assert d["hierarchy"] == {"libro": "LIBRO VII"}
        assert d["law"]["kind"] == "DECRETO LEGISLATIVO"
        assert d["law"]["source_url"] == "https://spij.example/295"
        assert d["reference"] == "DECRETO LEGISLATIVO 295, art. 1969"

    def test_the_keys_are_exactly_those_of_the_contract(self):
        d = serialize_article(_article())
        assert set(d) == ARTICLE_KEYS
        assert set(d["law"]) == LAW_KEYS

    def test_neighbors_does_not_exist_in_v_1(self):
        payload = articles_event([_article()], QueryMode.EXACT)
        assert "neighbors" not in payload
        assert payload["mode"] == "exacta"

    def test_validity_date_serializes_as_iso_or_null(self):
        article = _article()
        article.in_force_from = date(2023, 1, 1)
        assert serialize_article(article)["in_force_from"] == "2023-01-01"
        article.in_force_from = None
        assert serialize_article(article)["in_force_from"] is None

    def test_the_hierarchy_travels_as_the_database_stores_it(self):
        article = _article()
        article.hierarchy = {}
        assert serialize_article(article)["hierarchy"] == {}
        article.hierarchy = None
        assert serialize_article(article)["hierarchy"] is None

    def test_the_promulgation_clause_is_not_published_raw(self):
        promulgating = _article(number="PROM-2")
        assert serialize_article(promulgating)["reference"] == (
            "DECRETO LEGISLATIVO 295, art. 2 (cláusula promulgatoria)"
        )
        citation = Citation(
            mark=1,
            article=promulgating,
            verdict=Verdict.SUPPORTS,
            assertion="El Código Civil entró en vigencia el 14 de noviembre de 1984",
        )
        assert serialize_article(promulgating)["reference"] == citation.reference


class TestTheThreeEndings:
    def test_answer_carries_text_citations_and_failed(self):
        name, payload = final_events(_answer_with_text())[-1]
        assert name == "answer"
        assert payload["text"].startswith("Según")
        assert payload["citations"][0]["mark"] == 1
        assert payload["citations"][0]["verdict"] == "sostiene"
        assert payload["failed"][0]["reason"] == "no_sostenida"

    def test_no_answer_is_not_an_error_and_the_articles_are_sent(self):
        answer = _answer_with_text()
        without_text = Answer(
            text=None,
            citations=[],
            retrieved_articles=answer.retrieved_articles,
            failed=answer.failed,
            mode=QueryMode.NATURAL,
            expanded_terms=["daño", "culpa"],
            retries=2,
        )
        name, payload = final_events(without_text)[-1]
        assert name == "no_answer"
        assert payload["reason"] == "citas_no_verificables"
        assert len(payload["articles"]) == 1
        assert payload["failed"][0]["reason"] == "no_sostenida"

    def test_without_articles_is_the_other_reason(self):
        empty = Answer(
            text=None,
            citations=[],
            retrieved_articles=[],
            failed=[],
            mode=QueryMode.NATURAL,
            expanded_terms=[],
            retries=0,
        )
        name, payload = final_events(empty)[-1]
        assert name == "no_answer"
        assert payload["reason"] == "sin_articulos"

    def test_repealed_carries_provenance_and_is_not_not_found(self):
        article = _article()
        article.status = ArticleStatus.REPEALED
        notice = RepealNotice(article=article, evidence=None)
        repealed = Answer(
            text=None,
            citations=[],
            retrieved_articles=[],
            failed=[],
            mode=QueryMode.EXACT,
            expanded_terms=[],
            retries=0,
            repeal=notice,
        )
        name, payload = final_events(repealed)[-1]
        assert name == "repealed"
        assert payload["provenance"] == "sin_constancia"
        assert payload["article"]["number"] == "1969"
        assert payload["article"]["status"] == "derogado"
        assert payload["repealed_by"] is None
        assert payload["note"] is None

    def test_repealed_by_editor_note_carries_the_four_fields(self):
        fact = ValidityFact(
            action=ValidityAction.REPEALED,
            scope=FactScope.FULL_ARTICLE,
            ambit="Artículo",
            source_law_kind="DECRETO LEGISLATIVO",
            source_law_number="1297",
            date_value=date(2016, 12, 30),
            note_text=(
                "(*) Artículo derogado por la Primera Disposición Complementaria "
                "Derogatoria del Decreto Legislativo N° 1297."
            ),
            note_offset=0,
        )
        payload = repealed_event(RepealNotice(article=_article(), evidence=EditorNote(fact=fact)))
        assert payload["provenance"] == "nota_del_editor"
        assert payload["repealed_by"] == "DECRETO LEGISLATIVO 1297"
        assert payload["date"] == "2016-12-30"
        assert payload["note"] == fact.note_text

    def test_repealed_by_clause_brings_no_note_but_does_bring_the_law(self):
        repealing = Article(
            number="30",
            text="Derógase el artículo 1969 del Código Civil.",
            order=30,
            status=ArticleStatus.IN_FORCE,
            law=Law(kind="LEY", number="26520", summary="Ley de la Defensoría del Pueblo"),
        )
        payload = repealed_event(
            RepealNotice(
                article=_article(),
                evidence=RepealingClause(article=repealing, date_value=None),
            )
        )
        assert payload["provenance"] == "clausula_derogatoria"
        assert payload["repealed_by"] == "LEY 26520"
        assert payload["note"] is None
        assert payload["date"] is None

    def test_the_failed_not_retrieved_travels_without_article(self):
        made_up = Answer(
            text="Según el artículo 9999 [1]...",
            citations=[],
            retrieved_articles=[_article()],
            failed=[
                FailedCitation(
                    mark=1,
                    reason=FailureReason.NOT_RETRIEVED,
                    assertion="El artículo 9999 regula la prescripción",
                    article=None,
                )
            ],
            mode=QueryMode.EXACT,
            expanded_terms=[],
            retries=0,
        )
        failed_row = final_events(made_up)[-1][1]["failed"][0]
        assert failed_row["article"] is None
        assert failed_row["reason"] == "no_recuperada"

    def test_the_keys_of_each_ending_are_those_of_the_contract(self):
        answer = _answer_with_text()
        assert set(answer_event(answer)) == {"text", "citations", "failed"}
        assert set(no_answer_event(answer)) == {"reason", "articles", "failed"}
        assert set(repealed_event(RepealNotice(article=_article(), evidence=None))) == {
            "article",
            "provenance",
            "repealed_by",
            "date",
            "note",
        }
        citation = answer_event(answer)["citations"][0]
        assert set(citation) == {"mark", "article", "verdict", "assertion"}
        failed_row = answer_event(answer)["failed"][0]
        assert set(failed_row) == {"mark", "reason", "assertion", "article"}

    def test_the_error_is_only_the_reason(self):
        assert error_event("El motor no pudo completar la consulta.") == {
            "reason": "El motor no pudo completar la consulta."
        }


class TestTheStage:
    def test_the_stage_alone_is_only_its_name(self):
        assert stage_event("clasificando") == {"stage": "clasificando"}
        assert stage_event("redactando") == {"stage": "redactando"}

    def test_the_milestone_data_travels_next_to_the_name(self):
        assert stage_event("verificando", done=0, total=4) == {
            "stage": "verificando",
            "done": 0,
            "total": 4,
        }
        assert stage_event("expandiendo", terms=["inasistencia"]) == {
            "stage": "expandiendo",
            "terms": ["inasistencia"],
        }
        assert stage_event(
            "expandiendo", terms=["orden sucesorio"], subquestions=["¿quién hereda?"]
        ) == {
            "stage": "expandiendo",
            "terms": ["orden sucesorio"],
            "subquestions": ["¿quién hereda?"],
        }
        assert stage_event("reformulando", question="¿y si son cuatro días?") == {
            "stage": "reformulando",
            "question": "¿y si son cuatro días?",
        }

    def test_the_event_name_does_not_go_inside(self):
        assert "evento" not in stage_event("verificando", done=1, total=1)


class TestSseFormat:
    def test_event_and_data_on_lines_and_double_break(self):
        raw = format_sse("stage", {"stage": "clasificando"})
        assert raw == 'event: stage\ndata: {"stage": "clasificando"}\n\n'

    def test_the_payload_does_not_duplicate_the_event_name(self):
        raw = format_sse("articles", articles_event([], QueryMode.EXACT))
        assert '"evento"' not in raw

    def test_a_text_with_paragraphs_does_not_break_the_frame(self):
        text = "Primer párrafo.\n\nSegundo, con la marca [1]."
        raw = format_sse("answer", {"text": text})
        assert raw.count("\n\n") == 1
        assert raw.endswith("\n\n")
        data_line = raw.split("\n")[1]
        assert json.loads(data_line.removeprefix("data: "))["text"] == text

    def test_the_accents_travel_unescaped(self):
        raw = format_sse("answer", {"text": "el daño causado"})
        assert "daño" in raw
