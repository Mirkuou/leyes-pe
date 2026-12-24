"""Avisa de cada etapa de una consulta."""

from typing import Protocol

from leyes_pe.db.models import Article
from leyes_pe.engine.models import QueryMode


class Observer(Protocol):
    def stage(self, name: str, **data) -> None: ...

    def articles(self, articles: list[Article], mode: QueryMode) -> None: ...


class NullObserver:
    def stage(self, name: str, **data) -> None: ...
    def articles(self, articles: list[Article], mode: QueryMode) -> None: ...
