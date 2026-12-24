"""Sentencias del Tribunal Constitucional que anulan o interpretan artículos.

python amendments/rulings.py revisar AAAA-MM-DD
python amendments/rulings.py listar
python amendments/rulings.py bajar
python amendments/rulings.py publicada 00018-2025-PI/TC 2026-07-21
python amendments/rulings.py cargar
"""

import html
import json
import re
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import gazette
import httpx
import pymupdf
from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session

from leyes_pe.config import Config
from leyes_pe.db.models import (
    Article,
    ArticleRuling,
    Law,
    RulingEffect,
    TcRuling,
)

SEARCHER = "https://jurisbackend.sedetc.gob.pe/api/visitor/sentencia/busqueda/avanzada"
CACHE = Path(__file__).resolve().parents[1] / "data" / "tc"
ITEMS = CACHE / "rulings.json"
LOADING = Path(__file__).resolve().parent / "rulings.json"
PAUSE = 1.0
RULING = 4
LOCAL = re.compile(r"(?i)municipal|ordenanza|gobierno regional|alcald|concejo|regi[oó]n|regional")
NATIONAL = re.compile(r"(?i)\bley\b|congreso|legislativo|urgencia|ejecutivo|ministr")
WITHOUT_EFFECT = re.compile(r"(?i)^\s*(?:infundad[oa]s?|improcedentes?|[\s/,y]|en parte)+\s*$")


def _ask_for(url: str, params: dict | None = None) -> httpx.Response:
    for attempt in range(4):
        try:
            r = httpx.get(
                url,
                params=params,
                headers={"User-Agent": "Mozilla/5.0 (compatible; lector/1.0)"},
                timeout=90,
                follow_redirects=True,
            )
            if r.status_code == 429 or r.status_code >= 500:
                raise httpx.ConnectError(f"el portal respondió {r.status_code}")
            r.raise_for_status()
            time.sleep(PAUSE)
            return r
        except httpx.TransportError:
            if attempt == 3:
                raise
            time.sleep(10 * (attempt + 1))
    raise AssertionError("inalcanzable")


def list_all() -> list[dict]:
    record_cards, page, pages = {}, 1, 1
    while page <= pages:
        d = _ask_for(
            SEARCHER,
            {"page": page, "tipo_expediente": "PI|AI", "id_sentencia_tipo": RULING},
        ).json()
        pages = d["pagination"]["num_pages"]
        for x in d["data"]:
            s = x["_source"]
            record_cards[s["id"]] = {
                "id": s["id"],
                "expediente": s["numero_expediente"],
                "numero": s.get("numero_sentencia"),
                "publicada": s.get("fecha_publicacion"),
                "fecha": s.get("fecha_sentencia"),
                "sentido": (s.get("sentido") or {}).get("nombre"),
                "demandado": s.get("nombre_demandado"),
                "url": s.get("url_archivo"),
            }
        print(f"\rpágina {page}/{pages}", end="", file=sys.stderr)
        page += 1
    print(file=sys.stderr)
    items = sorted(record_cards.values(), key=lambda s: (s["publicada"] or "", s["id"]))
    CACHE.mkdir(parents=True, exist_ok=True)
    ITEMS.write_text(json.dumps(items, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return items


def saved() -> list[dict]:
    return json.loads(ITEMS.read_text(encoding="utf-8"))


def _read(data: bytes) -> str:
    if data[:4] == b"%PDF":
        with pymupdf.open(stream=data, filetype="pdf") as pdf:
            return "\n".join(p.get_text(sort=True) for p in pdf)
    for question_set in ("utf-8", "cp1252"):
        try:
            return html.unescape(re.sub(r"<[^>]+>", " ", data.decode(question_set)))
        except UnicodeDecodeError:
            continue
    return ""


def text(record_card: dict) -> str:
    archive = CACHE / f"{record_card['id']}.txt"
    if not archive.exists() or len(archive.read_text(encoding="utf-8").strip()) < 500:
        t = _read(_ask_for(record_card["url"]).content)
        if len(t.strip()) < 500:
            try:
                t = _read(_ask_for(re.sub(r"(?i)\.pdf$", ".html", record_card["url"])).content)
            except httpx.HTTPStatusError:
                pass
        archive.write_text(t, encoding="utf-8")
    return archive.read_text(encoding="utf-8")


def is_national(record_card: dict) -> bool:
    defendant = record_card["demandado"] or ""
    return not LOCAL.search(defendant) or bool(NATIONAL.search(defendant))


def matters(record_card: dict) -> bool:
    return is_national(record_card) and not WITHOUT_EFFECT.match(record_card["sentido"] or "¿?")


def failure(t: str) -> str:
    for mark in (r"HA\s+RESUEL\s?TO", r"\bFALL[AO]\b", r"RESUELVE", r"(?i)\bha resuelto\b"):
        for m in re.finditer(mark, t):
            if re.search(r"(?i)\b(?:in)?fundad|inconstitucional|improcedente", t[m.end() :][:500]):
                cut = re.split(
                    r"(?i)publ[ií]quese|\n\s*S\s*\.?\s*S\s*\.", t[m.start() :], maxsplit=1
                )
                if len(cut[0]) < 20_000:
                    return re.sub(r"[ \t]+", " ", cut[0])
    return ""


def publication(case_file: str, since: str, days: int = 120) -> list[tuple[str, int]]:
    until = (date.fromisoformat(since) + timedelta(days=days)).strftime("%Y%m%d")
    gazette_days = []
    for x in gazette.search(case_file, "PC", since=since.replace("-", ""), until=until, pages=1):
        archive = CACHE / f"PC{x['fechaPublicacion']}.txt"
        if not archive.exists():
            archive.write_text(
                _read(_ask_for(gazette.PORTAL + x["urlPDF"]).content), encoding="utf-8"
            )
        together = re.sub(r"\s+", "", archive.read_text(encoding="utf-8"))
        gazette_days.append((x["fechaPublicacion"], together.count(case_file[:10])))
    return sorted(gazette_days)


def drop_to() -> None:
    requested_rows = [f for f in reversed(saved()) if is_national(f) and f["url"]]
    for i, f in enumerate(requested_rows, 1):
        print(f"\r{i}/{len(requested_rows)}", end="", file=sys.stderr)
        try:
            if len(text(f)) < 500:
                print(f"\nsin texto: {f['expediente']} {f['url']}")
        except httpx.HTTPError as e:
            print(f"\nno se pudo: {f['expediente']} {f['url']} {e!r}"[:200])


def left_to_register(items: list[dict], registered: list[dict], since: str) -> list[dict]:
    already = {e[:10] for s in registered for e in (s["expediente"], *s["acumulados"])}
    return [
        f
        for f in items
        if is_national(f)
        and (f["publicada"] or "9") >= since
        and f["expediente"][:10] not in already
    ]


def review(since: str) -> None:
    registered = json.loads(LOADING.read_text(encoding="utf-8"))
    for f in left_to_register(list_all(), registered, since):
        print(f"\n## {f['expediente']} · {f['publicada']} · {f['sentido']} · {f['demandado']}")
        print(f["url"])
        print(re.sub(r"\s+", " ", failure(text(f)))[:4000] or "(sin fallo legible: ábrela)")


def load(session: Session, rulings: list[dict]) -> int:
    session.execute(delete(TcRuling))
    session.expire_all()
    effects = 0
    for s in rulings:
        ruling = TcRuling(
            case_file=s["expediente"],
            running_totals=s["acumulados"],
            number=s["numero"],
            date_value=date.fromisoformat(s["fecha"]),
            url=s["url"],
        )
        session.add(ruling)
        for e in s["efectos"]:
            article = session.scalar(
                select(Article)
                .join(Law)
                .where(
                    Law.kind == e["tipo"],
                    Law.number == e["norma"],
                    Article.number == e["articulo"],
                )
            )
            if article is None:
                raise LookupError(
                    f"{s['expediente']}: la base no tiene {e['tipo']} {e['norma']}, {e['articulo']}"
                )
            ruling.effects.append(
                ArticleRuling(
                    article=article, effect=RulingEffect(e["efecto"]), detail=e["detalle"]
                )
            )
            effects += 1
    session.flush()
    return effects


if __name__ == "__main__":
    if sys.argv[1:2] == ["revisar"] and len(sys.argv) == 3:
        review(sys.argv[2])
    elif sys.argv[1:] == ["listar"]:
        print(len(list_all()), "sentencias")
    elif sys.argv[1:] == ["bajar"]:
        drop_to()
    elif sys.argv[1:2] == ["publicada"] and len(sys.argv) == 4:
        for day, times in publication(*sys.argv[2:]):
            print(day, times)
    elif sys.argv[1:] == ["cargar"]:
        with Session(create_engine(Config().database_url)) as session:
            relation = json.loads(LOADING.read_text(encoding="utf-8"))
            print(len(relation), "sentencias,", load(session, relation), "artículos")
            session.commit()
    else:
        sys.exit(__doc__)
