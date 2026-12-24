"""Clase del descarte, enum."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f22225ae0fce"
down_revision: str | Sequence[str] | None = "002f01543c40"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CATEGORIES = ("indice", "perdida", "sin_clasificar")


def upgrade() -> None:
    op.alter_column(
        "descarte_por_choque",
        "clase",
        existing_type=sa.VARCHAR(length=16),
        type_=sa.Enum(*CATEGORIES, name="clasededescarte", native_enum=False, length=32),
        existing_nullable=False,
    )


def downgrade() -> None:
    op.alter_column(
        "descarte_por_choque",
        "clase",
        existing_type=sa.Enum(*CATEGORIES, name="clasededescarte", native_enum=False, length=32),
        type_=sa.VARCHAR(length=16),
        existing_nullable=False,
    )
