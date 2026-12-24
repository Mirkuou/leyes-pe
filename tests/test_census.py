from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest

from eval.census import (
    Document,
    _headings,
    cache_documents,
    extractor_fingerprint,
    normalize_like_production,
    take_census,
    text_of,
)
from leyes_pe.ingestion.article_body import PATTERN_ARTICLE

STATUTE_TEXT = """LEY QUE REGULA ALGO

Artículo 1.- Objeto
La presente ley regula lo que regula.

Artículo 2.- Ámbito de aplicación
Se aplica a todo el territorio.

Artículo 3.- Vigencia
Rige desde el día siguiente de su publicación.
"""


def _doc(name: str, text: str) -> Document:
    return Document(name=name, route=None, text=text)


A_STATUTE = [_doc("ley", STATUTE_TEXT)]


def test_the_harness_says_nothing_changed_when_nothing_changes():
    census = take_census(PATTERN_ARTICLE, pattern_current=PATTERN_ARTICLE, documents=A_STATUTE)

    assert census.gains == ()
    assert census.lost == ()
    assert census.boundaries == ()
    assert census.without_changes
    assert census.current_headings == 3
    assert census.candidate_headings == 3


def test_a_broken_pattern_loses_headings():
    broken = re.compile(r"^NO EXISTE (?P<number>\d+)\.-[ \t]*", re.MULTILINE)

    census = take_census(broken, pattern_current=PATTERN_ARTICLE, documents=A_STATUTE)

    assert len(census.lost) == 3
    assert census.gains == ()
    assert not census.without_changes


def test_the_lost_one_brings_document_offset_number_and_raw():
    broken = re.compile(r"^NO EXISTE (?P<number>\d+)\.-[ \t]*", re.MULTILINE)

    lost = take_census(broken, pattern_current=PATTERN_ARTICLE, documents=A_STATUTE).lost[0]

    assert lost.document == "ley"
    assert lost.beginning == STATUTE_TEXT.index("Artículo 1.-")
    assert lost.number == "1"
    assert "Artículo 1.- Objeto" in lost.raw


def test_a_looser_pattern_gains_headings():
    text = STATUTE_TEXT + "\nArtículo 4 Disposición sin puntuación\nY su cuerpo.\n"
    lenient = re.compile(
        r"^[ \t]*Art[íi]culo[ \t]+(?P<number>\d+)[ \t]*[.\-–—]{0,3}[ \t]*", re.MULTILINE
    )

    census = take_census(lenient, pattern_current=PATTERN_ARTICLE, documents=[_doc("ley", text)])

    assert [g.number for g in census.gains] == ["4"]
    assert census.lost == ()


def test_a_gained_heading_moves_the_boundary_of_the_previous_one():
    text = STATUTE_TEXT + "\nArtículo 4 Disposición sin puntuación\nY su cuerpo.\n"
    lenient = re.compile(
        r"^[ \t]*Art[íi]culo[ \t]+(?P<number>\d+)[ \t]*[.\-–—]{0,3}[ \t]*", re.MULTILINE
    )

    census = take_census(lenient, pattern_current=PATTERN_ARTICLE, documents=[_doc("ley", text)])

    moved = [f.current.number for f in census.boundaries]
    assert moved == ["3"]
    assert census.boundaries[0].current.body_end != census.boundaries[0].candidate.body_end


def test_a_boundary_moved_without_gaining_or_losing_anything():
    current = re.compile(r"^Artículo (?P<number>\d+)\.-[ \t]*", re.MULTILINE)
    candidate = re.compile(r"^Artículo (?P<number>\d+)\.-", re.MULTILINE)

    census = take_census(candidate, pattern_current=current, documents=A_STATUTE)

    assert census.gains == ()
    assert census.lost == ()
    assert len(census.boundaries) == 3
    assert all(f.current.end != f.candidate.end for f in census.boundaries)


def test_one_comes_in_another_goes_out_and_the_total_does_not_move():
    text = "UNO.- primero\nDOS.- segundo\nTRES.- tercero\n"
    current = re.compile(r"^(?P<number>UNO|DOS)\.-[ \t]*", re.MULTILINE)
    candidate = re.compile(r"^(?P<number>UNO|TRES)\.-[ \t]*", re.MULTILINE)

    census = take_census(candidate, pattern_current=current, documents=[_doc("d", text)])

    assert census.current_headings == census.candidate_headings == 2
    assert [g.number for g in census.gains] == ["TRES"]
    assert [p.number for p in census.lost] == ["DOS"]


def test_two_documents_with_the_same_offset_do_not_cancel_out():
    current = re.compile(r"^(?P<number>X)\.-[ \t]*", re.MULTILINE)
    candidate = re.compile(r"^(?P<number>Y)\.-[ \t]*", re.MULTILINE)
    documents = [_doc("A", "X.- solo en A\n"), _doc("B", "Y.- solo en B\n")]

    census = take_census(candidate, pattern_current=current, documents=documents)

    assert [(g.document, g.beginning) for g in census.gains] == [("B", 0)]
    assert [(p.document, p.beginning) for p in census.lost] == [("A", 0)]


def test_the_census_says_how_many_documents_it_walked():
    documents = [_doc("a", STATUTE_TEXT), _doc("b", STATUTE_TEXT)]

    census = take_census(PATTERN_ARTICLE, documents=documents)

    assert census.documents == 2
    assert census.characters == 2 * len(STATUTE_TEXT)
    assert "2" in census.report()


def test_census_without_documents_does_not_read_as_no_changes():
    census = take_census(PATTERN_ARTICLE, documents=[])

    assert census.documents == 0
    assert not census.without_changes
    assert "0 documentos" in census.report()


def _fake_pdf(directory: Path, name: str, body: str = "Artículo 1.- x") -> Path:
    route = directory / f"{name}.bin"
    route.write_bytes(b"%PDF-1.7 falso " + body.encode("utf-8"))
    return route


def test_the_cache_does_not_extract_again_what_is_extracted(tmp_path):
    calls = []

    def extract(content: bytes) -> str:
        calls.append(content)
        return "Artículo 1.- x"

    route = _fake_pdf(tmp_path, "doc")
    for _ in range(3):
        text = text_of(route, directory=tmp_path / "cache", fingerprint="h1", extract=extract)

    assert text == "Artículo 1.- x"
    assert len(calls) == 1


def test_the_cache_is_invalidated_when_the_extractor_fingerprint_changes(tmp_path):
    route = _fake_pdf(tmp_path, "doc")
    text_of(route, directory=tmp_path / "cache", fingerprint="h1", extract=lambda _: "viejo")

    new_one = text_of(
        route, directory=tmp_path / "cache", fingerprint="h2", extract=lambda _: "nuevo"
    )

    assert new_one == "nuevo"


def test_the_fingerprint_changes_if_the_extractor_source_changes():
    assert extractor_fingerprint(source=b"uno") != extractor_fingerprint(source=b"dos")


def test_the_fingerprint_changes_if_the_pymupdf_version_changes():
    left_side = extractor_fingerprint(source=b"uno", version="1.24.0")
    right_side = extractor_fingerprint(source=b"uno", version="1.25.0")

    assert left_side != right_side


def test_the_default_fingerprint_is_the_production_extractor_one():
    from leyes_pe.ingestion import pdf

    source = Path(pdf.__file__).read_bytes()

    assert extractor_fingerprint() == extractor_fingerprint(source=source)
    assert extractor_fingerprint() != extractor_fingerprint(source=source + b"\n# cambio\n")


def test_what_is_not_a_pdf_is_omitted_and_counted(tmp_path):
    _fake_pdf(tmp_path, "uno")
    _fake_pdf(tmp_path, "dos")
    (tmp_path / "catalog.bin").write_bytes(b"id,nombre\n1,LEY\n")

    documents, omitted = cache_documents(
        tmp_path,
        text_directory=tmp_path / "cache",
        fingerprint="h1",
        extract=lambda _: "Artículo 1.- x",
    )

    assert len(documents) == 2
    assert [route.name for route in omitted] == ["catalog.bin"]


def test_a_known_id_gives_the_document_a_name(tmp_path):
    from leyes_pe.cli import DOCUMENT_URL

    key = hashlib.sha256(DOCUMENT_URL.format(id=7).encode("utf-8")).hexdigest()
    _fake_pdf(tmp_path, key)

    documents, _ = cache_documents(
        tmp_path,
        text_directory=tmp_path / "cache",
        fingerprint="h1",
        ids=[7],
        extract=lambda _: "Artículo 1.- x",
    )

    assert [d.name for d in documents] == ["id=7"]


def test_without_ids_the_document_is_named_by_its_sha(tmp_path):
    key = "a" * 64
    _fake_pdf(tmp_path, key)

    documents, _ = cache_documents(
        tmp_path,
        text_directory=tmp_path / "cache",
        fingerprint="h1",
        extract=lambda _: "Artículo 1.- x",
    )

    assert documents[0].name.startswith("a")
    assert documents[0].route is not None


def test_the_harness_sees_the_same_articles_as_the_parser():
    from leyes_pe.ingestion.article_body import parse_article_body

    text = (
        "LEY QUE REGULA ALGO\n\n"
        "Artículo 117.- Uno\nCuerpo del primero.\n\n"
        f"{chr(0xFEFF)}Artículo 120.- Dos\nCuerpo del segundo.\n\n"
        f"{chr(0x00A0)}Artículo 244.- Tres\nEl o{chr(0xFB01)}cial competente.\n\n"
        f"{chr(0x200B)}Artículo 250.- Cuatro\nCuerpo del cuarto.\n"
    )

    from_the_harness = [e.number for e in _headings(PATTERN_ARTICLE, _doc("d", text))]
    from_production = [a.number for a in parse_article_body(text)]

    assert from_the_harness == from_production == ["117", "120", "244", "250"]


def test_without_normalizing_the_harness_would_see_fewer_than_there_are():
    text = (
        "Artículo 117.- Uno\nCuerpo.\n\n"
        f"{chr(0xFEFF)}Artículo 120.- Dos\nCuerpo.\n\n"
        f"{chr(0x00A0)}Artículo 244.- Tres\nCuerpo.\n"
    )

    raw_envelope = [m.group("number") for m in PATTERN_ARTICLE.finditer(text)]
    about_normalized = [
        m.group("number") for m in PATTERN_ARTICLE.finditer(normalize_like_production(text))
    ]

    assert raw_envelope == ["117"]
    assert about_normalized == ["117", "120", "244"]


def test_a_candidate_that_only_removes_invisibles_gains_nothing():
    from leyes_pe.ingestion.article_body import HARD_SPACES

    text = (
        "Artículo 1.- Uno\nCuerpo.\n\n"
        f"{chr(0xFEFF)}Artículo 2.- Dos\nCuerpo.\n\n"
        f"{chr(0x00A0)}Artículo 3.- Tres\nCuerpo.\n"
    )
    initial = r"^[ \t]*"
    assert PATTERN_ARTICLE.pattern.startswith(initial), PATTERN_ARTICLE.pattern[:60]
    candidate = re.compile(
        "^[ \\t" + "".join(HARD_SPACES) + "]*" + PATTERN_ARTICLE.pattern[len(initial) :],
        PATTERN_ARTICLE.flags,
    )

    census = take_census(candidate, pattern_current=PATTERN_ARTICLE, documents=[_doc("d", text)])

    assert census.gains == (), census.report()
    assert census.lost == ()
    assert census.without_changes
    assert census.current_headings == 3


def test_the_denominator_is_that_of_the_censused_text():
    text = f"Artículo 1.- El o{chr(0xFB01)}cial\nCuerpo.\n"

    census = take_census(PATTERN_ARTICLE, documents=[_doc("d", text)])

    assert census.characters == len(text) + 1


@pytest.mark.slow
def test_self_check_on_the_real_corpus():
    documents, omitted = cache_documents()
    assert documents, "no hay PDFs en data/cache: el censo no mediría nada"

    census = take_census(PATTERN_ARTICLE, pattern_current=PATTERN_ARTICLE, documents=documents)

    assert census.without_changes, census.report()
    assert census.current_headings > 20_000, census.current_headings
    assert len(omitted) <= 1


@pytest.mark.slow
def test_a_broken_pattern_on_the_real_corpus_really_loses():
    documents, _ = cache_documents()
    broken = re.compile(
        r"^[ \t]*Artículo[ \t]+(?P<number>\d+)[ \t]*[.\-–—]{1,3}[ \t]*", re.MULTILINE
    )

    census = take_census(broken, pattern_current=PATTERN_ARTICLE, documents=documents)

    assert len(census.lost) > 0
    assert not census.without_changes
