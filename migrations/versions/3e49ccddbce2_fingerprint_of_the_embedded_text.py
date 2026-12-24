"""Huella del texto embebido en articulo_embedding."""

import os
from collections.abc import Sequence
from types import SimpleNamespace

import sqlalchemy as sa
from alembic import op

revision: str = "3e49ccddbce2"
down_revision: str | Sequence[str] | None = "29d53ba29876"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BATCH = 2000

ASSERTION_FLAG = "LEYES_HUELLA_AFIRMADA"
ASSERTION = "1"


def backfill_authorization(rows_with_vector: int, flag: str | None) -> str:
    if not rows_with_vector:
        return (
            "`articulo_embedding` esta vacia: no hay ningun vector sobre el que afirmar "
            "nada. Las filas que se escriban a partir de ahora llevaran la huella del "
            "texto que las produjo."
        )
    if flag != ASSERTION:
        raise RuntimeError(
            f"`articulo_embedding` ya tiene {rows_with_vector} filas y esta migracion iba a "
            "escribirles la huella del texto de HOY. Eso AFIRMA que cada uno de esos "
            "vectores salio de ese texto, y la migracion no lo comprueba: comprobarlo es "
            "reembeber el corpus (2,2 h con BGE-M3).\n"
            "Si la afirmacion es falsa para una fila, no queda ningun camino por el que "
            "salga a la luz: `census_pending` la ve al dia, `leyes embeber` no la "
            "recalcula nunca y `leyes doctor` dice «0 vectores caducados» para siempre, "
            "mientras la mitad vectorial de la busqueda responde sobre una redaccion que "
            "ya no existe. Ya ha pasado.\n"
            "  - Si SABES que esos vectores son los del texto de hoy (acabas de embeber y "
            f"nadie ha reingerido desde entonces): {ASSERTION_FLAG}={ASSERTION}.\n"
            "  - Si no lo sabes: `DELETE FROM articulo_embedding`, migra, y `leyes embeber`. "
            "Es la unica forma de saberlo en vez de afirmarlo."
        )
    return (
        "AFIRMANDO que los vectores ya guardados son los del texto de hoy: "
        f"{rows_with_vector} filas de `articulo_embedding`, por "
        f"{ASSERTION_FLAG}={ASSERTION}. Nadie lo ha comprobado. Si has reingerido sin "
        "reembeber DESPUES de esto, `leyes embeber` lo vera; si fue ANTES, esta huella lo "
        "tapa y hay que borrar las filas y volver a `leyes embeber`."
    )


def _fingerprints_by_article(connection, variant) -> dict[int, str]:
    from leyes_pe.retrieval.embeddings import embedded_fingerprint

    laws = {
        row.id: SimpleNamespace(kind=row.kind, number=row.number, summary=row.summary)
        for row in connection.execute(
            sa.text(
                "SELECT DISTINCT n.id, n.tipo AS kind, n.numero AS number, n.sumilla AS summary "
                "FROM norma n JOIN articulo a ON a.norma_id = n.id"
            )
        )
    }
    fingerprints: dict[int, str] = {}
    for row in connection.execute(
        sa.text(
            "SELECT id, norma_id AS law_id, numero AS number, texto AS text, jerarquia AS hierarchy FROM articulo"
        )
    ):
        article = SimpleNamespace(
            id=row.id,
            number=row.number,
            text=row.text,
            hierarchy=row.hierarchy,
            caption=None,
            law=laws[row.law_id],
        )
        fingerprints[row.id] = embedded_fingerprint(article, variant)
    return fingerprints


def upgrade() -> None:
    from leyes_pe.retrieval.embeddings import key_variant

    connection = op.get_bind()
    print(
        backfill_authorization(
            connection.execute(sa.text("SELECT count(*) FROM articulo_embedding")).scalar_one(),
            os.environ.get(ASSERTION_FLAG),
        )
    )

    op.add_column(
        "articulo_embedding", sa.Column("huella_texto", sa.String(length=64), nullable=True)
    )

    models = [
        row.model
        for row in connection.execute(
            sa.text("SELECT DISTINCT modelo AS model FROM articulo_embedding")
        )
    ]
    for model in models:
        variant = key_variant(model)
        if variant is None:
            raise RuntimeError(
                f"`articulo_embedding` tiene filas del modelo {model!r}, cuya variante no "
                "reconoce `key_variant`. No se puede calcular su huella sin saber qué "
                "texto se embebió. Borra esas filas o añade la variante antes de migrar."
            )
        fingerprints = _fingerprints_by_article(connection, variant)
        parameter_values = [
            {"huella": fingerprint, "articulo": article_id, "modelo": model}
            for article_id, fingerprint in fingerprints.items()
        ]
        for beginning in range(0, len(parameter_values), BATCH):
            connection.execute(
                sa.text(
                    "UPDATE articulo_embedding SET huella_texto = :huella "
                    "WHERE articulo_id = :articulo AND modelo = :modelo"
                ),
                parameter_values[beginning : beginning + BATCH],
            )
        written = connection.execute(
            sa.text(
                "SELECT count(*) FROM articulo_embedding "
                "WHERE modelo = :modelo AND huella_texto IS NOT NULL"
            ),
            {"modelo": model},
        ).scalar_one()
        print(f"  {model}: {written} filas con huella escrita")

    orphans = connection.execute(
        sa.text("SELECT count(*) FROM articulo_embedding WHERE huella_texto IS NULL")
    ).scalar()
    if orphans:
        raise RuntimeError(
            f"{orphans} filas de `articulo_embedding` se han quedado sin huella. "
            "Su `articulo_id` no existe en `articulo`, lo que no debería poder pasar con "
            "`articulo_embedding_articulo_id_fkey` puesta."
        )

    op.alter_column("articulo_embedding", "huella_texto", nullable=False)


def downgrade() -> None:
    op.drop_column("articulo_embedding", "huella_texto")
