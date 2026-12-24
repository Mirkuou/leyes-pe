"""Descarga con caché en disco y pausa entre peticiones."""

import hashlib
import os
import time
import uuid
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Self

import httpx


class DownloadResult(StrEnum):
    CACHE = "cache"
    NEW = "nueva"
    EQUAL = "igual"
    DIFFERENT = "distinta"


@dataclass(frozen=True)
class Download:
    content: bytes
    result: DownloadResult

    @property
    def was_requested(self) -> bool:
        return self.result is not DownloadResult.CACHE


class IngestionClient:
    def __init__(
        self,
        cache_dir: Path,
        rate_limit_sec: float = 2.0,
        user_agent: str = "chat-legal-pe/0.1",
        transport: httpx.BaseTransport | None = None,
        retries: int = 3,
        backoff_sec: float = 1.0,
    ):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.rate_limit_sec = rate_limit_sec
        self.retries = retries
        self.backoff_sec = backoff_sec
        self._last_request = 0.0
        self._client = httpx.Client(
            headers={"User-Agent": user_agent},
            timeout=60.0,
            follow_redirects=True,
            transport=transport,
        )

    def cached_path(self, url: str) -> Path:
        key = hashlib.sha256(url.encode("utf-8")).hexdigest()
        return self.cache_dir / f"{key}.bin"

    def _wait(self) -> None:
        elapsed = time.monotonic() - self._last_request
        remainder = self.rate_limit_sec - elapsed
        if remainder > 0:
            time.sleep(remainder)
        self._last_request = time.monotonic()

    def _write_atomic(self, route: Path, content: bytes) -> None:
        temporary = route.with_name(f"{route.name}.{uuid.uuid4().hex}.tmp")
        try:
            temporary.write_bytes(content)
            os.replace(temporary, route)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise

    def _download_with_retries(self, url: str) -> httpx.Response:
        attempt = 0
        while True:
            attempt += 1
            try:
                answer = self._client.get(url)
                answer.raise_for_status()
                return answer
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code < 500 or attempt >= self.retries:
                    raise
            except (httpx.TimeoutException, httpx.ConnectError):
                if attempt >= self.retries:
                    raise
            time.sleep(self.backoff_sec * (2 ** (attempt - 1)))

    def read_from_cache(self, url: str) -> bytes | None:
        route = self.cached_path(url)
        return route.read_bytes() if route.exists() else None

    def fetch(self, url: str, force: bool = False) -> bytes:
        return self.fetch_with_trace(url, force=force).content

    def fetch_with_trace(self, url: str, force: bool = False) -> Download:
        route = self.cached_path(url)
        previous_one = route.read_bytes() if route.exists() else None

        if not force and previous_one is not None:
            return Download(previous_one, DownloadResult.CACHE)

        self._wait()
        answer = self._download_with_retries(url)

        self._write_atomic(route, answer.content)
        if previous_one is None:
            result = DownloadResult.NEW
        elif previous_one == answer.content:
            result = DownloadResult.EQUAL
        else:
            result = DownloadResult.DIFFERENT
        return Download(answer.content, result)

    def close_it(self) -> None:
        self._client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, exc_kind, exc_value, traceback) -> None:
        self.close_it()
