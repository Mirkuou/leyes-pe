import json
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "amendments"))

import add_amendment
import batches
import gaps
import gazette


def target(kind, number, articles=(), notes=None):
    row = SimpleNamespace(kind=kind, number=number, document=1, consolidated=None)
    return gaps.Target(row, articles, notes or {})


def test_expanding_rebuilds_the_flat_list_of_the_portal():
    flat = [{"_1": 2}, "hits", [3, 4], "a", {"_5": -5}, "op"]
    assert gazette._expand(json.dumps(flat)) == {"hits": ["a", {"op": None}]}


def test_searching_requires_words_and_edition():
    with pytest.raises(ValueError):
        gazette.search("", "NL")


@pytest.mark.parametrize(
    ("text", "units"),
    [
        (
            "Se incorpora la Quinta Disposición Complementaria Final al Decreto Legislativo 1439",
            ["dcf-quinta"],
        ),
        (
            "Artículo 2.- Modificación del artículo 8 del Decreto Legislativo N° 1439. Se modifica:",
            ["8"],
        ),
        ("Se incorpora el artículo 17-C al Decreto Legislativo N° 1439", ["17-c"]),
        ("Derogar el artículo 26 del Decreto Legislativo N° 1439.", ["26"]),
        (
            "Modifícanse los artículos 3, 5-A y 12 del Decreto Legislativo Nº 1439",
            ["3", "5-a", "12"],
        ),
        (
            "Modif\ufffdquense los art\ufffdculos 4\ufffd y 9\ufffd del Decreto Legislativo N\ufffd 1439",
            ["4", "9"],
        ),
        ("Se modiﬁ ca el artículo 7 del Decreto Legislativo N.° 1439", ["7"]),
        (
            "Modificación del Decreto Legislativo N° 1439, incorporando el numeral 11.5 al artículo 11",
            ["11"],
        ),
    ],
)
def test_a_clause_says_which_articles_it_changes(text, units):
    [(_, located_rows)] = gaps.clauses(gaps.flat(text), target("DECRETO LEGISLATIVO", "1439"))
    assert located_rows == units


@pytest.mark.parametrize(
    "text",
    [
        "De conformidad con el artículo 5 del Decreto Legislativo N° 1439;",
        "Tiene por objeto modificar el Decreto Legislativo N° 1439. Artículo 2.- Vigencia",
        "Incorporar al personal del régimen del Decreto Legislativo 1439 al artículo 2 de la ley",
        "Se modifica el artículo 5 del Decreto Legislativo N° 14390",
        "Se modifica el artículo 5 de la Ley N° 1439",
        "Modifícase el artículo 5 del Reglamento del Decreto Legislativo N° 1439",
        "Modifícase el artículo 5 de la Ley 30000, a fin de cumplir el Decreto Legislativo 1439",
        "según la Ley N° 30000, Ley que modifica el artículo 5 del Decreto Legislativo N° 1439",
        (
            "Modifícase el artículo 3 de la Ley 28760, Ley que modifica el artículo 7 del D. Leg. 1439"
        ),
    ],
)
def test_what_is_not_a_change_of_that_law(text):
    assert not gaps.clauses(gaps.flat(text), target("DECRETO LEGISLATIVO", "1439"))


@pytest.mark.parametrize(
    "text",
    [
        "Incorpórase el artículo 48-A al Reglamento del Decreto Legislativo N° 728",
        "Incorpórase el artículo 4 al D. Leg. 728, aprobado por el Decreto Supremo N° 001-96-TR",
    ],
)
def test_the_regulation_of_the_statute_is_not_its_single_text(text):
    assert not gaps.clauses(gaps.flat(text), target("DECRETO SUPREMO", "003-97-TR"))


def test_the_provisions_with_compound_ordinal():
    text = gaps.flat(
        "Se incorpora la Décima Cuarta Disposición Complementaria Final al Decreto Legislativo 1439"
    )
    [(_, located_rows)] = gaps.clauses(text, target("DECRETO LEGISLATIVO", "1439"))
    assert located_rows == ["dcf-decimacuarta"]
    assert gaps.Target.unlock_key("DCF-Décimo Cuarta") == "dcf-decimacuarta"


def test_two_laws_in_the_same_clause():
    text = gaps.flat(
        "Modifícanse el artículo 8 de la Ley N° 30000 y el artículo 3 del Decreto Legislativo 1439"
    )
    [(_, located_rows)] = gaps.clauses(text, target("DECRETO LEGISLATIVO", "1439"))
    assert located_rows == ["3"]


def test_the_regulation_is_recognized_by_the_decree_that_approved_it():
    text = gaps.flat(
        "Modifícase el artículo 5 del Reglamento de la Ley N° 29783, aprobado por Decreto "
        "Supremo N° 005-2012-TR"
    )
    [(_, located_rows)] = gaps.clauses(text, target("DECRETO SUPREMO", "005-2012-TR"))
    assert located_rows == ["5"]
    assert not gaps.clauses(text, target("LEY", "29783"))


def test_the_text_gives_the_law_a_name():
    whole = gaps.flat(
        "que el Código de Responsabilidad Penal de Adolescentes, aprobado por Decreto Legislativo "
        "N° 1348, regula... DECRETA: Se modifican los artículos 163 y 164 del Código de "
        "Responsabilidad Penal de Adolescentes en los siguientes términos:"
    )
    o = target("DECRETO LEGISLATIVO", "1348")
    [(_, located_rows)] = gaps.clauses(
        gaps.operative_part(whole), o, gaps.with_their_names(whole, o)
    )
    assert located_rows == ["163", "164"]


def test_the_title_says_whom_it_changes():
    o = target("LEY", "31893")
    statute = "ley que modifica la ley 31893, ley que fomenta la lectura"
    assert gaps.in_the_title(statute, o.pattern, is_decree=False)
    regulation = "modifican el reglamento de la ley 31893"
    assert not gaps.in_the_title(regulation, o.pattern, is_decree=False)


def test_the_recitals_do_not_count():
    text = gaps.flat("CONSIDERANDO: Que se modifica la ley. DECRETA: Artículo 1.- Objeto")
    assert gaps.operative_part(text) == " articulo 1.- objeto"


def test_a_single_text_is_recognized_by_the_original_statute():
    [(_, located_rows)] = gaps.clauses(
        gaps.flat("Modifícase el artículo 24 de la Ley Nº 27444"),
        target("DECRETO SUPREMO", "006-2026-JUS"),
    )
    assert located_rows == ["24"]


def test_the_dates_of_the_notes():
    text = gaps.flat(
        "(*) Artículo modificado por el artículo 2 del Decreto Legislativo N° 1589, publicado en "
        "Edición Extraordinaria el 4 de diciembre de 2023. (*) publicada el 9 de setiembre de 2006"
    )
    assert gaps.note_dates(text) == [date(2023, 12, 4), date(2006, 9, 9)]


def test_status_tells_what_is_on_record_from_what_is_missing():
    o = target(
        "LEY",
        "27972",
        [("1", "texto (*) Modificado por la Ley N° 31000"), ("2", "texto"), ("3", "texto")],
        {"3": [date(2025, 1, 1)]},
    )
    statute = ("LEY", "31000", date(2020, 1, 1))
    assert [o.status(a, *statute) for a in ("1", "2", "3", "4")] == [
        "consta",
        "SIN NOTA",
        "cambio posterior",
        "no está",
    ]


def test_if_the_database_already_has_the_new_wording_it_is_not_a_gap():
    body = gaps.flat(
        "Se modifica el artículo 5: “Artículo 5.- Plazo. El plazo para presentar la solicitud es "
        "de treinta días hábiles contados desde la notificación”. Artículo 2.- Vigencia"
    )
    equal = "plazo. el plazo para presentar la solicitud es de treinta dias habiles contados desde"
    assert gaps.already_says_so(body, "5", equal + " la notificacion") == 1
    assert gaps.already_says_so(body, "5", "el plazo es de diez dias") == 0
    assert gaps.already_says_so(body, "6", equal) is None


def test_an_offprint_brings_several_statutes():
    h = {"tipoDispositivo": "LEY", "numeroDispositivo": "N° 32185, N° 32186 y N° 32187"}
    assert gaps.identities(h, "") == [("LEY", n) for n in ("32185", "32186", "32187")]


def test_a_number_the_portal_does_not_declare_comes_from_the_heading():
    h = {"tipoDispositivo": "LEY", "numeroDispositivo": ""}
    assert gaps.identities(h, "Ley que...\nLEY Nº 32500\nEL PRESIDENTE") == [("LEY", "32500")]
    assert gaps.identities(h, "sin encabezado") == [("LEY", "¿?")]


def test_a_budget_statute_is_read_and_a_transfer_is_not():
    statute = {"tipoDispositivo": "LEY", "sumilla": "Ley que aprueba créditos suplementarios"}
    decree = {
        "tipoDispositivo": "DECRETO SUPREMO",
        "sumilla": "Autorizan Transferencia de Partidas",
    }
    assert gaps.can_amend(statute)
    assert not gaps.can_amend(decree)


DECREE = """DECRETO SUPREMO
Nº 001-2026-XX
DECRETA:
Artículo 1.- Aprobación
Apruébase el Reglamento, que forma parte del presente decreto.
Dado en la Casa de Gobierno, en Lima.
UNA FIRMA
REGLAMENTO DE LA LEY DE EJEMPLO
Artículo 1.- Objeto
El reglamento regula la ley de ejemplo.
"""


def test_trim_removes_the_signatures_only_if_the_regulation_does_not_follow():
    without_annex = DECREE[: DECREE.index("REGLAMENTO DE LA")]
    assert add_amendment.trim(without_annex, None).rstrip().endswith("presente decreto.")
    assert add_amendment.trim(DECREE, None) == DECREE


def test_trim_from_the_annex():
    assert add_amendment.trim(DECREE, "REGLAMENTO DE LA LEY").startswith(
        "REGLAMENTO DE LA LEY DE EJ"
    )
    with pytest.raises(SystemExit):
        add_amendment.trim(DECREE, "ANEXO")


def test_the_provision_is_also_sought_with_the_sibling_prefix():
    o = target(
        "LEY",
        "26859",
        [("DT-Tercera", "texto (*) Disposición incorporada por la Ley N° 31010")],
    )
    statute = ("LEY", "31010", date(2020, 3, 27))
    assert o.status("dct-tercera", *statute) == "consta"
    assert o.status("dcf-tercera", *statute) == "no está"


def test_distribute_does_not_separate_the_changes_of_a_law():
    candidates = [
        {"norma": n, "fecha": f}
        for n, f in [("A", "2020"), ("B", "2021"), ("A", "2019"), ("C", "2022"), ("A", "2021")]
    ]
    one, other = batches.distribute(candidates, 2)
    assert [c["fecha"] for c in one] == ["2019", "2020", "2021"]
    assert {c["norma"] for c in other} == {"B", "C"}


def test_a_line_nobody_published_is_pointed_out():
    official = batches.simple("El plazo para presentar la solicitud es de treinta días hábiles.")
    base = batches.simple("La entidad publica la relación de postulantes en su portal.")
    text = (
        "La entidad publica la relación de postulantes en su portal.\n"
        "El plazo para presentar la solicitud\nes de treinta días hábiles.\n"
        "La autoridad impondrá una multa de mil unidades impositivas tributarias.\n"
        "(*) Artículo modificado por la Ley N° 1."
    )
    assert batches.foreign_lines(text, base, [official]) == [
        "La autoridad impondrá una multa de mil unidades impositivas tributarias."
    ]
