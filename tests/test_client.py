import os
import time

import httpx
import pytest

from leyes_pe.ingestion.client import DownloadResult, IngestionClient


def test_downloads_and_stores_in_cache(tmp_path):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url)
        return httpx.Response(200, content=b"contenido-pdf")

    client = IngestionClient(
        cache_dir=tmp_path,
        rate_limit_sec=0.0,
        transport=httpx.MockTransport(handler),
    )

    first = client.fetch("https://ejemplo.pe/norma/1")
    second = client.fetch("https://ejemplo.pe/norma/1")

    assert first == b"contenido-pdf"
    assert second == b"contenido-pdf"
    assert len(calls) == 1, "la segunda llamada debe servirse desde la caché"


def test_respects_the_rate_limit(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x")

    client = IngestionClient(
        cache_dir=tmp_path,
        rate_limit_sec=0.3,
        transport=httpx.MockTransport(handler),
    )

    beginning = time.monotonic()
    client.fetch("https://ejemplo.pe/a")
    client.fetch("https://ejemplo.pe/b")
    elapsed = time.monotonic() - beginning

    assert elapsed >= 0.3


def test_http_error_raises_exception(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    client = IngestionClient(
        cache_dir=tmp_path,
        rate_limit_sec=0.0,
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(httpx.HTTPStatusError):
        client.fetch("https://ejemplo.pe/inexistente")


def test_error_is_not_cached(tmp_path):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url)
        return httpx.Response(404)

    client = IngestionClient(
        cache_dir=tmp_path,
        rate_limit_sec=0.0,
        transport=httpx.MockTransport(handler),
    )

    for _ in range(2):
        with pytest.raises(httpx.HTTPStatusError):
            client.fetch("https://ejemplo.pe/roto")

    assert len(calls) == 2, "un error permanente no debe quedar cacheado"


def test_exhausted_5_xx_error_is_not_cached(tmp_path):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url)
        return httpx.Response(500)

    client = IngestionClient(
        cache_dir=tmp_path,
        rate_limit_sec=0.0,
        backoff_sec=0.0,
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(httpx.HTTPStatusError):
        client.fetch("https://ejemplo.pe/roto")

    assert len(calls) == client.retries
    assert list(tmp_path.glob("*.bin")) == [], "agotar los reintentos tampoco debe dejar cache"


def test_failure_finishing_the_write_leaves_no_corrupt_cache(tmp_path, monkeypatch):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url)
        return httpx.Response(200, content=b"contenido-completo")

    client = IngestionClient(
        cache_dir=tmp_path,
        rate_limit_sec=0.0,
        transport=httpx.MockTransport(handler),
    )

    def failing_replace(src, dst):
        raise OSError("disco lleno / proceso interrumpido a mitad de escritura")

    monkeypatch.setattr(os, "replace", failing_replace)

    with pytest.raises(OSError):
        client.fetch("https://ejemplo.pe/norma/1")

    monkeypatch.undo()

    assert list(tmp_path.iterdir()) == [], (
        "no debe quedar ni la cache final corrupta ni un temporal huérfano"
    )

    result = client.fetch("https://ejemplo.pe/norma/1")
    assert result == b"contenido-completo"
    assert len(calls) == 2


def test_force_ignores_the_cache_and_rewrites(tmp_path):
    versions = [b"version-1", b"version-2"]
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url)
        return httpx.Response(200, content=versions[len(calls) - 1])

    client = IngestionClient(
        cache_dir=tmp_path,
        rate_limit_sec=0.0,
        transport=httpx.MockTransport(handler),
    )

    first = client.fetch("https://ejemplo.pe/catalogo.csv")
    second = client.fetch("https://ejemplo.pe/catalogo.csv", force=True)

    assert first == b"version-1"
    assert second == b"version-2"
    assert len(calls) == 2, "forzar debe volver a golpear el transporte"


def _client_with_versions(tmp_path, versions: list[bytes]) -> tuple[IngestionClient, list]:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url)
        index = min(len(calls) - 1, len(versions) - 1)
        return httpx.Response(200, content=versions[index])

    client = IngestionClient(
        cache_dir=tmp_path,
        rate_limit_sec=0.0,
        transport=httpx.MockTransport(handler),
    )
    return client, calls


def test_the_trace_says_the_source_was_not_requested_again(tmp_path):
    client, calls = _client_with_versions(tmp_path, [b"v1"])

    client.fetch_with_trace("https://ejemplo.pe/norma/1")
    second_row = client.fetch_with_trace("https://ejemplo.pe/norma/1")

    assert second_row.result is DownloadResult.CACHE
    assert second_row.content == b"v1"
    assert len(calls) == 1, "sin `forzar` no se vuelve a salir a la red"


def test_the_first_download_is_neither_equal_nor_different(tmp_path):
    client, calls = _client_with_versions(tmp_path, [b"v1"])

    first_row = client.fetch_with_trace("https://ejemplo.pe/norma/1")

    assert first_row.result is DownloadResult.NEW
    assert len(calls) == 1


def test_the_trace_says_the_source_came_back_equal(tmp_path):
    client, calls = _client_with_versions(tmp_path, [b"v1", b"v1"])

    client.fetch_with_trace("https://ejemplo.pe/norma/1")
    second_row = client.fetch_with_trace("https://ejemplo.pe/norma/1", force=True)

    assert second_row.result is DownloadResult.EQUAL
    assert second_row.content == b"v1"
    assert len(calls) == 2, "se pidió de verdad: por eso se puede afirmar que es igual"


def test_the_trace_says_the_source_came_different_and_rewrites_the_cache(tmp_path):
    client, calls = _client_with_versions(tmp_path, [b"consolidado-2019", b"consolidado-2024"])

    client.fetch_with_trace("https://ejemplo.pe/norma/1")
    second_row = client.fetch_with_trace("https://ejemplo.pe/norma/1", force=True)

    assert second_row.result is DownloadResult.DIFFERENT
    assert second_row.content == b"consolidado-2024"
    assert len(calls) == 2
    assert client.fetch("https://ejemplo.pe/norma/1") == b"consolidado-2024"


def test_fetch_still_returns_bytes(tmp_path):
    client, _ = _client_with_versions(tmp_path, [b"v1"])

    assert client.fetch("https://ejemplo.pe/norma/1") == b"v1"


def test_retries_503_and_ends_successfully(tmp_path):
    answers = [503, 503, 200]
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        status = answers[len(calls)]
        calls.append(request.url)
        content = b"ok" if status == 200 else b""
        return httpx.Response(status, content=content)

    client = IngestionClient(
        cache_dir=tmp_path,
        rate_limit_sec=0.0,
        backoff_sec=0.0,
        transport=httpx.MockTransport(handler),
    )

    result = client.fetch("https://ejemplo.pe/norma/transitoria")

    assert result == b"ok"
    assert len(calls) == 3


def test_does_not_retry_4_xx_error(tmp_path):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url)
        return httpx.Response(404)

    client = IngestionClient(
        cache_dir=tmp_path,
        rate_limit_sec=0.0,
        backoff_sec=0.0,
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(httpx.HTTPStatusError):
        client.fetch("https://ejemplo.pe/inexistente")

    assert len(calls) == 1, "un 404 es permanente, no debe reintentarse"


def test_exhausts_retries_on_persistent_5_xx(tmp_path):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url)
        return httpx.Response(500)

    client = IngestionClient(
        cache_dir=tmp_path,
        rate_limit_sec=0.0,
        backoff_sec=0.0,
        retries=3,
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(httpx.HTTPStatusError):
        client.fetch("https://ejemplo.pe/siempre-roto")

    assert len(calls) == 3


def test_context_manager_closes_the_http_client(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"ok")

    with IngestionClient(
        cache_dir=tmp_path,
        rate_limit_sec=0.0,
        transport=httpx.MockTransport(handler),
    ) as client:
        assert client.fetch("https://ejemplo.pe/norma/1") == b"ok"
        assert not client._client.is_closed

    assert client._client.is_closed
