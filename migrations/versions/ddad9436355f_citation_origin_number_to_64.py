"""Numero de origen de la cita a 64."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "ddad9436355f"
down_revision: str | Sequence[str] | None = "9efdd3da57ea"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "disposicion_citada",
        "origen_numero",
        existing_type=sa.VARCHAR(length=32),
        type_=sa.String(length=64),
        existing_nullable=True,
    )


def downgrade() -> None:
    op.alter_column(
        "disposicion_citada",
        "origen_numero",
        existing_type=sa.String(length=64),
        type_=sa.VARCHAR(length=32),
        existing_nullable=True,
    )
