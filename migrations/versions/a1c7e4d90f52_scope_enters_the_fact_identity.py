"""El alcance entra en la identidad del hecho de vigencia."""

from collections.abc import Sequence

from alembic import op

revision: str = "a1c7e4d90f52"
down_revision: str | Sequence[str] | None = "3e49ccddbce2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_COLUMNS = (
    "articulo_id",
    "accion",
    "alcance",
    "norma_origen_tipo",
    "norma_origen_numero",
    "fecha",
)

OLD_COLUMNS = (
    "articulo_id",
    "accion",
    "norma_origen_tipo",
    "norma_origen_numero",
    "fecha",
)


def _recreate(columns: Sequence[str]) -> None:
    op.execute("ALTER TABLE hecho_vigencia DROP CONSTRAINT uq_hecho_identidad")
    op.execute(
        "ALTER TABLE hecho_vigencia ADD CONSTRAINT uq_hecho_identidad "
        f"UNIQUE NULLS NOT DISTINCT ({', '.join(columns)})"
    )


def upgrade() -> None:
    _recreate(NEW_COLUMNS)


def downgrade() -> None:
    _recreate(OLD_COLUMNS)
