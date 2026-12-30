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
- Test: `uv run pytest` (browser tests are skipped with a hint while the browser is missing)
- Browser for the browser tests, once and after Playwright updates:
  `uv run playwright install --only-shell chromium`
- Open the trace of a failed browser test: `uv run playwright show-trace test-results/<file>.zip`
- Lint and format: `uv run ruff check --fix && uv run ruff format`
- Docker smoke test: `./scripts/docker-smoke.sh`
- Prepare a release: `uv run python scripts/release.py <major|minor|patch>` (see Release)
- Run locally: `uv run uvicorn app.main:app --host 0.0.0.0 --port 8765`
- Run with Docker Compose: `docker compose up -d --build`

## Structure & Workflows

- `app/` — FastAPI application (`main.py`, `account.py`, `service.py`, `db.py`, `migrations.py`, `backup.py`, `readwise.py`,
  `gemini.py`, `frame.py`, `errors.py`, `scheduler.py`, `text_window.py`, `config.py`, and
  `static/` for the
  `/` web app, its PWA files and `/tv`)
- `assets/examples/` — resized sample artworks shown in `README.md`
- `assets/logo-light.svg`, `assets/logo-dark.svg` — logo shown in `README.md`; the app icon
  source is `app/static/icons/icon.svg` (the icon PNGs are rendered from it)
- `assets/screenshots/` — web app screenshots shown in `README.md` (sample data only)
- `scripts/` — release helper (`release.py`) and hardened container smoke test (`docker-smoke.sh`)
- `tests/` — `pytest` unit & integration test suite (`test_core.py`, `test_operations.py`, `test_access.py`, `test_release.py`) and
  browser tests of the main flows in `/` and `/tv` (`test_browser.py`, Playwright for Python);
  `conftest.py` keeps all tests away from `.env`, credentials and `data/`
- `Dockerfile` & `compose.yaml` — hardened multi-stage container build (non-root UID 1000, read-only rootfs, healthcheck) and local deployment
- `.github/workflows/ci.yml` — `uv sync --locked`, `ruff check`, `ruff format --check`, `pytest` including the browser tests (traces of failures as artifact `browser-traces`), Docker smoke test, and GHCR/GitHub release on `main`
- `.github/workflows/workflow-lint.yml` — `actionlint` and `zizmor`
- `.github/workflows/dependabot-auto-merge.yml` & `.github/dependabot.yml`

## Release

Semantic Versioning (`vX.Y.Z`) with `CHANGELOG.md` (Keep a Changelog).
`pyproject.toml` (and `uv.lock`) holds the version. While on `0.x`, a MINOR
bump means new features or a breaking change, and a PATCH bump means fixes only.

1. Every pull request with user-visible changes (entries under `## [Unreleased]`)
   also releases them: run `uv run python scripts/release.py <major|minor|patch>`
   in that branch. It moves `[Unreleased]` into a dated section, updates the
   compare links, and bumps `pyproject.toml` and `uv.lock`. Commit all three
   files with the change.
2. After the merge to `main`, the `release` job in `.github/workflows/ci.yml`
   waits for `test` and `docker`, pushes `ghcr.io/sg303/readframe:<version>`
   (plus `:<major.minor>`), creates tag `v<version>` on the merge commit, and
   publishes the GitHub release with the changelog section as notes
   (`uv run python scripts/release.py notes`). Verify that this job succeeded.
3. Never create, move, or reuse tags, releases, or image versions by hand. A
   version is released once; if the tag already exists, the job does nothing.
   Note: new GHCR packages start private — the owner makes them public once in
   the GitHub package settings.

`tests/test_release.py` fails when `pyproject.toml`, `uv.lock`, and
`CHANGELOG.md` disagree about the current version.

## Conventions

- **Storage:** Append migrations to `MIGRATIONS` in version order. Never edit a
  released step or use `executescript` inside one. Keep the verified pre-migration
  snapshot separate from the 14 daily copies in `BACKUP_DIR` (default
  `DATA_DIR/backups`). Test restore only with synthetic files.
- **Primary display target:** Samsung The Frame native Art Mode via local
  WebSocket API (`samsungframetv`, port 8002, token stored in gitignored
  `data/frame_token.txt`). Always capture the active artwork `content_id`
  before a reading session, upload temporary 3840x2160 JPEGs with
  `matte="none"`, restore the original `content_id` when the session ends
  (manual or inactivity timeout), and delete temporary uploads from the TV.
  Only push when `artmode == "on"`.
- **Fallback display:** Borderless fullscreen `/tv` web route serving resized
  1080p derivatives (`/api/tv/image/{key}`, current display only, never fall back to full size), SSE live updates, and
  optional evening dimming (21:00–07:00).
- **Account transition:** Keep login optional. With `READFRAME_API_TOKEN` set, require
  the existing token or a local session for controls, state and gallery files.
  Only the current display copy is public. Keep setup-code private. Reset the
  password with `uv run python -m app.account`. Only retry explicit access
  rejections before handler execution, never ambiguous failures.
- **Program keys:** Only a signed-in session manages keys under `/api/account/keys`.
  Authorization takes priority over all other credentials. Only GET `/api/v1/status`
  accepts program keys. Keep the response limited to the painting switch. Declare
  `x-access` on each route and keep new routes closed to program keys.
- **Web app (`/`):** Plain HTML/CSS/JS in `app/static/` without a build step.
  Everyday, calm, artwork first. Graphite surfaces, slate accent, local JetBrains
  Mono (OFL), light/dark/system. Display, Pictures, Books and More use a sidebar
  from 900 px and bottom navigation below. Keep TV styling separate.
  Use English source labels and the German catalogue in `de.js`. Translate
  before inserting data. Preferences are per browser (`preferences.js`).
  When changing incompatible markup, use a new script pathname and shell
  version. Keep the old script routes for upgrades from installed apps.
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
  ahead of any paid call in `run_poll_cycle`. While painting in Art Mode, the
  Frame's motion timer is off; the user's value is kept in `saved_motion_timer`
  until the TV has accepted it back.
- **Book opt-in & style routing:** Track only explicitly enabled EPUBs. Route
  painterly styles (`museum_oil`, `impressionism`, `watercolor`, `ink_wash`) to
  `GEMINI_OIL_IMAGE_MODEL` (`gemini-3-pro-image`) and photographic styles
  (`cinema_65mm`, `bw_fine_art`) to `GEMINI_IMAGE_MODEL` (`gemini-nano-banana-3`).
- **Error messages:** Only text from `UserFacingError` (`app/errors.py`) may reach the
  client, in responses and in the state. Everything else gets a general message from
  `client_message`, and the details go to the server log without secrets.
- **Browser tests:** Cover main flows only, without screenshot comparison. They use fakes for
  Readwise, Gemini and the Frame, and any request to another host must keep failing the test,
  in the browser and in the server. Never use fixed waits: `open_page` freezes the page clock,
  so move time with `page.clock`. In CI a missing browser is a failure, never a skip.
- **Privacy:** Never commit `.env`, TV tokens, cached book HTML (`data/books/`),
  SQLite databases, or generated artwork (`data/images/`). Use generic example
  IPs (`192.0.2.50`) and domains (`example.com`) in all docs and tests.

## Deviations from baseline

- App standard, UI and translation files: keep the existing FastAPI and plain
  HTML/CSS/JS stack. English labels double as translation keys without a build step.
- App standard, access: optional account and shared token during the approved
  transition. Only the current browser display copy is public on protected installs.
