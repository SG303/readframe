# readframe

Self-hosted home-server application that tracks live EPUB reading progress in
Readwise Books, curates spoiler-free 16:9 scene illustrations via the Google
Gemini API, and pushes native 4K artwork to a Samsung The Frame in Art Mode
(restoring the previous artwork after each reading session), with a browser
display fallback (`/tv`) and a mobile-friendly gallery/control UI (`/`). Public
repository.

Follows the SG303 baseline v2 (`sgstack/global/AGENTS.md`,
`sgstack/baseline/tools.md`). If you cannot read those: work on a branch,
open a PR, merge only with green checks (squash); never commit secrets or
personal data; English for everything in the repo; talk to me in German.

## Commands

- Setup: `uv sync`
- Test: `uv run pytest`
- Lint and format: `uv run ruff check --fix && uv run ruff format`
- Run locally: `uv run uvicorn app.main:app --host 0.0.0.0 --port 8765`
- Run with Docker Compose: `docker compose up -d --build`

## Structure & Workflows

- `app/` — FastAPI application (`main.py`, `service.py`, `db.py`, `readwise.py`,
  `gemini.py`, `frame.py`, `scheduler.py`, `text_window.py`, `config.py`, and
  `static/` for the
  `/` web app, its PWA files and `/tv`)
- `assets/examples/` — resized sample artworks shown in `README.md`
- `assets/screenshots/` — web app screenshots shown in `README.md` (sample data only)
- `tests/` — `pytest` unit & integration test suite (`test_core.py`)
- `Dockerfile` & `compose.yaml` — container build and local deployment
- `.github/workflows/ci.yml` — `uv sync --locked`, `ruff check`, `ruff format --check`, `pytest`
- `.github/workflows/workflow-lint.yml` — `actionlint` and `zizmor`
- `.github/workflows/dependabot-auto-merge.yml` & `.github/dependabot.yml`

## Release

Semantic Versioning with `vX.Y.Z` tags and Keep a Changelog entries in
`CHANGELOG.md`.

## Conventions

- **Primary display target:** Samsung The Frame native Art Mode via local
  WebSocket API (`samsungframetv`, port 8002, token stored in gitignored
  `data/frame_token.txt`). Always capture the active artwork `content_id`
  before a reading session, upload temporary 3840x2160 JPEGs with
  `matte="none"`, restore the original `content_id` when the session ends
  (manual or inactivity timeout), and delete temporary uploads from the TV.
  Only push when `artmode == "on"`.
- **Fallback display:** Borderless fullscreen `/tv` web route serving resized
  1080p derivatives (`/api/images/{id}/file?size=tv`), SSE live updates, and
  optional evening dimming (21:00–07:00).
- **Web app (`/`):** Plain HTML/CSS/JS in `app/static/` without a build step.
  "Ambilight" design: black room, white controls, the artwork is the only colour.
  It polls `/api/state` and must never subscribe to `/api/tv/events`, because
  every subscriber counts as a present display and enables paid generation. Add
  new shell files to `SHELL` in `sw.js`; the worker must not cache `/api/` or `/tv`.
- **Spoiler protection:** `app/text_window.py` maps Readwise `reading_progress`
  using cumulative character offsets with an explicit backward safety margin;
  never reads ahead at `0%` or after rewinds.
- **API & cost hygiene:** Pass the Gemini API key strictly in the
  `x-goog-api-key` header (never as a URL query parameter). Track daily
  generation attempts independently of surviving gallery images in local time
  (`TIMEZONE`, default `Europe/Zurich`), gate automatic generation on active
  display presence (Frame Art Mode on or `/tv` connected), and enforce
  cooldowns after curator skips and exponential backoff on failures.
- **Painting sessions:** Automatic generation is off by default (`paused` setting)
  and only starts by an explicit user action. `should_stop_painting` turns it off
  again after `session_idle_minutes` without reading progress; keep that check
  ahead of any paid call in `run_poll_cycle`.
- **Book opt-in & style routing:** Track only explicitly enabled EPUBs. Route
  painterly styles (`museum_oil`, `impressionism`, `watercolor`, `ink_wash`) to
  `GEMINI_OIL_IMAGE_MODEL` (`gemini-3-pro-image`) and photographic styles
  (`cinema_65mm`, `bw_fine_art`) to `GEMINI_IMAGE_MODEL` (`gemini-nano-banana-3`).
- **Privacy:** Never commit `.env`, TV tokens, cached book HTML (`data/books/`),
  SQLite databases, or generated artwork (`data/images/`). Use generic example
  IPs (`192.0.2.50`) and domains (`example.com`) in all docs and tests.

## Deviations from baseline

none
