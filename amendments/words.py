"""Rehace la lista con la que el lector une palabras partidas entre líneas."""

from collections import defaultdict
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy import text as sql_text

from leyes_pe.config import Config
from leyes_pe.ingestion.article_body import PATTERN_SPLIT_WORD, PATTERN_WORD

OUTPUT = Path(__file__).resolve().parents[1] / "src" / "leyes_pe" / "ingestion" / "words.txt"
MINIMUM_LENGTH = 5
BY_HAND = [
    "asbestos",
    "beneficiando",
    "bramantes",
    "caracterizados",
    "compararán",
    "confeccionados",
    "determinaran",
    "devengando",
    "galvanoplastía",
    "herméticos",
    "incrementándose",
    "inmovilizarlo",
    "inspeccionados",
    "interpretativas",
    "interpreten",
    "metalocerámicas",
    "odontologicos",
    "odontológico",
    "preciosas",
    "prescribió",
    "prestándole",
    "prosiguiéndose",
    "psicotrópico",
    "pulimento",
    "recuperabilidad",
    "recálculo",
    "rehabilitador",
    "sucedaneos",
    "terremoto",
    "trencillas",
    "videovigilancia",
    "alfa-metil",
    "coches-cama",
    "contencioso-tributario",
    "contenciosos-administrativos",
    "e-book",
    "económico-comerciales",
    "económico-financieros",
    "económico-productivos",
    "económico-tributarias",
    "inter-administrativos",
    "lógico-deductivo",
    "marítimo-cascos",
    "médico-sanitaria",
    "obrero-patronal",
    "pre-procesar",
    "pre-reglamento",
    "socio-ambiental",
    "socio-ambientales",
    "socio-profesionales",
    "sub-edición",
    "sub-utilizaciones",
    "tecnológico-ambientales",
    "tuitivo-preventivas",
    "técnico-económica",
    "técnico-especializadas",
    "técnico-político",
    "técnico-productivo",
    "técnico-profesional",
]
QUERY = sql_text(
    "select n.id_documento_externo, a.texto from articulo a join norma n on n.id = a.norma_id"
)


def main() -> None:
    documents = defaultdict(set)
    with create_engine(Config().database_url).connect() as connection:
        for document, text in connection.execute(QUERY):
            for word in PATTERN_WORD.findall(PATTERN_SPLIT_WORD.sub(" ", text)):
                documents[word.lower()].add(document)
    repeated = {p for p, where in documents.items() if len(where) > 1 and len(p) >= MINIMUM_LENGTH}
    words = sorted(repeated.union(BY_HAND))
    OUTPUT.write_text("\n".join(words) + "\n", encoding="utf-8", newline="\n")
    print(f"{len(words)} palabras en {OUTPUT}")


if __name__ == "__main__":
    main()
