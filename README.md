<h1 align="center">readframe</h1>
<p align="center"><b>Ambient AI scene artwork on Samsung The Frame synced to your Readwise Books progress</b></p>

> [!NOTE]
> Personal project, built with AI coding agents under my supervision. Review the code carefully before you use it.

## Table of Contents

- [Overview](#overview)
- [Planned Features](#planned-features)
- [Setup & Running](#setup--running)
- [Workflows](#workflows)
- [Status](#status)
- [License](#license)

## Overview

**readframe** is a lightweight, self-hosted home-server application that watches
your reading progress in [Readwise Books](https://readwise.io/) for novels you
explicitly opt into, extracts a strictly spoiler-free window of passages you
have already read, uses the Google Gemini API to create cohesive gallery-style
16:9 artwork, and pushes it natively in 4K to a **Samsung The Frame** in Art
Mode.

When a reading session finishes, readframe automatically restores whatever
artwork was previously displayed on your Frame and cleans up temporary uploads
from the TV.

## Planned Features

- **Native Samsung The Frame Art Mode (4K):** Pushes edge-to-edge 3840x2160
  artwork (`matte="none"`) over the local network only while Art Mode is active,
  then restores your previous artwork after the session.
- **Browser Fallback (`/tv`):** Borderless fullscreen display page with live
  updates for any TV or browser.
- **Per-Book Opt-In & Visual Consistency:** Enable tracking only for chosen
  EPUBs, pick a visual style per book (Museum Oil, Impressionism, 65mm Cinema,
  Fine-Art B&W, Watercolor, Ink Wash), and build a per-book gallery with
  favorites.
- **Spoiler & Cost Guardrails:** Character-accurate progress mapping with a
  backward safety margin, session/presence gating, configurable intervals,
  skip cooldowns, and a local-time daily generation limit.

## Setup & Running

This repository is freshly bootstrapped on the SG303 baseline v2. Application
code, `pyproject.toml`, `Dockerfile`, and `compose.yaml` will be added in the
next step.

Once the application code lands, local setup will use Python (`uv`) and Docker
Compose:

1. Copy `.env.example` to `.env` and add your Readwise token, Gemini API key,
   and Samsung Frame LAN IP (for example `192.0.2.50`).
2. Start locally with `uv` or run via Docker Compose on your home server.
3. Approve the one-time pairing prompt on your Samsung The Frame.

## Workflows

- [`.github/workflows/workflow-lint.yml`](.github/workflows/workflow-lint.yml) —
  lints GitHub Actions workflows with `actionlint` and `zizmor`.

## Status

Personal project, built with AI coding agents under my supervision. There is
no support and no stability guarantee; review the code carefully before you
rely on it. See [LICENSE](LICENSE) for the warranty terms.

## License

MIT — see [LICENSE](LICENSE).
