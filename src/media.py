"""Media downloading, verification, deduplication, and R2 key mapping."""

from __future__ import annotations

import hashlib
from pathlib import Path

from src.models import MediaItem, Question
from src.sources.cz.client import EtestyClient, EtestyClientError

ALLOWED_IMAGE_MIME_TYPES: dict[str, str] = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
}
MAX_IMAGE_BYTES = 20 * 1024 * 1024  # 20 MB safety guard


class MediaValidationError(Exception):
    """Raised when downloaded image bytes fail magic-byte, MIME, or size checks."""


def detect_image_mime(data: bytes, header_mime: str | None = None, url: str = "") -> str:
    """Detect image MIME type strictly from magic bytes."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"

    if header_mime:
        base_mime = header_mime.split(";")[0].strip().lower()
        if base_mime in ALLOWED_IMAGE_MIME_TYPES:
            raise MediaValidationError(
                f"Header MIME {base_mime!r} does not match image magic bytes for {url!r}"
            )

    raise MediaValidationError(f"Unrecognized or unsupported image content for {url!r}")


def validate_image_bytes(data: bytes, header_mime: str | None = None, url: str = "") -> str:
    """Validate image byte payload is non-empty, bounded, and has valid image magic bytes."""
    if not data:
        raise MediaValidationError(f"Empty image response for {url!r}")
    if len(data) > MAX_IMAGE_BYTES:
        raise MediaValidationError(f"Image exceeds max size ({len(data)} bytes) for {url!r}")
    return detect_image_mime(data, header_mime=header_mime, url=url)


def build_r2_key(country: str, kind: str, filename: str) -> str:
    """Construct a deterministic Cloudflare R2 object key."""
    folder = "images" if kind == "image" else "videos"
    return f"{country.lower()}/media/{folder}/{filename}"


def index_existing_local_media(questions: list[Question]) -> dict[str, MediaItem]:
    """Index previously downloaded local media by sourceUrl for incremental reuse."""
    index: dict[str, MediaItem] = {}
    for q in questions:
        for item in q.media:
            if item.availability == "local" and item.localPath and item.sha256:
                index[item.sourceUrl] = item
        for ans in q.answers:
            if ans.media and ans.media.availability == "local" and ans.media.localPath:
                index[ans.media.sourceUrl] = ans.media
    return index


def resolve_image_asset(
    *,
    source_url: str,
    source_hash: str | None,
    country: str,
    country_dir: Path,
    client: EtestyClient,
    existing_index: dict[str, MediaItem],
    download_images: bool,
    redistribution_confirmed: bool,
    is_full_screen: bool = False,
) -> MediaItem:
    """Resolve an image asset locally (reusing unchanged files) or mark missing."""
    if not download_images:
        return MediaItem(
            kind="image",
            sourceUrl=source_url,
            sourceHash=source_hash,
            localPath=None,
            sha256=None,
            r2Key=None,
            isFullScreen=is_full_screen,
            availability="missing",
            redistributionConfirmed=redistribution_confirmed,
        )

    existing = existing_index.get(source_url)
    if existing and existing.localPath and existing.sha256:
        existing_file = country_dir / existing.localPath
        if existing_file.exists() and source_hash and existing.sourceHash == source_hash:
            return existing.model_copy(
                update={
                    "isFullScreen": is_full_screen,
                    "redistributionConfirmed": redistribution_confirmed,
                }
            )

    try:
        resp = client.request_bytes(source_url, method="GET", use_cache=True)
        mime_type = validate_image_bytes(
            resp.content,
            header_mime=resp.headers.get("content-type"),
            url=source_url,
        )
    except (EtestyClientError, MediaValidationError):
        return MediaItem(
            kind="image",
            sourceUrl=source_url,
            sourceHash=source_hash,
            localPath=None,
            sha256=None,
            r2Key=None,
            isFullScreen=is_full_screen,
            availability="missing",
            redistributionConfirmed=redistribution_confirmed,
        )

    sha256_hex = hashlib.sha256(resp.content).hexdigest()
    ext = ALLOWED_IMAGE_MIME_TYPES[mime_type]
    filename = f"{sha256_hex}{ext}"
    rel_path = f"media/images/{filename}"
    abs_path = country_dir / rel_path
    abs_path.parent.mkdir(parents=True, exist_ok=True)
    if not abs_path.exists():
        abs_path.write_bytes(resp.content)

    return MediaItem(
        kind="image",
        sourceUrl=source_url,
        sourceHash=source_hash,
        mimeType=mime_type,
        sizeBytes=len(resp.content),
        localPath=rel_path,
        sha256=sha256_hex,
        r2Key=build_r2_key(country, "image", filename),
        isFullScreen=is_full_screen,
        availability="local",
        redistributionConfirmed=redistribution_confirmed,
    )


def resolve_video_metadata(
    *,
    source_url: str,
    source_hash: str | None,
    country: str,
    client: EtestyClient | None = None,
    probe_head: bool = False,
    existing_video_index: dict[str, MediaItem] | None = None,
    redistribution_confirmed: bool = False,
    is_full_screen: bool = False,
) -> MediaItem:
    """Build verified metadata for a video asset without storing large binaries in Git."""
    if existing_video_index and source_url in existing_video_index:
        prev = existing_video_index[source_url]
        if prev.sourceHash == source_hash and prev.sizeBytes is not None:
            return prev.model_copy(
                update={
                    "isFullScreen": is_full_screen,
                    "redistributionConfirmed": redistribution_confirmed,
                }
            )

    mime_type = "video/mp4" if source_url.lower().endswith(".mp4") else None
    size_bytes: int | None = None
    availability: str = "remote_only"

    if probe_head and client is not None:
        try:
            headers = client.head(source_url)
            if ct := headers.get("content-type"):
                mime_type = ct.split(";")[0].strip().lower()
            if (cl := headers.get("content-length")) and cl.isdigit():
                size_bytes = int(cl)
        except EtestyClientError:
            availability = "missing"

    url_or_hash = (source_hash or hashlib.sha256(source_url.encode("utf-8")).hexdigest()).lower()
    ext = ".mp4" if mime_type == "video/mp4" or source_url.lower().endswith(".mp4") else ""
    r2_key = build_r2_key(country, "video", f"{url_or_hash}{ext}")

    return MediaItem(
        kind="video",
        sourceUrl=source_url,
        sourceHash=source_hash,
        mimeType=mime_type,
        sizeBytes=size_bytes,
        localPath=None,
        sha256=None,
        r2Key=r2_key,
        isFullScreen=is_full_screen,
        availability="missing" if availability == "missing" else "remote_only",
        redistributionConfirmed=redistribution_confirmed,
    )


def index_existing_video_media(questions: list[Question]) -> dict[str, MediaItem]:
    """Index previously probed video metadata by sourceUrl."""
    index: dict[str, MediaItem] = {}
    for q in questions:
        for item in q.media:
            if item.kind == "video":
                index[item.sourceUrl] = item
    return index
