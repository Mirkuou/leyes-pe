"""Separa el texto de una norma en artículos."""

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

from leyes_pe.ingestion.provisions import (
    exempt_stretch,
    is_citation_block,
    resolve_origin,
)

HARD_SPACES = (
    "\xa0",
    "\u2007",
    "\u202f",
    "\ufeff",
    "\u200b",
    "\u2060",
)

# El PDF junta letras (fi, fl) y parte palabras al buscar.
LIGATURES = {
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
}

PATTERN_LIGATURE = re.compile(
    "([" + "".join(LIGATURES) + r"])([ \t](?=[a-z\u00e1\u00e9\u00ed\u00f3\u00fa\u00fc\u00f1]))?"
)

ORDINALS = (
    r"(?i:(?:D[ée]cimo[ \t]+)?"
    r"(?:Primero|Segundo|Tercero|Cuarto|Quinto|Sexto|S[ée]ptimo|Octavo|Noveno"
    r"|D[ée]cimo|Und[ée]cimo|Duod[ée]cimo))"
)

ROMANS = r"[IVXLC]{1,5}"

# Entre comillas va el texto que una ley cambia en otra.
OPENING_QUOTES = (
    "“",
    '"',
)

SUFFIX_LETTERS = r"A-Za-zÑñ"

PATTERN_ARTICLE = re.compile(
    r"^[ \t]*(?:\(\d{1,4}\)[ \t]*)?(?:[" + "".join(OPENING_QUOTES) + r"][ \t]*){0,2}"
    r"(?:Art[íi]culo|ART[ÍI]CULO)(?:[ \t]+|[ \t]*\n(?![ \t]*\n)[ \t]*|(?=\d))"
    r"(?P<number>\d+[°º]?(?:-["
    + SUFFIX_LETTERS
    + r"](?:-\d{1,2}(?=[ \t]*[.\-–—]))?)?+|"
    + ROMANS
    + r"(?:-[A-Z])?|"
    + ORDINALS
    + r")"
    r"[°º]?[ \t]*[.\-–—]{1,3}(?![.\-–—])[ \t]*",
    re.MULTILINE,
)

PLURAL_NUMBER = r"\d+[°º]?(?:-[" + SUFFIX_LETTERS + r"])?+"

PATTERN_ARTICLE_PLURAL = re.compile(
    r"^[ \t]*(?:\(\d{1,4}\)[ \t]*)?(?:[" + "".join(OPENING_QUOTES) + r"][ \t]*){0,2}"
    r"(?:Art[íi]culos?|ART[ÍI]CULOS?)(?:[ \t]+|[ \t]*\n(?![ \t]*\n)[ \t]*)"
    r"(?P<numbers>(?:del[ \t]+)?"
    + PLURAL_NUMBER
    + r"(?:[ \t]*(?:al|a|y|e|,|;)[ \t]*"
    + PLURAL_NUMBER
    + r")+)"
    r"[°º]?[ \t]*[”\"']?[ \t]*[.\-–—]{1,3}(?![.\-–—])[ \t]*",
    re.MULTILINE,
)

MAXIMUM_ARTICLES_IN_BLOCK = 60

FEMININE_UNITS = (
    r"(?:[ÚU]nica|Primera|Segunda|Tercera|Cuarta|Quinta|Sexta"
    r"|S[ée]ptima|S[ée]tima|Octava|Novena)"
)

FEMININE_TENS = (
    r"(?:D[ée]cim[ao]|Und[ée]cima|Duod[ée]cima"
    r"|Vig[ée]sim[ao]|Trig[ée]sim[ao]|Cuadrag[ée]sim[ao]|Quincuag[ée]sim[ao])"
)

FEMININE_ORDINALS = (
    r"(?![a-záéíóúñ])"
    r"(?i:"
    r"(?:D[ée]cim|Vig[ée]sim|Trig[ée]sim)o?"
    + FEMININE_UNITS
    + r"|"
    + FEMININE_TENS
    + r"(?:(?:[ \t]+|[ \t]*\n(?![ \t]*\n)[ \t]*)"
    + FEMININE_UNITS
    + r")?"
    + r"|"
    + FEMININE_UNITS
    + r")"
)

PATTERN_ARTICLE_SPACED = re.compile(
    r"^([ \t]*[" + "".join(OPENING_QUOTES) + r"]?[ \t]*)Ar[ \t]+t[íi]culo(?=[ \t]+\d)",
    re.MULTILINE,
)

PATTERN_LOOSE_SUFFIX = re.compile(
    r"^([ \t]*[" + "".join(OPENING_QUOTES) + r"]?[ \t]*(?:Art[íi]culo|ART[ÍI]CULO)[ \t]+\d+)"
    r"[°º]?[ \t]*-?[ \t]*([A-Z])(?=[°º]?[ \t]*[.\-–—])",
    re.MULTILINE,
)

_OPENS_ARTICLE = r"^([ \t]*[" + "".join(OPENING_QUOTES) + r"]?[ \t]*Art[íi]culo)"
PATTERN_POINT_BEFORE = re.compile(_OPENS_ARTICLE + r"\.(?=[ \t]+\d+[°º]?[ \t]*\.)", re.MULTILINE)
PATTERN_COLON = re.compile(_OPENS_ARTICLE + r"([ \t]+(\d+)(?:-[A-Z])?)[ \t]*:", re.MULTILINE)
PATTERN_WITHOUT_PUNCTUATION = re.compile(
    _OPENS_ARTICLE
    + r"([ \t]+(\d+(?:-[A-Z])?))[ \t]+(?=[A-ZÁÉÍÓÚ][^\n]*\n(?:[^\n]*\n){0,2}[ \t]*\3\.1\b)",
    re.MULTILINE,
)


def _open_two_points(text: str) -> str:
    output = []
    end = 0
    for mark in PATTERN_COLON.finditer(text):
        output.append(text[end : mark.start()])
        previous_ones = re.findall(
            r"^[^\w\n]{0,4}Art[íi]culo[ \t]+(\d+)[^\n]{0,4}?\.", "".join(output), re.MULTILINE
        )
        continues = bool(previous_ones) and int(mark[3]) - int(previous_ones[-1]) in (0, 1)
        output.append(f"{mark[1]}{mark[2]}.-" if continues else mark[0])
        end = mark.end()
    return "".join(output) + text[end:]


PATTERN_LABEL_WITH_QUOTES = re.compile(
    r"^[ \t]*[“\"‘][ \t]*(DISPOSICI[ÓO]N(?:ES)?\b[^\na-záéíóúñü(”]*)"
    r"(\n[^\na-záéíóúñü(”]+)?[”\"’]?[ \t]*$",
    re.MULTILINE,
)


PATTERN_PRELIMINARY_RULE = re.compile(
    r"^[ \t]*(?:\(\d{1,4}\)[ \t]*)?([" + "".join(OPENING_QUOTES) + r"]?)"
    r"NORMA[ \t]+([IVX]{1,5})[ \t]*:[ \t]*",
    re.MULTILINE,
)


def _open_preliminary_rules(text: str) -> str:
    last_rows = {m[2]: m.start() for m in PATTERN_PRELIMINARY_RULE.finditer(text)}
    return PATTERN_PRELIMINARY_RULE.sub(
        lambda m: f"{m[1]}Artículo {m[2]}.- " if last_rows[m[2]] == m.start() else m[0], text
    )


_LETTERS = "A-Za-zÁÉÍÓÚÑÜáéíóúñü"
PATTERN_SPLIT_WORD = re.compile(
    rf"(?<![{_LETTERS}\d/])(?P<a>[{_LETTERS}]+)-[ \t]*(?:\n\s*|(?<=[ \t]))"
    rf"(?P<b>[{_LETTERS}]+)(?![{_LETTERS}\d])"
)
PATTERN_WORD = re.compile(rf"[{_LETTERS}]+(?:-[{_LETTERS}]+)*")

PATTERN_SPLIT_NUMBER = re.compile(
    r"(?<![\w/-])(\d{2,6}-)\s+(?=(?:19|20)\d{2}(?!\d)|\d{2}-[A-Z])"
    r"|(?<![\w/-])(\d{2,6}-(?:(?:19|20)\d{2}|\d{2})-)\s+(?=[A-Z]{2})"
)


@cache
def _corpus_words() -> frozenset[str]:
    archive = Path(__file__).with_name("words.txt")
    return frozenset(archive.read_text(encoding="utf-8").split())


def _join_split_words(text: str) -> str:
    whole_rows = Counter(p.lower() for p in PATTERN_WORD.findall(PATTERN_SPLIT_WORD.sub(" ", text)))

    def join(m: re.Match) -> str:
        a, b = m["a"], m["b"]
        capitals = a.isupper() and b.isupper() and len(a) > 1
        if not capitals and not b.islower():
            return m[0]
        joins, with_hyphen = whole_rows[(a + b).lower()], whole_rows[f"{a}-{b}".lower()]
        if joins > with_hyphen:
            return a + b
        if with_hyphen:
            return f"{a}-{b}"
        if (a + b).lower() in _corpus_words():
            return a + b
        if f"{a}-{b}".lower() in _corpus_words():
            return f"{a}-{b}"
        return m[0]

    return PATTERN_SPLIT_WORD.sub(join, text)


SPACED_LINES = {
    re.sub(r"\s", "", line): line
    for line in (
        "Artículo",
        "76.-",
        "RESOLUCIÓN",
        "DE",
        "Artículo 24.- EFECTOS DE LA",
        "Tercera.- Reglas específicas de",
        "La modificación debe justificarse",
        "Las obligaciones, prohibiciones e",
        "Conducir un vehículo cuyas",
        "intelectual, ética profesional,",
        "Asimismo, ordenará los depósitos",
    )
}
PATTERN_SPACED_LINE = re.compile(r"^(?:\S{1,2}[ \t]+)+\S{1,2}[ \t]*$", re.MULTILINE)


def _join_letters(line: re.Match[str]) -> str:
    return SPACED_LINES.get(re.sub(r"\s", "", line[0]), line[0])


PATTERN_PROVISION = re.compile(
    r"^[ \t]*(?:\(\d{1,4}\)[ \t]*)?[" + "".join(OPENING_QUOTES) + r"]?[ \t]*"
    r"(?P<number>" + FEMININE_ORDINALS + r"(?:-[A-Z](?=[ \t]*\.))?)"
    r"[ \t]*[.\-–—]{1,3}(?![.\-–—])[ \t]*",
    re.MULTILINE,
)

PATTERN_PROVISION_COLON = re.compile(
    r"^[ \t]*(?:\(\d{1,4}\)[ \t]*)?[" + "".join(OPENING_QUOTES) + r"]?[ \t]*"
    r"(?P<number>" + FEMININE_ORDINALS + r")"
    r"[ \t]*:[ \t]*",
    re.MULTILINE,
)

PATTERN_NAMED_PROVISION = re.compile(
    r"^[ \t]*(?:\(\d{1,4}\)[ \t]*)?[" + "".join(OPENING_QUOTES) + r"]?[ \t]*"
    r"(?P<number>" + FEMININE_ORDINALS + r")(?:[ \t]+|[ \t]*\n(?![ \t]*\n)[ \t]*)"
    r"(?P<category>(?i:Disposici[óo]n(?:(?:[ \t]+|[ \t]*\n(?![ \t]*\n)[ \t]*)"
    r"(?:Complementaria|Transitoria|Final|Derogatoria|Modificatoria|y))+))"
    r"(?:[ \t]*$(?![ \t]*\n[ \t]*(?:[a-záéíóúñü(]|(?i:Complementaria|Transitoria|Final"
    r"|Derogatoria|Modificatoria|y)\b))"
    r"|[ \t]*(?:[.\-–—]{1,3}(?![.\-–—])|:)[ \t]*)",
    re.MULTILINE,
)

PROVISION_ADJECTIVES = r"(?:COMPLEMENTARIA|TRANSITORIA|FINAL|DEROGATORIA|MODIFICATORIA|ESPECIAL)"

SIMPLE_JUMP = r"[ \t]*\n(?![ \t]*\n)[ \t]*"


def _without_group_names(pattern: str) -> str:
    return re.sub(r"\(\?P<\w+>", "(?:", pattern)


ARTICLE_MARK = (
    "(?:"
    + _without_group_names(PATTERN_ARTICLE.pattern)
    + "|"
    + _without_group_names(PATTERN_ARTICLE_PLURAL.pattern)
    + ")"
)

STRUCTURAL_LEVELS = r"LIBRO|SECCI[ÓO]N|T[ÍI]TULO|CAP[ÍI]TULO|SUB[ \t]?CAP[ÍI]TULO"

STRUCTURAL_FORM = r"(?:" + STRUCTURAL_LEVELS + r")[ \t]+[^\na-záéíóúñü]*"

PROVISIONS_FORM = (
    r"DISPOSICI[ÓO]N(?:ES)?"
    r"(?:[ \t]+|" + SIMPLE_JUMP + r")" + PROVISION_ADJECTIVES + r"[^\na-záéíóúñü]*"
    r"(?:" + SIMPLE_JUMP + r"(?:Y[ \t]+)?" + PROVISION_ADJECTIVES + r"[^\na-záéíóúñü]*)?"
)

ANY_HEADING = r"^[ \t]*(?:" + STRUCTURAL_FORM + r"|" + PROVISIONS_FORM + r")[ \t]*$"

NAME_INITIAL = r"[A-ZÁÉÍÓÚÑÜ]"

SECTION_NAME = (
    r"(?:"
    r"[ \t]*\n"
    r"(?!" + ANY_HEADING + r")"
    r"(?!" + ARTICLE_MARK + r")"
    r"[ \t]*(?P<name>" + NAME_INITIAL + r"[^\n]*?)[ \t]*$"
    r"(?!\n" + ARTICLE_MARK + r")"
    r")?"
)

BUDGET_ROW = r"(?![ \t]*\n[ \t]*:[ \t]*$)"

PATTERN_HIERARCHY = re.compile(
    r"^[ \t]*(?:"
    r"(?P<level>" + STRUCTURAL_LEVELS + r")"
    r"[ \t]+(?P<rest>[^\na-záéíóúñü]*)" + BUDGET_ROW + SECTION_NAME + r"|"
    r"(?P<provisions>" + PROVISIONS_FORM + r")"
    r")[ \t]*$",
    re.MULTILINE,
)

LEVELS_ORDER = ["libro", "seccion", "titulo", "capitulo", "subcapitulo"]

PROVISION_PREFIXES = (
    (("COMPLEMENTARIA", "FINAL"), "DCF"),
    (("COMPLEMENTARIA", "TRANSITORIA"), "DCT"),
    (("COMPLEMENTARIA", "DEROGATORIA"), "DCD"),
    (("COMPLEMENTARIA", "MODIFICATORIA"), "DCM"),
    (("COMPLEMENTARIA",), "DC"),
    (("TRANSITORIA", "ESPECIAL"), "DTE"),
    (("TRANSITORIA",), "DT"),
    (("DEROGATORIA",), "DD"),
    (("MODIFICATORIA",), "DM"),
    (("FINAL",), "DF"),
)

PATTERN_ROMAN = re.compile(r"[IVXLC]+")

PATTERN_CLOSING = re.compile(r"[.;:?!…][\"'”»)\]]*$")

PATTERN_ITEM = re.compile(r"^[ \t]*(?:[a-zA-Z][).]|\d+(?:\.\d+)*[.)]|[-–—•*])[ \t]")


PATTERN_NAME_INITIAL = re.compile(NAME_INITIAL)

PARENTHESIS_TAIL = re.compile(r"^[^(]*\)")

PUBLICATION_NOTE = re.compile(r"publicad[oa][ \t]+el\b", re.IGNORECASE)

LAW_NAME = re.compile(
    r"(?:NUEV[AO][ ])?"
    r"(?:TUO\b"
    r"|TEXTO UNICO ORDENADO\b"
    r"|REGLAMENTO(?:[ ]GENERAL)?[ ](?:DE|DEL|PARA)\b"
    r"|LEY[ ](?:GENERAL|ORGANICA)[ ]DEL?\b"
    r"|CODIGO\b"
    r"|CONSTITUCION[ ]POLITICA\b)"
)

CUT_SENTENCE = re.compile(
    r"(?:,|[ ](?:"
    r"el|la|los|las|un|una|unos|unas|lo"
    r"|a|al|ante|bajo|con|contra|de|del|desde|durante|en|entre|hacia|hasta"
    r"|mediante|para|por|seg[úu]n|sin|so|sobre|tras"
    r"|y|e|o|u|ni|que|pero|sino|aunque|si|como|cuando|donde|mientras|porque|pues"
    r"|cual|cuales|cuyo|cuya|cuyos|cuyas|quien|quienes"
    r"|su|sus|mi|mis|tu|tus|nuestro|nuestra|nuestros|nuestras"
    r"|se|le|les|me|te|nos|os"
    r"))$",
    re.IGNORECASE,
)


def _fallen_reference(text: str, beginning: int) -> bool:
    if beginning == 0:
        return False
    end_before = text.rfind("\n", 0, beginning)
    start_before = text.rfind("\n", 0, end_before) + 1
    previous_row = re.sub(r"[ \t]+", " ", text[start_before:end_before].strip())
    last_row = previous_row.rsplit(" ", 1)[-1]
    if previous_row.endswith(",") or not last_row.islower():
        return False
    return CUT_SENTENCE.search(f" {previous_row}") is not None


def _line_starts(matches: Iterable[re.Match[str]], text: str) -> set[int]:
    busy: set[int] = set()
    for match in matches:
        position = match.start()
        while True:
            busy.add(position)
            jump = text.find("\n", position, match.end())
            if jump < 0:
                break
            position = jump + 1
    return busy


def _caption_in_front(
    text: str, beginning: int, heading_lines: set[int], article_lines: set[int]
) -> tuple[str, int] | None:
    if beginning == 0:
        return None
    end_before = text.rfind("\n", 0, beginning)
    start_before = text.rfind("\n", 0, end_before) + 1
    candidate_row = text[start_before:end_before].strip()

    if start_before in heading_lines:
        return None
    if start_before in article_lines:
        return None
    if not PATTERN_NAME_INITIAL.match(candidate_row):
        return None
    if PATTERN_CLOSING.search(candidate_row):
        return None
    if PARENTHESIS_TAIL.match(candidate_row) or PUBLICATION_NOTE.search(candidate_row):
        return None

    caption = re.sub(r"[ \t]+", " ", candidate_row)
    if LAW_NAME.match(_without_accents(caption).upper()):
        return None
    if CUT_SENTENCE.search(caption):
        return None
    return caption, start_before


@dataclass
class ParsedArticle:
    number: str
    text: str
    order: int
    hierarchy: dict[str, str] = field(default_factory=dict)
    caption: str | None = None
    cited: bool = False
    origin: tuple[str, str] | None = None
    reliable_origin: bool = False


def _without_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn")


def _level_key(level: str) -> str:
    return _without_accents(level).upper().replace(" ", "").lower()


def _heading(match: re.Match[str]) -> tuple[int, str, str, str | None]:
    if match.group("provisions") is not None:
        return (
            match.start(),
            "disposiciones",
            re.sub(r"\s+", " ", match.group("provisions")).strip(),
            None,
        )
    name = match.group("name")
    return (
        match.start(),
        _level_key(match.group("level")),
        match.string[match.start() : match.end("rest")].strip(),
        re.sub(r"[ \t]+", " ", name).strip() if name is not None else None,
    )


def provision_prefix(heading: str) -> str:
    text = _without_accents(heading).upper()
    for necessary_ones, prefix in PROVISION_PREFIXES:
        if all(necessary in text for necessary in necessary_ones):
            return prefix
    return "D"


def normalize_number(number: str) -> str:
    number = re.sub(r"\s+", " ", number.strip()).rstrip("°º")
    if number and number[0].isdigit():
        return number.upper()
    if PATTERN_ROMAN.fullmatch(number.partition("-")[0]):
        return number.upper()
    return number.title()


PATTERN_RANGE_CONNECTOR = re.compile(r"^[ \t]*(?:al|a)[ \t]*$", re.IGNORECASE)


def block_numbers(numbers: str) -> list[str]:
    found = list(re.finditer(PLURAL_NUMBER, numbers))

    if len(found) == 2:
        first, second = found
        connector = numbers[first.end() : second.start()]
        if (
            PATTERN_RANGE_CONNECTOR.match(connector)
            and first.group().isdigit()
            and second.group().isdigit()
        ):
            since, until = int(first.group()), int(second.group())
            if 0 < until - since + 1 <= MAXIMUM_ARTICLES_IN_BLOCK:
                return [str(number) for number in range(since, until + 1)]

    return [normalize_number(match.group()) for match in found]


def _normalize_body(body: str) -> str:
    body = re.sub(r"(?<=\S)[ \t]+", " ", body)

    lines: list[str] = []
    boundary = True
    for line in body.split("\n"):
        if not line.strip():
            boundary = True
            continue
        if (
            lines
            and not boundary
            and not PATTERN_CLOSING.search(lines[-1])
            and not PATTERN_ITEM.match(line)
        ):
            lines[-1] = f"{lines[-1]} {line.strip()}"
            continue
        lines.append(line.rstrip())
        boundary = False

    return "\n".join(lines).strip()


def _body_between(text: str, beginning: int, end: int) -> str:
    body = text[beginning:end]
    following_heading = PATTERN_HIERARCHY.search(body)
    if following_heading:
        body = body[: following_heading.start()]
    return _normalize_body(body)


def _provisions_in_block(
    matches: list[re.Match[str]], headings: list[tuple[int, str, str]]
) -> list[re.Match[str]]:
    inside = False
    index = 0
    result = []
    for match in matches:
        while index < len(headings) and headings[index][0] < match.start():
            inside = headings[index][1] == "disposiciones"
            index += 1
        if inside:
            result.append(match)
    return result


def _own_provisions(
    matches: list[re.Match[str]], headings: list[tuple[int, str, str, str | None]]
) -> list[re.Match[str]]:
    block: str | None = None
    index = 0
    result = []
    for match in matches:
        while index < len(headings) and headings[index][0] < match.start():
            _, key, value, _ = headings[index]
            block = value if key == "disposiciones" else None
            index += 1
        if block is not None and "MODIFICATORIA" not in _without_accents(block).upper():
            result.append(match)
    return result


def _decide_the_cited(articles: list[ParsedArticle], with_prefix: list[bool]) -> None:
    beginning = 0
    while beginning < len(articles):
        caption_label = articles[beginning].hierarchy.get("disposiciones")
        if not is_citation_block(caption_label):
            beginning += 1
            continue

        end = beginning + 1
        while end < len(articles) and articles[end].hierarchy.get("disposiciones") == caption_label:
            end += 1

        following = articles[end].hierarchy.get("disposiciones") if end < len(articles) else None

        if exempt_stretch(with_prefix[beginning:end], is_citation_block(following)):
            for article in articles[beginning:end]:
                article.cited = False
        else:
            clause = ""
            for index in range(beginning, end):
                if with_prefix[index]:
                    clause = articles[index].text
                elif articles[index].cited:
                    since_the_clause = resolve_origin(text="", previous_context=clause)
                    if since_the_clause is not None:
                        articles[index].origin = since_the_clause
                        articles[index].reliable_origin = True
                    else:
                        articles[index].origin = resolve_origin(
                            text=articles[index].text, previous_context=""
                        )
        beginning = end


PATTERN_AMENDING_VERB = re.compile(
    r"(?i)\b(?:modif[ií]|sustit[uú]y|incorp[oó]r|agr[eé]g|a[ñn][aá]d|adici[oó]n|reempl[aá]z)"
)
PATTERN_EMPTY_ENDING = re.compile(r"(?:\(\s*(?:…|\.\.\.)\s*\)|[\s“”\"‘’'«»])+$")
PATTERN_FOLLOWING_TERMS = re.compile(
    r"(?i)(?:siguientes?\s+(?:t[ée]rminos|texto|tenor|manera|forma)"
    r"|(?:t[ée]rminos|texto|tenor|manera|forma)\s+siguientes?)\s*\.$"
)
PATTERN_TRANSCRIBED_SECTION = re.compile(
    r"(:)\s*[“\"‘](?:LIBRO|Libro|T[ÍI]TULO|T[íi]tulo)\b[^:;]{0,400}$"
)
PATTERN_ORDINARY_NUMBER = re.compile(r"(\d+)(-[A-Z](?:-\d+)?)?")
CLAUSE_LENGTH = 700


def _clause_that_transcribes(text: str) -> str:
    final = PATTERN_TRANSCRIBED_SECTION.sub(r"\1", text[-CLAUSE_LENGTH - 450 :])
    final = PATTERN_EMPTY_ENDING.sub("", final)[-CLAUSE_LENGTH:]
    announces = final.endswith(":") or PATTERN_FOLLOWING_TERMS.search(final)
    return final if announces and PATTERN_AMENDING_VERB.search(final) else ""


def _cite(article: ParsedArticle, clause: str) -> None:
    origin = resolve_origin("", clause)
    if origin and origin[0].startswith(("DECRETO SUPREMO", "RESOLUCION")) and "-" not in origin[1]:
        origin = None
    article.cited = True
    article.origin = origin
    article.reliable_origin = origin is not None


def _mark_the_transcribed(articles: list[ParsedArticle]) -> None:
    last = 0
    clause = ""
    for index, article in enumerate(articles):
        if article.cited:
            continue
        ordinary = PATTERN_ORDINARY_NUMBER.fullmatch(article.number)
        previous = articles[index - 1].text if index else ""
        if ordinary is None:
            announcement = _clause_that_transcribes(previous)
            clause = ""
            previous_one = articles[index - 1] if index else None
            if (
                not announcement
                and previous_one is not None
                and previous_one.cited
                and any(a.number == article.number for a in articles[index + 1 :])
            ):
                article.cited = True
                article.origin, article.reliable_origin = (
                    previous_one.origin,
                    previous_one.reliable_origin,
                )
            if announcement:
                _cite(article, announcement)
            continue
        number = int(ordinary[1])
        following = articles[index + 1].number if index + 1 < len(articles) else ""
        starts_law = article.number == "1" and following == "2"
        continues_numbering = number == last + 1 or (number == last and ordinary[2] is not None)
        announcement = _clause_that_transcribes(previous)
        if announcement and not starts_law:
            clause = announcement
        elif starts_law or continues_numbering:
            clause = ""
        if not clause:
            last = number
            continue
        _cite(article, clause)


def parse_article_body(text: str) -> list[ParsedArticle]:
    text = unicodedata.normalize("NFC", text)
    for space in HARD_SPACES:
        text = text.replace(space, " ")
    text = PATTERN_LIGATURE.sub(lambda m: LIGATURES[m.group(1)], text)
    text = PATTERN_SPACED_LINE.sub(_join_letters, text)
    text = PATTERN_ARTICLE_SPACED.sub(r"\1Artículo", text)
    text = PATTERN_LOOSE_SUFFIX.sub(r"\1-\2", text)
    text = PATTERN_POINT_BEFORE.sub(r"\1", text)
    text = _open_preliminary_rules(text)
    for _ in range(2):
        text = PATTERN_SPLIT_NUMBER.sub(lambda m: m[1] or m[2], text)
    text = _join_split_words(text)
    text = PATTERN_LABEL_WITH_QUOTES.sub(lambda m: m[1] + (m[2] or ""), text)
    text = _open_two_points(text)
    text = PATTERN_WITHOUT_PUNCTUATION.sub(r"\1\2.- ", text)

    hierarchies = list(PATTERN_HIERARCHY.finditer(text))
    headings = [_heading(m) for m in hierarchies]

    matches = sorted(
        list(PATTERN_ARTICLE.finditer(text))
        + list(PATTERN_ARTICLE_PLURAL.finditer(text))
        + _provisions_in_block(list(PATTERN_PROVISION.finditer(text)), headings)
        + _own_provisions(
            sorted(
                list(PATTERN_PROVISION_COLON.finditer(text))
                + list(PATTERN_NAMED_PROVISION.finditer(text)),
                key=lambda m: m.start(),
            ),
            headings,
        ),
        key=lambda m: m.start(),
    )
    matches = [
        m for m in matches if m.re is PATTERN_PROVISION or not _fallen_reference(text, m.start())
    ]
    if not matches:
        return []

    heading_lines = _line_starts(hierarchies, text)
    article_lines = _line_starts(matches, text)
    captions: list[tuple[str, int] | None] = [
        _caption_in_front(text, m.start(), heading_lines, article_lines) for m in matches
    ]

    articles: list[ParsedArticle] = []
    with_prefix: list[bool] = []
    hierarchy: dict[str, str] = {}
    heading_index = 0

    for index, match in enumerate(matches):
        article_start = match.start()

        while heading_index < len(headings) and headings[heading_index][0] < article_start:
            _, key, value, name = headings[heading_index]
            if key == "disposiciones":
                hierarchy.clear()
                hierarchy[key] = value
            elif key in LEVELS_ORDER:
                hierarchy.pop("disposiciones", None)
                position = LEVELS_ORDER.index(key)
                for lower in LEVELS_ORDER[position:]:
                    hierarchy.pop(lower, None)
                    hierarchy.pop(f"{lower}_nombre", None)
                hierarchy[key] = value
                if name is not None:
                    hierarchy[f"{key}_nombre"] = name
            heading_index += 1

        body_start = match.end()
        article_end = matches[index + 1].start() if index + 1 < len(matches) else len(text)

        following = captions[index + 1] if index + 1 < len(matches) else None
        body = _body_between(text, body_start, following[1] if following else article_end)

        if following is not None and not body:
            whole = _body_between(text, body_start, article_end)
            if whole:
                captions[index + 1] = None
                body = whole

        if not body:
            continue

        is_named = match.re is PATTERN_NAMED_PROVISION
        is_provision = is_named or match.re in (
            PATTERN_PROVISION,
            PATTERN_PROVISION_COLON,
        )
        is_plural = match.re is PATTERN_ARTICLE_PLURAL
        if is_plural:
            numbers = block_numbers(match.group("numbers"))
        else:
            number = normalize_number(match.group("number"))
            if is_provision:
                block = match.group("category") if is_named else hierarchy.get("disposiciones", "")
                number = f"{provision_prefix(block)}-{number}"
            numbers = [number]

        candidate = (
            not is_provision and not is_plural and is_citation_block(hierarchy.get("disposiciones"))
        )

        own = captions[index]
        for number in numbers:
            articles.append(
                ParsedArticle(
                    number=number,
                    text=body,
                    order=len(articles),
                    hierarchy=dict(hierarchy),
                    caption=own[0] if own is not None else None,
                    cited=candidate,
                )
            )
            with_prefix.append(is_provision)

    _decide_the_cited(articles, with_prefix)
    _mark_the_transcribed(articles)

    return articles
