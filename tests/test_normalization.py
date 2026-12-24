import pytest

from leyes_pe.normalization import normalize_law_kind, normalize_law_number


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        ("Nº 31672", "31672"),
        ("N° 31672", "31672"),
        ("N.° 31672", "31672"),
        ("N.º 31672", "31672"),
        ("No. 31672", "31672"),
        ("N 31672", "31672"),
        ("31672", "31672"),
        ("  31672  ", "31672"),
        ("N°31672", "31672"),
        ("003-97-TR", "003-97-TR"),
        ("N° 003-97-TR", "003-97-TR"),
        ("011-2020-JUS", "011-2020-JUS"),
    ],
)
def test_removes_the_numbering_prefix(entry, expected):
    assert normalize_law_number(entry) == expected


@pytest.mark.parametrize(
    "identifier",
    ["EP-35-2", "EP-1-0", "NO-IDENTIFICADA-7"],
)
def test_does_not_mutilate_synthetic_identifiers(identifier):
    assert normalize_law_number(identifier) == identifier


def test_does_not_remove_an_n_that_is_part_of_the_number():
    assert normalize_law_number("N15A") == "N15A"


def test_normalize_kind_keeps_working():
    assert normalize_law_kind("Resolución Legislativa") == "RESOLUCION LEGISLATIVA"
