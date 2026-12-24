"""Tabla de hechos de vigencia declarados."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f65bea54e4cb"
down_revision: str | Sequence[str] | None = "4ed753cfa87f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "hecho_vigencia",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("articulo_id", sa.Integer(), nullable=False),
        sa.Column(
            "accion",
            sa.Enum(
                "modificado",
                "derogado",
                "sustituido",
                "incorporado",
                "rectificado",
                "otro",
                name="accionvigencia",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column(
            "alcance",
            sa.Enum(
                "articulo_completo",
                "parcial",
                name="alcancehecho",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("norma_origen_tipo", sa.String(length=64), nullable=False),
        sa.Column("norma_origen_numero", sa.String(length=64), nullable=False),
        sa.Column("fecha", sa.Date(), nullable=True),
        sa.Column("texto_nota", sa.Text(), nullable=False),
        sa.Column("offset_nota", sa.Integer(), nullable=False),
        sa.Column("articulo_declarado", sa.String(length=32), nullable=True),
        sa.ForeignKeyConstraint(["articulo_id"], ["articulo.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "articulo_id",
            "accion",
            "norma_origen_tipo",
            "norma_origen_numero",
            "fecha",
            name="uq_hecho_identidad",
            postgresql_nulls_not_distinct=True,
        ),
    )
    op.create_index(
        op.f("ix_hecho_vigencia_articulo_id"), "hecho_vigencia", ["articulo_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_hecho_vigencia_articulo_id"), table_name="hecho_vigencia")
    op.drop_table("hecho_vigencia")
