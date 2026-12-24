"""Reconoce las disposiciones que citan texto de otra norma."""

from __future__ import annotations

import re
from collections.abc import Sequence

_CITATION_BLOCK = re.compile(r"MODIFICAT|DEROGATOR|SUSTITU", re.IGNORECASE)

_ELLIPSIS = re.compile(r"\(\s*(?:\.\.\.|…)\s*\)")

_CITED_LAW = re.compile(
    r"(?P<kind>LEY|DECRETO\s+LEGISLATIVO|DECRETO\s+SUPREMO|DECRETO\s+LEY|"
    r"RESOLUCI[OÓ]N\s+MINISTERIAL|DECRETO\s+DE\s+URGENCIA)"
    r"\s+(?:N[º°]?\s*)?(?P<number>[0-9]{3,5}(?:-[0-9]{4}-[A-Z]+)?)",
    re.IGNORECASE,
)


ANNEX_DENSITY_THRESHOLD = 0.90


def is_citation_block(caption_label: str | None) -> bool:
    return caption_label is not None and _CITATION_BLOCK.search(caption_label) is not None


def exempt_stretch(
    numbers_with_prefix: Sequence[bool],
    ends_in_another_citation_block: bool,
) -> bool:
    if not numbers_with_prefix:
        return False
    if ends_in_another_citation_block:
        return False
    ordinary = sum(1 for with_prefix in numbers_with_prefix if not with_prefix)
    return ordinary / len(numbers_with_prefix) >= ANNEX_DENSITY_THRESHOLD


def detect_partial(text: str) -> bool:
    return _ELLIPSIS.search(text) is not None


def resolve_origin(text: str, previous_context: str) -> tuple[str, str] | None:
    for source in (previous_context, text):
        match = _CITED_LAW.search(source)
        if match:
            kind = re.sub(r"\s+", " ", match.group("kind").upper())
            kind = kind.replace("RESOLUCIÓN", "RESOLUCION")
            return (kind, match.group("number").upper())
    return None
