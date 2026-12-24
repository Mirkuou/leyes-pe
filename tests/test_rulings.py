import json
import sys
from collections import Counter
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import func, select

from leyes_pe.db.models import Article, ArticleRuling, Law, RulingEffect, TcRuling

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "amendments"))

import rulings


@pytest.mark.parametrize(
    ("defendant", "direction", "national", "matters"),
    [
        ("Congreso de la República, Ley 32330", "Fundada en parte", True, True),
        ("Congreso de la República, Ley 32330", "Infundada/Improcedente", True, False),
        ("Municipalidad de Lima, Ordenanza 1", "Fundada", False, False),
        ("Gobierno Regional de Puno y Ley 27867", "Fundada", True, True),
        (None, None, True, True),
    ],
)
def test_the_ones_from_national_laws_are_looked_at(defendant, direction, national, matters):
    record_card = {"demandado": defendant, "sentido": direction}

    assert rulings.is_national(record_card) is national
    assert rulings.matters(record_card) is matters


def test_the_ruling_starts_where_it_resolves_and_ends_before_the_votes():
    text = (
        "ÍNDICE\nFALLO 80\nFUNDAMENTOS\nLa demanda dice que es inconstitucional.\n"
        "HA RESUELTO\n1. Declarar FUNDADA en parte la demanda.\nPublíquese y notifíquese.\n"
        "VOTO SINGULAR\nDebió ser infundada."
    )

    failure = rulings.failure(text)

    assert failure.startswith("HA RESUELTO")
    assert "FUNDADA en parte" in failure
    assert "VOTO" not in failure


def test_left_to_register_skips_the_previous_the_local_and_the_registered():
    def record_card(case_file, published, defendant="Congreso, Ley 1"):
        return {"expediente": case_file, "publicada": published, "demandado": defendant}

    items = [
        record_card("00001-2026-AI", "2026-01-01"),
        record_card("00002-2026-AI", "2026-06-01"),
        record_card("00003-2026-AI", "2026-06-01", "Municipalidad de Lima"),
        record_card("00008-2025-AI", "2026-06-01"),
        record_card("00004-2026-AI", "2026-07-01"),
    ]
    registered = [{"expediente": "00014-2025-PI/TC", "acumulados": ["00008-2025-PI/TC"]}]

    pending = rulings.left_to_register(items, registered, "2026-06-01")

    assert [f["expediente"] for f in pending] == ["00002-2026-AI", "00004-2026-AI"]


def _ruling(article="20", effect="anulado_en_parte"):
    return {
        "expediente": "00014-2025-PI/TC",
        "acumulados": ["00008-2025-PI/TC"],
        "numero": "2/2026",
        "fecha": "2026-01-23",
        "url": "https://tc.example/1.pdf",
        "efectos": [
            {
                "tipo": "DECRETO LEGISLATIVO",
                "norma": "635",
                "articulo": article,
                "efecto": effect,
                "detalle": "Anuló la excepción.",
            }
        ],
    }


@pytest.fixture
def criminal(session):
    law = Law(kind="DECRETO LEGISLATIVO", number="635", summary="CÓDIGO PENAL")
    law.articles.append(Article(number="20", text="Está exento de responsabilidad penal:"))
    session.add(law)
    session.flush()
    return law


def test_loading_rebuilds_the_tables_instead_of_adding(session, criminal):
    rulings.load(session, [_ruling()])

    assert rulings.load(session, [_ruling(effect="interpretado")]) == 1

    assert session.scalar(select(func.count()).select_from(TcRuling)) == 1
    effect = session.scalars(select(ArticleRuling)).one()
    assert effect.effect is RulingEffect.INTERPRETED
    assert effect.article is criminal.articles[0]
    assert effect.ruling.date_value == date(2026, 1, 23)
    assert effect.ruling.running_totals == ["00008-2025-PI/TC"]


def test_loading_stops_if_the_database_lacks_the_article(session, criminal):
    with pytest.raises(LookupError, match="00014-2025-PI/TC.*635, 999"):
        rulings.load(session, [_ruling(article="999")])


def test_deleting_the_law_takes_its_effects_and_leaves_the_ruling(session, criminal):
    rulings.load(session, [_ruling()])

    session.delete(criminal)
    session.flush()

    assert session.scalar(select(func.count()).select_from(ArticleRuling)) == 0
    assert session.scalar(select(func.count()).select_from(TcRuling)) == 1


def test_the_stored_relation_is_well_written():
    relation = json.loads(rulings.LOADING.read_text(encoding="utf-8"))

    assert relation == sorted(relation, key=lambda s: s["fecha"], reverse=True)
    case_files = Counter(e for s in relation for e in (s["expediente"], *s["acumulados"]))
    assert max(case_files.values()) == 1
    for s in relation:
        date.fromisoformat(s["fecha"])
        assert s["url"].startswith("https://")
        assert s["efectos"]
        keys = [(e["tipo"], e["norma"], e["articulo"]) for e in s["efectos"]]
        assert len(keys) == len(set(keys))
        for e in s["efectos"]:
            RulingEffect(e["efecto"])
            assert e["detalle"].endswith(".")
