from datetime import date
from pathlib import Path

from leyes_pe.ingestion.cover import (
    CONSTITUTION_KIND,
    extract_consolidation_date,
    identify_declared_laws,
)
from leyes_pe.normalization import normalize_law_kind

FIXTURE = Path(__file__).parent / "fixtures" / "compendium_cover.txt"


def test_identifies_the_laws_of_a_real_compendium():
    declared_rows = identify_declared_laws(FIXTURE.read_text(encoding="utf-8"))

    identities = [(d.kind, d.number) for d in declared_rows]
    assert ("LEY", "29783") in identities
    assert ("DECRETO SUPREMO", "005-2012-TR") in identities


def test_returns_the_normalized_kind_and_number():
    declared_rows = identify_declared_laws("LEY Nº 31672")

    assert declared_rows[0].kind == "LEY"
    assert declared_rows[0].number == "31672"


def test_recognizes_the_peruvian_law_kinds():
    text = (
        "DECRETO LEGISLATIVO N° 295\n"
        "DECRETO SUPREMO Nº 003-97-TR\n"
        "DECRETO DE URGENCIA N° 014-2019\n"
        "RESOLUCION LEGISLATIVA N° 023-2020\n"
        "DECRETO LEY N° 17355\n"
    )

    identities = [(d.kind, d.number) for d in identify_declared_laws(text)]

    assert identities == [
        ("DECRETO LEGISLATIVO", "295"),
        ("DECRETO SUPREMO", "003-97-TR"),
        ("DECRETO DE URGENCIA", "014-2019"),
        ("RESOLUCION LEGISLATIVA", "023-2020"),
        ("DECRETO LEY", "17355"),
    ]


def test_recognizes_the_declaration_split_in_two_lines():
    text = (
        "LEY DE LA POLICÍA \n"
        "NACIONAL DEL PERÚ\n"
        "Decreto Legislativo \n"
        "Nº 1267\n"
        "REGLAMENTO DE LA \n"
        "LEY DE LA POLICÍA \n"
        "NACIONAL DEL PERÚ\n"
        "Decreto Supremo \n"
        "Nº 012-2025-IN\n"
    )

    identities = [(d.kind, d.number) for d in identify_declared_laws(text)]

    assert identities == [
        ("DECRETO LEGISLATIVO", "1267"),
        ("DECRETO SUPREMO", "012-2025-IN"),
    ]


def test_requires_the_prefix_to_lower_the_line_number():
    text = "NORMAS LEGALES ACTUALIZADAS\nLEY\n2\n"

    assert identify_declared_laws(text) == []


def test_does_not_capture_a_sentence_split_by_the_column_break():
    text = "Aplicación \ndel \nDecreto \nLegislativo Nº 807\nSon aplicables las normas\n"

    assert identify_declared_laws(text) == []


def test_does_not_confuse_a_reference_with_a_declaration():
    text = "conforme a lo dispuesto en la Ley N° 27444 y su reglamento"

    assert identify_declared_laws(text) == []


def test_recognizes_the_sbs_resolution():
    text = (
        "REGLAMENTO DEL PAGO DE \n"
        "PRIMAS DE PÓLIZAS DE SEGUROS\n"
        "RESOLUCIÓN SBS Nº 3198-2013\n"
        "REGLAMENTO PARA LA GESTIÓN \n"
        "Y PAGO DE SINIESTROS\n"
        "RESOLUCIÓN SBS Nº 3202-2013\n"
    )

    identities = [(d.kind, d.number) for d in identify_declared_laws(text)]

    assert identities == [
        ("RESOLUCION SBS", "3198-2013"),
        ("RESOLUCION SBS", "3202-2013"),
    ]


def test_does_not_confuse_a_citation_to_an_sbs_resolution_with_a_declaration():
    only_the_initial_anchor_stops_it = (
        "en el Diario Oficial El Peruano, y \n"
        "deja sin efecto la Resolución SBS Nº 225-2006 \n"
        "que aprobó el Reglamento del Pago de Primas\n"
    )
    only_the_final_anchor_stops_it = (
        "Reglamento de Microseguros aprobado mediante \n"
        "Resolución SBS Nº 14283-2009.\n"
        "Las empresas contarán con un plazo de ciento\n"
    )

    for text in (only_the_initial_anchor_stops_it, only_the_final_anchor_stops_it):
        assert identify_declared_laws(text) == []


def test_recognizes_the_resolution_whose_number_follows_the_qualifier():
    sunarp = (
        "REGLAMENTO DE INSCRIPCIONES \n"
        "DEL REGISTRO DE PREDIOS \n"
        "RESOLUCIÓN DEL SUPERINTENDENTE \n"
        "NACIONAL DE LOS REGISTROS \n"
        "PÚBLICOS Nº 097-2013-SUNARP/SN\n"
        "(Publicada el 4 de mayo de 2013 \n"
        "en el Diario Oficial El Peruano)\n"
    )
    judiciary = (
        "NORMAS PARA LA PUBLICACIÓN \n"
        "DE LA SEPARATA DE SENTENCIAS \n"
        "EN CASACIÓN EN EL DIARIO \n"
        "OFICIAL EL PERUANO\n"
        "RESOLUCIÓN ADMINISTRATIVA \n"
        "DEL TITULAR DEL PLIEGO \n"
        "DEL PODER JUDICIAL \n"
        "Nº 276-2000-SE-TP-CME-PJ\n"
        "(Publicada en el Diario Oficial El Peruano \n"
        "el 25 de agosto de 2000)\n"
    )
    congress = (
        "TEXTO ÚNICO ORDENADO DEL \n"
        "REGLAMENTO DEL CONGRESO \n"
        "DE LA REPÚBLICA\n"
        "RESOLUCIÓN N° 30/05-1998-CCD\n"
        "(Publicado en Separata Especial del Diario Oficial \n"
        "El Peruano, el 30 de mayo de 1998)\n"
    )

    expected = [
        ("RESOLUCION", "097-2013-SUNARP/SN"),
        ("RESOLUCION", "276-2000-SE-TP-CME-PJ"),
        ("RESOLUCION", "30/05-1998-CCD"),
    ]
    obtained = [
        (d.kind, d.number)
        for text in (sunarp, judiciary, congress)
        for d in identify_declared_laws(text)
    ]

    assert obtained == expected


def test_the_qualifier_does_not_enter_the_identity():
    cover = "RESOLUCIÓN Nº 126-2012-SUNARP-SN\n"
    body = (
        "RESOLUCIÓN DEL SUPERINTENDENTE \n"
        "NACIONAL DE LOS REGISTROS \n"
        "PÚBLICOS Nº 126-2012-SUNARP-SN\n"
    )

    identities = [(d.kind, d.number) for d in identify_declared_laws(cover + body)]

    assert identities == [("RESOLUCION", "126-2012-SUNARP-SN")]


def test_does_not_confuse_a_prose_mention_of_a_resolution_with_a_declaration():
    only_the_capitals_stop_it = (
        "Disposición Transitoria y Final del Reglamento \n"
        "de Comprobantes de Pago aprobado por la \n"
        "Resolución de Superintendencia Nº 035-95/SUNAT \n"
        "fue de aplicación incluso a aquellos documentos\n"
    )
    only_the_final_anchor_stops_it = (
        "tal fin.” (*) Artículo modificado por el artículo 1 de la \n"
        "Resolución N° 00065-2026-SUNARP/SN, publicada el \n"
        "19 de mayo de 2026. (*) Conforme al artículo 3 de la \n"
    )

    for text in (
        only_the_capitals_stop_it,
        only_the_final_anchor_stops_it,
    ):
        assert identify_declared_laws(text) == []


def test_the_resolution_number_must_end_in_a_word_character():
    text = (
        "de la Directiva Nº 003-2006-SUNARP/SN aprobada \n"
        "mediante \n"
        "Resolución \n"
        "del \n"
        "Superintendente \n"
        "Nacional de los Registros Públicos Nº 283- \n"
        "2006-SUNARP/SN, \n"
        "la \n"
        "incorporación \n"
    )

    assert identify_declared_laws(text) == []


def test_recognizes_the_constitution_by_its_heading_and_publication_note():
    text = (
        "siguiente Constitución:\n"
        "CONSTITUCIÓN POLÍTICA DEL \n"
        "PERÚ\n"
        "(Publicada en el Diario Oficial El Peruano \n"
        "el 30 de diciembre de 1993)\n"
        "TÍTULO I \n"
        "DE LA PERSONA Y DE LA SOCIEDAD\n"
    )

    identities = [(d.kind, d.number) for d in identify_declared_laws(text)]

    assert identities == [("CONSTITUCION POLITICA DEL PERU", "1993")]


def test_the_constitution_kind_is_already_canonical():
    assert normalize_law_kind(CONSTITUTION_KIND) == CONSTITUTION_KIND


def test_does_not_confuse_the_page_header_with_a_declaration():
    text = (
        "20\nInicio\nNORMAS LEGALES ACTUALIZADAS\n"
        "Constitución Política del Perú\n"
        "Constitución Política del Perú\n"
        "de la Constitución o de las leyes en que incurra \n"
        "el Presidente de la República o que se acuerden \n"
        "en Consejo, aunque salven su voto, a no ser que \n"
        "renuncien inmediatamente.\n"
    )

    assert identify_declared_laws(text) == []


def test_does_not_confuse_a_prose_mention_of_the_constitution_with_a_declaration():
    only_the_final_anchor_stops_it = (
        "cooperan de manera continua y permanente con \n"
        "los Gobiernos Regionales en el marco de la Ley y la \n"
        "Constitución Política del Perú.\n"
        "3. Se relacionan con los otros Poderes del Estado.\n"
    )
    only_the_initial_anchor_stops_it = (
        "De conformidad con lo regulado en el numeral 8 \n"
        "del artículo 118 de la Constitución Política del Perú \n"
        "y en el numeral 3 del artículo 11 de la Ley Nº 29158, \n"
    )

    for text in (only_the_final_anchor_stops_it, only_the_initial_anchor_stops_it):
        assert identify_declared_laws(text) == []


def test_without_declarations_returns_an_empty_list():
    assert identify_declared_laws("NORMAS LEGALES ACTUALIZADAS\nInicio\n") == []


def test_start_points_to_the_received_text_even_if_normalizing_changes_length():
    with_decomposed_accent = "RESOLUCIÓN MODIFICATORIA\nLEY N° 29783\n"
    with_ligature = "MODIﬁCATORIA\nLEY N° 29783\n"

    for text in (with_decomposed_accent, with_ligature):
        declared = identify_declared_laws(text)[0]

        assert text[declared.beginning :].startswith("LEY N° 29783")


def test_does_not_duplicate_the_same_law():
    text = "LEY N° 29783\nLEY DE SEGURIDAD Y SALUD EN EL TRABAJO\nLEY N° 29783\n"

    declared_rows = identify_declared_laws(text)

    assert [(d.kind, d.number) for d in declared_rows] == [("LEY", "29783")]


def test_extracts_the_consolidation_date():
    assert extract_consolidation_date("ACTUALIZADA 08/07/2023") == date(2023, 7, 8)


def test_accepts_a_single_digit_day():
    assert extract_consolidation_date("ACTUALIZADA 2/07/2026") == date(2026, 7, 2)


def test_without_mark_returns_none():
    assert extract_consolidation_date("NORMAS LEGALES ACTUALIZADAS\nInicio\n") is None


def test_does_not_confuse_the_viewer_title_with_the_mark():
    assert extract_consolidation_date("NORMAS LEGALES ACTUALIZADAS") is None


def test_extracts_the_date_from_the_real_cover_split_in_two_lines():
    assert extract_consolidation_date(FIXTURE.read_text(encoding="utf-8")) == date(2022, 4, 28)


def test_the_superintendency_resolution_only_counts_in_capitals():
    heading = "RESOLUCION DE SUPERINTENDENCIA \nNº 007-99/SUNAT\n"
    mention = "Resolución de Superintendencia Nº 035-95/SUNAT \n"

    assert [(d.kind, d.number) for d in identify_declared_laws(heading + mention)] == [
        ("RESOLUCION", "007-99/SUNAT")
    ]
