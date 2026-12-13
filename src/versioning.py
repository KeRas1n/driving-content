"""Deterministic JSON serialization, content hashing, diffing, and versioning."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from src.models import (
    Category,
    ContentDiff,
    CountryManifest,
    ExamConfig,
    FileChecksum,
    GlobalCountryEntry,
    GlobalManifest,
    MediaItem,
    Question,
)


def dump_deterministic_json(data: Any) -> str:
    """Serialize data to deterministic, UTF-8 formatted JSON preserving Czech diacritics."""
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def write_deterministic_json(path: Path, data: Any) -> tuple[str, int]:
    """Write deterministic JSON to disk and return (sha256_hex, size_bytes)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    rendered = dump_deterministic_json(data).encode("utf-8")
    path.write_bytes(rendered)
    return hashlib.sha256(rendered).hexdigest(), len(rendered)


def compute_file_sha256(path: Path) -> tuple[str, int]:
    """Compute SHA-256 hex digest and byte size of a file."""
    data = path.read_bytes()
    return hashlib.sha256(data).hexdigest(), len(data)


def _canonical_media_dict(item: MediaItem) -> dict[str, Any]:
    return {
        "kind": item.kind,
        "sourceUrl": item.sourceUrl,
        "sourceHash": item.sourceHash,
        "sha256": item.sha256,
        "localPath": item.localPath,
        "availability": item.availability,
        "isFullScreen": item.isFullScreen,
    }


def compute_question_content_hash(question: Question) -> str:
    """Compute a stable SHA-256 hash of a question's canonical exam content."""
    canonical = {
        "sourceId": question.sourceId,
        "sourceNumericId": question.sourceNumericId,
        "country": question.country,
        "language": question.language,
        "licenseCategories": sorted(question.licenseCategories),
        "categoryId": question.categoryId,
        "officialCategoryId": question.officialCategoryId,
        "basketScopeId": question.basketScopeId,
        "text": question.text,
        "explanationNote": question.explanationNote,
        "answers": [
            {
                "id": a.id,
                "sourceAnswerId": a.sourceAnswerId,
                "text": a.text,
                "media": _canonical_media_dict(a.media) if a.media else None,
            }
            for a in question.answers
        ],
        "correctAnswerId": question.correctAnswerId,
        "correctSourceAnswerId": question.correctSourceAnswerId,
        "points": question.points,
        "media": [_canonical_media_dict(m) for m in question.media],
        "isUsableForTesting": question.isUsableForTesting,
    }
    encoded = json.dumps(
        canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def diff_datasets(
    *,
    previous_questions: list[Question],
    new_questions: list[Question],
    previous_categories: list[Category] | None = None,
    new_categories: list[Category] | None = None,
    previous_exam_config: ExamConfig | None = None,
    new_exam_config: ExamConfig | None = None,
) -> ContentDiff:
    """Compare previous and candidate datasets to classify added/modified/removed questions."""
    prev_map = {q.id: q for q in previous_questions}
    new_map = {q.id: q for q in new_questions}

    prev_ids = set(prev_map)
    new_ids = set(new_map)

    added_ids = sorted(new_ids - prev_ids)
    removed_ids = sorted(prev_ids - new_ids)
    common_ids = sorted(prev_ids & new_ids)

    modified_ids: list[str] = []
    unchanged_count = 0
    for qid in common_ids:
        if prev_map[qid].contentHash != new_map[qid].contentHash:
            modified_ids.append(qid)
        else:
            unchanged_count += 1

    categories_changed = False
    if previous_categories is not None and new_categories is not None:
        categories_changed = [c.model_dump() for c in previous_categories] != [
            c.model_dump() for c in new_categories
        ]
    elif previous_categories is None and new_categories is not None:
        categories_changed = True

    exam_config_changed = False
    if previous_exam_config is not None and new_exam_config is not None:
        prev_dump = previous_exam_config.model_dump(exclude={"verifiedAt"})
        new_dump = new_exam_config.model_dump(exclude={"verifiedAt"})
        exam_config_changed = prev_dump != new_dump
    elif previous_exam_config is None and new_exam_config is not None:
        exam_config_changed = True

    return ContentDiff(
        addedIds=added_ids,
        modifiedIds=modified_ids,
        removedIds=removed_ids,
        unchangedCount=unchanged_count,
        categoriesChanged=categories_changed,
        examConfigChanged=exam_config_changed,
    )


def utc_now_iso() -> str:
    """Return current UTC timestamp formatted in ISO-8601 with Z suffix."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_country_manifest(
    *,
    previous_manifest: CountryManifest | None,
    diff: ContentDiff,
    questions: list[Question],
    categories: list[Category],
    source_version: str | None,
    source_bulletin_date: str | None,
    source_pdf_url: str | None,
    files: dict[str, FileChecksum],
    redistribution_confirmed: bool,
    rights_notice: str,
    now_iso: str | None = None,
) -> CountryManifest:
    """Build updated CountryManifest, incrementing contentVersion only on real changes."""
    if previous_manifest is None:
        content_version = 1
        updated_at = now_iso or utc_now_iso()
    elif diff.has_changes:
        content_version = previous_manifest.contentVersion + 1
        updated_at = now_iso or utc_now_iso()
    else:
        content_version = previous_manifest.contentVersion
        updated_at = previous_manifest.updatedAt

    all_media = [m for q in questions for m in q.media] + [
        a.media for q in questions for a in q.answers if a.media is not None
    ]
    missing_media_count = sum(1 for m in all_media if m.availability == "missing")
    remote_only_media_count = sum(1 for m in all_media if m.availability == "remote_only")
    usable_count = sum(1 for q in questions if q.isUsableForTesting)
    b_count = sum(1 for q in questions if "B" in q.licenseCategories)

    return CountryManifest(
        schemaVersion=1,
        country="CZ",
        language="cs",
        contentVersion=content_version,
        sourceVersion=source_version,
        sourceBulletinDate=source_bulletin_date,
        sourcePdfUrl=source_pdf_url,
        updatedAt=updated_at,
        questionCount=len(questions),
        questionCountCategoryB=b_count,
        usableQuestionCount=usable_count,
        categoryCount=len(categories),
        missingMediaCount=missing_media_count,
        remoteOnlyMediaCount=remote_only_media_count,
        redistributionConfirmed=redistribution_confirmed,
        rightsNotice=rights_notice,
        files=files,
    )


def build_global_manifest(
    *,
    previous_global: GlobalManifest | None,
    cz_manifest: CountryManifest,
    changed: bool,
) -> GlobalManifest:
    """Build or update the root content/manifest.json preserving unchanged timestamps."""
    updated_at = (
        cz_manifest.updatedAt if changed or previous_global is None else previous_global.updatedAt
    )
    cz_entry = GlobalCountryEntry(
        country="CZ",
        name="Czechia",
        language=cz_manifest.language,
        manifestPath="cz/manifest.json",
        contentVersion=cz_manifest.contentVersion,
        questionCount=cz_manifest.questionCount,
        updatedAt=cz_manifest.updatedAt,
    )
    other_entries: list[GlobalCountryEntry] = []
    if previous_global is not None:
        other_entries = [c for c in previous_global.countries if c.country != "CZ"]

    countries = sorted([cz_entry, *other_entries], key=lambda c: c.country)
    return GlobalManifest(
        schemaVersion=1,
        updatedAt=updated_at,
        countries=countries,
    )
