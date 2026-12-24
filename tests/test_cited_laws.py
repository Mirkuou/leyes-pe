import pytest

from leyes_pe.indexing import cited_laws
from leyes_pe.indexing.cited_laws import (
    LAW_ALIASES,
    LawIdentity,
    resolve_cited_law,
)
from leyes_pe.ingestion.antecedents import DECLARATIONS
from leyes_pe.normalization import normalize_law_kind, normalize_law_number


@pytest.mark.parametrize(
    ("query", "kind", "number"),
    [
        ("articulo 200 de la Constitucion", "CONSTITUCION POLITICA DEL PERU", "1993"),
        (
            "artículo 2 de la Constitución Política del Perú",
            "CONSTITUCION POLITICA DEL PERU",
            "1993",
        ),
        ("art. 106 del Código Penal", "DECRETO LEGISLATIVO", "635"),
        ("artículo 1969 del Código Civil", "DECRETO LEGISLATIVO", "295"),
        ("artículo 268 del Código Procesal Penal", "DECRETO LEGISLATIVO", "957"),
        ("artículo 424 del Código Procesal Civil", "RESOLUCION MINISTERIAL", "010-93-JUS"),
        (
            "artículo 38 de la Ley de Productividad y Competitividad Laboral",
            "DECRETO SUPREMO",
            "003-97-TR",
        ),
        ("artículo 5 de la Ley 26887", "LEY", "26887"),
        ("artículo 5 de la Ley N° 26887", "LEY", "26887"),
        ("artículo 268 del Decreto Legislativo 957", "DECRETO LEGISLATIVO", "957"),
        ("artículo 268 del D. Leg. 957", "DECRETO LEGISLATIVO", "957"),
        ("artículo 38 del D.S. 003-97-TR", "DECRETO SUPREMO", "003-97-TR"),
        ("artículo 12 del Decreto Ley 25632", "DECRETO LEY", "25632"),
    ],
)
def test_resolves_the_law_the_query_names(query, kind, number):
    assert resolve_cited_law(query) == LawIdentity(kind=kind, number=number)


@pytest.mark.parametrize(
    "query",
    [
        "artículo 5",
        "art. 3-A",
        "plazo de 5 días hábiles",
        "artículo 8 de la Ley de Bases de la Carrera Administrativa",
    ],
)
def test_does_not_make_up_a_law_when_the_query_does_not_name_it(query):
    assert resolve_cited_law(query) is None


def test_the_colloquial_name_beats_the_formal_identity_in_the_same_query():
    query = "artículo 424 del Código Procesal Civil, Decreto Legislativo 768"

    assert resolve_cited_law(query) == LawIdentity(
        kind="RESOLUCION MINISTERIAL", number="010-93-JUS"
    )
    assert resolve_cited_law("artículo 424 del Decreto Legislativo 768") == LawIdentity(
        kind="DECRETO LEGISLATIVO", number="768"
    )


def test_the_longest_name_beats_the_shorter_one_inside_it(monkeypatch):
    monkeypatch.setattr(
        cited_laws,
        "_ALIAS_CATALOG",
        (
            ("Ley del Cafe", "LEY", "111", 1),
            ("Nueva Ley del Cafe", "LEY", "222", 1),
        ),
    )
    monkeypatch.setattr(cited_laws, "LAW_ALIASES", cited_laws._build_alias())

    assert cited_laws.resolve_cited_law("artículo 3 de la Nueva Ley del Cafe") == LawIdentity(
        kind="LEY", number="222"
    )
    assert cited_laws.resolve_cited_law("artículo 3 de la Ley del Cafe") == LawIdentity(
        kind="LEY", number="111"
    )


def test_the_floor_of_an_alias_declared_host_does_not_drop_below_its_minimum_articles():
    hosts = {
        (host.kind, host.number): host.minimum_article_body
        for declaration in DECLARATIONS
        for host in declaration.hosts
    }
    checked = 0
    for name, kind, number, floor in cited_laws._ALIAS_CATALOG:
        minimum = hosts.get((kind, number))
        if minimum is None:
            continue
        checked += 1
        assert floor >= minimum, (
            f"'{name}' -> {kind} {number} tiene suelo {floor} y la declaracion de "
            f"antecedentes promete al menos {minimum}: el alias acepta como sana una "
            "norma que la declaracion considera rota"
        )

    assert checked == 1, (
        f"{checked} alias apuntan a un anfitrion declarado; era 1 (el Codigo "
        "Civil -> DECRETO LEGISLATIVO 295) y este test deja de comprobar lo que dice"
    )


def test_the_aliases_are_canonical_and_not_repeated():
    names = [alias.name for alias in LAW_ALIASES]
    assert len(names) == len(set(names)), "hay un nombre coloquial repetido"

    for alias in LAW_ALIASES:
        assert alias.identity.kind == normalize_law_kind(alias.identity.kind)
        assert alias.identity.number == normalize_law_number(alias.identity.number)
