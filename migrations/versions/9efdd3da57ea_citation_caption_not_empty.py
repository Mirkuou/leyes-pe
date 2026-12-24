"""Epigrafe de la cita no vacio."""

from collections.abc import Sequence

from alembic import op

revision: str = "9efdd3da57ea"
down_revision: str | Sequence[str] | None = "7f01fd3cb871"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NON_EMPTY_CONSTRAINT = "ck_citada_epigrafe_no_vacio"


def upgrade() -> None:
    op.create_check_constraint(
        NON_EMPTY_CONSTRAINT,
        "disposicion_citada",
        "epigrafe IS NULL OR btrim(epigrafe) <> ''",
    )


def downgrade() -> None:
    op.drop_constraint(NON_EMPTY_CONSTRAINT, "disposicion_citada", type_="check")
