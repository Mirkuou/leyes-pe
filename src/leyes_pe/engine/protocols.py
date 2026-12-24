"""Lo que el motor pide al modelo, sin saber qué proveedor hay detrás."""

from typing import Protocol

from leyes_pe.db.models import Article
from leyes_pe.engine.models import Expansion, FailedCitation, Verdict


class Writer(Protocol):
    def compose(
        self,
        query: str,
        articles: list[Article],
        failures: list[FailedCitation] | None = None,
    ) -> str: ...


class Judge(Protocol):
    def expand(self, query: str) -> Expansion: ...

    def supports(self, assertion: str, article: Article) -> Verdict: ...

    def rewrite(self, question: str, history: list[tuple[str, str]]) -> str: ...
