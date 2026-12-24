"""El recibo del cargo, en el esquema."""

from collections.abc import Sequence

from alembic import op

revision: str = "b1d908090cc8"
down_revision: str | Sequence[str] | None = "18a7b86374d1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CONDITION = "(registro_consulta_id IS NULL) = (tipo = 'deposito')"


def upgrade() -> None:
    op.create_check_constraint("ck_movimiento_recibo_solo_en_cargos", "movimiento", CONDITION)


def downgrade() -> None:
    op.drop_constraint("ck_movimiento_recibo_solo_en_cargos", "movimiento", type_="check")
