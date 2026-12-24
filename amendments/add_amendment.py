"""Añade una norma que no está en la colección de PDF de El Peruano."""

import argparse
import json
import re
import sys
from pathlib import Path

import gazette
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from leyes_pe.cli import _best_by_number, _synchronize_article_body
from leyes_pe.config import Config
from leyes_pe.db.models import Law, TextStatus
from leyes_pe.ingestion.article_body import parse_article_body
from leyes_pe.normalization import normalize_law_kind, normalize_law_number

ITEMS = Path(__file__).resolve().parent / "added.json"
CLOSING = re.compile(
    r"(?mi)^(?:dado en (?:la casa|lima|el palacio)|por tanto|comun[ií]quese|"
    r"reg[ií]strese,? (?:y )?(?:comun|publ)|en lima, a los)"
)

HEADER = re.compile(
    r"(?m)^[ \t]*(?:\d+[ \t]*\n[ \t]*)?NORMAS LEGALES[ \t]*\n[ \t]*"
    r"(?:Lunes|Martes|Miércoles|Jueves|Viernes|Sábado|Domingo) \d+ de \w+ de \d{4}[ \t]*\n"
    r"[ \t]*El Peruano[ \t]*(?:\n[ \t]*)?/[ \t]*\n"
)
LOOSE_NUMERAL = re.compile(r"(?m)^(\d{1,2}\.|[a-zñ]\))[ \t]*\n(?=[A-ZÁÉÍÓÚ])")


def clean_offprint(text: str) -> str:
    return LOOSE_NUMERAL.sub(r"\1 ", HEADER.sub("", text))


def trim(text: str, beginning: str | None) -> str:
    if beginning:
        marks = [m.start() for m in re.finditer(rf"(?mi)^{re.escape(beginning)}", text)]
        if not marks:
            raise SystemExit(f"ninguna línea del texto empieza por «{beginning}»")
        text = text[marks[-1] :]
    for m in CLOSING.finditer(text):
        if not parse_article_body(text[m.start() :]):
            return text[: m.start()]
    return text


def add_amendment(session: Session, requested: dict, write: bool) -> bool:
    edition, op = requested["ref"].split("/")
    record_card = gazette.record_card(edition, op)
    kind = normalize_law_kind(requested.get("tipo") or record_card["tipoDispositivo"])
    text = gazette.text(edition, op)
    if edition == "SE":
        text = clean_offprint(text)
    declared = requested.get("numero") or gazette.number(record_card, text)
    if not declared:
        raise SystemExit(
            f"{requested['ref']}: no encuentro el número en el texto. Dalo con --numero"
        )
    number = normalize_law_number(declared)
    parsed_articles = parse_article_body(trim(text, requested.get("inicio")))
    chosen_ones, citations, losers = _best_by_number(parsed_articles)
    print(f"\n{kind} {number} ({record_card['fechaPublicacion']}): {record_card.get('sumilla')}")
    for a in chosen_ones:
        print(f"  {a.number:<18} {len(a.text):>6}  {a.text[:90]!r}")
    if citations:
        print(f"  texto citado de otras normas, se guarda aparte: {[c.number for c in citations]}")
    if not chosen_ones:
        print("  NO SE GUARDA: no se reconoció ningún artículo")
        return False
    if losers:
        repeated = sorted({a.number for _, a in losers})
        print(f"  NO SE GUARDA: números repetidos {repeated}. Usa --inicio para separar el anexo")
        return False

    law = session.scalar(select(Law).where(Law.kind == kind, Law.number == number))
    if law is not None and law.external_document_id is not None:
        print(f"  NO SE GUARDA: ya está, con el PDF consolidado (doc {law.external_document_id})")
        return False
    if law is None:
        law = Law(kind=kind, number=number, summary=record_card.get("sumilla") or "Sin titulo")
        session.add(law)
    law.publication_date = gazette.date_value(record_card)
    law.source_url = f"{gazette.PORTAL}/dispositivo/{edition}/{op}"
    law.text_status = TextStatus.AVAILABLE
    r = _synchronize_article_body(
        law,
        parsed_articles,
        provenance={"mecanismo": "diario_oficial", "fuentes": [requested["ref"]]},
    )
    session.flush()
    print(f"  {r.new} artículos nuevos, {r.updated_ones} ya estaban, {r.removed_ones} retirados")
    if write:
        session.commit()
    return True


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("ref", nargs="?", help="referencia del diario, p. ej. NL/2557001-1")
    ap.add_argument("--inicio", dest="beginning", help="línea donde empieza el texto que interesa")
    ap.add_argument("--tipo", dest="kind", help="si el diario lo declara mal")
    ap.add_argument("--numero", dest="number", help="si el diario lo declara mal")
    ap.add_argument("--todas", dest="all_rows", action="store_true", help="las de added.json")
    ap.add_argument("--escribir", dest="write", action="store_true")
    op = ap.parse_args()
    saved = json.loads(ITEMS.read_text(encoding="utf-8")) if ITEMS.exists() else []
    if op.all_rows == bool(op.ref):
        ap.error("hace falta una referencia o --todas")
    field_names = {
        "ref": op.ref,
        "inicio": op.beginning,
        "tipo": op.kind,
        "numero": op.number,
    }
    requested_rows = saved if op.all_rows else [{k: v for k, v in field_names.items() if v}]
    well = True
    with Session(create_engine(Config().database_url)) as session:
        for requested in requested_rows:
            fact = add_amendment(session, requested, op.write)
            if not fact:
                session.rollback()
            elif op.write and not op.all_rows:
                saved = [g for g in saved if g["ref"] != requested["ref"]] + [requested]
                ITEMS.write_text(
                    json.dumps(saved, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
                )
            well &= fact
        if not op.write:
            session.rollback()
            print("\n(ensayo: no se ha guardado nada; para guardar, --escribir)")
    return int(not well)


if __name__ == "__main__":
    sys.exit(main())
