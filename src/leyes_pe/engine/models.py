"""Los tipos que devuelve el motor."""

from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from typing import ClassVar

from leyes_pe.db.models import Article, ValidityFact


class QueryMode(StrEnum):
    EXACT = "exacta"
    TECHNICAL = "tecnica"
    NATURAL = "natural"


class Verdict(StrEnum):
    SUPPORTS = "sostiene"
    DOES_NOT_SUPPORT = "no_sostiene"
    WITHOUT_VERDICT = "sin_veredicto"


@dataclass(frozen=True)
class Expansion:
    terms: list[str] = field(default_factory=list)
    subquestions: list[str] = field(default_factory=list)


PROMULGATION_PREFIX = "PROM"

ANNEX_PREFIX = "ANX"

WHOSE_IS_THE_PROMULGATION = {
    "DECRETO SUPREMO": "del decreto aprobatorio",
    "RESOLUCION": "de la resolución aprobatoria",
}


class FailureReason(StrEnum):
    NOT_RETRIEVED = "no_recuperada"
    NOT_SUPPORTED = "no_sostenida"
    JUDGE_WITHOUT_VERDICT = "juez_sin_veredicto"


@dataclass(frozen=True)
class Citation:
    mark: int
    article: Article
    verdict: Verdict
    assertion: str

    @property
    def reference(self) -> str:
        law = self.article.law
        number = self.article.number
        prefix, _, rest = number.partition("-")
        if prefix == PROMULGATION_PREFIX and rest:
            whose = next(
                (
                    who
                    for kind, who in WHOSE_IS_THE_PROMULGATION.items()
                    if law.kind.startswith(kind)
                ),
                "cláusula promulgatoria",
            )
            return f"{law.kind} {law.number}, art. {rest} ({whose})"
        if prefix == ANNEX_PREFIX and rest:
            return f"{law.kind} {law.number}, art. {rest} (del anexo)"
        return f"{law.kind} {law.number}, art. {number}"

    @property
    def status(self) -> str:
        return str(self.article.status)


@dataclass(frozen=True)
class FailedCitation:
    mark: int
    reason: FailureReason
    assertion: str
    article: Article | None = None


class RepealProvenance(StrEnum):
    EDITOR_NOTE = "nota_del_editor"
    REPEALING_CLAUSE = "clausula_derogatoria"
    NOT_ON_RECORD = "sin_constancia"


@dataclass(frozen=True)
class EditorNote:
    fact: ValidityFact

    provenance: ClassVar[RepealProvenance] = RepealProvenance.EDITOR_NOTE

    @property
    def repealing_law(self) -> str:
        return f"{self.fact.source_law_kind} {self.fact.source_law_number}"

    @property
    def date_value(self) -> date | None:
        return self.fact.date_value

    @property
    def text(self) -> str:
        return self.fact.note_text


@dataclass(frozen=True)
class RepealingClause:
    article: Article
    date_value: date | None

    provenance: ClassVar[RepealProvenance] = RepealProvenance.REPEALING_CLAUSE

    @property
    def repealing_law(self) -> str:
        return f"{self.article.law.kind} {self.article.law.number}"


@dataclass(frozen=True)
class RepealNotice:
    article: Article
    evidence: EditorNote | RepealingClause | None

    @property
    def provenance(self) -> RepealProvenance:
        if self.evidence is None:
            return RepealProvenance.NOT_ON_RECORD
        return self.evidence.provenance

    @property
    def repealing_law(self) -> str | None:
        return None if self.evidence is None else self.evidence.repealing_law

    @property
    def date_value(self) -> date | None:
        return None if self.evidence is None else self.evidence.date_value

    @property
    def note(self) -> str | None:
        return self.evidence.text if isinstance(self.evidence, EditorNote) else None


@dataclass(frozen=True)
class Answer:
    text: str | None
    citations: list[Citation]
    retrieved_articles: list[Article]
    failed: list[FailedCitation]
    mode: QueryMode
    expanded_terms: list[str]
    retries: int
    repeal: RepealNotice | None = None
    subquestions: list[str] = field(default_factory=list)

    @property
    def has_answer(self) -> bool:
        return self.text is not None
