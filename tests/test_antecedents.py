from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from leyes_pe.ingestion.antecedents import (
    Antecedent,
    Host,
    Reproductions,
    document_reproductions,
)


def _antecedent(returns_to=("DECRETO LEGISLATIVO", "295")) -> Antecedent:
    return Antecedent(
        kind="DECRETO SUPREMO",
        number="95",
        returns_to=returns_to,
        own_article_body=0,
        rationale="de prueba",
    )


def _host(kind="DECRETO LEGISLATIVO", number="295") -> Host:
    return Host(
        kind=kind,
        number=number,
        minimum_article_body=1,
        promulgation_prefix="PROM",
        expected_promulgations=("PROM-1",),
        minimum_statuses=(),
    )


def _coherent(**changes) -> Reproductions:
    base = {
        "document": 1,
        "antecedents": (_antecedent(),),
        "hosts": (_host(),),
        "removes": (("DECRETO SUPREMO", "95"),),
        "rationale": "de prueba",
    }
    return Reproductions(**{**base, **changes})


def test_the_test_declaration_passes_all_the_guards():
    _coherent().check()


def test_a_declaration_declaring_nothing_blows_up():
    with pytest.raises(ValueError, match="no declara ningún antecedente"):
        Reproductions(
            document=1, antecedents=(), hosts=(), removes=(), rationale="de prueba"
        ).check()


def test_a_declaration_without_antecedents_blames_the_right_guard():
    with pytest.raises(ValueError, match="no declara ningún antecedente"):
        Reproductions(
            document=1,
            antecedents=(),
            hosts=(_host(),),
            removes=(),
            rationale="de prueba",
        ).check()


def test_document_60_declares_its_two_antecedents():
    declaration = document_reproductions(60)

    assert [a.identity for a in declaration.antecedents] == [
        ("LEY", "23403"),
        ("DECRETO SUPREMO", "95"),
    ]


def test_a_destination_that_is_not_a_host_blows_up():
    with pytest.raises(ValueError, match="returns_to"):
        Reproductions(
            document=1,
            antecedents=(_antecedent(returns_to=("LEY", "999")),),
            hosts=(_host(),),
            removes=(),
            rationale="de prueba",
        ).check()


def test_a_host_to_which_nothing_returns_blows_up():
    with pytest.raises(ValueError, match="no reciben"):
        Reproductions(
            document=1,
            antecedents=(_antecedent(),),
            hosts=(_host(), _host(number="296")),
            removes=(),
            rationale="de prueba",
        ).check()


def test_an_identity_both_antecedent_and_host_blows_up():
    with pytest.raises(ValueError, match="a la vez"):
        Reproductions(
            document=1,
            antecedents=(_antecedent(returns_to=("DECRETO SUPREMO", "95")),),
            hosts=(_host(kind="DECRETO SUPREMO", number="95"),),
            removes=(),
            rationale="de prueba",
        ).check()


def test_an_antecedent_declared_twice_blows_up():
    with pytest.raises(ValueError, match="dos veces"):
        Reproductions(
            document=1,
            antecedents=(_antecedent(), _antecedent()),
            hosts=(_host(),),
            removes=(),
            rationale="de prueba",
        ).check()


def test_a_host_declared_twice_blows_up():
    with pytest.raises(ValueError, match="dos veces como anfitrión"):
        _coherent(hosts=(_host(), _host())).check()


def test_an_identity_in_both_lists_blames_the_right_guard():
    with pytest.raises(ValueError, match="a la vez"):
        _coherent(
            hosts=(_host(), _host(kind="DECRETO SUPREMO", number="95")),
        ).check()


def test_removing_the_host_blows_up():
    with pytest.raises(ValueError, match="solo se retira del corpus"):
        _coherent(
            removes=(("DECRETO SUPREMO", "95"), ("DECRETO LEGISLATIVO", "295")),
        ).check()


def test_an_antecedent_without_own_articles_that_is_not_removed_blows_up():
    with pytest.raises(ValueError, match="sobreviviría vacía"):
        _coherent(removes=()).check()


@pytest.mark.parametrize(
    ("prefix", "expected_ones"),
    [
        (None, ("PROM-1",)),
        ("PROM", ()),
        ("PROM", ("DCF-Primera",)),
    ],
)
def test_a_prefix_not_matching_its_promulgations_blows_up(prefix, expected_ones):
    host = Host(
        kind="DECRETO LEGISLATIVO",
        number="295",
        minimum_article_body=1,
        promulgation_prefix=prefix,
        expected_promulgations=expected_ones,
        minimum_statuses=(),
    )

    with pytest.raises(ValueError, match="prefijo"):
        _coherent(hosts=(host,)).check()


def test_two_declarations_for_the_same_document_blow_up(monkeypatch):
    import leyes_pe.ingestion.antecedents as module

    monkeypatch.setattr(module, "DECLARATIONS", (_coherent(), _coherent()))

    with pytest.raises(ValueError, match="más de una declaración"):
        module.validate_declarations()


def test_patching_the_table_changes_what_is_resolved(monkeypatch):
    import leyes_pe.ingestion.antecedents as module

    made_up = Reproductions(
        document=99,
        antecedents=(_antecedent(),),
        hosts=(_host(),),
        removes=(("DECRETO SUPREMO", "95"),),
        rationale="de prueba",
    )
    monkeypatch.setattr(module, "DECLARATIONS", (made_up,))

    assert module.document_reproductions(99) is made_up
    assert module.document_reproductions(60) is None


_BROKEN_DECLARATION = """    Reproductions(
        document=999,
        antecedents=(
            Antecedent(
                kind="DECRETO SUPREMO",
                number="95",
                returns_to=("LEY", "999"),
                own_article_body=0,
                rationale="inyectada por el test",
            ),
        ),
        hosts=(),
        removes=(),
        rationale="inyectada por el test",
    ),
"""


def test_the_real_table_is_validated_on_import(tmp_path, monkeypatch):
    import leyes_pe.ingestion.antecedents as module

    source = Path(module.__file__).read_text(encoding="utf-8")
    anchor = "DECLARATIONS: tuple[Reproductions, ...] = (\n"
    assert source.count(anchor) == 1, "el literal de la tabla ha cambiado de forma"

    copy = tmp_path / "antecedentes_con_la_tabla_rota.py"
    copy.write_text(source.replace(anchor, anchor + _BROKEN_DECLARATION), encoding="utf-8")

    spec = importlib.util.spec_from_file_location(copy.stem, copy)
    broken_module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, broken_module)

    with pytest.raises(ValueError, match="returns_to"):
        spec.loader.exec_module(broken_module)
