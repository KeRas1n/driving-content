"""Offline unit tests for Czech eTesty HTML and JSON parsers."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.sources.cz.parser import (
    StructureChangedError,
    parse_api_question,
    parse_bulletin_list,
    parse_bulletin_overview,
    parse_dlarea_question_ids,
    parse_sample_test,
)

FIXTURES = Path(__file__).parent / "fixtures"


def test_parse_bulletin_overview_extracts_version_and_categories() -> None:
    html = (FIXTURES / "bulletin.html").read_text(encoding="utf-8")
    overview = parse_bulletin_overview(html)

    assert overview.current_date_raw == "08.10.2026"
    assert overview.current_date_iso == "2026-10-08"
    assert overview.source_version == "20261008_195641"
    assert overview.current_pdf_url == (
        "https://etesty.md.gov.cz/binary_content_storage/Vestnik/etesty_za_20261008_195641.pdf"
    )
    assert [c.official_id for c in overview.categories] == [
        "52",
        "53",
        "54",
        "55",
        "56",
        "57",
        "58",
    ]


def test_parse_bulletin_list_text_and_video_questions() -> None:
    html = (FIXTURES / "bulletin_list_99_p1.html").read_text(encoding="utf-8")
    page = parse_bulletin_list(html)

    assert page.current_page == 1
    assert page.total_pages == 225
    assert len(page.questions) == 5

    q0 = page.questions[0]
    assert q0.code == "RP1401114"
    assert q0.numeric_id == 180
    assert q0.text == "Nemotorové vozidlo je:"
    assert [a.label for a in q0.answers] == ["A", "B", "C"]
    assert q0.correct_label == "A"
    assert q0.image_url is None
    assert q0.video_url is None

    q2 = page.questions[2]
    assert q2.code == "RP0606466"
    assert q2.correct_label == "C"

    q3 = page.questions[3]
    assert q3.code == "RP0606468"
    assert q3.video_url == "https://etesty.md.gov.cz/binary_content_storage/Q_W_223.mp4"


def test_parse_bulletin_list_question_and_answer_images() -> None:
    html = (FIXTURES / "bulletin_list_54_p1.html").read_text(encoding="utf-8")
    page = parse_bulletin_list(html)

    assert len(page.questions) == 5

    # Question with question-image
    q_img = page.questions[1]
    assert q_img.code == "RP1401066"
    assert q_img.image_url == "https://etesty.md.gov.cz/binary_content_storage/Q_W_2061.jpg"
    assert q_img.correct_label == "A"

    # Question with answer-image options
    q_ans_imgs = page.questions[2]
    assert q_ans_imgs.code == "RP0606002"
    assert q_ans_imgs.correct_label == "A"
    assert [a.image_url for a in q_ans_imgs.answers] == [
        "https://etesty.md.gov.cz/binary_content_storage/A_W_2084_25438.jpg",
        "https://etesty.md.gov.cz/binary_content_storage/A_W_2084_25439.jpg",
        "https://etesty.md.gov.cz/binary_content_storage/A_W_2084_25440.jpg",
    ]


def test_parse_dlarea_and_sample_test() -> None:
    title, ids_b = parse_dlarea_question_ids(
        (FIXTURES / "dlarea_3.html").read_text(encoding="utf-8")
    )
    assert "[B]" in title
    assert len(ids_b) == 101
    assert 2253 in ids_b

    sample = parse_sample_test((FIXTURES / "sample_test_b.html").read_text(encoding="utf-8"))
    assert sample.test_type == "B"
    assert sample.test_time_minutes == 30
    assert sum(s.question_count for s in sample.basket_scopes) == 25


def test_parse_api_question_payload() -> None:
    payload = json.loads((FIXTURES / "api_question_5383.json").read_text(encoding="utf-8"))
    parsed = parse_api_question(payload)
    assert parsed.numeric_id == 5383
    assert parsed.question_code == "RP2110014"
    assert parsed.points_count == 2
    assert parsed.basket_scope_id == 9
    assert parsed.correct_source_answer_id == 3429344
    assert parsed.media_url == "https://etesty.md.gov.cz/binary_content_storage/Q_W_5383.png"


def test_structure_changed_detection() -> None:
    with pytest.raises(StructureChangedError):
        parse_bulletin_overview("<html><body><p>Unexpected layout</p></body></html>")

    with pytest.raises(StructureChangedError):
        parse_bulletin_list("<html><body><div>No panels here</div></body></html>")

    with pytest.raises(StructureChangedError):
        parse_dlarea_question_ids("<html><body><script>var x = 1;</script></body></html>")
