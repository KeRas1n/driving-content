"""End-to-end offline synchronization tests using mock HTTP transport and HTML fixtures."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import httpx

from src.models import CountryManifest
from src.sources.cz.categories import CZECH_CATEGORIES
from src.sources.cz.client import EtestyClient
from src.sync import sync_cz

FIXTURES = Path(__file__).parent / "fixtures"
SCHEMAS = Path(__file__).resolve().parent.parent / "schemas"
PNG_BYTES = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDRmock-image"


def _build_synthetic_bulletin_page(spec_idx: int, count: int, start_id: int) -> str:
    panels: list[str] = []
    for offset in range(count):
        qid = start_id + offset
        code = f"RP99{spec_idx}{offset:04d}"
        panels.append(
            f"""
            <div class="QuestionPanel">
                <div class="QuestionText">
                    <span class="QuestionCode">[{code}]</span>
                    <span class="QuestionChangeDate">(08.10.2026 0:00:00)</span>
                </div>
                <div class="QuestionImagePanel">
                    <div class="question-image">
                        <img src="/binary_content_storage/Q_W_{qid}.png">
                    </div>
                    <div>Otázka {code} s českou diakritikou?</div>
                </div>
                <div class="AnswersPanel">
                    <div id="answer-container-{qid}">
                        <div>
                            <span class="answer-checkbox">A</span>
                            <div data-isCorrect="True" class="answer-text">Správná volba</div>
                        </div>
                        <div>
                            <span class="answer-checkbox">B</span>
                            <div data-isCorrect="False" class="answer-text">Chybná volba</div>
                        </div>
                    </div>
                </div>
            </div>
            """
        )
    return (
        f"<html><body><div class='container'>{''.join(panels)}"
        "<input id='pageNumber' value='1'><span>z 1</span></div></body></html>"
    )


def _setup_workspace(tmp_path: Path) -> Path:
    shutil.copytree(SCHEMAS, tmp_path / "schemas")
    (tmp_path / "content").mkdir()
    return tmp_path


def test_sync_end_to_end_unchanged_modified_and_failure_preservation(tmp_path: Path) -> None:
    repo = _setup_workspace(tmp_path)
    bulletin_html = (FIXTURES / "bulletin.html").read_text(encoding="utf-8")
    sample_b_html = (FIXTURES / "sample_test_b.html").read_text(encoding="utf-8")

    # Build deterministic category pages covering all 7 categories with enough questions for Exam B
    state: dict[str, object] = {
        "version": "20261008_195641",
        "modified_text": False,
        "broken_source": False,
    }

    cat_pages: dict[str, str] = {}
    dl_areas: dict[int, list[int]] = {i: [] for i in range(1, 10)}
    api_payloads: dict[int, dict[str, object]] = {}

    next_id = 1000
    for s_idx, spec in enumerate(CZECH_CATEGORIES):
        n = spec.exam_b_question_count + 1
        cat_pages[spec.bulletin_id] = _build_synthetic_bulletin_page(s_idx, n, next_id)
        for offset in range(n):
            qid = next_id + offset
            code = f"RP99{s_idx}{offset:04d}"
            target_area = spec.dl_area_ids[1] if len(spec.dl_area_ids) > 1 else spec.dl_area_ids[0]
            dl_areas[target_area].append(qid)
            api_payloads[qid] = {
                "id": qid,
                "questionCode": code,
                "questionText": f"Otázka {code} s českou diakritikou?",
                "explanationNote": None,
                "basketScopeId": spec.basket_scope_id,
                "pointsCount": spec.points_per_question,
                "validFrom": "2026-10-08T00:00:00",
                "validTo": "2099-12-31T00:00:00",
                "correctAnswerId": qid * 10 + 1,
                "mediaContent": {
                    "mediaUrl": f"/binary_content_storage/Q_W_{qid}.png",
                    "mediaDataHash": "h1",
                    "mediaFormatCode": "image_png",
                    "isFullScreen": False,
                },
                "questionAnswers": [
                    {
                        "answerId": qid * 10 + 1,
                        "multilingualAnswerTexts": {"cs": "Správná volba"},
                        "mediaContent": None,
                        "sortOrder": 1,
                    },
                    {
                        "answerId": qid * 10 + 2,
                        "multilingualAnswerTexts": {"cs": "Chybná volba"},
                        "mediaContent": None,
                        "sortOrder": 2,
                    },
                ],
            }
        next_id += n

    # Make sure DLArea 2 and 4 also have at least 1 shared item so parser stays non-empty
    dl_areas[2].append(dl_areas[3][0])
    dl_areas[4].append(dl_areas[3][0])

    def handler(request: httpx.Request) -> httpx.Response:
        if state["broken_source"]:
            return httpx.Response(503)
        path = request.url.path
        if path == "/ro/Bulletin":
            html = bulletin_html.replace("20261008_195641", str(state["version"]))
            return httpx.Response(200, text=html)
        if path == "/ro/Bulletin/List":
            cid = request.url.params.get("id", "")
            html = cat_pages[cid]
            if state["modified_text"] and cid == "52":
                html = html.replace(
                    "Otázka RP9900000 s českou diakritikou?",
                    "Upravená otázka RP9900000 s českou diakritikou?",
                )
            return httpx.Response(200, text=html)
        if path == "/ro/DLArea/Index":
            aid = int(request.url.params.get("id", "1"))
            return httpx.Response(
                200,
                text=(
                    f"<script>const areaTitle = 'Area {aid}';"
                    f"const questionList={json.dumps(dl_areas[aid])};</script>"
                ),
            )
        if path == "/co/DLTest/SampleTest/B":
            return httpx.Response(200, text=sample_b_html)
        if path.startswith("/api/v1/PublicWeb/Question/"):
            qid = int(path.rsplit("/", 1)[-1])
            payload = dict(api_payloads[qid])
            if state["modified_text"] and qid == 1000:
                payload["questionText"] = "Upravená otázka RP9900000 s českou diakritikou?"
            return httpx.Response(200, json=payload)
        if re.match(r"^/binary_content_storage/Q_W_\d+\.png$", path):
            return httpx.Response(200, content=PNG_BYTES, headers={"Content-Type": "image/png"})
        return httpx.Response(404)

    client = EtestyClient(
        max_retries=0,
        min_interval_seconds=0.0,
        transport=httpx.MockTransport(handler),
    )
    try:
        # 1. Initial import -> version 1
        r1 = sync_cz(repo_root=repo, client=client, probe_video_head=False)
        assert r1.status == "updated"
        assert r1.content_version == 1
        assert r1.added_count == r1.question_count == 25 + 7
        assert r1.missing_media_count == 0

        # 2. Second run with unchanged Bulletin version -> status unchanged, timestamp kept
        manifest_before = CountryManifest.model_validate_json(
            (repo / "content" / "cz" / "manifest.json").read_text(encoding="utf-8")
        )
        r2 = sync_cz(repo_root=repo, client=client, probe_video_head=False)
        assert r2.status == "unchanged"
        assert r2.content_version == 1
        manifest_after = CountryManifest.model_validate_json(
            (repo / "content" / "cz" / "manifest.json").read_text(encoding="utf-8")
        )
        assert manifest_after.updatedAt == manifest_before.updatedAt

        # 3. Upstream modification -> version bumps to 2 and modified_count == 1
        state["version"] = "20261101_120000"
        state["modified_text"] = True
        r3 = sync_cz(repo_root=repo, client=client, probe_video_head=False)
        assert r3.status == "updated"
        assert r3.content_version == 2
        assert r3.modified_count == 1
        assert r3.added_count == 0
        assert r3.removed_count == 0

        # 4. Upstream outage -> error reported, previous v2 database preserved intact
        state["broken_source"] = True
        r4 = sync_cz(repo_root=repo, client=client, probe_video_head=False)
        assert r4.status == "error"
        assert r4.content_version == 2
        preserved = CountryManifest.model_validate_json(
            (repo / "content" / "cz" / "manifest.json").read_text(encoding="utf-8")
        )
        assert preserved.contentVersion == 2
        assert preserved.sourceVersion == "20261101_120000"
    finally:
        client.close()
