"""Crea y guarda los vectores de los artículos."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol, runtime_checkable

from sqlalchemy import and_, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, selectinload

from leyes_pe.config import Config
from leyes_pe.db.models import (
    VECTOR_DIMENSIONS,
    Article,
    ArticleEmbedding,
    ArticleStatus,
    Law,
)
from leyes_pe.indexing.cited_laws import _ALIAS_CATALOG
from leyes_pe.indexing.full_text import NAME_KEYS
from leyes_pe.normalization import normalize_law_kind, normalize_law_number


@runtime_checkable
class Embedder(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def dimensions(self) -> int: ...

    def embed(self, texts: list[str]) -> list[list[float]]: ...


def _law_names_by_identity() -> dict[tuple[str, str], str]:
    names: dict[tuple[str, str], str] = {}
    for name, kind, number, _ in sorted(_ALIAS_CATALOG, key=lambda e: len(e[0]), reverse=True):
        identity = (normalize_law_kind(kind), normalize_law_number(number))
        names.setdefault(identity, name)
    return names


LAW_NAMES = _law_names_by_identity()

MINIMUM_SUMMARY_LENGTH = 25


def law_name(law: Law) -> str:
    alias = LAW_NAMES.get((law.kind, law.number))
    if alias is not None:
        return alias

    summary = (law.summary or "").strip()
    if len(summary) >= MINIMUM_SUMMARY_LENGTH and not summary.upper().startswith("ACTUALIZADA"):
        return summary

    return f"{law.kind} {law.number}"


class Variant(StrEnum):
    ONLY = "solo"
    WITH_HEADING_LINE = "ctx"


CHAIN_SEPARATOR = " · "


def figure_names(article: Article) -> list[str]:
    hierarchy = article.hierarchy or {}
    names = (hierarchy.get(key) for key in NAME_KEYS)
    return [name for name in names if name is not None]


def text_to_embed(article: Article, variant: Variant) -> str:
    lines: list[str] = []
    if variant is Variant.WITH_HEADING_LINE:
        lines.append(f"{law_name(article.law)}, artículo {article.number}.")

    names = figure_names(article)
    if names:
        lines.append(CHAIN_SEPARATOR.join(names))
    if article.caption is not None:
        lines.append(article.caption)

    lines.append(article.text)
    return "\n".join(lines)


def model_key(embedder: Embedder, variant: Variant) -> str:
    return f"{embedder.name}/{variant.value}"


def key_variant(model: str) -> Variant | None:
    _, separator, suffix = model.rpartition("/")
    if not separator:
        return None
    try:
        return Variant(suffix)
    except ValueError:
        return None


def embedded_fingerprint(article: Article, variant: Variant) -> str:
    return hashlib.sha256(text_to_embed(article, variant).encode("utf-8")).hexdigest()


class Bgem3Embedder:
    def __init__(self, config: Config | None = None) -> None:
        self._config = config or Config()
        self._model = None

    @property
    def name(self) -> str:
        return f"bge-m3@{self._config.embeddings_revision[:8]}"

    @property
    def dimensions(self) -> int:
        return VECTOR_DIMENSIONS

    def _load(self):
        if self._model is None:
            import torch
            from sentence_transformers import SentenceTransformer

            if self._config.embeddings_threads:
                torch.set_num_threads(self._config.embeddings_threads)
            self._model = SentenceTransformer(
                self._config.embeddings_model,
                revision=self._config.embeddings_revision,
            )
            self._model.max_seq_length = self._config.embeddings_max_tokens
        return self._model

    def embed(self, texts: list[str]) -> list[list[float]]:
        model = self._load()
        vectors = model.encode(
            texts,
            batch_size=self._config.embeddings_batch,
            normalize_embeddings=True,
            show_progress_bar=False,
        )
        output = [[float(x) for x in v] for v in vectors]
        # Si faltara un vector, los demás irían al artículo equivocado.
        if len(output) != len(texts):
            raise RuntimeError(
                f"el modelo devolvió {len(output)} vectores para {len(texts)} textos"
            )
        return output


@dataclass(frozen=True)
class EmbeddingFailure:
    article_id: int
    reason: str


@dataclass
class Coverage:
    model: str
    total_articles: int
    up_to_date: int = 0
    embedded_now: int = 0
    recomputed: int = 0
    failures: list[EmbeddingFailure] = field(default_factory=list)

    @property
    def with_vector(self) -> int:
        return self.up_to_date + self.embedded_now + self.recomputed

    def report(self) -> str:
        lines = [
            f"Modelo: {self.model}",
            f"Cobertura: {self.with_vector} de {self.total_articles} artículos",
            f"  ya al día:      {self.up_to_date:>7}",
            f"  embebidos ahora:{self.embedded_now:>7}",
            f"  recalculados:   {self.recomputed:>7}   (su texto había cambiado)",
        ]
        pending = self.total_articles - self.with_vector - len(self.failures)
        lines.append(f"  fallidos:       {len(self.failures):>7}")
        lines.append(f"  sin procesar:   {pending:>7}")
        if self.failures:
            lines.append("")
            lines.append("Artículos que FALLARON (no es lo mismo que sin procesar):")
            for failure in self.failures:
                lines.append(f"  articulo_id={failure.article_id}: {failure.reason}")
        return "\n".join(lines)


@dataclass(frozen=True)
class PendingOnes:
    up_to_date: int
    obsolete: tuple[Article, ...]
    without_vector: tuple[Article, ...]

    @property
    def all_of_them(self) -> list[Article]:
        return sorted([*self.obsolete, *self.without_vector], key=lambda a: a.id)


def census_pending(session: Session, model: str, variant: Variant) -> PendingOnes:
    rows = session.execute(
        select(Article, ArticleEmbedding.text_fingerprint)
        .outerjoin(
            ArticleEmbedding,
            and_(
                ArticleEmbedding.article_id == Article.id,
                ArticleEmbedding.model == model,
            ),
        )
        .options(selectinload(Article.law))
        .order_by(Article.id)
    ).all()

    up_to_date = 0
    obsolete: list[Article] = []
    without_vector: list[Article] = []
    for article, fingerprint in rows:
        if fingerprint is None:
            without_vector.append(article)
        elif fingerprint == embedded_fingerprint(article, variant):
            up_to_date += 1
        else:
            obsolete.append(article)
    return PendingOnes(
        up_to_date=up_to_date, obsolete=tuple(obsolete), without_vector=tuple(without_vector)
    )


def pending_articles(session: Session, model: str, variant: Variant) -> Sequence[Article]:
    return census_pending(session, model, variant).all_of_them


def search_vector(
    session: Session,
    embedder: Embedder,
    query: str,
    variant: Variant = Variant.ONLY,
    limit: int = 10,
    include_repealed: bool = False,
) -> list[tuple[Article, float]]:
    model = model_key(embedder, variant)
    vector = embedder.embed([query])[0]

    distance = ArticleEmbedding.vector.cosine_distance(vector)
    ruling = (
        select(Article, distance)
        .join(ArticleEmbedding, ArticleEmbedding.article_id == Article.id)
        .where(ArticleEmbedding.model == model)
        .order_by(distance.asc())
        .limit(limit)
    )
    if not include_repealed:
        ruling = ruling.where(Article.status != ArticleStatus.REPEALED)

    return [(row[0], 1.0 - float(row[1])) for row in session.execute(ruling).all()]


def _in_batches(articles: Sequence[Article], size: int) -> Iterator[Sequence[Article]]:
    for beginning in range(0, len(articles), size):
        yield articles[beginning : beginning + size]


def embed_corpus(
    session: Session,
    embedder: Embedder,
    variant: Variant = Variant.ONLY,
    run_batch: int = 256,
    limit: int | None = None,
    on_progress=None,
) -> Coverage:
    model = model_key(embedder, variant)
    total = session.scalar(select(func.count()).select_from(Article)) or 0
    census = census_pending(session, model, variant)
    coverage = Coverage(model=model, total_articles=total, up_to_date=census.up_to_date)

    obsolete = {article.id for article in census.obsolete}
    pending = census.all_of_them
    if limit is not None:
        pending = pending[:limit]

    def note_down(ids: Sequence[int]) -> None:
        for article_id in ids:
            if article_id in obsolete:
                coverage.recomputed += 1
            else:
                coverage.embedded_now += 1

    for group in _in_batches(pending, run_batch):
        ids = [article.id for article in group]
        texts = [text_to_embed(a, variant) for a in group]
        try:
            vectors = embedder.embed(texts)
        except Exception as error:  # noqa: BLE001
            session.rollback()
            _embed_one_by_one(session, embedder, variant, group, model, coverage, error, note_down)
            if on_progress is not None:
                on_progress(len(group))
            continue

        _persist(session, model, variant, group, vectors)
        session.commit()
        note_down(ids)
        if on_progress is not None:
            on_progress(len(group))

    return coverage


def _persist(
    session: Session,
    model: str,
    variant: Variant,
    articles: Sequence[Article],
    vectors: Sequence[Sequence[float]],
) -> None:
    rows = [
        {
            "article_id": article.id,
            "model": model,
            "vector": list(vector),
            "text_fingerprint": embedded_fingerprint(article, variant),
        }
        for article, vector in zip(articles, vectors, strict=True)
    ]
    session.execute(
        pg_insert(ArticleEmbedding)
        .values(rows)
        .on_conflict_do_update(
            constraint="uq_embedding_articulo_modelo",
            set_={
                "vector": pg_insert(ArticleEmbedding).excluded.vector,
                "huella_texto": pg_insert(ArticleEmbedding).excluded.huella_texto,
            },
        )
    )


def _embed_one_by_one(
    session: Session,
    embedder: Embedder,
    variant: Variant,
    group: Sequence[Article],
    model: str,
    coverage: Coverage,
    batch_error: Exception,
    note_down,
) -> None:
    for article in group:
        article_id = article.id
        try:
            vector = embedder.embed([text_to_embed(article, variant)])[0]
            _persist(session, model, variant, [article], [vector])
            session.commit()
            note_down([article_id])
        except Exception as error:  # noqa: BLE001
            session.rollback()
            coverage.failures.append(
                EmbeddingFailure(
                    article_id=article_id,
                    reason=f"{type(error).__name__}: {error}"
                    if str(error)
                    else f"{type(error).__name__} (lote: {batch_error})",
                )
            )
