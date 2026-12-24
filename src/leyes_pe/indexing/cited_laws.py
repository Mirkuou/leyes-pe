"""Reconoce la norma que nombra una consulta."""

from __future__ import annotations

import re
from dataclasses import dataclass

from leyes_pe.normalization import normalize_law_kind, normalize_law_number
from leyes_pe.validity.detector import LAW_KINDS, NUMBER_ABBREVIATION


@dataclass(frozen=True)
class LawIdentity:
    kind: str
    number: str


@dataclass(frozen=True)
class LawAlias:
    name: str
    identity: LawIdentity
    pattern: re.Pattern[str]


def _canonicalize(text: str) -> str:
    return normalize_law_kind(text)


_ALIAS_CATALOG: tuple[tuple[str, str, str, int], ...] = (
    ("Constitución Política del Perú", "CONSTITUCION POLITICA DEL PERU", "1993", 229),
    ("Constitución", "CONSTITUCION POLITICA DEL PERU", "1993", 229),
    ("Código Civil", "DECRETO LEGISLATIVO", "295", 2089),
    ("Código Penal", "DECRETO LEGISLATIVO", "635", 634),
    ("Código Procesal Penal", "DECRETO LEGISLATIVO", "957", 604),
    ("Nuevo Código Procesal Penal", "DECRETO LEGISLATIVO", "957", 604),
    ("Código Procesal Civil", "RESOLUCION MINISTERIAL", "010-93-JUS", 909),
    ("Código Tributario", "DECRETO SUPREMO", "133-2013-EF", 198),
    ("Código Procesal Constitucional", "LEY", "31307", 141),
    ("Código de los Niños y Adolescentes", "LEY", "27337", 212),
    ("Código de Protección y Defensa del Consumidor", "LEY", "29571", 183),
    ("Código del Consumidor", "LEY", "29571", 183),
    ("Código de Responsabilidad Penal de Adolescentes", "DECRETO LEGISLATIVO", "1348", 209),
    ("Ley General de Sociedades", "LEY", "26887", 481),
    ("Ley de Títulos Valores", "LEY", "27287", 302),
    ("Ley General del Sistema Financiero", "LEY", "26702", 371),
    ("Ley de Productividad y Competitividad Laboral", "DECRETO SUPREMO", "003-97-TR", 108),
    ("Ley de Seguridad y Salud en el Trabajo", "LEY", "29783", 113),
    (
        "Ley Orgánica del Poder Judicial",
        "DECRETO SUPREMO",
        "017-93-JUS",
        309,
    ),
    ("Ley del Procedimiento Administrativo General", "DECRETO SUPREMO", "006-2026-JUS", 288),
    ("Ley Orgánica de Municipalidades", "LEY", "27972", 203),
    (
        "Nueva Ley Procesal del Trabajo",
        "LEY",
        "29497",
        97,
    ),
    ("Ley Procesal del Trabajo", "LEY", "29497", 97),
    ("Ley del Servicio Civil", "LEY", "30057", 128),
    ("Ley General del Ambiente", "LEY", "28611", 170),
    ("Ley sobre el Derecho de Autor", "DECRETO LEGISLATIVO", "822", 235),
)


def _build_alias() -> tuple[LawAlias, ...]:
    alias = [
        LawAlias(
            name=_canonicalize(name),
            identity=LawIdentity(
                kind=normalize_law_kind(kind),
                number=normalize_law_number(number),
            ),
            pattern=re.compile(rf"\b{re.escape(_canonicalize(name))}\b"),
        )
        for name, kind, number, _ in _ALIAS_CATALOG
    ]
    return tuple(sorted(alias, key=lambda a: len(a.name), reverse=True))


LAW_ALIASES = _build_alias()


_KIND_ABBREVIATIONS: tuple[tuple[str, str], ...] = (
    (r"D\.?\s*LEG\.?", "DECRETO LEGISLATIVO"),
    (r"D\.?\s*S\.?", "DECRETO SUPREMO"),
    (r"D\.?\s*L\.?", "DECRETO LEY"),
    (r"D\.?\s*U\.?", "DECRETO DE URGENCIA"),
    (r"R\.?\s*LEG\.?", "RESOLUCION LEGISLATIVA"),
    (r"R\.?\s*M\.?", "RESOLUCION MINISTERIAL"),
    (r"R\.?\s*S\.?", "RESOLUCION SUPREMA"),
)

_KIND_ALTERNATIVES: tuple[tuple[str, str], ...] = (
    tuple((kind.replace(" ", r"\s+"), kind) for kind in LAW_KINDS) + _KIND_ABBREVIATIONS
)

_KIND_BY_GROUP = {f"tipo{i}": canonical for i, (_, canonical) in enumerate(_KIND_ALTERNATIVES)}

PATTERN_EXPLICIT_LAW = re.compile(
    r"\b(?:"
    + "|".join(f"(?P<tipo{i}>{pattern})" for i, (pattern, _) in enumerate(_KIND_ALTERNATIVES))
    + r")\s*"
    + NUMBER_ABBREVIATION
    + r"(?P<number>\d[\w\-]*)"
)


def resolve_cited_law(query: str) -> LawIdentity | None:
    canonical_law = _canonicalize(query)

    for alias in LAW_ALIASES:
        if alias.pattern.search(canonical_law):
            return alias.identity

    match = PATTERN_EXPLICIT_LAW.search(canonical_law)
    if match is None:
        return None
    group = next(g for g in _KIND_BY_GROUP if match.group(g) is not None)
    return LawIdentity(
        kind=_KIND_BY_GROUP[group],
        number=normalize_law_number(match.group("number")),
    )
