"""Base de pruebas: se borra entera al empezar."""

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from leyes_pe.config import Config
from leyes_pe.db.base import Base


@pytest.fixture(scope="session")
def engine():
    config = Config()
    if not config.test_database_url:
        pytest.fail(
            "TEST_DATABASE_URL no está configurada. Copia .env.example a .env "
            "y apúntala a la base de datos de test."
        )
    if config.test_database_url == config.database_url:
        pytest.fail(
            "TEST_DATABASE_URL apunta a la misma base que DATABASE_URL. "
            "La fixture borra el esquema completo: apúntala a una base de test separada."
        )
    engine = create_engine(config.test_database_url)
    with engine.begin() as connection:
        connection.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        connection.execute(text("CREATE SCHEMA public"))
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS unaccent"))
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        connection.execute(
            text("CREATE TEXT SEARCH CONFIGURATION espanol_sin_tildes (COPY = spanish)")
        )
        connection.execute(
            text(
                "ALTER TEXT SEARCH CONFIGURATION espanol_sin_tildes "
                "ALTER MAPPING FOR hword, hword_part, word "
                "WITH unaccent, spanish_stem"
            )
        )
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture
# Cada prueba deshace sus cambios.
def session(engine):
    connection = engine.connect()
    transaction = connection.begin()
    Session = sessionmaker(bind=connection, join_transaction_mode="create_savepoint")
    s = Session()
    yield s
    s.close()
    transaction.rollback()
    connection.close()
