import logging
from datetime import date
from pathlib import Path

from leyes_pe.catalog.spij_csv import CatalogRecord, parse_spij_csv, synchronize_catalog
from leyes_pe.db.models import Law, TextStatus

FIXTURE = Path(__file__).parent / "fixtures" / "spij_sample.csv"

HEADER = "FECHA_CORTE|TIPO_DISPOSITIVO|SUMILLA|NUMERO|AGRUPACION|FECHA_PUBLICACION|SECTOR"


def test_parse_csv_returns_valid_records():
    records = parse_spij_csv(FIXTURE.read_bytes())

    assert len(records) == 3, "la fila sin numero debe descartarse"
    first = records[0]
    assert first.kind == "LEY"
    assert first.number == "26887"
    assert first.summary == "Ley General de Sociedades"
    assert first.publication_date == date(1997, 12, 9)
    assert first.grouping == "DERECHO COMERCIAL"
    assert first.sector == "ECONOMIA Y FINANZAS"


def test_parse_csv_accepts_the_compact_spij_date():
    content = (
        f"{HEADER}\n"
        "20260331|LEY|Ley General de Sociedades|26887|DERECHO COMERCIAL|19971209|ECONOMIA\n"
    ).encode()

    records = parse_spij_csv(content)

    assert records[0].publication_date == date(1997, 12, 9)


def test_parse_csv_still_accepts_the_formats_with_separator():
    content = (
        f"{HEADER}\n"
        "20260331|LEY|Con barras|1|VARIOS|09/12/1997|PCM\n"
        "20260331|LEY|Con guiones|2|VARIOS|1997-12-09|PCM\n"
    ).encode()

    records = parse_spij_csv(content)

    assert [r.publication_date for r in records] == [date(1997, 12, 9), date(1997, 12, 9)]


def test_synchronize_creates_laws(session):
    records = parse_spij_csv(FIXTURE.read_bytes())

    created, updated = synchronize_catalog(session, records)
    session.flush()

    assert created == 3
    assert updated == 0
    assert session.query(Law).count() == 3
    law = session.query(Law).filter_by(kind="LEY", number="26887").one()
    assert law.text_status == TextStatus.PENDING
    assert law.grouping == "DERECHO COMERCIAL"


def test_grouping_allows_filtering_by_subject(session):
    records = parse_spij_csv(FIXTURE.read_bytes())
    synchronize_catalog(session, records)
    session.flush()

    commercial = session.query(Law).filter_by(grouping="DERECHO COMERCIAL").all()

    assert [n.number for n in commercial] == ["26887"]


def test_synchronize_is_idempotent(session):
    records = parse_spij_csv(FIXTURE.read_bytes())

    synchronize_catalog(session, records)
    session.flush()
    created, updated = synchronize_catalog(session, records)
    session.flush()

    assert created == 0
    assert updated == 3
    assert session.query(Law).count() == 3


def test_parse_csv_tolerates_latin_1_with_enies_and_accents():
    content = (
        f"{HEADER}\n20260331|LEY|Ley de compañías y régimen de peñas|12345|VARIOS|20000101|PCM\n"
    ).encode("latin-1")

    records = parse_spij_csv(content)

    assert len(records) == 1
    assert records[0].summary == "Ley de compañías y régimen de peñas"
    assert "�" not in records[0].summary


def test_parse_csv_decodes_cp_1252_and_not_latin_1():
    summary = "Ley “General” de Sociedades — texto con … puntos suspensivos"
    content = (
        f"{HEADER}\n20260331|LEY|{summary}|26887|DERECHO COMERCIAL|19971209|ECONOMIA Y FINANZAS\n"
    ).encode("cp1252")

    records = parse_spij_csv(content)

    assert len(records) == 1
    assert records[0].summary == summary
    assert not any(0x80 <= ord(c) <= 0x9F for c in records[0].summary), (
        "no deben quedar caracteres de control C1 en el texto decodificado"
    )


def test_synchronize_handles_duplicates_in_the_same_batch(session):
    duplicates = [
        CatalogRecord(
            kind="LEY",
            number="99999",
            summary="Primera version",
            grouping="VARIOS",
            publication_date=None,
            sector="PCM",
        ),
        CatalogRecord(
            kind="LEY",
            number="99999",
            summary="Segunda version",
            grouping="VARIOS",
            publication_date=None,
            sector="PCM",
        ),
    ]

    created, updated = synchronize_catalog(session, duplicates)
    session.flush()

    assert created == 1
    assert updated == 1
    laws = session.query(Law).filter_by(kind="LEY", number="99999").all()
    assert len(laws) == 1
    assert laws[0].summary == "Segunda version"


def test_parse_csv_warns_once_about_unparseable_dates(caplog):
    content = (
        f"{HEADER}\n"
        "20260331|LEY|Con fecha en formato inesperado|11111|VARIOS|1997.12.09|PCM\n"
        "20260331|LEY|Con fecha valida|22222|VARIOS|19971209|PCM\n"
    ).encode()

    with caplog.at_level(logging.WARNING, logger="leyes_pe.catalog.spij_csv"):
        records = parse_spij_csv(content)

    assert len(records) == 2
    assert records[0].publication_date is None
    assert records[1].publication_date == date(1997, 12, 9)

    notices = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(notices) == 1, "debe emitirse un solo warning, no uno por fila"
    assert "1" in notices[0].getMessage()


def test_parse_csv_normalizes_the_law_kind():
    content = (
        f"{HEADER}\n"
        "20260331|Resolución  Legislativa|Una resolucion|26887|VARIOS|20000101|PCM\n"
        "20260331|  decreto legislativo |Un decreto|1084|VARIOS|20000101|PCM\n"
    ).encode()

    records = parse_spij_csv(content)

    assert [r.kind for r in records] == ["RESOLUCION LEGISLATIVA", "DECRETO LEGISLATIVO"]


def test_law_stores_the_kind_in_canonical_form(session):
    law = Law(kind="Resolución  Legislativa", number="26887", summary="x")
    session.add(law)
    session.flush()

    assert law.kind == "RESOLUCION LEGISLATIVA"


def test_parse_csv_normalizes_the_law_number():
    content = (f"{HEADER}\n20260331|LEY|Con prefijo|Nº 31672|VARIOS|20000101|PCM\n").encode()

    records = parse_spij_csv(content)

    assert records[0].number == "31672"


def test_synchronize_is_idempotent_when_the_csv_number_has_a_prefix(session):
    content = (
        f"{HEADER}\n20260331|LEY|Con prefijo en NUMERO|Nº 31672|VARIOS|20000101|PCM\n"
    ).encode()
    records = parse_spij_csv(content)

    created, updated = synchronize_catalog(session, records)
    session.flush()
    created_rows_2, updated_rows_2 = synchronize_catalog(session, records)
    session.flush()

    assert (created, updated) == (1, 0)
    assert (created_rows_2, updated_rows_2) == (0, 1)
    assert session.query(Law).count() == 1
    assert session.query(Law).one().number == "31672"
