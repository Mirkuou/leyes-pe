"""Epigrafe del articulo."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "74320db69f3c"
down_revision: str | Sequence[str] | None = "a1c7e4d90f52"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NON_EMPTY_CONSTRAINT = "ck_articulo_epigrafe_no_vacio"


def upgrade() -> None:
    op.add_column("articulo", sa.Column("epigrafe", sa.String(256), nullable=True))
    op.create_check_constraint(
        NON_EMPTY_CONSTRAINT,
        "articulo",
        "epigrafe IS NULL OR btrim(epigrafe) <> ''",
    )


def downgrade() -> None:
    op.drop_constraint(NON_EMPTY_CONSTRAINT, "articulo", type_="check")
    op.drop_column("articulo", "epigrafe")
