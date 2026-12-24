"""Las marcas de tiempo, con zona."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "4c22e22f7c38"
down_revision: str | Sequence[str] | None = "06c5f42bfb5f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MARKS = (
    ("conversacion", "creada_en"),
    ("registro_consulta", "creado_en"),
    ("turno", "creado_en"),
)


def upgrade() -> None:
    for table, column in MARKS:
        op.alter_column(
            table,
            column,
            existing_type=postgresql.TIMESTAMP(),
            type_=sa.DateTime(timezone=True),
            existing_nullable=False,
            existing_server_default=sa.text("now()"),
        )


def downgrade() -> None:
    for table, column in reversed(MARKS):
        op.alter_column(
            table,
            column,
            existing_type=sa.DateTime(timezone=True),
            type_=postgresql.TIMESTAMP(),
            existing_nullable=False,
            existing_server_default=sa.text("now()"),
        )
