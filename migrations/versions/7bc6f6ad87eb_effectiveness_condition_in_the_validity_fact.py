"""Condicion de eficacia en el hecho de vigencia."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "7bc6f6ad87eb"
down_revision: str | Sequence[str] | None = "f65bea54e4cb"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("hecho_vigencia", sa.Column("condicion", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("hecho_vigencia", "condicion")
