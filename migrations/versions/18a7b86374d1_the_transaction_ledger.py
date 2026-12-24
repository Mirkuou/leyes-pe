"""El libro de movimientos."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "18a7b86374d1"
down_revision: str | Sequence[str] | None = "e9fa3ab79788"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "movimiento",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("usuario_id", sa.Integer(), nullable=False),
        sa.Column("tipo", sa.String(length=16), nullable=False),
        sa.Column("monto_micros", sa.Integer(), nullable=False),
        sa.Column("detalle", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("registro_consulta_id", sa.Integer(), nullable=True),
        sa.Column(
            "creado_en",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(tipo = 'deposito' AND monto_micros > 0) OR (tipo = 'cargo' AND monto_micros < 0)",
            name="ck_movimiento_monto_coherente_con_tipo",
        ),
        sa.CheckConstraint("tipo IN ('deposito', 'cargo')", name="ck_movimiento_tipo"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_movimiento_usuario_id", "movimiento", ["usuario_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_movimiento_usuario_id", table_name="movimiento")
    op.drop_table("movimiento")
