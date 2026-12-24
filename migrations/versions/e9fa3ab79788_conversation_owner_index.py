"""El indice del dueno de la conversacion."""

from collections.abc import Sequence

from alembic import op

revision: str = "e9fa3ab79788"
down_revision: str | Sequence[str] | None = "bfc24a2ed2a5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_conversacion_usuario_id", "conversacion", ["usuario_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_conversacion_usuario_id", table_name="conversacion")
