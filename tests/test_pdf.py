import fitz
import pytest

from leyes_pe.ingestion.pdf import (
    InvalidPdf,
    PdfWithoutText,
    _text_without_furniture,
    extract_text,
)


def _pdf_with_text(text: str) -> bytes:
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), text, fontsize=11)
    data = document.tobytes()
    document.close()
    return data


def _empty_pdf() -> bytes:
    document = fitz.open()
    document.new_page()
    data = document.tobytes()
    document.close()
    return data


def test_extracts_text_from_digital_pdf():
    pdf = _pdf_with_text(
        "Articulo 1.- El Estado garantiza la libertad de empresa. "
        "Articulo 2.- El Estado promueve la libre competencia."
    )

    text = extract_text(pdf)

    assert "Articulo 1" in text
    assert "libertad de empresa" in text


def test_pdf_without_text_layer_raises_exception():
    with pytest.raises(PdfWithoutText):
        extract_text(_empty_pdf())


def test_non_pdf_content_raises_invalid_pdf():
    random_bytes = b"\x00\x01\x02\x03\x04\x05" * 100

    with pytest.raises(InvalidPdf):
        extract_text(random_bytes)


def test_html_error_page_raises_invalid_pdf_and_not_pdf_without_text():
    error_html = b"<html><body>Error 500\nServicio no disponible\n</body></html>"

    with pytest.raises(InvalidPdf):
        extract_text(error_html)


def test_generic_runtime_error_from_fitz_is_not_reclassified(monkeypatch):
    def _failing_open(*args, **kwargs):
        raise RuntimeError("fallo de entorno/bindings, no es un PDF corrupto")

    monkeypatch.setattr(fitz, "open", _failing_open)

    content_with_valid_signature = b"%PDF-1.4\n" + b"contenido irrelevante aqui"

    with pytest.raises(RuntimeError) as info:
        extract_text(content_with_valid_signature)

    assert not isinstance(info.value, InvalidPdf)


def test_normalizes_spaces_and_breaks():
    pdf = _pdf_with_text(
        "Articulo   1.-    Texto   con    espacios   de   sobra   "
        "para   superar   el   umbral   de   deteccion."
    )

    text = extract_text(pdf)

    assert "   " not in text


def test_normalize_keeps_the_initial_indent():
    pdf = _pdf_with_text(
        "Articulo 1.- Derechos fundamentales.\n"
        "    a) A la vida.\n"
        "        1. Sub-inciso con mas sangria y texto suficiente para "
        "superar el umbral por pagina.\n"
        "    b) A la igualdad ante la ley y no discriminacion por ningun "
        "motivo."
    )

    text = extract_text(pdf)
    lines = text.splitlines()

    line_a = next(l for l in lines if l.lstrip().startswith("a)"))
    line_1 = next(l for l in lines if l.lstrip().startswith("1."))
    line_b = next(l for l in lines if l.lstrip().startswith("b)"))

    assert len(line_a) - len(line_a.lstrip()) == 4
    assert len(line_1) - len(line_1.lstrip()) == 8
    assert len(line_b) - len(line_b.lstrip()) == 4


WIDTH, HEIGHT = 489, 780


def _el_peruano_pdf(*, caption_labels=True, cover=False):
    document = fitz.open()
    if cover:
        document.new_page(width=WIDTH, height=HEIGHT).insert_text(
            (90, 400), "NORMAS LEGALES ACTUALIZADAS", fontsize=18
        )
    for number, (left_side, right_side) in enumerate(
        [
            ("Artículo 25.- Son faltas graves:", "El título Ley de Trabajo se cita aquí"),
            ("a) El incumplimiento de las obligaciones", "b) El abandono de trabajo"),
        ],
        start=4,
    ):
        page = document.new_page(width=WIDTH, height=HEIGHT)
        if caption_labels:
            page.insert_text((32, 50), str(number), fontsize=9)
            page.insert_text((170, 50), "NORMAS LEGALES ACTUALIZADAS", fontsize=9)
            page.insert_text((208, 57), "Ley de Trabajo", fontsize=9)
            page.insert_text((432, 760), "Inicio", fontsize=9)
            page.insert_text((208, 760), "Ley de Trabajo", fontsize=9)
        page.insert_text((30, 90), left_side, fontsize=9)
        page.insert_text((262, 90), right_side, fontsize=9)
        page.insert_text((30, 759), "normas", fontsize=9)
    return document.tobytes()


def test_the_page_break_does_not_put_the_header_inside_the_article():
    text = extract_text(_el_peruano_pdf())

    assert [line for line in text.split("\n") if line] == [
        "Artículo 25.- Son faltas graves:",
        "El título Ley de Trabajo se cita aquí",
        "normas",
        "a) El incumplimiento de las obligaciones",
        "b) El abandono de trabajo",
        "normas",
    ]


def test_the_cover_keeps_its_label():
    text = extract_text(_el_peruano_pdf(cover=True))

    assert text.startswith("NORMAS LEGALES ACTUALIZADAS\n\nArtículo 25")


def test_nothing_is_removed_from_a_page_without_labels():
    text = extract_text(_el_peruano_pdf(caption_labels=False))

    assert len([line for line in text.split("\n") if line]) == 6


def test_two_pages_per_sheet_lose_both_headers_and_both_footers():
    document = fitz.open()
    page = document.new_page(width=2 * WIDTH, height=HEIGHT)
    for jump, number in ((0, "60"), (WIDTH, "61")):
        page.insert_text((32 + jump, 50), number, fontsize=9)
        page.insert_text((170 + jump, 50), "NORMAS LEGALES ACTUALIZADAS", fontsize=9)
        page.insert_text((222 + jump, 57), "Código Penal", fontsize=7)
        page.insert_text((222 + jump, 760), "Código Penal", fontsize=7)
        page.insert_text((432 + jump, 760), "Inicio", fontsize=7)
        page.insert_text((30 + jump, 90), f"Artículo {number}.- Lo que dice", fontsize=9)
        page.insert_text((262 + jump, 90), f"y cómo sigue el {number}.", fontsize=9)

    text = extract_text(document.tobytes())

    assert [line for line in text.split("\n") if line] == [
        "Artículo 60.- Lo que dice",
        "y cómo sigue el 60.",
        "Artículo 61.- Lo que dice",
        "y cómo sigue el 61.",
    ]


def _column(x, *texts):
    return [
        _line(text, "ArialMT", box=(x, 90 + 12 * n, x + 200, 100 + 12 * n))
        for n, text in enumerate(texts)
    ]


def test_columns_stored_backwards_are_read_from_left_to_right():
    page = _Page(*_column(257, "c", "d"), *_column(30, "a", "b"))

    assert _text_without_furniture(page) == "a\nb\nc\nd\n"


def test_if_something_crosses_the_columns_the_pdf_order_is_respected():
    title = _line("UN TÍTULO A LO ANCHO", "ArialMT", box=(100, 80, 390, 90))
    page = _Page(title, *_column(257, "c", "d"), *_column(30, "a", "b"))

    assert _text_without_furniture(page) == "UN TÍTULO A LO ANCHO\nc\nd\na\nb\n"


def test_a_table_jumping_between_columns_is_not_reordered():
    page = _Page(*_column(257, "c"), *_column(30, "a"), *_column(257, "d"))

    assert _text_without_furniture(page) == "c\na\nd\n"


def _line(text, letter, size=9.0, box=(30, 90, 240, 100)):
    return {"bbox": box, "spans": [{"text": text, "font": letter, "size": size}]}


class _Page:
    rect = fitz.Rect(0, 0, WIDTH, HEIGHT)

    def __init__(self, *lines, caption_label=True):
        header = _line("NORMAS LEGALES ACTUALIZADAS", "StagSans-Bold", 10, (162, 40, 334, 52))
        self._lines = [header, *lines] if caption_label else list(lines)

    def get_text(self, _fmt, flags):
        return {"blocks": [{"lines": self._lines}]}


def test_advertising_is_not_read_as_part_of_the_article():
    page = _Page(
        _line("8.- El derecho se ejerce ante el juez.", "ArialMT"),
        _line("¿DESEAS MANTENER A TU EMPRESA INFORMADA?", "ABCDEF+Roboto-Bold"),
        _line("RÁPIDO", "StagSans-Bold"),
        _line("Portal de Gestión", "Arial-BlackItalic"),
        _line("Artículo 9.- Vigencia", "Arial-BoldMT"),
    )

    assert _text_without_furniture(page) == (
        "8.- El derecho se ejerce ante el juez.\nArtículo 9.- Vigencia\n"
    )


def test_a_title_with_shared_font_is_kept_if_there_is_no_announcement():
    page = _Page(_line("REGLAMENTO DE LA LEY", "StagSans-Bold"))

    assert _text_without_furniture(page) == "REGLAMENTO DE LA LEY\n"


def test_the_cover_is_left_alone_even_with_announcement_letter():
    page = _Page(_line("LEY DE TRABAJO", "Roboto-Bold"), caption_label=False)

    assert _text_without_furniture(page) == "LEY DE TRABAJO\n"


def test_the_notices_with_the_font_of_the_law_are_removed_by_what_they_say():
    page = _Page(
        _line("será entregada al beneficiario cuando ", "ArialMT"),
        _line("Preguntas y comentarios: normasactualizadas@", "ArialMT"),
        _line("editoraperu.com.pe INGRESA éste decida retirarse ", "ArialMT"),
        _line("USO DEL SISTEMA PGA PARA PUBLICACIÓN DE NORMAS LEGALES", "Arial-BoldMT"),
        _line("Solicite su usuario a pgaconsulta@editoraperu.com.pe.", "ArialMT"),
        _line("GERENCIA DE PUBLICACIONES OFICIALES", "Arial-BoldMT"),
        _line("de la actividad artística.", "ArialMT"),
    )

    assert " ".join(_text_without_furniture(page).split()) == (
        "será entregada al beneficiario cuando éste decida retirarse de la actividad artística."
    )
