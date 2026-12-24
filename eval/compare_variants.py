"""Compara dos formas de armar el texto que se embebe."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from measure import DEFAULT_K, MODES, load_set, measure, verify_set
from sqlalchemy import func, select

from leyes_pe.cli import _session
from leyes_pe.config import Config
from leyes_pe.db.models import Article, ArticleEmbedding
from leyes_pe.retrieval.embeddings import (
    Bgem3Embedder,
    Variant,
    model_key,
    search_vector,
)


def main() -> int:
    question_set = load_set()
    config = Config()
    embedder = Bgem3Embedder(config)

    print(f"Consultas del juego dorado: {len(question_set)}")
    distribution = {m: sum(1 for c in question_set if c.mode == m) for m in MODES}
    print(f"Reparto por modo: {distribution}")
    print()

    with _session() as session:
        total = session.scalar(select(func.count()).select_from(Article)) or 0

        absent = verify_set(session, question_set)
        if absent:
            print("CONTROL DE VALIDEZ FALLADO:")
            for line in absent:
                print(f"  {line}")
            return 1
        print(f"Control de validez: las identidades anotadas existen. Corpus: {total} articulos")
        print()

        measurements = {}
        for variant in Variant:
            key = model_key(embedder, variant)
            covered = (
                session.scalar(
                    select(func.count())
                    .select_from(ArticleEmbedding)
                    .where(ArticleEmbedding.model == key)
                )
                or 0
            )
            print(f"variante {variant.value:<5} ({key}): {covered} de {total} articulos")
            if covered != total:
                print(f"  AVISO: cobertura incompleta, faltan {total - covered}")
            measurements[variant] = covered
        print()

        results = {}
        for variant in Variant:

            def search(query: str, limit: int, _v=variant):
                return search_vector(session, embedder, query, _v, limit=limit)

            print(f"Midiendo variante {variant.value}...")
            results[variant] = measure(search, question_set, k=DEFAULT_K)

    print()
    print("=" * 78)
    print("VIA VECTORIAL SOLA: variante (a) 'solo' contra variante (b) 'ctx'")
    print("=" * 78)
    for variant, measurement in results.items():
        print()
        print(f"--- variante {variant.value} " + "-" * 50)
        print(measurement.report().split("Consultas falladas")[0].rstrip())

    print()
    print("=" * 78)
    print("LA COMPARACION, POR MODO (el agregado nunca va solo)")
    print("=" * 78)
    print(f"  {'modo':<18} {'n':>4} {'recall a':>9} {'recall b':>9} {'MRR a':>7} {'MRR b':>7}")
    print(f"  {'-' * 18} {'-' * 4} {'-' * 9} {'-' * 9} {'-' * 7} {'-' * 7}")
    a, b = results[Variant.ONLY], results[Variant.WITH_HEADING_LINE]
    for mode in MODES:
        pa, pb = a.by_mode.get(mode), b.by_mode.get(mode)
        if pa is None or pb is None:
            continue
        print(
            f"  {mode:<18} {pa.queries:>4} {pa.recall:>9.3f} {pb.recall:>9.3f} "
            f"{pa.mrr:>7.3f} {pb.mrr:>7.3f}"
        )
    print(f"  {'-' * 18} {'-' * 4} {'-' * 9} {'-' * 9} {'-' * 7} {'-' * 7}")
    print(
        f"  {'GLOBAL':<18} {a.total.queries:>4} {a.total.recall:>9.3f} "
        f"{b.total.recall:>9.3f} {a.total.mrr:>7.3f} {b.total.mrr:>7.3f}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
