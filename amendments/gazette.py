"""Lee el archivo público de El Peruano."""

import hashlib
import html
import json
import re
import time
from datetime import date
from pathlib import Path

import httpx
import pymupdf

PORTAL = "https://busquedas.elperuano.pe"
CACHE = Path(__file__).resolve().parents[1] / "data" / "gazette"
PAUSE = 1.0
PER_PAGE = 100


def _ask_for(route: str, params: dict | None = None) -> httpx.Response:
    for attempt in range(4):
        try:
            r = httpx.get(
                PORTAL + route,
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


def _expand(raw: str):
    flat = json.loads(raw.split("\n")[0])

    def value(i):
        if i < 0:
            return None
        x = flat[i]
        if isinstance(x, dict):
            return {flat[int(k[1:])]: value(v) for k, v in x.items()}
        if isinstance(x, list):
            return [value(v) for v in x] if all(isinstance(v, int) for v in x) else x
        return x

    return value(0)


def _saved(name: str, bring) -> str:
    archive = CACHE / name
    if not archive.exists():
        archive.parent.mkdir(parents=True, exist_ok=True)
        archive.write_text(bring(), encoding="utf-8")
    return archive.read_text(encoding="utf-8")


def search(
    words: str, edition: str, kind: str = "", since: str = "", until: str = "", pages: int = 8
) -> list[dict]:
    if not words or not edition:
        raise ValueError("el portal necesita palabras y edición")
    located: dict[tuple, dict] = {}
    for n in range(pages):
        params = {
            "query": words,
            "tipoPublicacion": edition,
            "tipoDispositivo": kind,
            "fechaIni": since,
            "fechaFin": until,
            "ci": "all",
            "start": str(n * PER_PAGE),
            "paginatedBy": str(PER_PAGE),
        }
        params = {k: v for k, v in params.items() if v}
        key = hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()[:24]
        raw = _saved(f"busquedas/{key}.json", lambda p=params: _ask_for("/_root.data", p).text)
        page = _expand(raw)["routes/_index"]["data"]["results"]
        before = len(located)
        for h in page["hits"]:
            located.setdefault((h.get("op"), h.get("urlPDF")), h)
        if not page["hasNext"] or len(located) == before:
            break
    return list(located.values())


def _text_of_the_pdf(route: str) -> str:
    with pymupdf.open(stream=_ask_for(route).content, filetype="pdf") as pdf:
        return "\n".join(page.get_text(sort=False) for page in pdf)


def date_value(record_card: dict) -> date:
    f = record_card["fechaPublicacion"]
    return date(int(f[:4]), int(f[4:6]), int(f[6:]))


def number(record_card: dict, text: str) -> str | None:
    m = re.search(
        rf"(?mi)^{re.escape(record_card['tipoDispositivo'])}\s+(?:N\S{{0,2}}\s*)?(\d[\w./-]*)", text
    )
    return m and m[1]


def _page(edition: str, op: str) -> dict:
    raw = _saved(
        f"normas/{edition}_{op}.json", lambda: _ask_for(f"/dispositivo/{edition}/{op}.data").text
    )
    return next(v for k, v in _expand(raw).items() if "dispositivo" in k)["data"]


def record_card(edition: str, op: str) -> dict:
    return _page(edition, op).get("dispositivo") or {}


def pdf(edition: str, op: str) -> str:
    route = record_card(edition, op)["urlPDF"]
    return _saved(f"normas/{edition}_{op}.txt", lambda: _text_of_the_pdf(route))


def text(edition: str, op: str) -> str:
    page = _page(edition, op)
    body = page.get("htmlContent") or ""
    if "En Breve Actualizaremos el presente archivo" in body:
        body = ""
    if not body and (page.get("dispositivo") or {}).get("urlPDF"):
        return pdf(edition, op)
    body = re.sub(r"(?is)<(script|style|head)\b.*?</\1>", " ", body)
    body = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|li|h\d)>", "\n", body)
    body = html.unescape(re.sub(r"<[^>]+>", "", body))
    lines = (re.sub(r"[ \t\xa0\r]+", " ", line).strip() for line in body.split("\n"))
    return "\n".join(line for line in lines if line)
