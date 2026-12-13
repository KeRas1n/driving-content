"""Unit tests for deterministic hashing, dataset diffing, and manifest versioning."""

from __future__ import annotations

from src.models import CountryManifest, FileChecksum
from src.versioning import (
    build_country_manifest,
    compute_question_content_hash,
    diff_datasets,
    dump_deterministic_json,
)
from tests.test_validator import _make_categories, _make_exam_config, _make_question


def test_diff_and_version_increment_only_on_changes() -> None:
    cats = _make_categories()
    exam = _make_exam_config()
    q1 = _make_question(1)
    q2 = _make_question(2)

    prev_manifest = CountryManifest(
        schemaVersion=1,
        country="CZ",
        language="cs",
        contentVersion=3,
        sourceVersion="20261008_195641",
        updatedAt="2026-10-08T18:00:00Z",
        questionCount=2,
        questionCountCategoryB=2,
        usableQuestionCount=2,
        categoryCount=len(cats),
        missingMediaCount=0,
        remoteOnlyMediaCount=0,
        redistributionConfirmed=False,
        rightsNotice="notice",
        files={
            "questions": FileChecksum(path="questions.json", sha256="a" * 64),
            "categories": FileChecksum(path="categories.json", sha256="b" * 64),
            "examConfig": FileChecksum(path="exam-config.json", sha256="c" * 64),
        },
    )

    # No change -> contentVersion and updatedAt stay identical
    no_diff = diff_datasets(
        previous_questions=[q1, q2],
        new_questions=[q1, q2],
        previous_categories=cats,
        new_categories=cats,
        previous_exam_config=exam,
        new_exam_config=exam,
    )
    assert no_diff.has_changes is False
    same_manifest = build_country_manifest(
        previous_manifest=prev_manifest,
        diff=no_diff,
        questions=[q1, q2],
        categories=cats,
        source_version="20261008_195641",
        source_bulletin_date="2026-10-08",
        source_pdf_url=None,
        files=prev_manifest.files,
        redistribution_confirmed=False,
        rights_notice="notice",
        now_iso="2026-12-13T12:00:00Z",
    )
    assert same_manifest.contentVersion == 3
    assert same_manifest.updatedAt == "2026-10-08T18:00:00Z"

    # Modify q2, remove q1, add q3 -> contentVersion bumps to 4 and updatedAt updates
    q2_modified = q2.model_copy(update={"text": "Upravený text otázky č. 2?"})
    q2_modified = q2_modified.model_copy(
        update={"contentHash": compute_question_content_hash(q2_modified)}
    )
    q3 = _make_question(3)

    changed_diff = diff_datasets(
        previous_questions=[q1, q2],
        new_questions=[q2_modified, q3],
        previous_categories=cats,
        new_categories=cats,
        previous_exam_config=exam,
        new_exam_config=exam,
    )
    assert changed_diff.addedIds == [q3.id]
    assert changed_diff.modifiedIds == [q2.id]
    assert changed_diff.removedIds == [q1.id]

    bumped = build_country_manifest(
        previous_manifest=prev_manifest,
        diff=changed_diff,
        questions=[q2_modified, q3],
        categories=cats,
        source_version="20261101_100000",
        source_bulletin_date="2026-11-01",
        source_pdf_url=None,
        files=prev_manifest.files,
        redistribution_confirmed=False,
        rights_notice="notice",
        now_iso="2026-12-13T12:00:00Z",
    )
    assert bumped.contentVersion == 4
    assert bumped.updatedAt == "2026-12-13T12:00:00Z"


def test_deterministic_json_preserves_czech_diacritics() -> None:
    rendered = dump_deterministic_json({"text": "Příliš žluťoučký kůň úpěl ďábelské ódy."})
    assert "Příliš žluťoučký kůň úpěl ďábelské ódy." in rendered
    assert "\\u0159" not in rendered
