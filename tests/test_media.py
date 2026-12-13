"""Unit tests for image validation, content-hash storage, deduplication, and video metadata."""

from __future__ import annotations

import hashlib
from pathlib import Path

import httpx
import pytest

from src.media import (
    MediaValidationError,
    resolve_image_asset,
    resolve_video_metadata,
    validate_image_bytes,
)
from src.sources.cz.client import EtestyClient

PNG_BYTES = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDRfake-png-payload"


def test_validate_image_bytes_checks_magic_bytes() -> None:
    assert validate_image_bytes(PNG_BYTES, url="https://etesty.md.gov.cz/a.png") == "image/png"
    assert validate_image_bytes(b"\xff\xd8\xff\xe0jpeg", url="a.jpg") == "image/jpeg"
    assert validate_image_bytes(b"GIF89a...", url="a.gif") == "image/gif"

    with pytest.raises(MediaValidationError):
        validate_image_bytes(b"<html>not an image</html>", header_mime="text/html", url="bad.png")

    with pytest.raises(MediaValidationError):
        validate_image_bytes(b"", url="empty.png")


def test_resolve_image_asset_downloads_once_and_reuses(tmp_path: Path) -> None:
    downloads = {"count": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        downloads["count"] += 1
        return httpx.Response(200, content=PNG_BYTES, headers={"Content-Type": "image/png"})

    country_dir = tmp_path / "cz"
    client = EtestyClient(
        min_interval_seconds=0.0,
        transport=httpx.MockTransport(handler),
    )
    try:
        item1 = resolve_image_asset(
            source_url="https://etesty.md.gov.cz/binary_content_storage/Q_W_5383.png",
            source_hash="hash-1",
            country="CZ",
            country_dir=country_dir,
            client=client,
            existing_index={},
            download_images=True,
            redistribution_confirmed=False,
        )
        expected_sha = hashlib.sha256(PNG_BYTES).hexdigest()
        assert item1.availability == "local"
        assert item1.sha256 == expected_sha
        assert item1.localPath == f"media/images/{expected_sha}.png"
        assert item1.r2Key == f"cz/media/images/{expected_sha}.png"
        assert (country_dir / item1.localPath).exists()
        assert downloads["count"] == 1

        # Second call with same sourceHash reuses existing file without HTTP GET
        item2 = resolve_image_asset(
            source_url="https://etesty.md.gov.cz/binary_content_storage/Q_W_5383.png",
            source_hash="hash-1",
            country="CZ",
            country_dir=country_dir,
            client=client,
            existing_index={item1.sourceUrl: item1},
            download_images=True,
            redistribution_confirmed=False,
        )
        assert item2.localPath == item1.localPath
        assert downloads["count"] == 1
    finally:
        client.close()


def test_resolve_image_asset_marks_missing_on_error_or_disabled(tmp_path: Path) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    client = EtestyClient(
        max_retries=0,
        min_interval_seconds=0.0,
        transport=httpx.MockTransport(handler),
    )
    try:
        item_404 = resolve_image_asset(
            source_url="https://etesty.md.gov.cz/binary_content_storage/missing.png",
            source_hash=None,
            country="CZ",
            country_dir=tmp_path / "cz",
            client=client,
            existing_index={},
            download_images=True,
            redistribution_confirmed=False,
        )
        assert item_404.availability == "missing"
        assert item_404.localPath is None

        item_disabled = resolve_image_asset(
            source_url="https://etesty.md.gov.cz/binary_content_storage/Q_W_5383.png",
            source_hash=None,
            country="CZ",
            country_dir=tmp_path / "cz",
            client=client,
            existing_index={},
            download_images=False,
            redistribution_confirmed=False,
        )
        assert item_disabled.availability == "missing"
    finally:
        client.close()


def test_resolve_video_metadata_avoids_git_binary() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "HEAD"
        return httpx.Response(
            200,
            headers={"Content-Type": "video/mp4", "Content-Length": "204556"},
        )

    client = EtestyClient(min_interval_seconds=0.0, transport=httpx.MockTransport(handler))
    try:
        vid = resolve_video_metadata(
            source_url="https://etesty.md.gov.cz/binary_content_storage/Q_W_223.mp4",
            source_hash="ab" * 32,
            country="CZ",
            client=client,
            probe_head=True,
            redistribution_confirmed=False,
            is_full_screen=True,
        )
        assert vid.kind == "video"
        assert vid.availability == "remote_only"
        assert vid.localPath is None
        assert vid.sizeBytes == 204556
        assert vid.mimeType == "video/mp4"
        assert vid.r2Key == f"cz/media/videos/{'ab' * 32}.mp4"
    finally:
        client.close()
