"""Polite, resilient HTTP client for official Czech eTesty endpoints."""

from __future__ import annotations

import email.utils
import hashlib
import json
import random
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

BASE_URL = "https://etesty.md.gov.cz"
ALLOWED_HOSTS: frozenset[str] = frozenset({"etesty.md.gov.cz", "etesty.azureedge.net"})
DEFAULT_USER_AGENT = (
    "driving-content-sync/0.1 (+https://github.com/driving-content; official-etesty-sync)"
)


class EtestyClientError(Exception):
    """Base error raised by the Czech eTesty HTTP client."""


class InvalidSourceUrlError(EtestyClientError):
    """Raised when a URL points outside the official allowed hosts or schemes."""


class SourceUnavailableError(EtestyClientError):
    """Raised when the official source cannot be reached after retries."""


@dataclass(frozen=True)
class CachedResponse:
    """Cached HTTP body + metadata for conditional ETag/Last-Modified requests."""

    url: str
    status_code: int
    content: bytes
    headers: dict[str, str]
    from_cache: bool = False


def validate_official_url(url_or_path: str, base_url: str = BASE_URL) -> str:
    """Normalize a relative or absolute URL and enforce HTTPS + allowlisted host."""
    normalized_input = url_or_path.replace("\\", "/").strip()
    resolved = urljoin(base_url, normalized_input)
    parsed = urlparse(resolved)
    if parsed.scheme != "https":
        raise InvalidSourceUrlError(f"Unsupported URL scheme {parsed.scheme!r} for {resolved!r}")
    if parsed.hostname not in ALLOWED_HOSTS:
        raise InvalidSourceUrlError(
            f"Host {parsed.hostname!r} is not in allowlist {sorted(ALLOWED_HOSTS)}"
        )
    return resolved


def parse_retry_after(value: str | None) -> float | None:
    """Parse HTTP Retry-After header (seconds or HTTP-date) into delay seconds."""
    if not value:
        return None
    stripped = value.strip()
    if stripped.isdigit():
        return max(0.0, float(stripped))
    try:
        dt = email.utils.parsedate_to_datetime(stripped)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        delta = (dt - datetime.now(UTC)).total_seconds()
        return max(0.0, delta)
    except (TypeError, ValueError):
        return None


class EtestyClient:
    """Rate-limited HTTP client with retries, backoff, 429 handling, and ETag cache."""

    def __init__(
        self,
        *,
        base_url: str = BASE_URL,
        cache_dir: Path | None = None,
        timeout_seconds: float = 20.0,
        max_retries: int = 3,
        backoff_base: float = 1.0,
        min_interval_seconds: float = 0.15,
        max_concurrency: int = 2,
        user_agent: str = DEFAULT_USER_AGENT,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.cache_dir = cache_dir
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.min_interval_seconds = min_interval_seconds
        self._semaphore = threading.Semaphore(max(1, max_concurrency))
        self._rate_lock = threading.Lock()
        self._last_request_ts = 0.0

        self._client = httpx.Client(
            timeout=httpx.Timeout(timeout_seconds, connect=min(10.0, timeout_seconds)),
            headers={
                "User-Agent": user_agent,
                "Accept-Language": "cs,en;q=0.5",
            },
            follow_redirects=True,
            transport=transport,
        )
        if self.cache_dir is not None:
            self.cache_dir.mkdir(parents=True, exist_ok=True)

    def close(self) -> None:
        """Close the underlying httpx client."""
        self._client.close()

    def __enter__(self) -> EtestyClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _wait_rate_limit(self) -> None:
        if self.min_interval_seconds <= 0:
            return
        with self._rate_lock:
            now = time.monotonic()
            elapsed = now - self._last_request_ts
            if elapsed < self.min_interval_seconds:
                time.sleep(self.min_interval_seconds - elapsed)
            self._last_request_ts = time.monotonic()

    def _cache_paths(self, url: str) -> tuple[Path, Path] | None:
        if self.cache_dir is None:
            return None
        key = hashlib.sha256(url.encode("utf-8")).hexdigest()
        return self.cache_dir / f"{key}.meta.json", self.cache_dir / f"{key}.bin"

    def _read_cache(self, url: str) -> tuple[dict[str, str], bytes | None]:
        paths = self._cache_paths(url)
        if paths is None:
            return {}, None
        meta_path, bin_path = paths
        if not meta_path.exists() or not bin_path.exists():
            return {}, None
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            body = bin_path.read_bytes()
            return meta, body
        except (OSError, json.JSONDecodeError):
            return {}, None

    def _write_cache(self, url: str, headers: httpx.Headers, content: bytes) -> None:
        paths = self._cache_paths(url)
        if paths is None:
            return
        etag = headers.get("etag")
        last_mod = headers.get("last-modified")
        if not etag and not last_mod:
            return
        meta_path, bin_path = paths
        meta: dict[str, str] = {}
        if etag:
            meta["etag"] = etag
        if last_mod:
            meta["last_modified"] = last_mod
        if ct := headers.get("content-type"):
            meta["content_type"] = ct
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        bin_path.write_bytes(content)

    def request_bytes(
        self,
        url_or_path: str,
        *,
        method: str = "GET",
        use_cache: bool = True,
    ) -> CachedResponse:
        """Perform a guarded HTTP request with retries, backoff, 429, and ETag support."""
        url = validate_official_url(url_or_path, base_url=self.base_url)

        req_headers: dict[str, str] = {}
        cached_meta, cached_body = ({}, None)
        if use_cache and method.upper() == "GET":
            cached_meta, cached_body = self._read_cache(url)
            if etag := cached_meta.get("etag"):
                req_headers["If-None-Match"] = etag
            if last_mod := cached_meta.get("last_modified"):
                req_headers["If-Modified-Since"] = last_mod

        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            with self._semaphore:
                self._wait_rate_limit()
                try:
                    response = self._client.request(method, url, headers=req_headers)
                except httpx.RequestError as exc:
                    last_exc = exc
                    if attempt < self.max_retries:
                        delay = self.backoff_base * (2**attempt) + random.uniform(0.0, 0.25)
                        time.sleep(delay)
                        continue
                    raise SourceUnavailableError(f"Network error requesting {url}: {exc}") from exc

            if response.status_code == 304 and cached_body is not None:
                return CachedResponse(
                    url=url,
                    status_code=200,
                    content=cached_body,
                    headers={
                        k.lower(): v
                        for k, v in {
                            "content-type": cached_meta.get("content_type", ""),
                            "etag": cached_meta.get("etag", ""),
                            "last-modified": cached_meta.get("last_modified", ""),
                        }.items()
                        if v
                    },
                    from_cache=True,
                )

            if response.status_code == 429:
                if attempt < self.max_retries:
                    retry_after = parse_retry_after(response.headers.get("Retry-After"))
                    delay = (
                        retry_after if retry_after is not None else self.backoff_base * (2**attempt)
                    )
                    time.sleep(min(delay, 60.0))
                    continue
                raise SourceUnavailableError(f"HTTP 429 Too Many Requests for {url}")

            if response.status_code >= 500:
                if attempt < self.max_retries:
                    delay = self.backoff_base * (2**attempt) + random.uniform(0.0, 0.25)
                    time.sleep(delay)
                    continue
                raise SourceUnavailableError(f"HTTP {response.status_code} server error for {url}")

            if response.status_code >= 400:
                raise SourceUnavailableError(f"HTTP {response.status_code} client error for {url}")

            if method.upper() == "GET":
                self._write_cache(url, response.headers, response.content)

            return CachedResponse(
                url=url,
                status_code=response.status_code,
                content=response.content,
                headers={k.lower(): v for k, v in response.headers.items()},
                from_cache=False,
            )

        raise SourceUnavailableError(f"Failed requesting {url}: {last_exc}")

    def get_text(self, url_or_path: str, *, use_cache: bool = False) -> str:
        """Fetch an HTML/text page decoded as UTF-8."""
        resp = self.request_bytes(url_or_path, method="GET", use_cache=use_cache)
        return resp.content.decode("utf-8")

    def get_json(self, url_or_path: str, *, use_cache: bool = True) -> Any:
        """Fetch and decode a JSON payload."""
        resp = self.request_bytes(url_or_path, method="GET", use_cache=use_cache)
        return json.loads(resp.content.decode("utf-8"))

    def head(self, url_or_path: str) -> dict[str, str]:
        """Fetch response headers via HTTP HEAD."""
        resp = self.request_bytes(url_or_path, method="HEAD", use_cache=False)
        return resp.headers
