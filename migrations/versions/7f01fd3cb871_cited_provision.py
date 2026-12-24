"""Disposicion citada."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "7f01fd3cb871"
down_revision: str | Sequence[str] | None = "74320db69f3c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "disposicion_citada",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("norma_id", sa.Integer(), nullable=False),
        sa.Column("numero_citado", sa.String(length=32), nullable=False),
        sa.Column("texto", sa.Text(), nullable=False),
        sa.Column("epigrafe", sa.String(length=256), nullable=True),
        sa.Column("jerarquia", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("orden", sa.Integer(), nullable=False),
        sa.Column("procedencia", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("parcial", sa.Boolean(), nullable=False),
        sa.Column("norma_de_origen_id", sa.Integer(), nullable=True),
        sa.Column("origen_tipo", sa.String(length=64), nullable=True),
        sa.Column("origen_numero", sa.String(length=32), nullable=True),
        sa.CheckConstraint(
            "(origen_tipo IS NULL) = (origen_numero IS NULL)",
            name="ck_citada_origen_textual_completo",
        ),
        sa.CheckConstraint(
            "NOT (norma_de_origen_id IS NOT NULL AND origen_tipo IS NOT NULL)",
            name="ck_citada_origen_excluyente",
        ),
        sa.ForeignKeyConstraint(["norma_de_origen_id"], ["norma.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["norma_id"], ["norma.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_citada_norma", "disposicion_citada", ["norma_id"], unique=False)
    op.create_index("ix_citada_origen", "disposicion_citada", ["norma_de_origen_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_citada_origen", table_name="disposicion_citada")
    op.drop_index("ix_citada_norma", table_name="disposicion_citada")
    op.drop_table("disposicion_citada")
