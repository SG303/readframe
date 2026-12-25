# readframe

Self-hosted home-server application that tracks live EPUB reading progress in
Readwise Books, curates spoiler-free 16:9 scene illustrations via the Google
Gemini API, and pushes native 4K artwork to a Samsung The Frame in Art Mode
(restoring the previous artwork after each reading session), with a browser
display fallback and a mobile-friendly gallery/control UI. Public repository.

Follows the SG303 baseline v2 (`sgstack/global/AGENTS.md`,
`sgstack/baseline/tools.md`). If you cannot read those: work on a branch,
open a PR, merge only with green checks (squash); never commit secrets or
personal data; English for everything in the repo; talk to me in German.

## Commands

Application code and manifests (`pyproject.toml`, `uv.lock`, `Dockerfile`,
`compose.yaml`) are not added yet; they will land in the first feature PR using
the Python tool canon (`uv`, `ruff`, `pytest`):

- Setup (planned): `uv sync`
- Test (planned): `uv run pytest`
- Lint and format (planned): `uv run ruff check --fix && uv run ruff format`
- Run locally (planned): `uv run uvicorn app.main:app --host 0.0.0.0 --port 8765`

## Workflows

- `.github/workflows/workflow-lint.yml` — runs `actionlint` and `zizmor` on
  every pull request and push to `main`.

## Release

Semantic Versioning with `vX.Y.Z` tags and Keep a Changelog entries in
`CHANGELOG.md` (release workflow to be added once application code exists).

## Conventions

- **Primary display target:** Samsung The Frame native Art Mode via local
  WebSocket API (`samsungframetv`, port 8002, token stored in gitignored
  `data/`). Always capture the active artwork `content_id` before a reading
  session, upload temporary 3840x2160 JPEGs with `matte="none"`, restore the
  original `content_id` when the session ends (manual or inactivity timeout),
  and delete temporary uploads from the TV. Only push when `artmode == "on"`.
- **Fallback display:** Borderless fullscreen `/tv` web route with SSE live
  updates and night-dimming support.
- **Spoiler protection:** Map Readwise `reading_progress` using cumulative
  character offsets with an explicit backward safety margin; never read ahead
  at `0%` or after rewinds.
- **API & cost hygiene:** Pass the Gemini API key in the `x-goog-api-key`
  header (never as a URL query parameter so request logs cannot leak it). Track
  daily generation attempts independently of surviving gallery images in local
  time (`Europe/Zurich`), gate automatic generation on active session/TV
  presence, and enforce cooldowns after curator skips.
- **Book opt-in & style routing:** Track only explicitly enabled EPUBs. Route
  painterly styles (`museum_oil`, `impressionism`, `watercolor`, `ink_wash`) to
  the painterly Gemini image model and photographic styles (`cinema_65mm`,
  `bw_fine_art`) to the photographic model.
- **Privacy:** Never commit `.env`, TV tokens, cached book HTML (`data/books/`),
  SQLite databases, or generated artwork (`data/images/`). Use generic example
  IPs (`192.0.2.50`) and domains (`example.com`) in all docs and tests.

## Deviations from baseline

none
