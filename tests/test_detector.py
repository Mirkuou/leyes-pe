from pathlib import Path

from leyes_pe.db.models import RelationKind
from leyes_pe.validity.detector import _without_accents_isometric, detect_references

FIXTURE = Path(__file__).parent / "fixtures" / "repealing_statute_excerpt.txt"


def test_detects_repeal_of_a_single_article():
    references = detect_references("Deroguese el articulo 12 de la Ley N° 26887.")

    assert len(references) == 1
    ref = references[0]
    assert ref.kind == RelationKind.REPEALS
    assert ref.law_kind == "LEY"
    assert ref.law_number == "26887"
    assert ref.articles == ["12"]


def test_detects_repeal_of_several_articles():
    references = detect_references("Deroganse los articulos 5 y 7 del Decreto Legislativo N° 1084.")

    assert len(references) == 1
    assert references[0].articles == ["5", "7"]
    assert references[0].law_kind == "DECRETO LEGISLATIVO"


def test_distinguishes_amendment_from_replacement():
    amends = detect_references("Modificase el articulo 3 de la Ley N° 31814.")
    replaces = detect_references("Sustituyase el articulo 9 del Decreto Supremo N° 011-2020-JUS.")

    assert amends[0].kind == RelationKind.AMENDS
    assert replaces[0].kind == RelationKind.REPLACES


def test_repeal_of_a_whole_law_leaves_articles_empty():
    references = detect_references("Derogase la Ley N° 27444 en su integridad.")

    assert len(references) == 1
    assert references[0].articles == []
    assert references[0].law_number == "27444"


def test_detects_all_the_references_of_the_fixture():
    references = detect_references(FIXTURE.read_text(encoding="utf-8"))

    assert len(references) == 5
    kinds = [r.kind for r in references]
    assert kinds.count(RelationKind.REPEALS) == 3
    assert kinds.count(RelationKind.AMENDS) == 1
    assert kinds.count(RelationKind.REPLACES) == 1


def test_text_without_clauses_returns_an_empty_list():
    assert detect_references("La presente ley entra en vigencia al dia siguiente.") == []


def test_the_block_heading_does_not_anchor_a_clause():
    references = detect_references(FIXTURE.read_text(encoding="utf-8"))

    assert references[0].origin_text.startswith("Deroguese")


def test_direct_negation_creates_no_relation():
    assert detect_references("La presente ley no deroga la Ley N° 26887.") == []


def test_negation_on_a_specific_article_creates_no_relation():
    assert detect_references("No se deroga ni modifica el articulo 5 de la Ley N° 27444.") == []


def test_negation_with_nada_creates_no_relation():
    assert detect_references("Nada de lo dispuesto deroga la Ley N° 27444.") == []


def test_passive_voice_with_agent_creates_no_relation():
    assert (
        detect_references(
            "El articulo 12 de la Ley N° 26887 fue derogado por el Decreto Legislativo N° 1084."
        )
        == []
    )


def test_concordance_note_creates_no_relation():
    assert detect_references("Articulo derogado por el Decreto Legislativo N° 1084.") == []
    assert detect_references("Articulo modificado mediante la Ley N° 31814.") == []


def test_passive_with_explicit_agent_creates_no_relation():
    assert detect_references("El articulo 5 queda derogado por la Ley N° 30057.") == []


def test_external_subject_creates_no_relation():
    assert detect_references("La Ley N° 30057 deroga el articulo 12 de la Ley N° 26887.") == []


def test_noun_creates_no_relation():
    assert detect_references("La derogacion de la Ley N° 27444 sera materia de reglamento.") == []


def test_adjective_creates_no_relation():
    assert detect_references("El regimen modificatorio de la Ley N° 26887 no es aplicable.") == []
    assert detect_references("Las normas derogatorias de la Ley N° 27444 son inmediatas.") == []


def test_queda_modificada_is_a_clause():
    references = detect_references(
        "queda modificada la estructura organizacional del Decreto Supremo N° 011-2020-JUS"
    )

    assert len(references) == 1
    assert references[0].kind == RelationKind.AMENDS
    assert references[0].law_kind == "DECRETO SUPREMO"


def test_se_deroga_is_a_clause():
    references = detect_references("Se deroga el articulo 4 de la Ley N° 26887.")

    assert len(references) == 1
    assert references[0].articles == ["4"]


def test_does_not_match_across_a_period():
    text = (
        "PRIMERA.- Derogase el reglamento interno de la entidad. "
        "Los procedimientos en tramite se rigen por la Ley N° 26887."
    )

    assert detect_references(text) == []


def test_does_not_match_across_a_paragraph_break():
    text = (
        "PRIMERA.- Derogase el reglamento interno\n\n"
        "SEGUNDA.- Los procedimientos se rigen por la Ley N° 26887\n"
    )

    assert detect_references(text) == []


def test_the_number_does_not_drag_the_law_name():
    references = detect_references(
        "Deroguese el articulo 12 de la Ley N° 26887, Ley General de Sociedades."
    )

    assert references[0].law_number == "26887"


def test_accepts_the_abbreviation_with_a_period():
    references = detect_references("Derogase el articulo 5 de la Ley N.° 27444.")

    assert len(references) == 1
    assert references[0].law_number == "27444"


def test_keeps_the_full_compound_number():
    supreme = detect_references("Sustituyase el articulo 9 del Decreto Supremo N° 011-2020-JUS.")
    suffix = detect_references("Deroguese el articulo 1 de la Ley 26887-A.")

    assert supreme[0].law_number == "011-2020-JUS"
    assert suffix[0].law_number == "26887-A"


def test_law_cited_by_name_creates_no_relation():
    assert detect_references("Deroguese el articulo 3 de la Ley del Notariado.") == []


def test_total_repeal_declares_its_scope():
    references = detect_references("Derogase la Ley N° 27444 en su integridad.")

    assert references[0].scope == "norma_completa"
    assert references[0].articles == []


def test_repeal_of_articles_declares_its_scope():
    references = detect_references("Deroguese el articulo 12 de la Ley N° 26887.")

    assert references[0].scope == "articulos"


def test_partial_ambit_without_identifier_creates_no_relation():
    assert detect_references("Derogase el Titulo III de la Ley N° 26887.") == []
    assert detect_references("Derogase el Capitulo II del Decreto Legislativo N° 1084.") == []
    assert detect_references("Derogase la Seccion Segunda de la Ley N° 26887.") == []


def test_unidentified_article_does_not_degrade_to_the_whole_law():
    assert detect_references("Deroganse los articulos pertinentes de la Ley N° 26887.") == []


def test_law_in_a_subordinate_creates_no_relation():
    cases = [
        "Derogase el reglamento interno aprobado al amparo de la Ley N° 26887",
        "Derogase la Ordenanza Municipal N° 123, que reglamenta la Ley N° 26887.",
        "Deroganse las disposiciones que se opongan a la Ley N° 26887",
        "Deroguese a partir de la entrada en vigencia del reglamento de la Ley N° 26887",
        "Deroguese el procedimiento previsto en la Ley N° 27444",
        "Deroguese el registro creado en el marco de la Ley N° 31814",
    ]

    for case in cases:
        assert detect_references(case) == [], case


def test_self_referencing_subject_creates_a_relation():
    cases = [
        "La presente Ley deroga el articulo 12 de la Ley N° 26887.",
        "El presente Decreto Legislativo modifica el articulo 5 de la Ley N° 27444.",
        "La presente norma sustituye el articulo 9 del Decreto Supremo N° 011-2020-JUS.",
        "Esta ley deroga el articulo 12 de la Ley N° 26887.",
    ]

    for case in cases:
        references = detect_references(case)
        assert len(references) == 1, case
        assert references[0].scope == "articulos", case
        assert len(references[0].articles) == 1, case


def test_negated_self_referencing_subject_creates_no_relation():
    assert detect_references("La presente Ley no deroga la Ley N° 26887.") == []


def test_article_range_is_expanded():
    references = detect_references("Deroganse los articulos 5 al 9 de la Ley N° 26887.")

    assert references[0].articles == ["5", "6", "7", "8", "9"]


def test_absurd_range_creates_no_relation():
    assert detect_references("Deroganse los articulos 5 al 9000 de la Ley N° 26887.") == []
    assert detect_references("Deroganse los articulos 9 al 5 de la Ley N° 26887.") == []


def test_decimal_numeral_does_not_cut_the_clause():
    references = detect_references("Deroguese el numeral 5.2 del articulo 5 de la Ley N° 26887.")

    assert len(references) == 1
    assert references[0].articles == ["5"]
    assert references[0].scope == "articulos"


def test_the_full_stop_keeps_cutting():
    text = (
        "PRIMERA.- Derogase el reglamento interno de la entidad. "
        "Los procedimientos en tramite se rigen por la Ley N° 26887."
    )

    assert detect_references(text) == []


def test_complementary_provision_uses_the_article_scheme():
    references = detect_references(
        "Derógase la Primera Disposición Complementaria Final de la Ley N° 31814."
    )

    assert len(references) == 1
    assert references[0].articles == ["DCF-Primera"]
    assert references[0].scope == "articulos"


def test_transitory_provision_uses_its_own_prefix():
    references = detect_references(
        "Deróganse la Segunda Disposición Complementaria Transitoria del Decreto Legislativo N° 1084."
    )

    assert references[0].articles == ["DCT-Segunda"]


def test_the_provision_identifier_matches_the_parsing():
    from leyes_pe.ingestion.article_body import parse_article_body

    parsed_articles = parse_article_body(
        "DISPOSICIONES COMPLEMENTARIAS FINALES\n\nPRIMERA.- El plazo es de treinta dias.\n"
    )
    references = detect_references(
        "Derógase la Primera Disposición Complementaria Final de la Ley N° 31814."
    )

    assert parsed_articles[0].number == references[0].articles[0]


def test_repealing_the_regulation_does_not_repeal_the_statute_approving_it():
    text = (
        "Derógase el Reglamento de la Ley Nº 26872, Ley de Conciliación, "
        "aprobado por Decreto Supremo Nº 004-2005-JUS, y sus normas modificatorias."
    )

    assert detect_references(text) == []


def test_repealing_a_regulation_article_does_not_touch_the_statute_one():
    assert detect_references("Derógase el artículo 80 del Reglamento de la Ley Nº 26872.") == []


def test_the_single_ordered_text_of_a_statute_is_not_the_statute():
    cases = [
        "Derógase el Texto Unico Ordenado de la Ley N° 26979.",
        "Derógase el Texto Único Ordenado de la Ley N° 26979.",
        "Derógase el TUO de la Ley N° 26979.",
        "Modificase el articulo 3 del Texto Único Ordenado de la Ley N° 26979.",
    ]

    for case in cases:
        assert detect_references(case) == [], case


def test_the_intervening_law_does_not_block_the_direct_clause():
    references = detect_references("Deroguese el articulo 12 de la Ley N° 26887.")

    assert len(references) == 1
    assert references[0].articles == ["12"]


def test_the_cited_enie_suffix_matches_the_parsing():
    from leyes_pe.ingestion.article_body import parse_article_body

    parsed_articles = parse_article_body(
        "Artículo 129-Ñ.- El que obliga a una persona a trabajar.\n"
    )
    references = detect_references("Deróguese el artículo 129-Ñ de la Ley N° 26887.")

    assert len(references) == 1
    assert references[0].articles == ["129-Ñ"]
    assert parsed_articles[0].number == references[0].articles[0]


def test_without_accents_isometric_keeps_the_length():
    loose_mark = "Ley \u0301 N\u00b0 26887"

    assert len(_without_accents_isometric(loose_mark)) == len(loose_mark)
    assert _without_accents_isometric("Derógase") == "Derogase"


def test_origin_text_is_trimmed_from_the_accented_text():
    text = "Deróguese el artículo 12 de la Ley N° 26887."
    references = detect_references(text)

    assert references[0].origin_text in text
    assert "artículo" in references[0].origin_text
