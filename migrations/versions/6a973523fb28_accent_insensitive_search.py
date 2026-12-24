"""Busqueda insensible a tildes con unaccent."""

from collections.abc import Sequence

from alembic import op

revision: str = "6a973523fb28"
down_revision: str | Sequence[str] | None = "3662369ee4f9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS unaccent")
    op.execute("CREATE TEXT SEARCH CONFIGURATION espanol_sin_tildes (COPY = spanish)")
    op.execute(
        "ALTER TEXT SEARCH CONFIGURATION espanol_sin_tildes "
        "ALTER MAPPING FOR hword, hword_part, word "
        "WITH unaccent, spanish_stem"
    )


def downgrade() -> None:
    op.execute("DROP TEXT SEARCH CONFIGURATION IF EXISTS espanol_sin_tildes")
    op.execute("DROP EXTENSION IF EXISTS unaccent")
