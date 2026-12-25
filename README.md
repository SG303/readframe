<h1 align="center">readframe</h1>
<p align="center"><b>Ambient AI scene artwork on Samsung The Frame synced to your Readwise Books progress</b></p>

> [!NOTE]
> Personal project, built with AI coding agents under my supervision. Review the code carefully before you use it.

## Table of Contents

- [Overview](#overview)
- [Examples](#examples)
- [Features](#features)
- [Setup & Running](#setup--running)
- [Configuration](#configuration)
- [Workflows](#workflows)
- [Status](#status)
- [License](#license)

## Overview

**readframe** is a self-hosted home-server application that watches your live
EPUB reading progress in [Readwise Books](https://readwise.io/) for novels you
explicitly opt into, extracts a strictly spoiler-free window of passages you
have already read, uses the Google Gemini API to create gallery-grade 16:9
artwork, and pushes it natively in 4K to a **Samsung The Frame** in Art Mode.

When a reading session finishes (manually or after an inactivity timeout),
readframe automatically restores the exact artwork that was previously active
on your Frame and removes temporary uploads from the TV.

## Examples

Every artwork below was generated directly by ReadFrame's pipeline from a real
book passage using a different visual style:

| *Dune* — Museum Oil | *The Great Gatsby* — Impressionism |
| --- | --- |
| ![Dune — Museum Oil](assets/examples/dune-museum-oil.jpg) | ![The Great Gatsby — Impressionism](assets/examples/gatsby-impressionism.jpg) |
| *Fahrenheit 451* — 65mm Cinema | *The Stranger* — Fine-Art B&W |
| ![Fahrenheit 451 — 65mm Cinema](assets/examples/fahrenheit451-cinema.jpg) | ![The Stranger — Fine-Art B&W](assets/examples/stranger-bw.jpg) |

## Features

- **Native Samsung The Frame Art Mode (4K):** Uploads edge-to-edge 3840x2160
  JPEGs (`matte="none"`) locally over port 8002 only while Art Mode is active,
  never interrupting TV watching, and restores your previous artwork when
  reading stops.
- **Browser Display Fallback (`/tv`):** Borderless fullscreen display page with
  SSE live updates, 1080p resized delivery, and optional evening dimming
  (21:00–07:00).
- **Per-Book Opt-In & Reading Diary (`/`):** Enable tracking per book, pick a
  visual style (`Museum Oil`, `Impressionism`, `65mm Cinema`, `Fine-Art B&W`,
  `Watercolor`, `Ink Wash`, or `Auto`), star favorites, and browse your
  per-book artwork gallery.
- **Spoiler & Cost Guardrails:** Cumulative character-offset mapping with a
  backward safety margin, display-presence gating, minimum progress step,
  curator skip cooldown, failure backoff, and a local-time daily generation cap
  that tracks actual API runs independently of deleted gallery items.

## Setup & Running

### With Docker Compose (recommended)

```bash
cp .env.example .env
# Edit .env with your READWISE_TOKEN, GEMINI_API_KEY, and SAMSUNG_FRAME_HOST
docker compose up -d --build
```

### Locally with `uv`

```bash
cp .env.example .env
uv sync
uv run uvicorn app.main:app --host 0.0.0.0 --port 8765
```

- Control UI & Reading Diary: `http://<server-ip>:8765/`
- Browser TV fallback: `http://<server-ip>:8765/tv`
- On the first connection to a Samsung The Frame, approve the one-time **Allow**
  prompt on the TV screen; the pairing token is stored in `data/frame_token.txt`.

> [!IMPORTANT]
> ReadFrame is designed for private LAN or Tailscale use. If you expose it
> behind a reverse proxy, set `READFRAME_API_TOKEN` in `.env`.

## Configuration

See [`.env.example`](.env.example) for all environment variables:

| Variable | Description |
| --- | --- |
| `READWISE_TOKEN` | Readwise access token (`readwise.io/access_token`) |
| `GEMINI_API_KEY` | Google Gemini API key (sent via `x-goog-api-key` header) |
| `SAMSUNG_FRAME_HOST` | Optional local IP of your Samsung The Frame (e.g. `192.0.2.50`) |
| `GEMINI_TEXT_MODEL` | Curator model (default: `gemini-4-neon`) |
| `GEMINI_IMAGE_MODEL` | Photographic image model (default: `gemini-nano-banana-3`) |
| `GEMINI_OIL_IMAGE_MODEL` | Painterly image model (default: `gemini-3-pro-image`) |
| `TIMEZONE` | Local timezone for daily quota resets (default: `Europe/Zurich`) |
| `READFRAME_API_TOKEN` | Optional shared token for mutating/state API endpoints |

## Workflows

- [`.github/workflows/ci.yml`](.github/workflows/ci.yml) — runs `ruff` and `pytest` on every PR and push to `main`.
- [`.github/workflows/workflow-lint.yml`](.github/workflows/workflow-lint.yml) — lints workflows with `actionlint` and `zizmor`.
- [`.github/workflows/dependabot-auto-merge.yml`](.github/workflows/dependabot-auto-merge.yml) — auto-merges minor and patch Dependabot updates after checks pass.

## Status

Personal project, built with AI coding agents under my supervision. There is
no support and no stability guarantee; review the code carefully before you
rely on it. See [LICENSE](LICENSE) for the warranty terms.

## License

MIT — see [LICENSE](LICENSE).
