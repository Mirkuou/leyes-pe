"""Sentencias del tribunal constitucional."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c4e7a1f09b32"
down_revision: str | Sequence[str] | None = "b1d908090cc8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "sentencia_tc",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("expediente", sa.String(length=64), nullable=False),
        sa.Column("acumulados", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("numero", sa.String(length=64), nullable=True),
        sa.Column("fecha", sa.Date(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("expediente"),
    )
    op.create_table(
        "articulo_sentencia",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("articulo_id", sa.Integer(), nullable=False),
        sa.Column("sentencia_id", sa.Integer(), nullable=False),
        sa.Column(
            "efecto",
            sa.Enum(
                "anulado",
                "anulado_en_parte",
                "interpretado",
                name="efectosentencia",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("detalle", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["articulo_id"], ["articulo.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["sentencia_id"], ["sentencia_tc.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("articulo_id", "sentencia_id", name="uq_articulo_sentencia"),
    )
    op.create_index(
        op.f("ix_articulo_sentencia_sentencia_id"), "articulo_sentencia", ["sentencia_id"]
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_articulo_sentencia_sentencia_id"), table_name="articulo_sentencia")
    op.drop_table("articulo_sentencia")
    op.drop_table("sentencia_tc")
