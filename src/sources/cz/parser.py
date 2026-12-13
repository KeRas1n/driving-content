"""HTML and JSON parsers for the official Czech eTesty website."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from bs4 import BeautifulSoup, Tag

from src.sources.cz.client import validate_official_url


class StructureChangedError(Exception):
    """Raised when official eTesty HTML/JSON structure deviates from expected selectors."""


@dataclass(frozen=True)
class BulletinCategoryLink:
    """Category link extracted from /ro/Bulletin sidebar."""

    official_id: str
    name: str
    href: str


@dataclass(frozen=True)
class BulletinOverview:
    """Version metadata and category list from /ro/Bulletin."""

    current_date_raw: str
    current_date_iso: str
    current_pdf_url: str
    source_version: str
    categories: list[BulletinCategoryLink]


@dataclass(frozen=True)
class BulletinAnswer:
    """Answer option parsed from a Bulletin HTML QuestionPanel."""

    label: str
    text: str
    is_correct: bool
    image_url: str | None = None


@dataclass(frozen=True)
class BulletinQuestion:
    """Question entry parsed from /ro/Bulletin/List."""

    numeric_id: int
    code: str
    change_date_raw: str | None
    change_date_iso: str | None
    text: str
    image_url: str | None
    video_url: str | None
    answers: list[BulletinAnswer]
    correct_label: str


@dataclass(frozen=True)
class BulletinListPage:
    """Parsed page of /ro/Bulletin/List including pagination metadata."""

    questions: list[BulletinQuestion]
    current_page: int
    total_pages: int


@dataclass(frozen=True)
class SampleTestBasketScope:
    """Per-category summary parsed from /co/DLTest/SampleTest/B."""

    basket_scope_id: int
    basket_scope_name: str
    question_count: int
    points_per_question: list[int]


@dataclass(frozen=True)
class SampleTestSummary:
    """Parsed official sample exam configuration."""

    test_type: str
    test_time_minutes: int
    basket_scopes: list[SampleTestBasketScope]


@dataclass(frozen=True)
class ApiQuestionData:
    """Structured subset of /api/v1/PublicWeb/Question/{id} payload."""

    numeric_id: int
    question_code: str
    question_text: str
    explanation_note: str | None
    basket_scope_id: int
    points_count: int
    valid_from: str | None
    valid_to: str | None
    correct_source_answer_id: int
    media_url: str | None
    media_hash: str | None
    media_format_code: str | None
    is_full_screen: bool
    answers: list[dict[str, Any]]


def _parse_czech_date(raw: str) -> str:
    """Parse DD.MM.YYYY or DD.MM.YYYY H:MM:SS into ISO format."""
    cleaned = raw.strip()
    for fmt, out_fmt in (
        ("%d.%m.%Y %H:%M:%S", "%Y-%m-%dT%H:%M:%S"),
        ("%d.%m.%Y", "%Y-%m-%d"),
    ):
        try:
            return datetime.strptime(cleaned, fmt).strftime(out_fmt)
        except ValueError:
            continue
    return cleaned


def _normalize_text(text: str) -> str:
    return text.replace("\r\n", "\n").strip()


def parse_bulletin_overview(html_text: str) -> BulletinOverview:
    """Parse /ro/Bulletin for current version date, PDF URL, and category links."""
    soup = BeautifulSoup(html_text, "html.parser")

    categories: list[BulletinCategoryLink] = []
    for link in soup.select(".side-panel-list a.side-panel-link"):
        href = (link.get("href") or "").strip()
        match = re.search(r"id=(\d+)", href)
        if not match:
            continue
        cat_id = match.group(1)
        if cat_id == "99":
            continue
        categories.append(
            BulletinCategoryLink(
                official_id=cat_id,
                name=" ".join(link.get_text().split()),
                href=href,
            )
        )

    if not categories:
        raise StructureChangedError("No category links found in /ro/Bulletin side-panel")

    form_inputs = soup.select_one("div.form-inputs")
    if form_inputs is None:
        raise StructureChangedError("Missing div.form-inputs in /ro/Bulletin")

    current_span = form_inputs.find("span")
    current_link = form_inputs.find("a", href=True)
    if current_span is None or current_link is None:
        raise StructureChangedError("Missing current version date or PDF link in /ro/Bulletin")

    date_raw = current_span.get_text(strip=True)
    pdf_href = str(current_link["href"]).replace("\\", "/").strip()
    pdf_url = validate_official_url(pdf_href)

    pdf_filename = pdf_url.rsplit("/", 1)[-1]
    version_match = re.search(r"etesty_za_(\d{8}_\d{6})\.pdf", pdf_filename)
    source_version = version_match.group(1) if version_match else f"{_parse_czech_date(date_raw)}"

    return BulletinOverview(
        current_date_raw=date_raw,
        current_date_iso=_parse_czech_date(date_raw),
        current_pdf_url=pdf_url,
        source_version=source_version,
        categories=categories,
    )


def _extract_question_text(image_panel: Tag) -> str:
    """Extract the question text div from QuestionImagePanel, skipping media wrappers."""
    for child in image_panel.find_all("div", recursive=False):
        classes = set(child.get("class") or [])
        if "question-image" in classes or "question-video" in classes:
            continue
        return _normalize_text(child.get_text())
    raise StructureChangedError("Question text div missing inside QuestionImagePanel")


def parse_bulletin_list(html_text: str) -> BulletinListPage:
    """Parse /ro/Bulletin/List HTML into questions and pagination state."""
    soup = BeautifulSoup(html_text, "html.parser")
    panels = soup.select("div.QuestionPanel")
    if not panels:
        raise StructureChangedError("No div.QuestionPanel elements found on Bulletin list page")

    questions: list[BulletinQuestion] = []
    for panel in panels:
        code_el = panel.select_one("span.QuestionCode")
        if code_el is None:
            raise StructureChangedError("Missing span.QuestionCode in QuestionPanel")
        code_match = re.search(r"\[([A-Za-z0-9]+)\]", code_el.get_text(strip=True))
        if not code_match:
            raise StructureChangedError(
                f"Unexpected QuestionCode format: {code_el.get_text(strip=True)!r}"
            )
        code = code_match.group(1)

        date_el = panel.select_one("span.QuestionChangeDate")
        change_raw = None
        change_iso = None
        if date_el is not None:
            change_raw = date_el.get_text(strip=True).strip("()")
            change_iso = _parse_czech_date(change_raw)

        image_panel = panel.select_one("div.QuestionImagePanel")
        if image_panel is None:
            raise StructureChangedError(f"Missing div.QuestionImagePanel for {code}")
        question_text = _extract_question_text(image_panel)

        image_url: str | None = None
        img_tag = image_panel.select_one("div.question-image img[src]")
        if img_tag is not None:
            image_url = validate_official_url(str(img_tag["src"]))

        video_url: str | None = None
        video_tag = image_panel.select_one("div.question-video video[src]")
        if video_tag is not None:
            video_url = validate_official_url(str(video_tag["src"]))

        answers_container = panel.select_one("div.AnswersPanel div[id^='answer-container-']")
        if answers_container is None:
            raise StructureChangedError(f"Missing answer-container for {code}")
        id_match = re.search(r"answer-container-(\d+)", str(answers_container["id"]))
        if not id_match:
            raise StructureChangedError(f"Invalid answer-container ID for {code}")
        numeric_id = int(id_match.group(1))

        answers: list[BulletinAnswer] = []
        correct_labels: list[str] = []
        for row in answers_container.find_all("div", recursive=False):
            checkbox = row.select_one("span.answer-checkbox")
            if checkbox is None:
                continue
            label = "".join(t for t in checkbox.find_all(string=True, recursive=False)).strip()
            if not label:
                label = checkbox.get_text(strip=True)

            ans_text_el = row.select_one("div.answer-text")
            ans_img_el = row.select_one("div.answer-image")
            is_correct = False
            ans_text = ""
            ans_img_url: str | None = None

            if ans_text_el is not None:
                ans_text = _normalize_text(ans_text_el.get_text())
                is_correct = str(ans_text_el.get("data-iscorrect", "")).lower() == "true"
            elif ans_img_el is not None:
                is_correct = str(ans_img_el.get("data-iscorrect", "")).lower() == "true"
                nested_img = ans_img_el.select_one("img[src]")
                if nested_img is not None:
                    ans_img_url = validate_official_url(str(nested_img["src"]))
            else:
                raise StructureChangedError(f"Answer row missing text and image for {code}")

            if is_correct:
                correct_labels.append(label)

            answers.append(
                BulletinAnswer(
                    label=label,
                    text=ans_text,
                    is_correct=is_correct,
                    image_url=ans_img_url,
                )
            )

        if len(correct_labels) != 1:
            raise StructureChangedError(
                f"Expected exactly 1 correct answer for {code}, found {correct_labels!r}"
            )

        questions.append(
            BulletinQuestion(
                numeric_id=numeric_id,
                code=code,
                change_date_raw=change_raw,
                change_date_iso=change_iso,
                text=question_text,
                image_url=image_url,
                video_url=video_url,
                answers=answers,
                correct_label=correct_labels[0],
            )
        )

    page_input = soup.select_one("input#pageNumber")
    current_page = int(page_input["value"]) if page_input and page_input.has_attr("value") else 1

    total_pages = current_page
    for span in soup.find_all("span"):
        m = re.fullmatch(r"z\s+(\d+)", span.get_text(strip=True))
        if m:
            total_pages = int(m.group(1))
            break

    return BulletinListPage(
        questions=questions,
        current_page=current_page,
        total_pages=total_pages,
    )


def parse_dlarea_question_ids(html_text: str) -> tuple[str, list[int]]:
    """Parse /ro/DLArea/Index?id=X HTML to extract area title and ordered question IDs."""
    title_match = re.search(r"const\s+areaTitle\s*=\s*'([^']*)';", html_text)
    list_match = re.search(r"const\s+questionList\s*=\s*(\[[^\]]*\]);", html_text)
    if list_match is None:
        raise StructureChangedError("Missing `const questionList=[...]` in DLArea HTML")

    import html as html_mod

    title = html_mod.unescape(title_match.group(1)) if title_match else ""
    ids = [int(x) for x in json.loads(list_match.group(1))]
    if not ids:
        raise StructureChangedError("Empty questionList in DLArea HTML")
    return title, ids


def parse_sample_test(html_text: str) -> SampleTestSummary:
    """Parse /co/DLTest/SampleTest/<group> embedded JSON to verify exam rules."""
    match = re.search(
        r"sampleTest\s*=\s*new\s+SampleTest\(\s*(\{.*?\}),\s*'TestEvaluationModalId'",
        html_text,
        re.S,
    )
    if match is None:
        raise StructureChangedError("Missing SampleTest JSON payload in SampleTest HTML")

    payload = json.loads(match.group(1))
    scopes: list[SampleTestBasketScope] = []
    for scope in payload.get("basketScopes", []):
        qs = scope.get("questions", [])
        scopes.append(
            SampleTestBasketScope(
                basket_scope_id=int(scope["basketScopeId"]),
                basket_scope_name=str(scope["basketScopeName"]),
                question_count=len(qs),
                points_per_question=sorted({int(q["pointsCount"]) for q in qs}),
            )
        )
    if not scopes:
        raise StructureChangedError("SampleTest JSON has no basketScopes")

    return SampleTestSummary(
        test_type=str(payload["testType"]),
        test_time_minutes=int(payload["testTime"]),
        basket_scopes=scopes,
    )


def parse_api_question(payload: dict[str, Any]) -> ApiQuestionData:
    """Parse and validate /api/v1/PublicWeb/Question/{id} JSON."""
    required = (
        "id",
        "questionCode",
        "questionText",
        "basketScopeId",
        "pointsCount",
        "correctAnswerId",
    )
    for key in required:
        if key not in payload:
            raise StructureChangedError(f"API question payload missing required field {key!r}")

    media_obj = payload.get("mediaContent")
    media_url: str | None = None
    media_hash: str | None = None
    media_format: str | None = None
    is_full_screen = False
    if isinstance(media_obj, dict) and media_obj.get("mediaUrl"):
        media_url = validate_official_url(str(media_obj["mediaUrl"]))
        media_hash = str(media_obj["mediaDataHash"]) if media_obj.get("mediaDataHash") else None
        media_format = (
            str(media_obj["mediaFormatCode"]) if media_obj.get("mediaFormatCode") else None
        )
        is_full_screen = bool(media_obj.get("isFullScreen", False))

    answers_sorted = sorted(
        payload.get("questionAnswers", []),
        key=lambda a: int(a.get("sortOrder", 0)),
    )

    return ApiQuestionData(
        numeric_id=int(payload["id"]),
        question_code=str(payload["questionCode"]),
        question_text=_normalize_text(str(payload["questionText"])),
        explanation_note=(
            _normalize_text(str(payload["explanationNote"]))
            if payload.get("explanationNote")
            else None
        ),
        basket_scope_id=int(payload["basketScopeId"]),
        points_count=int(payload["pointsCount"]),
        valid_from=str(payload["validFrom"]) if payload.get("validFrom") else None,
        valid_to=str(payload["validTo"]) if payload.get("validTo") else None,
        correct_source_answer_id=int(payload["correctAnswerId"]),
        media_url=media_url,
        media_hash=media_hash,
        media_format_code=media_format,
        is_full_screen=is_full_screen,
        answers=answers_sorted,
    )
