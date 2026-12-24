"""Descarte por choque."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "002f01543c40"
down_revision: str | Sequence[str] | None = "3d8a5476f9af"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "descarte_por_choque",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("norma_id", sa.Integer(), nullable=False),
        sa.Column("numero", sa.String(length=32), nullable=False),
        sa.Column("texto", sa.Text(), nullable=False),
        sa.Column("jerarquia", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("orden", sa.Integer(), nullable=False),
        sa.Column("epigrafe", sa.String(length=256), nullable=True),
        sa.Column("clase", sa.String(length=16), nullable=False),
        sa.Column("criterio", sa.String(length=64), nullable=False),
        sa.CheckConstraint(
            "epigrafe IS NULL OR btrim(epigrafe) <> ''",
            name="ck_descarte_epigrafe_no_vacio",
        ),
        sa.ForeignKeyConstraint(["norma_id"], ["norma.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_descarte_norma", "descarte_por_choque", ["norma_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_descarte_norma", table_name="descarte_por_choque")
    op.drop_table("descarte_por_choque")
