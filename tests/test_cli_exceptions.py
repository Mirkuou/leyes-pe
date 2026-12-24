import hashlib
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from test_cli import (
    _ANNEX_BODY,
    _COVER_ANNEX,
    _LAW_ANNEX,
    _OLD_DECREE_ANNEX,
    _PROMULGATION_ANNEX,
    ANNEX_DOC,
    DECLARED_ANNEX_TEXT,
    _annex_declaration,
    _test_declaration,
)
from typer.testing import CliRunner

from leyes_pe.cli import DOCUMENT_URL, app
from leyes_pe.ingestion.antecedents import Reproductions
from leyes_pe.ingestion.client import IngestionClient
from leyes_pe.ingestion.compendium import split_laws

runner = CliRunner()

DOC_WITHOUT_CACHE = 90099

SHA_DOC_60 = "88dbab8de79af2729461b98feeac16171d77f7f11a59dc7bc2b0e4bc610a72f7"

_STATUTE_703 = """LEY
N° 703
(Publicada en el Diario Oficial El Peruano el 3 de marzo de 1990)
EL PRESIDENTE DE LA REPÚBLICA
POR CUANTO:
El Congreso ha dado la Ley siguiente:
Artículo 1.- Ley ajena al Codigo, publicada en el mismo paquete.
POR TANTO:
Mando se publique y cumpla.
"""

FOREIGN_MERGE_DOC = 72
FOREIGN_MERGE_TEXT = (
    _COVER_ANNEX.replace("Editora Peru\n", "LEY N° 703\nEditora Peru\n")
    + _PROMULGATION_ANNEX
    + _LAW_ANNEX
    + _OLD_DECREE_ANNEX
    + _ANNEX_BODY
    + _STATUTE_703
    + _STATUTE_703
)


def _foreign_merge_declaration() -> Reproductions:
    return replace(_annex_declaration(), document=FOREIGN_MERGE_DOC)


def _there_is_no_database():
    raise AssertionError(
        "`excepciones` ha abierto una sesión contra la base; el comando promete no tocarla"
    )


def _shouting_transport(http_request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"`excepciones` ha salido a la red: {http_request.url}")


def _client_without_network(cache_dir: Path) -> IngestionClient:
    return IngestionClient(
        cache_dir=cache_dir,
        rate_limit_sec=0.0,
        transport=httpx.MockTransport(_shouting_transport),
    )


def _cache(cache_dir: Path, document: int, content: bytes) -> Path:
    key = hashlib.sha256(DOCUMENT_URL.format(id=document).encode("utf-8")).hexdigest()
    route = cache_dir / f"{key}.bin"
    route.parent.mkdir(parents=True, exist_ok=True)
    route.write_bytes(content)
    return route


def _expected_mark(route: Path, content: bytes) -> str:
    sha = hashlib.sha256(content).hexdigest()[:12]
    dated = (
        datetime.fromtimestamp(route.stat().st_mtime, tz=UTC)
        .astimezone()
        .strftime("%Y-%m-%d %H:%M")
    )
    return f"[bytes {sha}, cacheados el {dated}]"


def _invoke(
    monkeypatch,
    tmp_path: Path,
    declarations: tuple[Reproductions, ...],
    *,
    flat_text: bool = True,
):
    monkeypatch.setattr("leyes_pe.ingestion.antecedents.DECLARATIONS", declarations)
    monkeypatch.setattr("leyes_pe.cli._client", lambda: _client_without_network(tmp_path))
    monkeypatch.setattr("leyes_pe.cli._open_session", _there_is_no_database)
    if flat_text:
        monkeypatch.setattr("leyes_pe.cli.extract_text", lambda content: content.decode("utf-8"))
    return runner.invoke(app, ["excepciones"])


def test_the_harness_shouts_if_it_goes_to_the_network_or_opens_the_database(tmp_path):
    client = _client_without_network(tmp_path)
    url = DOCUMENT_URL.format(id=DOC_WITHOUT_CACHE)

    assert client.read_from_cache(url) is None, "sin fichero no hay bytes, y no hay descarga"
    with pytest.raises(AssertionError, match="ha salido a la red"):
        client.fetch(url)
    with pytest.raises(AssertionError, match="ha abierto una sesión"):
        _there_is_no_database()


def test_the_declarations_this_file_injects_pass_all_the_guards():
    _test_declaration(document=ANNEX_DOC).check()
    _test_declaration(document=DOC_WITHOUT_CACHE).check()
    _annex_declaration().check()
    _annex_declaration(prefix=None, expected_ones=()).check()
    _foreign_merge_declaration().check()


def test_a_declaration_that_fits_exits_0_and_says_with_how_many_articles(monkeypatch, tmp_path):
    _cache(tmp_path, ANNEX_DOC, DECLARED_ANNEX_TEXT.encode("utf-8"))

    result = _invoke(monkeypatch, tmp_path, (_annex_declaration(),))

    assert result.exit_code == 0, result.output
    assert f"[OK] doc {ANNEX_DOC}: DECRETO LEGISLATIVO 700 acaba con 6 artículos" in result.output
    assert f"[OK] doc {ANNEX_DOC}: LEY 702 se queda con 2 artículos propios" in result.output
    assert (
        f"[OK] doc {ANNEX_DOC}: DECRETO SUPREMO 701 se queda con 0 artículos propios"
        in result.output
    )
    assert (
        "Excepciones declaradas: 1; comprobadas y encajan: 1; NO comprobadas: 0; "
        "rotas o con fusión sin explicar: 0" in result.output
    )


def test_each_line_says_which_bytes_it_checked_against(monkeypatch, tmp_path):
    content = DECLARED_ANNEX_TEXT.encode("utf-8")
    route = _cache(tmp_path, ANNEX_DOC, content)
    mark = _expected_mark(route, content)

    result = _invoke(monkeypatch, tmp_path, (_annex_declaration(),))

    assert result.exit_code == 0, result.output
    ok_lines = [line for line in result.output.splitlines() if line.startswith("[OK]")]
    assert len(ok_lines) == 3, result.output
    for line in ok_lines:
        assert line.endswith(mark), line
    assert "NO se han vuelto a pedir" in result.output


def test_a_broken_declaration_exits_1_and_carries_the_whole_rationale(monkeypatch, tmp_path):
    content = DECLARED_ANNEX_TEXT.encode("utf-8")
    route = _cache(tmp_path, ANNEX_DOC, content)
    declaration = _annex_declaration(prefix=None, expected_ones=())

    result = _invoke(monkeypatch, tmp_path, (declaration,))

    assert result.exit_code == 1, result.output
    assert f"[FALLA] doc {ANNEX_DOC}: " in result.output
    assert "DECRETO LEGISLATIVO 700 tiene los números ['1', '2'] repetidos" in result.output
    assert f"la declaración decía: {declaration.rationale}" in result.output
    assert _expected_mark(route, content) in result.output
    assert (
        "Excepciones declaradas: 1; comprobadas y encajan: 0; NO comprobadas: 0; "
        "rotas o con fusión sin explicar: 1" in result.output
    )
    assert "[OK]" not in result.output


def test_a_declaration_the_document_no_longer_describes_exits_1(monkeypatch, tmp_path):
    _cache(tmp_path, ANNEX_DOC, DECLARED_ANNEX_TEXT.encode("utf-8"))
    declaration = _test_declaration(document=ANNEX_DOC)

    result = _invoke(monkeypatch, tmp_path, (declaration,))

    assert result.exit_code == 1, result.output
    assert "DECRETO SUPREMO 999" in result.output
    assert f"la declaración decía: {declaration.rationale}" in result.output


def test_an_unexplained_merge_exits_1_even_with_the_declaration_intact(monkeypatch, tmp_path):
    _cache(tmp_path, FOREIGN_MERGE_DOC, FOREIGN_MERGE_TEXT.encode("utf-8"))

    result = _invoke(monkeypatch, tmp_path, (_foreign_merge_declaration(),))

    assert result.exit_code == 1, result.output
    assert f"[FALLA] doc {FOREIGN_MERGE_DOC}: FUSIÓN SIN EXPLICAR" in result.output
    assert "LEY 703 en 2 fragmentos" in result.output
    assert "La declaración puede estar bien" in result.output
    assert (
        "Excepciones declaradas: 1; comprobadas y encajan: 0; NO comprobadas: 0; "
        "rotas o con fusión sin explicar: 1" in result.output
    )
    assert "[OK]" not in result.output


def test_without_cached_bytes_it_exits_2_and_never_says_it_fits(monkeypatch, tmp_path):
    result = _invoke(monkeypatch, tmp_path, (_test_declaration(DOC_WITHOUT_CACHE),))

    assert result.exit_code == 2, result.output
    assert f"[NO COMPROBADO] doc {DOC_WITHOUT_CACHE}: no hay bytes en caché" in result.output
    assert f"leyes ingerir --ids {DOC_WITHOUT_CACHE}" in result.output
    assert (
        "Excepciones declaradas: 1; comprobadas y encajan: 0; NO comprobadas: 1; "
        "rotas o con fusión sin explicar: 0" in result.output
    )
    assert "[OK]" not in result.output


def test_cached_bytes_that_give_no_text_are_not_taken_as_checked_either(monkeypatch, tmp_path):
    html = b"<html><body>El servicio no se encuentra disponible</body></html>"
    _cache(tmp_path, DOC_WITHOUT_CACHE, html)

    result = _invoke(
        monkeypatch, tmp_path, (_test_declaration(DOC_WITHOUT_CACHE),), flat_text=False
    )

    assert result.exit_code == 2, result.output
    assert (
        f"[NO COMPROBADO] doc {DOC_WITHOUT_CACHE}: hay {len(html)} bytes en caché y no dan texto"
        in result.output
    )
    assert "InvalidPdf" in result.output
    assert "[OK]" not in result.output
    assert "[FALLA]" not in result.output


def test_a_pdf_without_text_layer_is_not_taken_as_checked_either(monkeypatch, tmp_path):
    import fitz

    document = fitz.open()
    document.new_page()
    in_blank = document.tobytes()
    document.close()
    _cache(tmp_path, DOC_WITHOUT_CACHE, in_blank)

    result = _invoke(
        monkeypatch, tmp_path, (_test_declaration(DOC_WITHOUT_CACHE),), flat_text=False
    )

    assert result.exit_code == 2, result.output
    assert f"[NO COMPROBADO] doc {DOC_WITHOUT_CACHE}: hay {len(in_blank)} bytes" in result.output
    assert "PdfWithoutText" in result.output
    assert "[OK]" not in result.output
    assert "[FALLA]" not in result.output


def test_an_empty_cache_file_is_not_confused_with_having_no_cache(monkeypatch, tmp_path):
    _cache(tmp_path, DOC_WITHOUT_CACHE, b"")

    result = _invoke(
        monkeypatch, tmp_path, (_test_declaration(DOC_WITHOUT_CACHE),), flat_text=False
    )

    assert result.exit_code == 2, result.output
    assert f"doc {DOC_WITHOUT_CACHE}: hay 0 bytes en caché y no dan texto" in result.output
    assert "no hay bytes en caché" not in result.output


def test_the_empty_table_exits_2_and_not_0(monkeypatch, tmp_path):
    result = _invoke(monkeypatch, tmp_path, ())

    assert result.exit_code == 2, result.output
    assert (
        "Excepciones declaradas: 0; comprobadas y encajan: 0; NO comprobadas: 0; "
        "rotas o con fusión sin explicar: 0" in result.output
    )
    assert "está VACÍA" in result.output


def test_an_unexpected_error_does_not_take_the_command_down_nor_count_as_broken(
    monkeypatch, tmp_path
):
    _cache(tmp_path, ANNEX_DOC, DECLARED_ANNEX_TEXT.encode("utf-8"))
    _cache(tmp_path, FOREIGN_MERGE_DOC, DECLARED_ANNEX_TEXT.encode("utf-8"))
    for_real = split_laws
    seen: list[int] = []

    def spy(text, declared_rows, reproductions):
        seen.append(reproductions.document)
        if reproductions.document == FOREIGN_MERGE_DOC:
            raise ValueError("el parser se ha caido por su cuenta")
        return for_real(text, declared_rows, reproductions)

    monkeypatch.setattr("leyes_pe.cli.split_laws", spy)

    result = _invoke(
        monkeypatch,
        tmp_path,
        (
            replace(_annex_declaration(), document=FOREIGN_MERGE_DOC),
            _annex_declaration(),
        ),
    )

    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 2, result.output
    assert seen == [FOREIGN_MERGE_DOC, ANNEX_DOC], "la segunda declaración tiene que mirarse"
    assert (
        f"[NO COMPROBADO] doc {FOREIGN_MERGE_DOC}: ERROR INESPERADO al repartir el documento "
        "(ValueError: el parser se ha caido por su cuenta)" in result.output
    )
    assert "no cuenta como rota" in result.output
    assert f"[OK] doc {ANNEX_DOC}: DECRETO LEGISLATIVO 700 acaba con 6 artículos" in result.output
    assert (
        "Excepciones declaradas: 2; comprobadas y encajan: 1; NO comprobadas: 1; "
        "rotas o con fusión sin explicar: 0" in result.output
    )


def test_one_broken_and_one_uncached_both_come_out_and_the_code_is_1(monkeypatch, tmp_path):
    _cache(tmp_path, ANNEX_DOC, DECLARED_ANNEX_TEXT.encode("utf-8"))

    result = _invoke(
        monkeypatch,
        tmp_path,
        (
            _annex_declaration(prefix=None, expected_ones=()),
            _test_declaration(document=DOC_WITHOUT_CACHE),
        ),
    )

    assert result.exit_code == 1, result.output
    assert f"[FALLA] doc {ANNEX_DOC}: " in result.output
    assert f"[NO COMPROBADO] doc {DOC_WITHOUT_CACHE}: no hay bytes en caché" in result.output
    assert (
        "Excepciones declaradas: 2; comprobadas y encajan: 0; NO comprobadas: 1; "
        "rotas o con fusión sin explicar: 1" in result.output
    )


@pytest.mark.slow
def test_document_60_fits_against_the_real_bytes():
    route = Path("data") / "cache" / f"{SHA_DOC_60}.bin"
    assert route.exists(), (
        f"no están los bytes del documento 60 en {route}; este test necesita data/cache"
    )
    mark = _expected_mark(route, route.read_bytes())

    result = runner.invoke(app, ["excepciones"])

    assert result.exit_code == 0, result.output
    assert "[OK] doc 60: DECRETO LEGISLATIVO 295 acaba con 2091 artículos" in result.output
    assert "[OK] doc 60: LEY 23403 se queda con 2 artículos propios" in result.output
    assert "[OK] doc 60: DECRETO SUPREMO 95 se queda con 0 artículos propios" in result.output
    assert result.output.count(mark) == 3, result.output
    assert (
        "Excepciones declaradas: 1; comprobadas y encajan: 1; NO comprobadas: 0; "
        "rotas o con fusión sin explicar: 0" in result.output
    )
