"""Tokens y tiempo de cada llamada al modelo."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field, replace

# Una llamada nueva al modelo necesita su etapa aquí, o no se cobra.
STAGES = ("expandir", "redactar", "juzgar", "reformular")


@dataclass(frozen=True)
class LlmCall:
    stage: str
    model: str
    input_tokens: int
    output_tokens: int
    seconds: float
    error: str | None = None
    out_of_vocabulary: bool = False


@dataclass
class StageSummary:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0
    failed: int = 0
    out_of_vocabulary: int = 0


@dataclass
class Telemetry:
    calls: list[LlmCall] = field(default_factory=list)
    _latch: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def register(self, call_made: LlmCall) -> None:
        with self._latch:
            self.calls.append(call_made)

    def mark_out_of_vocabulary(self) -> None:
        with self._latch:
            if not self.calls:
                return
            last_row = self.calls[-1]
            self.calls[-1] = replace(last_row, out_of_vocabulary=True)

    @property
    def failed(self) -> int:
        return sum(1 for ll in self.calls if ll.error is not None)

    @property
    def out_of_vocabulary(self) -> int:
        return sum(1 for ll in self.calls if ll.out_of_vocabulary)

    def by_stage(self) -> dict[str, StageSummary]:
        summary_report: dict[str, StageSummary] = {}
        for call_made in self.calls:
            bucket = summary_report.setdefault(call_made.stage, StageSummary())
            bucket.calls += 1
            bucket.input_tokens += call_made.input_tokens
            bucket.output_tokens += call_made.output_tokens
            bucket.seconds += call_made.seconds
            bucket.failed += call_made.error is not None
            bucket.out_of_vocabulary += call_made.out_of_vocabulary
        return summary_report

    def empty_out(self) -> list[LlmCall]:
        with self._latch:
            noted, self.calls = self.calls, []
        return noted
