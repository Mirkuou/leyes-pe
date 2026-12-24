"""Conversacion, turno y registro de consulta."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "06c5f42bfb5f"
down_revision: str | Sequence[str] | None = "f22225ae0fce"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "conversacion",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("creada_en", sa.DateTime(), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "registro_consulta",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("modo", sa.String(length=16), nullable=False),
        sa.Column("terminos_expandidos_n", sa.Integer(), nullable=False),
        sa.Column("articulos_recuperados_n", sa.Integer(), nullable=False),
        sa.Column("citas_emitidas", sa.Integer(), nullable=False),
        sa.Column("citas_verificadas", sa.Integer(), nullable=False),
        sa.Column("fallidas_por_motivo", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("reintentos", sa.Integer(), nullable=False),
        sa.Column("hubo_respuesta", sa.Boolean(), nullable=False),
        sa.Column("derogado", sa.Boolean(), nullable=False),
        sa.Column("latencia_ms_por_etapa", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("modelo_redactor", sa.String(length=64), nullable=False),
        sa.Column("modelo_juez", sa.String(length=64), nullable=False),
        sa.Column("creado_en", sa.DateTime(), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "turno",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("conversacion_id", sa.Integer(), nullable=False),
        sa.Column("orden", sa.Integer(), nullable=False),
        sa.Column("pregunta", sa.Text(), nullable=False),
        sa.Column("pregunta_reformulada", sa.Text(), nullable=True),
        sa.Column("respuesta", sa.Text(), nullable=True),
        sa.Column("citas", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("articulos_recuperados", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("creado_en", sa.DateTime(), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["conversacion_id"], ["conversacion.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("conversacion_id", "orden", name="uq_turno_conversacion_orden"),
    )


def downgrade() -> None:
    op.drop_table("turno")
    op.drop_table("registro_consulta")
    op.drop_table("conversacion")
