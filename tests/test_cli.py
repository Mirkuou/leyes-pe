import inspect
import unicodedata
from dataclasses import fields
from datetime import date
from pathlib import Path

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy import text as sql_text
from sqlalchemy.exc import DataError
from typer.testing import CliRunner

from leyes_pe.cli import (
    DEFAULT_CRITERION,
    MAXIMUM_CAPTION_LENGTH,
    NAME_KEYS,
    DiscardsByNumber,
    KeptCitations,
    LawVocabulary,
    _best_by_number,
    _check_declared_consequence,
    _group_article_body,
    _group_by_identity,
    _section_names,
    _synchronize_article_body,
    app,
)
from leyes_pe.db.models import (
    TEXT_SURFACES,
    Article,
    ArticleStatus,
    CitedProvision,
    DiscardByClash,
    DiscardCategory,
    FactScope,
    Law,
    Relation,
    RelationKind,
    TextStatus,
    ValidityAction,
    ValidityFact,
)
from leyes_pe.ingestion.antecedents import (
    Antecedent,
    AntecedentNotApplicable,
    Host,
    Reproductions,
)
from leyes_pe.ingestion.article_body import PATTERN_ARTICLE, ParsedArticle, parse_article_body
from leyes_pe.ingestion.client import Download, DownloadResult, IngestionClient
from leyes_pe.ingestion.compendium import ParsedLaw, split_laws
from leyes_pe.ingestion.cover import identify_declared_laws

runner = CliRunner()

COMPENDIUM_FIXTURE = Path(__file__).parent / "fixtures" / "compendium_boundary.txt"


class _FakeClient:
    def __init__(self, content: bytes | None = None):
        self.content = content

    def __enter__(self):
        return self

    def __exit__(self, *_exception):
        return False

    def fetch_with_trace(self, url: str, force: bool = False) -> Download:
        if self.content is None:
            raise FileNotFoundError(url)
        return Download(self.content, DownloadResult.NEW)


class _ClientByDocument:
    def __init__(self, texts: dict[int, str]):
        self.texts = texts
        self.asked_for: list[int] = []

    def __enter__(self):
        return self

    def __exit__(self, *_exception):
        return False

    def fetch_with_trace(self, url: str, force: bool = False) -> Download:
        external_id = int(url.rsplit("=", 1)[-1])
        self.asked_for.append(external_id)
        if external_id not in self.texts:
            raise FileNotFoundError(url)
        return Download(self.texts[external_id].encode("utf-8"), DownloadResult.NEW)


def _law_document(number: str, mark: str, body: str) -> str:
    return (
        f"ACTUALIZADA {mark}\n"
        "\n"
        f"LEY Nº {number}\n"
        "EL PRESIDENTE DE LA REPÚBLICA\n"
        "POR CUANTO:\n"
        "\n"
        f"Artículo 1.- {body}\n"
        "\n"
        "Artículo 2.- Ámbito de aplicación de la ley.\n"
        "\n"
        "POR TANTO:\n"
        "Mando se publique y cumpla.\n"
    )


def _law_29245_document(mark: str, body: str) -> str:
    return _law_document("29245", mark, body)


OLD_DOC = 7
RECENT_DOC = 8


@pytest.mark.parametrize(
    "order",
    [(OLD_DOC, RECENT_DOC), (RECENT_DOC, OLD_DOC)],
    ids=["viejo_primero", "reciente_primero"],
)
def test_ingest_keeps_the_most_recent_consolidated_text(session, monkeypatch, order):
    texts = {
        OLD_DOC: _law_29245_document("14/03/2019", "Redaccion consolidada en 2019."),
        RECENT_DOC: _law_29245_document("02/06/2024", "Redaccion consolidada en 2024."),
    }
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)
    monkeypatch.setattr("leyes_pe.cli._client", lambda: _ClientByDocument(texts))
    monkeypatch.setattr("leyes_pe.cli.extract_text", lambda content: content.decode("utf-8"))

    for external_id in order:
        result = runner.invoke(
            app, ["ingerir", "--desde", str(external_id), "--hasta", str(external_id)]
        )
        assert result.exit_code == 0, result.stdout

    laws = session.scalars(select(Law).where(Law.kind == "LEY", Law.number == "29245")).all()
    assert len(laws) == 1, "la identidad es única: no puede haber dos filas de la misma ley"
    law = laws[0]

    article = next(a for a in law.articles if a.number == "1")
    assert "2024" in article.text, "en el corpus tiene que quedar el texto más reciente"
    assert law.consolidation_date == date(2024, 6, 2)
    assert law.external_document_id == RECENT_DOC

    kept = 1 if order[-1] == OLD_DOC else 0
    assert f"un texto más reciente: {kept}" in result.stdout


TEST_PROVENANCE_DATA = {
    "documento": 120000,
    "grupo": 0,
    "mecanismo": "reparto_por_identidad",
}


def test_synchronizing_articles_counts_those_discarded_by_repeated_number(session):
    law = Law(kind="LEY", number="26887", summary="Ley General de Sociedades")
    session.add(law)
    session.flush()

    parsed_articles = [
        ParsedArticle(number="1", text="Primera aparicion.", order=0),
        ParsedArticle(number="2", text="Otro articulo.", order=1),
        ParsedArticle(number="1", text="Segunda aparicion, del anexo.", order=2),
        ParsedArticle(number="1", text="Tercera aparicion.", order=3),
    ]

    result = _synchronize_article_body(law, parsed_articles, provenance=TEST_PROVENANCE_DATA)

    assert result.new == 2
    assert result.updated_ones == 0
    assert result.removed_ones == 0
    assert result.discards.total == 2, "las dos apariciones extra de '1' deben contarse"
    assert law.articles[0].text == "Segunda aparicion, del anexo."


INDEX = "Registro Nacional de Regentes Forestales y de Fauna Silvestre"
REAL_ARTICLE = (
    "Registro Nacional de Regentes Forestales y de Fauna Silvestre "
    "El SERFOR conduce el Registro Nacional de Regentes Forestales y de Fauna "
    "Silvestre, en el que se inscriben los profesionales que cumplen los "
    "requisitos establecidos en el presente Reglamento."
)


def test_synchronizing_articles_keeps_the_real_text_and_not_the_index_entry(session):
    law = Law(kind="DECRETO SUPREMO", number="018-2015-MINAGRI", summary="Gestión forestal")
    session.add(law)
    session.flush()

    parsed_articles = [
        ParsedArticle(number="50", text=INDEX, order=4),
        ParsedArticle(number="51", text="Obligaciones del regente", order=5),
        ParsedArticle(number="50", text=REAL_ARTICLE, order=221),
    ]

    result = _synchronize_article_body(law, parsed_articles, provenance=TEST_PROVENANCE_DATA)

    assert result.discards.total == 1, "la aparición perdedora se sigue contando"
    by_number = {a.number: a for a in law.articles}
    assert by_number["50"].text == REAL_ARTICLE
    assert by_number["50"].order == 221


def test_synchronizing_articles_prefers_the_clause_to_the_text_it_inserts(session):
    law = Law(kind="DECRETO LEGISLATIVO", number="1490", summary="Telesalud")
    session.add(law)
    session.flush()

    clause = (
        "Modificación del artículo 3 de la Ley Nº 30421, Ley Marco de Telesalud. "
        "Modifíquese el artículo 3 de la Ley Nº 30421, Ley Marco de Telesalud, el mismo "
        "que queda redactado conforme al texto siguiente:"
    )
    inserted_text = (
        "Definiciones Para los efectos de la presente Ley se entiende por: "
        "a. Telesalud. Servicio de salud a distancia prestado por personal de la salud "
        "competente, a través de las Tecnologías de la Información y de la Comunicación, "
        "para lograr que estos servicios sean accesibles y oportunos a la población. "
        "b. Telemedicina. Provision de servicios de salud a distancia en los componentes "
        "de promoción, prevención, recuperación y rehabilitación."
    )
    assert len(inserted_text) > len(clause), "el texto insertado es el más largo"

    result = _synchronize_article_body(
        law,
        [
            ParsedArticle(number="3", text=clause, order=2),
            ParsedArticle(number="3", text=inserted_text, order=3),
        ],
        provenance=TEST_PROVENANCE_DATA,
    )

    assert result.discards.total == 1
    assert law.articles[0].text == clause


def test_synchronizing_articles_breaks_ties_only_among_the_newly_parsed(session):
    law = Law(kind="DECRETO SUPREMO", number="018-2015-MINAGRI", summary="Gestión forestal")
    law.articles.append(Article(number="50", text=REAL_ARTICLE, order=221))
    session.add(law)
    session.flush()
    previous_id = law.articles[0].id

    result = _synchronize_article_body(
        law,
        [ParsedArticle(number="50", text="Texto nuevo, mas corto.", order=3)],
        provenance=TEST_PROVENANCE_DATA,
    )

    assert (result.new, result.updated_ones, result.removed_ones) == (0, 1, 0)
    assert result.discards == DiscardsByNumber()
    assert law.articles[0].id == previous_id, "el id se conserva o mueren sus relaciones"
    assert law.articles[0].text == "Texto nuevo, mas corto."


BYLAWS_7 = (
    "La inscripcion e incorporacion oficial de los miembros de la Orden se efectuara "
    "de acuerdo a las formalidades que establezca el Reglamento."
)
ETHICS_7 = (
    "Son actos contrarios a la etica profesional:\n"
    "a) Revelar asuntos de caracter reservado del medio en que labora;\n"
    "b) Aceptar dadivas o prebendas por silenciar o desvirtuar una informacion;\n"
    "c) Emitir juicios sobre hechos que no ha comprobado personalmente."
)


def test_the_discard_of_an_index_entry_is_not_counted_as_a_loss(session):
    law = Law(kind="DECRETO SUPREMO", number="018-2015-MINAGRI", summary="Gestión forestal")
    session.add(law)
    session.flush()

    result = _synchronize_article_body(
        law,
        [
            ParsedArticle(number="50", text=INDEX, order=4),
            ParsedArticle(number="51", text="Obligaciones del regente", order=5),
            ParsedArticle(number="50", text=REAL_ARTICLE, order=221),
        ],
        provenance=TEST_PROVENANCE_DATA,
    )

    assert law.articles[0].text == REAL_ARTICLE
    assert result.discards == DiscardsByNumber(index=1)
    assert result.discards.total == 1
    assert result.discards.loss_or_doubt == 0


def test_text_that_disappears_from_the_corpus_is_counted_as_a_loss(session):
    law = Law(kind="DECRETO SUPREMO", number="012-2020-TR", summary="Reglamento")
    session.add(law)
    session.flush()

    publication = (
        "Publicacion Disponer la publicacion del presente Decreto Supremo en el portal "
        "institucional del Ministerio, el mismo dia de su publicacion oficial."
    )
    definitions = (
        "Definiciones A efectos de la aplicacion del presente Reglamento se consideran las "
        "siguientes definiciones: a) Empleador: toda persona natural o juridica que emplea a "
        "uno o mas trabajadores; b) Trabajador: toda persona que presta servicios bajo "
        "subordinacion; c) Autoridad: la direccion regional competente."
    )

    result = _synchronize_article_body(
        law,
        [
            ParsedArticle(number="2", text=publication, order=1),
            ParsedArticle(number="2", text=definitions, order=8),
        ],
        provenance=TEST_PROVENANCE_DATA,
    )

    assert law.articles[0].text == definitions
    assert result.discards == DiscardsByNumber(lost=1), "el texto de 'Publicacion' ya no está"
    assert result.discards.loss_or_doubt == 1


def test_an_ambiguous_discard_does_not_enter_the_index_bucket(session):
    law = Law(kind="DECRETO SUPREMO", number="006-82-COMS", summary="Colegio de Periodistas")
    session.add(law)
    session.flush()

    run = [
        ParsedArticle(number="5", text="Son fines de la Orden los siguientes.", order=0),
        ParsedArticle(number="6", text="La Orden tiene ambito nacional.", order=1),
        ParsedArticle(number="7", text=BYLAWS_7, order=2),
        ParsedArticle(number="8", text="Cumplido el requisito se otorga la credencial.", order=3),
        ParsedArticle(number="9", text="La insignia se usa como emblema.", order=4),
    ]
    parsed_articles = [*run, ParsedArticle(number="7", text=ETHICS_7, order=5)]

    result = _synchronize_article_body(law, parsed_articles, provenance=TEST_PROVENANCE_DATA)

    by_number = {a.number: a.text for a in law.articles}
    assert by_number["7"] == ETHICS_7, "gana el más largo, y el del Estatuto desaparece"
    assert result.discards.index == 0, "un descarte sin comprobar NO puede contarse como inofensivo"
    assert result.discards == DiscardsByNumber(unclassified=1)
    assert result.discards.loss_or_doubt == 1


def test_the_three_discard_counters_add_up_to_the_total(session):
    law = Law(kind="DECRETO SUPREMO", number="006-82-COMS", summary="Colegio de Periodistas")
    session.add(law)
    session.flush()

    real = (
        "Publicacion Disponer la publicacion del presente Decreto Supremo en el portal "
        "institucional del Ministerio, el mismo dia de su publicacion oficial en El Peruano."
    )
    result = _synchronize_article_body(
        law,
        [
            ParsedArticle(number="5", text="Son fines de la Orden los siguientes.", order=0),
            ParsedArticle(number="6", text="La Orden tiene ambito nacional.", order=1),
            ParsedArticle(number="7", text=BYLAWS_7, order=2),
            ParsedArticle(
                number="8", text="Cumplido el requisito se otorga la credencial.", order=3
            ),
            ParsedArticle(number="9", text="La insignia se usa como emblema.", order=4),
            ParsedArticle(number="7", text=ETHICS_7, order=5),
            ParsedArticle(number="50", text=INDEX, order=6),
            ParsedArticle(number="50", text=REAL_ARTICLE, order=7),
            ParsedArticle(number="51", text=real, order=8),
            ParsedArticle(number="51", text=f"{real} Y un parrafo mas que lo alarga.", order=9),
        ],
        provenance=TEST_PROVENANCE_DATA,
    )

    discards = result.discards
    assert (discards.index, discards.lost, discards.unclassified) == (2, 0, 1)
    assert discards.total == 3
    assert discards.total == discards.index + discards.lost + discards.unclassified
    running_total = DiscardsByNumber() + discards + DiscardsByNumber(lost=4)
    assert running_total == DiscardsByNumber(index=2, lost=4, unclassified=1)
    assert running_total.total == 7


class TestBestByNumberWithCited:
    def _parsed(self, number, text, order, cited=False):
        return ParsedArticle(number=number, text=text, order=order, cited=cited)

    def test_category_a_own_wins_even_if_shorter(self):
        own = self._parsed("45", "Reeducación de las personas agresoras. Texto corto.", 0)
        citation = self._parsed(
            "45",
            "Presupuestos para fundamentar y determinar la pena. " * 20
            + "según el artículo 45 del Código Penal",
            1,
            cited=True,
        )

        chosen_ones, citations, losers = _best_by_number([own, citation])

        assert [a.text for a in chosen_ones] == [own.text]
        assert citations == [citation]
        assert losers == []

    def test_category_b_2_both_citations_free_the_number(self):
        citation_a = self._parsed("1", "texto citado a", 0, cited=True)
        citation_b = self._parsed("1", "texto citado b", 1, cited=True)

        chosen_ones, citations, losers = _best_by_number([citation_a, citation_b])

        assert chosen_ones == []
        assert citations == [citation_a, citation_b]
        assert losers == []

    def test_citation_without_clash_is_set_aside_too(self):
        citation = self._parsed("846", "El testador puede establecer...", 0, cited=True)

        chosen_ones, citations, losers = _best_by_number([citation])

        assert chosen_ones == []
        assert citations == [citation]
        assert losers == []

    def test_two_own_articles_follow_the_usual_tie_break(self):
        short = self._parsed("1", "corto", 0)
        long = self._parsed("1", "un texto claramente más largo que el otro", 1)

        chosen_ones, citations, losers = _best_by_number([short, long])

        assert [a.text for a in chosen_ones] == [long.text]
        assert citations == []
        assert losers == [(DiscardCategory.LOST, short)]

    def test_group_article_body_keeps_the_cited_mark(self):
        text = (
            "Artículo 1.- Objeto\nLa presente ley regula el procedimiento.\n"
            "DISPOSICIONES COMPLEMENTARIAS MODIFICATORIAS\n"
            "PRIMERA.- Modifícase el artículo 42 de la Ley Nº 26636, en los "
            "siguientes términos:\n"
            "“Artículo 42.- Competencia de las salas laborales\n"
            "Las salas laborales conocen de las pretensiones en materia de...”\n"
        )
        group = [ParsedLaw(kind="LEY", number="31000", text=text, beginning=0)]

        parsed_articles = _group_article_body(group)

        assert [a.number for a in parsed_articles] == ["1", "DCM-Primera", "42"]
        citation = next(a for a in parsed_articles if a.number == "42")
        assert citation.cited is True
        assert citation.origin == ("LEY", "26636")
        assert [a.cited for a in parsed_articles if a is not citation] == [False, False]


def test_a_citation_does_not_reach_article_nor_unbalance_any_count(session):
    law = Law(kind="LEY", number="27809", summary="Ley del sistema concursal")
    session.add(law)
    session.flush()

    own = ParsedArticle(
        number="1",
        text="Objeto de la ley. La presente ley regula el procedimiento concursal.",
        order=0,
        caption="Objeto de la ley",
    )
    citation = ParsedArticle(
        number="846",
        text="El testador puede establecer la indivision de cualquier empresa.",
        order=1,
        cited=True,
        caption="Indivision de la empresa",
        hierarchy={"disposiciones": "DISPOSICIONES COMPLEMENTARIAS MODIFICATORIAS"},
    )

    result = _synchronize_article_body(
        law,
        [own, citation],
        provenance=TEST_PROVENANCE_DATA,
    )

    assert [a.number for a in law.articles] == ["1"]
    assert result.discards == DiscardsByNumber()
    assert result.vocabulary.articles == 1
    assert result.vocabulary.skipped_by_duplicate == 0
    assert result.orphan_captions == []


def test_the_citation_in_front_does_not_shift_the_index_run_positions(session):
    law = Law(kind="LEY", number="30714", summary="Ley disciplinaria policial")
    session.add(law)
    session.flush()

    citation = ParsedArticle(
        number="846",
        text=(
            "El testador puede establecer la indivision de cualquier empresa hasta por un "
            "plazo de cuatro anios, sin perjuicio de que los herederos se distribuyan "
            "normalmente las utilidades que la empresa produzca."
        ),
        order=0,
        cited=True,
        hierarchy={"disposiciones": "DISPOSICIONES COMPLEMENTARIAS MODIFICATORIAS"},
    )
    run_batch = [
        ParsedArticle(number="5", text="Sanciones aplicables.", order=1),
        ParsedArticle(number="6", text="Del regimen disciplinario.", order=2),
        ParsedArticle(number="7", text="De la potestad disciplinaria.", order=3),
        ParsedArticle(number="8", text="De los organos disciplinarios.", order=4),
        ParsedArticle(number="9", text="Del procedimiento sancionador.", order=5),
    ]
    real = ParsedArticle(
        number="5",
        text=(
            "Las sanciones aplicables al personal de la Policia Nacional del Peru son la "
            "amonestacion escrita, el rigor, la sancion de disponibilidad y el pase a la "
            "situacion de retiro, segun la gravedad de la infraccion cometida."
        ),
        order=6,
    )

    result = _synchronize_article_body(
        law, [citation, *run_batch, real], provenance=TEST_PROVENANCE_DATA
    )

    assert {a.number for a in law.articles} == {"5", "6", "7", "8", "9"}
    assert next(a for a in law.articles if a.number == "5").text == real.text
    assert result.discards == DiscardsByNumber(unclassified=1)


class TestSynchronizeCitations:
    def test_the_citation_goes_to_its_table_and_not_to_article(self, session):
        law = Law(kind="LEY", number="99101", summary="x")
        session.add(law)
        session.flush()

        parsed_articles = [
            ParsedArticle(number="1", text="Objeto. La presente ley...", order=0),
            ParsedArticle(
                number="42",
                text="Competencia de las salas (...) laborales",
                order=1,
                cited=True,
                origin=("LEY", "26636"),
                reliable_origin=True,
                caption="Competencia de las salas laborales",
                hierarchy={"disposiciones": "DISPOSICIONES MODIFICATORIAS"},
            ),
        ]

        _synchronize_article_body(law, parsed_articles, provenance=TEST_PROVENANCE_DATA)
        session.flush()

        assert {a.number for a in law.articles} == {"1"}
        citations = session.query(CitedProvision).filter_by(law_id=law.id).all()
        assert len(citations) == 1
        citation = citations[0]
        assert citation.cited_number == "42"
        assert citation.text == "Competencia de las salas (...) laborales"
        assert citation.caption == "Competencia de las salas laborales"
        assert citation.hierarchy == {"disposiciones": "DISPOSICIONES MODIFICATORIAS"}
        assert citation.order == 1
        assert citation.partial is True
        assert citation.origin_kind == "LEY"
        assert citation.origin_number == "26636"
        assert citation.origin_law_id is None

    def test_origin_in_catalog_uses_the_fk(self, session):
        origin = Law(kind="LEY", number="26636", summary="procesal del trabajo")
        law = Law(kind="LEY", number="99102", summary="x")
        session.add_all([origin, law])
        session.flush()

        _synchronize_article_body(
            law,
            [
                ParsedArticle(
                    number="42",
                    text="t",
                    order=0,
                    cited=True,
                    origin=("LEY", "26636"),
                    reliable_origin=True,
                )
            ],
            provenance=TEST_PROVENANCE_DATA,
        )
        session.flush()

        citation = session.query(CitedProvision).filter_by(law_id=law.id).one()
        assert citation.origin_law_id == origin.id
        assert citation.origin_kind is None
        assert citation.origin_number is None
        assert citation.hierarchy is None
        assert citation.partial is False

    def test_backup_origin_is_not_written(self, session):
        law = Law(kind="LEY", number="99104", summary="seguridad y salud")
        session.add(law)
        session.flush()

        _synchronize_article_body(
            law,
            [
                ParsedArticle(
                    number="168-A",
                    text=(
                        "El que, deliberadamente, infringiendo las normas de "
                        "seguridad y salud en el trabajo... (*) Disposición "
                        "modificada por el artículo 2 de la Ley N° 30222."
                    ),
                    order=0,
                    cited=True,
                    origin=("LEY", "30222"),
                    reliable_origin=False,
                )
            ],
            provenance=TEST_PROVENANCE_DATA,
        )
        session.flush()

        citation = session.query(CitedProvision).filter_by(law_id=law.id).one()
        assert citation.cited_number == "168-A"
        assert citation.origin_law_id is None
        assert citation.origin_kind is None
        assert citation.origin_number is None

    def test_the_backup_does_not_use_the_fk_even_with_the_law_at_hand(self, session):
        incorporating = Law(kind="LEY", number="30222", summary="incorporante")
        law = Law(kind="LEY", number="99105", summary="seguridad y salud")
        session.add_all([incorporating, law])
        session.flush()

        _synchronize_article_body(
            law,
            [
                ParsedArticle(
                    number="168-A",
                    text="t",
                    order=0,
                    cited=True,
                    origin=("LEY", "30222"),
                    reliable_origin=False,
                )
            ],
            provenance=TEST_PROVENANCE_DATA,
        )
        session.flush()

        citation = session.query(CitedProvision).filter_by(law_id=law.id).one()
        assert citation.origin_law_id is None
        assert citation.origin_kind is None

    def test_reingesting_does_not_duplicate_citations(self, session):
        law = Law(kind="LEY", number="99103", summary="x")
        session.add(law)
        session.flush()

        parsed_articles = [ParsedArticle(number="5", text="t", order=0, cited=True)]

        _synchronize_article_body(law, parsed_articles, provenance=TEST_PROVENANCE_DATA)
        session.flush()
        _synchronize_article_body(law, parsed_articles, provenance=TEST_PROVENANCE_DATA)
        session.flush()

        assert session.query(CitedProvision).filter_by(law_id=law.id).count() == 1

    def test_the_newly_created_law_writes_its_citations_too(self, session):
        law = Law(kind="LEY", number="99106", summary="recién nacida")
        session.add(law)

        _synchronize_article_body(
            law,
            [ParsedArticle(number="7", text="t", order=0, cited=True)],
            provenance=TEST_PROVENANCE_DATA,
        )
        session.flush()

        assert session.query(CitedProvision).filter_by(law_id=law.id).count() == 1

    def test_the_citation_count_separates_the_three_provenances(self, session):
        origin = Law(kind="LEY", number="26636", summary="procesal del trabajo")
        law = Law(kind="LEY", number="99107", summary="x")
        session.add_all([origin, law])
        session.flush()

        result = _synchronize_article_body(
            law,
            [
                ParsedArticle(
                    number="42",
                    text="a",
                    order=0,
                    cited=True,
                    origin=("LEY", "26636"),
                    reliable_origin=True,
                ),
                ParsedArticle(
                    number="45",
                    text="b",
                    order=1,
                    cited=True,
                    origin=("LEY", "99999"),
                    reliable_origin=True,
                ),
                ParsedArticle(
                    number="168-A",
                    text="c",
                    order=2,
                    cited=True,
                    origin=("LEY", "30222"),
                    reliable_origin=False,
                ),
                ParsedArticle(number="846", text="d", order=3, cited=True),
            ],
            provenance=TEST_PROVENANCE_DATA,
        )
        session.flush()

        assert result.citations == KeptCitations(
            with_origin=2, in_catalog=1, from_the_backup=1, without_resolvable_identity=1
        )
        assert result.citations.total == 4


class TestProvenance:
    def test_every_synchronized_row_carries_provenance(self, session):
        law = Law(kind="LEY", number="99201", summary="x")
        session.add(law)
        session.flush()

        _synchronize_article_body(
            law,
            [ParsedArticle(number="1", text="t", order=0)],
            provenance={
                "documento": 120099,
                "grupo": 0,
                "mecanismo": "reparto_por_identidad",
            },
        )
        session.flush()
        session.expire_all()

        row = session.query(Article).filter_by(law_id=law.id).one()
        assert row.provenance == {
            "documento": 120099,
            "grupo": 0,
            "mecanismo": "reparto_por_identidad",
        }

    def test_the_citations_carry_the_same_seal(self, session):
        law = Law(kind="LEY", number="99202", summary="x")
        session.add(law)
        session.flush()

        seal = {"documento": 120099, "grupo": 2, "mecanismo": "reparto_por_identidad"}
        _synchronize_article_body(
            law,
            [
                ParsedArticle(number="1", text="Objeto de la ley.", order=0),
                ParsedArticle(number="42", text="Texto ajeno.", order=1, cited=True),
            ],
            provenance=seal,
        )
        session.flush()
        session.expire_all()

        expected = {"documento": 120099, "grupo": 2, "mecanismo": "reparto_por_identidad"}
        citation = session.query(CitedProvision).filter_by(law_id=law.id).one()
        assert citation.provenance == expected
        article = session.query(Article).filter_by(law_id=law.id).one()
        assert article.provenance == expected

    def test_reingesting_rewrites_the_seal_of_the_existing_row(self, session):
        law = Law(kind="LEY", number="99203", summary="x")
        session.add(law)
        session.flush()

        first_row = {"documento": 120099, "grupo": 0, "mecanismo": "reparto_por_identidad"}
        _synchronize_article_body(
            law,
            [ParsedArticle(number="1", text="Redaccion vieja.", order=0)],
            provenance=first_row,
        )
        session.flush()

        second_row = {"documento": 120100, "grupo": 3, "mecanismo": "reparto_por_identidad"}
        _synchronize_article_body(
            law,
            [ParsedArticle(number="1", text="Redaccion nueva.", order=0)],
            provenance=second_row,
        )
        session.flush()
        session.expire_all()

        row = session.query(Article).filter_by(law_id=law.id).one()
        assert row.text == "Redaccion nueva."
        assert row.provenance == {
            "documento": 120100,
            "grupo": 3,
            "mecanismo": "reparto_por_identidad",
        }

    def test_the_group_without_declared_identity_says_so_in_its_seal(self, session, monkeypatch):
        text = "ACTUALIZADA 28/04/2022\n\n" + COMPENDIUM_FIXTURE.read_text(encoding="utf-8")
        monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)
        monkeypatch.setattr("leyes_pe.cli._client", lambda: _FakeClient(b"%PDF-1.4 falso"))
        monkeypatch.setattr("leyes_pe.cli.extract_text", lambda _content: text)

        result = runner.invoke(app, ["ingerir", "--desde", "42", "--hasta", "42"])
        assert result.exit_code == 0, result.stdout

        without_identity = session.scalar(
            select(Law).where(Law.kind == "NO IDENTIFICADA", Law.number == "EP-42-1")
        )
        mechanisms = {a.provenance["mecanismo"] for a in without_identity.articles}

        assert mechanisms == {"sin_identidad_declarada"}, (
            "el fragmento que nadie identificó no puede decir que lo identificó el reparto"
        )

    def test_without_provenance_is_an_error_and_not_silence(self):
        law = Law(kind="LEY", number="99204", summary="x")

        with pytest.raises(TypeError):
            _synchronize_article_body(law, [ParsedArticle(number="1", text="t", order=0)])

        parameter = inspect.signature(_synchronize_article_body).parameters["provenance"]
        assert parameter.default is inspect.Parameter.empty
        assert parameter.kind is inspect.Parameter.KEYWORD_ONLY


class TestDiscardByClash:
    def test_the_loser_stays_whole_and_with_a_criterion(self, session):
        law = Law(kind="LEY", number="99301", summary="x")
        session.add(law)
        session.flush()

        short = ParsedArticle(
            number="1",
            text="el perdedor, corto",
            order=0,
            caption="Objeto",
            hierarchy={"titulo": "TÍTULO I"},
        )
        long = ParsedArticle(
            number="1", text="el ganador, que es claramente mucho más largo que el otro", order=1
        )

        _synchronize_article_body(law, [short, long], provenance=TEST_PROVENANCE_DATA)
        session.flush()
        session.expire_all()

        discard = session.query(DiscardByClash).filter_by(law_id=law.id).one()
        assert discard.text == "el perdedor, corto"
        assert discard.number == "1"
        assert discard.criterion == DEFAULT_CRITERION
        assert discard.criterion == "referencias_y_longitud"
        assert discard.category == DiscardCategory.LOST
        assert discard.order == 0
        assert discard.caption == "Objeto"
        assert discard.hierarchy == {"titulo": "TÍTULO I"}
        assert [a.text for a in law.articles] == [long.text]

    def test_reingesting_does_not_pile_up(self, session):
        law = Law(kind="LEY", number="99302", summary="x")
        session.add(law)
        session.flush()

        parsed_articles = [
            ParsedArticle(number="1", text="corto", order=0),
            ParsedArticle(number="1", text="más largo que el otro", order=1),
        ]

        for _ in range(2):
            _synchronize_article_body(law, parsed_articles, provenance=TEST_PROVENANCE_DATA)
            session.flush()

        assert session.query(DiscardByClash).filter_by(law_id=law.id).count() == 1

    def test_the_index_discard_is_registered_too(self, session):
        law = Law(kind="DECRETO SUPREMO", number="99303-2015-MINAGRI", summary="x")
        session.add(law)
        session.flush()

        index_entry = ParsedArticle(number="50", text=INDEX, order=4)
        real_article = ParsedArticle(number="50", text=REAL_ARTICLE, order=221)

        _synchronize_article_body(law, [index_entry, real_article], provenance=TEST_PROVENANCE_DATA)
        session.flush()

        discard = session.query(DiscardByClash).filter_by(law_id=law.id).one()
        assert discard.category == DiscardCategory.INDEX
        assert discard.text == INDEX

    def test_the_report_counter_derives_from_the_registered_rows(self, session):
        law = Law(kind="LEY", number="99304", summary="x")
        session.add(law)
        session.flush()

        parsed_articles = [
            ParsedArticle(number="50", text=INDEX, order=0),
            ParsedArticle(number="50", text=REAL_ARTICLE, order=1),
            ParsedArticle(number="7", text="Prohíbese la pesca de arrastre.", order=2),
            ParsedArticle(
                number="7",
                text="El plazo para interponer el recurso es de quince días hábiles.",
                order=3,
            ),
        ]

        result = _synchronize_article_body(law, parsed_articles, provenance=TEST_PROVENANCE_DATA)
        session.flush()

        rows = session.query(DiscardByClash).filter_by(law_id=law.id).all()
        assert result.discards == DiscardsByNumber(index=1, lost=1)
        assert result.discards.total == len(rows)
        assert sorted(f.category for f in rows) == [
            DiscardCategory.INDEX,
            DiscardCategory.LOST,
        ]


def test_the_discard_categories_are_exactly_the_counter_buckets():
    assert {category.name.lower() for category in DiscardCategory} == {
        field_name.name for field_name in fields(DiscardsByNumber)
    }


class TestSynchronizationResult:
    def _synchronize(self, session, number_of_law: str):
        law = Law(kind="LEY", number=number_of_law, summary="x")
        session.add(law)
        session.flush()
        _synchronize_article_body(
            law,
            [
                ParsedArticle(number=number, text=f"Redaccion vieja del {number}.", order=i)
                for i, number in enumerate(("1", "7", "8", "9"))
            ],
            provenance=TEST_PROVENANCE_DATA,
        )
        session.flush()

        parsed_articles = [
            _article_with_vocabulary(
                "1",
                "Objeto de la ley, que aquí se regula con todo detalle y bastante extensión.",
                0,
                name="Generales",
                caption="Objeto",
            ),
            ParsedArticle(
                number="2",
                text="El plazo para interponer el recurso es de quince días hábiles.",
                order=1,
            ),
            ParsedArticle(number="2", text="Otra cosa que no se parece.", order=2),
            ParsedArticle(number="3", text="Prohíbese la pesca de arrastre.", order=3),
            ParsedArticle(number="42", text="Texto ajeno.", order=4, cited=True),
        ]
        return law, _synchronize_article_body(law, parsed_articles, provenance=TEST_PROVENANCE_DATA)

    def test_the_seven_counts_are_read_by_name(self, session):
        _, result = self._synchronize(session, "99401")

        assert result.new == 2
        assert result.updated_ones == 1
        assert result.removed_ones == 3
        assert result.discards == DiscardsByNumber(lost=1)
        assert result.vocabulary.articles == 3
        assert result.vocabulary.with_both_of_them == 1
        assert result.orphan_captions == []
        assert result.citations == KeptCitations(without_resolvable_identity=1)

    def test_the_result_is_not_unpacked_by_position(self, session):
        _, result = self._synchronize(session, "99402")

        with pytest.raises(TypeError):
            _first, *_rest = result


ORPHAN_INDEX_MINAGRI = [
    "Sujetos de infracción y sanción administrativa",
    "Infracciones vinculadas a la gestión del Patrimonio regulado en el Reglamento",
    "Sanción de amonestación",
    "Sanción de multa",
    (
        "Sanciones vinculadas a la actividad ilícita y los bienes empleados en la comisión "
        "de la infracción"
    ),
    "Medidas provisorias",
    "Medidas correctivas",
]

CIVIL_CODE_142_146 = {
    "142": (
        "El silencio importa manifestación de voluntad cuando la ley o el convenio le "
        "atribuyen ese significado."
    ),
    "143": (
        "Cuando la ley no designe una forma específica para un acto jurídico, los "
        "interesados pueden usar la que juzguen conveniente."
    ),
    "144": (
        "Cuando la ley impone una forma y no sanciona con nulidad su inobservancia, "
        "constituye sólo un medio de prueba de la existencia del acto."
    ),
    "145": (
        "El acto jurídico puede ser realizado mediante representante, salvo disposición "
        "contraria de la ley."
    ),
    "146": "Se permite la representación entre cónyuges.",
}


def test_counts_the_caption_that_stays_in_the_database_posing_as_the_article(session):
    law = Law(kind="DECRETO SUPREMO", number="018-2015-MINAGRI", summary="Gestión forestal")
    session.add(law)
    session.flush()

    parsed_articles = [
        ParsedArticle(number=str(206 + i), text=caption, order=i)
        for i, caption in enumerate(ORPHAN_INDEX_MINAGRI)
    ]

    result = _synchronize_article_body(law, parsed_articles, provenance=TEST_PROVENANCE_DATA)

    assert result.orphan_captions == [str(n) for n in range(206, 213)]
    assert len(law.articles) == 7


def test_a_run_of_short_articles_of_a_code_is_not_an_index(session):
    law = Law(kind="DECRETO LEGISLATIVO", number="295", summary="Código Civil")
    session.add(law)
    session.flush()

    parsed_articles = [
        ParsedArticle(number=number, text=text, order=i)
        for i, (number, text) in enumerate(CIVIL_CODE_142_146.items())
    ]

    result = _synchronize_article_body(law, parsed_articles, provenance=TEST_PROVENANCE_DATA)

    assert result.orphan_captions == []


def test_a_short_article_without_full_stop_outside_a_run_is_not_an_index(session):
    law = Law(kind="DECRETO LEGISLATIVO", number="295", summary="Código Civil")
    session.add(law)
    session.flush()

    long = (
        "El divorcio pone fin a los deberes conyugales, y el juez determina la pension "
        "de alimentos que corresponda al conyuge que resulte perjudicado por la "
        "separacion, atendiendo a la duracion del matrimonio."
    )
    parsed_articles = [
        ParsedArticle(number="346", text=long, order=0),
        ParsedArticle(number="347", text=long, order=1),
        ParsedArticle(number="348", text="El divorcio disuelve el vínculo del matrimonio", order=2),
        ParsedArticle(number="349", text=long, order=3),
        ParsedArticle(number="350", text=long, order=4),
    ]

    result = _synchronize_article_body(law, parsed_articles, provenance=TEST_PROVENANCE_DATA)

    assert result.orphan_captions == []


def _article_with_vocabulary(number: str, text: str, order: int, *, name=None, caption=None):
    hierarchy = (
        {"titulo": "TÍTULO I"}
        if name is None
        else {
            "titulo": "TÍTULO I",
            "titulo_nombre": name,
        }
    )
    return ParsedArticle(
        number=number, text=text, order=order, hierarchy=hierarchy, caption=caption
    )


def test_synchronizing_articles_writes_the_caption_and_distributes_the_vocabulary(session):
    law = Law(kind="LEY", number="31500", summary="Ley de prueba")
    session.add(law)
    session.flush()

    parsed_articles = [
        _article_with_vocabulary(
            "1",
            "Objeto de la ley regulado.",
            0,
            name="Disposiciones Generales",
            caption="Objeto de la ley",
        ),
        _article_with_vocabulary("2", "Ambito de aplicacion.", 1, name="Disposiciones Generales"),
        _article_with_vocabulary("3", "Entra en vigencia manana.", 2, caption="Vigencia"),
        _article_with_vocabulary("4", "No dice nada mas.", 3),
    ]

    result = _synchronize_article_body(law, parsed_articles, provenance=TEST_PROVENANCE_DATA)
    session.flush()

    assert {a.number: a.caption for a in law.articles} == {
        "1": "Objeto de la ley",
        "2": None,
        "3": "Vigencia",
        "4": None,
    }
    assert result.vocabulary == LawVocabulary(
        articles=4, with_name=2, with_caption=2, with_both_of_them=1
    )
    vocabulary = result.vocabulary
    assert vocabulary.with_vocabulary == 3
    assert vocabulary.written == 4
    assert vocabulary.found == vocabulary.written + vocabulary.skipped


def test_reingesting_leaves_the_caption_null_when_the_document_stops_bringing_it(session):
    law = Law(kind="LEY", number="31500", summary="Ley de prueba")
    law.articles.append(
        Article(number="1", text="Redaccion vieja.", order=0, caption="Rotulo viejo")
    )
    law.articles.append(
        Article(number="2", text="Otra redaccion vieja.", order=1, caption="Otro rotulo viejo")
    )
    session.add(law)
    session.flush()

    _synchronize_article_body(
        law,
        [
            ParsedArticle(number="1", text="Redaccion nueva.", order=0),
            ParsedArticle(number="2", text="Otra nueva.", order=1, caption="Rotulo nuevo"),
        ],
        provenance=TEST_PROVENANCE_DATA,
    )
    session.flush()

    assert {a.number: a.caption for a in law.articles} == {"1": None, "2": "Rotulo nuevo"}


def test_the_column_really_rejects_the_caption_the_guard_drops(session):
    law = Law(kind="LEY", number="31500", summary="Ley de prueba")
    session.add(law)
    session.flush()
    law.articles.append(
        Article(
            number="1",
            text="Un articulo cualquiera.",
            order=0,
            caption="A" * (MAXIMUM_CAPTION_LENGTH + 1),
        )
    )

    with pytest.raises(DataError):
        session.flush()


def test_the_caption_that_does_not_fit_the_column_is_dropped_and_counted(session):
    law = Law(kind="LEY", number="31500", summary="Ley de prueba")
    session.add(law)
    session.flush()

    exact_fit = "J" * MAXIMUM_CAPTION_LENGTH
    past = "P" * (MAXIMUM_CAPTION_LENGTH + 1)
    result = _synchronize_article_body(
        law,
        [
            ParsedArticle(number="1", text="Cabe justo.", order=0, caption=exact_fit),
            ParsedArticle(number="2", text="No cabe.", order=1, caption=past),
        ],
        provenance=TEST_PROVENANCE_DATA,
    )
    session.flush()

    assert {a.number: a.caption for a in law.articles} == {"1": exact_fit, "2": None}
    assert {a.number: a.text for a in law.articles} == {"1": "Cabe justo.", "2": "No cabe."}
    assert result.vocabulary.skipped_by_length == 1
    assert result.vocabulary.with_caption == 1
    assert result.vocabulary.skipped == 1


def test_the_vocabulary_taken_by_the_duplicate_is_counted_and_unbalances_the_law(session):
    law = Law(kind="LEY", number="31500", summary="Ley de prueba")
    session.add(law)
    session.flush()

    loser = _article_with_vocabulary(
        "1", "Corto.", 0, name="Disposiciones Generales", caption="Objeto de la ley"
    )
    winner = ParsedArticle(
        number="1",
        text="El reglamento desarrolla los plazos de cada tramite y sus condiciones.",
        order=1,
    )

    result = _synchronize_article_body(law, [loser, winner], provenance=TEST_PROVENANCE_DATA)

    assert [a.text for a in law.articles] == [winner.text]
    assert result.vocabulary.skipped_by_duplicate == 2
    assert result.vocabulary.written == 0
    assert result.vocabulary.found == 2


def test_a_duplicate_that_takes_nothing_does_not_unbalance_the_count(session):
    law = Law(kind="LEY", number="31500", summary="Ley de prueba")
    session.add(law)
    session.flush()

    index_entry = ParsedArticle(
        number="1",
        text="Objeto de la ley",
        order=0,
        hierarchy={"titulo_nombre": "Disposiciones Generales"},
        caption="Objeto de la ley",
    )
    real_article = ParsedArticle(
        number="1",
        text="Objeto de la ley La presente ley regula el regimen de promocion.",
        order=1,
        hierarchy={
            "titulo_nombre": "Disposiciones Generales",
            "capitulo_nombre": "Del objeto",
        },
        caption="Objeto de la ley",
    )

    result = _synchronize_article_body(
        law, [index_entry, real_article], provenance=TEST_PROVENANCE_DATA
    )

    assert [a.text for a in law.articles] == [real_article.text]
    assert result.vocabulary.skipped == 0
    assert result.vocabulary == LawVocabulary(
        articles=1, with_name=1, with_caption=1, with_both_of_them=1
    )


def test_the_row_changing_only_its_text_is_counted_apart_from_the_vocabulary(session):
    law = Law(kind="LEY", number="31500", summary="Ley de prueba")
    for number in ("1", "2", "3", "4", "5"):
        law.articles.append(
            Article(number=number, text=f"Redaccion vieja del {number}.", order=int(number) - 1)
        )
    session.add(law)
    session.flush()

    result = _synchronize_article_body(
        law,
        [
            _article_with_vocabulary("1", "Redaccion nueva del 1.", 0),
            _article_with_vocabulary("2", "Redaccion nueva del 2.", 1, name="Del objeto"),
            _article_with_vocabulary("3", "Redaccion nueva del 3.", 2, caption="Vigencia"),
            _article_with_vocabulary("4", "Redaccion vieja del 4.", 3),
            _article_with_vocabulary("5", "Redaccion vieja del 5.", 4),
            _article_with_vocabulary("6", "Articulo recien incorporado.", 5),
        ],
        provenance=TEST_PROVENANCE_DATA,
    )
    session.flush()

    assert result.vocabulary.only_change_the_text == 1
    assert result.vocabulary.with_vocabulary == 2
    assert result.vocabulary.to_recompute == 3


def test_the_caption_that_does_not_fit_leaves_its_row_in_the_text_bucket(session):
    law = Law(kind="LEY", number="31500", summary="Ley de prueba")
    law.articles.append(Article(number="1", text="Redaccion vieja.", order=0))
    session.add(law)
    session.flush()

    result = _synchronize_article_body(
        law,
        [
            ParsedArticle(
                number="1",
                text="Redaccion nueva.",
                order=0,
                caption="P" * (MAXIMUM_CAPTION_LENGTH + 1),
            )
        ],
        provenance=TEST_PROVENANCE_DATA,
    )
    session.flush()

    assert result.vocabulary.skipped_by_length == 1
    assert result.vocabulary.with_vocabulary == 0
    assert result.vocabulary.only_change_the_text == 1
    assert result.vocabulary.to_recompute == 1


TEXT_OF_ARTICLE_950 = (
    "LIBRO V\n"
    "DERECHOS REALES\n"
    "SECCIÓN TERCERA\n"
    "Derechos Reales Principales\n"
    "TÍTULO II\n"
    "Propiedad\n"
    "CAPÍTULO SEGUNDO\n"
    "Adquisición de la Propiedad\n"
    "SUBCAPÍTULO V\n"
    "Prescripción Adquisitiva\n"
    "Prescripción adquisitiva\n"
    "Artículo 950.- La propiedad inmueble se adquiere por prescripción mediante la "
    "posesión continua, pacífica y pública como propietario durante diez años.\n"
)


def test_the_name_keys_are_exactly_the_ones_the_parser_writes():
    (article,) = parse_article_body(TEXT_OF_ARTICLE_950)

    assert len(set(NAME_KEYS)) == len(NAME_KEYS)
    assert {key for key in article.hierarchy if key.endswith("_nombre")} == set(NAME_KEYS)
    assert _section_names(article.hierarchy) == {
        "DERECHOS REALES",
        "Derechos Reales Principales",
        "Propiedad",
        "Adquisición de la Propiedad",
        "Prescripción Adquisitiva",
    }
    assert article.caption == "Prescripción adquisitiva"
    assert _section_names(None) == frozenset()
    assert _section_names({"titulo": "TÍTULO II"}) == frozenset()


DOC_WITH_VOCABULARY = (
    "ACTUALIZADA 01/01/2024\n"
    "\n"
    "LEY Nº 31500\n"
    "EL PRESIDENTE DE LA REPÚBLICA\n"
    "POR CUANTO:\n"
    "\n"
    "TÍTULO I\n"
    "Disposiciones Generales\n"
    "Objeto de la ley\n"
    "Artículo 1.- La presente ley regula el regimen de promocion de la actividad y "
    "establece las condiciones para su ejercicio en todo el pais.\n"
    "\n"
    "Artículo 2.- La presente ley se aplica a todas las entidades publicas y privadas "
    "que desarrollen la actividad regulada.\n"
    "\n"
    "POR TANTO:\n"
    "Mando se publique y cumpla.\n"
)


def _ingest_text(session, monkeypatch, text: str, ids: str = "31"):
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)
    monkeypatch.setattr("leyes_pe.cli._client", lambda: _FakeClient(b"%PDF-1.4 falso"))
    monkeypatch.setattr("leyes_pe.cli.extract_text", lambda _content: text)
    return runner.invoke(app, ["ingerir", "--ids", ids])


def test_the_report_counts_the_vocabulary_gained_by_the_corpus(session, monkeypatch):
    result = _ingest_text(session, monkeypatch, DOC_WITH_VOCABULARY)

    assert result.exit_code == 0, result.stdout
    articles = session.scalars(select(Article).order_by(Article.number)).all()
    assert [(a.number, a.caption) for a in articles] == [("1", "Objeto de la ley"), ("2", None)]
    assert [a.hierarchy["titulo_nombre"] for a in articles] == [
        "Disposiciones Generales",
        "Disposiciones Generales",
    ]

    output = result.stdout
    assert "Artículos que ganan vocabulario: 2 de 2 escritos en esta pasada" in output
    assert "con nombre de sección: 2     con epígrafe: 1     con los dos: 1" in output
    assert "No queda ninguna fila sin mirar: `articulo` tiene 2" in output
    assert "Normas donde el recuento NO cuadra y su vocabulario se salta: 0" in output


def test_the_report_says_how_many_rows_this_pass_did_not_look_at(session, monkeypatch):
    old = Law(kind="LEY", number="26887", summary="Ley anterior, no reingerida")
    for i in range(3):
        old.articles.append(Article(number=str(i + 1), text=f"Texto {i}.", order=i))
    session.add(old)
    session.flush()

    result = _ingest_text(session, monkeypatch, DOC_WITH_VOCABULARY)

    assert result.exit_code == 0, result.stdout
    assert session.scalar(select(func.count()).select_from(Article)) == 5
    output = result.stdout
    assert "Artículos que ganan vocabulario: 2 de 2 escritos en esta pasada" in output
    assert "`articulo` tiene 5 filas, así que esta pasada NO ha mirado 3" in output
    assert "«nadie lo ha mirado»" in output


DOC_WITHOUT_VOCABULARY = _law_document("31500", "01/01/2024", "Redaccion consolidada en 2019.")
DOC_WITHOUT_VOCABULARY_REWRITTEN = _law_document(
    "31500", "01/01/2024", "Redaccion consolidada en 2024."
)


def test_the_report_prints_the_second_addend_of_the_reembedded(session, monkeypatch):
    first_row = _ingest_text(session, monkeypatch, DOC_WITHOUT_VOCABULARY)

    assert first_row.exit_code == 0, first_row.stdout
    assert "Artículos que ganan vocabulario: 0 de 2 escritos en esta pasada" in first_row.stdout
    assert (
        "y las que solo cambian de texto, sin ganar nada: 0     suman 0 con las de arriba"
        in first_row.stdout
    )

    monkeypatch.setattr(
        "leyes_pe.cli.extract_text", lambda _content: DOC_WITHOUT_VOCABULARY_REWRITTEN
    )
    second_row = runner.invoke(app, ["ingerir", "--ids", "31", "--reingerir"])

    assert second_row.exit_code == 0, second_row.stdout
    assert session.scalar(select(func.count()).select_from(Article)) == 2
    assert "Artículos que ganan vocabulario: 0 de 2 escritos en esta pasada" in second_row.stdout
    assert (
        "y las que solo cambian de texto, sin ganar nada: 1     suman 1 con las de arriba"
        in second_row.stdout
    )
    assert "`recalculados`" in second_row.stdout


DOC_WITH_THE_DUPLICATE_THAT_TAKES_THE_CAPTION = DOC_WITH_VOCABULARY.replace(
    "POR TANTO:",
    "Artículo 1.- El reglamento desarrolla los plazos de cada tramite, las condiciones "
    "de su ejercicio y el regimen de infracciones aplicable en todo el territorio.\n"
    "\n"
    "POR TANTO:",
)


def test_the_report_names_the_law_whose_count_does_not_balance(session, monkeypatch):
    result = _ingest_text(session, monkeypatch, DOC_WITH_THE_DUPLICATE_THAT_TAKES_THE_CAPTION)

    assert result.exit_code == 0, result.stdout
    output = result.stdout
    assert "Normas donde el recuento NO cuadra y su vocabulario se salta: 1" in output
    assert "LEY 31500 (id=31): 2 artículos y 3 contextos, de los que se escriben 2" in output
    assert (
        "1 se saltan: 1 con el artículo que pierde el desempate por número repetido, "
        "0 por no caber en los 256 caracteres" in output
    )
    assert session.scalars(select(Article.caption)).all() == [None, None]


def test_a_law_written_twice_in_the_pass_is_not_counted_twice(session, monkeypatch):
    texts = {
        OLD_DOC: _law_29245_document("14/03/2019", "Redaccion consolidada en 2019."),
        RECENT_DOC: _law_29245_document("02/06/2024", "Redaccion consolidada en 2024."),
    }
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)
    monkeypatch.setattr("leyes_pe.cli._client", lambda: _ClientByDocument(texts))
    monkeypatch.setattr("leyes_pe.cli.extract_text", lambda content: content.decode("utf-8"))

    result = runner.invoke(app, ["ingerir", "--ids", f"{OLD_DOC},{RECENT_DOC}"])

    assert result.exit_code == 0, result.stdout
    assert session.scalar(select(func.count()).select_from(Article)) == 2
    assert "Artículos que ganan vocabulario: 0 de 2 escritos en esta pasada" in result.stdout
    assert "No queda ninguna fila sin mirar: `articulo` tiene 2" in result.stdout


_CAPTION_THAT_DOES_NOT_FIT = (
    "Titulo larguisimo que el maquetado dejo en una sola linea " * 6
).strip()

DOC_WITH_A_CAPTION_THAT_DOES_NOT_FIT = DOC_WITH_VOCABULARY.replace(
    "Objeto de la ley\n", f"{_CAPTION_THAT_DOES_NOT_FIT}\n"
)


def test_the_caption_that_does_not_fit_does_not_take_the_document_down(session, monkeypatch):
    assert len(_CAPTION_THAT_DOES_NOT_FIT) > MAXIMUM_CAPTION_LENGTH

    result = _ingest_text(session, monkeypatch, DOC_WITH_A_CAPTION_THAT_DOES_NOT_FIT)

    assert result.exit_code == 0, result.stdout
    output = result.stdout
    assert "Fallos al guardar: 0" in output
    articles = session.scalars(select(Article).order_by(Article.number)).all()
    assert [(a.number, a.caption) for a in articles] == [("1", None), ("2", None)]
    assert "Normas donde el recuento NO cuadra y su vocabulario se salta: 1" in output
    assert "0 con el artículo que pierde el desempate por número repetido, 1 por no caber" in output


class _SessionWithBrokenCommit:
    def __init__(self, real):
        self._real = real

    def __getattr__(self, name):
        return getattr(self._real, name)

    def commit(self):
        raise RuntimeError("la base se cayó al confirmar")


def test_the_count_excludes_the_rows_the_commit_undid(session, monkeypatch):
    broken = _SessionWithBrokenCommit(session)
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: broken)
    monkeypatch.setattr("leyes_pe.cli._client", lambda: _FakeClient(b"%PDF-1.4 falso"))
    monkeypatch.setattr("leyes_pe.cli.extract_text", lambda _content: DOC_WITH_VOCABULARY)

    result = runner.invoke(app, ["ingerir", "--ids", "31"])

    assert result.exit_code == 0, result.stdout
    assert session.scalar(select(func.count()).select_from(Article)) == 0
    output = result.stdout
    assert "Fallos al guardar: 1" in output
    assert "Artículos que ganan vocabulario: 0 de 0 escritos en esta pasada" in output
    assert "con nombre de sección: 0     con epígrafe: 0     con los dos: 0" in output


DOC_WITH_INDEX = (
    "ACTUALIZADA 01/01/2024\n"
    "\n"
    "LEY Nº 31500\n"
    "EL PRESIDENTE DE LA REPÚBLICA\n"
    "POR CUANTO:\n"
    "\n"
    "Artículo 1.- Objeto de la norma\n"
    "Artículo 2.- Ambito de aplicacion\n"
    "Artículo 3.- Definiciones\n"
    "Artículo 4.- Autoridad competente\n"
    "Artículo 5.- Vigencia de la norma\n"
    "\n"
    "Artículo 1.- Objeto de la norma La presente ley regula el regimen de promocion "
    "de la actividad y establece las condiciones para su ejercicio en todo el pais.\n"
    "\n"
    "Artículo 2.- Ambito de aplicacion La presente ley se aplica a todas las entidades "
    "publicas y privadas que desarrollen la actividad regulada.\n"
    "\n"
    "Artículo 3.- Definiciones Para los efectos de la presente ley se entiende por "
    "actividad regulada aquella que se ejerce de forma habitual y onerosa.\n"
    "\n"
    "Artículo 4.- Autoridad competente La autoridad competente es la direccion regional "
    "del sector, que ejerce la potestad sancionadora en primera instancia.\n"
    "\n"
    "Artículo 5.- Vigencia de la norma La presente ley entra en vigencia al dia siguiente "
    "de su publicacion en el diario oficial El Peruano.\n"
    "\n"
    "Artículo 1.- Del reglamento El reglamento desarrolla los plazos de cada tramite.\n"
    "\n"
    "POR TANTO:\n"
    "Mando se publique y cumpla.\n"
)


def test_ingest_separates_index_noise_from_lost_text_in_the_output(session, monkeypatch):
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)
    monkeypatch.setattr("leyes_pe.cli._client", lambda: _FakeClient(b"%PDF-1.4 falso"))
    monkeypatch.setattr("leyes_pe.cli.extract_text", lambda _content: DOC_WITH_INDEX)

    result = runner.invoke(app, ["ingerir", "--ids", "31"])

    assert result.exit_code == 0, result.stdout
    output = result.stdout
    assert "descartados por número duplicado: 6" in output
    assert "ruido de índice, su texto ya está en el artículo que gana:   5" in output
    assert "PIERDEN TEXTO, no está en el artículo que gana:              1" in output
    assert "sin clasificar, no se pudo comprobar; cuentan como pérdida:  0" in output
    assert "Atención: 1 artículo" in output
    assert "Artículos que en la base son solo su epígrafe: 0" in output
    assert "Citas de otras normas conservadas aparte (no citables): 0" in output
    assert "descartada por venir del propio texto citado (no fiable):    0" in output


DOC_WITH_AMENDING_PROVISIONS = (
    "ACTUALIZADA 01/01/2024\n"
    "\n"
    "LEY Nº 31500\n"
    "EL PRESIDENTE DE LA REPÚBLICA\n"
    "POR CUANTO:\n"
    "\n"
    "Artículo 1.- Objeto de la ley\n"
    "La presente ley regula el regimen de promocion de la actividad y establece las "
    "condiciones para su ejercicio en todo el pais.\n"
    "\n"
    "DISPOSICIONES COMPLEMENTARIAS MODIFICATORIAS\n"
    "\n"
    "PRIMERA.- Modificase el articulo 42 de la Ley Nº 26636, Ley Procesal del Trabajo, "
    "en los terminos siguientes:\n"
    "“Artículo 42.- Competencia de las salas laborales\n"
    "Las salas laborales de las cortes superiores conocen de las pretensiones en materia "
    "de accion popular y de las impugnaciones de laudo arbitral economico.”\n"
    "\n"
    "SEGUNDA.- Modificase el articulo 15 de la Ley Nº 28806, Ley General de Inspeccion "
    "del Trabajo, en los terminos siguientes:\n"
    "“Artículo 15.- Facultades inspectivas\n"
    "Los inspectores de trabajo estan facultados para entrar libremente en todo centro "
    "de trabajo, establecimiento o lugar sujeto a inspeccion.”\n"
    "\n"
    "TERCERA.- Incorporase el articulo 168-A al Codigo Penal, en los terminos siguientes:\n"
    "“Artículo 168-A.- Atentado contra las condiciones de seguridad en el trabajo\n"
    "El que, deliberadamente, infringiendo las normas de seguridad y salud en el trabajo, "
    "ponga en peligro inminente la vida de sus trabajadores, sera reprimido con pena "
    "privativa de libertad. (*) Disposicion modificada por el articulo 2 de la Ley N° 30222.”\n"
    "\n"
    "CUARTA.- Modificase el articulo 846 del Codigo Civil, en los terminos siguientes:\n"
    "“Artículo 846.- Indivision de la empresa\n"
    "El testador puede establecer la indivision de cualquier empresa hasta por un plazo "
    "de cuatro anios, sin perjuicio de que los herederos se distribuyan las utilidades.”\n"
    "\n"
    "POR TANTO:\n"
    "Mando se publique y cumpla.\n"
)


def test_the_ingest_report_counts_the_citations_and_where_their_origin_came_from(
    session, monkeypatch
):
    session.add(Law(kind="LEY", number="26636", summary="Ley Procesal del Trabajo"))
    session.flush()

    result = _ingest_text(session, monkeypatch, DOC_WITH_AMENDING_PROVISIONS)

    assert result.exit_code == 0, result.stdout
    output = result.stdout
    assert "Citas de otras normas conservadas aparte (no citables): 4" in output
    assert "  con su norma de origen resuelta desde la cláusula:           2" in output
    assert "    de esas, las que el catálogo tiene (van por FK):           1" in output
    assert "  descartada por venir del propio texto citado (no fiable):    1" in output
    assert "  sin identidad resoluble en el documento:                     1" in output

    host_law = session.scalars(select(Law).where(Law.number == "31500")).one()
    assert sorted(a.number for a in host_law.articles) == [
        "1",
        "DCM-Cuarta",
        "DCM-Primera",
        "DCM-Segunda",
        "DCM-Tercera",
    ]

    citations = session.scalars(
        select(CitedProvision)
        .where(CitedProvision.law_id == host_law.id)
        .order_by(CitedProvision.order)
    ).all()
    origin_26636 = session.scalar(select(Law.id).where(Law.number == "26636"))
    assert [
        (c.cited_number, c.origin_law_id, c.origin_kind, c.origin_number) for c in citations
    ] == [
        ("42", origin_26636, None, None),
        ("15", None, "LEY", "28806"),
        ("168-A", None, None, None),
        ("846", None, None, None),
    ]


def test_ingest_reports_identified_and_unidentified_laws(session, monkeypatch):
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)
    monkeypatch.setattr("leyes_pe.cli._client", _FakeClient)

    result = runner.invoke(app, ["ingerir", "--desde", "999", "--hasta", "999"])

    assert result.exit_code == 0
    assert "identificadas" in result.stdout.lower()
    assert "no identificadas" in result.stdout.lower()


def test_ingest_creates_a_law_for_each_law_in_the_document(session, monkeypatch):
    text = "ACTUALIZADA 28/04/2022\n\n" + COMPENDIUM_FIXTURE.read_text(encoding="utf-8")
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)
    monkeypatch.setattr("leyes_pe.cli._client", lambda: _FakeClient(b"%PDF-1.4 falso"))
    monkeypatch.setattr("leyes_pe.cli.extract_text", lambda _content: text)

    result = runner.invoke(app, ["ingerir", "--desde", "42", "--hasta", "42"])

    assert result.exit_code == 0
    laws = session.scalars(select(Law).where(Law.external_document_id == 42).order_by(Law.id)).all()

    assert [(n.kind, n.number) for n in laws] == [
        ("LEY", "29783"),
        ("NO IDENTIFICADA", "EP-42-1"),
    ]
    assert [sorted(a.number for a in n.articles) for n in laws] == [["1", "2"], ["1", "2"]]
    assert "Normas identificadas:    1" in result.stdout
    assert "Normas NO identificadas: 1" in result.stdout
    assert laws[1].summary == "REGLAMENTO DE LA LEY DE SEGURIDAD Y SALUD EN EL TRABAJO"
    for law in laws:
        assert law.consolidation_date == date(2022, 4, 28)
        assert law.text_status == TextStatus.AVAILABLE
        assert law.source_url is not None

    assert laws[0].articles[0].provenance == {
        "documento": 42,
        "grupo": 0,
        "mecanismo": "reparto_por_identidad",
    }
    assert laws[1].articles[0].provenance == {
        "documento": 42,
        "grupo": 1,
        "mecanismo": "sin_identidad_declarada",
    }


STATUTES_BY_DOCUMENT = {1: "31001", 2: "31002", 3: "31003", 4: "31004"}


def _test_corpus() -> dict[int, str]:
    return {
        external_id: _law_document(number, "01/01/2024", f"Texto del documento {external_id}.")
        for external_id, number in STATUTES_BY_DOCUMENT.items()
    }


def _ingest_with_fake_corpus(session, monkeypatch, arguments: list[str]):
    client = _ClientByDocument(_test_corpus())
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)
    monkeypatch.setattr("leyes_pe.cli._client", lambda: client)
    monkeypatch.setattr("leyes_pe.cli.extract_text", lambda content: content.decode("utf-8"))
    return runner.invoke(app, ["ingerir", *arguments]), client


def _test_declaration(document: int) -> Reproductions:
    return Reproductions(
        document=document,
        antecedents=(
            Antecedent(
                kind="DECRETO SUPREMO",
                number="999",
                returns_to=("LEY", "31002"),
                own_article_body=0,
                rationale="antecedente inventado para este test",
            ),
        ),
        hosts=(
            Host(
                kind="LEY",
                number="31002",
                minimum_article_body=1,
                promulgation_prefix=None,
                expected_promulgations=(),
                minimum_statuses=(),
            ),
        ),
        removes=(("DECRETO SUPREMO", "999"),),
        rationale="declaración fabricada; no describe ningún documento real",
    )


def test_the_ingest_test_declaration_passes_all_the_guards():
    _test_declaration(document=2).check()


def test_ingest_passes_each_document_declaration_to_split_laws(session, monkeypatch):
    declaration = _test_declaration(document=2)
    monkeypatch.setattr("leyes_pe.ingestion.antecedents.DECLARATIONS", (declaration,))

    received: list[Reproductions | None] = []

    def spy(text, declared_rows, reproductions):
        received.append(reproductions)
        return split_laws(text, declared_rows, None)

    monkeypatch.setattr("leyes_pe.cli.split_laws", spy)

    result, client = _ingest_with_fake_corpus(session, monkeypatch, ["--ids", "2,1"])

    assert result.exit_code == 0, result.output
    assert client.asked_for == [2, 1]
    assert len(received) == 2, f"se separaron {len(received)} documentos, no 2"
    assert received[0] is declaration, "el documento 2 tiene la suya, y es la que debe llegar"
    assert received[1] is None, "el documento 1 no tiene declaración escrita"


_COVER_ANNEX = """CODIGO DE PRUEBA
NORMAS LEGALES ACTUALIZADAS
ACTUALIZADA 01/01/2024
DECRETO LEGISLATIVO N° 700
LEY N° 702
DECRETO SUPREMO N° 701
Editora Peru
"""

_PROMULGATION_ANNEX = """CODIGO DE PRUEBA
DECRETO LEGISLATIVO
N° 700
(Publicado en el Diario Oficial El Peruano el 25 de julio de 1984)
EL PRESIDENTE DE LA REPÚBLICA
POR CUANTO:
El Congreso de la República ha delegado en el Poder Ejecutivo la facultad
de promulgar el Codigo de Prueba;
Ha dado el Decreto Legislativo siguiente:
Artículo 1.- Promúlgase el CODIGO DE PRUEBA, según el texto adjunto.
Artículo 2.- El presente decreto entra en vigencia el 14 de noviembre de 1984.
Dado en la Casa de Gobierno, en Lima, a los veinticuatro días del mes de julio
de mil novecientos ochenta y cuatro.
FERNANDO BELAUNDE TERRY
Presidente Constitucional de la República
"""

_LAW_ANNEX = """LEY
N° 702
(Publicada en el Diario Oficial El Peruano el 28 de mayo de 1982)
EL PRESIDENTE DE LA REPÚBLICA
POR CUANTO:
El Congreso ha dado la Ley siguiente:
Artículo 1.- Autorízase al Poder Ejecutivo para que promulgue el Codigo.
Artículo 2.- La Comisión Revisora estará integrada por los miembros que
esta ley señala y por los que designe el Ministerio de Justicia.
POR TANTO:
Comuníquese al señor Presidente de la República para su promulgación.
Casa del Congreso, en Lima, a los veintisiete días del mes de mayo de mil
novecientos ochenta y dos.
Presidente del Senado
"""

_OLD_DECREE_ANNEX = """DECRETO SUPREMO
N° 701
(de 1° de Marzo de 1965)
EL PRESIDENTE DE LA REPÚBLICA
CONSIDERANDO:
Que es necesario proceder a la revisión del Codigo de 1936;
DECRETA:
1º.- Constitúyase una Comisión encargada del estudio y revisión del Codigo.
2º.- La Comisión será presidida por el Ministro de Justicia.
Dado en la Casa de Gobierno, en Lima, al primer día del mes de marzo de
mil novecientos sesenta y cinco.
FERNANDO BELAUNDE TERRY
Presidente Constitucional de la República
"""

_ANNEX_BODY = """CODIGO DE PRUEBA
TÍTULO PRELIMINAR
Artículo I.- Regla primera del Título Preliminar del Codigo de Prueba.
Artículo 1.- La persona humana es sujeto de derecho desde su nacimiento.
Artículo 2.- La mujer puede solicitar judicialmente el reconocimiento del embarazo.
Artículo 3.- Tercer artículo del Codigo de Prueba, con su contenido propio.
"""

ANNEX_DOC = 70
DECLARED_ANNEX_TEXT = (
    _COVER_ANNEX + _PROMULGATION_ANNEX + _LAW_ANNEX + _OLD_DECREE_ANNEX + _ANNEX_BODY
)

SILENT_MERGE_DOC = 71
SILENT_MERGE_TEXT = (
    _COVER_ANNEX + _PROMULGATION_ANNEX + _LAW_ANNEX * 3 + _OLD_DECREE_ANNEX + _ANNEX_BODY
)

_OWN_PROVISION = "1º.- Constitúyase una Comisión encargada del estudio y revisión del Codigo.\n"
_PROVISION_WITH_NFD_ACCENT = unicodedata.normalize(
    "NFD", "Artículo 1.- Constitúyase una Comisión encargada del estudio.\n"
)
ANNEX_TEXT_DECOMPOSED_ACCENT = DECLARED_ANNEX_TEXT.replace(
    _OWN_PROVISION, _PROVISION_WITH_NFD_ACCENT
)


def _annex_declaration(
    *,
    prefix: str | None = "PROM",
    expected_ones: tuple[str, ...] = ("PROM-1", "PROM-2"),
) -> Reproductions:
    declaration = Reproductions(
        document=ANNEX_DOC,
        antecedents=(
            Antecedent(
                kind="LEY",
                number="702",
                returns_to=("DECRETO LEGISLATIVO", "700"),
                own_article_body=2,
                rationale="ley habilitante reproducida como antecedente",
            ),
            Antecedent(
                kind="DECRETO SUPREMO",
                number="701",
                returns_to=("DECRETO LEGISLATIVO", "700"),
                own_article_body=0,
                rationale="decreto viejo reproducido como antecedente",
            ),
        ),
        hosts=(
            Host(
                kind="DECRETO LEGISLATIVO",
                number="700",
                minimum_article_body=4,
                promulgation_prefix=prefix,
                expected_promulgations=expected_ones,
                minimum_statuses=(),
            ),
        ),
        removes=(("DECRETO SUPREMO", "701"),),
        rationale="maqueta del anexo declarado: el Codigo cuelga hoy del decreto de 1965",
    )
    declaration.check()
    return declaration


def _ingest_the_annex(session, monkeypatch, arguments, *, texts=None, declaration=None):
    monkeypatch.setattr(
        "leyes_pe.ingestion.antecedents.DECLARATIONS",
        () if declaration is None else (declaration,),
    )
    client = _ClientByDocument({ANNEX_DOC: DECLARED_ANNEX_TEXT} if texts is None else texts)
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)
    monkeypatch.setattr("leyes_pe.cli._client", lambda: client)
    monkeypatch.setattr("leyes_pe.cli.extract_text", lambda content: content.decode("utf-8"))
    return runner.invoke(app, ["ingerir", *arguments])


def test_the_annex_layout_keeps_the_form_these_tests_assume():
    declared_rows = identify_declared_laws(DECLARED_ANNEX_TEXT)
    without_declaration = split_laws(DECLARED_ANNEX_TEXT, declared_rows, None)

    assert [(p.kind, p.number) for p in without_declaration] == [
        ("DECRETO LEGISLATIVO", "700"),
        ("LEY", "702"),
        ("DECRETO SUPREMO", "701"),
    ]
    assert [len(parse_article_body(p.text)) for p in without_declaration] == [2, 2, 4]

    with_declaration = split_laws(DECLARED_ANNEX_TEXT, declared_rows, _annex_declaration())
    assert [(p.kind, p.number) for p in with_declaration] == [
        ("DECRETO LEGISLATIVO", "700"),
        ("LEY", "702"),
        ("DECRETO LEGISLATIVO", "700"),
        ("DECRETO SUPREMO", "701"),
        ("DECRETO LEGISLATIVO", "700"),
    ]
    assert [p.number_prefix for p in with_declaration] == ["PROM", None, None, None, None]


def test_three_fragments_of_the_same_law_give_one_row_with_all_the_articles():
    parts = split_laws(
        DECLARED_ANNEX_TEXT,
        identify_declared_laws(DECLARED_ANNEX_TEXT),
        _annex_declaration(),
    )

    groups = _group_by_identity(parts, ANNEX_DOC)

    assert [identity for identity, _ in groups] == [
        ("DECRETO LEGISLATIVO", "700"),
        ("LEY", "702"),
        ("DECRETO SUPREMO", "701"),
    ]
    assert [len(g) for _, g in groups] == [3, 1, 1]

    articles = _group_article_body(groups[0][1])
    numbers = [a.number for a in articles]
    assert numbers == ["PROM-1", "PROM-2", "I", "1", "2", "3"]
    assert len(numbers) == len(set(numbers)), "no puede haber un número repetido"
    assert [a.order for a in articles] == [0, 1, 2, 3, 4, 5]


def test_the_group_article_body_is_parsed_per_chunk_and_never_concatenated():
    parts = split_laws(
        DECLARED_ANNEX_TEXT,
        identify_declared_laws(DECLARED_ANNEX_TEXT),
        _annex_declaration(),
    )
    group = [p for p in parts if (p.kind, p.number) == ("DECRETO LEGISLATIVO", "700")]

    by_chunk = {a.number: a.text for a in _group_article_body(group)}
    glued = parse_article_body("".join(p.text for p in group))

    assert len(by_chunk["PROM-2"]) == 247
    concatenated = {a.number: [] for a in glued}
    for article in glued:
        concatenated[article.number].append(len(article.text))
    assert concatenated["2"] == [639, 70]
    winner = max(glued, key=lambda a: (a.number == "2", len(a.text)))
    assert winner.text.startswith("El presente decreto entra en vigencia")


def test_the_fragments_without_identity_are_not_grouped_together():
    parts = [
        ParsedLaw(kind="LEY", number="1", text="Artículo 1.- Uno.", beginning=0),
        ParsedLaw(kind="LEY", number="1", text="Artículo 2.- Dos.", beginning=100),
        ParsedLaw(kind=None, number=None, text="Artículo 1.- Anónimo.", beginning=200),
        ParsedLaw(kind=None, number=None, text="Artículo 1.- Otro anónimo.", beginning=300),
    ]

    groups = _group_by_identity(parts, 999)

    assert [identity for identity, _ in groups] == [
        ("LEY", "1"),
        ("NO IDENTIFICADA", "EP-999-2"),
        ("NO IDENTIFICADA", "EP-999-3"),
    ]
    assert [len(g) for _, g in groups] == [2, 1, 1]
    assert [g[0].beginning for _, g in groups] == [0, 200, 300]


def test_a_fragment_with_kind_and_without_number_is_not_an_identity_either():
    parts = [
        ParsedLaw(kind="LEY", number=None, text="Artículo 1.- Sin número.", beginning=0),
        ParsedLaw(kind=None, number="1", text="Artículo 1.- Sin tipo.", beginning=100),
    ]

    groups = _group_by_identity(parts, 999)

    assert [identity for identity, _ in groups] == [
        ("NO IDENTIFICADA", "EP-999-0"),
        ("NO IDENTIFICADA", "EP-999-1"),
    ]


def test_ingest_merges_the_three_chunks_in_one_row_without_a_collision(session, monkeypatch):
    result = _ingest_the_annex(
        session, monkeypatch, ["--ids", str(ANNEX_DOC)], declaration=_annex_declaration()
    )

    assert result.exit_code == 0, result.output
    laws = session.scalars(select(Law).order_by(Law.id)).all()
    assert [(n.kind, n.number) for n in laws] == [
        ("DECRETO LEGISLATIVO", "700"),
        ("LEY", "702"),
    ]
    assert sorted(a.number for a in laws[0].articles) == ["1", "2", "3", "I", "PROM-1", "PROM-2"]
    assert sorted(a.number for a in laws[1].articles) == ["1", "2"]
    assert laws[0].summary == "CODIGO DE PRUEBA"

    output = result.output
    assert "Normas identificadas:    2" in output
    assert "Normas NO identificadas: 0" in output
    assert "Artículos descartados por número duplicado: 0" in output
    assert "PIERDEN TEXTO, no está en el artículo que gana:              0" in output
    assert "Fragmentos sin artículos tras el parseo: 0" in output
    assert "Antecedentes declarados que no producen fila: 1" in output
    assert "doc 70: DECRETO SUPREMO 701 — su articulado propio no se parsea" in output
    assert (
        "Fragmentos fundidos por compartir identidad: 2 "
        "(2 explicados por una excepción declarada, 0 SIN explicar)" in output
    )
    assert (
        "Excepciones declaradas: 1; comprobadas en esta pasada: 1; "
        "NO comprobadas: 0; rotas: 0" in output
    )


def test_checked_counts_exceptions_and_not_parsed_documents(session, monkeypatch):
    result = _ingest_the_annex(
        session,
        monkeypatch,
        ["--ids", f"{ANNEX_DOC},1"],
        texts={
            ANNEX_DOC: DECLARED_ANNEX_TEXT,
            1: _law_document("31001", "01/01/2024", "Un documento sin declaración."),
        },
        declaration=_annex_declaration(),
    )

    assert result.exit_code == 0, result.output
    assert "Documentos ingeridos: 2" in result.output
    assert (
        "Excepciones declaradas: 1; comprobadas en esta pasada: 1; "
        "NO comprobadas: 0; rotas: 0" in result.output
    )


def test_the_report_says_when_it_did_not_check_an_exception(session, monkeypatch):
    declaration = _annex_declaration()

    first_row = _ingest_the_annex(
        session, monkeypatch, ["--ids", str(ANNEX_DOC)], declaration=declaration
    )
    assert first_row.exit_code == 0, first_row.output
    assert (
        "Excepciones declaradas: 1; comprobadas en esta pasada: 1; "
        "NO comprobadas: 0; rotas: 0" in first_row.output
    )

    second_row = _ingest_the_annex(
        session, monkeypatch, ["--ids", str(ANNEX_DOC)], declaration=declaration
    )

    assert second_row.exit_code == 0, second_row.output
    assert "Ya estaban ingeridos y se omitieron: 1" in second_row.output
    assert (
        "Excepciones declaradas: 1; comprobadas en esta pasada: 0; "
        "NO comprobadas: 1; rotas: 0" in second_row.output
    )
    assert f"id={ANNEX_DOC}: su documento no llegó al parseo en esta pasada" in second_row.output
    assert "excepción NO se ha comprobado" in second_row.output

    assert "De los 1 documentos recorridos, 1 llegaron al parseo" in first_row.output
    assert "Antecedentes declarados que no producen fila: 1" in first_row.output
    assert "Fragmentos fundidos por compartir identidad: 2 (2 explicados" in first_row.output

    assert "De los 1 documentos recorridos, 0 llegaron al parseo" in second_row.output
    assert "Antecedentes declarados que no producen fila: 0" in second_row.output
    assert "Fragmentos fundidos por compartir identidad: 0 (0 explicados" in second_row.output


def test_a_fragment_without_articles_or_declaration_does_not_ask_for_antecedents(
    session, monkeypatch
):
    without_article_body = (
        "ACTUALIZADA 01/01/2024\n"
        "NORMAS LEGALES ACTUALIZADAS\n"
        "LEY Nº 31009\n"
        "EL PRESIDENTE DE LA REPÚBLICA\n"
        "POR CUANTO:\n"
        "El Congreso ha dado la Ley siguiente.\n"
        "POR TANTO:\n"
        "Mando se publique y cumpla.\n"
    )

    result = _ingest_the_annex(
        session,
        monkeypatch,
        ["--ids", "72"],
        texts={72: without_article_body},
        declaration=_annex_declaration(),
    )

    assert result.exit_code == 0, result.output
    assert session.scalars(select(Law)).all() == []
    output = result.output
    assert "Fragmentos sin artículos tras el parseo: 1" in output
    assert "Antecedentes declarados que no producen fila: 0" in output


def test_the_declared_exceptions_are_counted_per_document_and_not_per_entry(session, monkeypatch):
    declaration = _annex_declaration()
    monkeypatch.setattr("leyes_pe.ingestion.antecedents.DECLARATIONS", (declaration, declaration))
    client = _ClientByDocument({ANNEX_DOC: DECLARED_ANNEX_TEXT})
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)
    monkeypatch.setattr("leyes_pe.cli._client", lambda: client)
    monkeypatch.setattr("leyes_pe.cli.extract_text", lambda content: content.decode("utf-8"))

    result = runner.invoke(app, ["ingerir", "--ids", str(ANNEX_DOC)])

    assert result.exit_code == 0, result.output
    assert (
        "Excepciones declaradas: 1; comprobadas en esta pasada: 1; "
        "NO comprobadas: 0; rotas: 0" in result.output
    )


def test_the_unchecked_notice_does_not_make_up_the_cause(session, monkeypatch):
    result = _ingest_the_annex(
        session,
        monkeypatch,
        ["--ids", str(ANNEX_DOC)],
        texts={},
        declaration=_annex_declaration(),
    )

    assert result.exit_code == 0, result.output
    assert "Ya estaban ingeridos y se omitieron: 0" in result.output
    assert (
        "Excepciones declaradas: 1; comprobadas en esta pasada: 0; "
        "NO comprobadas: 1; rotas: 0" in result.output
    )
    assert f"id={ANNEX_DOC}: su documento no llegó al parseo en esta pasada" in result.output
    assert f"id={ANNEX_DOC}: error " in result.output
    assert "El motivo, si el documento entró en el recorrido, está en su propia línea" in (
        result.output
    )
    assert "no entró en el alcance de esta pasada (ya ingerido" not in result.output


def test_the_prefix_turned_off_makes_numbers_clash_and_the_document_is_not_written(
    session, monkeypatch
):
    result = _ingest_the_annex(
        session,
        monkeypatch,
        ["--ids", str(ANNEX_DOC)],
        declaration=_annex_declaration(prefix=None, expected_ones=()),
    )

    assert result.exit_code == 1, result.output
    assert session.scalars(select(Law)).all() == []

    output = result.output
    assert "EXCEPCIÓN DECLARADA NO APLICABLE" in output
    assert "DECRETO LEGISLATIVO 700 tiene los números ['1', '2'] repetidos" in output
    assert (
        "Excepciones declaradas: 1; comprobadas en esta pasada: 0; "
        "NO comprobadas: 0; rotas: 1" in output
    )
    assert "EXCEPCIONES DECLARADAS QUE YA NO ENCAJAN" in output
    assert "FRAGMENTOS QUE COMPARTEN IDENTIDAD" not in output
    assert "consolidación: de sin marca a 2024-01-01" in output
    assert "la declaración decía: maqueta del anexo declarado" in output


class _ReconsolidatedClient(_ClientByDocument):
    def fetch_with_trace(self, url: str, force: bool = False) -> Download:
        download = super().fetch_with_trace(url, force)
        return Download(download.content, DownloadResult.DIFFERENT)


def test_the_reconsolidated_document_is_listed_even_if_its_exception_breaks(session, monkeypatch):
    monkeypatch.setattr(
        "leyes_pe.ingestion.antecedents.DECLARATIONS",
        (_annex_declaration(prefix=None, expected_ones=()),),
    )
    client = _ReconsolidatedClient({ANNEX_DOC: DECLARED_ANNEX_TEXT})
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)
    monkeypatch.setattr("leyes_pe.cli._client", lambda: client)
    monkeypatch.setattr("leyes_pe.cli.extract_text", lambda content: content.decode("utf-8"))

    result = runner.invoke(app, ["ingerir", "--ids", str(ANNEX_DOC)])

    assert result.exit_code == 1, result.output
    assert "se pidieron y vinieron DISTINTOS:                1" in result.output
    assert "Documentos cuyos bytes CAMBIARON desde la última descarga: 1" in result.output
    assert f"id={ANNEX_DOC}: consolidación sin marca -> 2024-01-01" in result.output


def test_the_antecedent_with_the_decomposed_accent_does_not_slip_a_row_in(session, monkeypatch):
    assert ANNEX_TEXT_DECOMPOSED_ACCENT != DECLARED_ANNEX_TEXT, "la trampa no ha tocado nada"
    assert PATTERN_ARTICLE.findall(_PROVISION_WITH_NFD_ACCENT) == []
    assert len(parse_article_body(_PROVISION_WITH_NFD_ACCENT)) == 1

    result = _ingest_the_annex(
        session,
        monkeypatch,
        ["--ids", str(ANNEX_DOC)],
        texts={ANNEX_DOC: ANNEX_TEXT_DECOMPOSED_ACCENT},
        declaration=_annex_declaration(),
    )

    assert result.exit_code == 1, result.output
    assert session.scalars(select(Law)).all() == []
    output = result.output
    assert "EXCEPCIÓN DECLARADA NO APLICABLE" in output
    assert "DECRETO SUPREMO 701 parsea 1 artículos propios y la declaración dice 0" in output
    assert "crudo y esto sobre el normalizado" in output


def test_the_seam_does_not_shout_at_the_document_that_fits(session, monkeypatch):
    result = _ingest_the_annex(
        session, monkeypatch, ["--ids", str(ANNEX_DOC)], declaration=_annex_declaration()
    )

    assert result.exit_code == 0, result.output
    assert "Antecedentes declarados que no producen fila: 1" in result.output


def test_a_declared_promulgation_that_does_not_appear_shouts():
    declaration = _annex_declaration(expected_ones=("PROM-1", "PROM-2", "PROM-3"))
    article_body = {
        ("DECRETO LEGISLATIVO", "700"): [
            ParsedArticle(number="PROM-1", text="Promúlgase.", order=0),
            ParsedArticle(number="PROM-2", text="Entra en vigencia.", order=1),
        ]
    }

    with pytest.raises(AntecedentNotApplicable, match=r"no trae \['PROM-3'\]"):
        _check_declared_consequence(declaration, article_body)


def test_a_host_without_any_group_shouts_instead_of_blowing_up_with_a_bare_error():
    with pytest.raises(AntecedentNotApplicable, match=r"no trae \['PROM-1', 'PROM-2'\]"):
        _check_declared_consequence(_annex_declaration(), {})


def test_a_parsing_error_takes_down_neither_the_pass_nor_the_report(session, monkeypatch):
    original = split_laws

    def bursts_on_the_middle_one(text, declared_rows, reproductions):
        if "31002" in text:
            raise ValueError("el parser se ha atragantado")
        return original(text, declared_rows, reproductions)

    monkeypatch.setattr("leyes_pe.cli.split_laws", bursts_on_the_middle_one)

    result, _client = _ingest_with_fake_corpus(session, monkeypatch, ["--ids", "1,2,3"])

    assert result.exit_code == 1, result.output
    output = result.output
    assert "id=2: ERROR AL PARSEAR, no se ingiere — el parser se ha atragantado" in output
    assert "Documentos ingeridos: 2" in output
    assert sorted(session.scalars(select(Law.number)).all()) == ["31001", "31003"]
    assert "Excepciones declaradas:" in output
    assert "Fragmentos fundidos por compartir identidad:" in output
    assert "DOCUMENTOS QUE EL PARSER NO SUPO PARSEAR" in output
    assert "id=2: ValueError: el parser se ha atragantado" in output
    assert "De los 3 documentos recorridos, 2 llegaron al parseo" in output


def test_a_declared_exception_without_declaration_does_not_blow_up_the_report(session, monkeypatch):
    def shouts_without_declaration(text, declared_rows, reproductions):
        assert reproductions is None, "el documento 1 no tiene declaración escrita"
        raise AntecedentNotApplicable("una guarda de compendio se ha relajado")

    monkeypatch.setattr("leyes_pe.cli.split_laws", shouts_without_declaration)

    result, _client = _ingest_with_fake_corpus(session, monkeypatch, ["--ids", "1"])

    assert result.exit_code == 1, result.output
    assert session.scalars(select(Law)).all() == []
    output = result.output
    assert "id=1: EXCEPCIÓN DECLARADA NO APLICABLE — una guarda de compendio se ha relajado" in (
        output
    )
    assert "la declaración decía: ninguna: la excepción salió de un documento SIN" in output


def test_a_merge_no_declaration_explains_is_not_written(session, monkeypatch):
    result = _ingest_the_annex(
        session,
        monkeypatch,
        ["--ids", str(SILENT_MERGE_DOC)],
        texts={SILENT_MERGE_DOC: SILENT_MERGE_TEXT},
        declaration=None,
    )

    assert result.exit_code == 1, result.output
    assert session.scalars(select(Law)).all() == []

    output = result.output
    assert "FUSIÓN SIN EXPLICAR, no se ingiere: ['LEY 702 en 3 fragmentos']" in output
    assert (
        "Excepciones declaradas: 0; comprobadas en esta pasada: 0; "
        "NO comprobadas: 0; rotas: 0" in output
    )
    assert (
        "Fragmentos fundidos por compartir identidad: 2 "
        "(0 explicados por una excepción declarada, 2 SIN explicar)" in output
    )
    assert "FRAGMENTOS QUE COMPARTEN IDENTIDAD Y NINGUNA DECLARACIÓN LO EXPLICA" in output
    assert "EXCEPCIONES DECLARADAS QUE YA NO ENCAJAN" not in output
    assert f"id={SILENT_MERGE_DOC}: LEY 702 en 3 fragmentos" in output


def test_ingest_ids_processes_exactly_the_given_ones(session, monkeypatch):
    result, client = _ingest_with_fake_corpus(session, monkeypatch, ["--ids", "1,3"])

    assert result.exit_code == 0, result.output
    assert client.asked_for == [1, 3], "el 2 y el 4 no se pidieron"
    numbers = session.scalars(select(Law.number).order_by(Law.id)).all()
    assert sorted(numbers) == ["31001", "31003"]


def test_ingest_ids_respects_the_given_order(session, monkeypatch):
    result, client = _ingest_with_fake_corpus(session, monkeypatch, ["--ids", "3,1,2"])

    assert result.exit_code == 0, result.output
    assert client.asked_for == [3, 1, 2]


def test_ingest_ids_ignores_duplicates_but_says_so(session, monkeypatch):
    result, client = _ingest_with_fake_corpus(session, monkeypatch, ["--ids", "1,3,1,3,1"])

    assert result.exit_code == 0, result.output
    assert client.asked_for == [1, 3], "cada id se descarga una sola vez"
    assert "duplicado" in result.output.lower()
    assert "3" in result.output


def test_ingest_ids_with_from_is_an_error(session, monkeypatch):
    result, client = _ingest_with_fake_corpus(
        session, monkeypatch, ["--ids", "1,3", "--desde", "1"]
    )

    assert result.exit_code != 0
    assert "--ids" in result.output and "--desde" in result.output
    assert client.asked_for == []
    assert session.scalar(select(func.count()).select_from(Law)) == 0


def test_ingest_ids_with_until_is_an_error(session, monkeypatch):
    result, client = _ingest_with_fake_corpus(
        session, monkeypatch, ["--ids", "1,3", "--hasta", "50"]
    )

    assert result.exit_code != 0
    assert "--ids" in result.output and "--hasta" in result.output
    assert client.asked_for == []


def test_ingest_ids_rejects_what_is_not_a_number(session, monkeypatch):
    result, client = _ingest_with_fake_corpus(session, monkeypatch, ["--ids", "1,mil,3"])

    assert result.exit_code != 0
    assert "mil" in result.output
    assert "Traceback" not in result.output
    assert client.asked_for == []


def test_ingest_without_ids_keeps_the_contiguous_range(session, monkeypatch):
    result, client = _ingest_with_fake_corpus(
        session, monkeypatch, ["--desde", "1", "--hasta", "3"]
    )

    assert result.exit_code == 0, result.output
    assert client.asked_for == [1, 2, 3]
    assert sorted(session.scalars(select(Law.number)).all()) == ["31001", "31002", "31003"]


def test_ingest_without_arguments_still_sweeps_1_to_50(session, monkeypatch):
    _, client = _ingest_with_fake_corpus(session, monkeypatch, [])

    assert client.asked_for == list(range(1, 51))


def _portal_with_versions(versions: dict[int, list[str]]):
    requested: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        external_id = int(str(request.url).rsplit("=", 1)[-1])
        requested.append(external_id)
        tail = versions[external_id]
        index = min(requested.count(external_id) - 1, len(tail) - 1)
        return httpx.Response(200, content=tail[index].encode("utf-8"))

    return handler, requested


def _with_portal(session, monkeypatch, tmp_path, versions: dict[int, list[str]]):
    handler, requested = _portal_with_versions(versions)
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)
    monkeypatch.setattr(
        "leyes_pe.cli._client",
        lambda: IngestionClient(
            cache_dir=tmp_path,
            rate_limit_sec=0.0,
            transport=httpx.MockTransport(handler),
        ),
    )
    monkeypatch.setattr("leyes_pe.cli.extract_text", lambda content: content.decode("utf-8"))
    return requested


def _account(output: str, label: str) -> int:
    for line in output.splitlines():
        if label in line:
            return int(line.rsplit(maxsplit=1)[-1])
    raise AssertionError(f"no aparece {label!r} en la salida:\n{output}")


def test_reingesting_without_forcing_the_download_requests_nothing_and_says_so(
    session, monkeypatch, tmp_path
):
    versions = {
        7: [
            _law_document("31007", "14/03/2019", "Redaccion consolidada en 2019."),
            _law_document("31007", "02/06/2024", "Redaccion consolidada en 2024."),
        ]
    }
    requested = _with_portal(session, monkeypatch, tmp_path, versions)

    assert runner.invoke(app, ["ingerir", "--ids", "7"]).exit_code == 0
    result = runner.invoke(app, ["ingerir", "--ids", "7", "--reingerir"])

    assert result.exit_code == 0, result.stdout
    assert requested == [7], "sin --forzar-descarga la segunda pasada NO vuelve a pedir nada"

    output = result.stdout
    assert _account(output, "no se volvieron a pedir") == 1
    assert _account(output, "vinieron IGUALES") == 0
    assert _account(output, "vinieron DISTINTOS") == 0
    assert "--forzar-descarga" in output
    law = session.scalar(select(Law).where(Law.number == "31007"))
    assert law.consolidation_date == date(2019, 3, 14)


def test_force_download_requests_again_and_says_the_law_was_reconsolidated(
    session, monkeypatch, tmp_path
):
    versions = {
        7: [
            _law_document("31007", "14/03/2019", "Redaccion consolidada en 2019."),
            _law_document("31007", "02/06/2024", "Redaccion consolidada en 2024."),
        ]
    }
    requested = _with_portal(session, monkeypatch, tmp_path, versions)

    assert runner.invoke(app, ["ingerir", "--ids", "7"]).exit_code == 0
    result = runner.invoke(app, ["ingerir", "--ids", "7", "--reingerir", "--forzar-descarga"])

    assert result.exit_code == 0, result.stdout
    assert requested == [7, 7], "con --forzar-descarga se vuelve a salir a la fuente"

    output = result.stdout
    assert _account(output, "no se volvieron a pedir") == 0
    assert _account(output, "vinieron DISTINTOS") == 1
    assert "2019-03-14" in output and "2024-06-02" in output

    law = session.scalar(select(Law).where(Law.number == "31007"))
    assert law.consolidation_date == date(2024, 6, 2)
    article = next(a for a in law.articles if a.number == "1")
    assert "2024" in article.text


def test_force_download_says_when_the_source_came_back_equal(session, monkeypatch, tmp_path):
    equal = _law_document("31007", "14/03/2019", "Redaccion consolidada en 2019.")
    requested = _with_portal(session, monkeypatch, tmp_path, {7: [equal, equal]})

    assert runner.invoke(app, ["ingerir", "--ids", "7"]).exit_code == 0
    result = runner.invoke(app, ["ingerir", "--ids", "7", "--reingerir", "--forzar-descarga"])

    assert result.exit_code == 0, result.stdout
    assert requested == [7, 7]
    output = result.stdout
    assert _account(output, "vinieron IGUALES") == 1
    assert _account(output, "vinieron DISTINTOS") == 0
    assert _account(output, "no se volvieron a pedir") == 0


def test_the_first_pass_does_not_claim_the_source_has_not_changed(session, monkeypatch, tmp_path):
    versions = {7: [_law_document("31007", "14/03/2019", "Primera descarga.")]}
    _with_portal(session, monkeypatch, tmp_path, versions)

    result = runner.invoke(app, ["ingerir", "--ids", "7"])

    assert result.exit_code == 0, result.stdout
    output = result.stdout
    assert _account(output, "se pidieron por primera vez") == 1
    assert _account(output, "vinieron IGUALES") == 0
    assert _account(output, "no se volvieron a pedir") == 0


def test_the_reingested_say_whether_they_come_from_the_source_or_the_cache(
    session, monkeypatch, tmp_path
):
    versions = {
        7: [
            _law_document("31007", "14/03/2019", "Uno."),
            _law_document("31007", "02/06/2024", "Dos."),
        ]
    }
    _with_portal(session, monkeypatch, tmp_path, versions)

    assert runner.invoke(app, ["ingerir", "--ids", "7"]).exit_code == 0

    from_cache = runner.invoke(app, ["ingerir", "--ids", "7", "--reingerir"])
    assert _account(from_cache.stdout, "reingeridas desde la caché") == 1
    assert _account(from_cache.stdout, "reingeridas desde la fuente") == 0

    from_source = runner.invoke(app, ["ingerir", "--ids", "7", "--reingerir", "--forzar-descarga"])
    assert _account(from_source.stdout, "reingeridas desde la fuente") == 1
    assert _account(from_source.stdout, "reingeridas desde la caché") == 0


def test_force_download_without_reingesting_warns_it_did_not_request_what_is_ingested(
    session, monkeypatch, tmp_path
):
    versions = {
        7: [
            _law_document("31007", "14/03/2019", "Uno."),
            _law_document("31007", "02/06/2024", "Dos."),
        ]
    }
    requested = _with_portal(session, monkeypatch, tmp_path, versions)

    assert runner.invoke(app, ["ingerir", "--ids", "7"]).exit_code == 0
    result = runner.invoke(app, ["ingerir", "--ids", "7", "--forzar-descarga"])

    assert result.exit_code == 0, result.stdout
    assert requested == [7], "no se volvió a pedir: el documento se omitió antes"
    assert "--reingerir" in result.stdout


def test_the_validity_output_survives_a_cp_1252_console(session, monkeypatch):
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)

    result = runner.invoke(app, ["vigencia"])

    assert result.exit_code == 0
    assert "Traceback" not in result.stdout
    result.stdout.encode("cp1252")


def _corpus_with_an_obsolete_relation(session):
    origin = Law(kind="LEY", number="30000", summary="Ley derogatoria")
    origin.articles.append(Article(number="1", text="Deroguese el articulo 12 de la Ley N° 26887."))
    destination = Law(kind="LEY", number="26887", summary="Ley General de Sociedades")
    destination.articles.extend(
        [
            Article(number="12", text="El capital social se expresa en soles."),
            Article(number="99", text="Este articulo esta vigente y nadie lo deroga."),
        ]
    )
    session.add_all([origin, destination])
    session.flush()

    by_number = {a.number: a for a in destination.articles}
    session.add(
        Relation(
            source_article_id=origin.articles[0].id,
            destination_article_id=by_number["99"].id,
            kind=RelationKind.REPEALS,
        )
    )
    session.flush()
    return origin, by_number


def test_validity_without_rebuild_keeps_the_existing_relations(session, monkeypatch):
    _, by_number = _corpus_with_an_obsolete_relation(session)
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)

    result = runner.invoke(app, ["vigencia"])

    assert result.exit_code == 0
    assert session.scalar(select(func.count()).select_from(Relation)) == 2
    session.refresh(by_number["99"])
    assert by_number["99"].status == ArticleStatus.REPEALED


def test_validity_warns_about_the_relations_the_text_no_longer_supports(session, monkeypatch):
    _corpus_with_an_obsolete_relation(session)
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)

    result = runner.invoke(app, ["vigencia"])

    assert result.exit_code == 0
    assert "el grafo tiene 1 relación que ya no sostiene" in result.stdout
    assert "--reconstruir" in result.stdout


def test_validity_does_not_warn_when_the_graph_is_up_to_date(session, monkeypatch):
    origin = Law(kind="LEY", number="30000", summary="Ley derogatoria")
    origin.articles.append(Article(number="1", text="Deroguese el articulo 12 de la Ley N° 26887."))
    destination = Law(kind="LEY", number="26887", summary="Ley General de Sociedades")
    destination.articles.append(Article(number="12", text="El capital social se expresa en soles."))
    session.add_all([origin, destination])
    session.flush()
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)

    runner.invoke(app, ["vigencia"])
    result = runner.invoke(app, ["vigencia"])

    assert result.exit_code == 0
    assert "--reconstruir" not in result.stdout


def test_validity_rebuild_leaves_only_what_the_text_supports(session, monkeypatch):
    _, by_number = _corpus_with_an_obsolete_relation(session)
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)

    result = runner.invoke(app, ["vigencia", "--reconstruir"])

    assert result.exit_code == 0
    relations = session.scalars(select(Relation)).all()
    assert len(relations) == 1
    assert relations[0].destination_article_id == by_number["12"].id

    session.refresh(by_number["12"])
    session.refresh(by_number["99"])
    assert by_number["12"].status == ArticleStatus.REPEALED
    assert by_number["99"].status == ArticleStatus.IN_FORCE


def test_validity_rebuild_says_how_many_relations_it_deletes(session, monkeypatch):
    _corpus_with_an_obsolete_relation(session)
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)

    runner.invoke(app, ["vigencia"])
    assert session.scalar(select(func.count()).select_from(Relation)) == 2

    result = runner.invoke(app, ["vigencia", "--reconstruir"])

    assert result.exit_code == 0
    assert "Se borra lo que había: 2 relaciones." in result.stdout
    assert "Relaciones escritas: 1 (borradas antes: 2)" in result.stdout
    assert session.scalar(select(func.count()).select_from(Relation)) == 1


def test_search_command_shows_results(session, monkeypatch):
    law = Law(kind="LEY", number="26887", summary="Ley General de Sociedades")
    law.articles.append(
        Article(number="1969", text="Aquel que por dolo o culpa causa un dano debe indemnizarlo.")
    )
    session.add(law)
    session.flush()

    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)

    result = runner.invoke(app, ["buscar", "indemnizar"])

    assert result.exit_code == 0
    assert "1969" in result.stdout
    assert "26887" in result.stdout


def test_status_command_summarizes_the_corpus(session, monkeypatch):
    law = Law(kind="LEY", number="26887", summary="Ley General de Sociedades")
    law.articles.extend(
        [
            Article(number="1", text="Vigente."),
            Article(number="2", text="Derogado.", status=ArticleStatus.REPEALED),
        ]
    )
    session.add(law)
    session.flush()

    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)

    result = runner.invoke(app, ["estado"])

    assert result.exit_code == 0
    assert "Normas: 1" in result.stdout
    assert "Artículos: 2" in result.stdout
    assert "derogado: 1" in result.stdout


def test_status_command_counts_what_has_no_provenance_seal(session, monkeypatch):
    law = Law(
        kind="LEY",
        number="26887",
        summary="Ley General de Sociedades",
        external_document_id=120099,
    )
    seal = {"documento": 120099, "grupo": 0, "mecanismo": "reparto_por_identidad"}
    law.articles.extend(
        [
            Article(number="1", text="Reingerido.", provenance=seal),
            Article(number="2", text="De antes del sello."),
        ]
    )
    session.add(law)
    session.flush()
    session.add_all(
        [
            CitedProvision(
                law_id=law.id,
                cited_number="45",
                text="a",
                order=0,
                partial=False,
                provenance=seal,
            ),
            CitedProvision(law_id=law.id, cited_number="46", text="b", order=1, partial=False),
        ]
    )
    session.flush()

    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)

    result = runner.invoke(app, ["estado"])

    assert result.exit_code == 0
    assert "Artículos sin procedencia (anteriores a la reingesta): 1" in result.stdout
    assert "Citas sin procedencia (de 2 citas conservadas): 1" in result.stdout


def test_status_command_prints_the_whole_census_of_text_surfaces(session, monkeypatch):
    law = Law(kind="LEY", number="26887", summary="Ley General de Sociedades")
    law.articles.extend(
        [Article(number="1", text="Vigente."), Article(number="2", text="Tambien.")]
    )
    session.add(law)
    session.flush()

    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)

    result = runner.invoke(app, ["estado"])

    assert result.exit_code == 0
    for table, column in TEXT_SURFACES:
        assert f"  {table}.{column}: " in result.stdout, f"falta {table}.{column} en el censo"
    assert "articulo.texto: 2 filas con texto" in result.stdout
    assert "norma.url_fuente: 0 filas con texto" in result.stdout


def test_unmigrated_database_says_what_to_do(session, monkeypatch):
    session.execute(sql_text("DROP TABLE relacion, articulo, norma CASCADE"))

    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)

    result = runner.invoke(app, ["estado"])

    assert result.exit_code == 1
    assert "alembic upgrade head" in result.stdout
    assert "Traceback" not in result.stdout


BODY_WITH_NOTE = (
    "El que mata a su cónyuge será reprimido con pena privativa de libertad.\n"
    "(*) Artículo modificado por el artículo 1 de la Ley N° 30819, publicada "
    "el 13 de julio de 2018."
)


def _law_with_notes(session, bodies: dict[str, str]) -> Law:
    law = Law(
        kind="LEY",
        number="30819",
        summary="Ley de prueba",
        text_status=TextStatus.AVAILABLE,
        articles=[
            Article(number=number, text=text, order=i)
            for i, (number, text) in enumerate(bodies.items())
        ],
    )
    session.add(law)
    session.flush()
    return law


def test_facts_attributes_the_note_to_the_article_containing_it(session, monkeypatch):
    law = _law_with_notes(
        session, {"107": "El que mata a otro por ferocidad.", "108": BODY_WITH_NOTE}
    )
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)

    result = runner.invoke(app, ["hechos"])

    assert result.exit_code == 0, result.stdout
    saved_ones = session.scalars(select(ValidityFact)).all()
    assert len(saved_ones) == 1
    fact = saved_ones[0]
    with_note = next(a for a in law.articles if a.number == "108")
    assert fact.article_id == with_note.id
    without_note = next(a for a in law.articles if a.number == "107")
    assert fact.article_id != without_note.id
    assert fact.action is ValidityAction.AMENDED
    assert fact.scope is FactScope.FULL_ARTICLE
    assert fact.source_law_kind == "LEY"
    assert fact.source_law_number == "30819"
    assert fact.date_value == date(2018, 7, 13)
    assert fact.note_text.startswith("(*) Artículo modificado")
    assert BODY_WITH_NOTE[fact.note_offset : fact.note_offset + 3] == "(*)"


def test_facts_touches_no_article_status(session, monkeypatch):
    _law_with_notes(session, {"107": BODY_WITH_NOTE})
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)

    runner.invoke(app, ["hechos"])

    statuses = {a.status for a in session.scalars(select(Article)).all()}
    assert statuses == {ArticleStatus.IN_FORCE}


def test_facts_repeated_does_not_duplicate_and_says_so(session, monkeypatch):
    _law_with_notes(session, {"107": BODY_WITH_NOTE})
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)

    first_row = runner.invoke(app, ["hechos"])
    second_row = runner.invoke(app, ["hechos"])

    assert "Hechos nuevos: 1    ya existentes: 0" in first_row.stdout
    assert "Hechos nuevos: 0    ya existentes: 1" in second_row.stdout
    assert session.scalar(select(func.count()).select_from(ValidityFact)) == 1


def test_facts_rebuild_removes_what_the_text_no_longer_supports(session, monkeypatch):
    law = _law_with_notes(session, {"107": BODY_WITH_NOTE})
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)
    runner.invoke(app, ["hechos"])

    law.articles[0].text = "El que mata a su cónyuge será reprimido."
    session.flush()
    result = runner.invoke(app, ["hechos", "--reconstruir"])

    assert "Se borra lo que había: 1 hechos" in result.stdout
    assert session.scalar(select(func.count()).select_from(ValidityFact)) == 0


def test_facts_keeps_the_condition_when_absorbing_a_repeated_note(session, monkeypatch):
    without_tail = "(*) Artículo derogado por el artículo 1 de la Ley N° 31568, publicada el 3 de mayo de 2023."
    with_tail = (
        "(*) Artículo derogado por el artículo 1 de la Ley N° 31568, publicada el 3 de mayo "
        "de 2023, el mismo que entrará en vigencia a los ciento ochenta días siguientes a la "
        "publicación de su Reglamento."
    )
    _law_with_notes(session, {"13": f"Texto del articulo.\n{without_tail}\n{with_tail}"})
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)

    result = runner.invoke(app, ["hechos"])

    assert "duplicados dentro del mismo artículo: 1" in result.stdout
    fact = session.scalars(select(ValidityFact)).one()
    assert fact.condition is not None
    assert "ciento ochenta días" in fact.condition


def test_facts_reports_the_counters_even_if_zero(session, monkeypatch):
    _law_with_notes(session, {"107": BODY_WITH_NOTE})
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)

    result = runner.invoke(app, ["hechos"])

    assert "Por accion: modificado 1, derogado 0, sustituido 0, incorporado 0, " in result.stdout
    assert "rectificado 0, otro 0" in result.stdout
    assert "Sin fecha: 0" in result.stdout
    assert "con condicion: 0" in result.stdout
    assert "inclasificables: 0 de 1" in result.stdout
    assert "la nota imprime una fecha que no se supo leer: 0" in result.stdout
    assert "no se ve ninguna fecha en el texto de la nota: 0" in result.stdout


NOTE_WITH_UNREADABLE_DATE = (
    "(*) Artículo incorporado por el artículo 6 de la Ley N° 30296, publi- "
    "cada el 31 de diciembre de 2014."
)
NOTE_WITHOUT_VISIBLE_DATE = (
    "(*) La Décima Disposición Final de la Ley N° 28194 fue derogada por la "
    "Única Disposición Derogatoria de la Ley N° 28562, Ley que autoriza "
    "Crédito Suplementario en el Presupuesto del Sector"
)


def test_facts_separates_the_unreadable_date_from_the_absent_one(session, monkeypatch):
    _law_with_notes(
        session,
        {
            "1": f"Texto del articulo uno.\n{NOTE_WITH_UNREADABLE_DATE}",
            "2": f"Texto del articulo dos.\n{NOTE_WITHOUT_VISIBLE_DATE}",
        },
    )
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)

    result = runner.invoke(app, ["hechos"])

    assert result.exit_code == 0, result.stdout
    assert "Sin fecha: 2" in result.stdout
    assert "la nota imprime una fecha que no se supo leer: 1" in result.stdout
    assert "no se ve ninguna fecha en el texto de la nota: 1" in result.stdout
    assert "la nota no la trae" not in result.stdout


BODY_WITH_REPEALING_NOTE = (
    "Texto del articulo que sigue en pie.\n"
    "(*) Artículo derogado por la única disposición complementaria derogatoria "
    "de la Ley N° 30201, publicada el 28 de mayo de 2014."
)


def test_validity_reports_the_applied_facts_and_the_discrepancies(session, monkeypatch):
    monkeypatch.setattr("leyes_pe.validity.graph.BRANCH_REPEALED_BY_NOTE", False)
    _law_with_notes(session, {"107": BODY_WITH_NOTE, "13": BODY_WITH_REPEALING_NOTE})
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)
    runner.invoke(app, ["hechos"])

    result = runner.invoke(app, ["vigencia"])

    assert result.exit_code == 0
    assert "Hechos declarados en las notas: 2 leídos" in result.stdout
    assert "aplicados:  modificado 1    derogado 0" in result.stdout
    assert "derogación con la rama apagada" in result.stdout
    assert "está APAGADA" in result.stdout
    articles = {a.number: a for a in session.scalars(select(Article)).all()}
    session.refresh(articles["107"])
    session.refresh(articles["13"])
    assert articles["107"].status == ArticleStatus.AMENDED
    assert articles["107"].in_force_from == date(2018, 7, 13)
    assert articles["13"].status == ArticleStatus.IN_FORCE


def test_validity_says_how_many_facts_could_differ(session, monkeypatch):
    _law_with_notes(session, {"107": BODY_WITH_NOTE})
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)
    runner.invoke(app, ["hechos"])

    result = runner.invoke(app, ["vigencia"])

    assert "discordancia declarado/atribuido" in result.stdout
    assert "solo 0 de 1 hechos traen número declarado" in result.stdout
    assert "NO significa que la atribución sea correcta" in result.stdout


def test_the_validity_output_with_facts_survives_a_cp_1252_console(session, monkeypatch):
    _law_with_notes(session, {"107": BODY_WITH_NOTE, "13": BODY_WITH_REPEALING_NOTE})
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)
    runner.invoke(app, ["hechos"])

    result = runner.invoke(app, ["vigencia"])

    assert result.exit_code == 0
    assert "Traceback" not in result.stdout
    result.stdout.encode("cp1252")


BODY_WITH_PLURAL_NOTE = (
    "Los vehículos deben portar el certificado correspondiente.”\n"
    "(*) Artículo modificado por el artículo 1 del Decreto Supremo "
    "N° 003-2014-MTC, publicado el 24 de abril de 2014.\n"
    "Artículos 118 y 119.- (*) Artículos derogados por el artículo 2 del "
    "Decreto Supremo Nº 040-2008-MTC, publicado el 18 de noviembre de 2008.\n"
)

BODY_WITH_LOST_MARKS = (
    "Firma del solicitante (*)\n"
    "(*) Artículo reubicado por el artículo 3 de la Ley N° 30819, publicada "
    "el 13 de julio de 2018.\n"
)


def test_facts_matches_the_marks_it_saw_with_those_it_read(session, monkeypatch):
    _law_with_notes(session, {"107": BODY_WITH_NOTE, "9": BODY_WITH_LOST_MARKS})
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)

    result = runner.invoke(app, ["hechos"])

    assert result.exit_code == 0
    assert "Marcas «(*)» vistas en el texto de los artículos: 3" in result.stdout
    assert "leídas como nota:                            1" in result.stdout
    assert "cuadre: 1 leídas + 2 no leídas = 3    CUADRA" in result.stdout
    assert "verbo fuera del mapa de participios            1" in result.stdout
    assert "sin forma de nota detrás de la marca           1" in result.stdout


def test_facts_says_the_unclassifiable_are_zero_by_construction(session, monkeypatch):
    _law_with_notes(session, {"9": BODY_WITH_LOST_MARKS})
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)

    result = runner.invoke(app, ["hechos"])

    assert "inclasificables = accion `otro`, y vale 0 **por construcción**" in result.stdout
    assert "Un cero aquí no mide nada." in result.stdout
    assert "verbos perdidos = 1 marcas" in result.stdout
    assert "Estas SÍ se descartan" in result.stdout
    assert "los más frecuentes: reubicado 1" in result.stdout


def test_facts_stores_the_ambit_that_gives_the_plural_note_away(session, monkeypatch):
    _law_with_notes(session, {"117": BODY_WITH_PLURAL_NOTE})
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)

    runner.invoke(app, ["hechos"])

    facts = {h.action: h for h in session.scalars(select(ValidityFact)).all()}
    assert facts[ValidityAction.AMENDED].ambit == "Artículo"
    plural = facts[ValidityAction.REPEALED]
    assert plural.ambit == "Artículos"
    assert plural.scope is FactScope.FULL_ARTICLE
    assert plural.condition is None
    assert plural.declared_article is None


ARTICLE_696_WITH_TWO_NOTES_FROM_ONE_ORIGIN = (
    "(*) Artículo derogado por la única disposición complementaria derogatoria "
    "del Decreto Legislativo N° 1069, publicado el 28 de junio de 2008.\n"
    "Subcapítulo 2 Ejecución de obligación de dar suma de dinero (*) "
    "Subcapítulo derogado por la única disposición complementaria derogatoria "
    "del Decreto Legislativo N° 1069, publicado el 28 de junio de 2008.\n"
)


def test_facts_keeps_both_notes_of_one_origin_with_different_scopes(session, monkeypatch):
    _law_with_notes(session, {"696": ARTICLE_696_WITH_TWO_NOTES_FROM_ONE_ORIGIN})
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)

    result = runner.invoke(app, ["hechos"])

    assert result.exit_code == 0, result.stdout
    saved_ones = session.scalars(select(ValidityFact)).all()
    assert len(saved_ones) == 2
    by_scope = {h.scope: h for h in saved_ones}
    assert by_scope[FactScope.FULL_ARTICLE].ambit == "Artículo"
    assert by_scope[FactScope.PARTIAL].ambit == "Subcapítulo"
    keys = {
        (h.article_id, h.action, h.source_law_kind, h.source_law_number, h.date_value)
        for h in saved_ones
    }
    assert len(keys) == 1

    runner.invoke(app, ["vigencia"])
    article = session.scalars(select(Article).where(Article.number == "696")).one()
    session.refresh(article)
    assert article.status is ArticleStatus.REPEALED


def test_status_says_how_many_repeals_its_zero_suppresses(session, monkeypatch):
    monkeypatch.setattr("leyes_pe.validity.graph.BRANCH_REPEALED_BY_NOTE", False)
    _law_with_notes(
        session,
        {"107": BODY_WITH_NOTE, "13": BODY_WITH_REPEALING_NOTE, "117": BODY_WITH_PLURAL_NOTE},
    )
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)
    runner.invoke(app, ["hechos"])
    runner.invoke(app, ["vigencia"])

    result = runner.invoke(app, ["estado"])

    assert result.exit_code == 0
    assert "derogado: 0" in result.stdout
    assert "NO dice «no hay derogaciones»: las notas declaran 2 derogaciones" in result.stdout
    assert "sujeto plural: la nota habla de OTROS artículos  1" in result.stdout
    assert "la rama `derogado` por nota, apagada             1" in result.stdout
    assert "nada: se aplicarían                              0" in result.stdout


def test_status_without_facts_does_not_fake_a_census(session, monkeypatch):
    _law_with_notes(session, {"107": BODY_WITH_NOTE})
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)

    result = runner.invoke(app, ["estado"])

    assert "No hay ninguna derogación declarada" in result.stdout
    assert "correr `leyes hechos`" in result.stdout


def test_the_status_output_survives_a_cp_1252_console(session, monkeypatch):
    _law_with_notes(session, {"13": BODY_WITH_REPEALING_NOTE})
    monkeypatch.setattr("leyes_pe.cli._open_session", lambda: session)
    runner.invoke(app, ["hechos"])

    result = runner.invoke(app, ["estado"])

    assert result.exit_code == 0
    assert "Traceback" not in result.stdout


def _document_without_declaration(mark: str, body: str) -> str:
    return (
        f"ACTUALIZADA {mark}\n"
        "\n"
        "TEXTO SIN IDENTIDAD DECLARADA\n"
        "\n"
        f"Artículo 1.- {body}\n"
        "\n"
        "Artículo 2.- Ámbito de aplicación de la ley.\n"
        "\n"
        "POR TANTO:\n"
        "Mando se publique y cumpla.\n"
    )


def _law_with_articles(session, kind: str, number: str, articles, doc: int = 7) -> Law:
    law = Law(
        kind=kind,
        number=number,
        summary="s",
        external_document_id=doc,
        text_status=TextStatus.AVAILABLE,
    )
    for order, (num, text) in enumerate(articles):
        law.articles.append(Article(number=num, text=text, order=order))
    session.add(law)
    session.flush()
    return law


def test_the_duplicated_orphan_identity_is_removed_on_reingesting(session, monkeypatch, tmp_path):
    versions = {
        7: [
            _document_without_declaration("14/03/2019", "Cuerpo del uno."),
            _law_document("31007", "14/03/2019", "Cuerpo del uno."),
        ]
    }
    _with_portal(session, monkeypatch, tmp_path, versions)

    assert runner.invoke(app, ["ingerir", "--ids", "7"]).exit_code == 0
    synthetic = session.scalar(select(Law).where(Law.kind == "NO IDENTIFICADA"))
    assert synthetic is not None, "la primera pasada tiene que dejar la identidad sintética"
    articles_before = session.scalar(select(func.count()).select_from(Article))

    result = runner.invoke(app, ["ingerir", "--ids", "7", "--reingerir", "--forzar-descarga"])

    assert result.exit_code == 0, result.stdout
    session.expire_all()
    assert session.scalar(select(Law).where(Law.kind == "LEY", Law.number == "31007"))
    assert (
        session.scalar(select(func.count()).select_from(Law).where(Law.kind == "NO IDENTIFICADA"))
        == 0
    )
    assert session.scalar(select(func.count()).select_from(Article)) == articles_before
    assert "se retiran" in result.stdout


def test_an_identity_whose_text_is_not_fully_duplicated_is_not_removed(session):
    from leyes_pe.cli import _classify_orphan_identities

    old = _law_with_articles(session, "NO IDENTIFICADA", "EP-7-0", [("1", "A"), ("2", "B")])
    new_row = _law_with_articles(session, "LEY", "31007", [("1", "A")])

    removable, kept = _classify_orphan_identities(session, [old], [new_row])

    assert removable == []
    assert len(kept) == 1
    assert "1 de sus 2" in kept[0].reason


def test_the_twin_is_sought_by_number_and_text_not_only_by_number(session):
    from leyes_pe.cli import _classify_orphan_identities

    old = _law_with_articles(session, "NO IDENTIFICADA", "EP-7-0", [("1", "Redacción vieja.")])
    new_row = _law_with_articles(session, "LEY", "31007", [("1", "Redacción nueva.")])

    removable, kept = _classify_orphan_identities(session, [old], [new_row])

    assert removable == []
    assert "1 de sus 1" in kept[0].reason


def test_an_identity_someone_created_a_relation_against_is_not_removed(session):
    from leyes_pe.cli import _classify_orphan_identities

    old = _law_with_articles(session, "NO IDENTIFICADA", "EP-7-0", [("1", "A")])
    new_row = _law_with_articles(session, "LEY", "31007", [("1", "A")])
    another = _law_with_articles(session, "LEY", "30000", [("1", "Derógase.")], doc=9)
    session.add(
        Relation(
            source_article_id=another.articles[0].id,
            destination_article_id=old.articles[0].id,
            kind=RelationKind.REPEALS,
        )
    )
    session.flush()

    removable, kept = _classify_orphan_identities(session, [old], [new_row])

    assert removable == []
    assert "relaci" in kept[0].reason


@pytest.mark.parametrize(
    "column,value",
    [
        ("grouping", "DERECHO REGISTRAL"),
        ("sector", "JUSTICIA"),
        ("publication_date", date(1996, 6, 27)),
    ],
)
def test_an_identity_bringing_spij_catalog_metadata_is_not_removed(session, column, value):
    from leyes_pe.cli import _classify_orphan_identities

    old = _law_with_articles(session, "LEY", "26639", [("1", "A")])
    setattr(old, column, value)
    new_row = _law_with_articles(session, "RESOLUCION", "039-2013-SUNARP/SN", [("1", "A")])
    session.flush()

    removable, kept = _classify_orphan_identities(session, [old], [new_row])

    assert removable == []
    assert "catálogo" in kept[0].reason


def test_an_identity_a_bill_hangs_from_is_not_removed(session):
    from leyes_pe.cli import _classify_orphan_identities
    from leyes_pe.db.models import Bill, BillLaw

    old = _law_with_articles(session, "NO IDENTIFICADA", "EP-7-0", [("1", "A")])
    new_row = _law_with_articles(session, "LEY", "31007", [("1", "A")])
    bill = Bill(number="PL-1", title="t")
    session.add(bill)
    session.flush()
    session.add(BillLaw(law_id=old.id, bill_id=bill.id))
    session.flush()

    removable, kept = _classify_orphan_identities(session, [old], [new_row])

    assert removable == []
    assert "norma_proyecto" in kept[0].reason


def test_a_citable_identity_is_not_swapped_for_one_that_is_not(session):
    from leyes_pe.cli import _classify_orphan_identities

    old = _law_with_articles(session, "LEY", "31007", [("1", "A")])
    new_row = _law_with_articles(session, "NO IDENTIFICADA", "EP-7-0", [("1", "A")])

    removable, kept = _classify_orphan_identities(session, [old], [new_row])

    assert removable == []
    assert "citable" in kept[0].reason


def test_an_identity_without_articles_is_not_removed_by_an_empty_comparison(session):
    from leyes_pe.cli import _classify_orphan_identities

    old = _law_with_articles(session, "NO IDENTIFICADA", "EP-7-0", [])
    new_row = _law_with_articles(session, "LEY", "31007", [("1", "A")])

    removable, kept = _classify_orphan_identities(session, [old], [new_row])

    assert removable == []
    assert "articulado" in kept[0].reason


def test_the_kept_orphan_is_still_said_out_loud(session, monkeypatch, tmp_path):
    compendium = (
        "ACTUALIZADA 14/03/2019\n\n"
        "TEXTO SIN IDENTIDAD DECLARADA\n\n"
        "Artículo 1.- Uno de la primera.\n\n"
        "LEY Nº 31007\n"
        "EL PRESIDENTE DE LA REPÚBLICA\n"
        "POR CUANTO:\n\n"
        "Artículo 1.- Uno de la segunda.\n\n"
        "POR TANTO:\nMando se publique y cumpla.\n"
    )
    versions = {7: [_document_without_declaration("14/03/2019", "Uno de la primera."), compendium]}
    _with_portal(session, monkeypatch, tmp_path, versions)

    assert runner.invoke(app, ["ingerir", "--ids", "7"]).exit_code == 0
    result = runner.invoke(app, ["ingerir", "--ids", "7", "--reingerir", "--forzar-descarga"])

    assert result.exit_code == 0, result.stdout
    session.expire_all()
    assert session.scalar(select(Law).where(Law.kind == "NO IDENTIFICADA")) is not None
    assert "quedan huérfanas" in result.stdout
    assert "ninguna identidad que este documento produce hoy tiene" in result.stdout
    assert "identidades viejas se retiran" not in result.stdout
    result.stdout.encode("cp1252")
