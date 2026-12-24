"""Compara BM25, vectores e híbrida con las 50 consultas anotadas."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from measure import (
    DEFAULT_K,
    MODES,
    GoldenQuery,
    Measurement,
    _identity_of,
    load_set,
    measure,
    verify_set,
)
from sqlalchemy import func, select

from leyes_pe.cli import _session
from leyes_pe.config import Config
from leyes_pe.db.models import Article, ArticleEmbedding, ArticleStatus, Relation
from leyes_pe.indexing.full_text import search_text
from leyes_pe.retrieval.embeddings import (
    Bgem3Embedder,
    Variant,
    model_key,
    search_vector,
)
from leyes_pe.retrieval.hybrid import DEPTH_PER_PATH, K_RRF, search_hybrid

VARIANT = Variant.ONLY

HOW_MANY_REVIEWED = 10


@dataclass(frozen=True)
class Position:
    rank: int | None

    def __str__(self) -> str:
        return "fuera" if self.rank is None else str(self.rank)


def positions(search, question_set, k: int = DEFAULT_K) -> dict[int, Position]:
    output: dict[int, Position] = {}
    for query in question_set:
        results = search(query.query, k)
        expected_ones = set(query.relevant)
        rank = next(
            (
                i
                for i, (article, _) in enumerate(results[:k], start=1)
                if _identity_of(article) in expected_ones
            ),
            None,
        )
        output[query.id] = Position(rank)
    return output


def balance_out(
    name: str, measurement: Measurement, pos: dict[int, Position], question_set
) -> None:
    for mode in MODES:
        from_the_mode = [c.id for c in question_set if c.mode == mode]
        hits = sum(1 for i in from_the_mode if pos[i].rank is not None)
        expected = measurement.by_mode[mode].hits
        if hits != expected:
            raise SystemExit(
                f"ERROR DEL INSTRUMENTO ({name}, {mode}): "
                f"measure() cuenta {expected} aciertos y las posiciones dan {hits}"
            )


def table(measurements: dict[str, Measurement]) -> str:
    names = list(measurements)
    lines = [
        "  "
        + f"{'modo':<18} {'n':>4}"
        + "".join(f"{n:>10}" for n in names)
        + "".join(f"{'MRR ' + n:>12}" for n in names),
        "  "
        + f"{'-' * 18} {'-' * 4}"
        + "".join(f" {'-' * 9}" for _ in names)
        + "".join(f" {'-' * 11}" for _ in names),
    ]
    for mode in MODES:
        buckets = [measurements[n].by_mode[mode] for n in names]
        lines.append(
            f"  {mode:<18} {buckets[0].queries:>4}"
            + "".join(f"{c.recall:>10.3f}" for c in buckets)
            + "".join(f"{c.mrr:>12.3f}" for c in buckets)
        )
    totals = [measurements[n].total for n in names]
    lines.append(
        "  "
        + f"{'-' * 18} {'-' * 4}"
        + "".join(f" {'-' * 9}" for _ in names)
        + "".join(f" {'-' * 11}" for _ in names)
    )
    lines.append(
        f"  {'GLOBAL':<18} {totals[0].queries:>4}"
        + "".join(f"{t.recall:>10.3f}" for t in totals)
        + "".join(f"{t.mrr:>12.3f}" for t in totals)
    )
    return "\n".join(lines)


def _list_all(
    title: str,
    ids: list[int],
    question_set: list[GoldenQuery],
    before,
    after,
    labels: tuple[str, str],
) -> None:
    by_id = {c.id: c for c in question_set}
    print()
    print(f"--- {title}: {len(ids)} ---")
    if not ids:
        print("  (ninguna)")
        return
    for identifier in ids[:HOW_MANY_REVIEWED]:
        query = by_id[identifier]
        print(f"  [{identifier:>2}] ({query.mode}) {query.query}")
        print(
            f"       {labels[0]} -> {before[identifier]}   "
            f"{labels[1]} -> {after[identifier]}"
            f"   esperaba: {' | '.join(str(i) for i in query.relevant)}"
        )
    if len(ids) > HOW_MANY_REVIEWED:
        print(f"  ... y {len(ids) - HOW_MANY_REVIEWED} mas")


def compare(name_a: str, name_b: str, question_set, position) -> None:
    before, after = position[name_a], position[name_b]
    labels = (name_a, name_b)
    wins, loses, goes_up, dropped = [], [], [], []
    for query in question_set:
        a, b = before[query.id].rank, after[query.id].rank
        if a is None and b is not None:
            wins.append(query.id)
        elif a is not None and b is None:
            loses.append(query.id)
        elif a is not None and b is not None and b < a:
            goes_up.append(query.id)
        elif a is not None and b is not None and b > a:
            dropped.append(query.id)

    print()
    print("=" * 96)
    print(f"{name_a}  ->  {name_b}")
    print("=" * 96)
    change_them = sorted(wins + loses + goes_up + dropped)
    print(f"Consultas que cambian de posicion: {len(change_them)} de {len(question_set)}")
    by_id = {c.id: c for c in question_set}
    for identifier in change_them:
        print(
            f"  [{identifier:>2}] {by_id[identifier].mode:<17} "
            f"{name_a} {before[identifier]!s:>5} -> "
            f"{name_b} {after[identifier]!s:>5}"
        )
    _list_all(f"{name_b} GANA ({name_a} fallaba)", wins, question_set, before, after, labels)
    _list_all(f"{name_b} PIERDE ({name_a} acertaba)", loses, question_set, before, after, labels)
    _list_all("SIGUE ACERTANDO PERO MAS ABAJO", dropped, question_set, before, after, labels)
    _list_all("SIGUE ACERTANDO Y MAS ARRIBA", goes_up, question_set, before, after, labels)


def main() -> int:
    question_set = load_set()
    embedder = Bgem3Embedder(Config())
    model = model_key(embedder, VARIANT)

    print(f"Consultas cargadas: {len(question_set)}")
    for mode in MODES:
        print(f"  {mode:<18} {sum(1 for c in question_set if c.mode == mode):>3}")
    print()

    with _session() as session:
        articles = session.scalar(select(func.count()).select_from(Article)) or 0
        laws = session.scalar(select(func.count(func.distinct(Article.law_id)))) or 0
        relations = session.scalar(select(func.count()).select_from(Relation)) or 0
        repealed = (
            session.scalar(
                select(func.count())
                .select_from(Article)
                .where(Article.status == ArticleStatus.REPEALED)
            )
            or 0
        )
        covered = (
            session.scalar(
                select(func.count())
                .select_from(ArticleEmbedding)
                .where(ArticleEmbedding.model == model)
            )
            or 0
        )
        print(
            f"Corpus: {articles} articulos / {laws} normas con texto / "
            f"{relations} relaciones / {repealed} derogados"
        )
        print(f"Cobertura de embeddings {model}: {covered} de {articles}")
        if covered != articles:
            print(
                f"  AVISO: faltan {articles - covered}. Las consultas que necesiten un "
                "articulo sin vector fallarian por la cobertura, no por el metodo."
            )
        print(
            f"K_RRF = {K_RRF}   profundidad por via = {DEPTH_PER_PATH}   variante = {VARIANT.value}"
        )
        print()

        absent = verify_set(session, question_set)
        if absent:
            print("CONTROL DE VALIDEZ FALLADO: hay identidades que no existen en la base.")
            for line in absent:
                print(f"  {line}")
            return 1
        print("Control de validez: las identidades anotadas existen en la base.")
        print()

        def bm25(query: str, limit: int):
            return search_text(session, query, limit=limit)

        def vector_based(query: str, limit: int):
            return search_vector(session, embedder, query, VARIANT, limit=limit)

        def hybrid(query: str, limit: int):
            return search_hybrid(session, embedder, query, limit=limit, variant=VARIANT)

        searchers = {"BM25": bm25, "vector": vector_based, "hibrido": hybrid}
        measurements: dict[str, Measurement] = {}
        position: dict[str, dict[int, Position]] = {}
        for name, searcher in searchers.items():
            print(f"Midiendo {name}...")
            measurements[name] = measure(searcher, question_set, k=DEFAULT_K)
            position[name] = positions(searcher, question_set)
            balance_out(name, measurements[name], position[name], question_set)
            evaluated = measurements[name].total.queries
            if evaluated != len(question_set):
                print(f"ERROR DEL INSTRUMENTO: cargadas {len(question_set)}, evaluadas {evaluated}")
                return 1

    print()
    print("=" * 96)
    print("RECALL@10 Y MRR POR MODO. El agregado va debajo y nunca solo.")
    print("=" * 96)
    print()
    print(table(measurements))

    print()
    print("=" * 96)
    print("LA REVISION A MANO: que consultas cambian de resultado y en que direccion")
    print("=" * 96)
    compare("BM25", "hibrido", question_set, position)
    compare("vector", "hibrido", question_set, position)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
