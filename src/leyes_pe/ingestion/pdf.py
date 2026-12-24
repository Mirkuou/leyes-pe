"""Saca el texto del PDF, sin encabezados ni publicidad."""

import re

import fitz

CHARACTERS_PER_PAGE_THRESHOLD = 50

HEADER = "NORMAS LEGALES ACTUALIZADAS"
FOOT = "Inicio"

BAND = 0.12

TITLE_DEVIATION = 30

ANNOUNCEMENT_LETTER = frozenset(
    {"Exo", "Exo2", "Montserrat", "OpenSans", "Roboto", "SohoGothicPro", "SwitzerlandPSMT"}
)
SHARED_LETTER = frozenset({"Arial-BlackItalic", "Soleto", "StagSans"})

PORTAL_NOTICE = re.compile(
    r"USO DEL SISTEMA PGA PARA PUBLICACIÓN.{0,1200}?GERENCIA DE PUBLICACIONES OFICIALES[ \t]*\n?",
    re.DOTALL,
)
CONTACT_NOTICE = re.compile(
    r"Preguntas y comentarios:\s*normasactualizadas@\s*editoraperu\.com\.pe(?:[ \t]+INGRESA\b)?[ \t]*"
)


class PdfWithoutText(Exception):
    pass


class InvalidPdf(Exception):
    pass


def _normalize(text: str) -> str:
    text = text.replace("\xa0", " ")
    text = re.sub(r"(?<=\S)[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _letter(line: dict) -> str:
    source = line["spans"][0]["font"].split("+")[-1] if line["spans"] else ""
    return source if source in SHARED_LETTER else re.split(r"[-,]", source)[0]


def _by_columns(lines: list[tuple[fitz.Rect, str]], width: float) -> list[str]:
    in_its_order = [text for _, text in lines]
    columns: dict[int, list[str]] = {}
    current = None
    for box, text in lines:
        if text.strip():
            column = int(box.x0 // width)
            if box.x1 > (column + 1) * width + 12:
                return in_its_order
            if column != current:
                if column in columns:
                    return in_its_order
                columns[column], current = [], column
        if current is not None:
            columns[current].append(text)
    if list(columns) == sorted(columns):
        return in_its_order
    return [text for column in sorted(columns) for text in columns[column]]


def _text_without_furniture(page: fitz.Page) -> str:
    lines = [
        (fitz.Rect(line["bbox"]), "".join(t["text"] for t in line["spans"]), _letter(line))
        for block in page.get_text("dict", flags=fitz.TEXTFLAGS_TEXT)["blocks"]
        for line in block["lines"]
    ]
    height, width = page.rect.height, page.rect.width
    half = width / 2 if width > height else width
    headers = [
        box.y1
        for box, text, _ in lines
        if text.strip().upper().startswith(HEADER) and box.y1 < height * BAND
    ]
    feet = [
        box.y0 for box, text, _ in lines if text.strip() == FOOT and box.y0 > height * (1 - BAND)
    ]
    above, below = max(headers, default=0), min(feet, default=height)

    announcement_letter: frozenset[str] = frozenset()
    if headers and any(letter in ANNOUNCEMENT_LETTER for _, _, letter in lines):
        announcement_letter = ANNOUNCEMENT_LETTER | SHARED_LETTER

    def left_over(box: fitz.Rect, text: str, letter: str) -> bool:
        if letter in announcement_letter:
            return True
        if box.y0 >= above - 1 and box.y1 <= below + 1:
            return False
        text = text.strip()
        return (
            text.isdigit()
            or text == FOOT
            or text.upper().startswith(HEADER)
            or abs((box.x0 + box.x1) / 2 % half - half / 2) < TITLE_DEVIATION
        )

    body = [(box, text) for box, text, letter in lines if not left_over(box, text, letter)]
    text = "".join(f"{text}\n" for text in _by_columns(body, half / 2))
    return CONTACT_NOTICE.sub("", PORTAL_NOTICE.sub("", text))


def extract_text(pdf_content: bytes) -> str:
    # El portal a veces responde 200 con una página de error.
    if b"%PDF-" not in pdf_content[:1024]:
        raise InvalidPdf("el contenido no es un PDF (falta la firma %PDF-)")

    try:
        document = fitz.open(stream=pdf_content, filetype="pdf")
    except fitz.FileDataError as exc:
        raise InvalidPdf(f"no se pudo abrir el PDF: {exc}") from exc

    try:
        pages = [_text_without_furniture(page) for page in document]
        num_pages = document.page_count
    finally:
        document.close()

    text = _normalize("\n".join(pages))

    if num_pages > 0 and len(text) < CHARACTERS_PER_PAGE_THRESHOLD * num_pages:
        raise PdfWithoutText(
            f"{len(text)} caracteres en {num_pages} páginas: probablemente escaneado"
        )

    return text
