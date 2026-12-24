from datetime import date

import pytest

from leyes_pe.db.models import FactScope, ValidityAction
from leyes_pe.validity import notes as module
from leyes_pe.validity.notes import extract_notes

STANDARD_NOTE = (
    "os y Adolescentes, según \ncorresponda.” (*) Artículo modificado por el artículo \n"
    "1 de la Ley N° 30819, publicada el 13 de julio de 2018.\n"
    "“Sicariato\nArtículo 108-C.- El que mata a otro por orden, \n"
)

CASE_9 = (
    "(*) Artículo derogado por la única \n"
    "disposición complementaria derogatoria del Decreto \n"
    "Legislativo Nº 1568, publicado el 28 de mayo de 2023, \n"
    "desde su vigencia. Sin embargo, entrará en vigencia \n"
    "a los ciento ochenta días calendario siguientes a la \n"
    "publicación de su Reglamento.\n"
    "Artículo 14.- De la inscripción cuando el \nterreno está registrado\n"
)

UNDATED_NOTE = (
    "tección al consumidor goza también de \n"
    "la facultad de ordenar medidas cautelares.” (*) Artículo \n"
    "modificado por el artículo 1 del Decreto Legislativo \n"
    "N° 1308, publicado el de 30 diciembre de 2016.\n"
    "“Artículo 110.- Sanciones\n"
)

NOTE_WITH_COLUMN_CUT = (
    "Las absoluciones de las consultas particulares serán publicadas en el \n"
    "portal de la SUNAT, en la forma establecida por decreto supremo.” \n"
    "(*) Artículo incorporado por el artículo 6 de la Ley N° 30296, publi- \n"
    "cada el 31 de diciembre de 2014.\n"
)

NOTE_WITHOUT_TRACE_OF_DATE = (
    "(*) La Décima Disposición Final de la Ley N° 28194 fue derogada por la \n"
    "Única Disposición Derogatoria de la Ley N° 28562, Ley que autoriza \n"
    "Crédito Suplementario en el Presupuesto del Sector\n"
    "11 Inicio NORMAS LEGALES ACTUALIZADAS TUO de la Ley para la Lucha Contra la\n"
)

NOTE_WITH_NUMBER = (
    "(*) Artículo 32 modificado \n"
    "por el artículo 1 de la Ley Nº 29463, publicada el 28 de \n"
    "noviembre de 2009.\n"
    "Artículo 33.- El trabajador tiene derecho a \nelegir un solo depositario.\n"
)

ERRATA_NOTE = (
    "(*) \nLiteral rectificado por Fe de Erratas, publicada el 16 \nde julio de 2013.\n"
    "c) Servidor civil de carrera. Es el servidor civil \nque realiza funciones.\n"
)

PARTIAL_REPEAL = (
    "(*) Párrafo derogado por el artículo único de la Ley \n"
    "N° 32145, publicada el 29 de octubre de 2024.\n"
    "No están comprendidos en la función pública los \ntrabajadores de las empresas del Estado.\n"
)

REAL_ANTI_NOTE = (
    "(*) Texto \nvigente debido a que la sentencia de Acción Popular \n"
    "Nº 30989-2023 Lima, publicada el 24 de mayo de 2026, \n"
    "declaró nula la modificación a este artículo producida \n"
    "por el Decreto Supremo N° 001-2002-TR. \n"
    "Artículo 2.- Ámbito de la tercerización\n"
)


def _only(text: str):
    found = extract_notes(text)
    assert len(found) == 1, found
    return found[0]


def test_the_standard_note_gives_action_law_and_date():
    note = _only(STANDARD_NOTE)

    assert note.action is ValidityAction.AMENDED
    assert note.scope is FactScope.FULL_ARTICLE
    assert note.source_law_kind == "LEY"
    assert note.source_law_number == "30819"
    assert note.date_value == date(2018, 7, 13)
    assert note.declared_article is None
    assert note.condition is None


def test_the_offset_points_to_the_mark_within_the_received_text():
    note = _only(STANDARD_NOTE)

    assert STANDARD_NOTE[note.offset : note.offset + 3] == "(*)"


def test_the_note_is_stored_verbatim_and_does_not_cross_to_the_next_article():
    note = _only(CASE_9)

    assert note.text.startswith("(*) Artículo derogado por la única disposición")
    assert note.text.endswith("publicación de su Reglamento.")
    assert "Artículo 14" not in note.text


def test_the_tail_stops_where_the_amended_wording_starts():
    note = _only(STANDARD_NOTE)

    assert note.text.endswith("publicada el 13 de julio de 2018.")
    assert "Sicariato" not in note.text


def test_the_conditional_repeal_of_case_9_is_marked():
    note = _only(CASE_9)

    assert note.action is ValidityAction.REPEALED
    assert note.scope is FactScope.FULL_ARTICLE
    assert note.date_value == date(2023, 5, 28)
    assert note.condition is not None
    assert "ciento ochenta días calendario" in note.condition


def test_the_condition_is_also_sought_in_the_undated_note():
    note = _only(
        "(*) Artículo derogado por la única disposición complementaria \n"
        "derogatoria del Decreto Legislativo Nº 1568, que entrará en vigencia \n"
        "a los ciento ochenta días calendario siguientes a la publicación de \n"
        "su Reglamento.\n"
    )

    assert note.date_value is None
    assert note.condition is not None
    assert "entrará en vigencia" in note.condition


def test_in_the_final_clause_of_the_queue_leaves_the_scope_partial():
    note = _only(
        "(*) Artículo derogado por el artículo 2 de la Ley N° 30201, publicada \n"
        "el 28 de mayo de 2014, en el extremo que se refiere a la reparación civil.\n"
    )

    assert note.action is ValidityAction.REPEALED
    assert note.scope is FactScope.PARTIAL


def test_a_note_without_readable_date_does_not_make_one_up():
    note = _only(UNDATED_NOTE)

    assert note.date_value is None
    assert note.action is ValidityAction.AMENDED
    assert note.source_law_kind == "DECRETO LEGISLATIVO"
    assert note.source_law_number == "1308"


def test_a_note_without_a_read_date_usually_has_it_printed():
    with_cut = _only(NOTE_WITH_COLUMN_CUT)
    with_erratum = _only(UNDATED_NOTE)

    assert with_cut.date_value is None
    assert module.trace_of_date(with_cut.text) == "31 de diciembre"
    assert with_erratum.date_value is None
    assert module.trace_of_date(with_erratum.text) == "30 diciembre"


def test_a_note_whose_text_shows_no_date_gives_no_trace():
    note = _only(NOTE_WITHOUT_TRACE_OF_DATE)

    assert note.date_value is None
    assert note.action is ValidityAction.REPEALED
    assert module.trace_of_date(note.text) is None


def test_the_trace_of_date_is_not_the_measuring_pattern():
    with_cut = "Ley N° 30296, publi- cada el 31 de diciembre de 2014"

    assert module.PATTERN_DATE.search(with_cut) is None
    assert module.trace_of_date(with_cut) == "31 de diciembre"
    assert module.trace_of_date("Decreto Supremo N° 001-2026-EF el 8 de enero de 2026")
    assert module.trace_of_date("publicado en Edicion Extraordinaria el 4 de diciembre de 2023")
    assert module.trace_of_date("por la Unica Disposicion Derogatoria de la Ley N° 28562") is None


def test_the_partial_ambit_repeal_keeps_its_action():
    note = _only(PARTIAL_REPEAL)

    assert note.action is ValidityAction.REPEALED
    assert note.scope is FactScope.PARTIAL


def test_an_errata_note_is_a_declared_origin_without_number():
    note = _only(ERRATA_NOTE)

    assert note.action is ValidityAction.RECTIFIED
    assert note.source_law_kind == "FE DE ERRATAS"
    assert note.source_law_number == ""
    assert note.date_value == date(2013, 7, 16)


def test_a_note_that_numbers_its_article_declares_it():
    note = _only(NOTE_WITH_NUMBER)

    assert note.declared_article == "32"
    assert note.source_law_number == "29463"


def test_the_declared_number_comes_out_in_the_form_ingestion_stores():
    note = _only(
        "(*) Artículo 4-a incorporado por el artículo 2 del Decreto Supremo \n"
        "N° 003-2014-MTC, publicado el 24 de abril de 2014.\n"
    )

    assert note.declared_article == "4-A"


def test_the_tail_of_a_note_does_not_eat_the_next():
    text = (
        "(*) Numeral modificado por el artículo 1 de la Ley N° 31878, \n"
        "publicada el 23 de setiembre de 2023. (*) Numeral modificado por \n"
        "el artículo 1 de la Ley N° 31988, publicada el 20 de marzo de 2024.\n"
    )

    first_row, second_row = extract_notes(text)

    assert first_row.source_law_number == "31878"
    assert second_row.source_law_number == "31988"
    assert "31988" not in first_row.text


def test_a_participle_the_enum_cannot_name_goes_in_as_other(monkeypatch):
    without_rectifying = {k: v for k, v in module.PARTICIPLES.items() if k != "rectificad"}
    monkeypatch.setattr(module, "PARTICIPLES", without_rectifying)

    note = _only(ERRATA_NOTE)

    assert note.action is ValidityAction.OTHER
    assert note.text.startswith("(*) Literal rectificado por Fe de Erratas")


def test_text_without_notes_returns_an_empty_list():
    assert extract_notes("Artículo 1.- La presente Ley entra en vigencia al día siguiente.") == []


def test_a_mark_without_a_note_behind_produces_nothing():
    assert extract_notes("Firma del solicitante (*)\n(*) Adjuntar copia del DNI.") == []


def test_the_anti_note_of_doc_27_produces_no_note():
    assert extract_notes(REAL_ANTI_NOTE) == []


def test_the_guard_rejects_the_note_the_anti_note_denies():
    text = (
        "(*) Artículo modificado por el artículo 1 del Decreto Supremo \n"
        "N° 001-2002-TR, publicado el 8 de mayo de 2002. Texto vigente debido \n"
        "a que la sentencia de Acción Popular Nº 30989-2023 Lima declaró nula \n"
        "la modificación a este artículo.\n"
    )

    assert extract_notes(text) == []


CASE_8 = (
    "” (*) Artículo modificado por el artículo 1 del Decreto Supremo "
    "N° 003-2014-MTC, publicado el 24 de abril de 2014.\n"
    "Artículos 118 y 119.- (*) Artículos derogados por el artículo 2 del "
    "Decreto Supremo Nº 040-2008-MTC, publicado el 18 de noviembre de 2008.\n"
)


def test_the_ambit_is_stored_verbatim_with_its_accents():
    note = _only(STANDARD_NOTE)

    assert note.ambit == "Artículo"


def test_the_partial_ambit_is_the_one_explaining_the_scope():
    partial = _only(PARTIAL_REPEAL)

    assert partial.ambit == "Párrafo"
    assert partial.scope is FactScope.PARTIAL


def test_a_note_without_subject_leaves_the_ambit_as_empty_string():
    note = _only(
        "(*) Modificado por el artículo 1 de la Ley N° 30819, publicada el 13 de julio de 2018.\n"
    )

    assert note.ambit == ""


def test_the_plural_repeal_of_case_8_comes_out_as_complete_article():
    notes = extract_notes(CASE_8)

    assert [n.action for n in notes] == [ValidityAction.AMENDED, ValidityAction.REPEALED]
    repeal = notes[1]
    assert repeal.scope is FactScope.FULL_ARTICLE
    assert repeal.condition is None
    assert repeal.declared_article is None
    assert repeal.ambit == "Artículos"
    assert module.plural_subject(repeal.ambit) is True
    assert module.plural_subject(notes[0].ambit) is False


def test_plural_subject_tells_singular_from_plural():
    for singular in ("Artículo", "Articulo", "El artículo", "Artículo 13", ""):
        assert module.plural_subject(singular) is False, singular
    for plural in ("Artículos", "Articulos", "Los artículos", "Artículos 118 y 119"):
        assert module.plural_subject(plural) is True, plural


def test_plural_subject_does_not_let_the_unknown_ambit_through():
    assert module.plural_subject(None) is True


ROW_SEVENTH_FINAL_PROVISION_OF_27809 = (
    "(*) Disposición derogada por la primera disposición derogatoria del "
    "Decreto Legislativo Nº 1050, publicado el 27 de junio de 2008.\n"
)

ROW_49_OF_26842 = (
    "(*) Capítulo y artículos derogados por la octava disposición transitoria "
    "complementaria, y final de la Ley N° 29459, publicada el 26 de noviembre "
    "de 2009.\n"
)

ROW_149_OF_005_90_PCM = (
    "Los funcionarios, servidores contratados y personal cesante de la entidad "
    "tendrán acceso a los programas de bienestar y/o incentivos en aquellos "
    "aspectos que correspondan.\n"
    "CAPÍTULOS XII Y XIII (*) Capítulos derogados por el inciso h) de la única "
    "disposición complementaria derogatoria del Reglamento General de la Ley "
    "N° 30057, Ley del Servicio Civil, aprobado por el Decreto Supremo "
    "N° 040-2014-PCM, publicado el 13 de junio de 2014.\n"
)


def test_the_provision_ambit_names_the_whole_row():
    note = _only(ROW_SEVENTH_FINAL_PROVISION_OF_27809)

    assert note.ambit == "Disposición"
    assert note.action is ValidityAction.REPEALED
    assert note.scope is FactScope.FULL_ARTICLE


def test_the_plural_of_provision_does_not_name_the_whole_row():
    plural = _only(
        "(*) Disposiciones derogadas por la primera disposición derogatoria "
        "del Decreto Legislativo Nº 1050, publicado el 27 de junio de 2008.\n"
    )

    assert plural.ambit == "Disposiciones"
    assert plural.scope is FactScope.PARTIAL


def test_chapter_and_articles_has_its_own_scope_and_does_not_slip_into_complete():
    note = _only(ROW_49_OF_26842)

    assert note.ambit == "Capítulo y artículos"
    assert note.action is ValidityAction.REPEALED
    assert note.scope is FactScope.CHAPTER_AND_ARTICLES
    assert note.scope is not FactScope.FULL_ARTICLE


def test_bare_chapters_stay_partial_and_this_is_the_false_positive():
    note = _only(ROW_149_OF_005_90_PCM)

    assert note.ambit == "Capítulos"
    assert note.action is ValidityAction.REPEALED
    assert note.scope is FactScope.PARTIAL
    assert len(module.text_without_notes(ROW_149_OF_005_90_PCM, [note]).strip()) > 150


ROW_138_OF_THE_TUO = (
    "(*) Artículo derogado por el artículo 100 del Decreto Legislativo "
    "Nº 953, publicado el 5 de febrero de 2004.\n"
    "(200) Artículo 139.- RECLAMACIÓN CONTRA RESOLUCIONES DE DIVERSA "
    "NATURALEZA Para reclamar resoluciones de diversa natura- leza, el deudor "
    "tributario deberá interponer recursos independientes.\n"
    "(200) Artículo sustituido por el artículo 35 del Decreto Legislativo "
    "Nº 981, publicado el 15 de marzo de 2007.\n"
    "(201) Artículo 140.- SUBSANACIÓN DE REQUI- SITOS DE ADMISIBILIDAD La "
    "Administración Tributaria notificará al reclamante para que subsane las "
    "omisiones que pudieran existir.\n"
)


def test_the_numbered_marker_hides_nothing_now_that_production_sees_it():
    assert module.invisible_heading_numbers(ROW_138_OF_THE_TUO) == []
    assert module.PATTERN_CANDIDATE_HEADING.search(ROW_138_OF_THE_TUO) is not None


def test_the_plural_heading_stays_hidden_because_production_does_not_see_it():
    row_69_of_the_lopj = (
        "(*) Artículo derogado por la tercera disposición final de la Ley "
        "Nº 27539, publicada el 25 de octubre de 2001.\n"
        "Artículos 70, 71.- (*) Artículos derogados por la séptima disposición "
        "final de la Ley Nº 29824, publicada el 3 de enero de 2012.\n"
    )

    assert module.invisible_heading_numbers(row_69_of_the_lopj) == ["70", "71"]


def test_the_numbered_note_is_not_a_heading():
    only_notes = (
        "(200) Artículo sustituido por el artículo 35 del Decreto Legislativo "
        "Nº 981, publicado el 15 de marzo de 2007.\n"
        "(264) Artículo sustituido por el artículo 96 del Decreto Legislativo "
        "Nº 953, publicado el 5 de febrero de 2004.\n"
    )

    assert module.invisible_heading_numbers(only_notes) == []


def test_a_heading_production_does_see_does_not_count_as_hidden():
    assert module.invisible_heading_numbers(CASE_9) == []


def test_the_plural_heading_is_also_seen_from_the_row():
    assert module.invisible_heading_numbers(CASE_8) == ["118", "119"]


def test_a_citation_to_another_article_inside_the_body_is_not_a_heading():
    citation = (
        "salvo que se presente alguno de los supuestos de conservación del "
        "acto a que se refiere el Artículo 14.\n"
        "3. Los actos expresos o los que resulten como consecuencia de la "
        "aprobación automática\n"
    )

    assert module.invisible_heading_numbers(citation) == []
    assert module.invisible_heading_numbers("Artículos 186, 187.- " + citation) == [
        "186",
        "187",
    ]


def test_the_heading_with_suffix_separated_by_a_space_is_knowingly_left_out():
    heading_with_space = (
        "o su equivalente a quince (15) años de aportes.\n"
        "Artículo 115 B. Monto de la pensión con el rango de 10 hasta menos de "
        "15 años de aporte El monto de la pensión es proporcional.\n"
    )

    assert module.invisible_heading_numbers(heading_with_space) == []


def test_the_numbers_of_the_plural_block_come_out_expanded():
    assert module.plural_block_numbers("Artículos 109 al 114.- (*) …") == [
        "109",
        "110",
        "111",
        "112",
        "113",
        "114",
    ]
    assert module.plural_block_numbers("Artículos 70, 71.- (*) …") == ["70", "71"]
    assert module.plural_block_numbers("Artículo 24-A; 24-B; 24-C.- (*) …") == [
        "24-A",
        "24-B",
        "24-C",
    ]


def test_the_row_ingestion_already_split_brings_no_plural_block():
    row_113_of_ep_51_2 = (
        "(*) Artículos derogados por el artículo 3 del Decreto Supremo "
        "N° 026-2003-PRODUCE, publicado el 13 de setiembre de 2003, que aprueba "
        "el Reglamento del Sistema de Seguimiento Satelital - SISESAT.\n"
    )

    assert module.plural_block_numbers(row_113_of_ep_51_2) == []
    assert module.plural_subject(_only(row_113_of_ep_51_2).ambit) is True


def test_the_singular_and_the_numbered_note_are_not_plural_blocks():
    assert module.plural_block_numbers("Artículo 14.- De la inscripción\n") == []
    assert (
        module.plural_block_numbers(
            "(200) Artículo sustituido por el artículo 35 del D.Leg. Nº 981.\n"
        )
        == []
    )


def test_the_census_distributes_all_the_marks_of_the_text():
    text = CASE_8 + "\nFirma del solicitante (*)\n(*) Artículo reubicado por el artículo 3.\n"
    notes = extract_notes(text)
    census = module.census_marks(text, notes)

    assert census.marks == 4
    assert sum(census.by_cause.values()) == census.marks
    assert census.by_cause[module.MarkCause.READ] == len(notes) == 2
    assert census.by_cause[module.MarkCause.WITHOUT_NOTE_FORM] == 1
    assert census.by_cause[module.MarkCause.UNKNOWN_PARTICIPLE] == 1


def test_the_census_counts_the_participles_the_mapping_does_not_know():
    text = (
        "(*) Artículo reubicado por el artículo 3 de la Ley N° 30819, publicada el 13 "
        "de julio de 2018.\n"
    )
    census = module.census_marks(text, extract_notes(text))

    assert census.by_cause[module.MarkCause.UNKNOWN_PARTICIPLE] == 1
    assert census.unknown_participles == {"reubicado": 1}


def test_the_census_separates_the_known_verb_from_the_unreachable_origin():
    text = (
        "(*) Artículo modificado por el artículo 1 de la Resolución SBS N° 809-2019, "
        "publicada el 25 de febrero de 2019.\n"
    )
    census = module.census_marks(text, extract_notes(text))

    assert census.by_cause[module.MarkCause.ORIGIN_NOT_REACHABLE] == 1
    assert census.by_cause[module.MarkCause.UNKNOWN_PARTICIPLE] == 0


def test_the_census_does_not_call_an_anti_note_mark_lost():
    census = module.census_marks(REAL_ANTI_NOTE, extract_notes(REAL_ANTI_NOTE))

    assert census.by_cause[module.MarkCause.ANTI_NOTE] == 1
    assert census.by_cause[module.MarkCause.READ] == 0


def test_the_census_requires_the_notes_of_its_own_text():
    with pytest.raises(ValueError, match="no empiezan en una marca"):
        module.census_marks("Texto sin marcas.", extract_notes(STANDARD_NOTE))


def test_a_participle_outside_the_list_is_a_known_false_negative():
    assert (
        extract_notes(
            "(*) Artículo reubicado por el artículo 3 de la Ley N° 30819, \n"
            "publicada el 13 de julio de 2018.\n"
        )
        == []
    )


ROW_THAT_IS_ITS_OWN_NOTE = (
    "(*) Artículos derogados por el artículo 11 de la Ley N° 27102, publicada el 6 de mayo de 1999."
)

ROW_WITH_TWO_GLUED_NOTES = (
    "(*) Artículo derogado por la tercera disposición final de la Ley "
    "Nº 27539, publicada el 25 de octubre de 2001.\n"
    "Artículos 70, 71.- (*) Artículos derogados por la séptima disposición "
    "final de la Ley Nº 29824, publicada el 3 de enero de 2012.\n"
)

ROW_THAT_KEEPS_ITS_CAPTION = (
    "“Fiscales Provisionales (*) Artículos derogados por el artículo 2 de la "
    "Ley N° 27362, publicada el 31 de octubre de 2000."
)


def _note_in(offset: int, end: int) -> module.ValidityNote:
    return module.ValidityNote(
        action=ValidityAction.REPEALED,
        scope=FactScope.FULL_ARTICLE,
        ambit="Artículo",
        source_law_kind="LEY",
        source_law_number="1",
        date_value=None,
        text="(*)",
        offset=offset,
        end=end,
        declared_article=None,
        condition=None,
    )


def test_the_row_that_is_its_own_note_leaves_nothing():
    text = ROW_THAT_IS_ITS_OWN_NOTE

    assert module.text_without_notes(text, extract_notes(text)).strip() == ""


def test_the_row_keeping_its_caption_returns_it():
    text = ROW_THAT_KEEPS_ITS_CAPTION

    assert "Fiscales Provisionales" in module.text_without_notes(text, extract_notes(text))


def test_two_glued_notes_are_removed_whole():
    text = ROW_WITH_TWO_GLUED_NOTES
    notes = extract_notes(text)

    assert len(notes) == 2
    assert [(n.offset, n.end) for n in notes] == [(0, 130), (130, 240)]
    assert module.text_without_notes(text, notes).strip() == ""


def test_two_overlapping_stretches_merge_into_one():
    text = "0123456789" * 10
    large = _note_in(0, 50)
    inside = _note_in(20, 30)

    assert module.text_without_notes(text, [large, inside]) == text[50:]


def test_the_unordered_notes_give_the_same_rest():
    text = ROW_WITH_TWO_GLUED_NOTES
    notes = extract_notes(text)

    assert module.text_without_notes(text, list(reversed(notes))) == module.text_without_notes(
        text, notes
    )


def test_a_text_in_nfd_is_trimmed_where_it_should():
    import unicodedata

    decomposed = unicodedata.normalize("NFD", ROW_THAT_KEEPS_ITS_CAPTION)
    assert decomposed != ROW_THAT_KEEPS_ITS_CAPTION

    rest = module.text_without_notes(decomposed, extract_notes(decomposed))

    assert rest.strip().endswith("Fiscales Provisionales")


def test_a_text_without_notes_is_returned_whole():
    text = "Artículo 1.- El que mata a otro será reprimido."

    assert module.text_without_notes(text, []) == text
