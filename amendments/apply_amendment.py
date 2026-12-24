"""Aplica a mano los cambios que el PDF consolidado todavía no recoge."""

import hashlib
import json
import sys
from pathlib import Path

from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session

from leyes_pe.config import Config
from leyes_pe.db.models import Article, Law

HERE = Path(__file__).resolve().parent


def fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def apply_amendment(session: Session, amendments: list[dict]) -> list[tuple[str, dict]]:
    results = []
    for e in amendments:
        law = session.scalar(select(Law).where(Law.kind == e["tipo"], Law.number == e["norma"]))
        if law is None:
            results.append(("sin norma", e))
            continue
        from_the_law = select(Article).where(Article.law_id == law.id)
        current = session.scalar(from_the_law.where(Article.number == e["articulo"]))
        seal = {
            "documento": law.external_document_id,
            "mecanismo": "enmienda_a_mano",
            "fuentes": e["fuentes"],
        }
        if current is not None and current.text == e["texto"]:
            result = "ya estaba"
        elif current is not None and fingerprint(current.text) == e["antes"]:
            current.text, current.provenance = e["texto"], seal
            result = "cambiado"
        elif current is None and e["antes"] is None:
            previous_one = session.scalar(from_the_law.where(Article.number == e["despues_de"]))
            if previous_one is None:
                results.append(("sin sitio", e))
                continue
            session.execute(
                update(Article)
                .where(Article.law_id == law.id, Article.order > previous_one.order)
                .values(order=Article.order + 1)
            )
            session.add(
                Article(
                    law_id=law.id,
                    number=e["articulo"],
                    text=e["texto"],
                    hierarchy=previous_one.hierarchy,
                    order=previous_one.order + 1,
                    provenance=seal,
                )
            )
            session.flush()
            result = "añadido"
        else:
            result = "REVISAR: el texto de la base no es el que se revisó"
        results.append((result, e))
    return results


def main() -> int:
    amendments = json.loads((HERE / "amendments.json").read_text(encoding="utf-8"))
    with Session(create_engine(Config().database_url)) as session:
        results = apply_amendment(session, amendments)
        if "--escribir" in sys.argv[1:]:
            session.commit()
        else:
            session.rollback()
            print("(ensayo: no se ha guardado nada; para guardar, --escribir)")
    for result, e in results:
        print(f"{e['tipo']} {e['norma']}, {e['articulo']}: {result}")
    return int(any(r not in ("ya estaba", "cambiado", "añadido") for r, _ in results))


if __name__ == "__main__":
    sys.exit(main())
