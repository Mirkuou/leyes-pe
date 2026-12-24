"""Lee las notas (*) que dicen qué norma cambió cada artículo."""

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from leyes_pe.db.models import FactScope, ValidityAction
from leyes_pe.ingestion.article_body import (
    FEMININE_ORDINALS,
    OPENING_QUOTES,
    ORDINALS,
    PATTERN_ARTICLE,
    PATTERN_ARTICLE_PLURAL,
    PATTERN_ITEM,
    PATTERN_PROVISION,
    ROMANS,
    SUFFIX_LETTERS,
    block_numbers,
    normalize_number,
)

MONTHS = {
    "enero": 1,
    "febrero": 2,
    "marzo": 3,
    "abril": 4,
    "mayo": 5,
    "junio": 6,
    "julio": 7,
    "agosto": 8,
    "setiembre": 9,
    "septiembre": 9,
    "octubre": 10,
    "noviembre": 11,
    "diciembre": 12,
}

LAW_KINDS = [
    "RESOLUCION LEGISLATIVA DEL CONGRESO DE LA REPUBLICA",
    "RESOLUCION LEGISLATIVA DEL CONGRESO",
    "RESOLUCION DEL CONGRESO DE LA REPUBLICA",
    "RESOLUCION DEL CONGRESO",
    "DECRETO LEGISLATIVO",
    "DECRETO SUPREMO",
    "DECRETO DE URGENCIA",
    "DECRETO LEY",
    "RESOLUCION LEGISLATIVA",
    "RESOLUCION MINISTERIAL",
    "RESOLUCION SUPREMA",
    "LEY",
]

PARTICIPLES: dict[str, ValidityAction] = {
    "modificad": ValidityAction.AMENDED,
    "sustituid": ValidityAction.REPLACED,
    "derogad": ValidityAction.REPEALED,
    "incorporad": ValidityAction.ADDED_BY_LAW,
    "adicionad": ValidityAction.ADDED_BY_LAW,
    "agregad": ValidityAction.ADDED_BY_LAW,
    "rectificad": ValidityAction.RECTIFIED,
}

AMBIT_MAX = 60

NUMBER_ABBREVIATION = r"(?:N\s*[oº°]?\s*\.?\s*[º°]?\s*)?"
NUMBER_OF_LAW = r"\d{1,5}(?:\s*-\s*[0-9A-Za-z][0-9A-Za-z/]*)*"

RUNNING_TEXT = r"(?:[^.;\n]|(?<=\d)\.(?=\d)|\n(?![ \t]*\n))"

PATTERN_NOTE = re.compile(
    r"\(\*+\)[ \t]*\n?[ \t]*"
    r"(?P<ambit>" + RUNNING_TEXT + r"{0," + str(AMBIT_MAX) + r"}?)"
    r"\b(?P<participle>" + "|".join(PARTICIPLES) + r")[oa]s?\b"
    r"[ \t]*\n?[ \t]*(?:por|mediante)\b"
    r"(?:"
    r"(?P<body>" + RUNNING_TEXT + r"{0,120}?)"
    r"(?P<kind>" + "|".join(t.replace(" ", r"\s+") for t in LAW_KINDS) + r")"
    r"\s*" + NUMBER_ABBREVIATION + r"(?P<number>" + NUMBER_OF_LAW + r")"
    r"|"
    r"[ \t]*\n?[ \t]*(?P<erratas>fe\s+de\s+erratas)"
    r")",
    re.IGNORECASE,
)

PATTERN_DATE = re.compile(
    r"publicad[oa]s?\s+(?:el\s+)?(?P<day>\d{1,2})\s*(?:de\s+|del\s+)?"
    r"(?P<mes>" + "|".join(MONTHS) + r")\s*(?:de\s+|del\s+)?(?P<year>\d{4})",
    re.IGNORECASE,
)

DATE_WINDOW = 140

COLUMN_CUT = re.compile(r"-\s+")

PATTERN_TRACE_OF_DATE = re.compile(
    r"\b\d{1,2}\b[^A-Za-z]{0,12}(?:de\s+|del\s+)?(?:" + "|".join(MONTHS) + r")\b",
    re.IGNORECASE,
)

PATTERN_ANTI_NOTE = re.compile(
    r"texto\s+vigente|declar[oó]\s+(?:nul[oa]|inconstitucional)",
    re.IGNORECASE,
)

ANTI_NOTE_WINDOW = 300

PATTERN_AMBIT_COMPLETE = re.compile(
    r"^(?:(?:el|la|los)\s+)?"
    r"(?:"
    r"articulos?(?:\s+[\dIVXLC]+(?:\s*[°º])?(?:-[A-Za-z])?)?"
    r"|presente\s+disposicion(?:\s+quedo)?"
    r"|disposicion"
    r"|"
    r")$",
    re.IGNORECASE,
)

PATTERN_AMBIT_CHAPTER_AND_ARTICLES = re.compile(
    r"^(?:el\s+)?capitulos?\s+y\s+articulos?$", re.IGNORECASE
)

PATTERN_DECLARED_NUMBER = re.compile(
    r"^(?:el\s+|los\s+)?articulos?\s+(?P<number>[\dIVXLC]+(?:\s*[°º])?(?:-[A-Za-z])?)\s*$",
    re.IGNORECASE,
)

PATTERN_PLURAL_SUBJECT = re.compile(r"^(?:el|la|los|las)?\s*articulos\b", re.IGNORECASE)


def plural_subject(ambit: str | None) -> bool:
    if ambit is None:
        return True
    return PATTERN_PLURAL_SUBJECT.match(_without_accents_isometric(ambit)) is not None


HEADING_NUMBER = r"\d+[°º]?(?:-[" + SUFFIX_LETTERS + r"])?+|" + ROMANS + r"|" + ORDINALS

PATTERN_CANDIDATE_HEADING = re.compile(
    r"^[ \t]*(?:\((?:\d{1,4})\)[ \t]*)?(?:[" + "".join(OPENING_QUOTES) + r"][ \t]*){0,2}"
    r"(?:Art[íi]culos?|ART[ÍI]CULOS?)(?:[ \t]+|[ \t]*\n(?![ \t]*\n)[ \t]*)"
    r"(?P<numbers>(?:del[ \t]+)?(?:" + HEADING_NUMBER + r")"
    r"(?:[ \t]*(?:,|;|y|al|a)[ \t]*(?:" + HEADING_NUMBER + r"))*)"
    r"[°º]?[ \t]*[.\-–—]{1,3}(?![.\-–—])",
    re.MULTILINE,
)

PATTERN_LIST_NUMBER = re.compile(HEADING_NUMBER)


def invisible_heading_numbers(text: str) -> list[str]:
    text = unicodedata.normalize("NFC", text)
    numbers: dict[str, None] = {}
    for match in PATTERN_CANDIDATE_HEADING.finditer(text):
        line_start = text.rfind("\n", 0, match.start()) + 1
        if PATTERN_ARTICLE.match(text, line_start) is not None:
            continue
        for raw in PATTERN_LIST_NUMBER.findall(match.group("numbers")):
            numbers[normalize_number(raw)] = None
    return list(numbers)


PATTERN_CANDIDATE_PROVISION = re.compile(
    r"^[ \t]*(?:\(\d{1,4}\)[ \t]*)?[" + "".join(OPENING_QUOTES) + r"]?[ \t]*"
    r"(?P<number>" + FEMININE_ORDINALS + r")"
    r"[ \t]*[.:\-–—]{1,3}(?![.\-–—])",
    re.MULTILINE,
)


def ordinals_of_inner_provisions(text: str) -> list[str]:
    text = unicodedata.normalize("NFC", text)
    ordinals: dict[str, None] = {}
    for match in PATTERN_CANDIDATE_PROVISION.finditer(text):
        ordinals[normalize_number(match.group("number"))] = None
    return list(ordinals)


def plural_block_numbers(text: str) -> list[str]:
    text = unicodedata.normalize("NFC", text)
    numbers: dict[str, None] = {}
    for match in PATTERN_ARTICLE_PLURAL.finditer(text):
        for raw in block_numbers(match.group("numbers")):
            numbers[normalize_number(raw)] = None
    return list(numbers)


TAIL_WINDOW = 300

PATTERN_MARK = re.compile(r"\(\*+\)")
PATTERN_BLANK_LINE = re.compile(r"\n[ \t]*\n")

PATTERN_RESUMES_BODY = re.compile(
    r"^[ \t]*[" + "".join(OPENING_QUOTES) + r"]" + r"|" + PATTERN_ITEM.pattern,
    re.MULTILINE,
)

PATTERN_ENDPOINT = re.compile(r"en\s+el\s+extremo", re.IGNORECASE)

PATTERN_CONDITION = re.compile(
    r"entrar[aá]n?\s+en\s+vigencia"
    r"|entre[n]?\s+en\s+vigencia"
    r"|a\s+partir\s+de\s+la\s+(?:entrada\s+en\s+)?vigencia"
    r"|surtir[aá]n?\s+efecto"
    r"|una\s+vez\s+(?:que|publicad)",
    re.IGNORECASE,
)

ERRATA_KIND = "FE DE ERRATAS"


@dataclass(frozen=True)
class ValidityNote:
    action: ValidityAction
    scope: FactScope
    ambit: str
    source_law_kind: str
    source_law_number: str
    date_value: date | None
    text: str
    offset: int
    end: int
    declared_article: str | None
    condition: str | None


def _without_accents_isometric(text: str) -> str:
    output = []
    for character in text:
        base = "".join(
            c for c in unicodedata.normalize("NFD", character) if unicodedata.category(c) != "Mn"
        )
        output.append(base if len(base) == 1 else character)
    return "".join(output)


def _scope(ambit_without_accents: str) -> FactScope:
    if PATTERN_AMBIT_COMPLETE.match(ambit_without_accents):
        return FactScope.FULL_ARTICLE
    if PATTERN_AMBIT_CHAPTER_AND_ARTICLES.match(ambit_without_accents):
        return FactScope.CHAPTER_AND_ARTICLES
    return FactScope.PARTIAL


def _end_of_tail(text: str, beginning: int) -> int:
    end = min(beginning + TAIL_WINDOW, len(text))
    for pattern in (
        PATTERN_MARK,
        PATTERN_ARTICLE,
        PATTERN_PROVISION,
        PATTERN_BLANK_LINE,
        PATTERN_RESUMES_BODY,
    ):
        match = pattern.search(text, beginning, end)
        if match is not None:
            end = min(end, match.start())
    return end


def trace_of_date(note_text: str) -> str | None:
    match = PATTERN_TRACE_OF_DATE.search(COLUMN_CUT.sub("", note_text))
    return match.group(0) if match is not None else None


def _date_value(tail: str) -> tuple[date | None, int]:
    match = PATTERN_DATE.search(tail)
    if match is None:
        return None, 0
    try:
        date_value = date(
            int(match.group("year")),
            MONTHS[match.group("mes").lower()],
            int(match.group("day")),
        )
    except ValueError:
        return None, match.end()
    return date_value, match.end()


def extract_notes(text: str) -> list[ValidityNote]:
    text = unicodedata.normalize("NFC", text)
    normalized = _without_accents_isometric(text)
    notes: list[ValidityNote] = []

    for match in PATTERN_NOTE.finditer(normalized):
        beginning = match.start()
        if PATTERN_ANTI_NOTE.search(normalized[beginning : beginning + ANTI_NOTE_WINDOW]):
            continue

        participle = match.group("participle").lower()
        action = PARTICIPLES.get(participle, ValidityAction.OTHER)

        if match.group("kind") is not None:
            origin_kind = re.sub(r"\s+", " ", match.group("kind")).upper().strip()
            origin_number = re.sub(r"\s+", "", match.group("number")).rstrip(".-,")
        else:
            origin_kind = ERRATA_KIND
            origin_number = ""

        match_end = match.end()
        date_value, progress = _date_value(normalized[match_end : match_end + DATE_WINDOW])
        tail_start = match_end + progress
        tail_end = _end_of_tail(normalized, tail_start)
        tail = normalized[tail_start:tail_end]

        ambit_start, ambit_end = match.span("ambit")
        ambit = re.sub(r"\s+", " ", text[ambit_start:ambit_end]).strip().strip("«»\"'“”() ")
        ambit_without_accents = _without_accents_isometric(ambit)
        scope = _scope(ambit_without_accents)
        if PATTERN_ENDPOINT.search(tail):
            scope = FactScope.PARTIAL

        declared = PATTERN_DECLARED_NUMBER.match(ambit_without_accents)
        condition = PATTERN_CONDITION.search(tail)

        notes.append(
            ValidityNote(
                action=action,
                scope=scope,
                ambit=ambit,
                source_law_kind=origin_kind,
                source_law_number=origin_number,
                date_value=date_value,
                text=re.sub(r"\s+", " ", text[beginning:tail_end]).strip(),
                offset=beginning,
                end=tail_end,
                declared_article=(normalize_number(declared.group("number")) if declared else None),
                condition=(
                    re.sub(r"\s+", " ", text[tail_start + condition.start() : tail_end]).strip()
                    if condition
                    else None
                ),
            )
        )

    return notes


def text_without_notes(text: str, notes: list[ValidityNote]) -> str:
    text = unicodedata.normalize("NFC", text)
    chunks: list[str] = []
    previous_end = 0
    for note in sorted(notes, key=lambda n: n.offset):
        if note.offset > previous_end:
            chunks.append(text[previous_end : note.offset])
        previous_end = max(previous_end, note.end)
    chunks.append(text[previous_end:])
    return "".join(chunks)


class MarkCause(StrEnum):
    READ = "leida"
    ABSORBED = "absorbida"
    ANTI_NOTE = "anti_nota"
    ORIGIN_NOT_REACHABLE = "origen_no_alcanzable"
    UNKNOWN_PARTICIPLE = "participio_desconocido"
    WITHOUT_NOTE_FORM = "sin_forma_de_nota"


GENERIC_PARTICIPLE = r"[a-zñ]{2,}[ai]d[oa]s?"

PATTERN_CENSUS_NOTE = re.compile(
    r"\(\*+\)[ \t]*\n?[ \t]*"
    r"(?:(?!\(\*+\))" + RUNNING_TEXT + r"){0," + str(AMBIT_MAX) + r"}?"
    r"\b(?P<participle>" + GENERIC_PARTICIPLE + r")\b"
    r"[ \t]*\n?[ \t]*(?:por|mediante)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class MarksCensus:
    by_cause: Counter[MarkCause]
    unknown_participles: Counter[str]

    @property
    def marks(self) -> int:
        return sum(self.by_cause.values())


def census_marks(text: str, notes: list[ValidityNote]) -> MarksCensus:
    text = unicodedata.normalize("NFC", text)
    normalized = _without_accents_isometric(text)

    beginnings = {note.offset for note in notes}
    marks = [m.start() for m in PATTERN_MARK.finditer(normalized)]
    foreign = beginnings - set(marks)
    if foreign:
        raise ValueError(
            f"notas que no empiezan en una marca de este texto: {sorted(foreign)}. "
            "`census_marks` exige el resultado de `extract_notes` sobre el mismo texto."
        )

    inside: set[int] = set()
    for note in notes:
        inside |= {m for m in marks if note.offset < m < note.end}

    by_cause: Counter[MarkCause] = Counter()
    unknown: Counter[str] = Counter()

    for mark in marks:
        if mark in beginnings:
            by_cause[MarkCause.READ] += 1
            continue
        if mark in inside:
            by_cause[MarkCause.ABSORBED] += 1
            continue
        if PATTERN_ANTI_NOTE.search(normalized[mark : mark + ANTI_NOTE_WINDOW]):
            by_cause[MarkCause.ANTI_NOTE] += 1
            continue
        form = PATTERN_CENSUS_NOTE.match(normalized, mark)
        if form is None:
            by_cause[MarkCause.WITHOUT_NOTE_FORM] += 1
            continue
        participle = form.group("participle").lower()
        if any(participle.startswith(root) for root in PARTICIPLES):
            by_cause[MarkCause.ORIGIN_NOT_REACHABLE] += 1
        else:
            by_cause[MarkCause.UNKNOWN_PARTICIPLE] += 1
            unknown[participle] += 1

    for cause in MarkCause:
        by_cause.setdefault(cause, 0)
    return MarksCensus(by_cause=by_cause, unknown_participles=unknown)
