"""Unit tests for HTTP safety guards, retries, 429, ETag caching, and URL allowlist."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from src.sources.cz.client import (
    EtestyClient,
    InvalidSourceUrlError,
    SourceUnavailableError,
    validate_official_url,
)


def test_validate_official_url_allows_only_https_official_hosts() -> None:
    assert (
        validate_official_url("/binary_content_storage\\Vestnik\\a.pdf")
        == "https://etesty.md.gov.cz/binary_content_storage/Vestnik/a.pdf"
    )
    assert (
        validate_official_url("https://etesty.azureedge.net/media/x.png")
        == "https://etesty.azureedge.net/media/x.png"
    )

    with pytest.raises(InvalidSourceUrlError):
        validate_official_url("http://etesty.md.gov.cz/ro/Bulletin")

    with pytest.raises(InvalidSourceUrlError):
        validate_official_url("https://evil.example.com/payload.json")


def test_client_handles_429_and_retries_successfully(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("time.sleep", lambda _secs: None)
    calls = {"count": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if calls["count"] == 1:
            return httpx.Response(429, headers={"Retry-After": "1"})
        if calls["count"] == 2:
            return httpx.Response(503)
        return httpx.Response(200, text="ok")

    client = EtestyClient(
        max_retries=3,
        backoff_base=0.01,
        min_interval_seconds=0.0,
        transport=httpx.MockTransport(handler),
    )
    try:
        assert client.get_text("/ro/Bulletin") == "ok"
        assert calls["count"] == 3
    finally:
        client.close()


def test_client_raises_on_persistent_server_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("time.sleep", lambda _secs: None)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(502)

    client = EtestyClient(
        max_retries=1,
        backoff_base=0.01,
        min_interval_seconds=0.0,
        transport=httpx.MockTransport(handler),
    )
    try:
        with pytest.raises(SourceUnavailableError):
            client.get_text("/ro/Bulletin")
    finally:
        client.close()


def test_client_uses_etag_conditional_cache(tmp_path: Path) -> None:
    calls: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.headers.get("If-None-Match"))
        if request.headers.get("If-None-Match") == '"v1"':
            return httpx.Response(304)
        return httpx.Response(
            200,
            content=b"cached-payload",
            headers={"ETag": '"v1"', "Content-Type": "application/json"},
        )

    client = EtestyClient(
        cache_dir=tmp_path / "cache",
        min_interval_seconds=0.0,
        transport=httpx.MockTransport(handler),
    )
    try:
        first = client.request_bytes("/api/v1/PublicWeb/Question/1", use_cache=True)
        second = client.request_bytes("/api/v1/PublicWeb/Question/1", use_cache=True)
        assert first.from_cache is False
        assert second.from_cache is True
        assert second.content == b"cached-payload"
        assert calls == [None, '"v1"']
    finally:
        client.close()
