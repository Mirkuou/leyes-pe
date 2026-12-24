"""Detecta en el texto qué norma deroga o modifica a cuál."""

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

from leyes_pe.db.models import RelationKind
from leyes_pe.ingestion.article_body import normalize_number, provision_prefix

Scope = Literal["norma_completa", "articulos"]

SELF_REFERENCING_SUBJECT = (
    r"(?:(?:la|el)\s+presente|est[ae])\s+"
    r"(?:ley|norma|c[oó]digo|reglamento|decreto|resoluci[oó]n)"
    r"(?:\s+(?:legislativo|supremo|ley|de\s+urgencia|legislativa|ministerial|suprema))?"
    r"\s+"
)

# Lista cerrada: "derogación" o "derogatoria" no derogan nada.
VERB_FORMS = {
    "deroga": (
        r"derogu?e(?:se|nse)|deroga(?:se|nse)"
        r"|se\s+derogan?|queda(?:n)?\s+derogad[oa]s?"
        r"|" + SELF_REFERENCING_SUBJECT + r"derogan?"
    ),
    "modifica": (
        r"modifique(?:se|nse)|modifica(?:se|nse)"
        r"|se\s+modifican?|queda(?:n)?\s+modificad[oa]s?"
        r"|" + SELF_REFERENCING_SUBJECT + r"modifican?"
    ),
    "sustituye": (
        r"sustituy[ae](?:se|nse)"
        r"|se\s+sustituyen?|queda(?:n)?\s+sustituid[oa]s?"
        r"|" + SELF_REFERENCING_SUBJECT + r"sustituyen?"
    ),
}

RELATIONS = {
    "deroga": RelationKind.REPEALS,
    "modifica": RelationKind.AMENDS,
    "sustituye": RelationKind.REPLACES,
}

LAW_KINDS = [
    "DECRETO LEGISLATIVO",
    "DECRETO SUPREMO",
    "DECRETO DE URGENCIA",
    "DECRETO LEY",
    "RESOLUCION LEGISLATIVA",
    "RESOLUCION MINISTERIAL",
    "RESOLUCION SUPREMA",
    "LEY",
]

BODY = r"(?:[^.;\n]|(?<=\d)\.(?=\d)|\n(?![ \t]*\n)){0,120}?"

NUMBER_ABBREVIATION = r"(?:N\s*[oº°]?\s*\.?\s*[º°]?\s*)?"

PATTERN_CLAUSE = re.compile(
    r"\b(?:" + "|".join(f"(?P<{name}>{forms})" for name, forms in VERB_FORMS.items()) + r")\b"
    r"(?P<body>" + BODY + r")"
    r"(?P<kind>" + "|".join(t.replace(" ", r"\s+") for t in LAW_KINDS) + r")"
    r"\s*" + NUMBER_ABBREVIATION + r"(?P<number>\d[\w\-]*)",
    re.IGNORECASE,
)

PATTERN_ARTICLES = re.compile(
    r"art[íi]culos?\s+(?P<items>[\d\s,yYeE\-A-Z°º]+?)(?=\s+(?:de|del)\b)", re.IGNORECASE
)

PATTERN_RANGE = re.compile(r"\b(\d+)\s+al\s+(\d+)\b", re.IGNORECASE)

RANGE_LIMIT = 200

PROVISION_ORDINALS = (
    r"(?:d[eé]cim[ao]\s+)?"
    r"(?:[úu]nica|primera|segunda|tercera|cuarta|quinta|sexta|s[ée]ptima|octava|novena"
    r"|d[ée]cima|und[ée]cima|duod[ée]cima)"
)

PATTERN_DESTINATION_PROVISION = re.compile(
    r"(?P<ordinal>" + PROVISION_ORDINALS + r")\s+"
    r"(?P<block>disposici[oó]n(?:es)?\s+"
    r"(?:complementaria(?:s)?(?:\s+(?:final|transitoria|derogatoria|modificatoria)(?:es|s)?)?"
    r"|(?:final|transitoria|derogatoria|modificatoria)(?:es|s)?))",
    re.IGNORECASE,
)

PATTERN_AMBIT_PARTIAL = re.compile(
    r"\b(?:art[ií]culos?|disposici[oó]n(?:es)?|t[ií]tulos?|cap[ií]tulos?|secci[oó]n(?:es)?"
    r"|sub\s?cap[ií]tulos?|libros?|numerales?|literales?|incisos?|p[aá]rrafos?"
    r"|ac[aá]pites?|anexos?|ap[eé]ndices?)\b",
    re.IGNORECASE,
)

PATTERN_NEGATION = re.compile(r"\b(?:no|ni|nunca|tampoco|nada)\b", re.IGNORECASE)

# Ante la duda no se marca: ocultar un artículo vigente es peor.
NEGATION_WINDOW = 60
PATTERN_BOUNDARY = re.compile(r"[.;]|\n[ \t]*\n")

PATTERN_AGENT = re.compile(r"^\s*(?:por|mediante)\b", re.IGNORECASE)
PATTERN_AGENT_IN_BODY = re.compile(r"\b(?:por|mediante)\b", re.IGNORECASE)

PATTERN_INTERVENING_LAW = re.compile(
    r"\b(?:reglamentos?"
    r"|TUO"
    r"|texto\s+[uú]nico\s+ordenado"
    r"|TUPA"
    r"|texto\s+[uú]nico\s+de\s+procedimientos\s+administrativos)\b",
    re.IGNORECASE,
)

PATTERN_SUBORDINATE = re.compile(
    r"\bque\b"
    r"|\bal\s+amparo\s+de\b"
    r"|\ben\s+el\s+marco\s+de\b"
    r"|\ben\s+concordancia\s+con\b"
    r"|\bde\s+acuerdo\s+con\b"
    r"|\bconforme\s+a\b"
    r"|\ba\s+partir\s+de\b"
    r"|\b(?:previst|establecid|dispuest|se[nñ]alad|contemplad|referid|regulad)[oa]s?\s+(?:en|por)\b"
    r"|\b(?:aprobad|reglamentad|cread|modificad)[oa]s?\s+(?:por|mediante|al\s+amparo)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class LegalReference:
    kind: RelationKind
    law_kind: str
    law_number: str
    articles: list[str]
    scope: Scope
    origin_text: str


def _without_accents_isometric(text: str) -> str:
    output = []
    for character in text:
        base = "".join(
            c for c in unicodedata.normalize("NFD", character) if unicodedata.category(c) != "Mn"
        )
        output.append(base if len(base) == 1 else character)
    return "".join(output)


def _is_negated(text: str, beginning: int) -> bool:
    previous = text[max(0, beginning - NEGATION_WINDOW) : beginning]
    boundaries = list(PATTERN_BOUNDARY.finditer(previous))
    if boundaries:
        previous = previous[boundaries[-1].end() :]
    return PATTERN_NEGATION.search(previous) is not None


def _expand_ranges(raw: str) -> str:
    def expand(match: re.Match[str]) -> str:
        beginning, end = int(match.group(1)), int(match.group(2))
        if end < beginning or end - beginning + 1 > RANGE_LIMIT:
            return " "
        return ",".join(str(number) for number in range(beginning, end + 1))

    return PATTERN_RANGE.sub(expand, raw)


def _extract_articles(body: str, original_body: str) -> list[str]:
    match = PATTERN_ARTICLES.search(body)
    if not match:
        return []
    beginning, end = match.span("items")
    raw = _expand_ranges(original_body[beginning:end])
    parts = re.split(r"[,\s]+(?:y|e)?[,\s]*", raw)
    return [
        normalize_number(p.strip().rstrip("°º"))
        for p in parts
        if p.strip() and re.match(r"^\d", p.strip())
    ]


def _extract_provisions(body: str, original_body: str) -> list[str]:
    identifiers = []
    for match in PATTERN_DESTINATION_PROVISION.finditer(body):
        ordinal_start, ordinal_end = match.span("ordinal")
        block_start, block_end = match.span("block")
        ordinal = normalize_number(original_body[ordinal_start:ordinal_end])
        prefix = provision_prefix(original_body[block_start:block_end])
        identifiers.append(f"{prefix}-{ordinal}")
    return identifiers


def _scope(body: str, parts: list[str]) -> Scope | None:
    if parts:
        return "articulos"
    if PATTERN_AMBIT_PARTIAL.search(body):
        return None
    return "norma_completa"


def detect_references(text: str) -> list[LegalReference]:
    text = unicodedata.normalize("NFC", text)
    normalized = _without_accents_isometric(text)
    references: list[LegalReference] = []

    for match in PATTERN_CLAUSE.finditer(normalized):
        name = next(n for n in RELATIONS if match.group(n) is not None)
        verb = match.group(name)
        body = match.group("body")
        body_start, body_end = match.span("body")

        if _is_negated(normalized, match.start()):
            continue
        if PATTERN_AGENT.search(body):
            continue
        if verb.lower().startswith("queda") and PATTERN_AGENT_IN_BODY.search(body):
            continue
        if PATTERN_SUBORDINATE.search(body):
            continue
        if PATTERN_INTERVENING_LAW.search(body):
            continue

        original_body = text[body_start:body_end]
        parts = _extract_articles(body, original_body) + _extract_provisions(body, original_body)
        scope = _scope(body, parts)
        if scope is None:
            continue

        references.append(
            LegalReference(
                kind=RELATIONS[name],
                law_kind=re.sub(r"\s+", " ", match.group("kind")).upper().strip(),
                law_number=match.group("number").strip().rstrip(".-,"),
                articles=parts,
                scope=scope,
                origin_text=text[match.start() : match.end()].strip(),
            )
        )

    return references
