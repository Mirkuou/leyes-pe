from datetime import date, timedelta

import pytest
from sqlalchemy.exc import IntegrityError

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
from leyes_pe.validity import graph
from leyes_pe.validity.detector import LegalReference
from leyes_pe.validity.graph import recompute_statuses, resolve_references
from leyes_pe.validity.notes import extract_notes


def _create_law(session, kind, number, article_numbers):
    law = Law(kind=kind, number=number, summary=f"{kind} {number}")
    for n in article_numbers:
        law.articles.append(Article(number=n, text=f"Texto del articulo {n}."))
    session.add(law)
    session.flush()
    return law


def _reference(number, articles, scope, kind=RelationKind.REPEALS, law_kind="LEY"):
    return LegalReference(
        kind=kind,
        law_kind=law_kind,
        law_number=number,
        articles=articles,
        scope=scope,
        origin_text=f"clausula sobre {law_kind} {number}",
    )


def test_resolve_references_creates_relations(session):
    origin = _create_law(session, "LEY", "30000", ["1"])
    _create_law(session, "LEY", "26887", ["12"])

    references = [
        LegalReference(
            kind=RelationKind.REPEALS,
            law_kind="LEY",
            law_number="26887",
            articles=["12"],
            scope="articulos",
            origin_text="Deroguese el articulo 12 de la Ley 26887",
        )
    ]

    result = resolve_references(
        session, origin.articles[0], references, date_value=date(2013, 1, 1)
    )
    session.flush()

    assert result.created == 1
    relation = session.query(Relation).one()
    assert relation.kind == RelationKind.REPEALS


def test_resolve_references_declares_the_relations_the_text_supports(session):
    origin = _create_law(session, "LEY", "30000", ["1"])
    destination = _create_law(session, "LEY", "26887", ["12"])

    result = resolve_references(
        session, origin.articles[0], [_reference("26887", ["12"], "articulos")], date_value=None
    )

    assert result.supported == {
        (origin.articles[0].id, destination.articles[0].id, RelationKind.REPEALS)
    }


def test_the_supported_does_not_include_what_could_not_be_resolved(session):
    origin = _create_law(session, "LEY", "30000", ["1"])

    result = resolve_references(
        session, origin.articles[0], [_reference("99999", [], "norma_completa")], date_value=None
    )

    assert result.supported == set()
    assert result.absent_law == 1


def test_reference_to_a_nonexistent_law_is_ignored(session):
    origin = _create_law(session, "LEY", "30000", ["1"])

    references = [
        LegalReference(
            kind=RelationKind.REPEALS,
            law_kind="LEY",
            law_number="99999",
            articles=["1"],
            scope="articulos",
            origin_text="Deroguese el articulo 1 de la Ley 99999",
        )
    ]

    result = resolve_references(session, origin.articles[0], references, date_value=None)
    session.flush()

    assert result.created == 0


def test_repeal_of_a_whole_law_affects_all_articles(session):
    origin = _create_law(session, "LEY", "30000", ["1"])
    destination = _create_law(session, "LEY", "27444", ["1", "2", "3"])

    references = [
        LegalReference(
            kind=RelationKind.REPEALS,
            law_kind="LEY",
            law_number="27444",
            articles=[],
            scope="norma_completa",
            origin_text="Derogase la Ley 27444 en su integridad",
        )
    ]

    result = resolve_references(session, origin.articles[0], references, date_value=None)
    session.flush()
    recompute_statuses(session)
    session.flush()

    assert result.created == 3
    for article in destination.articles:
        session.refresh(article)
        assert article.status == ArticleStatus.REPEALED


def test_recomputing_marks_repealed_and_amended(session):
    origin = _create_law(session, "LEY", "30000", ["1", "2"])
    destination = _create_law(session, "LEY", "26887", ["12", "13", "14"])

    session.add_all(
        [
            Relation(
                source_article_id=origin.articles[0].id,
                destination_article_id=destination.articles[0].id,
                kind=RelationKind.REPEALS,
            ),
            Relation(
                source_article_id=origin.articles[1].id,
                destination_article_id=destination.articles[1].id,
                kind=RelationKind.AMENDS,
            ),
        ]
    )
    session.flush()

    recompute_statuses(session)
    session.flush()

    for article in destination.articles:
        session.refresh(article)
    assert destination.articles[0].status == ArticleStatus.REPEALED
    assert destination.articles[1].status == ArticleStatus.AMENDED
    assert destination.articles[2].status == ArticleStatus.IN_FORCE


def test_repeal_wins_over_amendment(session):
    origin = _create_law(session, "LEY", "30000", ["1", "2"])
    destination = _create_law(session, "LEY", "26887", ["12"])

    session.add_all(
        [
            Relation(
                source_article_id=origin.articles[0].id,
                destination_article_id=destination.articles[0].id,
                kind=RelationKind.AMENDS,
            ),
            Relation(
                source_article_id=origin.articles[1].id,
                destination_article_id=destination.articles[0].id,
                kind=RelationKind.REPEALS,
            ),
        ]
    )
    session.flush()

    recompute_statuses(session)
    session.flush()

    session.refresh(destination.articles[0])
    assert destination.articles[0].status == ArticleStatus.REPEALED


def test_recomputing_is_idempotent(session):
    origin = _create_law(session, "LEY", "30000", ["1"])
    destination = _create_law(session, "LEY", "26887", ["12"])
    session.add(
        Relation(
            source_article_id=origin.articles[0].id,
            destination_article_id=destination.articles[0].id,
            kind=RelationKind.REPEALS,
        )
    )
    session.flush()

    recompute_statuses(session)
    session.flush()
    recompute_statuses(session)
    session.flush()

    session.refresh(destination.articles[0])
    assert destination.articles[0].status == ArticleStatus.REPEALED


def test_repeal_with_future_date_does_not_hide_the_article(session):
    origin = _create_law(session, "LEY", "30000", ["1"])
    destination = _create_law(session, "LEY", "26887", ["12"])
    session.add(
        Relation(
            source_article_id=origin.articles[0].id,
            destination_article_id=destination.articles[0].id,
            kind=RelationKind.REPEALS,
            date_value=date(2099, 1, 1),
        )
    )
    session.flush()

    recompute_statuses(session)
    session.flush()

    session.refresh(destination.articles[0])
    assert destination.articles[0].status == ArticleStatus.IN_FORCE


def test_repeal_with_past_date_does_repeal(session):
    origin = _create_law(session, "LEY", "30000", ["1"])
    destination = _create_law(session, "LEY", "26887", ["12"])
    session.add(
        Relation(
            source_article_id=origin.articles[0].id,
            destination_article_id=destination.articles[0].id,
            kind=RelationKind.REPEALS,
            date_value=date(2010, 1, 1),
        )
    )
    session.flush()

    recompute_statuses(session)
    session.flush()

    session.refresh(destination.articles[0])
    assert destination.articles[0].status == ArticleStatus.REPEALED


def test_undated_repeal_does_repeal(session):
    origin = _create_law(session, "LEY", "30000", ["1"])
    destination = _create_law(session, "LEY", "26887", ["12"])
    session.add(
        Relation(
            source_article_id=origin.articles[0].id,
            destination_article_id=destination.articles[0].id,
            kind=RelationKind.REPEALS,
            date_value=None,
        )
    )
    session.flush()

    recompute_statuses(session)
    session.flush()

    session.refresh(destination.articles[0])
    assert destination.articles[0].status == ArticleStatus.REPEALED


def test_future_amendment_does_not_revive_an_already_effective_repeal(session):
    origin = _create_law(session, "LEY", "30000", ["1", "2"])
    destination = _create_law(session, "LEY", "26887", ["12"])
    session.add_all(
        [
            Relation(
                source_article_id=origin.articles[0].id,
                destination_article_id=destination.articles[0].id,
                kind=RelationKind.REPEALS,
                date_value=date(2010, 1, 1),
            ),
            Relation(
                source_article_id=origin.articles[1].id,
                destination_article_id=destination.articles[0].id,
                kind=RelationKind.AMENDS,
                date_value=date(2099, 1, 1),
            ),
        ]
    )
    session.flush()

    recompute_statuses(session)
    session.flush()

    session.refresh(destination.articles[0])
    assert destination.articles[0].status == ArticleStatus.REPEALED


def test_a_whole_law_does_not_repeal_itself(session):
    law = _create_law(session, "LEY", "30000", ["1", "2", "3"])

    result = resolve_references(
        session, law.articles[0], [_reference("30000", [], "norma_completa")], date_value=None
    )
    session.flush()

    assert result.created == 2
    destinations = {r.destination_article_id for r in session.query(Relation).all()}
    assert destinations == {law.articles[1].id, law.articles[2].id}


def test_the_schema_rejects_self_reference(session):
    law = _create_law(session, "LEY", "30000", ["1"])

    with pytest.raises(IntegrityError), session.begin_nested():
        session.add(
            Relation(
                source_article_id=law.articles[0].id,
                destination_article_id=law.articles[0].id,
                kind=RelationKind.REPEALS,
            )
        )
        session.flush()


def test_the_schema_rejects_duplicate_relations(session):
    origin = _create_law(session, "LEY", "30000", ["1"])
    destination = _create_law(session, "LEY", "26887", ["12"])

    def new_row():
        return Relation(
            source_article_id=origin.articles[0].id,
            destination_article_id=destination.articles[0].id,
            kind=RelationKind.REPEALS,
        )

    session.add(new_row())
    session.flush()

    with pytest.raises(IntegrityError), session.begin_nested():
        session.add(new_row())
        session.flush()


def test_resolve_references_twice_does_not_duplicate(session):
    origin = _create_law(session, "LEY", "30000", ["1"])
    _create_law(session, "LEY", "27444", ["1", "2", "3"])
    references = [_reference("27444", [], "norma_completa")]

    first_row = resolve_references(session, origin.articles[0], references, date_value=None)
    session.flush()
    second_row = resolve_references(session, origin.articles[0], references, date_value=None)
    session.flush()

    assert first_row.created == 3
    assert second_row.created == 0
    assert session.query(Relation).count() == 3


def test_repeated_references_in_the_same_call_do_not_duplicate(session):
    origin = _create_law(session, "LEY", "30000", ["1"])
    _create_law(session, "LEY", "26887", ["12"])
    reference = _reference("26887", ["12"], "articulos")

    result = resolve_references(
        session, origin.articles[0], [reference, reference], date_value=None
    )
    session.flush()

    assert result.created == 1
    assert session.query(Relation).count() == 1


def test_absent_law_is_counted_separately(session):
    origin = _create_law(session, "LEY", "30000", ["1"])

    result = resolve_references(
        session, origin.articles[0], [_reference("99999", ["12"], "articulos")], date_value=None
    )
    session.flush()

    assert result.created == 0
    assert result.absent_law == 1
    assert result.articles_not_found == 0


def test_article_not_found_is_counted_separately(session):
    origin = _create_law(session, "LEY", "30000", ["1"])
    _create_law(session, "LEY", "26887", ["12", "13"])

    result = resolve_references(
        session, origin.articles[0], [_reference("26887", ["999"], "articulos")], date_value=None
    )
    session.flush()

    assert result.created == 0
    assert result.absent_law == 0
    assert result.articles_not_found == 1


def test_partial_resolution_counts_what_was_created_and_lost(session):
    origin = _create_law(session, "LEY", "30000", ["1"])
    _create_law(session, "LEY", "26887", ["12", "13"])

    result = resolve_references(
        session,
        origin.articles[0],
        [_reference("26887", ["12", "999"], "articulos")],
        date_value=None,
    )
    session.flush()

    assert result.created == 1
    assert result.articles_not_found == 1


def test_the_law_kind_matches_without_accents_or_capitals(session):
    origin = _create_law(session, "LEY", "30000", ["1"])
    _create_law(session, "Resolución Legislativa", "26887", ["12"])

    result = resolve_references(
        session,
        origin.articles[0],
        [_reference("26887", ["12"], "articulos", law_kind="RESOLUCION LEGISLATIVA")],
        date_value=None,
    )
    session.flush()

    assert result.created == 1
    assert result.absent_law == 0


def test_the_law_number_matches_with_or_without_prefix(session):
    origin = _create_law(session, "LEY", "30000", ["1"])
    _create_law(session, "LEY", "Nº 31672", ["12"])

    result = resolve_references(
        session,
        origin.articles[0],
        [_reference("Nº 31672", ["12"], "articulos")],
        date_value=None,
    )
    session.flush()

    assert result.created == 1
    assert result.absent_law == 0


def test_recomputing_with_several_articles_in_each_status(session):
    origin = _create_law(session, "LEY", "30000", ["1", "2", "3", "4"])
    destination = _create_law(session, "LEY", "26887", ["10", "11", "12", "13", "14", "15"])

    session.add_all(
        [
            Relation(
                source_article_id=origin.articles[0].id,
                destination_article_id=destination.articles[0].id,
                kind=RelationKind.REPEALS,
            ),
            Relation(
                source_article_id=origin.articles[1].id,
                destination_article_id=destination.articles[1].id,
                kind=RelationKind.REPEALS,
            ),
            Relation(
                source_article_id=origin.articles[2].id,
                destination_article_id=destination.articles[2].id,
                kind=RelationKind.AMENDS,
            ),
            Relation(
                source_article_id=origin.articles[3].id,
                destination_article_id=destination.articles[3].id,
                kind=RelationKind.REPLACES,
            ),
        ]
    )
    session.flush()

    summary_report = recompute_statuses(session)
    session.flush()

    for article in destination.articles:
        session.refresh(article)
    statuses = [a.status for a in destination.articles]
    assert statuses == [
        ArticleStatus.REPEALED,
        ArticleStatus.REPEALED,
        ArticleStatus.AMENDED,
        ArticleStatus.AMENDED,
        ArticleStatus.IN_FORCE,
        ArticleStatus.IN_FORCE,
    ]
    assert summary_report["derogado"] == 2
    assert summary_report["modificado"] == 2
    assert summary_report["facts"] == 0


def test_law_without_ingested_text_is_counted_separately(session):
    origin = _create_law(session, "LEY", "30000", ["1"])
    _create_law(session, "LEY", "26887", [])

    result = resolve_references(
        session, origin.articles[0], [_reference("26887", [], "norma_completa")], date_value=None
    )
    session.flush()

    assert result.created == 0
    assert result.law_without_text == 1
    assert result.absent_law == 0
    assert result.articles_not_found == 0


def test_law_without_text_also_when_the_clause_cites_articles(session):
    origin = _create_law(session, "LEY", "30000", ["1"])
    _create_law(session, "LEY", "26887", [])

    result = resolve_references(
        session, origin.articles[0], [_reference("26887", ["12"], "articulos")], date_value=None
    )
    session.flush()

    assert result.created == 0
    assert result.law_without_text == 1
    assert result.articles_not_found == 0


def test_the_three_diagnoses_are_not_confused_with_each_other(session):
    origin = _create_law(session, "LEY", "30000", ["1"])
    _create_law(session, "LEY", "26887", ["12"])
    _create_law(session, "LEY", "27444", [])

    result = resolve_references(
        session,
        origin.articles[0],
        [
            _reference("26887", ["12"], "articulos"),
            _reference("26887", ["999"], "articulos", kind=RelationKind.AMENDS),
            _reference("27444", [], "norma_completa"),
            _reference("99999", ["1"], "articulos"),
        ],
        date_value=None,
    )
    session.flush()

    assert result.created == 1
    assert result.articles_not_found == 1
    assert result.law_without_text == 1
    assert result.absent_law == 1


def _fact(
    article,
    action,
    *,
    scope=FactScope.FULL_ARTICLE,
    ambit="Articulo",
    date_value=date(2018, 7, 13),
    origin_number="30819",
    declared_article=None,
    condition=None,
):
    return ValidityFact(
        article_id=article.id,
        action=action,
        scope=scope,
        ambit=ambit,
        source_law_kind="LEY",
        source_law_number=origin_number,
        date_value=date_value,
        note_text=f"(*) {ambit} {action.value} por el Articulo 1 de la Ley N {origin_number}.",
        note_offset=0,
        declared_article=declared_article,
        condition=condition,
    )


LOPJ_69_WITH_70_AND_71_INSIDE = (
    "(*) Artículo derogado por la tercera disposición final de la Ley "
    "Nº 27539, publicada el 25 de octubre de 2001.\n"
    "Artículos 70, 71.- (*) Artículos derogados por la séptima disposición "
    "final de la Ley Nº 29824, publicada el 3 de enero de 2012.\n"
)

TUO_138_THAT_NO_LONGER_HIDES_139_AND_140 = (
    "(*) Artículo derogado por el artículo 100 del Decreto Legislativo "
    "Nº 953, publicado el 5 de febrero de 2004.\n"
    "(200) Artículo 139.- RECLAMACIÓN CONTRA RESOLUCIONES DE DIVERSA "
    "NATURALEZA Para reclamar resoluciones de diversa naturaleza, el deudor "
    "tributario deberá interponer recursos independientes.\n"
    "(201) Artículo 140.- SUBSANACIÓN DE REQUISITOS DE ADMISIBILIDAD La "
    "Administración Tributaria notificará al reclamante para que subsane las "
    "omisiones que pudieran existir.\n"
)


ROW_117_WITH_BLOCK_118_AND_119_INSIDE = (
    "El titular del permiso está obligado a comunicar cualquier cambio.\n"
    "Artículos 118 y 119.- (*) Artículos derogados por el artículo 2 del "
    "Decreto Supremo Nº 040-2008-MTC, publicado el 18 de noviembre de 2008.\n"
)

ROW_108_WITH_THE_RANGE_109_TO_114_INSIDE = (
    "El armador está obligado a llevar a bordo el equipo del SISESAT.\n"
    "Artículos 109 al 114.- (*) Artículos derogados por el artículo 3 del "
    "Decreto Supremo N° 026-2003-PRODUCE, publicado el 13 de setiembre de "
    "2003.\n"
)

ROW_113_ALREADY_SPLIT = (
    "(*) Artículos derogados por el artículo 3 del Decreto Supremo "
    "N° 026-2003-PRODUCE, publicado el 13 de setiembre de 2003, que aprueba el "
    "Reglamento del Sistema de Seguimiento Satelital - SISESAT.\n"
)

ROW_SEVENTH_FINAL_PROVISION_THAT_IS_ITS_NOTE = (
    "(*) Disposición derogada por la primera disposición derogatoria del "
    "Decreto Legislativo Nº 1050, publicado el 27 de junio de 2008.\n"
)

ROW_49_THAT_IS_ITS_NOTE = (
    "(*) Capítulo y artículos derogados por la octava disposición transitoria "
    "complementaria, y final de la Ley N° 29459, publicada el 26 de noviembre "
    "de 2009.\n"
)

THIRD_ROW_THAT_SWALLOWS_NINE_PROVISIONS = (
    "Auxiliares de Educación Los Auxiliares de Educación se sujetan a lo "
    "dispuesto en el Decreto Legislativo N° 276.\n"
    "Cuarta: Instituciones educativas que mantienen convenios con el Estado La "
    "selección de los Directores se regirá además por los respectivos "
    "convenios.\n"
    "Quinta: Resoluciones nominales sobre escala magisterial Las instancias de "
    "gestión educativa descentralizada expedirán las resoluciones nominales.\n"
    "Décima: (*) Disposición derogada por la única disposición complementaria "
    "derogatoria del Decreto Supremo N° 019-2025-MINEDU, publicado el 29 de "
    "noviembre de 2025.\n"
    "Décima Primera: Adecuación de cargos anteriores a la Ley Todos los "
    "nombramientos serán adecuados a los cargos de las áreas de desempeño.\n"
)

ROW_149_THAT_KEEPS_A_BODY = (
    "Los funcionarios, servidores contratados y personal cesante de la entidad "
    "tendrán acceso a los programas de bienestar y/o incentivos en aquellos "
    "aspectos que correspondan.\n"
    "CAPÍTULOS XII Y XIII (*) Capítulos derogados por el inciso h) de la única "
    "disposición complementaria derogatoria del Reglamento General de la Ley "
    "N° 30057, Ley del Servicio Civil, aprobado por el Decreto Supremo "
    "N° 040-2014-PCM, publicado el 13 de junio de 2014.\n"
)


def test_amended_fact_marks_amended(session):
    law = _create_law(session, "LEY", "26887", ["12", "13"])
    session.add(_fact(law.articles[0], ValidityAction.AMENDED))
    session.flush()

    summary_report = recompute_statuses(session)
    session.flush()

    for article in law.articles:
        session.refresh(article)
    assert law.articles[0].status == ArticleStatus.AMENDED
    assert law.articles[1].status == ArticleStatus.IN_FORCE
    assert summary_report["facts_applied_amended"] == 1


def test_replaced_fact_marks_amended_too(session):
    law = _create_law(session, "LEY", "26887", ["12"])
    session.add(_fact(law.articles[0], ValidityAction.REPLACED))
    session.flush()

    recompute_statuses(session)
    session.flush()

    session.refresh(law.articles[0])
    assert law.articles[0].status == ArticleStatus.AMENDED


def test_fact_with_future_date_is_not_applied(session):
    law = _create_law(session, "LEY", "26887", ["12"])
    session.add(_fact(law.articles[0], ValidityAction.AMENDED, date_value=date(2099, 1, 1)))
    session.flush()

    summary_report = recompute_statuses(session)
    session.flush()

    session.refresh(law.articles[0])
    assert law.articles[0].status == ArticleStatus.IN_FORCE
    assert summary_report["facts_future"] == 1
    assert summary_report["facts_applied_amended"] == 0


def test_undated_fact_is_applied(session):
    law = _create_law(session, "LEY", "26887", ["12"])
    session.add(_fact(law.articles[0], ValidityAction.AMENDED, date_value=None))
    session.flush()

    recompute_statuses(session)
    session.flush()

    session.refresh(law.articles[0])
    assert law.articles[0].status == ArticleStatus.AMENDED
    assert law.articles[0].in_force_from is None


def test_repealed_beats_amended(session, monkeypatch):
    monkeypatch.setattr(graph, "BRANCH_REPEALED_BY_NOTE", True)
    law = _create_law(session, "LEY", "26887", ["12"])
    session.add_all(
        [
            _fact(law.articles[0], ValidityAction.AMENDED, origin_number="30819"),
            _fact(law.articles[0], ValidityAction.REPEALED, origin_number="31000"),
        ]
    )
    session.flush()

    recompute_statuses(session)
    session.flush()

    session.refresh(law.articles[0])
    assert law.articles[0].status == ArticleStatus.REPEALED


def test_a_later_fact_does_not_revive_a_repealed_one(session):
    origin = _create_law(session, "LEY", "30000", ["1"])
    destination = _create_law(session, "LEY", "26887", ["12"])
    session.add(
        Relation(
            source_article_id=origin.articles[0].id,
            destination_article_id=destination.articles[0].id,
            kind=RelationKind.REPEALS,
            date_value=date(2010, 1, 1),
        )
    )
    session.add(
        _fact(destination.articles[0], ValidityAction.AMENDED, date_value=date(2018, 7, 13))
    )
    session.flush()

    summary_report = recompute_statuses(session)
    session.flush()

    session.refresh(destination.articles[0])
    assert destination.articles[0].status == ArticleStatus.REPEALED
    assert destination.articles[0].in_force_from is None
    assert summary_report["facts_on_repealed"] == 1
    assert summary_report["facts_applied_amended"] == 0


def test_partial_never_repeals(session, monkeypatch):
    monkeypatch.setattr(graph, "BRANCH_REPEALED_BY_NOTE", True)
    law = _create_law(session, "LEY", "26887", ["12"])
    session.add(_fact(law.articles[0], ValidityAction.REPEALED, scope=FactScope.PARTIAL))
    session.flush()

    summary_report = recompute_statuses(session)
    session.flush()

    session.refresh(law.articles[0])
    assert law.articles[0].status == ArticleStatus.IN_FORCE
    assert summary_report["facts_repealed_partial"] == 1
    assert summary_report["derogado"] == 0


def test_a_pending_condition_never_repeals(session, monkeypatch):
    monkeypatch.setattr(graph, "BRANCH_REPEALED_BY_NOTE", True)
    law = _create_law(session, "LEY", "27157", ["13"])
    session.add(
        _fact(
            law.articles[0],
            ValidityAction.REPEALED,
            condition=(
                "entrara en vigencia a los ciento ochenta dias calendario siguientes "
                "a la publicacion de su Reglamento."
            ),
        )
    )
    session.flush()

    summary_report = recompute_statuses(session)
    session.flush()

    session.refresh(law.articles[0])
    assert law.articles[0].status == ArticleStatus.IN_FORCE
    assert summary_report["facts_repealed_conditioned"] == 1


def test_discrepancy_is_not_applied_and_is_counted(session, monkeypatch):
    monkeypatch.setattr(graph, "BRANCH_REPEALED_BY_NOTE", True)
    law = _create_law(session, "LEY", "26887", ["12"])
    session.add_all(
        [
            _fact(
                law.articles[0],
                ValidityAction.AMENDED,
                declared_article="13",
                origin_number="30819",
            ),
            _fact(
                law.articles[0],
                ValidityAction.REPEALED,
                declared_article="13",
                origin_number="31000",
            ),
        ]
    )
    session.flush()

    summary_report = recompute_statuses(session)
    session.flush()

    session.refresh(law.articles[0])
    assert law.articles[0].status == ArticleStatus.IN_FORCE
    assert summary_report["facts_discordant"] == 2
    assert summary_report["facts_with_declared_number"] == 2


def test_a_declared_number_that_matches_is_applied(session):
    law = _create_law(session, "LEY", "26887", ["12"])
    session.add(_fact(law.articles[0], ValidityAction.AMENDED, declared_article="12"))
    session.flush()

    summary_report = recompute_statuses(session)
    session.flush()

    session.refresh(law.articles[0])
    assert law.articles[0].status == ArticleStatus.AMENDED
    assert summary_report["facts_discordant"] == 0
    assert summary_report["facts_with_declared_number"] == 1


def test_zero_discrepancies_with_no_declared_number_asserts_nothing(session):
    law = _create_law(session, "LEY", "26887", ["12"])
    session.add(_fact(law.articles[0], ValidityAction.AMENDED, declared_article=None))
    session.flush()

    summary_report = recompute_statuses(session)

    assert summary_report["facts"] == 1
    assert summary_report["facts_discordant"] == 0
    assert summary_report["facts_with_declared_number"] == 0


def test_branch_off_repeals_none(session, monkeypatch):
    monkeypatch.setattr(graph, "BRANCH_REPEALED_BY_NOTE", False)
    law = _create_law(session, "LEY", "26887", ["12"])
    session.add(_fact(law.articles[0], ValidityAction.REPEALED))
    session.flush()

    summary_report = recompute_statuses(session)
    session.flush()

    session.refresh(law.articles[0])
    assert law.articles[0].status == ArticleStatus.IN_FORCE
    assert law.articles[0].in_force_until is None
    assert summary_report["derogado"] == 0
    assert summary_report["facts_repealed_branch_off"] == 1
    assert summary_report["facts_applied_repealed"] == 0


def test_the_branch_on_repeals_only_the_perfect_repeal(session, monkeypatch):
    monkeypatch.setattr(graph, "BRANCH_REPEALED_BY_NOTE", True)
    law = _create_law(session, "LEY", "26887", ["12", "13", "14"])
    law.articles.append(Article(number="117", text=ROW_117_WITH_BLOCK_118_AND_119_INSIDE))
    law.articles.append(Article(number="16", text=LOPJ_69_WITH_70_AND_71_INSIDE))
    session.flush()
    perfect, partial, conditional, plural, with_foreign = law.articles
    session.add_all(
        [
            _fact(perfect, ValidityAction.REPEALED, date_value=date(2014, 5, 28)),
            _fact(partial, ValidityAction.REPEALED, scope=FactScope.PARTIAL),
            _fact(
                conditional,
                ValidityAction.REPEALED,
                condition="entrará en vigencia a los ciento ochenta días",
            ),
            _fact(plural, ValidityAction.REPEALED, ambit="Articulos"),
            _fact(with_foreign, ValidityAction.REPEALED),
        ]
    )
    session.flush()

    summary_report = recompute_statuses(session)
    session.flush()

    for article in law.articles:
        session.refresh(article)
    assert perfect.status == ArticleStatus.REPEALED
    assert perfect.in_force_until == date(2014, 5, 28)
    rejected = (partial, conditional, plural, with_foreign)
    assert [a.status for a in rejected] == [ArticleStatus.IN_FORCE] * 4
    assert [a.in_force_until for a in rejected] == [None] * 4

    assert summary_report["derogado"] == 1
    assert summary_report["facts_applied_repealed"] == 1
    assert summary_report["facts_repealed_partial"] == 1
    assert summary_report["facts_repealed_conditioned"] == 1
    assert summary_report["facts_repealed_plural_subject"] == 1
    assert summary_report["facts_repealed_row_with_foreign_text"] == 1
    assert summary_report["facts_repealed_branch_off"] == 0
    assert sum(summary_report[key] for key in graph.FACT_COUNTERS) == summary_report["facts"] == 5


def test_the_plural_subject_repeal_does_not_repeal_if_the_block_is_still_unsplit(
    session, monkeypatch
):
    monkeypatch.setattr(graph, "BRANCH_REPEALED_BY_NOTE", True)
    law = Law(kind="DECRETO SUPREMO", number="016-2009-MTC", summary="Transporte")
    law.articles.append(Article(number="117", text=ROW_117_WITH_BLOCK_118_AND_119_INSIDE))
    session.add(law)
    session.flush()
    session.add(
        _fact(
            law.articles[0],
            ValidityAction.REPEALED,
            ambit="Artículos",
            date_value=date(2008, 11, 18),
        )
    )
    session.flush()

    summary_report = recompute_statuses(session)
    session.flush()

    session.refresh(law.articles[0])
    assert law.articles[0].status == ArticleStatus.IN_FORCE
    assert law.articles[0].in_force_until is None
    assert summary_report["derogado"] == 0
    assert summary_report["facts_discordant"] == 0
    assert summary_report["facts_repealed_plural_subject"] == 1


def test_the_plural_subject_repeal_does_repeal_when_ingestion_split_the_block(session, monkeypatch):
    monkeypatch.setattr(graph, "BRANCH_REPEALED_BY_NOTE", True)
    law = Law(kind="NO IDENTIFICADA", number="EP-51-2", summary="Pesca")
    law.articles.append(Article(number="113", text=ROW_113_ALREADY_SPLIT))
    session.add(law)
    session.flush()
    session.add(
        _fact(
            law.articles[0],
            ValidityAction.REPEALED,
            ambit="Artículos",
            date_value=date(2003, 9, 13),
        )
    )
    session.flush()

    summary_report = recompute_statuses(session)
    session.flush()

    session.refresh(law.articles[0])
    assert law.articles[0].status == ArticleStatus.REPEALED
    assert law.articles[0].in_force_until == date(2003, 9, 13)
    assert summary_report["facts_repealed_plural_subject"] == 0
    assert summary_report["facts_applied_repealed"] == 1


def test_the_split_plural_block_stops_braking_when_the_neighbors_have_a_row(session, monkeypatch):
    monkeypatch.setattr(graph, "BRANCH_REPEALED_BY_NOTE", True)
    law = Law(kind="DECRETO SUPREMO", number="016-2009-MTC", summary="Transporte")
    law.articles.append(Article(number="117", text=ROW_117_WITH_BLOCK_118_AND_119_INSIDE))
    law.articles.append(Article(number="118", text="Texto del articulo 118."))
    law.articles.append(Article(number="119", text="Texto del articulo 119."))
    session.add(law)
    session.flush()
    session.add(
        _fact(
            law.articles[0],
            ValidityAction.REPEALED,
            ambit="Artículos",
            date_value=date(2008, 11, 18),
        )
    )
    session.flush()

    summary_report = recompute_statuses(session)
    session.flush()

    session.refresh(law.articles[0])
    assert law.articles[0].status == ArticleStatus.REPEALED
    assert summary_report["facts_repealed_plural_subject"] == 0
    assert summary_report["facts_applied_repealed"] == 1


def test_the_plural_range_is_checked_whole_and_not_by_its_ends(session, monkeypatch):
    monkeypatch.setattr(graph, "BRANCH_REPEALED_BY_NOTE", True)
    law = Law(kind="NO IDENTIFICADA", number="EP-51-2", summary="Pesca")
    law.articles.append(Article(number="108", text=ROW_108_WITH_THE_RANGE_109_TO_114_INSIDE))
    law.articles.append(Article(number="109", text="Texto del articulo 109."))
    law.articles.append(Article(number="114", text="Texto del articulo 114."))
    session.add(law)
    session.flush()
    session.add(
        _fact(
            law.articles[0],
            ValidityAction.REPEALED,
            ambit="Artículos",
            date_value=date(2003, 9, 13),
        )
    )
    session.flush()

    risks = graph.RowRisks.from_the_database(session)
    assert law.articles[0].id not in risks.with_foreign_text
    assert law.articles[0].id in risks.with_plural_without_row

    summary_report = recompute_statuses(session)
    session.flush()

    session.refresh(law.articles[0])
    assert law.articles[0].status == ArticleStatus.IN_FORCE
    assert summary_report["facts_repealed_plural_subject"] == 1
    assert summary_report["facts_repealed_row_with_foreign_text"] == 0


def test_the_repealed_provision_repeals_its_row(session, monkeypatch):
    monkeypatch.setattr(graph, "BRANCH_REPEALED_BY_NOTE", True)
    law = Law(kind="LEY", number="27809", summary="Sistema concursal")
    law.articles.append(
        Article(number="DF-Sétima", text=ROW_SEVENTH_FINAL_PROVISION_THAT_IS_ITS_NOTE)
    )
    session.add(law)
    session.flush()
    session.add(
        _fact(
            law.articles[0],
            ValidityAction.REPEALED,
            ambit="Disposición",
            date_value=date(2008, 6, 27),
        )
    )
    session.flush()

    summary_report = recompute_statuses(session)
    session.flush()

    session.refresh(law.articles[0])
    assert law.articles[0].status == ArticleStatus.REPEALED
    assert summary_report["facts_repealed_partial"] == 0
    assert summary_report["facts_applied_repealed"] == 1


def test_the_row_swallowing_other_provisions_does_not_repeal(session, monkeypatch):
    monkeypatch.setattr(graph, "BRANCH_REPEALED_BY_NOTE", True)
    law = Law(kind="DECRETO SUPREMO", number="004-2013-ED", summary="Reforma Magisterial")
    law.articles.append(Article(number="DCF-Tercera", text=THIRD_ROW_THAT_SWALLOWS_NINE_PROVISIONS))
    session.add(law)
    session.flush()
    session.add(
        _fact(
            law.articles[0],
            ValidityAction.REPEALED,
            ambit="Disposición",
            date_value=date(2025, 11, 29),
        )
    )
    session.flush()

    summary_report = recompute_statuses(session)
    session.flush()

    session.refresh(law.articles[0])
    assert law.articles[0].status == ArticleStatus.IN_FORCE
    assert summary_report["facts_repealed_row_with_foreign_text"] == 1
    assert summary_report["facts_repealed_partial"] == 0
    assert summary_report["facts_repealed_plural_subject"] == 0
    assert summary_report["facts_applied_repealed"] == 0


def test_a_provision_with_its_own_row_inside_does_not_stop_the_repeal(session, monkeypatch):
    monkeypatch.setattr(graph, "BRANCH_REPEALED_BY_NOTE", True)
    law = Law(kind="DECRETO SUPREMO", number="004-2013-ED", summary="Reforma Magisterial")
    law.articles.append(Article(number="DCF-Tercera", text=THIRD_ROW_THAT_SWALLOWS_NINE_PROVISIONS))
    for ordinal in ("Cuarta", "Quinta", "Décima", "Décima Primera"):
        law.articles.append(Article(number=f"DCF-{ordinal}", text=f"Texto de la {ordinal}."))
    session.add(law)
    session.flush()
    session.add(
        _fact(
            law.articles[0],
            ValidityAction.REPEALED,
            ambit="Disposición",
            date_value=date(2025, 11, 29),
        )
    )
    session.flush()

    summary_report = recompute_statuses(session)
    session.flush()

    session.refresh(law.articles[0])
    assert law.articles[0].status == ArticleStatus.REPEALED
    assert summary_report["facts_repealed_row_with_foreign_text"] == 0
    assert summary_report["facts_applied_repealed"] == 1


def test_chapter_and_articles_repeals_its_row(session, monkeypatch):
    monkeypatch.setattr(graph, "BRANCH_REPEALED_BY_NOTE", True)
    law = Law(kind="LEY", number="26842", summary="Ley General de Salud")
    law.articles.append(Article(number="49", text=ROW_49_THAT_IS_ITS_NOTE))
    session.add(law)
    session.flush()
    session.add(
        _fact(
            law.articles[0],
            ValidityAction.REPEALED,
            scope=FactScope.CHAPTER_AND_ARTICLES,
            ambit="Capítulo y artículos",
            date_value=date(2009, 11, 26),
        )
    )
    session.flush()

    summary_report = recompute_statuses(session)
    session.flush()

    session.refresh(law.articles[0])
    assert law.articles[0].status == ArticleStatus.REPEALED
    assert summary_report["facts_repealed_partial"] == 0
    assert summary_report["facts_applied_repealed"] == 1


def test_bare_chapters_do_not_repeal_and_keep_their_body(session, monkeypatch):
    monkeypatch.setattr(graph, "BRANCH_REPEALED_BY_NOTE", True)
    law = Law(kind="DECRETO SUPREMO", number="005-90-PCM", summary="Carrera administrativa")
    law.articles.append(Article(number="149", text=ROW_149_THAT_KEEPS_A_BODY))
    session.add(law)
    session.flush()
    (note,) = extract_notes(ROW_149_THAT_KEEPS_A_BODY)
    assert note.action is ValidityAction.REPEALED
    session.add(
        _fact(
            law.articles[0],
            ValidityAction.REPEALED,
            scope=note.scope,
            ambit=note.ambit,
            date_value=date(2014, 6, 13),
        )
    )
    session.flush()

    summary_report = recompute_statuses(session)
    session.flush()

    session.refresh(law.articles[0])
    assert law.articles[0].status == ArticleStatus.IN_FORCE
    assert summary_report["facts_repealed_partial"] == 1
    assert summary_report["facts_applied_repealed"] == 0


def test_a_flawless_repeal_on_a_row_with_foreign_text_does_not_repeal(session, monkeypatch):
    monkeypatch.setattr(graph, "BRANCH_REPEALED_BY_NOTE", True)
    law = Law(kind="DECRETO SUPREMO", number="017-93-JUS", summary="LOPJ")
    law.articles.append(Article(number="69", text=LOPJ_69_WITH_70_AND_71_INSIDE))
    session.add(law)
    session.flush()
    session.add(_fact(law.articles[0], ValidityAction.REPEALED, date_value=date(2001, 10, 25)))
    session.flush()

    summary_report = recompute_statuses(session)
    session.flush()

    session.refresh(law.articles[0])
    assert law.articles[0].status == ArticleStatus.IN_FORCE
    assert law.articles[0].in_force_until is None
    assert summary_report["derogado"] == 0
    assert summary_report["facts_repealed_row_with_foreign_text"] == 1
    assert summary_report["facts_repealed_partial"] == 0
    assert summary_report["facts_repealed_conditioned"] == 0
    assert summary_report["facts_repealed_plural_subject"] == 0
    assert summary_report["facts_repealed_branch_off"] == 0
    assert summary_report["facts_discordant"] == 0
    assert sum(summary_report[key] for key in graph.FACT_COUNTERS) == summary_report["facts"] == 1


def test_the_row_stops_having_foreign_text_when_the_neighbor_has_its_own_record(
    session, monkeypatch
):
    monkeypatch.setattr(graph, "BRANCH_REPEALED_BY_NOTE", True)
    law = Law(kind="DECRETO SUPREMO", number="017-93-JUS", summary="LOPJ")
    law.articles.append(Article(number="69", text=LOPJ_69_WITH_70_AND_71_INSIDE))
    law.articles.append(Article(number="70", text="Texto del articulo 70."))
    law.articles.append(Article(number="71", text="Texto del articulo 71."))
    session.add(law)
    session.flush()
    session.add(_fact(law.articles[0], ValidityAction.REPEALED, date_value=date(2004, 2, 5)))
    session.flush()

    summary_report = recompute_statuses(session)
    session.flush()

    session.refresh(law.articles[0])
    assert law.articles[0].status == ArticleStatus.REPEALED
    assert law.articles[0].in_force_until == date(2004, 2, 5)
    assert summary_report["facts_repealed_row_with_foreign_text"] == 0
    assert summary_report["facts_applied_repealed"] == 1


def test_the_tuo_row_with_numbered_marker_no_longer_drags_anyone(session, monkeypatch):
    monkeypatch.setattr(graph, "BRANCH_REPEALED_BY_NOTE", True)
    law = Law(kind="DECRETO SUPREMO", number="133-2013-EF", summary="TUO")
    law.articles.append(Article(number="138", text=TUO_138_THAT_NO_LONGER_HIDES_139_AND_140))
    session.add(law)
    session.flush()
    session.add(_fact(law.articles[0], ValidityAction.REPEALED, date_value=date(2004, 2, 5)))
    session.flush()

    assert graph.RowRisks.from_the_database(session).with_foreign_text == frozenset()

    summary_report = recompute_statuses(session)
    session.flush()

    session.refresh(law.articles[0])
    assert law.articles[0].status == ArticleStatus.REPEALED
    assert summary_report["facts_repealed_row_with_foreign_text"] == 0
    assert summary_report["facts_applied_repealed"] == 1


def test_the_amendment_on_a_row_with_foreign_text_is_applied(session):
    law = Law(kind="DECRETO SUPREMO", number="017-93-JUS", summary="LOPJ")
    law.articles.append(Article(number="69", text=LOPJ_69_WITH_70_AND_71_INSIDE))
    session.add(law)
    session.flush()
    session.add(_fact(law.articles[0], ValidityAction.AMENDED))
    session.flush()

    summary_report = recompute_statuses(session)
    session.flush()

    session.refresh(law.articles[0])
    assert law.articles[0].status == ArticleStatus.AMENDED
    assert summary_report["facts_applied_amended"] == 1
    assert summary_report["facts_repealed_row_with_foreign_text"] == 0


def test_the_plural_subject_amendment_is_applied(session):
    law = _create_law(session, "LEY", "26887", ["12"])
    session.add(_fact(law.articles[0], ValidityAction.AMENDED, ambit="Artículos"))
    session.flush()

    summary_report = recompute_statuses(session)
    session.flush()

    session.refresh(law.articles[0])
    assert law.articles[0].status == ArticleStatus.AMENDED
    assert summary_report["facts_applied_amended"] == 1
    assert summary_report["facts_repealed_plural_subject"] == 0


def test_added_and_rectified_do_not_change_status(session):
    law = _create_law(session, "LEY", "26887", ["12", "13", "14"])
    session.add_all(
        [
            _fact(law.articles[0], ValidityAction.ADDED_BY_LAW),
            _fact(law.articles[1], ValidityAction.RECTIFIED),
            _fact(law.articles[2], ValidityAction.OTHER),
        ]
    )
    session.flush()

    summary_report = recompute_statuses(session)
    session.flush()

    for article in law.articles:
        session.refresh(article)
        assert article.status == ArticleStatus.IN_FORCE
        assert article.in_force_from is None
    assert summary_report["facts_informative"] == 3
    assert summary_report["modificado"] == 0


def test_recomputing_with_facts_is_idempotent(session, monkeypatch):
    monkeypatch.setattr(graph, "BRANCH_REPEALED_BY_NOTE", True)
    law = _create_law(session, "LEY", "26887", ["12", "13"])
    session.add_all(
        [
            _fact(law.articles[0], ValidityAction.AMENDED, date_value=date(2018, 7, 13)),
            _fact(law.articles[1], ValidityAction.REPEALED, date_value=date(2014, 5, 28)),
        ]
    )
    session.flush()

    first = recompute_statuses(session)
    session.flush()
    second = recompute_statuses(session)
    session.flush()

    for article in law.articles:
        session.refresh(article)
    assert first == second
    assert law.articles[0].status == ArticleStatus.AMENDED
    assert law.articles[0].in_force_from == date(2018, 7, 13)
    assert law.articles[1].status == ArticleStatus.REPEALED
    assert law.articles[1].in_force_until == date(2014, 5, 28)


def test_in_force_from_is_the_most_recent_applied(session):
    law = _create_law(session, "LEY", "26887", ["12"])
    session.add_all(
        [
            _fact(
                law.articles[0],
                ValidityAction.AMENDED,
                date_value=date(2010, 1, 1),
                origin_number="29000",
            ),
            _fact(
                law.articles[0],
                ValidityAction.AMENDED,
                date_value=date(2018, 7, 13),
                origin_number="30819",
            ),
            _fact(
                law.articles[0],
                ValidityAction.AMENDED,
                date_value=date(2099, 1, 1),
                origin_number="32000",
            ),
        ]
    )
    session.flush()

    recompute_statuses(session)
    session.flush()

    session.refresh(law.articles[0])
    assert law.articles[0].in_force_from == date(2018, 7, 13)


def test_in_force_until_is_the_earliest_repeal(session, monkeypatch):
    monkeypatch.setattr(graph, "BRANCH_REPEALED_BY_NOTE", True)
    law = _create_law(session, "LEY", "26887", ["12"])
    session.add_all(
        [
            _fact(
                law.articles[0],
                ValidityAction.REPEALED,
                date_value=date(2020, 3, 1),
                origin_number="31000",
            ),
            _fact(
                law.articles[0],
                ValidityAction.REPEALED,
                date_value=date(2014, 5, 28),
                origin_number="30201",
            ),
        ]
    )
    session.flush()

    recompute_statuses(session)
    session.flush()

    session.refresh(law.articles[0])
    assert law.articles[0].in_force_until == date(2014, 5, 28)


def test_the_derived_dates_are_recomputed_from_null(session):
    law = _create_law(session, "LEY", "26887", ["12"])
    law.articles[0].in_force_from = date(1999, 1, 1)
    law.articles[0].in_force_until = date(1999, 12, 31)
    law.articles[0].status = ArticleStatus.REPEALED
    session.flush()

    recompute_statuses(session)
    session.flush()

    session.refresh(law.articles[0])
    assert law.articles[0].status == ArticleStatus.IN_FORCE
    assert law.articles[0].in_force_from is None
    assert law.articles[0].in_force_until is None


def test_each_fact_falls_into_exactly_one_counter(session):
    law = _create_law(session, "LEY", "26887", ["12", "13", "14", "15"])
    tomorrow = date.today() + timedelta(days=1)  # noqa: DTZ011
    session.add_all(
        [
            _fact(law.articles[0], ValidityAction.AMENDED),
            _fact(law.articles[1], ValidityAction.REPEALED),
            _fact(law.articles[1], ValidityAction.ADDED_BY_LAW, origin_number="31000"),
            _fact(law.articles[2], ValidityAction.AMENDED, date_value=tomorrow),
            _fact(law.articles[2], ValidityAction.REPEALED, scope=FactScope.PARTIAL),
            _fact(law.articles[3], ValidityAction.REPEALED, condition="entrara en vigencia"),
            _fact(
                law.articles[3],
                ValidityAction.AMENDED,
                declared_article="99",
                origin_number="31500",
            ),
        ]
    )
    session.flush()

    summary_report = recompute_statuses(session)
    session.flush()

    assert summary_report["facts"] == 7
    assert sum(summary_report[key] for key in graph.FACT_COUNTERS) == summary_report["facts"]


def test_the_facts_of_an_article_dying_in_the_pass_are_counted(session, monkeypatch):
    monkeypatch.setattr(graph, "BRANCH_REPEALED_BY_NOTE", True)
    law = _create_law(session, "LEY", "26887", ["12"])
    session.add_all(
        [
            _fact(
                law.articles[0],
                ValidityAction.REPEALED,
                date_value=date(2014, 5, 28),
                origin_number="30201",
            ),
            _fact(
                law.articles[0],
                ValidityAction.AMENDED,
                date_value=date(2018, 7, 13),
                origin_number="30819",
            ),
        ]
    )
    session.flush()

    summary_report = recompute_statuses(session)
    session.flush()

    session.refresh(law.articles[0])
    assert law.articles[0].status == ArticleStatus.REPEALED
    assert law.articles[0].in_force_from is None
    assert law.articles[0].in_force_until == date(2014, 5, 28)

    assert summary_report["facts"] == 2
    assert summary_report["facts_applied_repealed"] == 1
    assert summary_report["facts_applied_amended"] == 0
    assert summary_report["facts_on_repealed"] == 1
    assert sum(summary_report[key] for key in graph.FACT_COUNTERS) == 2


def test_census_of_repeals_says_how_many_are_declared_and_what_stops_them(session, monkeypatch):
    monkeypatch.setattr(graph, "BRANCH_REPEALED_BY_NOTE", False)
    law = _create_law(session, "LEY", "26887", ["12", "13", "14"])
    law.articles.append(Article(number="117", text=ROW_117_WITH_BLOCK_118_AND_119_INSIDE))
    law.articles.append(Article(number="16", text=LOPJ_69_WITH_70_AND_71_INSIDE))
    session.flush()
    perfect, partial, conditional, plural, with_foreign = law.articles
    session.add_all(
        [
            _fact(perfect, ValidityAction.REPEALED),
            _fact(partial, ValidityAction.REPEALED, scope=FactScope.PARTIAL),
            _fact(conditional, ValidityAction.REPEALED, condition="entrará en vigencia"),
            _fact(plural, ValidityAction.REPEALED, ambit="Articulos"),
            _fact(with_foreign, ValidityAction.REPEALED),
            _fact(perfect, ValidityAction.AMENDED, origin_number="31000"),
        ]
    )
    session.flush()

    census = graph.census_repeals(session)

    assert census["declared_rows"] == 5
    assert census["facts_repealed_partial"] == 1
    assert census["facts_repealed_conditioned"] == 1
    assert census["facts_repealed_plural_subject"] == 1
    assert census["facts_repealed_row_with_foreign_text"] == 1
    assert census["facts_repealed_branch_off"] == 1
    assert census["applicable"] == 0


def test_census_of_repeals_with_the_branch_on_moves_the_figure(session, monkeypatch):
    monkeypatch.setattr(graph, "BRANCH_REPEALED_BY_NOTE", True)
    law = _create_law(session, "LEY", "26887", ["12"])
    law.articles.append(Article(number="117", text=ROW_117_WITH_BLOCK_118_AND_119_INSIDE))
    session.flush()
    session.add_all(
        [
            _fact(law.articles[0], ValidityAction.REPEALED),
            _fact(law.articles[1], ValidityAction.REPEALED, ambit="Articulos"),
        ]
    )
    session.flush()

    census = graph.census_repeals(session)

    assert census["applicable"] == 1
    assert census["facts_repealed_branch_off"] == 0
    assert census["facts_repealed_plural_subject"] == 1


def test_the_summary_brings_all_the_figures_even_if_zero(session):
    _create_law(session, "LEY", "26887", ["12"])

    summary_report = recompute_statuses(session)

    assert summary_report == {
        "derogado": 0,
        "modificado": 0,
        "facts": 0,
        "facts_with_declared_number": 0,
        "facts_applied_amended": 0,
        "facts_applied_repealed": 0,
        "facts_discordant": 0,
        "facts_future": 0,
        "facts_informative": 0,
        "facts_repealed_partial": 0,
        "facts_repealed_conditioned": 0,
        "facts_repealed_plural_subject": 0,
        "facts_repealed_row_with_foreign_text": 0,
        "facts_repealed_branch_off": 0,
        "facts_on_repealed": 0,
    }
