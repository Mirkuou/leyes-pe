"""Esquema inicial: normas, articulos, relaciones, trazabilidad."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "375619c20481"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "congresista",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("nombre", sa.String(length=256), nullable=False),
        sa.Column("periodo", sa.String(length=32), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "norma",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tipo", sa.String(length=64), nullable=False),
        sa.Column("numero", sa.String(length=64), nullable=False),
        sa.Column("sumilla", sa.Text(), nullable=False),
        sa.Column("fecha_publicacion", sa.Date(), nullable=True),
        sa.Column("agrupacion", sa.String(length=256), nullable=True),
        sa.Column("sector", sa.String(length=128), nullable=True),
        sa.Column("url_fuente", sa.Text(), nullable=True),
        sa.Column("id_norma_externo", sa.Integer(), nullable=True),
        sa.Column("estado_texto", sa.String(length=32), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tipo", "numero", name="uq_norma_tipo_numero"),
    )
    op.create_index(op.f("ix_norma_agrupacion"), "norma", ["agrupacion"], unique=False)
    op.create_index(op.f("ix_norma_id_norma_externo"), "norma", ["id_norma_externo"], unique=False)
    op.create_table(
        "proyecto",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("numero", sa.String(length=64), nullable=False),
        sa.Column("titulo", sa.Text(), nullable=False),
        sa.Column("fecha_presentacion", sa.Date(), nullable=True),
        sa.Column("estado_tramite", sa.String(length=128), nullable=True),
        sa.Column("url_exposicion_motivos", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("numero"),
    )
    op.create_table(
        "articulo",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("norma_id", sa.Integer(), nullable=False),
        sa.Column("numero", sa.String(length=32), nullable=False),
        sa.Column("texto", sa.Text(), nullable=False),
        sa.Column("jerarquia", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("orden", sa.Integer(), nullable=False),
        sa.Column("fecha_vigencia_desde", sa.Date(), nullable=True),
        sa.Column("fecha_vigencia_hasta", sa.Date(), nullable=True),
        sa.Column("estado", sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(["norma_id"], ["norma.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("norma_id", "numero", name="uq_articulo_norma_numero"),
    )
    op.create_index("ix_articulo_estado", "articulo", ["estado"], unique=False)
    op.create_table(
        "autoria_proyecto",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("proyecto_id", sa.Integer(), nullable=False),
        sa.Column("congresista_id", sa.Integer(), nullable=False),
        sa.Column("tipo", sa.String(length=32), nullable=False),
        sa.Column("grupo_parlamentario_en_la_fecha", sa.String(length=256), nullable=True),
        sa.ForeignKeyConstraint(["congresista_id"], ["congresista.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["proyecto_id"], ["proyecto.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "norma_proyecto",
        sa.Column("norma_id", sa.Integer(), nullable=False),
        sa.Column("proyecto_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["norma_id"], ["norma.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["proyecto_id"], ["proyecto.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("norma_id", "proyecto_id"),
    )
    op.create_table(
        "relacion",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("origen_articulo_id", sa.Integer(), nullable=False),
        sa.Column("destino_articulo_id", sa.Integer(), nullable=False),
        sa.Column("tipo", sa.String(length=32), nullable=False),
        sa.Column("fecha", sa.Date(), nullable=True),
        sa.ForeignKeyConstraint(["destino_articulo_id"], ["articulo.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["origen_articulo_id"], ["articulo.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_relacion_destino_articulo_id"), "relacion", ["destino_articulo_id"], unique=False
    )
    op.create_index(
        op.f("ix_relacion_origen_articulo_id"), "relacion", ["origen_articulo_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_relacion_origen_articulo_id"), table_name="relacion")
    op.drop_index(op.f("ix_relacion_destino_articulo_id"), table_name="relacion")
    op.drop_table("relacion")
    op.drop_table("norma_proyecto")
    op.drop_table("autoria_proyecto")
    op.drop_index("ix_articulo_estado", table_name="articulo")
    op.drop_table("articulo")
    op.drop_table("proyecto")
    op.drop_index(op.f("ix_norma_id_norma_externo"), table_name="norma")
    op.drop_index(op.f("ix_norma_agrupacion"), table_name="norma")
    op.drop_table("norma")
    op.drop_table("congresista")
