"""Tokens por consulta."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "4c680a3ac422"
down_revision: str | Sequence[str] | None = "4c22e22f7c38"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "registro_consulta",
        sa.Column("tokens_entrada", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "registro_consulta",
        sa.Column("tokens_salida", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "registro_consulta",
        sa.Column(
            "tokens_por_etapa",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="{}",
        ),
    )
    op.alter_column("registro_consulta", "tokens_entrada", server_default=None)
    op.alter_column("registro_consulta", "tokens_salida", server_default=None)
    op.alter_column("registro_consulta", "tokens_por_etapa", server_default=None)


def downgrade() -> None:
    op.drop_column("registro_consulta", "tokens_por_etapa")
    op.drop_column("registro_consulta", "tokens_salida")
    op.drop_column("registro_consulta", "tokens_entrada")
