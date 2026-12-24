from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from leyes_pe.config import Config


class Base(DeclarativeBase):
    pass


def create_engine_for(config: Config | None = None):
    config = config or Config()
    return create_engine(config.database_url, echo=False)


def create_session_factory(engine):
    return sessionmaker(bind=engine, expire_on_commit=False)
