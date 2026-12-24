"""Distingue cita exacta, término técnico y lenguaje corriente."""

import re

from sqlalchemy.orm import Session

from leyes_pe.engine.models import QueryMode
from leyes_pe.indexing.full_text import cited_article

PATTERN_QUESTION = re.compile(
    r"[¿?]|^\s*(?:qu[eé]|cu[aá]l|cu[aá]nto|cu[aá]ndo|c[oó]mo|d[oó]nde|qui[eé]n|puedo|"
    r"me\s+pueden|se\s+puede|hay\s+que|tengo\s+que)\b",
    re.IGNORECASE,
)


def classify(session: Session, query: str) -> QueryMode:
    if cited_article(session, query) is not None:
        return QueryMode.EXACT
    if PATTERN_QUESTION.search(query):
        return QueryMode.NATURAL
    return QueryMode.TECHNICAL
