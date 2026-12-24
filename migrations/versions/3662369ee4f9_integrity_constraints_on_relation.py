"""Constraints de integridad en relacion."""

from collections.abc import Sequence

from alembic import op

revision: str = "3662369ee4f9"
down_revision: str | Sequence[str] | None = "375619c20481"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("DELETE FROM relacion WHERE origen_articulo_id = destino_articulo_id")
    op.execute(
        """
        DELETE FROM relacion a
        USING relacion b
        WHERE a.id > b.id
          AND a.origen_articulo_id = b.origen_articulo_id
          AND a.destino_articulo_id = b.destino_articulo_id
          AND a.tipo = b.tipo
        """
    )
    op.create_unique_constraint(
        "uq_relacion_origen_destino_tipo",
        "relacion",
        ["origen_articulo_id", "destino_articulo_id", "tipo"],
    )
    op.create_check_constraint(
        "ck_relacion_sin_autorreferencia",
        "relacion",
        "origen_articulo_id <> destino_articulo_id",
    )


def downgrade() -> None:
    op.drop_constraint("ck_relacion_sin_autorreferencia", "relacion", type_="check")
    op.drop_constraint("uq_relacion_origen_destino_tipo", "relacion", type_="unique")
