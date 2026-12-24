"""La forma única de escribir el tipo y el número de una norma."""

import re
import unicodedata


def normalize_law_kind(kind: str) -> str:
    without_accents = "".join(
        c for c in unicodedata.normalize("NFD", kind) if unicodedata.category(c) != "Mn"
    )
    return re.sub(r"\s+", " ", without_accents).strip().upper()


PATTERN_NUMBER_PREFIX = re.compile(
    r"^(?:N\.?\s*[°º]|No\.|N\.|N\s+)\s*(?=\d)",
    re.IGNORECASE,
)


def normalize_law_number(number: str) -> str:
    return PATTERN_NUMBER_PREFIX.sub("", number.strip()).strip()
