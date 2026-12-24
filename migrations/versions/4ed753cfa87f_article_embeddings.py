"""Embeddings de articulo."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision: str = "4ed753cfa87f"
down_revision: str | Sequence[str] | None = "b3b85548d022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DIMENSIONS = 1024


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "articulo_embedding",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("articulo_id", sa.Integer(), nullable=False),
        sa.Column("modelo", sa.String(length=64), nullable=False),
        sa.Column("vector", Vector(dim=DIMENSIONS), nullable=False),
        sa.ForeignKeyConstraint(["articulo_id"], ["articulo.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("articulo_id", "modelo", name="uq_embedding_articulo_modelo"),
    )
    op.create_index(
        op.f("ix_articulo_embedding_articulo_id"),
        "articulo_embedding",
        ["articulo_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_articulo_embedding_articulo_id"), table_name="articulo_embedding")
    op.drop_table("articulo_embedding")
