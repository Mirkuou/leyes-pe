"""Extrae las citas del texto y las comprueba."""

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from leyes_pe.db.models import Article
from leyes_pe.engine.models import Citation, FailedCitation, FailureReason, Verdict
from leyes_pe.engine.protocols import Judge

PATTERN_MARK = re.compile(r"\[(\d{1,2})\]")

PATTERN_MARK_WITH_GAP = re.compile(r"[ \t]*\[\d{1,2}\][ \t]*")

PLACEHOLDERS = r"(?:[*_#>]+|[-–—+])"

EMPHASIS = r"[*`]+"
PATTERN_EMPHASIS = re.compile(EMPHASIS)

PATTERN_END_OF_SENTENCE = re.compile(
    rf"(\w*)([.;:])(?:{EMPHASIS})?\s+(?:{PLACEHOLDERS}[ \t]*)*(?=[«\"'“‘(]?[A-ZÁÉÍÓÚÑ¿])"
)

PATTERN_LINE_BREAK = re.compile(rf"\n[ \t]*(?:(?:{PLACEHOLDERS}|\d+[.)])[ \t]*)*")

PATTERN_FINAL_SIGN = re.compile(r"[.;:!?](?=\s*$)")

PATTERN_EXTRA_IN_FRONT = re.compile(rf"^(?:[\s.;:,]|{PLACEHOLDERS})+")

DANGLING_WORDS = frozenset(
    {
        "el",
        "la",
        "los",
        "las",
        "un",
        "una",
        "unos",
        "unas",
        "lo",
        "del",
        "al",
        "de",
        "en",
        "con",
        "para",
        "por",
        "sobre",
        "según",
        "segun",
        "ante",
        "tras",
        "entre",
        "hacia",
        "hasta",
        "desde",
        "sin",
        "y",
        "e",
        "o",
        "u",
        "ni",
        "que",
        "como",
        "cuando",
        "donde",
        "cuyo",
        "cuya",
        "su",
        "sus",
        "este",
        "esta",
        "estos",
        "estas",
        "ese",
        "esa",
        "esos",
        "esas",
        "dicho",
        "dicha",
        "dichos",
        "dichas",
        "mismo",
        "misma",
        "artículo",
        "articulo",
        "artículos",
        "articulos",
        "numeral",
        "numerales",
        "inciso",
        "incisos",
        "literal",
        "literales",
        "párrafo",
        "parrafo",
        "capítulo",
        "capitulo",
        "título",
        "titulo",
    }
)

PATTERN_WORDS = re.compile(r"\w+", re.UNICODE)

# Llevan punto y no terminan la frase.
ABBREVIATIONS = frozenset(
    {
        "art",
        "arts",
        "inc",
        "incs",
        "num",
        "nums",
        "lit",
        "cap",
        "caps",
        "tit",
        "tít",
        "parr",
        "párr",
        "pag",
        "pág",
        "ss",
        "sgtes",
    }
)

PARALLEL_JUDGES = 8


def _closes_sentence(chunk: str, cut: re.Match[str]) -> bool:
    word, sign_mark = cut.group(1), cut.group(2)

    if sign_mark != ".":
        return True
    if not word:
        return True
    if len(word) == 1:
        return False
    if word.isdigit():
        in_front = chunk[: cut.start(1)].rstrip()
        return bool(in_front) and in_front[-1] not in ".;:"
    return word.lower() not in ABBREVIATIONS


def _supports_itself(assertion: str) -> bool:
    words = PATTERN_WORDS.findall(assertion.lower())
    return bool(words) and words[-1] not in DANGLING_WORDS


def _clean(chunk: str) -> str:
    return PATTERN_EXTRA_IN_FRONT.sub("", PATTERN_EMPHASIS.sub("", chunk)).strip()


def _end_of_the_sentence(text: str, since: int) -> int:
    tail = text[since:]
    caps = [len(tail)]
    for cut in PATTERN_END_OF_SENTENCE.finditer(tail):
        if _closes_sentence(tail, cut):
            caps.append(cut.start(2))
            break
    final_sign = PATTERN_FINAL_SIGN.search(tail)
    if final_sign:
        caps.append(final_sign.start())
    jump = PATTERN_LINE_BREAK.search(tail)
    if jump:
        caps.append(jump.start())
    return since + min(caps)


def assertion_of(text: str, mark_start: int, mark_end: int, previous_start: int) -> str:
    chunk = text[previous_start:mark_start]
    cuts = [c for c in PATTERN_END_OF_SENTENCE.finditer(chunk) if _closes_sentence(chunk, c)]
    if cuts:
        chunk = chunk[cuts[-1].end() :]
    jumps = list(PATTERN_LINE_BREAK.finditer(chunk))
    if jumps:
        chunk = chunk[jumps[-1].end() :]

    left_side = _clean(PATTERN_MARK_WITH_GAP.sub(" ", chunk))
    if _supports_itself(left_side):
        return left_side

    tail = text[mark_end : _end_of_the_sentence(text, mark_end)]
    right_side = PATTERN_MARK_WITH_GAP.sub(" ", tail).strip()
    return _clean(f"{left_side} {right_side}".strip())


def verify_mechanically(
    text: str, articles: list[Article]
) -> tuple[list[Citation], list[FailedCitation]]:
    citations: list[Citation] = []
    failed: list[FailedCitation] = []
    previous = 0
    last_assertion = ""

    for match in PATTERN_MARK.finditer(text):
        mark = int(match.group(1))
        assertion = assertion_of(text, match.start(), match.end(), previous)
        previous = match.end()

        if not any(c.isalnum() for c in assertion):
            assertion = last_assertion
        last_assertion = assertion

        # Sin el `1 <=`, [0] leería el último artículo.
        if not 1 <= mark <= len(articles):
            failed.append(
                FailedCitation(
                    mark=mark,
                    reason=FailureReason.NOT_RETRIEVED,
                    assertion=assertion,
                    article=None,
                )
            )
            continue

        citations.append(
            Citation(
                mark=mark,
                article=articles[mark - 1],
                verdict=Verdict.WITHOUT_VERDICT,
                assertion=assertion,
            )
        )

    return citations, failed


def _ask_for_verdicts(citations: list[Citation], judge: Judge) -> list[Verdict]:
    if len(citations) <= 1:
        return [judge.supports(c.assertion, c.article) for c in citations]

    with ThreadPoolExecutor(max_workers=min(len(citations), PARALLEL_JUDGES)) as pool:
        return list(pool.map(lambda c: judge.supports(c.assertion, c.article), citations))


def verify_attribution(
    citations: list[Citation], judge: Judge
) -> tuple[list[Citation], list[FailedCitation]]:
    good: list[Citation] = []
    failed: list[FailedCitation] = []

    for citation, verdict in zip(citations, _ask_for_verdicts(citations, judge), strict=True):
        if verdict is Verdict.SUPPORTS:
            good.append(replace(citation, verdict=verdict))
            continue

        reason = (
            FailureReason.NOT_SUPPORTED
            if verdict is Verdict.DOES_NOT_SUPPORT
            else FailureReason.JUDGE_WITHOUT_VERDICT
        )
        failed.append(
            FailedCitation(
                mark=citation.mark,
                reason=reason,
                assertion=citation.assertion,
                article=citation.article,
            )
        )

    return good, failed
