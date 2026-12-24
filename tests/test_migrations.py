from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import text as sql_text

from leyes_pe.db.models import VECTOR_DIMENSIONS, Article, ArticleEmbedding, Law

ROOT = Path(__file__).resolve().parent.parent
MIGRATION_PATH = (
    ROOT / "migrations" / "versions" / "3e49ccddbce2_fingerprint_of_the_embedded_text.py"
)
MODEL = "modelo-de-prueba/solo"


def _migration():
    module_spec = importlib.util.spec_from_file_location("migracion_3e49ccddbce2", MIGRATION_PATH)
    assert module_spec is not None and module_spec.loader is not None, (
        f"no se pudo cargar {MIGRATION_PATH}"
    )
    module = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(module)
    return module


def test_the_backfill_over_stored_vectors_does_not_authorize_itself():
    module = _migration()

    with pytest.raises(RuntimeError) as error:
        module.backfill_authorization(55717, None)

    assert "55717" in str(error.value)
    assert module.ASSERTION_FLAG in str(error.value)


def test_a_flag_that_is_not_the_assertion_does_not_authorize_either():
    module = _migration()

    for value in ["", "0", "true", "si"]:
        with pytest.raises(RuntimeError):
            module.backfill_authorization(55717, value)


def test_on_an_empty_table_the_backfill_asserts_nothing():
    module = _migration()

    line = module.backfill_authorization(0, None)

    assert "AFIRMANDO" not in line
    assert "vacia" in line


def test_the_explicit_assertion_says_how_many_rows_it_asserts():
    module = _migration()

    line = module.backfill_authorization(55717, "1")

    assert "AFIRMANDO" in line
    assert "55717" in line
    assert "leyes embeber" in line


def _row_with_vector(session) -> Article:
    law = Law(kind="LEY", number="1", summary="Una ley")
    session.add(law)
    session.flush()
    article = Article(law_id=law.id, number="1", text="El que mata a otro.")
    session.add(article)
    session.flush()
    vector = [0.0] * VECTOR_DIMENSIONS
    vector[0] = 1.0
    session.add(
        ArticleEmbedding(
            article_id=article.id,
            model=MODEL,
            vector=vector,
            text_fingerprint="0" * 64,
        )
    )
    session.flush()
    session.execute(sql_text("ALTER TABLE articulo_embedding DROP COLUMN huella_texto"))
    session.flush()
    return article


def _running_the_migration(session):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    context_text = MigrationContext.configure(connection=session.connection())
    return Operations.context(context_text)


def test_the_upgrade_does_not_declare_fresh_vectors_nobody_recomputed(session, monkeypatch):
    module = _migration()
    _row_with_vector(session)
    monkeypatch.delenv(module.ASSERTION_FLAG, raising=False)

    with _running_the_migration(session), pytest.raises(RuntimeError) as error:
        module.upgrade()

    assert module.ASSERTION_FLAG in str(error.value)


def test_when_it_asserts_it_says_so_and_how_many_rows(session, monkeypatch, capsys):
    module = _migration()
    _row_with_vector(session)
    monkeypatch.setenv(module.ASSERTION_FLAG, "1")

    with _running_the_migration(session):
        module.upgrade()

    output = capsys.readouterr().out
    assert "AFIRMANDO" in output
    assert MODEL in output
    assert "1 fila" in output
