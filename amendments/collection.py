"""Compara la colección de normas de El Peruano con la base."""

import sys

import httpx
from sqlalchemy import create_engine, text

from leyes_pe.config import Config

URL = "https://diariooficial.elperuano.pe/Normas/consultarNormasActualizadas"
THEY_ARE_NOT_LAWS = {120046}
MINIMUM = 150


def main() -> int:
    answer = httpx.get(
        URL,
        params={"Titulo": "", "NroNorma": "", "PalabrasClave": "", "IdMateria": "0"},
        headers={"User-Agent": "Mozilla/5.0 (compatible; lector/1.0)"},
        timeout=180,
    )
    answer.raise_for_status()
    record_cards = {f["IdNorma"]: f for f in answer.json() if f["IdNorma"] not in THEY_ARE_NOT_LAWS}
    if len(record_cards) < MINIMUM:
        print(
            f"El portal devolvió solo {len(record_cards)} documentos: respuesta a medias, no sigas."
        )
        return 1
    with create_engine(Config().database_url).connect() as c:
        base = set(
            c.scalars(
                text(
                    "select distinct id_documento_externo from norma "
                    "where id_documento_externo is not null"
                )
            )
        )
    new = sorted(set(record_cards) - base)
    print(f"{len(record_cards)} documentos en la colección, {len(base)} en la base.")
    for i in new:
        print(
            f"  NUEVO {i}: {record_cards[i]['Titulo']} ({record_cards[i]['NroNorma'] or 'sin número'})"
        )
    for i in sorted(base - set(record_cards)):
        print(f"  ya no está en la colección: {i}")
    if new:
        print(f"\nPara cargar los nuevos:\n  leyes ingerir --ids {','.join(map(str, new))}")
    print(
        "\nPara volver a pedirlos todos:\n  leyes ingerir --reingerir --forzar-descarga --ids "
        + ",".join(map(str, sorted(record_cards)))
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
