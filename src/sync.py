"""End-to-end synchronization orchestrator for Czech driving exam content."""

from __future__ import annotations

import argparse
import json
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.media import (
    index_existing_local_media,
    index_existing_video_media,
    resolve_image_asset,
    resolve_video_metadata,
)
from src.models import (
    AnswerOption,
    Category,
    ContentDiff,
    CountryManifest,
    ExamCategoryDistribution,
    ExamConfig,
    FileChecksum,
    GlobalManifest,
    MediaItem,
    Question,
)
from src.sources.cz.categories import (
    BY_BASKET_SCOPE_ID,
    BY_BULLETIN_ID,
    CZECH_CATEGORIES,
    EXAM_B_CONFIG_DEFAULTS,
    resolve_license_categories,
)
from src.sources.cz.client import EtestyClient, EtestyClientError
from src.sources.cz.parser import (
    ApiQuestionData,
    BulletinOverview,
    BulletinQuestion,
    SampleTestSummary,
    StructureChangedError,
    parse_api_question,
    parse_bulletin_list,
    parse_bulletin_overview,
    parse_dlarea_question_ids,
    parse_sample_test,
)
from src.validator import (
    ValidationError,
    validate_global_manifest,
    validate_published_schemas,
    validate_questions_integrity,
    verify_manifest_checksums,
)
from src.versioning import (
    build_country_manifest,
    build_global_manifest,
    compute_question_content_hash,
    diff_datasets,
    utc_now_iso,
    write_deterministic_json,
)

RIGHTS_NOTICE_CZ = (
    "Official questions published by the Ministry of Transport of the Czech Republic "
    "(etesty.md.gov.cz) under Act No. 247/2000 Coll. Third-party rights (e.g. Asociace autoškol "
    "ČR) may apply to newer questions and multimedia; public redistribution requires separate "
    "licensing confirmation."
)


@dataclass(frozen=True)
class SyncReport:
    """Result summary produced by a synchronization run."""

    status: str  # "updated", "unchanged", "error"
    country: str
    content_version: int
    source_version: str | None
    question_count: int
    question_count_b: int
    usable_question_count: int
    category_count: int
    added_count: int
    modified_count: int
    removed_count: int
    missing_media_count: int
    remote_only_media_count: int
    warnings: list[str]
    error_message: str | None = None

    def to_markdown(self) -> str:
        """Render a GitHub Actions Job Summary markdown block."""
        lines = [
            f"## Driving Content Sync Report ({self.country})",
            "",
            f"- **Status:** `{self.status}`",
            f"- **Content version:** `{self.content_version}`",
            f"- **Source version:** `{self.source_version}`",
            f"- **Total questions:** `{self.question_count}` "
            f"(Category B: `{self.question_count_b}`, "
            f"Offline usable: `{self.usable_question_count}`)",
            f"- **Categories:** `{self.category_count}`",
            f"- **New questions:** `{self.added_count}`",
            f"- **Modified questions:** `{self.modified_count}`",
            f"- **Removed questions:** `{self.removed_count}`",
            f"- **Missing media files:** `{self.missing_media_count}`",
            f"- **Remote-only video assets (not in Git):** `{self.remote_only_media_count}`",
        ]
        if self.error_message:
            lines.extend(["", "> [!CAUTION]", f"> Sync aborted: {self.error_message}"])
        return "\n".join(lines) + "\n"


def _load_previous_state(
    content_dir: Path,
) -> tuple[
    GlobalManifest | None,
    CountryManifest | None,
    list[Question],
    list[Category] | None,
    ExamConfig | None,
]:
    global_path = content_dir / "manifest.json"
    cz_dir = content_dir / "cz"
    cz_manifest_path = cz_dir / "manifest.json"
    questions_path = cz_dir / "questions.json"
    categories_path = cz_dir / "categories.json"
    exam_config_path = cz_dir / "exam-config.json"

    global_manifest = (
        GlobalManifest.model_validate_json(global_path.read_text(encoding="utf-8"))
        if global_path.exists()
        else None
    )
    cz_manifest = (
        CountryManifest.model_validate_json(cz_manifest_path.read_text(encoding="utf-8"))
        if cz_manifest_path.exists()
        else None
    )
    prev_questions: list[Question] = []
    if questions_path.exists():
        raw_qs = json.loads(questions_path.read_text(encoding="utf-8"))
        prev_questions = [Question.model_validate(item) for item in raw_qs]

    prev_categories: list[Category] | None = None
    if categories_path.exists():
        raw_cats = json.loads(categories_path.read_text(encoding="utf-8"))
        prev_categories = [Category.model_validate(item) for item in raw_cats["categories"]]

    prev_exam_config = (
        ExamConfig.model_validate_json(exam_config_path.read_text(encoding="utf-8"))
        if exam_config_path.exists()
        else None
    )

    return global_manifest, cz_manifest, prev_questions, prev_categories, prev_exam_config


def fetch_bulletin_category_questions(
    client: EtestyClient,
    official_cat_id: str,
    *,
    page_size: int = 2000,
) -> list[BulletinQuestion]:
    """Fetch all questions in a Bulletin category, handling multi-page fallback."""
    first_html = client.get_text(
        f"/ro/Bulletin/List?id={official_cat_id}&pagex=1&pageSize={page_size}",
        use_cache=False,
    )
    first_page = parse_bulletin_list(first_html)
    all_questions = list(first_page.questions)

    for page_num in range(2, first_page.total_pages + 1):
        html = client.get_text(
            f"/ro/Bulletin/List?id={official_cat_id}&pagex={page_num}&pageSize={page_size}",
            use_cache=False,
        )
        parsed = parse_bulletin_list(html)
        all_questions.extend(parsed.questions)

    return all_questions


def _can_reuse_previous_question(
    bq: BulletinQuestion,
    prev_q: Question | None,
    official_cat_id: str,
) -> bool:
    """Determine whether previous API metadata can be safely reused without hitting API."""
    if prev_q is None:
        return False
    if prev_q.officialCategoryId != official_cat_id:
        return False
    if prev_q.sourceId != bq.code or prev_q.text != bq.text:
        return False
    if prev_q.sourceUpdatedAt != bq.change_date_iso:
        return False
    if len(prev_q.answers) != len(bq.answers):
        return False
    for pa, ba in zip(prev_q.answers, bq.answers, strict=True):
        if pa.id != ba.label or pa.text != ba.text:
            return False
        prev_img = pa.media.sourceUrl if pa.media else None
        if prev_img != ba.image_url:
            return False
    if prev_q.correctAnswerId != bq.correct_label:
        return False
    prev_q_img = next((m.sourceUrl for m in prev_q.media if m.kind == "image"), None)
    prev_q_vid = next((m.sourceUrl for m in prev_q.media if m.kind == "video"), None)
    return prev_q_img == bq.image_url and prev_q_vid == bq.video_url


def _build_question_from_api(
    *,
    bq: BulletinQuestion,
    api: ApiQuestionData,
    official_cat_id: str,
    dl_area_ids: list[int],
    country_dir: Path,
    client: EtestyClient,
    existing_images: dict[str, MediaItem],
    existing_videos: dict[str, MediaItem],
    download_images: bool,
    probe_video_head: bool,
    redistribution_confirmed: bool,
) -> Question:
    """Merge Bulletin HTML + DLArea license groups + official API JSON into a Question."""
    if api.question_code != bq.code or api.numeric_id != bq.numeric_id:
        raise ValidationError(
            f"Mismatch between Bulletin ({bq.code}/{bq.numeric_id}) and API "
            f"({api.question_code}/{api.numeric_id})"
        )

    cat_spec = BY_BULLETIN_ID[official_cat_id]
    if api.basket_scope_id != cat_spec.basket_scope_id:
        raise ValidationError(
            f"Question {bq.code} basketScopeId {api.basket_scope_id} != expected "
            f"{cat_spec.basket_scope_id} for Bulletin {official_cat_id}"
        )

    if len(api.answers) != len(bq.answers):
        raise ValidationError(
            f"Answer count mismatch for {bq.code}: API={len(api.answers)}, HTML={len(bq.answers)}"
        )

    answers: list[AnswerOption] = []
    correct_label_from_api: str | None = None
    unusable_reasons: list[str] = []

    for idx, (ba, aa) in enumerate(zip(bq.answers, api.answers, strict=True)):
        expected_label = chr(ord("A") + idx)
        if ba.label != expected_label:
            raise ValidationError(
                f"Unexpected answer label {ba.label!r} (expected {expected_label!r}) for {bq.code}"
            )

        ans_id = int(aa["answerId"])
        ans_text = str(aa.get("multilingualAnswerTexts", {}).get("cs", ba.text))
        ans_text = ans_text.replace("\r\n", "\n").strip()

        ans_media_obj = aa.get("mediaContent")
        ans_media: MediaItem | None = None
        if isinstance(ans_media_obj, dict) and ans_media_obj.get("mediaUrl"):
            from src.sources.cz.client import validate_official_url

            ans_url = validate_official_url(str(ans_media_obj["mediaUrl"]))
            ans_hash = (
                str(ans_media_obj["mediaDataHash"]) if ans_media_obj.get("mediaDataHash") else None
            )
            ans_media = resolve_image_asset(
                source_url=ans_url,
                source_hash=ans_hash,
                country="CZ",
                country_dir=country_dir,
                client=client,
                existing_index=existing_images,
                download_images=download_images,
                redistribution_confirmed=redistribution_confirmed,
                is_full_screen=bool(ans_media_obj.get("isFullScreen", False)),
            )
            if ans_media.availability != "local":
                unusable_reasons.append(f"Answer {ba.label} image unavailable locally")
        elif ba.image_url:
            ans_media = resolve_image_asset(
                source_url=ba.image_url,
                source_hash=None,
                country="CZ",
                country_dir=country_dir,
                client=client,
                existing_index=existing_images,
                download_images=download_images,
                redistribution_confirmed=redistribution_confirmed,
            )
            if ans_media.availability != "local":
                unusable_reasons.append(f"Answer {ba.label} image unavailable locally")

        if ans_id == api.correct_source_answer_id:
            correct_label_from_api = ba.label

        answers.append(
            AnswerOption(
                id=ba.label,
                sourceAnswerId=ans_id,
                text=ans_text,
                media=ans_media,
            )
        )

    if correct_label_from_api is None or correct_label_from_api != bq.correct_label:
        raise ValidationError(
            f"Correct answer mismatch for {bq.code}: API={correct_label_from_api!r}, "
            f"HTML={bq.correct_label!r}"
        )

    media_items: list[MediaItem] = []
    if api.media_url:
        is_video = api.media_url.lower().endswith(".mp4") or (
            api.media_format_code is not None and "video" in api.media_format_code.lower()
        )
        if is_video:
            vid_item = resolve_video_metadata(
                source_url=api.media_url,
                source_hash=api.media_hash,
                country="CZ",
                client=client,
                probe_head=probe_video_head,
                existing_video_index=existing_videos,
                redistribution_confirmed=redistribution_confirmed,
                is_full_screen=api.is_full_screen,
            )
            media_items.append(vid_item)
            unusable_reasons.append(
                "Video asset is not bundled locally (remote-only metadata pending rights)"
            )
        else:
            img_item = resolve_image_asset(
                source_url=api.media_url,
                source_hash=api.media_hash,
                country="CZ",
                country_dir=country_dir,
                client=client,
                existing_index=existing_images,
                download_images=download_images,
                redistribution_confirmed=redistribution_confirmed,
                is_full_screen=api.is_full_screen,
            )
            media_items.append(img_item)
            if img_item.availability != "local":
                unusable_reasons.append("Question image unavailable locally")
    elif bq.image_url or bq.video_url:
        raise ValidationError(f"Media URL present in HTML for {bq.code} but missing in API")

    license_cats = resolve_license_categories(dl_area_ids)

    q = Question(
        id=f"CZ-{bq.code}",
        sourceId=bq.code,
        sourceNumericId=bq.numeric_id,
        country="CZ",
        language="cs",
        licenseCategories=license_cats,
        categoryId=cat_spec.slug,
        officialCategoryId=official_cat_id,
        basketScopeId=cat_spec.basket_scope_id,
        text=api.question_text,
        explanationNote=api.explanation_note,
        answers=answers,
        correctAnswerId=correct_label_from_api,
        correctSourceAnswerId=api.correct_source_answer_id,
        points=api.points_count,
        media=media_items,
        isUsableForTesting=len(unusable_reasons) == 0,
        unusableReason="; ".join(unusable_reasons) if unusable_reasons else None,
        sourceUpdatedAt=bq.change_date_iso,
        validFrom=api.valid_from,
        validTo=api.valid_to,
        sourceUrl=f"https://etesty.md.gov.cz/ro/Bulletin/List?id={official_cat_id}",
        contentHash="0" * 64,
    )
    return q.model_copy(update={"contentHash": compute_question_content_hash(q)})


def _build_exam_config(sample_test: SampleTestSummary, verified_at: str) -> ExamConfig:
    """Construct and cross-verify ExamConfig for Category B against SampleTest/B."""
    if sample_test.test_type != "B":
        raise ValidationError(f"Expected SampleTest type 'B', got {sample_test.test_type!r}")
    if sample_test.test_time_minutes != EXAM_B_CONFIG_DEFAULTS["durationMinutes"]:
        raise ValidationError(
            f"Exam duration changed upstream: {sample_test.test_time_minutes} != "
            f"{EXAM_B_CONFIG_DEFAULTS['durationMinutes']}"
        )

    distributions: list[ExamCategoryDistribution] = []
    total_q = 0
    total_pts = 0
    for scope in sample_test.basket_scopes:
        spec = BY_BASKET_SCOPE_ID.get(scope.basket_scope_id)
        if spec is None:
            raise ValidationError(f"Unknown basketScopeId {scope.basket_scope_id} in SampleTest")
        if scope.question_count != spec.exam_b_question_count:
            raise ValidationError(
                f"Exam B question count changed for {spec.slug}: "
                f"{scope.question_count} != {spec.exam_b_question_count}"
            )
        if scope.points_per_question != [spec.points_per_question]:
            raise ValidationError(
                f"Exam B points changed for {spec.slug}: "
                f"{scope.points_per_question} != [{spec.points_per_question}]"
            )
        cat_max = scope.question_count * spec.points_per_question
        total_q += scope.question_count
        total_pts += cat_max
        distributions.append(
            ExamCategoryDistribution(
                categoryId=spec.slug,
                officialCategoryId=spec.bulletin_id,
                basketScopeId=spec.basket_scope_id,
                name=spec.official_name,
                questionCount=scope.question_count,
                pointsPerQuestion=spec.points_per_question,
                maxPoints=cat_max,
            )
        )

    if total_q != EXAM_B_CONFIG_DEFAULTS["questionCount"]:
        raise ValidationError(f"Total Exam B question count {total_q} != 25")
    if total_pts != EXAM_B_CONFIG_DEFAULTS["maxPoints"]:
        raise ValidationError(f"Total Exam B max points {total_pts} != 50")

    return ExamConfig(
        schemaVersion=1,
        country="CZ",
        licenseCategory="B",
        questionCount=total_q,
        maxPoints=total_pts,
        passingPoints=int(EXAM_B_CONFIG_DEFAULTS["passingPoints"]),
        durationMinutes=sample_test.test_time_minutes,
        scoringRules={
            "traffic_rules": 2,
            "safe_driving": 2,
            "traffic_signs": 1,
            "traffic_situations": 4,
            "vehicle_conditions": 1,
            "related_regulations": 2,
            "medical_aid": 1,
            "incorrectAnswerPoints": 0,
            "unansweredPoints": 0,
        },
        categoryDistribution=distributions,
        sourceUrl=str(EXAM_B_CONFIG_DEFAULTS["sourceUrl"]),
        verifiedAt=verified_at,
    )


def _build_categories(
    overview: BulletinOverview,
    questions: list[Question],
) -> list[Category]:
    """Build official categories list with live counts and verified Czech names."""
    overview_by_id = {c.official_id: c for c in overview.categories}
    categories: list[Category] = []
    for spec in sorted(CZECH_CATEGORIES, key=lambda c: int(c.bulletin_id)):
        link = overview_by_id.get(spec.bulletin_id)
        official_name = link.name if link else spec.official_name
        cat_questions = [q for q in questions if q.officialCategoryId == spec.bulletin_id]
        cat_b = [q for q in cat_questions if "B" in q.licenseCategories]
        categories.append(
            Category(
                id=spec.slug,
                officialId=spec.bulletin_id,
                basketScopeId=spec.basket_scope_id,
                dlAreaIds=list(spec.dl_area_ids),
                name=official_name,
                shortName=spec.short_name,
                pointsPerQuestion=spec.points_per_question,
                examQuestionCountB=spec.exam_b_question_count,
                questionCount=len(cat_questions),
                questionCountB=len(cat_b),
            )
        )
    return categories


def _copy_existing_images_to_staging(prev_cz_dir: Path, staging_cz_dir: Path) -> None:
    src_images = prev_cz_dir / "media" / "images"
    dst_images = staging_cz_dir / "media" / "images"
    dst_images.mkdir(parents=True, exist_ok=True)
    if src_images.exists():
        for file_path in src_images.iterdir():
            if file_path.is_file():
                shutil.copy2(file_path, dst_images / file_path.name)


def _promote_staging(staging_content_dir: Path, target_content_dir: Path) -> None:
    """Promote validated staging directory contents into content/ cleanly."""
    target_cz = target_content_dir / "cz"
    staged_cz = staging_content_dir / "cz"
    target_cz.mkdir(parents=True, exist_ok=True)

    for filename in ("questions.json", "categories.json", "exam-config.json", "manifest.json"):
        shutil.copy2(staged_cz / filename, target_cz / filename)

    staged_images = staged_cz / "media" / "images"
    target_images = target_cz / "media" / "images"
    target_images.mkdir(parents=True, exist_ok=True)
    if staged_images.exists():
        staged_names = {p.name for p in staged_images.iterdir() if p.is_file()}
        for existing_file in target_images.iterdir():
            if existing_file.is_file() and existing_file.name not in staged_names:
                existing_file.unlink()
        for staged_file in staged_images.iterdir():
            if staged_file.is_file():
                dst = target_images / staged_file.name
                if not dst.exists():
                    shutil.copy2(staged_file, dst)

    shutil.copy2(staging_content_dir / "manifest.json", target_content_dir / "manifest.json")


def sync_cz(
    *,
    repo_root: Path,
    client: EtestyClient,
    force: bool = False,
    refresh_api: bool = False,
    download_images: bool = True,
    probe_video_head: bool = True,
    redistribution_confirmed: bool = False,
    api_workers: int = 2,
) -> SyncReport:
    """Run the full Czech exam database sync, preserving previous state on error."""
    content_dir = repo_root / "content"
    schemas_dir = repo_root / "schemas"
    cz_dir = content_dir / "cz"

    global_manifest, prev_manifest, prev_questions, prev_categories, prev_exam_config = (
        _load_previous_state(content_dir)
    )

    try:
        overview = parse_bulletin_overview(client.get_text("/ro/Bulletin", use_cache=False))

        if (
            not force
            and prev_manifest is not None
            and prev_manifest.sourceVersion == overview.source_version
        ):
            return SyncReport(
                status="unchanged",
                country="CZ",
                content_version=prev_manifest.contentVersion,
                source_version=prev_manifest.sourceVersion,
                question_count=prev_manifest.questionCount,
                question_count_b=prev_manifest.questionCountCategoryB,
                usable_question_count=prev_manifest.usableQuestionCount,
                category_count=prev_manifest.categoryCount,
                added_count=0,
                modified_count=0,
                removed_count=0,
                missing_media_count=prev_manifest.missingMediaCount,
                remote_only_media_count=prev_manifest.remoteOnlyMediaCount,
                warnings=[],
            )

        # Fetch DLArea 1..9 membership lists
        dl_area_membership: dict[int, list[int]] = {}
        for area_id in range(1, 10):
            area_html = client.get_text(f"/ro/DLArea/Index?id={area_id}", use_cache=False)
            _, ids = parse_dlarea_question_ids(area_html)
            for qid in ids:
                dl_area_membership.setdefault(qid, []).append(area_id)

        # Fetch all 7 Bulletin categories
        bulletin_items: list[tuple[str, BulletinQuestion]] = []
        for spec in CZECH_CATEGORIES:
            cat_questions = fetch_bulletin_category_questions(client, spec.bulletin_id)
            for bq in cat_questions:
                bulletin_items.append((spec.bulletin_id, bq))

        # Fetch SampleTest B for exam config verification
        sample_b = parse_sample_test(client.get_text("/co/DLTest/SampleTest/B", use_cache=False))
        now_iso = utc_now_iso()
        exam_config = _build_exam_config(sample_b, verified_at=now_iso)

        prev_by_numeric = {q.sourceNumericId: q for q in prev_questions}

        # Identify which questions need /api/v1/PublicWeb/Question/{id}
        to_fetch_ids: list[int] = []
        for official_cat_id, bq in bulletin_items:
            prev_q = prev_by_numeric.get(bq.numeric_id)
            if refresh_api or not _can_reuse_previous_question(bq, prev_q, official_cat_id):
                to_fetch_ids.append(bq.numeric_id)

        api_by_id: dict[int, ApiQuestionData] = {}
        if to_fetch_ids:
            with ThreadPoolExecutor(max_workers=max(1, api_workers)) as pool:
                payloads = list(
                    pool.map(
                        lambda qid: client.get_json(
                            f"/api/v1/PublicWeb/Question/{qid}",
                            use_cache=True,
                        ),
                        to_fetch_ids,
                    )
                )
            for payload in payloads:
                parsed_api = parse_api_question(payload)
                api_by_id[parsed_api.numeric_id] = parsed_api

        existing_images = index_existing_local_media(prev_questions)
        existing_videos = index_existing_video_media(prev_questions)

        with tempfile.TemporaryDirectory(prefix="driving_content_stage_") as tmp_str:
            stage_content = Path(tmp_str) / "content"
            stage_cz = stage_content / "cz"
            stage_cz.mkdir(parents=True, exist_ok=True)
            _copy_existing_images_to_staging(cz_dir, stage_cz)

            new_questions: list[Question] = []
            for official_cat_id, bq in bulletin_items:
                dl_areas = dl_area_membership.get(bq.numeric_id, [])
                if not dl_areas:
                    raise ValidationError(
                        f"Question {bq.code} ({bq.numeric_id}) not found in any DLArea 1..9"
                    )

                if bq.numeric_id in api_by_id:
                    q_obj = _build_question_from_api(
                        bq=bq,
                        api=api_by_id[bq.numeric_id],
                        official_cat_id=official_cat_id,
                        dl_area_ids=dl_areas,
                        country_dir=stage_cz,
                        client=client,
                        existing_images=existing_images,
                        existing_videos=existing_videos,
                        download_images=download_images,
                        probe_video_head=probe_video_head,
                        redistribution_confirmed=redistribution_confirmed,
                    )
                else:
                    # Reuse verified previous question while updating licenseCategories/media
                    prev_q = prev_by_numeric[bq.numeric_id]
                    new_licenses = resolve_license_categories(dl_areas)
                    q_obj = prev_q.model_copy(update={"licenseCategories": new_licenses})
                    q_obj = q_obj.model_copy(
                        update={"contentHash": compute_question_content_hash(q_obj)}
                    )

                new_questions.append(q_obj)

            new_questions.sort(key=lambda item: item.id)
            categories = _build_categories(overview, new_questions)

            warnings = validate_questions_integrity(
                new_questions,
                categories,
                exam_config,
                country_dir=stage_cz,
                previous_questions=prev_questions or None,
                verify_local_files=True,
            )

            diff: ContentDiff = diff_datasets(
                previous_questions=prev_questions,
                new_questions=new_questions,
                previous_categories=prev_categories,
                new_categories=categories,
                previous_exam_config=prev_exam_config,
                new_exam_config=exam_config,
            )

            if not diff.has_changes and prev_manifest is not None:
                # Even if Bulletin date changed, actual question/category/exam content is identical
                return SyncReport(
                    status="unchanged",
                    country="CZ",
                    content_version=prev_manifest.contentVersion,
                    source_version=prev_manifest.sourceVersion,
                    question_count=prev_manifest.questionCount,
                    question_count_b=prev_manifest.questionCountCategoryB,
                    usable_question_count=prev_manifest.usableQuestionCount,
                    category_count=prev_manifest.categoryCount,
                    added_count=0,
                    modified_count=0,
                    removed_count=0,
                    missing_media_count=prev_manifest.missingMediaCount,
                    remote_only_media_count=prev_manifest.remoteOnlyMediaCount,
                    warnings=warnings,
                )

            questions_payload = [q.model_dump(mode="json") for q in new_questions]
            categories_payload: dict[str, Any] = {
                "schemaVersion": 1,
                "country": "CZ",
                "language": "cs",
                "categories": [c.model_dump(mode="json") for c in categories],
            }
            exam_config_payload = exam_config.model_dump(mode="json")

            q_sha, q_size = write_deterministic_json(stage_cz / "questions.json", questions_payload)
            c_sha, c_size = write_deterministic_json(
                stage_cz / "categories.json", categories_payload
            )
            e_sha, e_size = write_deterministic_json(
                stage_cz / "exam-config.json", exam_config_payload
            )

            cz_manifest = build_country_manifest(
                previous_manifest=prev_manifest,
                diff=diff,
                questions=new_questions,
                categories=categories,
                source_version=overview.source_version,
                source_bulletin_date=overview.current_date_iso,
                source_pdf_url=overview.current_pdf_url,
                files={
                    "questions": FileChecksum(
                        path="questions.json", sha256=q_sha, sizeBytes=q_size
                    ),
                    "categories": FileChecksum(
                        path="categories.json", sha256=c_sha, sizeBytes=c_size
                    ),
                    "examConfig": FileChecksum(
                        path="exam-config.json", sha256=e_sha, sizeBytes=e_size
                    ),
                },
                redistribution_confirmed=redistribution_confirmed,
                rights_notice=RIGHTS_NOTICE_CZ,
                now_iso=now_iso,
            )

            cz_manifest_payload = cz_manifest.model_dump(mode="json")
            write_deterministic_json(stage_cz / "manifest.json", cz_manifest_payload)

            new_global_manifest = build_global_manifest(
                previous_global=global_manifest,
                cz_manifest=cz_manifest,
                changed=True,
            )
            global_manifest_payload = new_global_manifest.model_dump(mode="json")
            write_deterministic_json(stage_content / "manifest.json", global_manifest_payload)

            validate_published_schemas(
                schemas_dir=schemas_dir,
                questions_payload=questions_payload,
                categories_payload=categories_payload,
                exam_config_payload=exam_config_payload,
                country_manifest_payload=cz_manifest_payload,
                global_manifest_payload=global_manifest_payload,
            )
            verify_manifest_checksums(stage_cz, cz_manifest)
            validate_global_manifest(new_global_manifest, stage_content)

            _promote_staging(stage_content, content_dir)

            return SyncReport(
                status="updated",
                country="CZ",
                content_version=cz_manifest.contentVersion,
                source_version=cz_manifest.sourceVersion,
                question_count=cz_manifest.questionCount,
                question_count_b=cz_manifest.questionCountCategoryB,
                usable_question_count=cz_manifest.usableQuestionCount,
                category_count=cz_manifest.categoryCount,
                added_count=len(diff.addedIds),
                modified_count=len(diff.modifiedIds),
                removed_count=len(diff.removedIds),
                missing_media_count=cz_manifest.missingMediaCount,
                remote_only_media_count=cz_manifest.remoteOnlyMediaCount,
                warnings=warnings,
            )
    except (EtestyClientError, StructureChangedError, ValidationError) as exc:
        fallback_ver = prev_manifest.contentVersion if prev_manifest else 0
        fallback_src = prev_manifest.sourceVersion if prev_manifest else None
        fallback_q = prev_manifest.questionCount if prev_manifest else 0
        fallback_qb = prev_manifest.questionCountCategoryB if prev_manifest else 0
        fallback_usable = prev_manifest.usableQuestionCount if prev_manifest else 0
        fallback_cat = prev_manifest.categoryCount if prev_manifest else 0
        fallback_missing = prev_manifest.missingMediaCount if prev_manifest else 0
        fallback_remote = prev_manifest.remoteOnlyMediaCount if prev_manifest else 0
        return SyncReport(
            status="error",
            country="CZ",
            content_version=fallback_ver,
            source_version=fallback_src,
            question_count=fallback_q,
            question_count_b=fallback_qb,
            usable_question_count=fallback_usable,
            category_count=fallback_cat,
            added_count=0,
            modified_count=0,
            removed_count=0,
            missing_media_count=fallback_missing,
            remote_only_media_count=fallback_remote,
            warnings=[],
            error_message=str(exc),
        )


def validate_existing_repo(repo_root: Path) -> None:
    """Validate existing content/ files and schemas without network calls."""
    content_dir = repo_root / "content"
    schemas_dir = repo_root / "schemas"
    cz_dir = content_dir / "cz"

    global_manifest, cz_manifest, questions, categories, exam_config = _load_previous_state(
        content_dir
    )
    if (
        global_manifest is None
        or cz_manifest is None
        or not questions
        or categories is None
        or exam_config is None
    ):
        raise ValidationError("Missing content files under content/cz/")

    validate_questions_integrity(
        questions,
        categories,
        exam_config,
        country_dir=cz_dir,
        previous_questions=None,
        verify_local_files=True,
    )
    verify_manifest_checksums(cz_dir, cz_manifest)
    validate_global_manifest(global_manifest, content_dir)
    validate_published_schemas(
        schemas_dir=schemas_dir,
        questions_payload=json.loads((cz_dir / "questions.json").read_text(encoding="utf-8")),
        categories_payload=json.loads((cz_dir / "categories.json").read_text(encoding="utf-8")),
        exam_config_payload=json.loads((cz_dir / "exam-config.json").read_text(encoding="utf-8")),
        country_manifest_payload=json.loads((cz_dir / "manifest.json").read_text(encoding="utf-8")),
        global_manifest_payload=json.loads(
            (content_dir / "manifest.json").read_text(encoding="utf-8")
        ),
    )


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for synchronizing or validating driving exam content."""
    parser = argparse.ArgumentParser(description="Sync official driving exam content.")
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path("."),
        help="Repository root directory (default: current directory)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force full content check even if Bulletin sourceVersion is unchanged",
    )
    parser.add_argument(
        "--refresh-api",
        action="store_true",
        help="Re-fetch /api/v1/PublicWeb/Question/{id} for all questions",
    )
    parser.add_argument(
        "--no-download-images",
        action="store_true",
        help="Skip downloading image files locally (marks image questions unusable offline)",
    )
    parser.add_argument(
        "--no-probe-videos",
        action="store_true",
        help="Skip HTTP HEAD metadata probes for remote video URLs",
    )
    parser.add_argument(
        "--redistribution-confirmed",
        action="store_true",
        help="Mark downloaded media as cleared for public redistribution",
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Validate existing content files against schemas and checksums offline",
    )
    parser.add_argument(
        "--summary-file",
        type=Path,
        default=None,
        help="Optional path to write Markdown sync report (e.g. GITHUB_STEP_SUMMARY)",
    )
    args = parser.parse_args(argv)

    repo_root = args.repo_root.resolve()
    if args.validate_only:
        validate_existing_repo(repo_root)
        print("Validation passed.")
        return 0

    with EtestyClient(cache_dir=repo_root / ".cache" / "http") as client:
        report = sync_cz(
            repo_root=repo_root,
            client=client,
            force=args.force,
            refresh_api=args.refresh_api,
            download_images=not args.no_download_images,
            probe_video_head=not args.no_probe_videos,
            redistribution_confirmed=args.redistribution_confirmed,
        )

    markdown = report.to_markdown()
    print(markdown)
    if args.summary_file is not None:
        args.summary_file.parent.mkdir(parents=True, exist_ok=True)
        with args.summary_file.open("a", encoding="utf-8") as handle:
            handle.write(markdown)

    return 1 if report.status == "error" else 0


if __name__ == "__main__":
    raise SystemExit(main())
