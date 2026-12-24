"""Las tablas. En la base, los nombres y valores están en español."""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
    func,
)
from sqlalchemy import (
    Enum as SaEnum,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from leyes_pe.db.base import Base
from leyes_pe.normalization import normalize_law_kind, normalize_law_number

VECTOR_DIMENSIONS = 1024


class TextStatus(StrEnum):
    PENDING = "pendiente"
    AVAILABLE = "disponible"
    TEXT_NOT_AVAILABLE = "texto_no_disponible"


class ArticleStatus(StrEnum):
    IN_FORCE = "vigente"
    AMENDED = "modificado"
    REPEALED = "derogado"


class RelationKind(StrEnum):
    AMENDS = "modifica"
    REPEALS = "deroga"
    REPLACES = "sustituye"


class ValidityAction(StrEnum):
    AMENDED = "modificado"
    REPEALED = "derogado"
    REPLACED = "sustituido"
    ADDED_BY_LAW = "incorporado"
    RECTIFIED = "rectificado"
    OTHER = "otro"


class FactScope(StrEnum):
    FULL_ARTICLE = "articulo_completo"
    CHAPTER_AND_ARTICLES = "capitulo_y_articulos"
    PARTIAL = "parcial"


class RulingEffect(StrEnum):
    ANNULLED = "anulado"
    PARTLY_ANNULLED = "anulado_en_parte"
    INTERPRETED = "interpretado"


class Law(Base):
    __tablename__ = "norma"
    __table_args__ = (UniqueConstraint("tipo", "numero", name="uq_norma_tipo_numero"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column("tipo", String(64))
    number: Mapped[str] = mapped_column("numero", String(64))
    summary: Mapped[str] = mapped_column("sumilla", Text)
    publication_date: Mapped[date | None] = mapped_column("fecha_publicacion", Date, default=None)
    grouping: Mapped[str | None] = mapped_column(
        "agrupacion", String(256), default=None, index=True
    )
    sector: Mapped[str | None] = mapped_column(String(128), default=None)
    source_url: Mapped[str | None] = mapped_column("url_fuente", Text, default=None)
    external_document_id: Mapped[int | None] = mapped_column(
        "id_documento_externo", default=None, index=True
    )
    consolidation_date: Mapped[date | None] = mapped_column(
        "fecha_consolidacion", Date, default=None
    )
    text_status: Mapped[TextStatus] = mapped_column(
        "estado_texto",
        SaEnum(
            TextStatus,
            native_enum=False,
            length=32,
            values_callable=lambda e: [x.value for x in e],
        ),
        default=TextStatus.PENDING,
    )

    articles: Mapped[list[Article]] = relationship(
        back_populates="law", cascade="all, delete-orphan"
    )

    @validates("kind")
    def _normalize_kind(self, _key: str, value: str) -> str:
        return normalize_law_kind(value)

    @validates("number")
    def _normalize_number(self, _key: str, value: str) -> str:
        return normalize_law_number(value)


class Article(Base):
    __tablename__ = "articulo"
    __table_args__ = (
        UniqueConstraint("norma_id", "numero", name="uq_articulo_norma_numero"),
        Index("ix_articulo_estado", "estado"),
        CheckConstraint(
            "epigrafe IS NULL OR btrim(epigrafe) <> ''",
            name="ck_articulo_epigrafe_no_vacio",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    law_id: Mapped[int] = mapped_column("norma_id", ForeignKey("norma.id", ondelete="CASCADE"))
    number: Mapped[str] = mapped_column("numero", String(32))
    text: Mapped[str] = mapped_column("texto", Text)
    hierarchy: Mapped[dict | None] = mapped_column("jerarquia", JSONB, default=None)
    caption: Mapped[str | None] = mapped_column("epigrafe", String(256), default=None)
    provenance: Mapped[dict | None] = mapped_column("procedencia", JSONB, default=None)
    order: Mapped[int] = mapped_column("orden", default=0)
    in_force_from: Mapped[date | None] = mapped_column("fecha_vigencia_desde", Date, default=None)
    in_force_until: Mapped[date | None] = mapped_column("fecha_vigencia_hasta", Date, default=None)
    status: Mapped[ArticleStatus] = mapped_column(
        "estado",
        SaEnum(
            ArticleStatus,
            native_enum=False,
            length=32,
            values_callable=lambda e: [x.value for x in e],
        ),
        default=ArticleStatus.IN_FORCE,
    )

    law: Mapped[Law] = relationship(back_populates="articles")
    rulings: Mapped[list[ArticleRuling]] = relationship(
        back_populates="article", cascade="all, delete-orphan", passive_deletes=True
    )


class ArticleEmbedding(Base):
    __tablename__ = "articulo_embedding"
    __table_args__ = (
        UniqueConstraint("articulo_id", "modelo", name="uq_embedding_articulo_modelo"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    article_id: Mapped[int] = mapped_column(
        "articulo_id", ForeignKey("articulo.id", ondelete="CASCADE"), index=True
    )
    model: Mapped[str] = mapped_column("modelo", String(64))
    vector: Mapped[list[float]] = mapped_column(Vector(VECTOR_DIMENSIONS))
    # Huella del texto embebido: si el texto cambia, el vector caduca.
    text_fingerprint: Mapped[str] = mapped_column("huella_texto", String(64))


class Relation(Base):
    __tablename__ = "relacion"
    __table_args__ = (
        UniqueConstraint(
            "origen_articulo_id",
            "destino_articulo_id",
            "tipo",
            name="uq_relacion_origen_destino_tipo",
        ),
        CheckConstraint(
            "origen_articulo_id <> destino_articulo_id",
            name="ck_relacion_sin_autorreferencia",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source_article_id: Mapped[int] = mapped_column(
        "origen_articulo_id", ForeignKey("articulo.id", ondelete="CASCADE"), index=True
    )
    destination_article_id: Mapped[int] = mapped_column(
        "destino_articulo_id", ForeignKey("articulo.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[RelationKind] = mapped_column(
        "tipo",
        SaEnum(
            RelationKind,
            native_enum=False,
            length=32,
            values_callable=lambda e: [x.value for x in e],
        ),
    )
    # NULL significa que no se pudo leer la fecha, no que la nota no la tenga.
    date_value: Mapped[date | None] = mapped_column("fecha", Date, default=None)


class ValidityFact(Base):
    __tablename__ = "hecho_vigencia"
    __table_args__ = (
        UniqueConstraint(
            "articulo_id",
            "accion",
            "alcance",
            "norma_origen_tipo",
            "norma_origen_numero",
            "fecha",
            name="uq_hecho_identidad",
            postgresql_nulls_not_distinct=True,
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    article_id: Mapped[int] = mapped_column(
        "articulo_id", ForeignKey("articulo.id", ondelete="CASCADE"), index=True
    )
    action: Mapped[ValidityAction] = mapped_column(
        "accion",
        SaEnum(
            ValidityAction,
            native_enum=False,
            length=32,
            values_callable=lambda e: [x.value for x in e],
        ),
    )
    scope: Mapped[FactScope] = mapped_column(
        "alcance",
        SaEnum(
            FactScope,
            native_enum=False,
            length=32,
            values_callable=lambda e: [x.value for x in e],
        ),
    )
    ambit: Mapped[str] = mapped_column("ambito", String(64))
    source_law_kind: Mapped[str] = mapped_column("norma_origen_tipo", String(64))
    source_law_number: Mapped[str] = mapped_column("norma_origen_numero", String(64))
    date_value: Mapped[date | None] = mapped_column("fecha", Date, default=None)
    note_text: Mapped[str] = mapped_column("texto_nota", Text)
    note_offset: Mapped[int] = mapped_column("offset_nota")
    declared_article: Mapped[str | None] = mapped_column(
        "articulo_declarado", String(32), default=None
    )
    condition: Mapped[str | None] = mapped_column("condicion", Text, default=None)


class TcRuling(Base):
    __tablename__ = "sentencia_tc"

    id: Mapped[int] = mapped_column(primary_key=True)
    case_file: Mapped[str] = mapped_column("expediente", String(64), unique=True)
    running_totals: Mapped[list[str]] = mapped_column("acumulados", JSONB, default=list)
    number: Mapped[str | None] = mapped_column("numero", String(64), default=None)
    date_value: Mapped[date] = mapped_column("fecha", Date)
    url: Mapped[str] = mapped_column(Text)

    effects: Mapped[list[ArticleRuling]] = relationship(
        back_populates="ruling", cascade="all, delete-orphan", passive_deletes=True
    )


class ArticleRuling(Base):
    __tablename__ = "articulo_sentencia"
    __table_args__ = (
        UniqueConstraint("articulo_id", "sentencia_id", name="uq_articulo_sentencia"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    article_id: Mapped[int] = mapped_column(
        "articulo_id", ForeignKey("articulo.id", ondelete="CASCADE")
    )
    ruling_id: Mapped[int] = mapped_column(
        "sentencia_id", ForeignKey("sentencia_tc.id", ondelete="CASCADE"), index=True
    )
    effect: Mapped[RulingEffect] = mapped_column(
        "efecto",
        SaEnum(
            RulingEffect,
            native_enum=False,
            length=32,
            values_callable=lambda e: [x.value for x in e],
        ),
    )
    # Precios y margen aplicados: sin ellos el cobro no se podría explicar después.
    detail: Mapped[str] = mapped_column("detalle", Text)

    article: Mapped[Article] = relationship(back_populates="rulings")
    ruling: Mapped[TcRuling] = relationship(back_populates="effects")


class CongressMember(Base):
    __tablename__ = "congresista"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column("nombre", String(256))
    period: Mapped[str | None] = mapped_column("periodo", String(32), default=None)


class Bill(Base):
    __tablename__ = "proyecto"

    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column("numero", String(64), unique=True)
    title: Mapped[str] = mapped_column("titulo", Text)
    filing_date: Mapped[date | None] = mapped_column("fecha_presentacion", Date, default=None)
    procedure_status: Mapped[str | None] = mapped_column(
        "estado_tramite", String(128), default=None
    )
    statement_of_reasons_url: Mapped[str | None] = mapped_column(
        "url_exposicion_motivos", Text, default=None
    )


class BillAuthorship(Base):
    __tablename__ = "autoria_proyecto"

    id: Mapped[int] = mapped_column(primary_key=True)
    bill_id: Mapped[int] = mapped_column(
        "proyecto_id", ForeignKey("proyecto.id", ondelete="CASCADE")
    )
    congress_member_id: Mapped[int] = mapped_column(
        "congresista_id", ForeignKey("congresista.id", ondelete="CASCADE")
    )
    kind: Mapped[str] = mapped_column("tipo", String(32))
    parliamentary_group_on_the_date: Mapped[str | None] = mapped_column(
        "grupo_parlamentario_en_la_fecha", String(256), default=None
    )


class BillLaw(Base):
    __tablename__ = "norma_proyecto"

    law_id: Mapped[int] = mapped_column(
        "norma_id", ForeignKey("norma.id", ondelete="CASCADE"), primary_key=True
    )
    bill_id: Mapped[int] = mapped_column(
        "proyecto_id", ForeignKey("proyecto.id", ondelete="CASCADE"), primary_key=True
    )


class CitedProvision(Base):
    __tablename__ = "disposicion_citada"
    __table_args__ = (
        CheckConstraint(
            "NOT (norma_de_origen_id IS NOT NULL AND origen_tipo IS NOT NULL)",
            name="ck_citada_origen_excluyente",
        ),
        CheckConstraint(
            "(origen_tipo IS NULL) = (origen_numero IS NULL)",
            name="ck_citada_origen_textual_completo",
        ),
        CheckConstraint(
            "epigrafe IS NULL OR btrim(epigrafe) <> ''",
            name="ck_citada_epigrafe_no_vacio",
        ),
        Index("ix_citada_norma", "norma_id"),
        Index("ix_citada_origen", "norma_de_origen_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    law_id: Mapped[int] = mapped_column("norma_id", ForeignKey("norma.id", ondelete="CASCADE"))
    cited_number: Mapped[str] = mapped_column("numero_citado", String(32))
    text: Mapped[str] = mapped_column("texto", Text)
    caption: Mapped[str | None] = mapped_column("epigrafe", String(256), default=None)
    hierarchy: Mapped[dict | None] = mapped_column("jerarquia", JSONB, default=None)
    order: Mapped[int] = mapped_column("orden")
    provenance: Mapped[dict | None] = mapped_column("procedencia", JSONB, default=None)
    partial: Mapped[bool] = mapped_column("parcial")
    origin_law_id: Mapped[int | None] = mapped_column(
        "norma_de_origen_id", ForeignKey("norma.id", ondelete="SET NULL"), default=None
    )
    origin_kind: Mapped[str | None] = mapped_column("origen_tipo", String(64), default=None)
    origin_number: Mapped[str | None] = mapped_column("origen_numero", String(64), default=None)

    law: Mapped[Law] = relationship(foreign_keys=[law_id])
    origin_law: Mapped[Law | None] = relationship(foreign_keys=[origin_law_id])


class DiscardCategory(StrEnum):
    INDEX = "indice"
    LOST = "perdida"
    UNCLASSIFIED = "sin_clasificar"


class DiscardByClash(Base):
    __tablename__ = "descarte_por_choque"
    __table_args__ = (
        CheckConstraint(
            "epigrafe IS NULL OR btrim(epigrafe) <> ''",
            name="ck_descarte_epigrafe_no_vacio",
        ),
        Index("ix_descarte_norma", "norma_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    law_id: Mapped[int] = mapped_column("norma_id", ForeignKey("norma.id", ondelete="CASCADE"))
    number: Mapped[str] = mapped_column("numero", String(32))
    text: Mapped[str] = mapped_column("texto", Text)
    hierarchy: Mapped[dict | None] = mapped_column("jerarquia", JSONB, default=None)
    order: Mapped[int] = mapped_column("orden")
    caption: Mapped[str | None] = mapped_column("epigrafe", String(256), default=None)
    category: Mapped[DiscardCategory] = mapped_column(
        "clase",
        SaEnum(
            DiscardCategory,
            native_enum=False,
            length=32,
            values_callable=lambda e: [x.value for x in e],
        ),
    )
    criterion: Mapped[str] = mapped_column("criterio", String(64))

    law: Mapped[Law] = relationship()


class Conversation(Base):
    __tablename__ = "conversacion"
    __table_args__ = (Index("ix_conversacion_usuario_id", "usuario_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int | None] = mapped_column(
        "usuario_id", ForeignKey("usuario.id", ondelete="CASCADE"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(
        "creada_en", DateTime(timezone=True), server_default=func.now()
    )


# El código usa claves en inglés y la base las guarda en español.
STORED_KEYS = {
    "mark": "marca",
    "assertion": "afirmacion",
    "verdict": "veredicto",
    "reason": "motivo",
    "article": "articulo",
    "number": "numero",
    "order": "orden",
    "text": "texto",
    "status": "estado",
    "hierarchy": "jerarquia",
    "in_force_from": "fecha_vigencia_desde",
    "law": "norma",
    "kind": "tipo",
    "summary": "sumilla",
    "publication_date": "fecha_publicacion",
    "consolidation_date": "fecha_consolidacion",
    "source_url": "url_fuente",
    "reference": "referencia",
}


def _with_keys(value: Any, names: dict[str, str]) -> Any:
    if isinstance(value, list):
        return [_with_keys(item, names) for item in value]
    if isinstance(value, dict):
        return {names.get(key, key): _with_keys(item, names) for key, item in value.items()}
    return value


class StoredPayload(TypeDecorator):
    impl = JSONB
    cache_ok = True
    should_evaluate_none = True

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        return _with_keys(value, STORED_KEYS)

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        return _with_keys(value, {stored: key for key, stored in STORED_KEYS.items()})


class Turn(Base):
    __tablename__ = "turno"
    __table_args__ = (
        UniqueConstraint("conversacion_id", "orden", name="uq_turno_conversacion_orden"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(
        "conversacion_id", ForeignKey("conversacion.id", ondelete="CASCADE")
    )
    order: Mapped[int] = mapped_column("orden")
    question: Mapped[str] = mapped_column("pregunta", Text)
    rewritten_question: Mapped[str | None] = mapped_column(
        "pregunta_reformulada", Text, default=None
    )
    answer: Mapped[str | None] = mapped_column("respuesta", Text, default=None)
    citations: Mapped[list | None] = mapped_column("citas", StoredPayload, default=None)
    retrieved_articles: Mapped[list | None] = mapped_column(
        "articulos_recuperados", StoredPayload, default=None
    )
    created_at: Mapped[datetime] = mapped_column(
        "creado_en", DateTime(timezone=True), server_default=func.now()
    )


class QueryLog(Base):
    __tablename__ = "registro_consulta"

    id: Mapped[int] = mapped_column(primary_key=True)
    mode: Mapped[str] = mapped_column("modo", String(16))
    n_expanded_terms: Mapped[int] = mapped_column("terminos_expandidos_n")
    n_retrieved_articles: Mapped[int] = mapped_column("articulos_recuperados_n")
    issued_citations: Mapped[int] = mapped_column("citas_emitidas")
    verified_citations: Mapped[int] = mapped_column("citas_verificadas")
    failed_by_reason: Mapped[dict] = mapped_column("fallidas_por_motivo", JSONB)
    retries: Mapped[int] = mapped_column("reintentos")
    had_answer: Mapped[bool] = mapped_column("hubo_respuesta")
    repealed: Mapped[bool] = mapped_column("derogado")
    latency_ms_by_stage: Mapped[dict] = mapped_column("latencia_ms_por_etapa", JSONB)
    input_tokens: Mapped[int] = mapped_column("tokens_entrada")
    output_tokens: Mapped[int] = mapped_column("tokens_salida")
    tokens_by_stage: Mapped[dict] = mapped_column("tokens_por_etapa", JSONB)
    writer_model: Mapped[str] = mapped_column("modelo_redactor", String(64))
    judge_model: Mapped[str] = mapped_column("modelo_juez", String(64))
    created_at: Mapped[datetime] = mapped_column(
        "creado_en", DateTime(timezone=True), server_default=func.now()
    )
    user_id: Mapped[int | None] = mapped_column("usuario_id", default=None)


class User(Base):
    __tablename__ = "usuario"

    id: Mapped[int] = mapped_column(primary_key=True)
    google_sub: Mapped[str] = mapped_column(String(64), unique=True)
    email: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column("nombre", Text)
    photo_url: Mapped[str | None] = mapped_column("foto_url", Text, default=None)
    created_at: Mapped[datetime] = mapped_column(
        "creado_en", DateTime(timezone=True), server_default=func.now()
    )
    last_access_at: Mapped[datetime | None] = mapped_column(
        "ultimo_acceso_en", DateTime(timezone=True), default=None
    )


class WebSession(Base):
    __tablename__ = "sesion_web"

    id: Mapped[int] = mapped_column(primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[int] = mapped_column("usuario_id", ForeignKey("usuario.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(
        "creada_en", DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column("expira_en", DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(
        "revocada_en", DateTime(timezone=True), default=None
    )


class TransactionKind(StrEnum):
    DEPOSIT = "deposito"
    CHARGE = "cargo"


class TransactionEntry(Base):
    __tablename__ = "movimiento"
    __table_args__ = (
        CheckConstraint(
            "tipo IN ('deposito', 'cargo')",
            name="ck_movimiento_tipo",
        ),
        CheckConstraint(
            "(tipo = 'deposito' AND monto_micros > 0) OR (tipo = 'cargo' AND monto_micros < 0)",
            name="ck_movimiento_monto_coherente_con_tipo",
        ),
        CheckConstraint(
            "(registro_consulta_id IS NULL) = (tipo = 'deposito')",
            name="ck_movimiento_recibo_solo_en_cargos",
        ),
        Index("ix_movimiento_usuario_id", "usuario_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column("usuario_id")
    kind: Mapped[str] = mapped_column("tipo", String(16))
    amount_micros: Mapped[int] = mapped_column("monto_micros")
    detail: Mapped[dict] = mapped_column("detalle", JSONB)
    query_log_id: Mapped[int | None] = mapped_column("registro_consulta_id", default=None)
    created_at: Mapped[datetime] = mapped_column(
        "creado_en", DateTime(timezone=True), server_default=func.now()
    )


# Toda columna de texto nueva se declara aquí; una prueba lo exige.
TEXT_SURFACES: tuple[tuple[str, str], ...] = (
    ("articulo", "texto"),
    ("disposicion_citada", "texto"),
    ("descarte_por_choque", "texto"),
    ("norma", "sumilla"),
    ("norma", "url_fuente"),
    ("hecho_vigencia", "texto_nota"),
    ("hecho_vigencia", "condicion"),
    ("proyecto", "titulo"),
    ("proyecto", "url_exposicion_motivos"),
    ("articulo_sentencia", "detalle"),
    ("sentencia_tc", "url"),
    ("turno", "pregunta"),
    ("turno", "pregunta_reformulada"),
    ("turno", "respuesta"),
    ("usuario", "email"),
    ("usuario", "nombre"),
    ("usuario", "foto_url"),
)
