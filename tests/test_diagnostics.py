from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import text as sql_text
from sqlalchemy.exc import IntegrityError

from leyes_pe.db.models import (
    Article,
    ArticleEmbedding,
    ArticleStatus,
    CitedProvision,
    DiscardByClash,
    FactScope,
    Law,
    Relation,
    RelationKind,
    TextStatus,
    ValidityAction,
    ValidityFact,
)
from leyes_pe.diagnostics import (
    DISPROPORTIONATE_ARTICLE_BODY,
    TOKEN_ARTICLE_BODY,
    Baseline,
    Diagnostics,
    Invariant,
    Reference,
    UnreadableBaseline,
    Verdict,
    compare_with_the_database,
    database_invariants,
    diagnose,
    load_baseline,
    reference_values,
    schema_invariants,
    vector_alignment,
    write_baseline,
)
from leyes_pe.indexing import cited_laws
from leyes_pe.ingestion import antecedents
from leyes_pe.ingestion.antecedents import Antecedent, Host, Reproductions
from leyes_pe.normalization import normalize_law_kind, normalize_law_number

MODEL = "modelo-de-prueba/solo"
OTHER_MODEL = "modelo-descartado/ctx"


def _law(session, kind="LEY", number="1", status=TextStatus.AVAILABLE) -> Law:
    law = Law(kind=kind, number=number, summary="Una ley", text_status=status)
    session.add(law)
    session.flush()
    return law


def _article(session, law, number="1", text="El que mata a otro.") -> Article:
    article = Article(law_id=law.id, number=number, text=text)
    session.add(article)
    session.flush()
    return article


def _vector(value: float = 0.5) -> list[float]:
    from leyes_pe.db.models import VECTOR_DIMENSIONS

    v = [0.0] * VECTOR_DIMENSIONS
    v[int(value * 10) % VECTOR_DIMENSIONS] = 1.0
    return v


def _embed(session, article, model=MODEL, vector=None, fingerprint=None) -> None:
    from leyes_pe.retrieval.embeddings import Variant, embedded_fingerprint

    session.add(
        ArticleEmbedding(
            article_id=article.id,
            model=model,
            vector=_vector() if vector is None else vector,
            text_fingerprint=(
                embedded_fingerprint(article, Variant.ONLY) if fingerprint is None else fingerprint
            ),
        )
    )
    session.flush()


def _search(invariants: list[Invariant], name: str) -> Invariant:
    for invariant in invariants:
        if invariant.name == name:
            return invariant
    available = ", ".join(i.name for i in invariants)
    raise AssertionError(f"no existe el invariante {name!r}. Hay: {available}")


def _verdict(session, name: str) -> Verdict:
    return _search(database_invariants(session, MODEL), name).verdict


def test_an_article_without_vector_makes_the_coverage_fail(session):
    law = _law(session)
    with_vector = _article(session, law, "1")
    _article(session, law, "2")
    _embed(session, with_vector)

    invariant = _search(database_invariants(session, MODEL), "embeddings_del_modelo_activo")

    assert invariant.verdict is Verdict.IT_FAILS
    assert "2" in invariant.expected
    assert "1" in invariant.found


def test_coverage_passes_when_every_article_has_a_vector(session):
    law = _law(session)
    for number in ("1", "2"):
        _embed(session, _article(session, law, number))

    assert _verdict(session, "embeddings_del_modelo_activo") is Verdict.OK


def test_the_vectors_of_another_model_do_not_count_as_coverage(session):
    law = _law(session)
    article = _article(session, law)
    _embed(session, article, model=OTHER_MODEL)

    invariant = _search(database_invariants(session, MODEL), "embeddings_del_modelo_activo")

    assert invariant.verdict is Verdict.IT_FAILS
    assert MODEL in invariant.expected


def test_the_other_models_are_reported_even_if_coverage_is_fine(session):
    law = _law(session)
    article = _article(session, law)
    _embed(session, article)
    _embed(session, article, model=OTHER_MODEL)

    invariant = _search(database_invariants(session, MODEL), "embeddings_de_otros_modelos")

    assert invariant.verdict is Verdict.OK
    assert OTHER_MODEL in invariant.found


def test_a_null_vector_makes_the_vector_norm_fail(session):
    from leyes_pe.db.models import VECTOR_DIMENSIONS

    law = _law(session)
    _embed(session, _article(session, law), vector=[0.0] * VECTOR_DIMENSIONS)

    assert _verdict(session, "vectores_sin_norma_cero") is Verdict.IT_FAILS


def test_all_identical_vectors_make_the_collapse_fail(session):
    law = _law(session)
    for number in ("1", "2", "3"):
        _embed(session, _article(session, law, number), vector=_vector(0.1))

    assert _verdict(session, "vectores_no_colapsados") is Verdict.IT_FAILS


def test_different_vectors_do_not_make_the_collapse_fail(session):
    law = _law(session)
    for index, number in enumerate(("1", "2", "3")):
        _embed(session, _article(session, law, number), vector=_vector(index / 10 + 0.1))

    assert _verdict(session, "vectores_no_colapsados") is Verdict.OK


def test_a_fact_without_article_is_seen(session):
    law = _law(session)
    article = _article(session, law)
    session.execute(
        sql_text("ALTER TABLE hecho_vigencia DROP CONSTRAINT hecho_vigencia_articulo_id_fkey")
    )
    session.add(
        ValidityFact(
            article_id=article.id + 9999,
            action=ValidityAction.REPEALED,
            scope=FactScope.FULL_ARTICLE,
            ambit="Artículo",
            source_law_kind="LEY",
            source_law_number="2",
            note_text="(*) Artículo derogado por la Ley 2",
            note_offset=0,
        )
    )
    session.flush()

    assert _verdict(session, "hechos_con_articulo_existente") is Verdict.IT_FAILS


def test_a_self_referencing_relation_is_seen(session):
    law = _law(session)
    article = _article(session, law)
    session.execute(
        sql_text("ALTER TABLE relacion DROP CONSTRAINT ck_relacion_sin_autorreferencia")
    )
    session.add(
        Relation(
            source_article_id=article.id,
            destination_article_id=article.id,
            kind=RelationKind.REPEALS,
        )
    )
    session.flush()

    assert _verdict(session, "relaciones_sin_autorreferencia") is Verdict.IT_FAILS


def test_a_missing_constraint_is_named(session):
    session.execute(
        sql_text("ALTER TABLE relacion DROP CONSTRAINT ck_relacion_sin_autorreferencia")
    )

    invariant = _search(database_invariants(session, MODEL), "restricciones_de_integridad")

    assert invariant.verdict is Verdict.IT_FAILS
    assert "ck_relacion_sin_autorreferencia" in invariant.found


def test_the_expected_constraints_are_all_in_a_newly_created_database(session):
    assert _verdict(session, "restricciones_de_integridad") is Verdict.OK


CAPTION_NOT_EMPTY = "ck_articulo_epigrafe_no_vacio"


def _with_caption(session, law, caption, number="1") -> Article:
    article = Article(law_id=law.id, number=number, text="El que mata a otro.")
    article.caption = caption
    session.add(article)
    session.flush()
    return article


@pytest.mark.parametrize("caption", ["", "   "])
def test_a_blank_caption_is_rejected_by_the_database(session, caption):
    law = _law(session)

    with pytest.raises(IntegrityError) as error, session.begin_nested():
        _with_caption(session, law, caption)

    assert CAPTION_NOT_EMPTY in str(error.value)


def test_a_caption_with_blanks_around_is_accepted(session):
    law = _law(session)

    article = _with_caption(session, law, "  Prescripción adquisitiva  ")

    assert article.caption == "  Prescripción adquisitiva  "


def test_a_null_caption_is_accepted(session):
    law = _law(session)

    article = _with_caption(session, law, None)

    assert article.caption is None


def test_the_missing_caption_constraint_is_named(session):
    session.execute(sql_text(f"ALTER TABLE articulo DROP CONSTRAINT {CAPTION_NOT_EMPTY}"))

    invariant = _search(database_invariants(session, MODEL), "restricciones_de_integridad")

    assert invariant.verdict is Verdict.IT_FAILS
    assert CAPTION_NOT_EMPTY in invariant.found


CITATION_CONSTRAINTS = (
    "ck_citada_epigrafe_no_vacio",
    "ck_citada_origen_excluyente",
    "ck_citada_origen_textual_completo",
)


@pytest.mark.parametrize("constraint", CITATION_CONSTRAINTS)
def test_a_missing_citation_constraint_is_named(session, constraint):
    session.execute(sql_text(f"ALTER TABLE disposicion_citada DROP CONSTRAINT {constraint}"))

    invariant = _search(database_invariants(session, MODEL), "restricciones_de_integridad")

    assert invariant.verdict is Verdict.IT_FAILS
    assert constraint in invariant.found


DISCARD_CAPTION_NOT_EMPTY = "ck_descarte_epigrafe_no_vacio"


def test_the_missing_discard_caption_constraint_is_named(session):
    session.execute(
        sql_text(f"ALTER TABLE descarte_por_choque DROP CONSTRAINT {DISCARD_CAPTION_NOT_EMPTY}")
    )

    invariant = _search(database_invariants(session, MODEL), "restricciones_de_integridad")

    assert invariant.verdict is Verdict.IT_FAILS
    assert DISCARD_CAPTION_NOT_EMPTY in invariant.found


def test_a_repealed_one_without_evidence_fails(session):
    law = _law(session)
    article = _article(session, law)
    article.status = ArticleStatus.REPEALED
    session.flush()

    assert _verdict(session, "derogados_con_evidencia") is Verdict.IT_FAILS


def test_a_repealed_one_with_a_supporting_relation_passes(session):
    law = _law(session)
    origin = _article(session, law, "1")
    destination = _article(session, law, "2")
    destination.status = ArticleStatus.REPEALED
    session.add(
        Relation(
            source_article_id=origin.id,
            destination_article_id=destination.id,
            kind=RelationKind.REPEALS,
        )
    )
    session.flush()

    assert _verdict(session, "derogados_con_evidencia") is Verdict.OK


def test_a_repealed_one_supported_only_by_a_note_fails_with_the_branch_off(session, monkeypatch):
    from leyes_pe.validity import graph

    monkeypatch.setattr(graph, "BRANCH_REPEALED_BY_NOTE", False)
    law = _law(session)
    article = _article(session, law)
    article.status = ArticleStatus.REPEALED
    session.add(
        ValidityFact(
            article_id=article.id,
            action=ValidityAction.REPEALED,
            scope=FactScope.FULL_ARTICLE,
            ambit="Artículo",
            source_law_kind="LEY",
            source_law_number="2",
            note_text="(*) Artículo derogado por la Ley 2",
            note_offset=0,
        )
    )
    session.flush()

    assert _verdict(session, "derogados_con_evidencia") is Verdict.IT_FAILS


def test_that_same_repealed_one_passes_with_the_branch_on(session, monkeypatch):
    from leyes_pe.validity import graph

    monkeypatch.setattr(graph, "BRANCH_REPEALED_BY_NOTE", True)
    law = _law(session)
    article = _article(session, law)
    article.status = ArticleStatus.REPEALED
    session.add(
        ValidityFact(
            article_id=article.id,
            action=ValidityAction.REPEALED,
            scope=FactScope.FULL_ARTICLE,
            ambit="Artículo",
            source_law_kind="LEY",
            source_law_number="2",
            note_text="(*) Artículo derogado por la Ley 2",
            note_offset=0,
        )
    )
    session.flush()

    assert _verdict(session, "derogados_con_evidencia") is Verdict.OK


def test_an_amended_one_without_evidence_fails(session):
    law = _law(session)
    article = _article(session, law)
    article.status = ArticleStatus.AMENDED
    session.flush()

    assert _verdict(session, "modificados_con_evidencia") is Verdict.IT_FAILS


def test_until_date_filled_on_a_non_repealed_article_fails(session):
    law = _law(session)
    article = _article(session, law)
    article.in_force_until = date(2020, 1, 1)
    session.flush()

    assert _verdict(session, "fecha_hasta_implica_derogado") is Verdict.IT_FAILS


def test_from_date_filled_on_an_in_force_article_fails(session):
    law = _law(session)
    article = _article(session, law)
    article.in_force_from = date(2020, 1, 1)
    session.flush()

    assert _verdict(session, "fecha_desde_implica_no_vigente") is Verdict.IT_FAILS


def _repeal(
    article,
    *,
    ambit="Artículo",
    scope=FactScope.FULL_ARTICLE,
    origin="27102",
    **extra,
):
    return ValidityFact(
        article_id=article.id,
        action=ValidityAction.REPEALED,
        scope=scope,
        ambit=ambit,
        source_law_kind="LEY",
        source_law_number=origin,
        note_text=f"(*) Artículo derogado por el artículo 11 de la Ley N° {origin}",
        note_offset=0,
        **extra,
    )


STATUTE_26702_109 = (
    "(*) Artículos derogados por el artículo 11 de la Ley N° 27102, publicada el 6 de mayo de 1999."
)

MTC_016_2009_DCT_TENTH = (
    "(*) Derogada por la segunda disposición complementaria derogatoria del "
    "Decreto Supremo N° 007-2016-MTC, publicado el 23 de junio de 2016"
)

TUO_138_THAT_IS_ITS_NOTE = (
    "(*) Artículo derogado por el artículo 100 del Decreto Legislativo "
    "Nº 953, publicado el 5 de febrero de 2004."
)

ARTICLE_WITH_LIVE_BODY = (
    "Requisitos del postor. El postor acredita solvencia economica ante el "
    "comite de seleccion. (*) Numeral 5.2 derogado por el artículo 3 de la "
    "Ley N° 30225, publicada el 11 de julio de 2014."
)


def test_an_applicable_repeal_on_an_in_force_article_fails(session):
    law = _law(session, "LEY", "26702")
    article = _article(session, law, "109", text="El que administra fondos ajenos.")
    session.add(_repeal(article))
    session.flush()

    assert _verdict(session, "estado_refleja_los_hechos") is Verdict.IT_FAILS


def test_that_same_repeal_with_the_status_up_to_date_passes(session):
    law = _law(session, "LEY", "26702")
    article = _article(session, law, "109", text="El que administra fondos ajenos.")
    article.status = ArticleStatus.REPEALED
    session.add(_repeal(article))
    session.flush()

    assert _verdict(session, "estado_refleja_los_hechos") is Verdict.OK


def test_the_applicable_repeal_names_the_article_and_not_only_the_total(session):
    law = _law(session, "LEY", "26702")
    article = _article(session, law, "109", text="El que administra fondos ajenos.")
    session.add(_repeal(article))
    session.flush()

    invariant = _search(database_invariants(session, MODEL), "estado_refleja_los_hechos")

    assert "LEY 26702 art. 109" in invariant.found
    assert f"id {article.id}" in invariant.found


def test_a_repeal_with_vacatio_legis_is_not_a_violation(session):
    law = _law(session, "LEY", "26702")
    article = _article(session, law, "109", text="El que administra fondos ajenos.")
    session.add(_repeal(article, date_value=date(2099, 1, 1)))
    session.flush()

    assert _verdict(session, "estado_refleja_los_hechos") is Verdict.OK


def test_a_repeal_whose_declared_number_differs_is_not_a_violation(session):
    law = _law(session, "LEY", "26702")
    article = _article(session, law, "109", text="El que administra fondos ajenos.")
    session.add(_repeal(article, declared_article="13"))
    session.flush()

    assert _verdict(session, "estado_refleja_los_hechos") is Verdict.OK


def test_with_the_branch_off_a_note_does_not_repeal_and_there_is_no_violation(session, monkeypatch):
    from leyes_pe.validity import graph

    monkeypatch.setattr(graph, "BRANCH_REPEALED_BY_NOTE", False)
    law = _law(session, "DECRETO SUPREMO", "133-2013-EF")
    article = _article(session, law, "138", text=TUO_138_THAT_IS_ITS_NOTE)
    session.add(_repeal(article))
    session.flush()

    assert _verdict(session, "estado_refleja_los_hechos") is Verdict.OK
    assert _verdict(session, "derogacion_rechazada_protege_texto") is Verdict.OK


def test_that_same_note_with_the_branch_on_is_a_violation(session, monkeypatch):
    from leyes_pe.validity import graph

    monkeypatch.setattr(graph, "BRANCH_REPEALED_BY_NOTE", True)
    law = _law(session, "DECRETO SUPREMO", "133-2013-EF")
    article = _article(session, law, "138", text=TUO_138_THAT_IS_ITS_NOTE)
    session.add(_repeal(article))
    session.flush()

    assert _verdict(session, "estado_refleja_los_hechos") is Verdict.IT_FAILS


def test_the_name_of_the_branch_cause_is_the_one_the_graph_uses():
    from leyes_pe.diagnostics import BRANCH_OFF_CAUSE
    from leyes_pe.validity import graph

    assert BRANCH_OFF_CAUSE in graph.FACT_COUNTERS


def test_the_plural_note_on_its_own_row_changes_invariant(session):
    law = _law(session, "LEY", "26702")
    article = _article(session, law, "109", text=STATUTE_26702_109)
    session.add(_repeal(article, ambit="Artículos"))
    session.flush()

    invariant = _search(database_invariants(session, MODEL), "estado_refleja_los_hechos")

    assert invariant.verdict is Verdict.IT_FAILS
    assert "LEY 26702 art. 109" in invariant.found
    assert _verdict(session, "derogacion_rechazada_protege_texto") is Verdict.OK


def test_an_article_that_is_only_its_note_with_empty_ambit_fails(session):
    law = _law(session, "DECRETO SUPREMO", "016-2009-MTC")
    article = _article(session, law, "DCT-Décima", text=MTC_016_2009_DCT_TENTH)
    session.add(_repeal(article, ambit="", scope=FactScope.PARTIAL))
    session.flush()

    assert _verdict(session, "derogacion_rechazada_protege_texto") is Verdict.IT_FAILS


def test_a_rejection_on_an_article_with_body_is_not_a_violation(session):
    law = _law(session, "LEY", "30225")
    article = _article(session, law, "5", text=ARTICLE_WITH_LIVE_BODY)
    session.add(_repeal(article, ambit="Numeral 5.2", scope=FactScope.PARTIAL))
    session.flush()

    assert _verdict(session, "derogacion_rechazada_protege_texto") is Verdict.OK


def test_a_rejection_on_a_row_dragging_in_force_articles_is_not_a_violation(session):
    law = _law(session, "DECRETO SUPREMO", "017-93-JUS")
    article = _article(
        session,
        law,
        "69",
        text=(
            "(*) Artículo derogado por la tercera disposición final de la Ley "
            "Nº 27539, publicada el 25 de octubre de 2001.\n"
            "Artículos 70, 71.-\n"
            "1. Los Vocales Supremos integran las Salas Especializadas de la Corte "
            "Suprema y se turnan conforme al reglamento.\n"
        ),
    )
    session.add(_repeal(article))
    session.flush()

    assert _verdict(session, "derogacion_rechazada_protege_texto") is Verdict.OK
    assert _verdict(session, "estado_refleja_los_hechos") is Verdict.OK


def test_a_row_dragging_only_foreign_notes_is_a_violation(session):
    law = _law(session, "DECRETO SUPREMO", "017-93-JUS")
    article = _article(
        session,
        law,
        "69",
        text=(
            "(*) Artículo derogado por la tercera disposición final de la Ley "
            "Nº 27539, publicada el 25 de octubre de 2001.\n"
            "Artículos 70, 71.- (*) Artículos derogados por la séptima disposición "
            "final de la Ley Nº 29824, publicada el 3 de enero de 2012.\n"
        ),
    )
    session.add(_repeal(article))
    session.flush()

    assert _verdict(session, "derogacion_rechazada_protege_texto") is Verdict.IT_FAILS


def test_a_rest_of_only_invisibles_counts_as_nothing(session):
    law = _law(session, "DECRETO SUPREMO", "016-2009-MTC")
    article = _article(session, law, "DCT-Décima", text=chr(0x200B) + MTC_016_2009_DCT_TENTH)
    session.add(_repeal(article, ambit="", scope=FactScope.PARTIAL))
    session.flush()

    assert _verdict(session, "derogacion_rechazada_protege_texto") is Verdict.IT_FAILS


def test_an_article_with_both_classes_of_repeal_falls_into_only_one(session):
    law = _law(session, "DECRETO SUPREMO", "017-93-JUS")
    article = _article(
        session,
        law,
        "69",
        text=(
            "(*) Artículo derogado por la tercera disposición final de la Ley "
            "Nº 27539, publicada el 25 de octubre de 2001.\n"
            "Artículos 70, 71.- (*) Artículos derogados por la séptima disposición "
            "final de la Ley Nº 29824, publicada el 3 de enero de 2012.\n"
        ),
    )
    _article(session, law, "70", text="Los Vocales Supremos son nombrados por ley.")
    _article(session, law, "71", text="El turno se rige por el reglamento.")
    session.add(_repeal(article, origin="27539"))
    session.add(_repeal(article, ambit="Artículos", origin="29824"))
    session.flush()

    assert _verdict(session, "estado_refleja_los_hechos") is Verdict.IT_FAILS
    assert _verdict(session, "derogacion_rechazada_protege_texto") is Verdict.OK


def test_a_repeals_relation_on_an_in_force_article_fails(session):
    law = _law(session)
    origin = _article(session, law, "1")
    destination = _article(session, law, "2")
    session.add(
        Relation(
            source_article_id=origin.id,
            destination_article_id=destination.id,
            kind=RelationKind.REPEALS,
            date_value=date(2001, 10, 25),
        )
    )
    session.flush()

    invariant = _search(database_invariants(session, MODEL), "estado_refleja_las_relaciones")

    assert invariant.verdict is Verdict.IT_FAILS
    assert f"id {destination.id}" in invariant.found


def test_a_repeals_relation_with_future_date_is_not_a_violation(session):
    law = _law(session)
    origin = _article(session, law, "1")
    destination = _article(session, law, "2")
    session.add(
        Relation(
            source_article_id=origin.id,
            destination_article_id=destination.id,
            kind=RelationKind.REPEALS,
            date_value=date(2099, 1, 1),
        )
    )
    session.flush()

    assert _verdict(session, "estado_refleja_las_relaciones") is Verdict.OK


def test_a_relation_that_only_amends_does_not_require_repealed(session):
    law = _law(session)
    origin = _article(session, law, "1")
    destination = _article(session, law, "2")
    session.add(
        Relation(
            source_article_id=origin.id,
            destination_article_id=destination.id,
            kind=RelationKind.AMENDS,
        )
    )
    session.flush()

    assert _verdict(session, "estado_refleja_las_relaciones") is Verdict.OK


def test_the_three_limits_of_validity_are_always_printed():
    report = Diagnostics(invariants=[], references=[], registered={}, base=None).report()

    assert "estado_refleja_los_hechos" in report
    assert "derogacion_rechazada_protege_texto" in report
    assert "estado_refleja_las_relaciones" in report
    assert "13,3 %" in report
    assert "el ambito que la nota no nombra" in report


def test_a_bom_in_the_kind_of_a_law_does_not_go_unnoticed(session):
    _law(session, kind=chr(0xFEFF) + "CONSTITUCION POLITICA DEL PERU", number="1993")

    invariant = _search(database_invariants(session, MODEL), "identidades_sin_invisibles")

    assert invariant.verdict is Verdict.IT_FAILS
    assert "FEFF" in invariant.found.upper()


def test_a_zero_width_space_in_the_number_is_seen_too(session):
    _law(session, kind="LEY", number="3167\u200b2")

    assert _verdict(session, "identidades_sin_invisibles") is Verdict.IT_FAILS


BLANKS_THAT_ARE_NOT_SPACES = (0x00A0, 0x202F, 0x2007, 0x2009, 0x3000, 0x2028)


@pytest.mark.parametrize("code", BLANKS_THAT_ARE_NOT_SPACES)
def test_a_blank_that_is_not_a_space_in_the_number_is_seen(session, code):
    _law(session, kind="FE DE ERRATAS", number=f"D000297{chr(code)}2022")

    invariant = _search(database_invariants(session, MODEL), "identidades_sin_invisibles")

    assert invariant.verdict is Verdict.IT_FAILS
    assert f"U+{code:04X}" in invariant.found


def test_the_normal_space_of_an_identity_does_not_count_as_invisible(session):
    _law(session, kind="FE DE ERRATAS", number="000049-2024 [215253170 - 9]")

    assert _verdict(session, "identidades_sin_invisibles") is Verdict.OK


def test_a_bom_in_the_article_number_does_not_go_unnoticed(session):
    law = _law(session)
    article = _article(session, law, number="106")
    session.execute(
        sql_text("UPDATE articulo SET numero = :n WHERE id = :i"),
        {"n": chr(0xFEFF) + "106", "i": article.id},
    )
    session.flush()

    invariant = _search(database_invariants(session, MODEL), "numeros_de_articulo_sin_invisibles")

    assert invariant.verdict is Verdict.IT_FAILS
    assert "FEFF" in invariant.found.upper()


def test_a_clean_article_number_passes(session):
    law = _law(session)
    _article(session, law, number="DCF-Decima Octava")

    assert _verdict(session, "numeros_de_articulo_sin_invisibles") is Verdict.OK


def test_a_number_with_unnormalized_prefix_is_seen(session):
    session.execute(
        Law.__table__.insert().values(
            tipo="LEY", numero="Nº 31672", sumilla="x", estado_texto=TextStatus.PENDING
        )
    )
    session.flush()

    invariant = _search(database_invariants(session, MODEL), "identidades_canonicas")

    assert invariant.verdict is Verdict.IT_FAILS
    assert "31672" in invariant.found


def test_an_unnormalized_kind_is_seen(session):
    session.execute(
        Law.__table__.insert().values(
            tipo="Resolución Legislativa",
            numero="1",
            sumilla="x",
            estado_texto=TextStatus.PENDING,
        )
    )
    session.flush()

    assert _verdict(session, "identidades_canonicas") is Verdict.IT_FAILS


def test_a_law_with_text_available_and_without_articles_fails(session):
    _law(session, status=TextStatus.AVAILABLE)

    assert _verdict(session, "normas_con_texto_tienen_articulos") is Verdict.IT_FAILS


def test_an_article_with_empty_text_fails(session):
    law = _law(session)
    _article(session, law, text="   \n  ")

    assert _verdict(session, "articulos_con_texto") is Verdict.IT_FAILS


CAPTION = "Responsabilidad por dano causado por animal"
CARRYOVER = "texto_del_articulo_no_lleva_su_epigrafe"


def _couple(session, *, previous_body: str, caption: str | None = CAPTION, law=None):
    law = law or _law(session)
    previous = Article(law_id=law.id, number="1978", order=0, text=previous_body)
    following = Article(
        law_id=law.id,
        number="1979",
        order=1,
        text="El dueno de un animal responde.",
        caption=caption,
    )
    session.add_all([previous, following])
    session.flush()
    return previous, following


def _carryover(session) -> Invariant:
    return _search(database_invariants(session, MODEL), CARRYOVER)


def test_putting_the_caption_back_at_the_end_of_the_previous_article_turns_it_red(session):
    _couple(session, previous_body=f"El dano es indemnizable.\n{CAPTION}")

    invariant = _carryover(session)

    assert invariant.verdict is Verdict.IT_FAILS
    assert "art 1978" in invariant.found
    assert "el del siguiente" in invariant.found


def test_the_same_corpus_without_the_carryover_is_ok_and_not_unchecked(session):
    _couple(session, previous_body="El dano es indemnizable.")

    invariant = _carryover(session)

    assert invariant.verdict is Verdict.OK
    assert invariant.verdict is not Verdict.NOT_CHECKED


def test_without_a_single_caption_it_does_not_claim_to_be_clean(session):
    _couple(session, previous_body=f"El dano es indemnizable.\n{CAPTION}", caption=None)

    invariant = _carryover(session)

    assert invariant.verdict is Verdict.NOT_CHECKED
    assert invariant.verdict is not Verdict.OK
    assert _verdict(session, "corpus_con_contenido") is Verdict.OK


def test_ok_says_how_many_comparisons_it_made(session):
    _couple(session, previous_body="El dano es indemnizable.")

    found = _carryover(session).found

    assert "0 de 2 comparaciones" in found
    assert "1 contra el epigrafe propio" in found
    assert "1 contra el del siguiente" in found


def test_the_article_ending_in_its_own_caption_fails_too(session):
    law = _law(session)
    article = Article(
        law_id=law.id,
        number="1979",
        order=0,
        text=f"El dueno de un animal responde.\n{CAPTION}",
        caption=CAPTION,
    )
    session.add(article)
    session.flush()

    invariant = _carryover(session)

    assert invariant.verdict is Verdict.IT_FAILS
    assert "su propio epigrafe" in invariant.found


def test_a_caption_that_is_only_the_end_of_the_last_line_does_not_count(session):
    law = _law(session)
    session.add(
        Article(
            law_id=law.id,
            number="632",
            order=0,
            text="Es gratuito e inexcusable el cargo de miembros del Consejo de Familia",
            caption="Consejo de Familia",
        )
    )
    session.flush()

    assert _carryover(session).verdict is Verdict.OK


def test_the_indent_of_the_last_line_does_not_save_the_carryover(session):
    _couple(session, previous_body=f"El dano es indemnizable.\n  {CAPTION}")

    assert _carryover(session).verdict is Verdict.IT_FAILS


def test_an_article_whose_whole_body_is_the_next_caption_fails(session):
    _couple(session, previous_body=CAPTION)

    assert _carryover(session).verdict is Verdict.IT_FAILS


def test_the_next_one_is_from_the_same_law(session):
    first_row = _law(session, number="23403")
    second_row = _law(session, number="295")
    session.add(
        Article(
            law_id=first_row.id,
            number="2",
            order=0,
            text=f"La comision revisara el Codigo.\n{CAPTION}",
        )
    )
    session.add(
        Article(
            law_id=second_row.id,
            number="1979",
            order=1,
            text="El dueno de un animal responde.",
            caption=CAPTION,
        )
    )
    session.flush()

    invariant = _carryover(session)

    assert invariant.verdict is Verdict.OK
    assert invariant.verdict is not Verdict.NOT_CHECKED


def test_the_next_one_is_sought_by_order_and_not_by_id(session):
    law = _law(session)
    session.add(Article(law_id=law.id, number="1979", order=1, text="El dueno.", caption=CAPTION))
    session.flush()
    session.add(Article(law_id=law.id, number="1978", order=0, text=f"El dano.\n{CAPTION}"))
    session.flush()

    assert _carryover(session).verdict is Verdict.IT_FAILS


def test_the_broken_carryover_names_the_law_and_the_article(session):
    _couple(session, previous_body=f"El dano es indemnizable.\n{CAPTION}")

    invariant = _carryover(session)

    assert "LEY 1 art 1978" in invariant.found
    assert CAPTION in invariant.found
    assert invariant.found.startswith("1 de 2 comparaciones")


def test_a_status_outside_the_enum_fails_instead_of_killing_the_command(session):
    law = _law(session)
    article = _article(session, law)
    session.execute(
        sql_text("UPDATE articulo SET estado = 'Derogado' WHERE id = :i"), {"i": article.id}
    )
    session.flush()

    invariant = _search(database_invariants(session, MODEL), "valores_de_articulo_estado")

    assert invariant.verdict is Verdict.IT_FAILS
    assert "Derogado" in invariant.found


def test_a_validity_action_outside_the_enum_fails(session):
    law = _law(session)
    article = _article(session, law)
    session.add(
        ValidityFact(
            article_id=article.id,
            action=ValidityAction.AMENDED,
            scope=FactScope.FULL_ARTICLE,
            source_law_kind="LEY",
            source_law_number="2",
            note_text="(*)",
            note_offset=0,
            ambit="articulo",
        )
    )
    session.flush()
    session.execute(sql_text("UPDATE hecho_vigencia SET accion = 'DEROGADO'"))
    session.flush()

    invariant = _search(database_invariants(session, MODEL), "valores_de_hecho_vigencia_accion")

    assert invariant.verdict is Verdict.IT_FAILS
    assert "DEROGADO" in invariant.found


def test_the_reference_values_survive_a_status_outside_the_enum(session):
    law = _law(session)
    article = _article(session, law)
    session.execute(
        sql_text("UPDATE articulo SET estado = 'Derogado' WHERE id = :i"), {"i": article.id}
    )
    session.flush()

    values = reference_values(session, MODEL)

    assert values["articulos"] == 1
    assert values["articulos_vigente"] == 0
    assert values["articulos_derogado"] == 0


def test_both_copies_of_unidentified_say_the_same(session):
    from leyes_pe.cli import UNIDENTIFIED_KIND as IN_THE_CLI
    from leyes_pe.diagnostics import UNIDENTIFIED_KIND as IN_DIAGNOSTICS

    assert IN_DIAGNOSTICS == IN_THE_CLI


def test_an_empty_database_is_not_taken_as_healthy(session):
    invariant = _search(database_invariants(session, MODEL), "corpus_con_contenido")

    assert invariant.verdict is Verdict.NOT_CHECKED


def test_with_one_article_the_corpus_has_content(session):
    _article(session, _law(session))

    assert _verdict(session, "corpus_con_contenido") is Verdict.OK


def test_an_empty_database_exits_with_two_and_not_zero(session):
    diagnostics = Diagnostics(
        invariants=database_invariants(session, MODEL),
        references=[],
        registered={},
        base=None,
    )

    assert diagnostics.exit_code == 2
    assert "CORPUS SANO" not in diagnostics.verdict


def test_a_vector_of_a_text_that_no_longer_exists_breaks_the_invariant(session):
    law = _law(session)
    article = _article(session, law, "1", text="El que mata a otro.")
    other = _article(session, law, "2", text="Sera reprimido con pena privativa.")
    _embed(session, article)
    _embed(session, other, vector=_vector(0.3))

    article.text = "El que mata a otro sera reprimido con pena no menor de veinte anios."
    session.flush()

    invariants = database_invariants(session, MODEL)

    assert _search(invariants, "embeddings_del_modelo_activo").verdict is Verdict.OK
    assert _search(invariants, "vectores_sin_norma_cero").verdict is Verdict.OK
    assert _search(invariants, "vectores_no_colapsados").verdict is Verdict.OK

    freshness = _search(invariants, "vectores_del_texto_de_hoy")
    assert freshness.verdict is Verdict.IT_FAILS
    assert freshness.found.startswith("1")
    assert f"articulo {article.id}" in freshness.found


def test_the_vectors_of_the_current_text_pass(session):
    law = _law(session)
    _embed(session, _article(session, law, "1"))

    assert _verdict(session, "vectores_del_texto_de_hoy") is Verdict.OK


def test_without_vectors_the_freshness_asserts_nothing(session):
    _article(session, _law(session))

    assert _verdict(session, "vectores_del_texto_de_hoy") is Verdict.NOT_CHECKED


def test_a_key_without_variant_does_not_allow_checking_freshness(session):
    without_variant = "modelo-sin-variante"
    law = _law(session)
    _embed(session, _article(session, law, "1"), model=without_variant)

    invariant = _search(database_invariants(session, without_variant), "vectores_del_texto_de_hoy")

    assert invariant.verdict is Verdict.NOT_CHECKED


def test_freshness_is_not_fooled_by_swapped_vectors(session):
    _embedded_corpus(session, swapped=True)

    assert _verdict(session, "vectores_del_texto_de_hoy") is Verdict.OK


def test_without_vectors_the_vectors_health_does_not_claim_to_be_fine(session):
    _article(session, _law(session))

    invariants = database_invariants(session, MODEL)

    assert _search(invariants, "vectores_sin_norma_cero").verdict is Verdict.NOT_CHECKED
    assert _search(invariants, "vectores_no_colapsados").verdict is Verdict.NOT_CHECKED


def _edited_baseline(tmp_path, body: str):
    route = tmp_path / "baseline.toml"
    route.write_text(body, encoding="utf-8")
    return route


def test_an_unreadable_baseline_is_not_the_same_as_having_none(tmp_path):
    route = _edited_baseline(tmp_path, "[valores\narticulos = 1\n")

    with pytest.raises(UnreadableBaseline):
        load_baseline(route)


@pytest.mark.parametrize(
    "value",
    [
        '"27661"',
        "27661.0",
        "true",
    ],
)
def test_a_non_integer_key_is_discarded_and_reported(tmp_path, value):
    route = _edited_baseline(tmp_path, f"[valores]\narticulos = {value}\nnormas = 22643\n")

    base = load_baseline(route)

    assert base is not None
    assert "articulos" not in base.values
    assert "articulos" in base.discarded
    assert base.values["normas"] == 22643


def test_an_unreadable_baseline_leaves_the_invariants_standing(session, tmp_path):
    _article(session, _law(session))
    route = _edited_baseline(tmp_path, "[valores\narticulos = 1\n")

    diagnostics = diagnose(session, baseline_path=route, root=tmp_path)

    assert diagnostics.invariants, "se perdieron los veredictos ya calculados"
    assert diagnostics.notices, "la línea base ilegible se tragó en silencio"
    assert "ilegible" in diagnostics.report().lower()


def test_a_status_outside_the_enum_does_not_prevent_the_report(session, tmp_path):
    article = _article(session, _law(session))
    session.execute(
        sql_text("UPDATE articulo SET estado = 'Derogado' WHERE id = :i"), {"i": article.id}
    )
    session.flush()

    diagnostics = diagnose(session, baseline_path=tmp_path / "no_existe.toml", root=tmp_path)

    assert diagnostics.exit_code == 1
    assert any(i.name == "valores_de_articulo_estado" for i in diagnostics.they_fail)
    assert diagnostics.report()


def test_a_reference_counter_that_bursts_does_not_take_the_invariants(session, tmp_path):
    article = _article(session, _law(session))
    session.add(
        ValidityFact(
            article_id=article.id,
            action=ValidityAction.REPEALED,
            scope=FactScope.FULL_ARTICLE,
            source_law_kind="LEY",
            source_law_number="2",
            note_text="(*)",
            note_offset=0,
            ambit="articulo",
        )
    )
    session.flush()
    session.execute(sql_text("UPDATE hecho_vigencia SET alcance = 'Total'"))
    session.flush()

    diagnostics = diagnose(session, baseline_path=tmp_path / "no_existe.toml", root=tmp_path)

    assert diagnostics.invariants, "se perdieron los veredictos ya calculados"
    assert diagnostics.references == [], "no se midieron: no pueden aparecer como medidos"
    assert any("LookupError" in notice for notice in diagnostics.notices)
    assert diagnostics.exit_code == 1
    assert any(i.name == "valores_de_hecho_vigencia_alcance" for i in diagnostics.they_fail)


def test_the_report_discloses_that_it_does_not_check_vector_alignment():
    text = _diagnostics(Verdict.OK).report()

    assert "NO COMPRUEBA" in text
    assert "ALINEACION" in text
    assert "--profundo" in text


def test_with_deep_the_report_does_not_say_it_did_not_look():
    diagnostics = Diagnostics(
        invariants=[Invariant("i", "0", "0", Verdict.OK)],
        references=[],
        registered={},
        base=None,
        deep=True,
    )

    assert "SI se ha mirado" in diagnostics.report()


@pytest.mark.parametrize("deep", [False, True])
def test_the_report_discloses_that_a_fingerprint_may_be_asserted_and_not_measured(deep):
    diagnostics = Diagnostics(
        invariants=[Invariant("i", "0", "0", Verdict.OK)],
        references=[],
        registered={},
        base=None,
        deep=deep,
    )

    text = diagnostics.report()

    assert "vectores_del_texto_de_hoy" in text
    assert "AFIRMADA" in text


def test_the_report_discloses_what_the_caption_invariant_does_not_see():
    diagnostics = Diagnostics(
        invariants=[Invariant("i", "0", "0", Verdict.OK)],
        references=[],
        registered={},
        base=None,
    )

    text = diagnostics.report()

    assert "texto_del_articulo_no_lleva_su_epigrafe" in text
    assert "770" in text


TEST_TEXTS = {"El texto numero 1.": 0, "El texto numero 2.": 1}


class AxisEmbedder:
    def __init__(self, axes: dict[str, int], name: str = "modelo-de-prueba") -> None:
        self._axes = axes
        self._name = name

    @property
    def name(self) -> str:
        return self._name

    @property
    def dimensions(self) -> int:
        from leyes_pe.db.models import VECTOR_DIMENSIONS

        return VECTOR_DIMENSIONS

    def embed(self, texts: list[str]) -> list[list[float]]:
        from leyes_pe.db.models import VECTOR_DIMENSIONS

        vectors = []
        for text in texts:
            vector = [0.0] * VECTOR_DIMENSIONS
            vector[self._axes[text]] = 1.0
            vectors.append(vector)
        return vectors


def _embedded_corpus(session, swapped: bool):
    from leyes_pe.retrieval.embeddings import Variant, text_to_embed

    embedder = AxisEmbedder(TEST_TEXTS)
    law = _law(session)
    articles = [_article(session, law, str(n), text) for n, text in enumerate(TEST_TEXTS, start=1)]
    vectors = embedder.embed([text_to_embed(a, Variant.ONLY) for a in articles])
    if swapped:
        vectors = list(reversed(vectors))
    for article, vector in zip(articles, vectors, strict=True):
        _embed(session, article, vector=vector)
    return embedder, Variant.ONLY


def test_alignment_catches_swapped_vectors(session):
    embedder, variant = _embedded_corpus(session, swapped=True)

    invariants = database_invariants(session, MODEL)
    assert _search(invariants, "embeddings_del_modelo_activo").verdict is Verdict.OK
    assert _search(invariants, "vectores_sin_norma_cero").verdict is Verdict.OK
    assert _search(invariants, "vectores_no_colapsados").verdict is Verdict.OK

    invariant = vector_alignment(session, MODEL, embedder=embedder, variant=variant, sample=10)

    assert invariant.verdict is Verdict.IT_FAILS
    assert "2 desalineados de 2" in invariant.found


def test_alignment_passes_when_each_vector_is_its_own(session):
    embedder, variant = _embedded_corpus(session, swapped=False)

    invariant = vector_alignment(session, MODEL, embedder=embedder, variant=variant, sample=10)

    assert invariant.verdict is Verdict.OK


def test_alignment_is_not_measured_against_another_vector_space(session):
    embedder, variant = _embedded_corpus(session, swapped=False)

    invariant = vector_alignment(
        session,
        MODEL,
        embedder=AxisEmbedder(TEST_TEXTS, "otro-modelo"),
        variant=variant,
    )

    assert invariant.verdict is Verdict.NOT_CHECKED
    assert embedder.name in MODEL


def test_the_sample_of_the_deep_check_can_be_widened(session, tmp_path):
    diagnostics = diagnose(
        session,
        deep=True,
        sample=777,
        baseline_path=tmp_path / "no_existe.toml",
        root=tmp_path,
    )

    invariant = _search(diagnostics.invariants, "vectores_alineados_con_su_articulo")

    assert "777 articulos" in invariant.expected


def test_a_sample_of_zero_is_not_confused_with_having_no_vectors(session):
    embedder, variant = _embedded_corpus(session, swapped=False)

    invariant = vector_alignment(session, MODEL, embedder=embedder, variant=variant, sample=0)

    assert invariant.verdict is Verdict.NOT_CHECKED
    assert "no hay ningun vector" not in invariant.found


def test_without_vectors_the_alignment_is_unchecked(session):
    from leyes_pe.retrieval.embeddings import Variant

    _article(session, _law(session))

    invariant = vector_alignment(
        session, MODEL, embedder=AxisEmbedder(TEST_TEXTS), variant=Variant.ONLY
    )

    assert invariant.verdict is Verdict.NOT_CHECKED


def test_without_alembic_ini_the_schema_is_not_taken_as_good(session, tmp_path):
    invariants = schema_invariants(session, root=tmp_path)

    assert invariants
    assert all(i.verdict is Verdict.NOT_CHECKED for i in invariants)


def test_without_the_alembic_version_table_the_revision_is_unchecked(session):
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    invariant = _search(schema_invariants(session, root=root), "revision_de_alembic")

    assert invariant.verdict is Verdict.NOT_CHECKED


def _diagnostics(*verdicts: Verdict) -> Diagnostics:
    return Diagnostics(
        invariants=[
            Invariant(name=f"i{n}", expected="0", found="0", verdict=v)
            for n, v in enumerate(verdicts)
        ],
        references=[],
        registered={},
        base=None,
    )


def test_all_ok_exits_with_zero():
    assert _diagnostics(Verdict.OK, Verdict.OK).exit_code == 0


def test_a_broken_invariant_exits_with_one():
    assert _diagnostics(Verdict.OK, Verdict.IT_FAILS).exit_code == 1


def test_something_unchecked_exits_with_two():
    assert _diagnostics(Verdict.OK, Verdict.NOT_CHECKED).exit_code == 2


def test_a_failure_weighs_more_than_an_unknown():
    assert _diagnostics(Verdict.IT_FAILS, Verdict.NOT_CHECKED).exit_code == 1


def test_the_drift_of_a_reference_does_not_change_the_exit_code():
    diagnostics = Diagnostics(
        invariants=[Invariant("i", "0", "0", Verdict.OK)],
        references=[Reference("articulos", current=99, base=27661)],
        registered={},
        base=None,
    )

    assert diagnostics.exit_code == 0


def test_the_reference_values_count_what_there_is(session):
    law = _law(session)
    _article(session, law, "1")
    _article(session, law, "2")

    values = reference_values(session, MODEL)

    assert values["articulos"] == 2
    assert values["normas_con_texto"] == 1


def test_the_discards_by_clash_are_a_reference_value_and_not_an_invariant(session):
    law = _law(session)
    session.add_all(
        [
            DiscardByClash(
                law_id=law.id,
                number="1",
                text="el perdedor",
                order=0,
                category="indice",
                criterion="referencias_y_longitud",
            ),
            DiscardByClash(
                law_id=law.id,
                number="2",
                text="otro perdedor",
                order=1,
                category="perdida",
                criterion="referencias_y_longitud",
            ),
        ]
    )
    session.flush()

    values = reference_values(session, MODEL)

    assert values["descartes_por_choque"] == 2
    assert not [i.name for i in database_invariants(session, MODEL) if "descarte" in i.name]


def test_the_embeddings_of_each_model_have_their_own_key(session):
    law = _law(session)
    article = _article(session, law)
    _embed(session, article)
    _embed(session, article, model=OTHER_MODEL)

    values = reference_values(session, MODEL)

    assert values[f"embeddings/{MODEL}"] == 1
    assert values[f"embeddings/{OTHER_MODEL}"] == 1


def test_a_key_that_disappears_from_the_base_is_reported():
    references = compare_with_the_database({"articulos": 10}, {"articulos": 8, "relaciones": 3})

    by_name = {r.name: r for r in references}
    assert by_name["articulos"].delta == 2
    assert by_name["relaciones"].current is None
    assert by_name["relaciones"].delta is None


def test_a_new_key_has_no_delta():
    references = compare_with_the_database({"relaciones": 3}, {})

    assert references[0].base is None
    assert references[0].delta is None


def test_the_baseline_goes_and_comes_back(tmp_path):
    route = tmp_path / "baseline.toml"
    write_baseline(
        route,
        values={"articulos": 27661, "embeddings/bge-m3@x/solo": 27661},
        registered={"descartes_por_duplicado": 1944},
        date_value="2026-08-03",
        commit="0455d4c",
    )

    base = load_baseline(route)

    assert isinstance(base, Baseline)
    assert base.date_value == "2026-08-03"
    assert base.commit == "0455d4c"
    assert base.values["articulos"] == 27661
    assert base.values["embeddings/bge-m3@x/solo"] == 27661
    assert base.registered["descartes_por_duplicado"] == 1944


def test_without_a_baseline_file_there_is_no_baseline(tmp_path):
    assert load_baseline(tmp_path / "no_existe.toml") is None


def test_the_repository_baseline_loads_and_brings_its_provenance():
    from leyes_pe.diagnostics import BASELINE_PATH

    base = load_baseline(BASELINE_PATH)

    assert base is not None, f"falta {BASELINE_PATH}"
    assert base.date_value
    assert base.commit
    assert base.values


def test_each_report_line_says_what_it_expected_and_what_it_found(session):
    diagnostics = Diagnostics(
        invariants=database_invariants(session, MODEL),
        references=[],
        registered={},
        base=None,
    )

    text = diagnostics.report()
    for invariant in diagnostics.invariants:
        assert invariant.expected, f"{invariant.name} no dice qué esperaba"
        assert invariant.found, f"{invariant.name} no dice qué encontró"
        assert invariant.name in text
        assert invariant.expected in text
        assert invariant.found in text


def test_the_report_says_how_many_invariants_it_looked_at(session):
    diagnostics = Diagnostics(
        invariants=database_invariants(session, MODEL),
        references=[],
        registered={},
        base=None,
    )

    assert str(len(diagnostics.invariants)) in diagnostics.report()


def test_without_baseline_the_report_says_so_instead_of_staying_silent(session):
    diagnostics = Diagnostics(
        invariants=[Invariant("i", "0", "0", Verdict.OK)],
        references=[Reference("articulos", current=3, base=None)],
        registered={},
        base=None,
    )

    assert "sin línea base" in diagnostics.report().lower()


@pytest.mark.parametrize("verdict", list(Verdict))
def test_all_the_verdicts_are_printed(verdict):
    diagnostics = _diagnostics(verdict)

    assert verdict.value in diagnostics.report()


DISTRIBUTION = "articulado_repartido_entre_hermanas"


def _sisters(session, doc: int, large_arts: int, small_arts: int) -> None:
    large = _law(session, kind="DECRETO SUPREMO", number=f"{doc}-G")
    small = _law(session, kind="DECRETO LEGISLATIVO", number=f"{doc}-P")
    large.external_document_id = doc
    small.external_document_id = doc
    for law, how_many in ((large, large_arts), (small, small_arts)):
        for n in range(how_many):
            _article(session, law, number=str(n + 1))
    session.flush()


def test_two_sisters_of_one_document_with_the_articles_in_one_fail(session):
    _sisters(
        session, doc=60, large_arts=DISPROPORTIONATE_ARTICLE_BODY, small_arts=TOKEN_ARTICLE_BODY
    )

    assert _verdict(session, DISTRIBUTION) is Verdict.IT_FAILS


def test_the_distribution_invariant_names_both(session):
    _sisters(
        session, doc=60, large_arts=DISPROPORTIONATE_ARTICLE_BODY, small_arts=TOKEN_ARTICLE_BODY
    )

    found = _search(database_invariants(session, MODEL), DISTRIBUTION).found

    assert "60-G" in found
    assert "60-P" in found


def test_the_same_distribution_in_different_documents_does_not_fail(session):
    large = _law(session, kind="DECRETO SUPREMO", number="G")
    small = _law(session, kind="DECRETO LEGISLATIVO", number="P")
    large.external_document_id = 60
    small.external_document_id = 61
    for n in range(DISPROPORTIONATE_ARTICLE_BODY):
        _article(session, large, number=str(n + 1))
    for n in range(TOKEN_ARTICLE_BODY):
        _article(session, small, number=str(n + 1))
    session.flush()

    assert _verdict(session, DISTRIBUTION) is Verdict.OK


def test_a_sister_with_one_article_too_many_is_no_longer_a_shell(session):
    _sisters(
        session,
        doc=60,
        large_arts=DISPROPORTIONATE_ARTICLE_BODY,
        small_arts=TOKEN_ARTICLE_BODY + 1,
    )

    assert _verdict(session, DISTRIBUTION) is Verdict.OK


def test_a_sister_with_one_article_too_few_is_not_disproportionate(session):
    _sisters(
        session,
        doc=60,
        large_arts=DISPROPORTIONATE_ARTICLE_BODY - 1,
        small_arts=TOKEN_ARTICLE_BODY,
    )

    assert _verdict(session, DISTRIBUTION) is Verdict.OK


def test_a_corpus_without_documents_does_not_fire_the_distribution(session):
    for n in range(3):
        _law(session, number=f"sin-doc-{n}")
    session.flush()

    assert _verdict(session, DISTRIBUTION) is Verdict.OK


def _exempts(
    doc: int,
    own: int = TOKEN_ARTICLE_BODY,
    large: tuple[str, str] | None = None,
    small: tuple[str, str] | None = None,
) -> Reproductions:
    large = large or ("DECRETO SUPREMO", f"{doc}-G")
    small = small or ("DECRETO LEGISLATIVO", f"{doc}-P")
    declaration = Reproductions(
        document=doc,
        antecedents=(
            Antecedent(
                kind=small[0],
                number=small[1],
                returns_to=large,
                own_article_body=own,
                rationale="ley habilitante reproducida como antecedente",
            ),
        ),
        hosts=(
            Host(
                kind=large[0],
                number=large[1],
                minimum_article_body=DISPROPORTIONATE_ARTICLE_BODY,
                promulgation_prefix=None,
                expected_promulgations=(),
                minimum_statuses=(),
            ),
        ),
        removes=(),
        rationale="el documento reproduce entera la ley que habilito a promulgar el resto",
    )
    declaration.check()
    return declaration


def test_the_declared_antecedent_pair_does_not_fire_and_the_report_names_it(session, monkeypatch):
    _sisters(
        session, doc=60, large_arts=DISPROPORTIONATE_ARTICLE_BODY, small_arts=TOKEN_ARTICLE_BODY
    )
    monkeypatch.setattr(antecedents, "DECLARATIONS", (_exempts(60),))

    invariant = _search(database_invariants(session, MODEL), DISTRIBUTION)

    assert invariant.verdict is Verdict.OK
    assert "exenta" in invariant.found
    assert "60-P" in invariant.found
    assert "ley habilitante reproducida como antecedente" in invariant.found


def test_another_document_with_the_same_form_still_fires(session, monkeypatch):
    for doc in (60, 61):
        _sisters(
            session,
            doc=doc,
            large_arts=DISPROPORTIONATE_ARTICLE_BODY,
            small_arts=TOKEN_ARTICLE_BODY,
        )
    monkeypatch.setattr(antecedents, "DECLARATIONS", (_exempts(60),))

    invariant = _search(database_invariants(session, MODEL), DISTRIBUTION)

    assert invariant.verdict is Verdict.IT_FAILS
    assert invariant.found.startswith("1 (doc 61:")


def test_the_declaration_written_the_spij_way_exempts_all_the_same(session, monkeypatch):
    _sisters(
        session, doc=60, large_arts=DISPROPORTIONATE_ARTICLE_BODY, small_arts=TOKEN_ARTICLE_BODY
    )
    monkeypatch.setattr(
        antecedents,
        "DECLARATIONS",
        (
            _exempts(
                60,
                large=("Decreto Supremo", "N° 60-G"),
                small=("Decreto Legislativo", "N° 60-P"),
            ),
        ),
    )

    assert _verdict(session, DISTRIBUTION) is Verdict.OK


def test_the_declaration_of_another_document_does_not_exempt_these_laws(session, monkeypatch):
    large = _law(session, kind="DECRETO SUPREMO", number="777-G")
    small = _law(session, kind="DECRETO LEGISLATIVO", number="777-P")
    for law, how_many in (
        (large, DISPROPORTIONATE_ARTICLE_BODY),
        (small, TOKEN_ARTICLE_BODY),
    ):
        law.external_document_id = 61
        for n in range(how_many):
            _article(session, law, number=str(n + 1))
    session.flush()
    monkeypatch.setattr(antecedents, "DECLARATIONS", (_exempts(777),))

    invariant = _search(database_invariants(session, MODEL), DISTRIBUTION)

    assert invariant.verdict is Verdict.IT_FAILS
    assert "exenta" not in invariant.found


def test_another_sister_of_the_document_not_named_in_the_declaration_still_fires(
    session, monkeypatch
):
    _sisters(
        session, doc=60, large_arts=DISPROPORTIONATE_ARTICLE_BODY, small_arts=TOKEN_ARTICLE_BODY
    )
    intruder = _law(session, kind="LEY", number="60-X")
    intruder.external_document_id = 60
    for n in range(TOKEN_ARTICLE_BODY):
        _article(session, intruder, number=str(n + 1))
    session.flush()
    monkeypatch.setattr(antecedents, "DECLARATIONS", (_exempts(60),))

    invariant = _search(database_invariants(session, MODEL), DISTRIBUTION)

    assert invariant.verdict is Verdict.IT_FAILS
    assert invariant.found.startswith("1 (doc 60:")
    assert "60-X" in invariant.found


def test_a_big_one_that_is_not_the_declared_host_still_fires(session, monkeypatch):
    _sisters(
        session, doc=60, large_arts=DISPROPORTIONATE_ARTICLE_BODY, small_arts=TOKEN_ARTICLE_BODY
    )
    foreign = _law(session, kind="DECRETO SUPREMO", number="60-Z")
    foreign.external_document_id = 60
    for n in range(DISPROPORTIONATE_ARTICLE_BODY):
        _article(session, foreign, number=str(n + 1))
    session.flush()
    monkeypatch.setattr(antecedents, "DECLARATIONS", (_exempts(60),))

    invariant = _search(database_invariants(session, MODEL), DISTRIBUTION)

    assert invariant.verdict is Verdict.IT_FAILS
    assert invariant.found.startswith("1 (doc 60:")
    assert "60-Z" in invariant.found


def test_the_antecedent_that_lost_its_declared_articles_still_fires(session, monkeypatch):
    _sisters(
        session,
        doc=60,
        large_arts=DISPROPORTIONATE_ARTICLE_BODY,
        small_arts=TOKEN_ARTICLE_BODY - 1,
    )
    monkeypatch.setattr(antecedents, "DECLARATIONS", (_exempts(60),))

    invariant = _search(database_invariants(session, MODEL), DISTRIBUTION)

    assert invariant.verdict is Verdict.IT_FAILS
    assert "exenta" not in invariant.found


DOC = 777
LAW_ANTECEDENT = ("LEY", "23403-T5")
DS_ANTECEDENT = ("DECRETO SUPREMO", "95-T5")
HOST = ("DECRETO LEGISLATIVO", "295-T5")
EXCEPTION = f"excepcion_declarada_doc_{DOC}"
ALIAS = "alias_con_articulado"


def _host(**changes) -> Host:
    field_names: dict = {
        "kind": HOST[0],
        "number": HOST[1],
        "minimum_article_body": 3,
        "promulgation_prefix": "PROM",
        "expected_promulgations": ("PROM-1", "PROM-2"),
        "minimum_statuses": (("derogado", 1), ("modificado", 2)),
    }
    field_names.update(changes)
    return Host(**field_names)


def _declaration(**changes) -> Reproductions:
    field_names: dict = {
        "document": DOC,
        "antecedents": (
            Antecedent(
                kind=LAW_ANTECEDENT[0],
                number=LAW_ANTECEDENT[1],
                returns_to=HOST,
                own_article_body=2,
                rationale="ley habilitante reproducida",
            ),
            Antecedent(
                kind=DS_ANTECEDENT[0],
                number=DS_ANTECEDENT[1],
                returns_to=HOST,
                own_article_body=0,
                rationale="decreto reproducido como antecedente",
            ),
        ),
        "hosts": (_host(),),
        "removes": (DS_ANTECEDENT,),
        "rationale": "la razon escrita al lado de la declaracion",
    }
    field_names.update(changes)
    declaration = Reproductions(**field_names)
    declaration.check()
    return declaration


TEXT_OF_1 = "La persona humana es sujeto de derecho desde su nacimiento."
PROMULGATION_TEXT = "Promúlgase el CÓDIGO DE PRUEBA, según el texto adjunto."


def _declared_corpus(
    session,
    *,
    law_antecedent_arts: int | None = 2,
    host_own_arts: int = 4,
    promulgations: tuple[str, ...] = ("PROM-1", "PROM-2"),
    text_of_article_1: str = TEXT_OF_1,
    repealed: int = 1,
    amended: int = 2,
    host_document: int | None = DOC,
    removed_ds_arts: int | None = None,
    removed_ds_document: int = DOC,
) -> None:
    if law_antecedent_arts is not None:
        statute = _law(session, kind=LAW_ANTECEDENT[0], number=LAW_ANTECEDENT[1])
        statute.external_document_id = DOC
        for n in range(law_antecedent_arts):
            _article(session, statute, number=str(n + 1))

    if removed_ds_arts is not None:
        ds = _law(session, kind=DS_ANTECEDENT[0], number=DS_ANTECEDENT[1])
        ds.external_document_id = removed_ds_document
        for n in range(removed_ds_arts):
            _article(session, ds, number=str(n + 1))

    if host_document is not None or host_own_arts or promulgations:
        host = _law(session, kind=HOST[0], number=HOST[1])
        host.external_document_id = host_document
        for number in promulgations:
            _article(session, host, number=number, text=PROMULGATION_TEXT)
        own_ones = [
            _article(
                session,
                host,
                number=str(n + 1),
                text=text_of_article_1 if n == 0 else f"Texto del articulo {n + 1}.",
            )
            for n in range(host_own_arts)
        ]
        left_to_set = [ArticleStatus.REPEALED] * repealed + [ArticleStatus.AMENDED] * amended
        for article, status in zip(reversed(own_ones), left_to_set):
            article.status = status
    session.flush()


def _exception(session, monkeypatch, declaration=None) -> Invariant:
    monkeypatch.setattr(
        antecedents, "DECLARATIONS", (declaration if declaration else _declaration(),)
    )
    return _search(database_invariants(session, MODEL), EXCEPTION)


def test_patching_the_table_really_changes_what_the_invariant_looks_at(session, monkeypatch):
    _declared_corpus(session)
    monkeypatch.setattr(antecedents, "DECLARATIONS", (_declaration(),))
    names = [i.name for i in database_invariants(session, MODEL)]

    assert EXCEPTION in names
    assert "excepcion_declarada_doc_60" not in names


def test_the_fulfilled_declaration_comes_out_ok(session, monkeypatch):
    _declared_corpus(session)

    assert _exception(session, monkeypatch).verdict is Verdict.OK


def test_an_antecedent_that_kept_articles_fails(session, monkeypatch):
    _declared_corpus(session, removed_ds_arts=2089)

    invariant = _exception(session, monkeypatch)

    assert invariant.verdict is Verdict.IT_FAILS
    assert "95-T5 tiene 2089 articulos en el documento y la declaracion dice 0" in (invariant.found)


def test_an_antecedent_with_fewer_articles_than_declared_fails_too(session, monkeypatch):
    _declared_corpus(session, law_antecedent_arts=1)

    invariant = _exception(session, monkeypatch)

    assert invariant.verdict is Verdict.IT_FAILS
    assert "23403-T5 tiene 1 articulos en el documento y la declaracion dice 2" in (invariant.found)


def test_an_antecedent_without_row_counts_as_zero_and_not_as_unseen(session, monkeypatch):
    _declared_corpus(session, law_antecedent_arts=None)

    invariant = _exception(session, monkeypatch)

    assert invariant.verdict is Verdict.IT_FAILS
    assert "23403-T5 tiene 0 articulos" in invariant.found


def test_a_host_below_its_floor_fails(session, monkeypatch):
    _declared_corpus(session, host_own_arts=0, promulgations=("PROM-1", "PROM-2"))

    invariant = _exception(session, monkeypatch)

    assert invariant.verdict is Verdict.IT_FAILS
    assert "295-T5 tiene 2 articulos en el documento y la declaracion dice al menos 3" in (
        invariant.found
    )


def test_a_host_exactly_on_its_floor_passes(session, monkeypatch):
    _declared_corpus(session, host_own_arts=1, promulgations=("PROM-1", "PROM-2"))

    invariant = _exception(session, monkeypatch)

    assert "al menos 3" not in invariant.found


def test_a_host_with_plenty_of_articles_does_not_fail_on_the_floor(session, monkeypatch):
    _declared_corpus(session, host_own_arts=40)

    assert _exception(session, monkeypatch).verdict is Verdict.OK


def test_a_host_moved_to_another_document_comes_out_red(session, monkeypatch):
    _declared_corpus(session, host_document=778)

    invariant = _exception(session, monkeypatch)

    assert invariant.verdict is Verdict.IT_FAILS
    assert "295-T5 tiene 0 articulos en el documento" in invariant.found


def test_without_the_promulgations_the_prefix_was_not_applied(session, monkeypatch):
    _declared_corpus(session, promulgations=())

    invariant = _exception(session, monkeypatch)

    assert invariant.verdict is Verdict.IT_FAILS
    assert "no trae ['PROM-1', 'PROM-2']" in invariant.found


def test_with_only_one_promulgation_the_missing_one_is_named(session, monkeypatch):
    _declared_corpus(session, promulgations=("PROM-1",))

    invariant = _exception(session, monkeypatch)

    assert invariant.verdict is Verdict.IT_FAILS
    assert "no trae ['PROM-2']" in invariant.found


def test_a_host_without_articles_misses_the_promulgations_too(session, monkeypatch):
    _declared_corpus(session, host_own_arts=0, promulgations=())

    invariant = _exception(session, monkeypatch)

    assert invariant.verdict is Verdict.IT_FAILS
    assert "no trae ['PROM-1', 'PROM-2']" in invariant.found


def test_article_1_starting_with_promulgase_fails(session, monkeypatch):
    _declared_corpus(session, text_of_article_1="Promúlgase el CÓDIGO DE PRUEBA.")

    invariant = _exception(session, monkeypatch)

    assert invariant.verdict is Verdict.IT_FAILS
    assert "empieza por 'Promulgase'" in invariant.found


def test_promulgase_is_recognized_with_indent_and_in_capitals(session, monkeypatch):
    _declared_corpus(session, text_of_article_1="   PROMÚLGASE EL CÓDIGO DE PRUEBA.")

    assert "empieza por 'Promulgase'" in _exception(session, monkeypatch).found


def test_an_article_1_that_only_mentions_promulgase_does_not_fail(session, monkeypatch):
    _declared_corpus(
        session, text_of_article_1="El Presidente promúlgase las leyes, dice el articulo."
    )

    assert _exception(session, monkeypatch).verdict is Verdict.OK


def test_a_host_without_article_1_does_not_blow_up_the_check(session, monkeypatch):
    _declared_corpus(session, host_own_arts=0, promulgations=("PROM-1", "PROM-2"))

    invariant = _exception(session, monkeypatch)

    assert "empieza por 'Promulgase'" not in invariant.found


def test_a_minimum_status_below_fails(session, monkeypatch):
    _declared_corpus(session, repealed=0, amended=0)

    invariant = _exception(session, monkeypatch)

    assert invariant.verdict is Verdict.IT_FAILS
    assert "0 articulos 'derogado' y la declaracion dice al menos 1" in invariant.found
    assert "0 articulos 'modificado' y la declaracion dice al menos 2" in invariant.found


def test_the_minimum_statuses_are_a_floor_and_not_an_equality(session, monkeypatch):
    _declared_corpus(session, host_own_arts=12, repealed=4, amended=6)

    assert _exception(session, monkeypatch).verdict is Verdict.OK


def test_a_misspelled_status_blows_up_instead_of_counting_zero(session, monkeypatch):
    _declared_corpus(session)
    declaration = _declaration(hosts=(_host(minimum_statuses=(("derogadisimo", 1),)),))

    with pytest.raises(ValueError, match="derogadisimo"):
        _exception(session, monkeypatch, declaration)


def test_the_removed_identity_that_keeps_its_empty_row_fails(session, monkeypatch):
    _declared_corpus(session, removed_ds_arts=0)

    invariant = _exception(session, monkeypatch)

    assert invariant.verdict is Verdict.IT_FAILS
    assert "95-T5 tendria que haber salido del corpus y conserva su fila con 0 articulos" in (
        invariant.found
    )


def test_the_identity_removed_in_another_document_fails_too(session, monkeypatch):
    _declared_corpus(session, removed_ds_arts=0, removed_ds_document=778)

    invariant = _exception(session, monkeypatch)

    assert invariant.verdict is Verdict.IT_FAILS
    assert "tendria que haber salido del corpus" in invariant.found


def test_a_document_not_in_the_corpus_is_not_checked_and_not_ok(session, monkeypatch):
    another = _law(session, kind="LEY", number="ajena")
    another.external_document_id = 12345
    _article(session, another)
    session.flush()

    invariant = _exception(session, monkeypatch)

    assert invariant.verdict is Verdict.NOT_CHECKED
    assert invariant.verdict is not Verdict.OK
    assert "777" in invariant.found


def test_a_document_row_without_articles_is_already_a_seen_document(session, monkeypatch):
    _declared_corpus(
        session,
        law_antecedent_arts=0,
        host_own_arts=0,
        promulgations=(),
    )

    invariant = _exception(session, monkeypatch)

    assert invariant.verdict is Verdict.IT_FAILS
    assert invariant.verdict is not Verdict.NOT_CHECKED


def test_the_invariant_name_carries_the_document(session, monkeypatch):
    _declared_corpus(session)
    monkeypatch.setattr(
        antecedents,
        "DECLARATIONS",
        (_declaration(), _declaration(document=99, hosts=(_host(),))),
    )
    names = [i.name for i in database_invariants(session, MODEL)]

    assert "excepcion_declarada_doc_777" in names
    assert "excepcion_declarada_doc_99" in names


def test_the_expected_value_names_the_five_things_it_checks(session, monkeypatch):
    _declared_corpus(session)

    expected = _exception(session, monkeypatch).expected

    assert "LEY 23403-T5 con 2 articulos propios" in expected
    assert ">=3 articulos" in expected
    assert "['PROM-1', 'PROM-2']" in expected
    assert "el articulo 1 sin 'Promulgase'" in expected
    assert ">=1 'derogado'" in expected
    assert "DECRETO SUPREMO 95-T5 fuera del corpus" in expected


def test_a_host_without_promulgations_leaves_no_empty_list_in_the_expected(session, monkeypatch):
    _declared_corpus(session)
    declaration = _declaration(
        hosts=(_host(promulgation_prefix=None, expected_promulgations=(), minimum_statuses=()),)
    )

    expected = _exception(session, monkeypatch, declaration).expected

    assert "con []" not in expected
    assert "'derogado'" not in expected
    assert expected.endswith("fuera del corpus")


def test_the_invariant_report_brings_the_rationale_written_in_the_declaration(session, monkeypatch):
    _declared_corpus(session)

    assert _exception(session, monkeypatch).detail == "la razon escrita al lado de la declaracion"


def test_the_found_value_counts_how_many_violations_there_are(session, monkeypatch):
    _declared_corpus(session, removed_ds_arts=2089, repealed=0, amended=0)

    found = _exception(session, monkeypatch).found

    assert found.startswith("4 incumplimientos:")


def test_the_declaration_written_unnormalized_is_not_red_for_the_wrong_reason(session, monkeypatch):
    _declared_corpus(session)
    raw = ("Decreto Legislativo", "N° 295-T5")
    declaration = _declaration(
        antecedents=(
            Antecedent(
                kind="Ley",
                number="Nº 23403-T5",
                returns_to=raw,
                own_article_body=2,
                rationale="ley habilitante reproducida",
            ),
            Antecedent(
                kind=DS_ANTECEDENT[0],
                number=DS_ANTECEDENT[1],
                returns_to=raw,
                own_article_body=0,
                rationale="decreto reproducido como antecedente",
            ),
        ),
        hosts=(_host(kind=raw[0], number=raw[1]),),
    )

    assert _exception(session, monkeypatch, declaration).verdict is Verdict.OK


def test_a_contradictory_declaration_cannot_come_out_green(session, monkeypatch):
    contradictory = _declaration(removes=(LAW_ANTECEDENT, DS_ANTECEDENT))

    _declared_corpus(session)
    with_row = _exception(session, monkeypatch, contradictory)

    for law in session.query(Law).filter(Law.number == LAW_ANTECEDENT[1]).all():
        session.delete(law)
    session.flush()
    without_row = _exception(session, monkeypatch, contradictory)

    assert with_row.verdict is Verdict.IT_FAILS
    assert "tendria que haber salido del corpus" in with_row.found
    assert without_row.verdict is Verdict.IT_FAILS
    assert "23403-T5 tiene 0 articulos en el documento" in without_row.found


def _catalog(*entries: tuple[str, str, str, int]) -> tuple[tuple[str, str, str, int], ...]:
    return entries


def _alias(session, monkeypatch, *entries: tuple[str, str, str, int]) -> Invariant:
    monkeypatch.setattr(cited_laws, "_ALIAS_CATALOG", _catalog(*entries))
    return _search(database_invariants(session, MODEL), ALIAS)


def test_an_alias_that_resolves_to_a_shell_fails(session, monkeypatch):
    law = _law(session, kind="DECRETO LEGISLATIVO", number="295")
    for n in range(2):
        _article(session, law, number=str(n + 1))
    session.flush()

    invariant = _alias(session, monkeypatch, ("Código Civil", "DECRETO LEGISLATIVO", "295", 2089))

    assert invariant.verdict is Verdict.IT_FAILS
    assert "'Código Civil' -> DECRETO LEGISLATIVO 295: 2 articulos, esperaba 2089" in (
        invariant.found
    )


def test_an_alias_that_resolves_to_no_law_fails(session, monkeypatch):
    _article(session, _law(session, number="otra"))
    session.flush()

    invariant = _alias(session, monkeypatch, ("Código Fantasma", "LEY", "00000", 10))

    assert invariant.verdict is Verdict.IT_FAILS
    assert "0 articulos, esperaba 10" in invariant.found


def test_an_alias_exactly_on_its_floor_passes(session, monkeypatch):
    law = _law(session, number="justa")
    for n in range(10):
        _article(session, law, number=str(n + 1))
    session.flush()

    assert _alias(session, monkeypatch, ("Justa", "LEY", "justa", 10)).verdict is Verdict.OK


def test_an_alias_with_one_article_too_few_fails(session, monkeypatch):
    law = _law(session, number="justa")
    for n in range(9):
        _article(session, law, number=str(n + 1))
    session.flush()

    assert _alias(session, monkeypatch, ("Justa", "LEY", "justa", 10)).verdict is Verdict.IT_FAILS


def test_an_alias_with_plenty_of_articles_passes(session, monkeypatch):
    law = _law(session, number="crecida")
    for n in range(30):
        _article(session, law, number=str(n + 1))
    session.flush()

    assert _alias(session, monkeypatch, ("Crecida", "LEY", "crecida", 10)).verdict is Verdict.OK


def test_the_alias_is_resolved_by_the_normalized_identity(session, monkeypatch):
    law = _law(session, kind="DECRETO LEGISLATIVO", number="295")
    for n in range(10):
        _article(session, law, number=str(n + 1))
    session.flush()

    invariant = _alias(session, monkeypatch, ("Código", "Decreto Legislativo", "N° 295", 10))

    assert invariant.verdict is Verdict.OK


def test_a_corpus_without_articles_does_not_approve_the_aliases(session, monkeypatch):
    invariant = _alias(session, monkeypatch, ("Código Civil", "DECRETO LEGISLATIVO", "295", 2089))

    assert invariant.verdict is Verdict.NOT_CHECKED
    assert "ningun articulo" in invariant.found


def test_the_found_value_says_how_many_of_how_many_and_not_just_the_sample(session, monkeypatch):
    _article(session, _law(session, number="con-texto"))
    session.flush()
    entries = tuple((f"Fantasma {n}", "LEY", f"no-existe-{n}", 1) for n in range(9))

    invariant = _alias(session, monkeypatch, *entries)

    assert invariant.verdict is Verdict.IT_FAILS
    assert invariant.found.startswith("9 de 9 (")
    assert invariant.found.count("; ") == 4


def test_the_expected_value_of_the_aliases_says_how_many_it_looked_at(session, monkeypatch):
    _article(session, _law(session, number="con-texto"))
    session.flush()

    expected = _alias(session, monkeypatch, ("A", "LEY", "1", 1), ("B", "LEY", "2", 1)).expected

    assert expected == "los 2 alias con al menos su articulado anotado"


def test_deleting_the_declaration_does_not_remove_this_alarm(session, monkeypatch):
    law = _law(session, kind="DECRETO LEGISLATIVO", number="295")
    for n in range(2):
        _article(session, law, number=str(n + 1))
    session.flush()
    monkeypatch.setattr(antecedents, "DECLARATIONS", ())
    monkeypatch.setattr(
        cited_laws, "_ALIAS_CATALOG", (("Código Civil", "DECRETO LEGISLATIVO", "295", 2089),)
    )

    invariants = database_invariants(session, MODEL)

    assert not [i for i in invariants if i.name.startswith("excepcion_declarada_doc_")]
    assert _search(invariants, ALIAS).verdict is Verdict.IT_FAILS


def test_no_floor_of_the_real_catalog_is_zero():
    zeros = [name for name, _, _, floor in cited_laws._ALIAS_CATALOG if floor <= 0]

    assert not zeros, f"suelos que no pueden dispararse: {zeros}"


def test_the_aliases_sharing_identity_have_the_same_floor():
    floors: dict[tuple[str, str], set[int]] = {}
    for _, kind, number, floor in cited_laws._ALIAS_CATALOG:
        floors.setdefault((normalize_law_kind(kind), normalize_law_number(number)), set()).add(
            floor
        )
    separated = {identity: seen for identity, seen in floors.items() if len(seen) > 1}

    assert not separated, f"identidades con dos suelos distintos: {separated}"
    assert len([1 for seen in floors.values() if seen]) < len(cited_laws._ALIAS_CATALOG)


def test_the_three_floors_renoted_after_the_g_6_window():
    floors = {name: floor for name, _, _, floor in cited_laws._ALIAS_CATALOG}

    assert floors["Código Procesal Civil"] == 909, "eran 912 y 21 de ellos eran Codigo Civil"
    assert floors["Ley de Títulos Valores"] == 302, "eran 305 con los arts. 309, 693 y 700 ajenos"
    assert floors["Ley de Seguridad y Salud en el Trabajo"] == 113, "eran 114 con el 168-A penal"

    assert len(floors) == len({name for name, _, _, _ in cited_laws._ALIAS_CATALOG})
    assert {
        "Código Procesal Civil",
        "Ley de Títulos Valores",
        "Ley de Seguridad y Salud en el Trabajo",
    } <= set(floors)


def test_the_three_catalog_readers_unpack_the_same():
    from leyes_pe.indexing.cited_laws import LAW_ALIASES
    from leyes_pe.retrieval.embeddings import LAW_NAMES

    identities = {
        (normalize_law_kind(t), normalize_law_number(n)) for _, t, n, _ in cited_laws._ALIAS_CATALOG
    }

    assert len(LAW_ALIASES) == len(cited_laws._ALIAS_CATALOG)
    assert set(LAW_NAMES) == identities


COHERENCE = "citas_coherentes_con_su_documento"


def _seal(document: int) -> dict:
    return {"documento": document, "grupo": 0, "mecanismo": "reparto_por_identidad"}


WITHOUT_SEAL = object()


def _citation(session, law, provenance=WITHOUT_SEAL, cited_number="45") -> CitedProvision:
    citation = CitedProvision(
        law_id=law.id,
        cited_number=cited_number,
        text=f"Articulo {cited_number}.- El texto citado.",
        order=0,
        partial=False,
        **({} if provenance is WITHOUT_SEAL else {"provenance": provenance}),
    )
    session.add(citation)
    session.flush()
    return citation


def _document_law(session, document: int | None, number: str = "99401") -> Law:
    law = _law(session, number=number)
    law.external_document_id = document
    session.flush()
    return law


def test_a_citation_with_the_seal_of_another_document_turns_the_corpus_red(session):
    _citation(session, _document_law(session, 120050), _seal(120099))

    assert _verdict(session, COHERENCE) is Verdict.IT_FAILS


def test_the_citation_invariant_names_its_law(session):
    _citation(session, _document_law(session, 120050), _seal(120099))

    found = _search(database_invariants(session, MODEL), COHERENCE).found

    assert "LEY 99401: la cita dice doc 120099 y su norma el 120050" in found


def test_the_seal_of_the_same_document_passes(session):
    _citation(session, _document_law(session, 120050), _seal(120050))

    assert _verdict(session, COHERENCE) is Verdict.OK


def test_a_citation_without_seal_does_not_fire(session):
    law = _document_law(session, 120050)
    _citation(session, law, _seal(120050), cited_number="45")
    _citation(session, law, cited_number="46")

    invariant = _search(database_invariants(session, MODEL), COHERENCE)

    assert invariant.verdict is Verdict.OK
    assert "0 de 1 citas" in invariant.found
    assert "sin la clave" not in invariant.found


def test_a_seal_that_is_json_null_is_counted_as_not_comparable(session):
    law = _document_law(session, 120050)
    _citation(session, law, _seal(120050), cited_number="45")
    _citation(session, law, None, cited_number="46")

    invariant = _search(database_invariants(session, MODEL), COHERENCE)

    assert invariant.verdict is Verdict.OK
    assert "0 de 1 citas con sello comparable" in invariant.found
    assert "1 sello sin la clave" in invariant.found


def test_a_law_without_document_does_not_fire(session):
    _citation(session, _document_law(session, None, number="99403"), _seal(120099))
    _citation(session, _document_law(session, 120050), _seal(120050))

    invariant = _search(database_invariants(session, MODEL), COHERENCE)

    assert invariant.verdict is Verdict.OK
    assert "0 de 1 citas" in invariant.found


def test_the_citation_invariant_says_how_many_it_compared(session):
    law = _document_law(session, 120050)
    _citation(session, law, _seal(120050), cited_number="45")
    _citation(session, law, _seal(120050), cited_number="46")

    invariant = _search(database_invariants(session, MODEL), COHERENCE)

    assert invariant.verdict is Verdict.OK
    assert "0 de 2 citas" in invariant.found


def test_without_a_single_comparable_citation_the_invariant_asserts_nothing(session):
    _article(session, _document_law(session, 120050))

    invariant = _search(database_invariants(session, MODEL), COHERENCE)

    assert invariant.verdict is Verdict.NOT_CHECKED
    assert invariant.verdict is not Verdict.OK
    assert "0 de 0 citas con sello comparable" in invariant.found


@pytest.mark.parametrize(
    ("how_many", "expected"), [(1, "1 sello sin la clave"), (2, "2 sellos sin la clave")]
)
def test_a_seal_without_the_document_key_is_counted_separately(session, how_many, expected):
    law = _document_law(session, 120050)
    for index in range(how_many):
        _citation(session, law, {"grupo": 0, "mecanismo": "x"}, cited_number=str(45 + index))

    invariant = _search(database_invariants(session, MODEL), COHERENCE)

    assert invariant.verdict is Verdict.NOT_CHECKED
    assert "0 de 0 citas con sello comparable" in invariant.found
    assert expected in invariant.found


def test_a_document_that_is_not_a_number_comes_out_red_and_does_not_crash_the_tool(session):
    _citation(session, _document_law(session, 120050), {"documento": "EP-51", "grupo": 0})

    invariant = _search(database_invariants(session, MODEL), COHERENCE)

    assert invariant.verdict is Verdict.IT_FAILS
    assert "EP-51" in invariant.found


def test_a_coherent_citation_and_a_broken_one_coexist_in_the_count(session):
    good = _document_law(session, 120050, number="99401")
    bad = _document_law(session, 120050, number="99402")
    _citation(session, good, _seal(120050))
    _citation(session, bad, _seal(120099))

    invariant = _search(database_invariants(session, MODEL), COHERENCE)

    assert invariant.verdict is Verdict.IT_FAILS
    assert "1 de 2 citas" in invariant.found
    assert "99402" in invariant.found
    assert "99401" not in invariant.found
