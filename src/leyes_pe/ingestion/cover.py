"""Reconoce qué normas declara un documento."""

import re
import unicodedata
from dataclasses import dataclass
from datetime import date

from leyes_pe.normalization import normalize_law_kind, normalize_law_number

# De más específico a menos: "DECRETO LEY" antes que "LEY".
LAW_KINDS = [
    "DECRETO LEGISLATIVO",
    "DECRETO SUPREMO",
    "DECRETO DE URGENCIA",
    "DECRETO LEY",
    "RESOLUCION LEGISLATIVA",
    "RESOLUCION MINISTERIAL",
    "RESOLUCION SUPREMA",
    "RESOLUCION SBS",
    "LEY",
]

NUMBER_PREFIX = r"(?:N[ \t]*\.?[ \t]*[°º]?|No\.)"

PATTERN_DECLARATION = re.compile(
    r"^[ \t]*(?P<kind>" + "|".join(t.replace(" ", r"[ \t]+") for t in LAW_KINDS) + r")"
    r"(?:"
    r"[ \t]+" + NUMBER_PREFIX + r"?[ \t]*"
    r"|[ \t]*\n[ \t]*" + NUMBER_PREFIX + r"[ \t]*"
    r")"
    r"(?P<number>\d[\w\-]*)[ \t]*$",
    re.MULTILINE,
)


QUALIFIER_ONLY_IN_CAPITALS = "DE SUPERINTENDENCIA"

RESOLUTION_QUALIFIERS = [
    "DEL SUPERINTENDENTE NACIONAL DE LOS REGISTROS PUBLICOS",
    "ADMINISTRATIVA DEL TITULAR DEL PLIEGO DEL PODER JUDICIAL",
    QUALIFIER_ONLY_IN_CAPITALS,
]

PATTERN_RESOLUTION_DECLARATION = re.compile(
    r"^[ \t]*RESOLUCION"
    r"(?:[ \t\n]+(?:"
    + "|".join(c.replace(" ", r"[ \t\n]+") for c in RESOLUTION_QUALIFIERS)
    + r"))?"
    r"[ \t\n]*" + NUMBER_PREFIX + r"[ \t]*"
    r"(?P<number>\d(?:[\w\-/]*\w)?)[ \t]*$",
    re.MULTILINE,
)

RESOLUTION_KIND = "RESOLUCION"


CONSTITUTION_KIND = "CONSTITUCION POLITICA DEL PERU"

PATTERN_CONSTITUTION = re.compile(
    r"^[ \t]*CONSTITUCION[ \t\n]+POLITICA[ \t\n]+DEL[ \t\n]+PERU[ \t]*\n"
    r"\([ \t\n]*PUBLICAD[AO][ \t\n]+EN[ \t\n]+"
    r"(?:EL[ \t\n]+DIARIO[ \t\n]+OFICIAL|SEPARATA[ \t\n]+ESPECIAL)"
    r"[^)]*?(?P<year>\d{4})[ \t\n]*\)",
    re.MULTILINE,
)


@dataclass(frozen=True)
class DeclaredLaw:
    kind: str
    number: str
    beginning: int


def _normalize_with_mapping(text: str) -> tuple[str, list[int]]:
    pieces: list[str] = []
    mapping: list[int] = []
    for position, character in enumerate(text):
        base = "".join(
            c for c in unicodedata.normalize("NFD", character) if unicodedata.category(c) != "Mn"
        ).upper()
        pieces.append(base)
        mapping.extend([position] * len(base))
    return "".join(pieces), mapping


def declarations_in_text(text: str) -> list[DeclaredLaw]:
    normalized, mapping = _normalize_with_mapping(text)
    found = [
        DeclaredLaw(
            kind=normalize_law_kind(match.group("kind")),
            number=normalize_law_number(match.group("number")),
            beginning=mapping[match.start()],
        )
        for match in PATTERN_DECLARATION.finditer(normalized)
    ]
    found += [
        DeclaredLaw(
            kind=RESOLUTION_KIND,
            number=normalize_law_number(match.group("number")),
            beginning=mapping[match.start()],
        )
        for match in PATTERN_RESOLUTION_DECLARATION.finditer(normalized)
        if "SUPERINTENDENCIA" not in match.group()
        or "SUPERINTENDENCIA" in text[mapping[match.start()] : mapping[match.end() - 1]]
    ]
    found += [
        DeclaredLaw(
            kind=CONSTITUTION_KIND,
            number=match.group("year"),
            beginning=mapping[match.start()],
        )
        for match in PATTERN_CONSTITUTION.finditer(normalized)
    ]
    return sorted(found, key=lambda declared: declared.beginning)


def identify_declared_laws(text: str) -> list[DeclaredLaw]:
    declared_rows: list[DeclaredLaw] = []
    seen: set[tuple[str, str]] = set()

    for declaration in declarations_in_text(text):
        if (declaration.kind, declaration.number) in seen:
            continue
        seen.add((declaration.kind, declaration.number))
        declared_rows.append(declaration)

    return declared_rows


PATTERN_UPDATED = re.compile(
    r"ACTUALIZAD[AO]\s+(?P<day>\d{1,2})/(?P<mes>\d{1,2})/(?P<year>\d{4})",
    re.IGNORECASE,
)


def extract_consolidation_date(text: str) -> date | None:
    match = PATTERN_UPDATED.search(text)
    if match is None:
        return None
    try:
        return date(int(match["year"]), int(match["mes"]), int(match["day"]))
    except ValueError:
        return None
