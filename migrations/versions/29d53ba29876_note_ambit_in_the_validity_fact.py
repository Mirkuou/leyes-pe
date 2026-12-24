"""Ambito de la nota en el hecho de vigencia."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "29d53ba29876"
down_revision: str | Sequence[str] | None = "7bc6f6ad87eb"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("DELETE FROM hecho_vigencia")
    op.add_column("hecho_vigencia", sa.Column("ambito", sa.String(length=64), nullable=False))


def downgrade() -> None:
    op.drop_column("hecho_vigencia", "ambito")
