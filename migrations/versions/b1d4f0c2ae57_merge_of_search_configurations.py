"""Union de configuraciones de busqueda."""

from collections.abc import Sequence

from alembic import op

revision: str = "b1d4f0c2ae57"
down_revision: str | Sequence[str] | None = "6a973523fb28"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EXPRESSION_OF_THIS_REVISION = (
    "to_tsvector('spanish', texto) || to_tsvector('espanol_sin_tildes', texto)"
)

PREVIOUS_EXPRESSION = "to_tsvector('espanol_sin_tildes', texto)"


def upgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_articulo_texto_gin")
    op.execute(
        "CREATE INDEX ix_articulo_texto_gin "
        f"ON articulo USING GIN (({EXPRESSION_OF_THIS_REVISION}))"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_articulo_texto_gin")
    op.execute(
        f"CREATE INDEX ix_articulo_texto_gin ON articulo USING GIN (({PREVIOUS_EXPRESSION}))"
    )
