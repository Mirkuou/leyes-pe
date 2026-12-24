from pathlib import Path

import pytest

from leyes_pe.ingestion.article_body import parse_article_body
from leyes_pe.ingestion.provisions import exempt_stretch

FIXTURE = Path(__file__).parent / "fixtures" / "civil_code_excerpt.txt"


def test_detects_all_the_articles():
    articles = parse_article_body(FIXTURE.read_text(encoding="utf-8"))

    assert [a.number for a in articles] == ["1", "2", "3-A", "Cuarto"]


def test_keeps_the_full_article_text():
    articles = parse_article_body(FIXTURE.read_text(encoding="utf-8"))

    first = articles[0]
    assert first.text.startswith("La persona humana es sujeto de derecho")
    assert "La vida humana comienza con la concepcion." in first.text


def test_assigns_the_current_hierarchy_at_each_point():
    articles = parse_article_body(FIXTURE.read_text(encoding="utf-8"))

    by_number = {a.number: a for a in articles}

    assert by_number["1"].hierarchy == {
        "libro": "LIBRO PRIMERO",
        "libro_nombre": "DERECHO DE LAS PERSONAS",
        "seccion": "SECCION PRIMERA",
        "seccion_nombre": "PERSONAS NATURALES",
        "titulo": "TITULO I",
        "titulo_nombre": "PRINCIPIO DE LA PERSONA",
    }
    assert by_number["3-A"].hierarchy["capitulo"] == "CAPITULO II"
    assert by_number["3-A"].hierarchy["capitulo_nombre"] == "DERECHOS DE LA PERSONA"
    assert by_number["3-A"].hierarchy["libro"] == "LIBRO PRIMERO"


def test_assigns_sequential_order():
    articles = parse_article_body(FIXTURE.read_text(encoding="utf-8"))

    assert [a.order for a in articles] == [0, 1, 2, 3]


def test_text_without_articles_returns_an_empty_list():
    assert parse_article_body("Este texto no contiene articulado alguno.") == []


def test_does_not_confuse_internal_references_with_articles():
    text = (
        "Articulo 1.- Se aplica lo dispuesto en el articulo 5 de la presente ley "
        "y en el Articulo 9 del reglamento.\n\n"
        "Articulo 2.- Segunda disposicion."
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["1", "2"]


def test_order_is_dense_even_if_a_heading_without_body_is_discarded():
    text = "Articulo 1.-\nTITULO II\n\nArticulo 2.- Texto real.\n\nArticulo 3.- Mas texto.\n"

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["2", "3"]
    assert [a.order for a in articles] == [0, 1]


def test_does_not_capture_cross_references_dragged_to_the_start_of_a_line():
    text = (
        "Articulo 1.- El plazo se computa conforme a lo previsto en el\n"
        "articulo 5 de la Ley 27444.\n"
        "No procede prorroga distinta de la del\n"
        "articulo 9. El computo es en dias habiles.\n\n"
        "Articulo 2.- Vigencia."
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["1", "2"]
    assert "articulo 9. El computo es en dias habiles." in articles[0].text


def test_does_not_confuse_the_reference_to_an_added_article():
    text = (
        "Articulo 1.- Se aplica el regimen especial del\n"
        "Articulo 5-A del reglamento aprobado por decreto supremo.\n\n"
        "Articulo 2.- Vigencia."
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["1", "2"]


def test_does_not_capture_the_lines_of_an_index_with_leader_dots():
    text = (
        "INDICE\n"
        "Articulo 1 .................... 3\n"
        "Articulo 2 .................... 4\n\n"
        "Articulo 1.- Texto real del articulado.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["1"]
    assert articles[0].text == "Texto real del articulado."


def test_supports_the_typographic_variants_of_the_heading():
    text = (
        "ARTÍCULO 1.— Raya larga y mayusculas tildadas.\n\n"
        "Artículo 2. Punto solo, sin guion.\n\n"
        "ARTICULO 3º.- Con grado masculino.\n\n"
        "Artículo 4-a.- Sufijo en minuscula por OCR.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["1", "2", "3", "4-A"]


def test_supports_ordinals_in_capitals_and_compound():
    text = (
        "ARTÍCULO PRIMERO.- Disposicion inicial.\n\n"
        "Artículo Décimo Primero.- Disposicion compuesta.\n\n"
        "Articulo Undecimo.- Otra disposicion.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["Primero", "Décimo Primero", "Undecimo"]


def test_tolerates_decomposed_accents_from_the_pdf_extractor():
    text = "Artículo 1.- Texto con tilde descompuesta.\n"

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["1"]


def test_a_line_in_capitals_inside_the_body_does_not_cut_the_article():
    text = (
        "Articulo 1.- Modificase el\n"
        "TITULO II del Codigo Procesal Civil, que queda redactado asi.\n\n"
        "Articulo 2.- Vigencia."
    )

    articles = parse_article_body(text)

    assert len(articles) == 2
    assert "Codigo Procesal Civil" in articles[0].text
    assert articles[0].hierarchy == {}
    assert articles[1].hierarchy == {}


PROVISIONS_BLOCK = (
    "Articulo 1.- Objeto de la ley.\n\n"
    "DISPOSICIONES COMPLEMENTARIAS FINALES\n\n"
    "PRIMERA.- La presente ley entra en vigencia al dia siguiente.\n\n"
    "SEGUNDA.- El Poder Ejecutivo reglamenta en 60 dias.\n"
)


def test_the_provisions_are_not_attributed_to_the_previous_article():
    articles = parse_article_body(PROVISIONS_BLOCK)

    assert articles[0].number == "1"
    assert articles[0].text == "Objeto de la ley."


def test_each_complementary_provision_is_its_own_article():
    articles = parse_article_body(PROVISIONS_BLOCK)

    assert [a.number for a in articles] == ["1", "DCF-Primera", "DCF-Segunda"]
    assert [a.order for a in articles] == [0, 1, 2]
    assert articles[1].text == "La presente ley entra en vigencia al dia siguiente."
    assert articles[1].hierarchy == {"disposiciones": "DISPOSICIONES COMPLEMENTARIAS FINALES"}


def test_two_provision_blocks_do_not_collide_on_the_number():
    text = (
        "Articulo 1.- Objeto de la ley.\n\n"
        "DISPOSICIONES COMPLEMENTARIAS TRANSITORIAS\n\n"
        "PRIMERA.- Regimen transitorio.\n\n"
        "DECIMA PRIMERA.- Ultima transitoria.\n\n"
        "DISPOSICIONES COMPLEMENTARIAS FINALES\n\n"
        "PRIMERA.- Vigencia.\n"
    )

    numbers = [a.number for a in parse_article_body(text)]

    assert numbers == ["1", "DCT-Primera", "DCT-Decima Primera", "DCF-Primera"]
    assert len(numbers) == len(set(numbers))
    assert max(len(n) for n in numbers) <= 32


def test_recognizes_the_variants_of_the_provisions_heading():
    text = (
        "Articulo 1.- Objeto de la ley.\n\n"
        "DISPOSICION COMPLEMENTARIA DEROGATORIA\n\n"
        "UNICA.- Derogase la Ley 26887.\n\n"
        "DISPOSICIONES TRANSITORIAS\n\n"
        "PRIMERA.- Regla transitoria.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["1", "DCD-Unica", "DT-Primera"]
    assert articles[2].hierarchy == {"disposiciones": "DISPOSICIONES TRANSITORIAS"}


def test_block_heading_split_in_two_lines():
    text = (
        "Articulo 1.- Objeto de la norma.\n\n"
        "DISPOSICIONES COMPLEMENTARIAS\n"
        "FINALES\n\n"
        "Primera.- Vigencia de la norma.\n\n"
        "DISPOSICIONES COMPLEMENTARIAS\n"
        "TRANSITORIAS\n\n"
        "Primera.- Regimen temporal aplicable.\n"
    )

    articles = parse_article_body(text)
    numbers = [a.number for a in articles]

    assert "DCF-Primera" in numbers
    assert "DCT-Primera" in numbers
    assert numbers.count("DC-Primera") == 0, "el prefijo genérico las colapsaría"


def test_the_block_adjective_does_not_cross_a_blank_line():
    text = (
        "Articulo 1.- Objeto de la norma.\n\n"
        "DISPOSICIONES COMPLEMENTARIAS\n\n"
        "Primera.- Regla complementaria.\n\n"
        "FINALES\n\n"
        "Segunda.- Otra regla.\n"
    )

    numbers = [a.number for a in parse_article_body(text)]

    assert numbers == ["1", "DC-Primera", "DC-Segunda"]


def test_a_feminine_ordinal_outside_a_block_opens_no_article():
    text = (
        "Articulo 1.- Objeto de la ley.\n\n"
        "PRIMERA.- Esto es parte del cuerpo, no una disposicion.\n\n"
        "Articulo 2.- Vigencia."
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["1", "2"]


def test_compound_ordinals_with_masculine_decimo_open_a_provision():
    text = (
        "Articulo 1.- Objeto de la ley.\n\n"
        "DISPOSICIONES COMPLEMENTARIAS FINALES\n\n"
        "DÉCIMA.- Pagos y devoluciones en exceso.\n\n"
        "Décimo Primera.- Reclamacion.\n\n"
        "Décimo Sétima.- Seguridad Social.\n\n"
        "Décimo Octava.- Ley Penal Tributaria.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == [
        "1",
        "DCF-Décima",
        "DCF-Décimo Primera",
        "DCF-Décimo Sétima",
        "DCF-Décimo Octava",
    ]
    assert articles[1].text == "Pagos y devoluciones en exceso."
    assert articles[-1].text == "Ley Penal Tributaria."


def test_the_tens_and_the_fused_ordinals_open_a_provision():
    text = (
        "Articulo 1.- Objeto de la ley.\n\n"
        "DISPOSICIONES COMPLEMENTARIAS TRANSITORIAS\n\n"
        "Decimotercera.- Forma soldada.\n\n"
        "Vigésima.- Primera de las decenas.\n\n"
        "Vigésimo Segunda.- Decena compuesta.\n\n"
        "TRIGÉSIMA.- En versales.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == [
        "1",
        "DCT-Decimotercera",
        "DCT-Vigésima",
        "DCT-Vigésimo Segunda",
        "DCT-Trigésima",
    ]


def test_widening_the_ordinals_does_not_turn_prose_into_a_provision():
    text = (
        "Articulo 1.- Objeto de la ley.\n\n"
        "Vigésima.- Esto es parte del cuerpo, no una disposicion.\n\n"
        "Décimo Primera.- Tampoco esto.\n\n"
        "Articulo 2.- Vigencia."
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["1", "2"]


def test_general_provisions_is_not_a_provisions_block():
    text = "TITULO I\nDISPOSICIONES GENERALES\n\nArticulo 1.- Objeto de la ley.\n"

    articles = parse_article_body(text)

    assert articles[0].hierarchy == {
        "titulo": "TITULO I",
        "titulo_nombre": "DISPOSICIONES GENERALES",
    }


def test_detects_articles_in_roman_numbering():
    text = (
        "TITULO PRELIMINAR\n\n"
        "Articulo I.- La ley se deroga solo por otra ley.\n\n"
        "Articulo IV.- La ley que establece excepciones no se aplica por analogia.\n\n"
        "ARTÍCULO VII.- El juez debe aplicar la norma juridica pertinente.\n\n"
        "Articulo X.- La Corte Suprema da cuenta al Congreso.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["I", "IV", "VII", "X"]


def test_roman_numbering_does_not_eat_the_ordinals():
    text = "Articulo Cuarto.- Disposicion en ordinal.\n\nArticulo Quinto.- Otra.\n"

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["Cuarto", "Quinto"]


def test_tolerates_the_hard_space_in_the_heading():
    text = "Articulo 1.- Texto separado por espacio duro.\n"

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["1"]


def test_tolerates_invisible_characters_before_the_heading():
    text = (
        "Articulo 1.- Primer articulo.\n"
        "\ufeffArticulo 2.- Precedido de BOM.\n"
        "\u200bArticulo 3.- Precedido de zero-width space.\n"
        "\u2060Articulo 4.- Precedido de word joiner.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["1", "2", "3", "4"]
    assert "Articulo 2" not in articles[0].text


def test_detects_the_heading_preceded_by_an_opening_quote():
    text = (
        "“Artículo 1.- Texto entrecomillado.\n\n"
        '"Artículo 2.- Con comilla recta, que tambien emite el extractor.\n\n'
        "“ Artículo 3.- Con espacio entre la comilla y la palabra.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["1", "2", "3"]
    assert articles[0].text == "Texto entrecomillado."


def test_detects_the_heading_preceded_by_two_opening_quotes():
    text = (
        "““Artículo 292.- La representación de la sociedad conyugal.\n\n"
        '""Artículo 293.- Con comilla recta repetida.\n\n'
        "“ “ Artículo 294.- Con espacios entre las dos comillas.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["292", "293", "294"]
    assert articles[0].text == "La representación de la sociedad conyugal."


def test_a_quoted_article_does_not_absorb_the_previous_one():
    text = (
        "Artículo 7.- Todos tienen derecho a la proteccion de su salud.\n"
        "“Artículo 7-A.- El Estado reconoce el derecho de toda persona al agua\n"
        "potable.” (*) Articulo incorporado por la Ley N° 30588.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["7", "7-A"]
    assert articles[0].text == "Todos tienen derecho a la proteccion de su salud."
    assert "El Estado reconoce" in articles[1].text
    assert "30588" in articles[1].text
    assert "30588" not in articles[0].text


def test_the_enie_suffix_is_a_letter_of_the_alphabet():
    text = (
        "Artículo 129.- En los casos de los Artículos 125 y 128, si resulta lesion grave.\n"
        "“Artículo 129-Ñ.- El que obliga a una persona a trabajar en condiciones de\n"
        "esclavitud o servidumbre sera reprimido.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["129", "129-Ñ"]
    assert "esclavitud" in articles[1].text
    assert "esclavitud" not in articles[0].text


def test_the_lowercase_suffix_is_unified_with_enie_too():
    articles = parse_article_body("Artículo 129-ñ.- El que obliga a una persona.\n")

    assert [a.number for a in articles] == ["129-Ñ"]


def test_a_quoted_caption_is_not_taken_for_an_article():
    text = (
        "Artículo 107.- El que, a sabiendas, mata a su ascendiente.\n"
        "“Parricidio\n"
        "“La ley establece la entidad del Gobierno Nacional que administra.\n"
        "“CAPÍTULO VI\n"
        "Artículo 108.- Sera reprimido con pena privativa de libertad.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["107", "108"]
    assert "Parricidio" in articles[0].text


def test_the_heading_quote_does_not_stay_in_the_article_text():
    text = "Artículo 1.- Primero.\n“Artículo 2.- Segundo.\n"

    articles = parse_article_body(text)

    assert articles[0].text == "Primero."
    assert articles[1].text == "Segundo."
    assert "“" not in articles[0].text
    assert "“" not in articles[1].text


def test_detects_the_heading_split_by_the_column_break():
    text = (
        "Artículo \n132.- \nDerogado.\n"
        "Artículo \n133.- \nLas instituciones proporcionaran las historias clinicas.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["132", "133"]
    assert articles[0].text == "Derogado."
    assert "instituciones" in articles[1].text


def test_an_article_with_split_heading_does_not_absorb_the_previous_one():
    text = (
        "Artículo \n132.- \n(*) Artículo derogado por el artículo 3 del D.S. 061-2007-EF.\n"
        "Responsabilidad de instituciones de salud\n"
        "Artículo \n133.- \nLas instituciones publicas y privadas del Sector Salud.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["132", "133"]
    assert "instituciones publicas" not in articles[0].text
    assert "instituciones publicas" in articles[1].text


def test_a_blank_line_cuts_the_split_heading():
    text = "Artículo 1.- Primero.\n\nArtículo \n\n2.- \nEsto no abre un articulo.\n"

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["1"]


def test_detects_the_provision_preceded_by_an_opening_quote():
    text = (
        "Articulo 1.- Objeto de la ley.\n\n"
        "DISPOSICIONES FINALES\n\n"
        "Primera.- El presente Reglamento entra en vigencia al dia siguiente.\n\n"
        "“Segunda.- Las normas del presente Reglamento respetan la normativa laboral.\n\n"
        '"Tercera.- Con comilla recta.\n'
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["1", "DF-Primera", "DF-Segunda", "DF-Tercera"]
    assert articles[2].text.startswith("Las normas del presente Reglamento")


def test_a_quoted_provision_does_not_absorb_the_previous_one():
    text = (
        "Articulo 1.- Objeto.\n\n"
        "DISPOSICIONES FINALES\n\n"
        "Primera.- El presente Reglamento entra en vigencia.\n\n"
        "“Segunda.- Las normas sobre Regimen Laboral.” (*) Disposición modificada por\n"
        "el artículo 2 de la Resolución Legislativa del Congreso N° 7-2012-CR.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["1", "DF-Primera", "DF-Segunda"]
    assert articles[1].text == "El presente Reglamento entra en vigencia."
    assert "7-2012-CR" in articles[2].text
    assert "7-2012-CR" not in articles[1].text


def test_a_quoted_paragraph_is_not_taken_for_a_provision():
    text = (
        "Articulo 1.- Objeto de la ley.\n\n"
        "“Primera cuestion: esto es prosa, no una disposicion.\n\n"
        "Articulo 2.- Vigencia.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["1", "2"]


def test_keeps_the_line_boundaries_of_the_items():
    text = (
        "Articulo 1.- Son derechos de la persona:\n"
        "    a) el derecho a la vida y a la\n"
        "    integridad,\n"
        "    b) el derecho a la identidad,\n"
        "    c) el derecho al honor.\n"
    )

    articles = parse_article_body(text)

    assert articles[0].text.split("\n") == [
        "Son derechos de la persona:",
        "    a) el derecho a la vida y a la integridad,",
        "    b) el derecho a la identidad,",
        "    c) el derecho al honor.",
    ]


def test_expands_typographic_ligatures_that_split_words():
    text = (
        "Articulo 1.- La \ufb01 rma digital tiene la misma validez.\n"
        "Articulo 2.- El certi\ufb01 cado digital y la Certi\ufb01 cacion.\n"
        "Articulo 3.- La solucion de con\ufb02 ictos y el con\ufb01 icto.\n"
        "Articulo 4.- Cobertura fotogra\ufb01ca sin espacio detras.\n"
    )

    articles = parse_article_body(text)

    assert "firma digital" in articles[0].text
    assert "certificado digital" in articles[1].text
    assert "Certificacion" in articles[1].text
    assert "conflictos" in articles[2].text
    assert "fotografica" in articles[3].text
    for article in articles:
        assert not any(c in article.text for c in "\ufb00\ufb01\ufb02\ufb03\ufb04")


def test_does_not_glue_words_when_no_lowercase_follows_the_ligature():
    text = (
        "Articulo 1.- El plazo del gra\ufb01 Nacional vence.\n"
        "Articulo 2.- Se aprueba el gra\ufb01 2026 del sector.\n"
    )

    articles = parse_article_body(text)

    assert "grafi Nacional" in articles[0].text
    assert "grafi 2026" in articles[1].text


def test_the_ligatures_do_not_unbalance_the_body_trim():
    text = (
        "TITULO I\n"
        "DE LA FIRMA\n"
        "Articulo 1.- El certi\ufb01 cado acredita la \ufb01 rma.\n"
        "Articulo 2.- Cuerpo del segundo, sin ligaduras.\n"
        "Articulo 3.- Tercero con con\ufb02 icto incluido.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["1", "2", "3"]
    assert articles[0].text == "El certificado acredita la firma."
    assert articles[1].text == "Cuerpo del segundo, sin ligaduras."
    assert articles[2].text == "Tercero con conflicto incluido."
    assert articles[0].hierarchy.get("titulo") == "TITULO I"


def test_detects_the_heading_preceded_by_the_numbered_note_marker():
    text = (
        "(105) Artículo 74.- Primero, con marcador de nota.\n\n"
        "(105) Artículo 75.- RESULTADOS DE LA FISCALIZACION\n\n"
        "(75) Artículo 62-A.- (76) PLAZO DE LA FISCALIZACION DEFINITIVA\n\n"
        "Artículo 76.- Sin marcador, por la via de siempre.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["74", "75", "62-A", "76"]
    assert articles[2].text.startswith("(76) PLAZO DE LA FISCALIZACION")
    assert "Artículo 75" not in articles[0].text


def test_the_numbered_marker_before_a_prose_note_opens_no_article():
    text = (
        "Artículo 33.- Primero, el unico articulo de verdad.\n"
        "(39) Artículo sustituido por el artículo 4 del Decreto Legislativo Nº 969.\n"
        "(105) Artículo incorporado por el artículo 18 de la Ley Nº 27038.\n"
        "(*) Artículo modificado por el artículo 2 de la Ley N° 31962.\n"
        "(151) artículos, once (11) Titulos, cuatro (4) Secciones.\n"
        "(24) Artículos y una (01) disposicion final. (*) Rectificado\n"
        "(ABC) Artículo 5.- El marcador no es de digitos: no abre nada.\n"
        "(12345) Artículo 6.- Cinco digitos tampoco.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["33"]
    assert "Decreto Legislativo Nº 969" in articles[0].text
    assert "(ABC) Artículo 5" in articles[0].text
    assert "(12345) Artículo 6" in articles[0].text


def test_the_numbered_marker_mid_line_opens_no_article():
    text = (
        "“Artículo 262-D.- (2) Artículo derogado por la Ley Nº 26887.\n"
        "El plazo se computa conforme al (3) Artículo 5.- y siguientes.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["262-D"]
    assert "(2) Artículo derogado" in articles[0].text
    assert "(3) Artículo 5" in articles[0].text


def test_detects_the_provision_preceded_by_the_numbered_note_marker():
    text = (
        "Artículo 1.- Objeto.\n\n"
        "DISPOSICIONES FINALES\n\n"
        "(272) Primera.- Tratandose de deudores en proceso de reestructuracion.\n\n"
        "(274) Sexta.- Se autoriza a la Administracion Tributaria a sustituir su archivo.\n\n"
        "Séptima.- Sin marcador, por la via de siempre.\n\n"
        "(277) Octava.- La SUNAT podra requerir informacion a otras entidades.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == [
        "1",
        "DF-Primera",
        "DF-Sexta",
        "DF-Séptima",
        "DF-Octava",
    ]
    assert "Sexta" not in articles[1].text


def test_the_numbered_marker_does_not_turn_prose_into_a_provision():
    text = (
        "Artículo 1.- Objeto.\n\n"
        "DISPOSICIONES FINALES\n\n"
        "Primera.- La unica disposicion de verdad.\n"
        "(272) Disposicion final modificada por la Ley Nº 27146.\n"
        "(273) primera vez que se aplica, en minuscula y sin puntuacion detras\n"
        "(ABC) Segunda.- El marcador no es de digitos: no abre disposicion.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["1", "DF-Primera"]
    assert "Ley Nº 27146" in articles[1].text
    assert "(ABC) Segunda" in articles[1].text


def test_detects_the_heading_with_the_number_glued_to_the_word():
    text = (
        "Artículo 112.- Mandato\n"
        "Se aplica tambien al contrato de mandato.\n"
        "Artículo113.- Expropiación\n"
        "El asiento de inscripcion de la transferencia de dominio por expropiacion.\n"
        "Artículo 114.- Fideicomiso\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["112", "113", "114"]
    assert articles[1].text.startswith("Expropiación")
    assert "Expropiación" not in articles[0].text


def test_the_zero_separator_is_only_allowed_before_a_digit():
    text = (
        "Artículo 1.- El unico articulo de verdad.\n"
        "ArticuloPrimero.- Esto no abre un articulo.\n"
        "ArticuloIII.- Esto tampoco.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["1"]
    assert "ArticuloPrimero" in articles[0].text
    assert "ArticuloIII" in articles[0].text


def test_the_plural_heading_produces_one_row_per_article():
    text = (
        "Articulo 468.- Fijacion de puntos controvertidos\n"
        "Expedido el auto de saneamiento procesal.\n\n"
        "Articulos 469 a 472.- (*) Articulos derogados por la unica disposicion\n"
        "derogatoria del Decreto Legislativo N 1070, publicado el 28 de junio de 2008.\n\n"
        "Articulo 473.- Juzgamiento anticipado del proceso\n"
        "El Juez comunicara a las partes su decision.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["468", "469", "470", "471", "472", "473"]

    repealed = [a for a in articles if a.number in {"469", "470", "471", "472"}]
    assert all("derogados por la unica disposicion" in a.text for a in repealed)
    assert len({a.text for a in repealed}) == 1

    by_number = {a.number: a for a in articles}
    assert "derogados" not in by_number["468"].text


def test_the_plural_with_a_list_too():
    text = (
        "Articulos 118 y 119.- (*) Articulos derogados por el articulo 2 del\n"
        "Decreto Supremo N 040-2008-MTC.\n\n"
        "Articulos 40, 41, 42, 43, 44 y 45.- (*) Articulos derogados por la unica\n"
        "disposicion complementaria derogatoria del Decreto Supremo N 001-2020-JUS.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == [
        "118",
        "119",
        "40",
        "41",
        "42",
        "43",
        "44",
        "45",
    ]


def test_plural_prose_is_not_a_heading():
    text = (
        "Articulo 1.- Objeto\n"
        "La presente ley regula lo dispuesto en los\n"
        "Articulos 57, 58, 59, 60 y 61 de la presente Ley.\n"
        "Tambien aplica lo previsto en los\n"
        "Articulos 14 y 15, precisando sus requisitos,\n"
        "conforme a lo senalado.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["1"]
    assert "Articulos 57, 58, 59, 60 y 61" in articles[0].text


def test_the_index_without_punctuation_is_not_a_heading():
    text = (
        "Tabla de Contenido\n"
        "Articulos 1 al 5\n"
        "Disposiciones generales y ambito de aplicacion de la norma.\n"
        "Articulos 6 al 7\n"
        "Del objeto de la norma y de sus fines.\n\n"
        "Articulo 1.- Objeto de la ley\n"
        "Lo que la ley regula.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["1"]


def test_the_suffix_does_not_give_up_its_hyphen_as_punctuation():
    text = (
        "Articulo 199.- Procedencia\n"
        "El texto verdadero del articulo 199 de esta norma.\n"
        "Lo dispuesto en los Articulos 199, 199-A O 199-B se aplica\n"
        "conforme a las reglas del presente capitulo.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["199"]
    assert "El texto verdadero" in articles[0].text


def test_the_singular_heading_with_a_list_is_plural_too():
    text = (
        "Articulo 24.- Habilitaciones urbanas de oficio\n"
        "Las municipalidades distritales declaran la habilitacion urbana de oficio.\n\n"
        "Articulo 24-A; 24-B; 24-C.-\n"
        "(*) Articulos derogados por la unica Disposicion Complementaria\n"
        "Derogatoria del Decreto Legislativo N 1426.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["24", "24-A", "24-B", "24-C"]
    by_number = {a.number: a for a in articles}
    assert "Las municipalidades distritales" in by_number["24"].text
    assert "derogados" not in by_number["24"].text


def test_the_section_heading_takes_the_name_from_the_next_line():
    text = (
        "SUBCAPÍTULO V\n"
        "Prescripción Adquisitiva\n"
        "Prescripción adquisitiva\n"
        "Artículo 950.- La propiedad inmueble se adquiere por prescripción.\n"
    )

    arts = parse_article_body(text)

    assert arts[0].hierarchy["subcapitulo"] == "SUBCAPÍTULO V"
    assert arts[0].hierarchy["subcapitulo_nombre"] == "Prescripción Adquisitiva"


@pytest.mark.parametrize(
    "following",
    [
        "Artículo 1.- El plazo es de diez días.",
        "CAPÍTULO SEGUNDO",
        "",
        "el presente capítulo regula lo siguiente.",
    ],
)
def test_what_follows_a_heading_is_not_always_its_name(following):
    text = f"CAPÍTULO ÚNICO\n{following}\nArtículo 5.- Texto.\n"

    arts = parse_article_body(text)

    assert "capitulo_nombre" not in arts[0].hierarchy


def test_none_of_the_four_cases_loses_the_ordinal_or_moves_an_article():
    for following in (
        "Artículo 1.- El plazo es de diez días.",
        "CAPÍTULO SEGUNDO",
        "",
        "el presente capítulo regula lo siguiente.",
    ):
        text = f"CAPÍTULO ÚNICO\n{following}\nArtículo 5.- Texto.\n"

        arts = parse_article_body(text)

        assert arts[-1].hierarchy.get("capitulo") is not None, following
        assert arts[-1].number == "5", following


@pytest.mark.parametrize(
    "candidate_row",
    [
        "el presente capítulo regula lo siguiente,",
        ": NORMAS COMUNES A",
        "(*) Rectificado mediante Fe de Erratas,",
        "1. Generalidades",
        "- DISPOSICIONES GENERALES",
    ],
)
def test_the_name_must_start_with_a_capital(candidate_row):
    text = f"CAPÍTULO ÚNICO\n{candidate_row}\ny sigue la prosa en la linea de abajo.\nArtículo 5.- Texto.\n"

    arts = parse_article_body(text)

    assert arts[0].hierarchy["capitulo"] == "CAPÍTULO ÚNICO"
    assert "capitulo_nombre" not in arts[0].hierarchy


def test_a_heading_does_not_eat_the_next_one_as_if_it_were_its_name():
    text = (
        "TÍTULO PRELIMINAR\n"
        "TÍTULO I\n"
        "PRINCIPIO DE LA PERSONA\n"
        "Sujeto de derecho\n"
        "Artículo 1.- La persona humana es sujeto de derecho.\n"
    )

    arts = parse_article_body(text)

    assert arts[0].hierarchy["titulo"] == "TÍTULO I"
    assert arts[0].hierarchy["titulo_nombre"] == "PRINCIPIO DE LA PERSONA"


def test_the_caption_of_the_first_article_does_not_become_a_section_name():
    text = (
        "TÍTULO PRELIMINAR\n"
        "Abrogación de la ley\n"
        "Artículo I.- La ley se deroga sólo por otra ley.\n"
    )

    arts = parse_article_body(text)

    assert arts[0].hierarchy["titulo"] == "TÍTULO PRELIMINAR"
    assert "titulo_nombre" not in arts[0].hierarchy


def test_the_caption_rule_does_not_swallow_the_section_name():
    text = (
        "SUBCAPÍTULO V\n"
        "Prescripción Adquisitiva\n"
        "Prescripción adquisitiva\n"
        "Artículo 950.- La propiedad inmueble se adquiere por prescripción.\n"
    )

    arts = parse_article_body(text)

    assert arts[0].hierarchy["subcapitulo_nombre"] == "Prescripción Adquisitiva"


def test_the_caption_rule_costs_legitimate_section_names():
    text = (
        "CAPÍTULO I\n"
        "De los actos administrativos\n"
        "Artículo 1.- Son actos administrativos las declaraciones.\n"
    )

    arts = parse_article_body(text)

    assert arts[0].hierarchy["capitulo"] == "CAPÍTULO I"
    assert "capitulo_nombre" not in arts[0].hierarchy
    assert arts[0].caption == "De los actos administrativos"


def test_a_blank_line_separates_the_heading_from_its_name():
    text = (
        "CAPÍTULO ÚNICO\n"
        "\n"
        "Disposiciones sobre el plazo\n"
        "que se aplican al procedimiento.\n"
        "Artículo 5.- Texto.\n"
    )

    arts = parse_article_body(text)

    assert arts[0].hierarchy["capitulo"] == "CAPÍTULO ÚNICO"
    assert "capitulo_nombre" not in arts[0].hierarchy


def test_the_name_falls_with_its_ordinal_when_the_section_changes():
    text = (
        "CAPÍTULO II\n"
        "De los actos administrativos\n"
        "Que se enumeran a continuación.\n"
        "Artículo 1.- Primero.\n"
        "CAPÍTULO III\n"
        "\n"
        "Artículo 2.- Segundo.\n"
    )

    arts = parse_article_body(text)

    by_number = {a.number: a for a in arts}
    assert by_number["1"].hierarchy["capitulo_nombre"] == "De los actos administrativos"
    assert by_number["2"].hierarchy["capitulo"] == "CAPÍTULO III"
    assert "capitulo_nombre" not in by_number["2"].hierarchy


def test_a_higher_level_clears_the_names_of_the_lower_ones():
    text = (
        "LIBRO PRIMERO\n"
        "DERECHO DE LAS PERSONAS\n"
        "TÍTULO I\n"
        "PRINCIPIO DE LA PERSONA\n"
        "Sujeto de derecho\n"
        "Artículo 1.- Primero.\n"
        "LIBRO SEGUNDO\n"
        "ACTO JURÍDICO\n"
        "Definición de acto jurídico\n"
        "Artículo 140.- Segundo.\n"
    )

    arts = parse_article_body(text)

    by_number = {a.number: a for a in arts}
    assert by_number["1"].hierarchy["titulo_nombre"] == "PRINCIPIO DE LA PERSONA"
    assert by_number["140"].hierarchy == {
        "libro": "LIBRO SEGUNDO",
        "libro_nombre": "ACTO JURÍDICO",
    }


def test_the_ordinal_does_not_take_the_glued_name():
    text = "SUB CAPÍTULO  I\nDe los bienes\nY de sus frutos\nArtículo 885.- Son inmuebles.\n"

    arts = parse_article_body(text)

    assert arts[0].hierarchy["subcapitulo"] == "SUB CAPÍTULO  I"
    assert "\n" not in arts[0].hierarchy["subcapitulo"]
    assert arts[0].hierarchy["subcapitulo_nombre"] == "De los bienes"


def test_the_name_does_not_take_the_layout_blanks():
    text = "CAPÍTULO I\n   Prescripción   Adquisitiva   \nDe los plazos\nArtículo 950.- Texto.\n"

    arts = parse_article_body(text)

    assert arts[0].hierarchy["capitulo_nombre"] == "Prescripción Adquisitiva"


def test_the_compound_article_mark_sees_the_same_as_the_real_patterns():
    import re

    from leyes_pe.ingestion.article_body import (
        ARTICLE_MARK,
        PATTERN_ARTICLE,
        PATTERN_ARTICLE_PLURAL,
    )

    text = (
        "““Artículo 292.- La representación de la sociedad conyugal.\n"
        "(105) Artículo 75.- RESULTADOS DE LA FISCALIZACION\n"
        "Artículo \n133.- \nLas instituciones proporcionaran las historias.\n"
        "Artículo 129-Ñ.- El que obliga a una persona.\n"
        "Artículo113.- Expropiación\n"
        "ARTÍCULO PRIMERO.— Raya larga y mayusculas.\n"
        "Articulo IV.- La ley que establece excepciones.\n"
        "Articulos 469 a 472.- (*) Articulos derogados.\n"
        "Articulo 24-A; 24-B; 24-C.-\n"
        "La presente ley regula lo dispuesto en los\n"
        "Articulos 57, 58, 59, 60 y 61 de la presente Ley.\n"
        "ArticuloPrimero.- Esto no abre un articulo.\n"
    )

    for_real = {m.start() for m in PATTERN_ARTICLE.finditer(text)} | {
        m.start() for m in PATTERN_ARTICLE_PLURAL.finditer(text)
    }
    compound = {m.start() for m in re.finditer(ARTICLE_MARK, text, re.MULTILINE)}

    assert for_real == compound
    assert len(for_real) == 9


def test_the_provisions_block_gains_no_name():
    text = (
        "Artículo 1.- Objeto de la ley.\n"
        "DISPOSICIONES COMPLEMENTARIAS\n"
        "FINALES\n"
        "Primera.- Vigencia de la norma.\n"
    )

    arts = parse_article_body(text)

    assert arts[-1].number == "DCF-Primera"
    assert arts[-1].hierarchy == {"disposiciones": "DISPOSICIONES COMPLEMENTARIAS FINALES"}


def test_what_is_glued_to_the_article_is_its_caption_and_not_the_section_name():
    text = (
        "TÍTULO PRELIMINAR\n"
        "Abrogación de la ley\n"
        "Artículo I.- La ley se deroga sólo por otra ley.\n"
    )

    arts = parse_article_body(text)

    assert arts[0].caption == "Abrogación de la ley"
    assert "titulo_nombre" not in arts[0].hierarchy


def test_with_section_name_and_caption_each_goes_to_its_place():
    text = (
        "SUBCAPÍTULO V\n"
        "Prescripción Adquisitiva\n"
        "Prescripción adquisitiva\n"
        "Artículo 950.- La propiedad inmueble se adquiere.\n"
    )

    arts = parse_article_body(text)

    assert arts[0].hierarchy["subcapitulo_nombre"] == "Prescripción Adquisitiva"
    assert arts[0].caption == "Prescripción adquisitiva"


def test_the_caption_no_longer_hangs_from_the_previous_article():
    text = (
        "Artículo 1978.- También es responsable del daño aquel que incita.\n"
        "Responsabilidad por daño causado por animal\n"
        "Artículo 1979.- El dueño de un animal debe reparar el daño.\n"
    )

    arts = parse_article_body(text)

    assert arts[0].caption is None
    assert "animal" not in arts[0].text
    assert arts[0].text == "También es responsable del daño aquel que incita."
    assert arts[1].caption == "Responsabilidad por daño causado por animal"


def test_the_caption_the_layout_split_in_two_is_not_recovered():
    text = (
        "Artículo 1978.- También es responsable del daño aquel que incita o ayuda a\n"
        "causarlo. El grado de responsabilidad será determinado por el juez de\n"
        "acuerdo a las circunstancias.\n"
        "Responsabilidad por daño causado por \n"
        "animal\n"
        "Artículo 1979.- El dueño de un animal debe reparar el daño que éste cause.\n"
    )

    arts = parse_article_body(text)

    assert arts[1].caption is None
    assert arts[0].text.endswith("Responsabilidad por daño causado por animal")


def test_an_article_without_caption_says_so_with_none_and_never_an_empty_string():
    text = (
        "Artículo 1.- El plazo es de diez días.\n"
        "\n"
        "Artículo 2.- El cómputo se hace en días hábiles.\n"
    )

    arts = parse_article_body(text)

    assert [a.caption for a in arts] == [None, None]
    assert all(a.caption is not None or a.caption is None for a in arts)
    assert "" not in [a.caption for a in arts]


def test_the_section_heading_is_not_the_caption_of_the_next_article():
    text = "CAPÍTULO ÚNICO\nArtículo 5.- El plazo es de diez días.\n"

    arts = parse_article_body(text)

    assert arts[0].caption is None
    assert arts[0].hierarchy["capitulo"] == "CAPÍTULO ÚNICO"


def test_the_second_line_of_a_split_heading_is_not_a_caption():
    text = (
        "Artículo 49.- El proceso contencioso administrativo se rige por esta ley.\n"
        "DISPOSICIONES \n"
        "COMPLEMENTARIAS FINALES\n"
        "Primera.- Las demandas contra actuaciones de las Autoridades.\n"
    )

    arts = parse_article_body(text)

    assert arts[-1].number == "DCF-Primera"
    assert arts[-1].caption is None
    assert arts[0].text == "El proceso contencioso administrativo se rige por esta ley."
    assert "DISPOSICIONES" not in arts[0].text


def test_the_last_sentence_of_the_previous_article_is_not_the_caption_of_the_next():
    text = (
        "Artículo 1.- El plazo se computa desde el día siguiente.\n"
        "Vencido el plazo se declara la caducidad.\n"
        "Artículo 2.- La caducidad extingue el derecho.\n"
    )

    arts = parse_article_body(text)

    assert arts[1].caption is None
    assert "Vencido el plazo se declara la caducidad." in arts[0].text


def test_it_does_not_jump_upwards_over_a_blank_line():
    text = (
        "Artículo 1.- El plazo es de diez días.\n"
        "Prórroga del plazo\n"
        "\n"
        "Artículo 2.- El cómputo se hace en días hábiles.\n"
    )

    arts = parse_article_body(text)

    assert arts[1].caption is None
    assert "Prórroga del plazo" in arts[0].text


def test_lowercase_prose_is_not_a_caption():
    text = (
        "Artículo 1.- El plazo se computa desde el día siguiente a la\n"
        "notificación del acto administrativo\n"
        "Artículo 2.- La caducidad extingue el derecho.\n"
    )

    arts = parse_article_body(text)

    assert arts[1].caption is None
    assert "notificación del acto administrativo" in arts[0].text


def test_another_article_mark_is_not_the_caption_of_the_article_below():
    text = (
        "Artículo 5.- El plazo se computa en días hábiles.\n"
        "Artículo 6.-\n"
        "Artículo 7.- La caducidad extingue el derecho.\n"
    )

    arts = parse_article_body(text)

    assert [a.number for a in arts] == ["5", "7"]
    assert arts[-1].caption is None


def test_the_tail_of_an_editor_note_is_not_a_caption():
    text = (
        "Artículo 4.- Para efectos de la presente ley se entiende por plazo el\n"
        "que fija la norma. (*) (Texto según el artículo 4 del Decreto\n"
        "Legislativo Nº 1497)\n"
        "Artículo 5.- El cómputo se hace en días hábiles.\n"
    )

    arts = parse_article_body(text)

    assert arts[1].caption is None
    assert arts[0].text.endswith("(Texto según el artículo 4 del Decreto Legislativo Nº 1497)")


def test_a_caption_with_its_own_parentheses_passes():
    text = (
        "Artículo 12.- El sector forestal se organiza según lo previsto.\n"
        "Servicio Nacional Forestal y de Fauna Silvestre (SERFOR)\n"
        "Artículo 13.- El SERFOR es la autoridad nacional forestal.\n"
    )

    arts = parse_article_body(text)

    assert arts[1].caption == "Servicio Nacional Forestal y de Fauna Silvestre (SERFOR)"


def test_the_publication_note_is_not_a_caption():
    text = (
        "Artículo 12.- El plazo de la concesión es de diez años. (*)\n"
        "(*) Artículo modificado por el artículo 2 del Decreto\n"
        "Supremo Nº 017-2019-MTC, publicado el 04 junio 2019\n"
        "Artículo 13.- La concesión se renueva a solicitud de parte.\n"
    )

    arts = parse_article_body(text)

    assert arts[1].caption is None
    assert arts[0].text.endswith("publicado el 04 junio 2019")


@pytest.mark.parametrize(
    "header",
    [
        "TUO del Código Procesal Civil",
        "Código Procesal Penal",
        "Reglamento de la Ley de la Policía Nacional del Perú",
        "Reglamento General de la Ley del Servicio Civil",
        "Ley General de Sociedades",
        "Ley Orgánica de Municipalidades",
        "Texto Único Ordenado del Código Tributario",
        "Constitución Política del Perú",
        "Reglamento para la Gestión Forestal",
        "Reglamento del Congreso de la República",
        "Nueva Ley General de Turismo",
    ],
)
def test_the_caption_naming_a_whole_law_is_discarded(header):
    text = (
        f"Artículo 12.- El plazo de la concesión es de diez años.\n"
        f"{header}\n"
        f"Artículo 13.- La concesión se renueva a solicitud de parte.\n"
    )

    arts = parse_article_body(text)

    assert arts[1].caption is None
    assert header in arts[0].text


@pytest.mark.parametrize(
    "caption",
    [
        "Definición",
        "Formas agravadas",
        "Impedimentos Absolutos",
        "Prescripción adquisitiva",
        "REGLAMENTO INTERNO",
        "Reglamento",
        "LEY APLICABLE Y JURISDICCIÓN",
        "CONSTITUCIÓN SIMULTÁNEA",
        "Constitución de la sociedad",
        "CÓDIGOS DE CONDUCTA",
    ],
)
def test_what_only_looks_like_a_law_name_survives(caption):
    text = (
        f"Artículo 12.- El plazo de la concesión es de diez años.\n"
        f"{caption}\n"
        f"Artículo 13.- La concesión se renueva a solicitud de parte.\n"
    )

    arts = parse_article_body(text)

    assert arts[1].caption == caption


@pytest.mark.parametrize(
    "caption",
    [
        "Aplicación supletoria del Código Civil",
        "Aplicación suplementaria del Código Civil",
        "Derogación del Código Civil de 1936",
    ],
)
def test_a_caption_containing_the_name_of_a_law_survives(caption):
    text = (
        f"Artículo 2112.- Quedan derogadas las disposiciones anteriores.\n"
        f"{caption}\n"
        f"Artículo 2113.- Las normas del presente Código rigen desde su vigencia.\n"
    )

    arts = parse_article_body(text)

    assert arts[1].caption == caption


def test_the_code_branch_would_take_a_code_that_is_not_a_law():
    text = (
        "Artículo 12.- El envase consigna la información del producto.\n"
        "Código de barras del producto\n"
        "Artículo 13.- El código se imprime de forma legible.\n"
    )

    arts = parse_article_body(text)

    assert arts[1].caption is None


def test_the_cross_reference_does_not_tear_off_the_end_of_the_article():
    text = (
        "Artículo 15.- Las resoluciones que emita el Tribunal\n"
        "Administrativo de la Propiedad agotan la vía\n"
        "administrativa y causan estado. Los interesados\n"
        "podrán impugnarlas ante el Sistema Arbitral\n"
        "Especial de la Propiedad, a que se refiere el\n"
        "Artículo 16°.\n"
        "Se exceptúan de recurrir ante el Sistema Arbitral las reclamaciones.\n"
    )

    arts = parse_article_body(text)

    assert [a.number for a in arts] == ["15"]
    assert "a que se refiere el Artículo 16°." in arts[0].text
    assert arts[0].text.endswith("las reclamaciones.")


@pytest.mark.parametrize(
    "caption",
    [
        "TELETRABAJADOR/A",
        "DERECHOS DEL/DE LA TELETRABAJADOR/A",
        "DEL/A BENEFICIARIO/A",
        "DEL /A VOLUNTARIO/A",
        "METALÚRGICAS/OS Y SIDERÚRGICAS/OS",
    ],
)
def test_the_inclusive_gender_suffix_is_not_a_function_word(caption):
    text = (
        f"Artículo 12.- El plazo de la concesión es de diez años.\n"
        f"{caption}\n"
        f"Artículo 13.- La concesión se renueva a solicitud de parte.\n"
    )

    arts = parse_article_body(text)

    assert arts[1].caption == caption


def test_a_candidate_ending_in_a_comma_is_not_a_caption():
    text = (
        "Artículo 7.- El contratista responde por la ejecución de la obra\n"
        "Del incumplimiento de las obligaciones,\n"
        "Artículo 8.- El plazo de subsanación es de diez días hábiles.\n"
    )

    arts = parse_article_body(text)

    assert arts[1].caption is None
    assert arts[0].text.endswith("Del incumplimiento de las obligaciones,")


def test_the_one_letter_function_word_would_take_an_enumerated_label():
    text = (
        "Artículo 12.- El expediente se presenta según el formato aprobado.\n"
        "Anexo A\n"
        "Artículo 13.- El anexo forma parte integrante de la solicitud.\n"
    )

    arts = parse_article_body(text)

    assert arts[1].caption is None


def test_the_caption_does_not_take_the_layout_blanks():
    text = (
        "Artículo 949.- La sola obligación de enajenar hace al acreedor dueño.\n"
        "   Prescripción   adquisitiva   \n"
        "Artículo 950.- La propiedad inmueble se adquiere.\n"
    )

    arts = parse_article_body(text)

    assert arts[1].caption == "Prescripción adquisitiva"


def test_with_a_heading_in_between_the_previous_article_loses_not_one_character():
    text = (
        "Artículo 949.- La sola obligación de enajenar hace al acreedor dueño.\n"
        "SUBCAPÍTULO V\n"
        "Prescripción Adquisitiva\n"
        "Prescripción adquisitiva\n"
        "Artículo 950.- La propiedad inmueble se adquiere.\n"
    )

    arts = parse_article_body(text)

    assert arts[0].text == "La sola obligación de enajenar hace al acreedor dueño."
    assert arts[0].caption is None
    assert arts[1].caption == "Prescripción adquisitiva"


def test_the_caption_on_the_first_line_of_the_document_is_not_lost():
    text = "Sujeto de derecho\nArtículo 1.- La persona humana es sujeto de derecho.\n"

    arts = parse_article_body(text)

    assert arts[0].caption == "Sujeto de derecho"


def test_a_document_opening_with_its_articles_does_not_take_its_last_line():
    text = "Artículo 1.- El plazo es de diez días.\nCoda del documento\n"

    arts = parse_article_body(text)

    assert arts[0].caption is None
    assert arts[0].text == "El plazo es de diez días.\nCoda del documento"


def test_the_caption_cannot_leave_the_previous_article_without_a_body():
    text = (
        "Artículo 1.- \nObjeto de la ley\nArtículo 2.- La presente ley regula el procedimiento.\n"
    )

    arts = parse_article_body(text)

    assert [a.number for a in arts] == ["1", "2"]
    assert arts[0].text == "Objeto de la ley"
    assert arts[1].caption is None


def test_the_articles_of_a_plural_heading_share_its_caption():
    text = (
        "Artículo 468.- El proceso se sujeta a las reglas del presente título.\n"
        "Excepciones procesales\n"
        "Artículos 469 a 471.- (*) Artículos derogados.\n"
    )

    arts = parse_article_body(text)

    assert [a.number for a in arts] == ["468", "469", "470", "471"]
    assert [a.caption for a in arts[1:]] == ["Excepciones procesales"] * 3


class TestCitedInBlock:
    TEXT = (
        "Artículo 1.- Objeto\nLa presente ley regula el procedimiento.\n"
        "DISPOSICIONES COMPLEMENTARIAS MODIFICATORIAS\n"
        "PRIMERA.- Modifícase el artículo 42 de la Ley Nº 26636, en los "
        "siguientes términos:\n"
        "“Artículo 42.- Competencia de las salas laborales\n"
        "Las salas laborales conocen de las pretensiones en materia de...”\n"
    )

    def test_the_body_article_carries_no_mark(self):
        parsed_articles = parse_article_body(self.TEXT)
        first = next(a for a in parsed_articles if a.number == "1")
        assert first.cited is False

    def test_the_real_provision_carries_no_mark(self):
        parsed_articles = parse_article_body(self.TEXT)
        provision = next(a for a in parsed_articles if a.number.endswith("-Primera"))
        assert provision.cited is False

    def test_the_cited_text_carries_mark_and_origin(self):
        parsed_articles = parse_article_body(self.TEXT)
        citation = next(a for a in parsed_articles if a.number == "42")
        assert citation.cited is True
        assert citation.origin == ("LEY", "26636")

    def test_final_block_does_not_mark(self):
        text = self.TEXT.replace(
            "DISPOSICIONES COMPLEMENTARIAS MODIFICATORIAS",
            "DISPOSICIONES COMPLEMENTARIAS FINALES",
        )
        without_clause = text.replace(
            "Modifícase el artículo 42 de la Ley Nº 26636, en los siguientes términos:",
            "Rige mañana.",
        )
        assert all(a.cited is False for a in parse_article_body(without_clause))
        assert [a.number for a in parse_article_body(text) if a.cited] == ["42"]


class TestAnnexSignature:
    ANNEX = (
        "Artículo 1.- Objeto\n"
        "Apruébase el Reglamento del Registro de Deudores Alimentarios Morosos.\n"
        "DISPOSICIÓN COMPLEMENTARIA DEROGATORIA\n"
        "ÚNICA.- Derógase el Decreto Supremo Nº 002-2007-JUS.\n"
    ) + "".join(
        f"Artículo {number}.- El REDAM inscribe a los deudores alimentarios morosos.\n"
        for number in range(1, 18)
    )

    TWO_CITATIONS = (
        "Artículo 1.- Objeto\nLa presente ley regula el procedimiento.\n"
        "DISPOSICIONES COMPLEMENTARIAS MODIFICATORIAS\n"
        "PRIMERA.- Modifícase el artículo 42 de la Ley Nº 26636, en los "
        "siguientes términos:\n"
        "“Artículo 42.- Competencia de las salas laborales\n"
        "Las salas laborales conocen de las pretensiones en materia laboral.”\n"
        "SEGUNDA.- Modifícase el artículo 7 del Decreto Legislativo Nº 635, en "
        "los siguientes términos:\n"
        "“Artículo 7.- Ámbito de aplicación\n"
        "El presente artículo se aplica a los procedimientos en curso.”\n"
    )

    DENSE_CITATION = (
        (
            "Artículo 1.- Objeto\nLa presente ley regula el procedimiento.\n"
            "DISPOSICIONES COMPLEMENTARIAS MODIFICATORIAS\n"
            "PRIMERA.- Modifícanse los artículos 19 al 28 del Código Procesal "
            "Civil, en los términos siguientes:\n"
        )
        + "".join(
            f"“Artículo {number}.- La competencia se determina por la materia.”\n"
            for number in range(19, 29)
        )
        + ("DISPOSICIÓN COMPLEMENTARIA DEROGATORIA\nÚNICA.- Derógase la Ley Nº 26636.\n")
    )

    def test_a_dense_annex_stretch_is_exempted_whole(self):
        parsed_articles = parse_article_body(self.ANNEX)

        assert len(parsed_articles) == 19
        assert all(a.cited is False for a in parsed_articles)
        assert all(a.origin is None for a in parsed_articles)

    def test_a_low_density_stretch_is_marked(self):
        parsed_articles = parse_article_body(self.TWO_CITATIONS)

        assert [a.number for a in parsed_articles if a.cited] == ["42", "7"]
        assert [a.origin for a in parsed_articles if a.cited] == [
            ("LEY", "26636"),
            ("DECRETO LEGISLATIVO", "635"),
        ]

    def test_a_dense_stretch_ending_in_another_citation_block_is_marked(self):
        parsed_articles = parse_article_body(self.DENSE_CITATION)

        assert [a.number for a in parsed_articles if a.cited] == [
            str(number) for number in range(19, 29)
        ]
        assert all(a.origin is None for a in parsed_articles if a.cited)

    def test_the_pure_signature_exempts_the_dense_stretch(self):
        assert exempt_stretch([True] + [False] * 17, False) is True

    def test_the_pure_signature_does_not_exempt_below_the_threshold(self):
        assert exempt_stretch([True] + [False] * 8, False) is False

    def test_the_pure_signature_on_an_empty_stretch_does_not_exempt(self):
        assert exempt_stretch([], False) is False

    def test_the_pure_signature_vetoes_the_stretch_ending_in_another_citation_block(self):
        assert exempt_stretch([True] + [False] * 17, True) is False

    def test_a_plural_heading_never_carries_a_mark(self):
        text = self.TWO_CITATIONS.replace(
            "SEGUNDA.- Modifícase el artículo 7 del Decreto Legislativo Nº 635, "
            "en los siguientes términos:\n"
            "“Artículo 7.- Ámbito de aplicación\n"
            "El presente artículo se aplica a los procedimientos en curso.”\n",
            "Artículos 469 a 471.- (*) Artículos derogados.\n",
        )

        parsed_articles = parse_article_body(text)

        assert [a.number for a in parsed_articles] == [
            "1",
            "DCM-Primera",
            "42",
            "469",
            "470",
            "471",
        ]
        assert [a.number for a in parsed_articles if a.cited] == ["42"]

    def test_two_consecutive_citation_blocks_are_two_stretches_and_not_one(self):
        text = (
            "Artículo 1.- Objeto\nLa presente ley regula el procedimiento.\n"
            "DISPOSICIONES COMPLEMENTARIAS MODIFICATORIAS\n"
            "PRIMERA.- Modifícase el artículo 42 de la Ley Nº 26636, en los "
            "siguientes términos:\n"
            "“Artículo 42.- Competencia de las salas laborales\n"
            "Las salas laborales conocen de las pretensiones en materia laboral.”\n"
            "DISPOSICIÓN COMPLEMENTARIA DEROGATORIA\n"
            "ÚNICA.- Derógase el Decreto Supremo Nº 002-2007-JUS.\n"
        ) + "".join(
            f"Artículo {number}.- El REDAM inscribe a los deudores alimentarios morosos.\n"
            for number in range(1, 18)
        )

        parsed_articles = parse_article_body(text)

        assert len(parsed_articles) == 21
        assert [a.number for a in parsed_articles if a.cited] == ["42"]

    def test_a_dense_stretch_ending_in_the_final_provisions_is_exempted(self):
        text = self.ANNEX + (
            "DISPOSICIONES COMPLEMENTARIAS FINALES\n"
            "PRIMERA.- El presente Decreto Supremo entra en vigencia al día "
            "siguiente de su publicación.\n"
        )

        parsed_articles = parse_article_body(text)

        assert [a.number for a in parsed_articles][-1] == "DCF-Primera"
        assert all(a.cited is False for a in parsed_articles)

    def test_the_clause_travels_with_the_stretch_and_is_not_inherited_from_the_neighbor(self):
        text = (
            "Artículo 1.- Objeto\nLa presente ley regula el procedimiento.\n"
            "DISPOSICIONES COMPLEMENTARIAS MODIFICATORIAS\n"
            "PRIMERA.- Modifícanse los artículos 3 y 9 de la Ley Nº 27693, "
            "Ley que crea la Unidad de Inteligencia Financiera, en los "
            "siguientes términos:\n"
            "“Artículo 3.- Funciones\n"
            "La UIF-Perú ejerce las funciones que le asigna el artículo 12 de "
            "la Ley Nº 29038.”\n"
            "“Artículo 9.- Registro de operaciones\n"
            "Los sujetos obligados informan conforme a los artículos 377 y 378 "
            "de la Ley Nº 26702.”\n"
        )

        parsed_articles = parse_article_body(text)

        assert [a.number for a in parsed_articles if a.cited] == ["3", "9"]
        assert [a.origin for a in parsed_articles if a.cited] == [
            ("LEY", "27693"),
            ("LEY", "27693"),
        ]

    def test_the_clause_does_not_cross_the_stretch_boundary(self):
        text = (
            "Artículo 1.- Objeto\nLa presente ley regula el procedimiento.\n"
            "DISPOSICIONES COMPLEMENTARIAS MODIFICATORIAS\n"
            "PRIMERA.- Modifícase el artículo 42 de la Ley Nº 26636, en los "
            "siguientes términos:\n"
            "“Artículo 42.- Competencia de las salas laborales\n"
            "Las salas laborales conocen de las pretensiones en materia laboral.”\n"
            "DISPOSICIONES DEROGATORIAS\n"
            "“Artículo 5.- El plazo es de diez días hábiles.”\n"
            "DISPOSICIÓN COMPLEMENTARIA MODIFICATORIA\n"
            "ÚNICA.- Derógase la Ley Nº 12345.\n"
        )

        parsed_articles = parse_article_body(text)

        marked = [a for a in parsed_articles if a.cited]
        assert [a.number for a in marked] == ["42", "5"]
        assert [a.origin for a in marked] == [("LEY", "26636"), None]


class TestReliableOrigin:
    def test_the_clause_resolves_and_the_origin_is_reliable(self):
        text = (
            "Artículo 1.- Objeto\nLa presente ley regula el procedimiento.\n"
            "DISPOSICIONES COMPLEMENTARIAS MODIFICATORIAS\n"
            "PRIMERA.- Modifícase el artículo 42 de la Ley Nº 26636, en los "
            "siguientes términos:\n"
            "“Artículo 42.- Competencia de las salas laborales\n"
            "Las salas laborales conocen de las pretensiones en materia de...”\n"
        )

        parsed_articles = parse_article_body(text)

        citation = next(a for a in parsed_articles if a.cited)
        assert citation.origin == ("LEY", "26636")
        assert citation.reliable_origin is True

    def test_the_backup_resolves_but_the_origin_is_not_reliable(self):
        text = (
            "Artículo 1.- Objeto\nLa presente ley regula la seguridad y salud "
            "en el trabajo.\n"
            "DISPOSICIONES COMPLEMENTARIAS MODIFICATORIAS\n"
            "PRIMERA.- Incorpórase el artículo 168-A al Código Penal, en los "
            "siguientes términos:\n"
            "“Artículo 168-A.- Atentado contra las condiciones de seguridad y "
            "salud en el trabajo\n"
            "El que, deliberadamente, infringiendo las normas de seguridad y "
            "salud en el trabajo, ponga en peligro inminente la vida de sus "
            "trabajadores, será reprimido con pena privativa de libertad. (*) "
            "Disposición modificada por el artículo 2 de la Ley N° 30222.”\n"
        )

        parsed_articles = parse_article_body(text)

        citation = next(a for a in parsed_articles if a.cited)
        assert citation.number == "168-A"
        assert citation.origin == ("LEY", "30222")
        assert citation.reliable_origin is False

    def test_without_any_source_there_is_no_origin_or_mark(self):
        text = (
            "Artículo 1.- Objeto\nLa presente ley regula el procedimiento.\n"
            "DISPOSICIONES COMPLEMENTARIAS MODIFICATORIAS\n"
            "PRIMERA.- Modifícanse los artículos 19 al 28 del Código Procesal "
            "Civil, en los términos siguientes:\n"
            "“Artículo 19.- La competencia se determina por la materia.”\n"
            "“Artículo 20.- El juez conoce de oficio su competencia.”\n"
        )

        parsed_articles = parse_article_body(text)

        marked = [a for a in parsed_articles if a.cited]
        assert [a.number for a in marked] == ["19", "20"]
        assert all(a.origin is None for a in marked)
        assert all(a.reliable_origin is False for a in marked)

    def test_the_own_article_body_never_carries_the_mark(self):
        parsed_articles = parse_article_body(
            "Artículo 1.- Objeto\nLa presente ley regula el procedimiento.\n"
        )

        assert [a.reliable_origin for a in parsed_articles] == [False]


def test_a_citation_falling_at_line_start_after_the_number_sign_opens_no_article():
    text = (
        "Artículo 13.- Información\n"
        "13.2 En el caso de Juntas, el derecho de\n"
        "información de los acreedores se regula por el\n"
        "Artículo 52.\n"
        "13.3. Las entidades administradoras tienen el derecho de acceder.\n"
        "Artículo 14.- Otro\n"
        "El plazo es de diez días.\n"
    )

    arts = parse_article_body(text)

    assert [a.number for a in arts] == ["13", "14"]
    assert "se regula por el Artículo 52." in arts[0].text
    assert arts[0].text.endswith("tienen el derecho de acceder.")


def test_the_comma_above_does_not_turn_the_real_article_into_a_citation():
    text = (
        "Artículo 123.- Traslados\n"
        "(Texto según la segunda disposición complementaria\n"
        "modificatoria del Decreto Legislativo N° 1325),\n"
        "Artículo 124. Conducción de internos\n"
        "La conducción se hace con custodia.\n"
    )

    assert [a.number for a in parse_article_body(text)] == ["123", "124"]


def test_a_provision_with_a_colon_opens_a_provision():
    text = (
        "Artículo 237.- Último artículo.\n"
        "DISPOSICIONES COMPLEMENTARIAS\n"
        "TRANSITORIAS\n"
        "Primera: Regulación de concursos excepcionales\n"
        "Los concursos excepcionales se regirán por las normas del MINEDU.\n"
        "Segunda: Profesores de Educación Básica Especial\n"
        "Se permitirá la postulación de profesores con experiencia.\n"
    )

    numbers = [a.number for a in parse_article_body(text)]

    assert numbers == ["237", "DCT-Primera", "DCT-Segunda"]


def test_the_provision_naming_itself_has_its_own_category():
    text = (
        "Artículo 394.- Último artículo.\n"
        "TÍTULO XVII\n"
        "DISPOSICIONES TRANSITORIAS Y FINALES\n"
        "Primera Disposición Transitoria\n"
        "Mientras no se implemente el Documento Nacional de Identidad, rige el libro.\n"
        "“Segunda Disposición Transitoria\n"
        "El Jurado Nacional de Elecciones expide las normas reglamentarias.”\n"
        "Primera Disposición Final\n"
        "La presente ley entra en vigencia al día siguiente.\n"
        "“Décima Tercera Disposición Complementaria\n"
        "Final.- Situaciones de tenencia.\n"
    )

    numbers = [a.number for a in parse_article_body(text)]

    assert numbers == ["394", "DT-Primera", "DT-Segunda", "DF-Primera", "DCF-Décima Tercera"]


def test_in_an_amending_block_the_cited_provision_opens_no_provision():
    text = (
        "DISPOSICIONES MODIFICATORIAS\n"
        "Tercera.- Modifícase la Tercera Disposición Final del Decreto Legislativo\n"
        "709, que queda redactada de la siguiente manera:\n"
        "“Tercera Disposición Final.- Las pretensiones de restitución de inmuebles se\n"
        "tramitan en la vía sumarísima.”\n"
        "“Quinta: Registro de empresas que efectúan operaciones de cambio.”\n"
    )

    arts = parse_article_body(text)

    assert [a.number for a in arts] == ["DM-Tercera"]
    assert "Registro de empresas" in arts[0].text


def test_the_ordinal_split_in_two_lines_or_fused_opens_its_provision():
    text = (
        "DISPOSICIONES COMPLEMENTARIAS\n"
        "TRANSITORIAS\n"
        "Primera: Concursos excepcionales\n"
        "Se rigen por resolución ministerial.\n"
        "“Decima \n"
        "Primera: \n"
        "Procedimiento excepcional de evaluación.\n"
        "“Decimoctava: Convocatoria\n"
        "La convocatoria se hace con anticipación.\n"
    )

    numbers = [a.number for a in parse_article_body(text)]

    assert numbers == ["DCT-Primera", "DCT-Decima Primera", "DCT-Decimoctava"]


def test_the_heading_with_one_word_per_line_opens_its_provision():
    text = (
        "DISPOSICIONES COMPLEMENTARIAS\n"
        "TRANSITORIAS \n"
        "Primera \n"
        "Disposición \n"
        "Complementaria \n"
        "Transitoria: Reglas de aplicación temporal \n"
        "Los procedimientos siguen sus propias reglas.\n"
        "“Quinta \n"
        "Disposición \n"
        "Complementaria \n"
        "Transitoria: \n"
        "Competencia del tribunal del servicio civil.\n"
    )

    assert [a.number for a in parse_article_body(text)] == ["DCT-Primera", "DCT-Quinta"]


@pytest.mark.parametrize(
    "citation",
    [
        "según la norma citada (Sexta\nSexta Disposición Complementaria\nTransitoria de la Ley Nº 26979).\n",
        "(Texto según su\nPrimera Disposición Complementaria Modificatoria\ndel Decreto Legislativo N° 1205)\n",
        "salvo las reglas establecidas \nen \nla \nSétima \nDisposición Complementaria.\n",
    ],
)
def test_a_provision_cited_mid_sentence_opens_no_provision(citation):
    text = (
        "DISPOSICIONES COMPLEMENTARIAS FINALES\n"
        "Primera.- Las reglas se aplican desde mañana,\n" + citation + "Segunda.- Otra regla.\n"
    )

    arts = parse_article_body(text)

    assert [a.number for a in arts] == ["DCF-Primera", "DCF-Segunda"]
    assert " ".join(citation.split())[-25:] in " ".join(arts[0].text.split())


def test_the_heading_with_spaced_letters_opens_its_article():
    text = (
        "Artículo 12.- Audiencias\nSe graban en audio y vídeo.\n"
        "“Ar tículo 13.- Notificaciones\nSe notifican por cédula.”\n"
        "A r t í c u l o 2 4 . - E F E C T O S D E L A \nREPRESENTACIÓN\n"
        "Los representados cumplen.\n"
        "A r t í c u l o \n7 6 . - \nR E S O L U C I Ó N \nD E \nDETERMINACIÓN\n"
        "Es el acto de la Administración.\n"
    )

    arts = parse_article_body(text)

    assert [a.number for a in arts] == ["12", "13", "24", "76"]
    assert arts[2].text.startswith("EFECTOS DE LA REPRESENTACIÓN")
    assert arts[3].text.startswith("RESOLUCIÓN DE DETERMINACIÓN")


def test_the_article_with_letter_and_second_number_keeps_the_number():
    text = (
        "Artículo 28-A-1.- Espacios públicos\nSe autorizan.\n"
        "“Artículo 28-A-2.- Intervenciones\nSe autorizan también.”\n"
        "Artículo 28-B.- Obra privada\nRequiere opinión.\n"
    )

    assert [a.number for a in parse_article_body(text)] == ["28-A-1", "28-A-2", "28-B"]


def test_the_letter_without_hyphen_is_part_of_the_number_too():
    text = (
        "Artículo 26.- Liderazgo\nEs del empleador.\n"
        "“Artículo 26 A.- Contratación de una empresa especializada\nNo libera al empleador.”\n"
        "Artículo 27A.- Otra\nVale.\n"
        "Artículo 28 - A.- Y otra\nVale también.\n"
    )

    assert [a.number for a in parse_article_body(text)] == ["26", "26-A", "27-A", "28-A"]


def test_the_odd_scores_of_the_heading_open_an_article():
    text = (
        "Artículo 45 Documentos\nArtículo 46 Archivo\n"
        "Artículo 45.- Documentos\nSe guardan.\n"
        "Artículo. 46.- Información documental\nSe archiva.\n"
        "“Artículo 47: Asistencia técnica\nLa presta el ministerio.”\n"
        "Artículo 48 Renovación del Certificado de\nITSE\n48.1. Se renueva cada dos años.\n"
    )

    assert [a.number for a in parse_article_body(text)] == ["45", "46", "47", "48"]


def test_the_colon_of_another_law_opens_no_article():
    text = (
        "Artículo 39.- Vigencia\nRige mañana.\n"
        "Artículo 40.- Cambios en el reglamento de agencias\nQueda así:\n"
        "“Artículo 7: Otras prohibiciones\nNo pueden cobrar.”\n"
    )

    assert [a.number for a in parse_article_body(text)] == ["39", "40"]


def test_the_article_transcribing_a_final_provision_is_a_citation():
    text = (
        "Artículo 1.- Asuntos\nPueden tramitarse.\n"
        "Artículo 2.- Competencia\nEs competente el Juez.\n"
        "DISPOSICIONES FINALES\n"
        "Primera.- Modifícase el artículo 2 del Decreto Ley Nº 26002 el mismo que queda "
        "redactado de la siguiente manera:\n"
        "“Artículo 2.- El notario es el profesional del derecho autorizado para dar fe.”\n"
        "Segunda.- Vigencia\nRige mañana.\n"
    )

    articles = parse_article_body(text)

    assert [(a.number, a.cited) for a in articles] == [
        ("1", False),
        ("2", False),
        ("DF-Primera", False),
        ("2", True),
        ("DF-Segunda", False),
    ]
    assert articles[3].origin == ("DECRETO LEY", "26002")


def test_a_clause_transcribes_several_articles_and_ends_in_the_own_one():
    text = (
        "Artículo 1.- Objeto\nRegula.\n"
        "Artículo 2.- Cambios\nModifícanse los artículos 53 y 57 de la Ley 27337, así:\n"
        "“Artículo 53.- Competencia\nEs del juez.”\n"
        "“Artículo 57.- Paz\nEs del juez de paz.”\n"
        "Artículo 3.- Vigencia\nRige mañana.\n"
    )

    assert [(a.number, a.cited) for a in parse_article_body(text)] == [
        ("1", False),
        ("2", False),
        ("53", True),
        ("57", True),
        ("3", False),
    ]


def test_a_law_starting_after_a_clause_is_not_a_citation():
    text = (
        "Artículo 6.- Incorpórase un numeral en los términos siguientes:\n"
        "Artículo 1.- Marco\nLa presente Ley desarrolla.\n"
        "Artículo 2.- Principios\nSon.\n"
    )

    assert [a.cited for a in parse_article_body(text)] == [False, False, False]


def test_a_citation_starting_with_its_section_is_a_citation_too():
    text = (
        "Artículo 1.- Modifícase el artículo 153 del Código Penal, en los términos siguientes:\n"
        "“Libro Segundo\nParte Especial\nDelitos […]\n"
        "Artículo 129-A.- Trata de personas\nEl que mediante violencia.”\n"
        "Artículo 2.- Vigencia\nRige mañana.\n"
    )

    assert [(a.number, a.cited) for a in parse_article_body(text)] == [
        ("1", False),
        ("129-A", True),
        ("2", False),
    ]


def test_the_transcribed_provision_is_a_citation_too():
    text = (
        "Artículo 1.- Objeto\nRegula.\n"
        "DISPOSICIONES COMPLEMENTARIAS FINALES\n"
        "Segunda.- Incorpórase la Sétima Disposición Complementaria Final en la Ley Nº 29151, "
        "con el tenor siguiente:\n"
        "“Sétima.- Referencia\nToda mención se entiende hecha.”\n"
        "Tercera.- Vigencia\nRige mañana.\n"
    )

    assert [(a.number, a.cited) for a in parse_article_body(text)] == [
        ("1", False),
        ("DCF-Segunda", False),
        ("DCF-Sétima", True),
        ("DCF-Tercera", False),
    ]


def test_the_quoted_label_opens_its_own_block():
    text = (
        "Artículo 1.- Objeto\nRegula.\n"
        "DISPOSICIONES FINALES Y TRANSITORIAS\n"
        "Segunda.- El Estado garantiza el pago oportuno de las pensiones.\n"
        "“DISPOSICIONES TRANSITORIAS\nESPECIALES”\n"
        "“Segunda.- Para el proceso electoral de 2001, el plazo es otro.”\n"
    )

    assert [a.number for a in parse_article_body(text)] == ["1", "DT-Segunda", "DTE-Segunda"]


def test_the_suffix_of_a_roman_and_of_an_ordinal_is_part_of_the_number():
    text = (
        "TÍTULO PRELIMINAR\nArtículo II.- Soberanía\nDel Estado.\n"
        "“Artículo II-A.- Seguridad\nEl orden interno.”\n"
        "DISPOSICIONES FINALES\nPrimera.- Cambios\nRigen.\n"
        "“Primera-A.- Otros cambios\nTambién rigen.”\n"
    )

    assert [a.number for a in parse_article_body(text)] == [
        "II",
        "II-A",
        "DF-Primera",
        "DF-Primera-A",
    ]


def test_the_laws_of_the_tax_preliminary_title_are_articles():
    text = (
        "Tabla de Contenido\nTÍTULO PRELIMINAR\nNORMA I: CONTENIDO\nNORMA II: ÁMBITO\n"
        "TÍTULO PRELIMINAR\nNORMA I: CONTENIDO\nEl presente Código establece los principios.\n"
        "NORMA II: ÁMBITO\nEste Código rige las relaciones jurídicas.\n"
        "LIBRO PRIMERO\nArtículo 1.- CONCEPTO\nEs el vínculo.\n"
    )

    articles = parse_article_body(text)

    assert [a.number for a in articles] == ["I", "II", "1"]
    assert "principios" in articles[0].text


def test_the_citation_origin_does_not_come_from_the_consolidator_note():
    text = (
        "Artículo 1.- Modifícase el artículo 153 del Código Penal, en los términos siguientes:\n"
        "“Libro Segundo\nTítulo I-A” (*) Título incorporado por el artículo 3 de la Ley 31146, "
        "publicada el 30 de marzo de 2021.\n"
        "Artículo 129-A.- Trata de personas\nEl que mediante violencia.”\n"
    )

    citation = parse_article_body(text)[1]

    assert citation.cited
    assert citation.origin is None


def test_a_clause_ending_in_a_period_transcribes_too():
    text = (
        "Artículo 7.- Funciones\nSon del Registro.\n"
        "DISPOSICIONES FINALES\n"
        "Segunda.- Modifícase el artículo 7 del Decreto Ley N° 25993, Ley Orgánica del Sector "
        "Justicia, en los siguientes términos.\n"
        "“Artículo 7.- El Ministerio de Justicia cuenta con la siguiente estructura.”\n"
    )

    articles = parse_article_body(text)

    assert [(a.number, a.cited) for a in articles] == [
        ("7", False),
        ("DF-Segunda", False),
        ("7", True),
    ]
    assert articles[-1].origin == ("DECRETO LEY", "25993")


def test_a_word_split_by_the_column_is_joined():
    text = (
        "Artículo 1.- Alcance\nObliga a las personas.\n"
        "Artículo 2.- Límite\nNo se extiende a perso-\nnas o supuestos distintos.\n"
    )

    assert "a personas o supuestos" in parse_article_body(text)[1].text


def test_the_compound_word_keeps_its_hyphen():
    text = (
        "Artículo 1.- Objeto\nEl procedimiento administrativo-disciplinario.\n"
        "Artículo 2.- Plazo\nDel procedimiento administrativo-\ndisciplinario se notifica.\n"
    )

    assert "administrativo-disciplinario se" in parse_article_body(text)[1].text


def test_the_hyphen_closing_an_item_does_not_join_words():
    text = "Artículo 1.- Acta\nSerá integral -según el caso-\nde los actos realizados.\n"

    assert "caso- de los actos" in parse_article_body(text)[0].text


def test_if_the_law_lacks_the_whole_word_the_others_are_looked_at():
    text = "Artículo 1.- Registro\nEs una obligación tribu-\ntaria.\n"

    assert "obligación tributaria" in parse_article_body(text)[0].text


def test_a_split_word_inside_a_compound_is_joined():
    text = "Artículo 1.- Demandas\nLas demandas contencioso-admi-\nnistrativas en trámite.\n"

    assert "contencioso-administrativas en" in parse_article_body(text)[0].text


def test_a_word_split_between_two_pages_is_joined():
    text = "Artículo 1.- Cobro\nLas pensiones indebidamente per-\n\ncibidas se devuelven.\n"

    assert "indebidamente percibidas se" in parse_article_body(text)[0].text


def test_the_split_law_number_is_joined():
    text = (
        "Artículo 1.- Base\nEl Decreto Supremo N° 004-\n2019-JUS y el N° 052-2008-\nPCM.\n"
        "Y el N° 006-\n2017-\nJUS.\n"
        "Artículo 2.- Plazo\nDe 10- 15 días, según la tabla 12- Anexo.\n"
    )
    articles = parse_article_body(text)

    assert "N° 004-2019-JUS y el N° 052-2008-PCM." in articles[0].text
    assert "N° 006-2017-JUS." in articles[0].text
    assert "De 10- 15 días, según la tabla 12- Anexo." in articles[1].text


def test_the_section_row_of_a_budget_table_does_not_close_the_provisions():
    text = (
        "Artículo 1. Objeto\nLa ley tiene por objeto aprobar medidas.\n"
        "DISPOSICIONES COMPLEMENTARIAS FINALES\n"
        "PRIMERA. Transferencia de partidas\nSe autoriza, de acuerdo al siguiente detalle:\n"
        "A LA:\nEn soles \nSECCIÓN SEGUNDA \n:\nInstancias descentralizadas\n"
        "SEGUNDA. Gratificaciones\nEl monto no puede ser inferior a S/ 300,00.\n"
    )
    assert [a.number for a in parse_article_body(text)] == ["1", "DCF-Primera", "DCF-Segunda"]
