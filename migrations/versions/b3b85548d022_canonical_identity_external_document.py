"""Identidad canonica: documento externo y fecha de consolidacion."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b3b85548d022"
down_revision: str | Sequence[str] | None = "b1d4f0c2ae57"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("norma", "id_norma_externo", new_column_name="id_documento_externo")
    op.execute("ALTER INDEX ix_norma_id_norma_externo RENAME TO ix_norma_id_documento_externo")
    op.add_column("norma", sa.Column("fecha_consolidacion", sa.Date(), nullable=True))


def downgrade() -> None:
    op.drop_column("norma", "fecha_consolidacion")
    op.execute("ALTER INDEX ix_norma_id_documento_externo RENAME TO ix_norma_id_norma_externo")
    op.alter_column("norma", "id_documento_externo", new_column_name="id_norma_externo")
