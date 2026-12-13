"""Unit tests for dataset integrity, schema checks, and partial-scrape guards."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.models import (
    AnswerOption,
    Category,
    ExamCategoryDistribution,
    ExamConfig,
    MediaItem,
    Question,
)
from src.sources.cz.categories import CZECH_CATEGORIES
from src.validator import ValidationError, validate_questions_integrity
from src.versioning import compute_question_content_hash


def _make_categories() -> list[Category]:
    return [
        Category(
            id=spec.slug,
            officialId=spec.bulletin_id,
            basketScopeId=spec.basket_scope_id,
            dlAreaIds=list(spec.dl_area_ids),
            name=spec.official_name,
            shortName=spec.short_name,
            pointsPerQuestion=spec.points_per_question,
            examQuestionCountB=spec.exam_b_question_count,
            questionCount=20,
            questionCountB=20,
        )
        for spec in CZECH_CATEGORIES
    ]


def _make_exam_config() -> ExamConfig:
    return ExamConfig(
        schemaVersion=1,
        country="CZ",
        licenseCategory="B",
        questionCount=25,
        maxPoints=50,
        passingPoints=43,
        durationMinutes=30,
        scoringRules={"traffic_rules": 2},
        categoryDistribution=[
            ExamCategoryDistribution(
                categoryId=spec.slug,
                officialCategoryId=spec.bulletin_id,
                basketScopeId=spec.basket_scope_id,
                name=spec.official_name,
                questionCount=spec.exam_b_question_count,
                pointsPerQuestion=spec.points_per_question,
                maxPoints=spec.exam_b_question_count * spec.points_per_question,
            )
            for spec in CZECH_CATEGORIES
        ],
        sourceUrl="https://etesty.md.gov.cz/co/DLTest/SampleTest/B",
        verifiedAt="2026-12-13T00:00:00Z",
    )


def _make_question(
    idx: int,
    *,
    spec_idx: int = 0,
    correct_id: str = "A",
    media: list[MediaItem] | None = None,
    usable: bool = True,
) -> Question:
    spec = CZECH_CATEGORIES[spec_idx]
    q = Question(
        id=f"CZ-RP{idx:07d}",
        sourceId=f"RP{idx:07d}",
        sourceNumericId=idx,
        country="CZ",
        language="cs",
        licenseCategories=["A", "B", "BE", "C", "CE", "D", "DE"],
        categoryId=spec.slug,
        officialCategoryId=spec.bulletin_id,
        basketScopeId=spec.basket_scope_id,
        text=f"Otázka č. {idx}?",
        answers=[
            AnswerOption(id="A", sourceAnswerId=idx * 10 + 1, text="Odpověď A"),
            AnswerOption(id="B", sourceAnswerId=idx * 10 + 2, text="Odpověď B"),
            AnswerOption(id="C", sourceAnswerId=idx * 10 + 3, text="Odpověď C"),
        ],
        correctAnswerId=correct_id,
        correctSourceAnswerId=idx * 10 + 1,
        points=spec.points_per_question,
        media=media or [],
        isUsableForTesting=usable,
        unusableReason=None if usable else "Missing asset",
        sourceUrl=f"https://etesty.md.gov.cz/ro/Bulletin/List?id={spec.bulletin_id}",
        contentHash="0" * 64,
    )
    return q.model_copy(update={"contentHash": compute_question_content_hash(q)})


def _make_exam_sufficient_bank() -> list[Question]:
    bank: list[Question] = []
    counter = 1
    for s_idx, spec in enumerate(CZECH_CATEGORIES):
        for _ in range(spec.exam_b_question_count + 1):
            bank.append(_make_question(counter, spec_idx=s_idx))
            counter += 1
    return bank


def test_validator_accepts_valid_exam_bank(tmp_path: Path) -> None:
    bank = _make_exam_sufficient_bank()
    warnings = validate_questions_integrity(
        bank,
        _make_categories(),
        _make_exam_config(),
        country_dir=tmp_path,
    )
    assert warnings == []


def test_validator_rejects_duplicate_ids(tmp_path: Path) -> None:
    bank = _make_exam_sufficient_bank()
    bank.append(bank[0].model_copy())
    with pytest.raises(ValidationError, match="Duplicate question id"):
        validate_questions_integrity(
            bank,
            _make_categories(),
            _make_exam_config(),
            country_dir=tmp_path,
        )


def test_validator_rejects_invalid_correct_answer_and_missing_media_marked_usable(
    tmp_path: Path,
) -> None:
    bank = _make_exam_sufficient_bank()
    bank[0] = _make_question(1, spec_idx=0, correct_id="Z")
    with pytest.raises(ValidationError, match="correctAnswerId"):
        validate_questions_integrity(
            bank,
            _make_categories(),
            _make_exam_config(),
            country_dir=tmp_path,
        )

    bank = _make_exam_sufficient_bank()
    missing_media = [
        MediaItem(
            kind="image",
            sourceUrl="https://etesty.md.gov.cz/binary_content_storage/x.png",
            availability="missing",
            redistributionConfirmed=False,
        )
    ]
    bank[0] = _make_question(1, spec_idx=0, media=missing_media, usable=True)
    with pytest.raises(ValidationError, match="non-local media"):
        validate_questions_integrity(
            bank,
            _make_categories(),
            _make_exam_config(),
            country_dir=tmp_path,
        )


def test_validator_blocks_partial_scrape_and_missing_category(tmp_path: Path) -> None:
    prev_bank = _make_exam_sufficient_bank()
    # Drop half the questions -> partial scrape guard must fire
    partial_bank = [q for q in prev_bank if q.officialCategoryId != "58"]
    with pytest.raises(ValidationError, match="Insufficient|Partial-scrape"):
        validate_questions_integrity(
            partial_bank,
            _make_categories(),
            _make_exam_config(),
            country_dir=tmp_path,
            previous_questions=prev_bank,
        )

    # Even with enough questions for an exam, a >10% drop vs previous bank is rejected
    big_prev = prev_bank + [_make_question(500 + i, spec_idx=0) for i in range(40)]
    with pytest.raises(ValidationError, match="Partial-scrape guard"):
        validate_questions_integrity(
            prev_bank,
            _make_categories(),
            _make_exam_config(),
            country_dir=tmp_path,
            previous_questions=big_prev,
        )
