"""Lee el catálogo de normas del SPIJ."""

import csv
import io
import logging
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy.orm import Session

from leyes_pe.db.models import Law
from leyes_pe.normalization import normalize_law_kind, normalize_law_number

URL_CSV_SPIJ = "https://www.datosabiertos.gob.pe/sites/default/files/spij_norma.csv"

SPIJ_DELIMITER = "|"

DATE_FORMATS = ("%Y%m%d", "%d/%m/%Y", "%Y-%m-%d")

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CatalogRecord:
    kind: str
    number: str
    summary: str
    grouping: str | None
    publication_date: date | None
    sector: str | None


def _decode(content: bytes) -> str:
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return content.decode("cp1252")


def _parse_date(value: str) -> date | None:
    value = (value or "").strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(value, fmt).date()  # noqa: DTZ007
        except ValueError:
            continue
    return None


def parse_spij_csv(content: bytes) -> list[CatalogRecord]:
    text = _decode(content)
    reader = csv.DictReader(io.StringIO(text), delimiter=SPIJ_DELIMITER)

    records: list[CatalogRecord] = []
    non_empty_dates = 0
    unparsed_dates = 0
    for row in reader:
        kind = normalize_law_kind(row.get("TIPO_DISPOSITIVO") or "")
        number = normalize_law_number((row.get("NUMERO") or "").strip())
        if not kind or not number:
            continue

        date_text = (row.get("FECHA_PUBLICACION") or "").strip()
        publication_date = _parse_date(date_text)
        if date_text:
            non_empty_dates += 1
            if publication_date is None:
                unparsed_dates += 1

        records.append(
            CatalogRecord(
                kind=kind,
                number=number,
                summary=(row.get("SUMILLA") or "").strip(),
                grouping=(row.get("AGRUPACION") or "").strip() or None,
                publication_date=publication_date,
                sector=(row.get("SECTOR") or "").strip() or None,
            )
        )

    if unparsed_dates > 0:
        logger.warning(
            "%d de %d fechas de publicación no se pudieron interpretar "
            "(formato inesperado en FECHA_PUBLICACION)",
            unparsed_dates,
            non_empty_dates,
        )

    return records


def synchronize_catalog(session: Session, records: list[CatalogRecord]) -> tuple[int, int]:
    created = 0
    updated = 0

    for record in records:
        law = session.query(Law).filter_by(kind=record.kind, number=record.number).one_or_none()
        if law is None:
            session.add(
                Law(
                    kind=record.kind,
                    number=record.number,
                    summary=record.summary,
                    publication_date=record.publication_date,
                    grouping=record.grouping,
                    sector=record.sector,
                )
            )
            created += 1
        else:
            law.summary = record.summary
            law.publication_date = record.publication_date
            law.grouping = record.grouping
            law.sector = record.sector
            updated += 1

    return created, updated
