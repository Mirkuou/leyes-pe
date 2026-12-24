"""Separa un documento en las normas que contiene."""

import re
from bisect import bisect_left
from dataclasses import dataclass, replace

from leyes_pe.ingestion.antecedents import AntecedentNotApplicable, Reproductions
from leyes_pe.ingestion.approving import OPENING_LENGTH, PATTERN_APPROVES
from leyes_pe.ingestion.article_body import PATTERN_ARTICLE
from leyes_pe.ingestion.cover import DeclaredLaw, declarations_in_text

PATTERN_CLOSING = re.compile(
    r"^[ \t]*(?:POR\s+TANTO\s*:"
    r"|Mando\s+se\s+publique\s+y\s+cumpla"
    r"|Dad[oa]\s+en\s+(?:la\s+Casa\s+de\s+Gobierno|Lima|el\s+Palacio\s+del\s+Congreso)"
    r"|Reg[íi]strese\s*,?\s*comun[íi]quese\s+y\s+publ[íi]quese"
    r")",
    re.MULTILINE | re.IGNORECASE,
)

PATTERN_PREAMBLE = re.compile(
    r"^[ \t]*(?:"
    r"\(Publicad[oa]\s+en\s+el\s+Diario\s+Oficial"
    r"|(?:EL|LA)\s+PRESIDENT[AE]\s+(?:DE\s+LA\s+REP[ÚU]BLICA|DEL\s+CONGRESO)"
    r"|CONSIDERANDO\s*:"
    r"|POR\s+CUANTO\s*:"
    r")",
    re.MULTILINE | re.IGNORECASE,
)

PREAMBLE_WINDOW = 400

PATTERN_OPENING = re.compile(r"^[ \t]*Tabla\s+de\s+Contenido[ \t]*$", re.MULTILINE)

PATTERN_LOOSE_PREAMBLE = re.compile(r"^[ \t]*CONSIDERANDO[ \t]*:[ \t]*$", re.MULTILINE)

PATTERN_PUBLICATION_NOTE = re.compile(
    r"\(Publicad[oa]\s+en\s+(?:el\s+Diario\s+Oficial|Separata\s+Especial)",
    re.MULTILINE | re.IGNORECASE,
)

PUBLICATION_NOTE_WINDOW = 600


@dataclass
class ParsedLaw:
    kind: str | None
    number: str | None
    text: str
    beginning: int

    number_prefix: str | None = None


def _article_positions(text: str) -> list[int]:
    return [match.start() for match in PATTERN_ARTICLE.finditer(text)]


def _there_is_any(positions: list[int], since: int, until: int) -> bool:
    index = bisect_left(positions, since)
    return index < len(positions) and positions[index] < until


def _valid_boundary(
    cut: int, previous: int, end: int, articles: list[int], closings: list[int]
) -> bool:
    return (
        _there_is_any(articles, previous, cut)
        and _there_is_any(articles, cut, end)
        and _there_is_any(closings, previous, cut)
    )


def _headings(text: str) -> list[DeclaredLaw]:
    return [
        declaration
        for declaration in declarations_in_text(text)
        if PATTERN_PREAMBLE.search(
            text, declaration.beginning, declaration.beginning + PREAMBLE_WINDOW
        )
    ]


def _carries_its_note(text: str, heading: DeclaredLaw) -> bool:
    end_of_line = text.find("\n", heading.beginning)
    return end_of_line > 0 and PATTERN_PUBLICATION_NOTE.match(text, end_of_line + 1) is not None


def _cuts_by_heading(
    text: str, headings: list[DeclaredLaw], articles: list[int], closings: list[int]
) -> list[int]:
    cuts: list[int] = []
    previous = 0

    for heading in headings:
        if heading.beginning <= previous:
            continue
        backings = [previous] if _carries_its_note(text, heading) else closings
        if not _valid_boundary(heading.beginning, previous, len(text), articles, backings):
            continue
        cuts.append(heading.beginning)
        previous = heading.beginning

    return cuts


def _cuts_by_formula(text: str, articles: list[int], closings: list[int]) -> list[int]:
    cuts: list[int] = []
    previous = 0

    for opening in PATTERN_OPENING.finditer(text):
        if opening.start() <= previous:
            continue
        if not _valid_boundary(opening.start(), previous, len(text), articles, closings):
            continue
        cuts.append(opening.start())
        previous = opening.start()

    return cuts


def _cuts_by_preamble(text: str, articles: list[int], closings: list[int]) -> list[int]:
    cuts: list[int] = []
    previous = 0

    for preamble in PATTERN_LOOSE_PREAMBLE.finditer(text):
        beginning = preamble.start()
        if beginning <= previous:
            continue
        if not PATTERN_PUBLICATION_NOTE.search(
            text, max(0, beginning - PUBLICATION_NOTE_WINDOW), beginning
        ):
            continue
        if not _valid_boundary(beginning, previous, len(text), articles, closings):
            continue
        cuts.append(beginning)
        previous = beginning

    return cuts


def _cut_points(text: str, headings: list[DeclaredLaw], articles: list[int]) -> list[int]:
    closings = [match.start() for match in PATTERN_CLOSING.finditer(text)]

    candidates = sorted(
        set(_cuts_by_heading(text, headings, articles, closings))
        | set(_cuts_by_formula(text, articles, closings))
        | set(_cuts_by_preamble(text, articles, closings))
    )

    cuts: list[int] = []
    for candidate in candidates:
        if cuts and not _there_is_any(articles, cuts[-1], candidate):
            continue
        cuts.append(candidate)

    return cuts


def _own_identity(
    beginning: int,
    end: int,
    headings: list[DeclaredLaw],
    articles: list[int],
) -> DeclaredLaw | None:
    first_article = bisect_left(articles, beginning)
    if first_article >= len(articles) or articles[first_article] >= end:
        return None

    limit = articles[first_article]
    own_ones = [e for e in headings if beginning <= e.beginning < limit]
    return own_ones[-1] if own_ones else None


def _check_that_the_declaration_describes_the_document(
    text: str,
    parts: list[ParsedLaw],
    reproductions: Reproductions,
) -> None:
    named = reproductions.reproduced_identities | {h.identity for h in reproductions.hosts}

    times_in_the_document = {
        identity: sum(1 for part in parts if (part.kind, part.number) == identity)
        for identity in sorted(named)
    }

    repeated = [identity for identity, times in times_in_the_document.items() if times > 1]
    if repeated:
        raise AntecedentNotApplicable(
            f"documento {reproductions.document}: "
            f"{[f'{kind} {number}' for kind, number in repeated]} aparecen en más de un "
            "fragmento y la declaración habla de uno; no se sabe cuál"
        )

    for expected, times in times_in_the_document.items():
        if times:
            continue
        continues = any((d.kind, d.number) == expected for d in declarations_in_text(text))
        detail = (
            "sigue declarándose en el texto pero ya no abre un fragmento propio"
            if continues
            else "ya no aparece declarada en el texto"
        )
        raise AntecedentNotApplicable(
            f"documento {reproductions.document}: {expected[0]} {expected[1]} está en "
            f"la declaración y {detail}"
        )


def _check_the_hosts_floor(
    output: list[ParsedLaw],
    reproductions: Reproductions,
) -> None:
    for declared in reproductions.hosts:
        returned = sum(
            len(_article_positions(part.text))
            for part in output
            if (part.kind, part.number) == declared.identity
        )
        if returned < declared.minimum_article_body:
            raise AntecedentNotApplicable(
                f"documento {reproductions.document}: la declaración dice que "
                f"{declared.kind} {declared.number} acaba con al menos "
                f"{declared.minimum_article_body} artículos y se queda con {returned}"
            )


def _return_the_reproduced_tails(
    text: str,
    parts: list[ParsedLaw],
    reproductions: Reproductions | None,
) -> list[ParsedLaw]:
    if reproductions is None:
        return parts

    _check_that_the_declaration_describes_the_document(text, parts, reproductions)

    receive_tail = {a.returns_to for a in reproductions.antecedents}

    output: list[ParsedLaw] = []
    host: ParsedLaw | None = None

    for part in parts:
        identity = (part.kind, part.number)
        antecedent = reproductions.antecedent_of(identity) if part.kind is not None else None

        if antecedent is None:
            declared = reproductions.host_of(identity) if part.kind is not None else None
            prefix = (
                declared.promulgation_prefix
                if declared is not None and declared.identity in receive_tail
                else None
            )
            output.append(replace(part, number_prefix=prefix))
            if part.kind is not None:
                host = part
            continue

        end = part.beginning + len(part.text)
        if host is None:
            raise AntecedentNotApplicable(
                f"documento {reproductions.document}: {part.kind} {part.number} está "
                "declarado antecedente y no hay ninguna norma identificada delante de él "
                "a la que devolverle su cola"
            )
        if (host.kind, host.number) != antecedent.returns_to:
            raise AntecedentNotApplicable(
                f"documento {reproductions.document}: la cola de {part.kind} "
                f"{part.number} vuelve a {host.kind} {host.number} y la "
                f"declaración dice {antecedent.returns_to[0]} {antecedent.returns_to[1]}"
            )

        closing = next(PATTERN_CLOSING.finditer(text, part.beginning, end), None)
        if closing is None:
            raise AntecedentNotApplicable(
                f"documento {reproductions.document}: {part.kind} {part.number} está "
                f"declarado antecedente y su fragmento [{part.beginning}, {end}) no trae "
                "fórmula de promulgación, así que no se sabe dónde acaba la reproducción"
            )

        trimmed = text[part.beginning : closing.start()]
        own_ones = len(_article_positions(trimmed))
        if own_ones != antecedent.own_article_body:
            raise AntecedentNotApplicable(
                f"documento {reproductions.document}: {part.kind} {part.number} se "
                f"queda con {own_ones} artículos propios y la declaración dice "
                f"{antecedent.own_article_body}: el corte ha cruzado un encabezado de "
                f"artículo, o el texto reproducido ha cambiado. Razón declarada: "
                f"{antecedent.rationale}"
            )

        output.append(replace(part, text=trimmed))
        output.append(
            ParsedLaw(
                kind=host.kind,
                number=host.number,
                text=text[closing.start() : end],
                beginning=closing.start(),
            )
        )

    _check_the_hosts_floor(output, reproductions)
    return output


def _join_the_approved(parts: list[ParsedLaw]) -> list[ParsedLaw]:
    joined: list[ParsedLaw] = []
    for part in parts:
        previous_row = joined[-1] if joined else None
        if part.kind is None and previous_row is not None and previous_row.kind is not None:
            article = PATTERN_ARTICLE.search(previous_row.text)
            if article and PATTERN_APPROVES.search(
                previous_row.text, article.end(), article.end() + OPENING_LENGTH
            ):
                joined[-1] = replace(previous_row, text=previous_row.text + part.text)
                continue
        joined.append(part)
    return joined


def split_laws(
    text: str,
    declared_rows: list[DeclaredLaw],
    reproductions: Reproductions | None,
) -> list[ParsedLaw]:
    articles = _article_positions(text)
    headings = _headings(text) if articles else []
    cuts = _cut_points(text, headings, articles) if articles else []
    limits = [0, *cuts, len(text)]

    declared_by_identity = {(d.kind, d.number) for d in declared_rows}

    fragments: list[tuple[int, str]] = []
    own_rows: list[DeclaredLaw | None] = []

    for index in range(len(limits) - 1):
        beginning, end = limits[index], limits[index + 1]
        fragment = text[beginning:end]
        if not fragment.strip():
            continue

        own_row = _own_identity(beginning, end, headings, articles)
        if own_row is not None and (own_row.kind, own_row.number) not in declared_by_identity:
            own_row = None

        fragments.append((beginning, fragment))
        own_rows.append(own_row)

    claimed = {(p.kind, p.number) for p in own_rows if p is not None}
    free = [d for d in declared_rows if (d.kind, d.number) not in claimed]

    parts: list[ParsedLaw] = []
    for (beginning, fragment), own_row in zip(fragments, own_rows, strict=True):
        identity = own_row if own_row is not None else (free.pop(0) if free else None)
        parts.append(
            ParsedLaw(
                kind=identity.kind if identity else None,
                number=identity.number if identity else None,
                text=fragment,
                beginning=beginning,
            )
        )

    if reproductions is None:
        parts = _join_the_approved(parts)
    return _return_the_reproduced_tails(text, parts, reproductions)
