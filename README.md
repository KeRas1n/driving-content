# driving-content

Automated ingestion, validation, deterministic versioning, and storage of official driving theory exam question banks as JSON datasets and verified static image assets for mobile applications (React Native + Expo + SQLite).

Currently supports **Czechia (`CZ`)** using official data from the Ministry of Transport of the Czech Republic (**eTesty**). Designed for multi-country expansion (such as Slovakia `SK`).

> [!IMPORTANT]
> **Content Rights & Licensing Separation**
> Any open-source license on the source code, schemas, and automation scripts in this repository does **not** extend to the official exam questions, answers, images, or videos under `content/`. Keep this repository **private** and do not redistribute questions or media publicly without explicit licensing confirmation from the Ministry of Transport of the Czech Republic and applicable rights holders.

---

## 1. Official Data Sources

- **Electronic Bulletin (Věstník dopravy):** `https://etesty.md.gov.cz/ro/Bulletin`
- **Bulletin Question Lists:** `https://etesty.md.gov.cz/ro/Bulletin/List?id={52..58}`
- **Practice Areas & License Group Partitioning:** `https://etesty.md.gov.cz/ro/DLArea/Index?id={1..9}`
- **Official Category B Sample Exam Configuration:** `https://etesty.md.gov.cz/co/DLTest/SampleTest/B`
- **Question Detail JSON Endpoint (used by eTesty web UI):** `https://etesty.md.gov.cz/api/v1/PublicWeb/Question/{id}`
- **Ministry Reuse Policy Reference (Act No. 106/1999 Coll.):** `https://md.gov.cz/Ministerstvo/Zadost-o-poskytnuti-informace-%281%29/Poskytnute-informace/Testove-otazky-%281%29`

### Observed Source Behavior & Known Limitations

- `https://etesty.md.gov.cz/robots.txt` returns HTTP `404`.
- Official Bulletin PDFs are published alongside a dated version identifier (for example `etesty_za_20261008_195641.pdf`).
- Only thematic category `53` (*Znalost zásad bezpečné jízdy a ovládání vozidla*) is explicitly partitioned by license group in `DLArea`: `id=2` (`[A]`), `id=3` (`[B]`), and `id=4` (`[C,D]`). The remaining six categories (`DLArea 1, 5, 6, 7, 8, 9`) are shared across driving license categories.
- The Ministry information page on `md.gov.cz` is gated behind an anti-bot CAPTCHA in automated HTTP clients, so the repository does not scrape `md.gov.cz` directly. Based on published Ministry guidance under Act No. 247/2000 Coll. and Copyright Act No. 121/2000 Coll., newer questions and multimedia created with partners (e.g., Asociace autoškol ČR) may be subject to third-party rights. Accordingly, `redistributionConfirmed` defaults to `false`.
- Video assets (`.mp4`) are **not** committed to Git; only verified metadata (`sourceUrl`, `sourceHash`, `mimeType`, `sizeBytes`, `r2Key`) is recorded. Questions requiring remote-only video or missing local images are explicitly flagged `isUsableForTesting: false`.

---

## 2. Repository Structure

```text
driving-content/
├── .github/workflows/
│   ├── ci.yml                  # Ruff lint/format, pytest, offline schema validation
│   └── sync-content.yml        # Daily 03:17 UTC & manual sync workflow
├── content/
│   ├── manifest.json           # Global country index
│   └── cz/
│       ├── manifest.json       # CZ metadata, contentVersion, SHA-256 checksums
│       ├── questions.json      # Canonical sorted Czech question array
│       ├── categories.json     # 7 official thematic categories
│       ├── exam-config.json    # Official Category B exam rules (25 Q / 50 pts / 30 min)
│       └── media/images/       # Content-hashed images (<sha256>.<ext>)
├── schemas/
│   ├── question.schema.json
│   ├── categories.schema.json
│   ├── exam-config.schema.json
│   └── manifest.schema.json
├── src/
│   ├── models.py
│   ├── media.py
│   ├── validator.py
│   ├── versioning.py
│   ├── sync.py
│   └── sources/cz/
│       ├── categories.py
│       ├── client.py
│       └── parser.py
└── tests/
    ├── fixtures/               # Offline HTML & JSON fixtures from eTesty
    └── test_*.py
```

---

## 3. Local Usage

Requires **Python 3.12+**.

```bash
python -m venv .venv
# Linux/macOS:
source .venv/bin/activate
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1

pip install -e ".[dev]"
```

### Commands

```bash
# Run synchronization (skips work if Bulletin sourceVersion is unchanged)
python -m src.sync

# Force full verification against all categories & API payloads
python -m src.sync --force

# Validate existing content/ files against JSON Schemas & SHA-256 checksums offline
python -m src.sync --validate-only

# Run offline tests & linting
pytest
ruff check .
ruff format --check .
```

---

## 4. Manual GitHub Actions Sync

The `.github/workflows/sync-content.yml` workflow runs automatically every day at `03:17 UTC`.

To trigger a manual run:
1. Open the repository on GitHub and go to **Actions → Sync Driving Content**.
2. Click **Run workflow**.
3. Optionally enable **Force full content re-verification** if you want to verify all questions even when the Bulletin date string has not changed.
4. Review the generated Job Summary for question counts, diffs, media counts, and `contentVersion`.

If no canonical changes are detected, the workflow exits cleanly without creating an empty commit. If parsing or validation fails (including the >10% partial-scrape guard), the previous working dataset remains untouched.

---

## 5. JSON Data Formats

### `content/manifest.json` (Global Manifest)

Lists supported countries, their `manifestPath`, `contentVersion`, `questionCount`, and `updatedAt`.

### `content/cz/manifest.json` (Country Manifest)

Tracks `contentVersion` (monotonic integer incremented **only** when canonical content changes), `sourceVersion` (official Bulletin timestamp), `updatedAt`, counts (`questionCount`, `questionCountCategoryB`, `usableQuestionCount`, `missingMediaCount`, `remoteOnlyMediaCount`), and `files` SHA-256 checksums.

### `content/cz/questions.json`

Sorted deterministically by `id` (`CZ-RP...`), encoded in UTF-8 with preserved Czech diacritics:

```json
{
  "id": "CZ-RP2110014",
  "sourceId": "RP2110014",
  "sourceNumericId": 5383,
  "country": "CZ",
  "language": "cs",
  "licenseCategories": ["A", "B", "BE", "C", "CE", "D", "DE"],
  "categoryId": "traffic_rules",
  "officialCategoryId": "52",
  "basketScopeId": 9,
  "text": "Technickou silniční kontrolou se mimo jiné rozumí kontrola technického stavu vozidla. Řidič motorového vozidla je povinen:",
  "explanationNote": null,
  "answers": [
    {
      "id": "A",
      "sourceAnswerId": 3429343,
      "text": "Na výzvu policisty podrobit vozidlo technické silniční kontrole, pouze pokud uplynula doba 1 roku od řádné technické prohlídky vozidla.",
      "media": null
    },
    {
      "id": "B",
      "sourceAnswerId": 3429344,
      "text": "Na výzvu policisty podrobit vozidlo technické silniční kontrole.",
      "media": null
    },
    {
      "id": "C",
      "sourceAnswerId": 3429345,
      "text": "Na výzvu policisty podrobit vozidlo technické silniční kontrole v případě, kdy vozidlo vykazuje nebezpečnou závadu.",
      "media": null
    }
  ],
  "correctAnswerId": "B",
  "correctSourceAnswerId": 3429344,
  "points": 2,
  "media": [
    {
      "kind": "image",
      "sourceUrl": "https://etesty.md.gov.cz/binary_content_storage/Q_W_5383.png",
      "sourceHash": "96754849cb132c3aa988427d8f11642521bafcf37ff474250e21eb5d035fa034",
      "mimeType": "image/png",
      "sizeBytes": 12345,
      "localPath": "media/images/<sha256>.png",
      "sha256": "<sha256>",
      "r2Key": "cz/media/images/<sha256>.png",
      "isFullScreen": false,
      "availability": "local",
      "redistributionConfirmed": false
    }
  ],
  "isUsableForTesting": true,
  "unusableReason": null,
  "sourceUpdatedAt": "2021-10-24T00:00:00",
  "validFrom": "2021-10-24T00:00:00",
  "validTo": "2100-01-01T00:00:00",
  "sourceUrl": "https://etesty.md.gov.cz/ro/Bulletin/List?id=52",
  "contentHash": "<sha256>"
}
```

### `content/cz/categories.json` & `content/cz/exam-config.json`

- `categories.json` separates thematic categories (`traffic_rules`, `safe_driving`, `traffic_signs`, `traffic_situations`, `vehicle_conditions`, `related_regulations`, `medical_aid`) from driving license groups (`licenseCategories`).
- `exam-config.json` stores the verified Category B exam rules: **25 questions**, **30 minutes**, **50 max points**, **43 passing points**, and the exact per-category distribution (`10 / 4 / 3 / 3 / 2 / 2 / 1`).

---

## 6. Versioning & Mobile App Integration (React Native + Expo + SQLite)

### Avoiding Mixed-Version Reads

Never fetch `manifest.json` from `main` and then `questions.json` from `main` in separate unpinned requests if a sync commit might land in between. Instead:

1. Check the latest commit SHA on `main` via GitHub API (or fetch `content/manifest.json` / `content/cz/manifest.json` via a release tag or commit SHA).
2. Download all files (`manifest.json`, `questions.json`, `categories.json`, `exam-config.json`, and `media/images/*`) from that **exact commit SHA** (or Git tag such as `cz-v1`).
3. Verify every downloaded file's **SHA-256** against `cz/manifest.json -> files.<key>.sha256` before swapping rows inside a single SQLite transaction.

### Example `raw.githubusercontent.com` URLs

Replace `<OWNER>` and `<COMMIT_SHA>` (or `main` when checking for updates):

- Global manifest (latest):
  `https://raw.githubusercontent.com/<OWNER>/driving-content/main/content/manifest.json`
- Country manifest (pinned to commit):
  `https://raw.githubusercontent.com/<OWNER>/driving-content/<COMMIT_SHA>/content/cz/manifest.json`
- Questions (pinned to commit):
  `https://raw.githubusercontent.com/<OWNER>/driving-content/<COMMIT_SHA>/content/cz/questions.json`
- Categories (pinned to commit):
  `https://raw.githubusercontent.com/<OWNER>/driving-content/<COMMIT_SHA>/content/cz/categories.json`
- Exam config (pinned to commit):
  `https://raw.githubusercontent.com/<OWNER>/driving-content/<COMMIT_SHA>/content/cz/exam-config.json`
- Question image (pinned to commit):
  `https://raw.githubusercontent.com/<OWNER>/driving-content/<COMMIT_SHA>/content/cz/<localPath>`

> For private repositories, requests to `raw.githubusercontent.com` or GitHub API require an authenticated backend/CDN proxy or release distribution channel once rights are confirmed; do not embed GitHub tokens in mobile client binaries.

### Future Cloudflare R2 Migration

Every `MediaItem` already computes `r2Key` (e.g. `cz/media/images/<sha256>.png` and `cz/media/videos/<hash>.mp4`). When migrating media to Cloudflare R2, sync `content/<country>/media/` to the R2 bucket under those exact keys and resolve `https://<r2-domain>/<r2Key>` in the app.

---

## 7. Adding a New Country (e.g., Slovakia `SK`)

1. Create `src/sources/sk/` with `client.py`, `parser.py`, and `categories.py` targeting only verified official government URLs.
2. Emit Pydantic `Question`, `Category`, `ExamConfig`, and `CountryManifest` models matching `schemas/*.schema.json`.
3. Add a `sync_sk()` call in `src/sync.py` and register `"SK"` in `build_global_manifest()` so `content/manifest.json` lists both `CZ` and `SK`.
4. Add offline HTML/JSON fixtures and tests under `tests/`.
