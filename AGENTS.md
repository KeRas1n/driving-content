# Agent Instructions for `driving-content`

## Repository Purpose

This repository ingests, validates, versions, and stores official driving theory exam question banks as deterministic JSON datasets and verified static image assets for mobile applications (React Native + Expo + SQLite).

## Core Rules

1. **Official Sources Only**: Only fetch data from verified government domains allowlisted in `src/sources/<country>/client.py` (for Czechia: `etesty.md.gov.cz` and `etesty.azureedge.net`).
2. **Never Modify Exam Content**: Never translate, paraphrase, or AI-generate question wording, answer options, or correct answer IDs. Preserve UTF-8 Czech diacritics (`ensure_ascii=False`).
3. **Never Guess Answers or License Scope**: Both `correctAnswerId` and `points` must be cross-verified against official HTML/API payloads. Category B scope must come from official `DLArea` memberships (`DLArea 3 [B]` + shared areas `1, 5, 6, 7, 8, 9`).
4. **Media & Rights Discipline**:
   - Store verified images under `content/<country>/media/images/<sha256>.<ext>` using content-hashed filenames.
   - Do not commit large `.mp4` video binaries to Git; record verified metadata with `availability: "remote_only"` and `r2Key` for future Cloudflare R2 hosting.
   - Any question whose required media is not locally available must have `isUsableForTesting: false`.
   - Do not make the repository public or flip `redistributionConfirmed` to `true` without explicit confirmation of reuse/redistribution rights.
5. **Safe & Polite Scraping**: Always enforce rate limits, bounded concurrency, timeouts, exponential backoff, `Retry-After` handling on HTTP 429, and conditional `ETag`/`Last-Modified` caching.
6. **Atomic Updates**: Always stage and validate in a temporary directory before promoting to `content/`. Keep the previous working dataset intact on any parse, network, schema, or partial-scrape failure.
7. **Deterministic Versioning**: Increment `contentVersion` and update `updatedAt` only when canonical question, category, or exam-config content actually changes. Never create empty commits.
8. **Offline CI Tests**: Tests under `tests/` must run completely offline using local fixtures and `httpx.MockTransport` — never hit government servers during `pytest`.

## Common Commands

```bash
# Run lint & format checks
ruff check .
ruff format --check .

# Run offline tests
pytest

# Validate existing content & schemas offline
python -m src.sync --validate-only

# Run live Czech sync
python -m src.sync
```
