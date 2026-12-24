"""Servidor MCP de solo lectura: buscar y leer artículos."""

import logging
import os
import re
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field, ValidationError
from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from leyes_pe.api.events import serialize_article
from leyes_pe.config import Config
from leyes_pe.db.models import (
    Article,
    ArticleRuling,
    ArticleStatus,
    Law,
    RulingEffect,
)
from leyes_pe.engine import notice_of_repeal
from leyes_pe.indexing.cited_laws import resolve_cited_law
from leyes_pe.indexing.full_text import PATTERN_EXPLICIT_REFERENCE, cited_article
from leyes_pe.ingestion.article_body import (
    PROVISION_PREFIXES,
    normalize_number,
    provision_prefix,
)
from leyes_pe.normalization import normalize_law_kind
from leyes_pe.retrieval.embeddings import (
    Bgem3Embedder,
    Embedder,
    figure_names,
    law_name,
)
from leyes_pe.retrieval.hybrid import search_hybrid

record = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]

MAXIMUM_IN_SEARCH = 6_000
MAXIMUM_ON_READ = 20_000

ARTICLES_PER_SEARCH = 10

WAITS_FOR_THE_DATABASE = 5

OLLAMA = "http://127.0.0.1:11434"
BGE_M_3_FINGERPRINT = "7907646426070047a77226ac3e684fbbe8410524f7b4a74d02837e43f2146bab"

STATUSES = {
    ArticleStatus.IN_FORCE: "vigente",
    ArticleStatus.AMENDED: "vigente, texto modificado",
    ArticleStatus.REPEALED: "DEROGADO",
}

EFFECTS = {
    RulingEffect.ANNULLED: "ANULADO",
    RulingEffect.PARTLY_ANNULLED: "ANULADO EN PARTE",
    RulingEffect.INTERPRETED: "INTERPRETADO",
}

BLOCKS = {
    prefix: " ".join(["Disposición", *(word.capitalize() for word in words)])
    for words, prefix in PROVISION_PREFIXES
}

PATTERN_ARTICLE_IN_FRONT = re.compile(r"^\s*art(?:[íi]culo|\.)?\s+", re.IGNORECASE)
PATTERN_PROVISION = re.compile(r"(?P<ordinal>.+?)\s+(?P<block>disposici[óo]n\b.*)", re.IGNORECASE)

INSTRUCTIONS = (
    "Legislación peruana: Constitución, códigos, leyes y reglamentos, con su vigencia. "
    "Ante una pregunta legal sobre el Perú, busca aquí antes de responder y cita cada "
    "artículo con la referencia tal como sale."
)
# Es lo único que lee el modelo para decidir si busca.
SEARCH_DESCRIPTION = (
    "Busca artículos de la legislación peruana guardada en este equipo. Úsala SIEMPRE antes "
    "de responder si algo es legal, si se tiene derecho a algo o qué pasa si se incumple "
    "(trabajo, alquiler, familia, herencias, deudas, delitos), aunque creas saberlo: de "
    "memoria se citan artículos que no existen. En la consulta pon la pregunta con sus "
    "términos jurídicos, o la cita («artículo 1969 del Código Civil»). Cada resultado trae su "
    "referencia, su vigencia y su fuente oficial: responde solo con lo que diga el texto y "
    "copia la referencia tal como sale. Faltan muchas normas: si algo no aparece, di que no "
    "está en esta base, no que no exista."
)
READ_DESCRIPTION = (
    "Lee entero un artículo concreto, vigente o derogado. Úsala cuando ya sabes la norma y "
    "el número, o cuando una búsqueda devolvió el artículo recortado."
)

BASE_OFF = (
    "No puedo conectar con la base de datos de leyes. Hay que abrir Docker y encenderla "
    "con: docker start leyes-pe-db"
)
MODEL_NOT_AVAILABLE = (
    "No se pudo usar el modelo de búsqueda (BGE-M3). Suele ser falta de memoria: hay que "
    "cerrar algún programa y volver a intentarlo con Ollama abierto, que lo sirve con mucha "
    "menos. Mientras tanto, read_article funciona sin él."
)


def _reference(article: Article) -> str:
    prefix, _, ordinal = article.number.partition("-")
    if prefix in BLOCKS and ordinal:
        return f"{article.law.kind} {article.law.number}, {ordinal} {BLOCKS[prefix]}"
    return serialize_article(article)["reference"]


def _court_notice(effect: ArticleRuling) -> str:
    ruling = effect.ruling
    return (
        f"{EFFECTS[effect.effect]} por el Tribunal Constitucional (Exp. {ruling.case_file}, "
        f"{ruling.date_value:%d/%m/%Y}): {effect.detail} Sentencia: {ruling.url}"
    )


def _record_card(article: Article, maximum: int, where_to_continue: str) -> str:
    law = article.law
    text = article.text.strip()
    if len(text) > maximum:
        missing = len(text) - maximum
        text = f"{text[:maximum].rstrip()}\n[recortado: faltan {missing} caracteres; {where_to_continue}]"

    annulled = any(e.effect is RulingEffect.ANNULLED for e in article.rulings)
    lines = [
        f"{_reference(article)} ({'ANULADO' if annulled else STATUSES[article.status]})",
        *(_court_notice(effect) for effect in article.rulings),
        " · ".join(
            part
            for part in (
                law_name(law),
                *figure_names(article),
                article.caption,
            )
            if part
        ),
        text,
    ]
    if law.source_url:
        up_to_date = law.consolidation_date
        updated = f" (texto actualizado al {up_to_date:%d/%m/%Y})" if up_to_date else ""
        lines.append(f"Fuente oficial: {law.source_url}{updated}")
    return "\n".join(lines)


def _without_text(session: Session, name: str) -> str:
    laws = session.scalar(select(func.count(func.distinct(Article.law_id))))
    return (
        f"{name} no está en esta base, que tiene el texto de {laws} normas. "
        "Eso no significa que no exista: hay que consultarla en la fuente oficial (SPIJ)."
    )


def _notice(session: Session, query: str) -> str | None:
    repealed = notice_of_repeal(session, query)
    if repealed is not None:
        cause = f" por {repealed.repealing_law}" if repealed.repealing_law else ""
        date_value = f" ({repealed.date_value:%d/%m/%Y})" if repealed.date_value else ""
        return f"{_reference(repealed.article)} está DEROGADO{cause}{date_value}."

    identity = resolve_cited_law(query)
    if identity is None:
        return None
    name = f"{identity.kind} {identity.number}"
    from_the_law = (
        select(Article.id)
        .join(Law)
        .where(Law.kind == identity.kind, Law.number == identity.number)
        .limit(1)
    )
    if session.scalar(from_the_law) is None:
        return _without_text(session, name)
    cites_an_article = PATTERN_EXPLICIT_REFERENCE.search(query) is not None
    if cites_an_article and cited_article(session, query) is None:
        return f"{name} no tiene en esta base el artículo que se cita."
    return None


def _law(session: Session, name: str) -> Law | None:
    law = session.scalar(
        select(Law).where(func.upper(Law.kind + " " + Law.number) == normalize_law_kind(name))
    )
    if law is not None:
        return law
    identity = resolve_cited_law(name)
    if identity is None:
        return None
    return session.scalar(
        select(Law).where(Law.kind == identity.kind, Law.number == identity.number)
    )


def _number(article: str) -> str:
    requested = PATTERN_ARTICLE_IN_FRONT.sub("", article)
    provision = PATTERN_PROVISION.fullmatch(requested.strip())
    if provision is None:
        return normalize_number(requested)
    prefix = provision_prefix(provision["block"])
    return f"{prefix}-{normalize_number(provision['ordinal'])}"


def search(session: Session, embedder: Embedder, query: str, limit: int) -> str:
    results = search_hybrid(session, embedder, query, limit=limit)
    record_cards = [
        _record_card(article, MAXIMUM_IN_SEARCH, "léelo entero con read_article")
        for article, _ in results
    ]
    notice = _notice(session, query)
    if notice is not None:
        record_cards.insert(0, f"AVISO: {notice} Los artículos de abajo son otros.")
    return "\n\n---\n\n".join(record_cards) or "No hay ningún artículo en la base de leyes."


def read(session: Session, law: str, article: str) -> str:
    found = _law(session, law)
    if found is None:
        return _without_text(session, f"«{law}»")

    number = _number(article)
    read_one = session.scalar(
        select(Article).where(
            Article.law_id == found.id, func.lower(Article.number) == number.lower()
        )
    )
    if read_one is not None:
        return _record_card(read_one, MAXIMUM_ON_READ, "el resto está en la fuente oficial")

    name = f"{found.kind} {found.number}"
    how_many = session.scalar(
        select(func.count()).select_from(Article).where(Article.law_id == found.id)
    )
    if not how_many:
        return _without_text(session, name)
    return (
        f"{name} tiene {how_many} artículos en esta base y ninguno es «{article}». Puede "
        f"faltar aquí y estar en la fuente oficial: {found.source_url or 'SPIJ'}"
    )


class OllamaEmbedder:
    def __init__(self, local: Embedder, client: httpx.Client) -> None:
        self._local = local
        self._client = client
        self._local_loaded = False

    @property
    def name(self) -> str:
        return self._local.name

    @property
    def dimensions(self) -> int:
        return self._local.dimensions

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not self._local_loaded:
            try:
                return self._ask_ollama(texts)
            except (httpx.ConnectError, httpx.ConnectTimeout, LookupError) as reason:
                record.warning("sin el BGE-M3 de Ollama (%s): lo cargo aquí", reason)
        vectors = self._local.embed(texts)
        self._local_loaded = True
        return vectors

    def _ask_ollama(self, texts: list[str]) -> list[list[float]]:
        models = self._client.get("/api/tags").raise_for_status().json()["models"]
        name = next((m["name"] for m in models if m["digest"] == BGE_M_3_FINGERPRINT), None)
        if name is None:
            raise LookupError("no tiene el que se midió")
        answer = self._client.post("/api/embed", json={"model": name, "input": texts})
        return answer.raise_for_status().json()["embeddings"]


class _SharedEmbedder:
    def __init__(self, wrapped: Embedder) -> None:
        self._wrapped = wrapped
        self._lock = threading.Lock()

    @property
    def name(self) -> str:
        return self._wrapped.name

    @property
    def dimensions(self) -> int:
        return self._wrapped.dimensions

    def embed(self, texts: list[str]) -> list[list[float]]:
        with self._lock:
            try:
                return self._wrapped.embed(texts)
            except Exception as error:
                record.exception("el embebedor no pudo con la consulta")
                raise ToolError(MODEL_NOT_AVAILABLE) from error


def create_server(session_factory: Callable[[], Session], embedder: Embedder) -> MCPServer:
    server = MCPServer(
        "leyes-pe", title="Leyes del Perú", instructions=INSTRUCTIONS, log_level="WARNING"
    )
    shared = _SharedEmbedder(embedder)
    only_reads = ToolAnnotations(read_only_hint=True, open_world_hint=False)

    @contextmanager
    def open_now() -> Iterator[Session]:
        try:
            with session_factory() as session:
                yield session
        except OperationalError as error:
            raise ToolError(BASE_OFF) from error

    @server.tool(
        title="Buscar en las leyes",
        description=SEARCH_DESCRIPTION,
        annotations=only_reads,
        structured_output=False,
    )
    def search_articles(
        query: Annotated[str, Field(min_length=1, description="Qué buscar.")],
        limit: Annotated[
            int, Field(ge=1, le=20, description="Cuántos artículos.")
        ] = ARTICLES_PER_SEARCH,
    ) -> str:
        with open_now() as session:
            return search(session, shared, query, limit)

    @server.tool(
        title="Leer un artículo",
        description=READ_DESCRIPTION,
        annotations=only_reads,
        structured_output=False,
    )
    def read_article(
        law: Annotated[
            str,
            Field(description="«Código Civil», «Constitución», «Ley 26887», «D.S. 003-97-TR»."),
        ],
        article: Annotated[
            str,
            Field(
                coerce_numbers_to_str=True,
                description="«1969», «3-A», «VII», «Primera Disposición Complementaria Final».",
            ),
        ],
    ) -> str:
        with open_now() as session:
            return read(session, law, article)

    return server


def read_only_sessions(url: str) -> sessionmaker[Session]:
    engine = create_engine(
        url,
        pool_pre_ping=True,
        connect_args={"connect_timeout": WAITS_FOR_THE_DATABASE},
        execution_options={"postgresql_readonly": True},
    )
    return sessionmaker(bind=engine)


def main() -> None:
    try:
        config = Config(_env_file=ROOT / ".env")
    except ValidationError as error:
        field_names = ", ".join(str(failure["loc"][0]).upper() for failure in error.errors())
        sys.exit(f"leyes-pe no puede arrancar. Revisa {ROOT / '.env'}: {field_names}")
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    # `trust_env=False`: que un proxy de Windows no vea las consultas locales.
    ollama = httpx.Client(
        base_url=OLLAMA, timeout=httpx.Timeout(60.0, connect=3.0), trust_env=False
    )
    embedder = OllamaEmbedder(Bgem3Embedder(config), ollama)
    create_server(read_only_sessions(config.database_url), embedder).run()


if __name__ == "__main__":
    main()
