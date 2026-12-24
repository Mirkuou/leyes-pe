"""Prueba un cambio en el patrón de artículos contra todo el corpus."""

from __future__ import annotations

import hashlib
import os
import re
import sys
import time
import unicodedata
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from leyes_pe.ingestion import pdf as pdf_module
from leyes_pe.ingestion.article_body import (
    HARD_SPACES,
    LIGATURES,
    PATTERN_ARTICLE,
    PATTERN_LIGATURE,
)
from leyes_pe.ingestion.pdf import extract_text

PDF_DIRECTORY = ROOT / "data" / "cache"
TEXT_DIRECTORY = ROOT / "data" / "extracted_text"

CONTEXT_BEFORE = 120
CONTEXT_AFTER = 220

IN_THE_REPORT = 12

Extractor = Callable[[bytes], str]


def _version_pymupdf() -> str:
    import fitz

    return str(getattr(fitz, "version", getattr(fitz, "__version__", "desconocida")))


def extractor_fingerprint(source: bytes | None = None, version: str | None = None) -> str:
    if source is None:
        source = Path(pdf_module.__file__).read_bytes()
    if version is None:
        version = _version_pymupdf()
    digester = hashlib.sha256()
    digester.update(source)
    digester.update(b"\x00")
    digester.update(version.encode("utf-8"))
    return digester.hexdigest()[:16]


def normalize_like_production(text: str) -> str:
    text = unicodedata.normalize("NFC", text)
    for space in HARD_SPACES:
        text = text.replace(space, " ")
    return PATTERN_LIGATURE.sub(lambda m: LIGATURES[m.group(1)], text)


@dataclass(frozen=True)
class Document:
    name: str
    route: Path | None
    text: str

    @cached_property
    def normalized_text(self) -> str:
        return normalize_like_production(self.text)


def _is_pdf(route: Path) -> bool:
    with route.open("rb") as file_path:
        return b"%PDF-" in file_path.read(1024)


def _text_path(route: Path, directory: Path, fingerprint: str) -> Path:
    return directory / fingerprint / f"{route.stem}.txt"


def text_of(
    route: Path,
    *,
    directory: Path = TEXT_DIRECTORY,
    fingerprint: str | None = None,
    extract: Extractor = extract_text,
) -> str:
    if fingerprint is None:
        fingerprint = extractor_fingerprint()
    destination = _text_path(route, directory, fingerprint)
    if destination.is_file():
        return destination.read_text(encoding="utf-8")
    text = extract(route.read_bytes())
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(f"{destination.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, destination)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return text


def _names_by_sha(ids: Sequence[int]) -> dict[str, str]:
    from leyes_pe.cli import DOCUMENT_URL

    return {
        hashlib.sha256(DOCUMENT_URL.format(id=n).encode("utf-8")).hexdigest(): f"id={n}"
        for n in ids
    }


def cache_documents(
    directory: Path = PDF_DIRECTORY,
    *,
    text_directory: Path = TEXT_DIRECTORY,
    fingerprint: str | None = None,
    ids: Sequence[int] | None = None,
    extract: Extractor = extract_text,
) -> tuple[list[Document], list[Path]]:
    if fingerprint is None:
        fingerprint = extractor_fingerprint()
    names = _names_by_sha(ids) if ids else {}

    documents: list[Document] = []
    omitted: list[Path] = []
    for route in sorted(directory.glob("*.bin")):
        if not _is_pdf(route):
            omitted.append(route)
            continue
        documents.append(
            Document(
                name=names.get(route.stem, route.stem[:12]),
                route=route,
                text=text_of(
                    route, directory=text_directory, fingerprint=fingerprint, extract=extract
                ),
            )
        )
    return documents, omitted


def corpus_ids() -> list[int]:
    from sqlalchemy import select

    from leyes_pe.cli import _session
    from leyes_pe.db.models import Law

    with _session() as session:
        return sorted(
            n
            for n in session.scalars(select(Law.external_document_id).distinct()).all()
            if n is not None
        )


@dataclass(frozen=True)
class Heading:
    document: str
    beginning: int
    end: int
    body_end: int
    number: str
    raw: str


@dataclass(frozen=True)
class MovedBoundary:
    document: str
    beginning: int
    current: Heading
    candidate: Heading

    @property
    def what_moved(self) -> str:
        parts = []
        if self.current.number != self.candidate.number:
            parts.append(f"numero {self.current.number!r} -> {self.candidate.number!r}")
        if self.current.end != self.candidate.end:
            parts.append(f"el cuerpo empieza en {self.current.end} -> {self.candidate.end}")
        if self.current.body_end != self.candidate.body_end:
            parts.append(f"el cuerpo acaba en {self.current.body_end} -> {self.candidate.body_end}")
        return "; ".join(parts)


def _number(match: re.Match[str]) -> str:
    if "number" not in match.re.groupindex:
        return ""
    return match.group("number") or ""


def _headings(pattern: re.Pattern[str], document: Document) -> list[Heading]:
    text = document.normalized_text
    matches = list(pattern.finditer(text))
    headings: list[Heading] = []
    for position, match in enumerate(matches):
        following = matches[position + 1].start() if position + 1 < len(matches) else len(text)
        beginning = match.start()
        headings.append(
            Heading(
                document=document.name,
                beginning=beginning,
                end=match.end(),
                body_end=following,
                number=_number(match),
                raw=text[max(0, beginning - CONTEXT_BEFORE) : beginning + CONTEXT_AFTER],
            )
        )
    return headings


def _fingerprint(heading: Heading) -> tuple[str, int, int]:
    return (heading.number, heading.end, heading.body_end)


@dataclass(frozen=True)
class Census:
    documents: int
    characters: int
    current_headings: int
    candidate_headings: int
    gains: tuple[Heading, ...]
    lost: tuple[Heading, ...]
    boundaries: tuple[MovedBoundary, ...]
    omitted: tuple[Path, ...] = ()
    seconds: float = 0.0

    @property
    def without_changes(self) -> bool:
        return self.documents > 0 and not self.gains and not self.lost and not self.boundaries

    def report(self) -> str:
        thousands = f"{self.characters:,}".replace(",", ".")
        walk = (
            f"Documentos censados: {self.documents} documentos, "
            f"{thousands} caracteres, {self.seconds:.1f} s"
        )
        lines = [walk]
        if self.omitted:
            lines.append(
                f"  omitidos por no ser PDF: {len(self.omitted)} "
                f"({', '.join(r.name for r in self.omitted[:3])})"
            )
        if self.documents == 0:
            lines.append("")
            lines.append(
                "  ATENCION: 0 documentos. Esto NO es «no hay diferencias»: es que no se "
                "ha mirado nada. Comprueba la ruta de `data/cache`."
            )
            return "\n".join(lines)

        lines.append(
            f"Encabezados: actual {self.current_headings}    "
            f"candidato {self.candidate_headings}    "
            f"(diferencia de totales {self.candidate_headings - self.current_headings:+d}, "
            "que NO es la medida)"
        )
        lines.append("")
        if self.without_changes:
            lines.append(
                "SIN CAMBIOS: los dos patrones ven los mismos encabezados, con las mismas "
                "fronteras, en los mismos sitios."
            )
            return "\n".join(lines)

        lines.append(
            f"GANADOS {len(self.gains)}    PERDIDOS {len(self.lost)}    "
            f"FRONTERAS MOVIDAS {len(self.boundaries)}"
        )
        lines.append(
            "  Las tres cifras valen lo mismo. Un candidato que gane 1 y pierda 203 tiene "
            "el mismo total y no es el mismo patrón."
        )
        lines.append("")
        lines.append(self._list_all("GANADOS (solo los ve el candidato)", self.gains))
        lines.append(self._list_all("PERDIDOS (solo los ve el actual)", self.lost))
        lines.append(self._list_boundaries())
        return "\n".join(lines)

    def _list_all(self, title: str, headings: Sequence[Heading]) -> str:
        if not headings:
            return f"{title}: ninguno\n"
        lines = [f"{title}: {len(headings)}"]
        for heading in headings[:IN_THE_REPORT]:
            lines.append(f"  {heading.document} @{heading.beginning} num={heading.number!r}")
            lines.append(f"      {_flat(heading.raw)}")
        if len(headings) > IN_THE_REPORT:
            lines.append(f"  ... y {len(headings) - IN_THE_REPORT} más")
        lines.append("")
        return "\n".join(lines)

    def _list_boundaries(self) -> str:
        if not self.boundaries:
            return "FRONTERAS MOVIDAS: ninguna\n"
        lines = [f"FRONTERAS MOVIDAS (los dos lo ven, el texto cambia): {len(self.boundaries)}"]
        for boundary in self.boundaries[:IN_THE_REPORT]:
            lines.append(f"  {boundary.document} @{boundary.beginning}: {boundary.what_moved}")
            lines.append(f"      {_flat(boundary.current.raw)}")
        if len(self.boundaries) > IN_THE_REPORT:
            lines.append(f"  ... y {len(self.boundaries) - IN_THE_REPORT} más")
        lines.append("")
        return "\n".join(lines)


def _flat(raw: str) -> str:
    return " ".join(raw.split())


def take_census(
    pattern_candidate: re.Pattern[str],
    *,
    pattern_current: re.Pattern[str] = PATTERN_ARTICLE,
    documents: Sequence[Document] | None = None,
) -> Census:
    startup = time.monotonic()
    omitted: tuple[Path, ...] = ()
    if documents is None:
        found, without_pdf = cache_documents()
        documents = found
        omitted = tuple(without_pdf)

    gains: list[Heading] = []
    lost: list[Heading] = []
    boundaries: list[MovedBoundary] = []
    current_total = 0
    candidate_total = 0
    characters = 0

    for document in documents:
        characters += len(document.normalized_text)
        current_ones = _headings(pattern_current, document)
        candidates = _headings(pattern_candidate, document)
        current_total += len(current_ones)
        candidate_total += len(candidates)

        by_current_start = {e.beginning: e for e in current_ones}
        by_candidate_start = {e.beginning: e for e in candidates}
        common = set(by_current_start) & set(by_candidate_start)

        only_candidate = sorted(set(by_candidate_start) - common)
        only_current = sorted(set(by_current_start) - common)
        gains.extend(by_candidate_start[i] for i in only_candidate)
        lost.extend(by_current_start[i] for i in only_current)

        for beginning in sorted(common):
            current = by_current_start[beginning]
            candidate = by_candidate_start[beginning]
            if _fingerprint(current) != _fingerprint(candidate):
                boundaries.append(
                    MovedBoundary(
                        document=document.name,
                        beginning=beginning,
                        current=current,
                        candidate=candidate,
                    )
                )

    return Census(
        documents=len(documents),
        characters=characters,
        current_headings=current_total,
        candidate_headings=candidate_total,
        gains=tuple(gains),
        lost=tuple(lost),
        boundaries=tuple(boundaries),
        omitted=omitted,
        seconds=time.monotonic() - startup,
    )


def main() -> int:
    fingerprint = extractor_fingerprint()
    print(f"Huella del extractor: {fingerprint}  (ingestion/pdf.py + PyMuPDF {_version_pymupdf()})")
    print(f"PDFs en:  {PDF_DIRECTORY}")
    print(f"Texto en: {TEXT_DIRECTORY / fingerprint}")

    try:
        ids = corpus_ids()
        print(f"Ids leídos de la base para nombrar los documentos: {len(ids)}")
    except Exception as error:  # noqa: BLE001
        ids = None
        print(f"Sin base ({type(error).__name__}): los documentos se nombran por su sha.")

    startup = time.monotonic()
    documents, omitted = cache_documents(ids=ids, fingerprint=fingerprint)
    extraction = time.monotonic() - startup
    print(f"Documentos: {len(documents)}    omitidos por no ser PDF: {len(omitted)}")
    for route in omitted:
        print(f"  omitido: {route.name}")
    with_id = sum(1 for d in documents if d.name.startswith("id="))
    print(
        f"  nombrados por id: {with_id}    por sha (no estan en la base): "
        f"{len(documents) - with_id}"
    )
    print(f"Texto listo en {extraction:.1f} s")
    print()

    if not documents:
        print("ERROR DEL INSTRUMENTO: 0 documentos. No se ha medido nada.")
        return 1

    census = take_census(PATTERN_ARTICLE, pattern_current=PATTERN_ARTICLE, documents=documents)
    print("=" * 78)
    print("AUTO-COMPROBACION: PATTERN_ARTICLE contra si mismo")
    print("=" * 78)
    print(census.report())
    if not census.without_changes:
        print()
        print("EL ARNES ESTA ROTO: un patron comparado consigo mismo tiene que dar 0, 0, 0.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
