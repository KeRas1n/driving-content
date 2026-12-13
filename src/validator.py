"""Dataset, schema, integrity, and anti-partial-scrape validation."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import jsonschema

from src.models import Category, CountryManifest, ExamConfig, GlobalManifest, Question

VALID_POINT_VALUES = frozenset({1, 2, 4})


class ValidationError(Exception):
    """Raised when candidate exam content fails structural, schema, or safety checks."""


def _load_schema(schema_path: Path) -> dict[str, Any]:
    return json.loads(schema_path.read_text(encoding="utf-8"))


def validate_against_schema(payload: Any, schema_path: Path) -> None:
    """Validate a JSON-serializable object against a JSON Schema file."""
    schema = _load_schema(schema_path)
    try:
        jsonschema.validate(instance=payload, schema=schema)
    except jsonschema.ValidationError as exc:
        raise ValidationError(
            f"Schema validation failed for {schema_path.name}: {exc.message}"
        ) from exc


def validate_questions_integrity(
    questions: list[Question],
    categories: list[Category],
    exam_config: ExamConfig,
    *,
    country_dir: Path,
    previous_questions: list[Question] | None = None,
    max_drop_ratio: float = 0.10,
    max_category_drop_ratio: float = 0.25,
    verify_local_files: bool = True,
) -> list[str]:
    """Validate question bank integrity, media links, exam sufficiency, and drop guards.

    Returns a list of non-fatal warnings (e.g., unusable questions due to missing/remote media).
    """
    warnings: list[str] = []
    if not questions:
        raise ValidationError("Candidate question list is empty")

    cat_by_id = {c.id: c for c in categories}
    cat_by_official = {c.officialId: c for c in categories}

    seen_ids: set[str] = set()
    seen_source_ids: set[str] = set()
    seen_numeric_ids: set[int] = set()

    for q in questions:
        if q.id in seen_ids:
            raise ValidationError(f"Duplicate question id: {q.id}")
        if q.sourceId in seen_source_ids:
            raise ValidationError(f"Duplicate sourceId: {q.sourceId}")
        if q.sourceNumericId in seen_numeric_ids:
            raise ValidationError(f"Duplicate sourceNumericId: {q.sourceNumericId}")
        seen_ids.add(q.id)
        seen_source_ids.add(q.sourceId)
        seen_numeric_ids.add(q.sourceNumericId)

        if not q.text.strip():
            raise ValidationError(f"Question {q.id} has empty text")

        if len(q.answers) < 2:
            raise ValidationError(f"Question {q.id} has fewer than 2 answers")

        ans_ids = [a.id for a in q.answers]
        if len(ans_ids) != len(set(ans_ids)):
            raise ValidationError(f"Question {q.id} has duplicate answer option IDs")

        for ans in q.answers:
            if not ans.text.strip() and ans.media is None:
                raise ValidationError(f"Question {q.id} answer {ans.id} has neither text nor media")

        if q.correctAnswerId not in ans_ids:
            raise ValidationError(
                f"Question {q.id} correctAnswerId {q.correctAnswerId!r} not in {ans_ids!r}"
            )

        if q.categoryId not in cat_by_id:
            raise ValidationError(f"Question {q.id} references unknown categoryId {q.categoryId!r}")
        if q.officialCategoryId not in cat_by_official:
            raise ValidationError(
                f"Question {q.id} references unknown officialCategoryId {q.officialCategoryId!r}"
            )

        if q.points not in VALID_POINT_VALUES:
            raise ValidationError(f"Question {q.id} has invalid point value {q.points}")

        # Verify media consistency and local file hashes
        all_media = list(q.media) + [a.media for a in q.answers if a.media is not None]
        has_unavailable_media = False
        for m in all_media:
            if m.availability == "local":
                if not m.localPath or not m.sha256:
                    raise ValidationError(
                        f"Question {q.id} has local media without localPath or sha256"
                    )
                if verify_local_files:
                    asset_path = country_dir / m.localPath
                    if not asset_path.exists():
                        raise ValidationError(
                            f"Question {q.id} references missing media file {asset_path}"
                        )
                    actual_sha = hashlib.sha256(asset_path.read_bytes()).hexdigest()
                    if actual_sha != m.sha256:
                        raise ValidationError(
                            f"SHA-256 mismatch for {asset_path}: {actual_sha} != {m.sha256}"
                        )
            else:
                has_unavailable_media = True

        if has_unavailable_media and q.isUsableForTesting:
            raise ValidationError(
                f"Question {q.id} has non-local media but is marked isUsableForTesting=True"
            )
        if not q.isUsableForTesting:
            warnings.append(f"{q.id}: {q.unusableReason or 'marked unusable'}")

    # Verify sufficiency for official Exam B generation
    b_questions = [q for q in questions if exam_config.licenseCategory in q.licenseCategories]
    for dist in exam_config.categoryDistribution:
        matching = [q for q in b_questions if q.categoryId == dist.categoryId]
        if len(matching) < dist.questionCount:
            raise ValidationError(
                f"Insufficient Category {exam_config.licenseCategory} questions in "
                f"{dist.categoryId}: need {dist.questionCount}, got {len(matching)}"
            )

    # Guard against partial scrape / sudden drop relative to previous baseline
    if previous_questions:
        prev_count = len(previous_questions)
        new_count = len(questions)
        if new_count < prev_count * (1.0 - max_drop_ratio):
            raise ValidationError(
                f"Partial-scrape guard triggered: question count dropped from "
                f"{prev_count} to {new_count} (> {max_drop_ratio:.0%} drop)"
            )

        prev_cat_counts: dict[str, int] = {}
        new_cat_counts: dict[str, int] = {}
        for pq in previous_questions:
            prev_cat_counts[pq.officialCategoryId] = (
                prev_cat_counts.get(pq.officialCategoryId, 0) + 1
            )
        for nq in questions:
            new_cat_counts[nq.officialCategoryId] = new_cat_counts.get(nq.officialCategoryId, 0) + 1

        for official_id, prev_c in prev_cat_counts.items():
            new_c = new_cat_counts.get(official_id, 0)
            if new_c == 0:
                raise ValidationError(
                    f"Partial-scrape guard triggered: category {official_id} disappeared completely"
                )
            if new_c < prev_c * (1.0 - max_category_drop_ratio):
                raise ValidationError(
                    f"Partial-scrape guard triggered: category {official_id} dropped from "
                    f"{prev_c} to {new_c} (> {max_category_drop_ratio:.0%} drop)"
                )

    return warnings


def validate_published_schemas(
    *,
    schemas_dir: Path,
    questions_payload: list[dict[str, Any]],
    categories_payload: dict[str, Any],
    exam_config_payload: dict[str, Any],
    country_manifest_payload: dict[str, Any],
    global_manifest_payload: dict[str, Any],
) -> None:
    """Validate all generated JSON payloads against JSON Schemas."""
    validate_against_schema(questions_payload, schemas_dir / "question.schema.json")
    validate_against_schema(categories_payload, schemas_dir / "categories.schema.json")
    validate_against_schema(exam_config_payload, schemas_dir / "exam-config.schema.json")
    validate_against_schema(country_manifest_payload, schemas_dir / "manifest.schema.json")
    validate_against_schema(global_manifest_payload, schemas_dir / "manifest.schema.json")


def verify_manifest_checksums(country_dir: Path, manifest: CountryManifest) -> None:
    """Verify SHA-256 checksums of all published files referenced in a country manifest."""
    for name, entry in manifest.files.items():
        target = country_dir / entry.path
        if not target.exists():
            raise ValidationError(f"Manifest file {name!r} missing at {target}")
        actual_sha = hashlib.sha256(target.read_bytes()).hexdigest()
        if entry.sha256 != actual_sha:
            raise ValidationError(
                f"Checksum mismatch for {entry.path}: {actual_sha} != {entry.sha256}"
            )


def validate_global_manifest(global_manifest: GlobalManifest, content_dir: Path) -> None:
    """Verify all country manifests listed in the global manifest exist and parse."""
    for entry in global_manifest.countries:
        m_path = content_dir / entry.manifestPath
        if not m_path.exists():
            raise ValidationError(f"Country manifest missing at {m_path}")
        CountryManifest.model_validate_json(m_path.read_text(encoding="utf-8"))
