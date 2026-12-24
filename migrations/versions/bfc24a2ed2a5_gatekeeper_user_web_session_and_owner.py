"""El portero: usuario, sesion web y el dueno."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "bfc24a2ed2a5"
down_revision: str | Sequence[str] | None = "4c680a3ac422"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "usuario",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("google_sub", sa.String(length=64), nullable=False),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("nombre", sa.Text(), nullable=False),
        sa.Column("foto_url", sa.Text(), nullable=True),
        sa.Column(
            "creado_en",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("ultimo_acceso_en", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("google_sub"),
    )
    op.create_table(
        "sesion_web",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("usuario_id", sa.Integer(), nullable=False),
        sa.Column(
            "creada_en",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expira_en", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revocada_en", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["usuario_id"], ["usuario.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
    )
    op.add_column("conversacion", sa.Column("usuario_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "conversacion_usuario_id_fkey",
        "conversacion",
        "usuario",
        ["usuario_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.add_column("registro_consulta", sa.Column("usuario_id", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("registro_consulta", "usuario_id")
    op.drop_constraint("conversacion_usuario_id_fkey", "conversacion", type_="foreignkey")
    op.drop_column("conversacion", "usuario_id")
    op.drop_table("sesion_web")
    op.drop_table("usuario")
