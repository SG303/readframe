<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo-dark.svg">
    <img src="assets/logo-light.svg" alt="ReadFrame" width="400">
  </picture>
</h1>
<p align="center"><b>Ambient AI scene artwork on Samsung The Frame synced to your Readwise Books progress</b></p>

<p align="center"><img src="assets/screenshots/desktop.jpg" alt="ReadFrame desktop view with the current artwork and sidebar (sample data)"></p>

> [!NOTE]
> Personal project, built with AI coding agents under my supervision. Review the code carefully before you use it.

## Table of Contents

- [Overview](#overview)
- [Examples](#examples)
- [Screenshots](#screenshots)
- [Features](#features)
- [Setup & Running](#setup--running)
- [Configuration](#configuration)
- [Backup and restore](#backup-and-restore)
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
on your Frame and removes temporary uploads from the TV. **Restore my art**
also switches off automatic painting. If the Frame is unreachable or out
of Art Mode, ReadFrame keeps the restore target. Try again in Art Mode or
let the idle check retry. Use **More → Display → Check Frame connection**
to refresh the last known device status without starting painting.

## Examples

Every artwork below was generated directly by ReadFrame's pipeline from a real
book passage using a different visual style:

| *Dune* — Museum Oil | *The Great Gatsby* — Impressionism |
| --- | --- |
| ![Dune — Museum Oil](assets/examples/dune-museum-oil.jpg) | ![The Great Gatsby — Impressionism](assets/examples/gatsby-impressionism.jpg) |
| *Fahrenheit 451* — 65mm Cinema | *The Stranger* — Black and white |
| ![Fahrenheit 451 — 65mm Cinema](assets/examples/fahrenheit451-cinema.jpg) | ![The Stranger — Black and white](assets/examples/stranger-bw.jpg) |

## Screenshots

| Now on display | Pictures | Books | New picture |
| --- | --- | --- | --- |
| ![Display with the current artwork, reading progress and the "Paint while I read" switch](assets/screenshots/player.jpg) | ![Picture library with book and favourite filters](assets/screenshots/pictures.jpg) | ![Book list with a switch per book](assets/screenshots/books.jpg) | ![Style picker with previews and today's picture count](assets/screenshots/new-picture.jpg) |

*The screenshots use sample data.*

## Features

- **Native Samsung The Frame Art Mode (4K):** Uploads edge-to-edge 3840x2160
  JPEGs (`matte="none"`) locally over port 8002 only while Art Mode is active,
  never interrupting TV watching, and restores your previous artwork when
  reading stops.
- **Browser Display Fallback (`/tv`):** Borderless fullscreen display page with
  SSE live updates, 1080p resized delivery, and optional evening dimming
  (21:00–07:00).
- **Web app (`/`):** Display, Pictures, Books and More sit in a sidebar on
  desktop and a bottom bar on phones. The app opens on the artwork. Expand
  **Reading history** to scrub through the scenes of a book. In **Pictures**,
  combine the book and favourites filters, then open a picture to review it.
  Only **Show on Frame** or **Show on display** sends that selection.
- **Language and appearance:** Under **More**, choose German or English and
  light, dark or system appearance. Each browser remembers its choices in
  cookies. The default uses the first supported browser language, falling
  back to German. Book data, scene titles and your entries stay unchanged.
  JetBrains Mono is served locally under the [SIL Open Font License](app/static/fonts/OFL.txt).
- **Manual painting:** Open **New picture** or select a book under **Books**.
  Style changes also apply to automatic pictures. Review today's attempts
  and choose **Paint (paid)** to request one picture. If the connection drops,
  check **Pictures** before trying again. Deletion does not refund an attempt.
- **Paints Only When You Say So:** Turn on **Paint while I read** when you sit
  down at your display. It turns itself off and restores your own art after 25
  minutes without reading progress, so reading elsewhere later costs nothing.
- **Stays On While You Sit Still:** While **Paint while I read** is on, the
  Frame's motion timer is off, so it does not go into standby on a motionless
  reader. Your own timer setting returns when painting stops.
- **Per-Book Opt-In & Reading Diary (`/`):** Enable tracking per book, pick a
  visual style (`Museum oil`, `Impressionism`, `65mm cinema`, `Black and white`,
  `Watercolour`, `Ink wash`, or `Let ReadFrame choose the style`), star favorites, and browse your
  per-book artwork gallery.
- **Spoiler & Cost Guardrails:** Cumulative character-offset mapping with a
  backward safety margin, display-presence gating, minimum progress step,
  curator skip cooldown, failure backoff, and a local-time daily generation cap
  (default 15, under **More → Daily limit**) that counts generated pictures,
  including deleted ones. Failed runs do not count.

## Setup & Running

### With Docker Compose (recommended)

```bash
cp .env.example .env
# Edit .env with your READWISE_TOKEN, GEMINI_API_KEY, and SAMSUNG_FRAME_HOST
docker compose up -d --build
```

Prebuilt `linux/amd64` release images are also published to GitHub Container
Registry as `ghcr.io/sg303/readframe:<version>` (non-root UID `1000`,
compatible with `read_only: true` + `/tmp` tmpfs and a built-in `/api/health`
healthcheck).

### Locally with `uv`

```bash
cp .env.example .env
uv sync
uv run uvicorn app.main:app --host 0.0.0.0 --port 8765
```

- Web app: `http://<server-ip>:8765/`
- Browser TV fallback: `http://<server-ip>:8765/tv`
- On the first connection to a Samsung The Frame, approve the one-time **Allow**
  prompt on the TV screen; the pairing token is stored in `data/frame_token.txt`.

### Install as an app

Open the web app on your phone and choose **Add to Home Screen** (iPhone: Safari's
share menu) or **Install app** (Android: Chrome's menu).

Android installation and opening the app offline need HTTPS, for example through
your reverse proxy or [Tailscale Serve](https://tailscale.com/kb/1312/serve)
(`tailscale serve --bg 8765`). Over plain HTTP the app works in the browser, and on
iPhone the home screen icon works too.

On Android, long-press the app icon for **Start painting** and **Stop painting**.
Drag either one onto the home screen to get its own icon. Opening
`/?painting=start` or `/?painting=stop` does the same, for example from an NFC tag
next to your couch. Shortcuts wait for a visible page and any required sign-in.
Preloading a link does not change the painting setting.

When upgrading from 0.4.0 or 0.5.0, open the main icon online first, then
reopen it before using shortcuts. Old pages that fetch the updated script
load the new interface before handling any shortcut. If interrupted, reconnect
and choose **Try again** to open the home page without running a shortcut.
A completely offline old installation still runs its original code, including
the 0.4.0 preload behaviour. Only the app shell is available offline. API
responses, artwork and the TV page are excluded from the service worker cache.

> [!IMPORTANT]
> ReadFrame is designed for private LAN or Tailscale use. If you expose it
> behind a reverse proxy, set `READFRAME_API_TOKEN` in `.env`. The web app
> accepts it as before, or you can sign in with the optional local account.
> Keep the entire service on a trusted network. Anyone who can open `/tv` can
> see the current picture and count as a display while painting is on.

### Account and display access

**Without `READFRAME_API_TOKEN`, the app stays open even after account setup.**
With it set, a valid shared token or account session is needed for the gallery,
originals, state and controls. Existing devices keep working. Legacy clients can still
send the shared token in `X-API-Token`. Avoid query strings, which proxies and
browsers may record. A device using the token gets an image-only cookie when
it reads state. Signing in with a password replaces the saved token on that
browser. Other devices are unaffected.

1. Open **More → Account → Set up account** or choose **Set up account**
   on the unlock screen. Read `DATA_DIR/setup-code` privately on the server
   (Compose uses `./data/setup-code`). The file is owner-only and removed
   after setup. Keep it as private as the shared token.
2. Enter that code, a username and a password of at least 12 characters.
   On other devices choose **Sign in**. Each device has its own session.
   Five failed attempts per address or username cause a one-minute pause.
3. After 90 days without use, a protected installation locks the gallery.
   Background checks show a **Sign in again** button. Cancelling sign-in
   keeps the screen locked and discards the pending action. Unsaved settings
   stay in the tab for **Save changes** after sign-in. Only requests explicitly
   rejected before execution can resume once during the original sign-in.
   Check the gallery before repeating an action after a connection failure.
   Active sessions renew their browser cookie before its 400-day limit.
4. **More → Account → Change password** signs out other sessions.
   For a forgotten password run `docker compose exec readframe python -m app.account`
   or `uv run python -m app.account` locally and follow the private prompts.
   This ends all account sessions. Neither method rotates the shared token.

Use HTTPS for credentials. A reverse proxy must preserve the public `Host`
(including a non-default port) and `Origin`, disable caching of API responses
and allow streaming for `/api/tv/events`. Browser writes require a matching
Origin. Older programs sending writes without an Origin receive HTTP 403,
even on open installations. Send a matching Origin or a valid configured
shared token. Only valid token clients may omit Origin. A mismatched Origin
is rejected even with a token. The login cookie uses Secure for HTTPS
origins even when the upstream connection is HTTP. A forwarded protocol
header alone cannot change this. Keep proxy headers restricted to trusted
proxies and avoid logging query strings.

The public display receives only an opaque reference to the current 1080p
copy and the dimming setting. Switching pictures invalidates the previous
address. Previously downloaded files and browser caches from older releases
cannot be recalled. Clear old browser caches on shared devices.

### Program keys

Sign in and open **More → Program keys**. Give each program a
name and create a separate key. Copy it immediately into that program's private
server configuration. ReadFrame stores only a hash. Reopen the list to see the
last successful use or revoke one key immediately. Even on an open installation
only a signed-in account can manage keys.

Send `GET /api/v1/status` over HTTPS with `Authorization: Bearer <key>`.
The only response field is `painting_enabled` (boolean), the **Paint while I
read** setting. Checking it never registers a display, contacts a device or
starts generation. No books, pictures, account data or error details are shared.
Keep the key out of URLs and logs. Do not forward it across redirects.

Only a program key can read this endpoint. A supplied Authorization header
takes precedence over cookies and shared tokens. Invalid or revoked keys
return 401. Valid keys on any other route return 403. Use the public health
check without credentials. Existing browser and TV clients need no change.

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
| `DATA_DIR` | Persistent storage (local `./data`, container `/data`) |
| `BACKUP_DIR` | Dedicated writable directory for SQLite copies (default `DATA_DIR/backups`) |
| `TIMEZONE` | Local timezone for daily quota resets (default: `Europe/Zurich`) |
| `READFRAME_API_TOKEN` | Optional shared token protecting state, controls and gallery files |

## Backup and restore

Run one instance per data directory. In Compose, leave `DATA_DIR` unset or set it
to `/data` so the host's `./data` mount is used. Check older environment files
for a local `./data` override before upgrading. For a separate backup mount,
set `BACKUP_DIR` to its **container** path and mount it writable by UID 1000.
Keep backups private. They contain reading history, prompts, settings, password
hashes, session records and program key hashes. After restoring a backup, reset
the password to invalidate restored sessions. Review restored program keys and
revoke any that should no longer work before reconnecting.

On startup ReadFrame recognises the unversioned 0.2.2 schema. Before each
pending migration of an existing database it creates and verifies a separate
`before-v<schema>-<id>.db`. A failed copy or unknown legacy schema stops startup.
Each migration commits its schema version and changes together. Keep these
copies until you have confirmed the upgrade. They are never rotated automatically.

At startup and then every five minutes ReadFrame checks whether today's local
backup is due (`TIMEZONE`). It uses SQLite's online backup API and checks
`PRAGMA integrity_check` before publishing `readframe-YYYY-MM-DD.db`. The last
14 daily copies are kept. **More → Database backup** shows the time and result. Daily failures
are retried while the app stays available. If an existing daily file fails
verification, move it aside for inspection so a fresh copy can be made.

**The database alone cannot restore the gallery.** Back up `images/`, `books/`,
`frame_token.txt` (TV pairing) and your environment secrets separately on the
host. Keep a second copy off the device. Derivatives can be rebuilt.

1. Stop ReadFrame. Keep the whole old data directory intact, including any
   SQLite WAL and SHM files. Prepare a new empty directory.
2. Copy a verified snapshot into it as `readframe.db`. Never mix it with old
   `-wal` or `-shm` files. Run
   `sqlite3 -readonly readframe.db 'PRAGMA integrity_check;'` there and proceed
   only if the single result is `ok`.
3. Restore the matching `images/`, `books/` and `frame_token.txt` from the host
   backup. Restore ownership for the app user and restrict the token to mode
   600. Use the matching app version for a rollback.
4. Test the restored directory in isolation with external connections disabled
   and no real credentials. Check books, favourites, original images and
   pairing file presence. Confirm painting is off before reconnecting services.
   Point the stopped instance at the restored directory, restore its environment
   and start it. Check **More** and `/api/health` (status and package version,
   HTTP 503 if the database is unavailable).

## Workflows

- [`.github/workflows/ci.yml`](.github/workflows/ci.yml) — runs `ruff`, `pytest` (including browser tests), and `./scripts/docker-smoke.sh` on every PR and push to `main`, and publishes new versions to `ghcr.io/sg303/readframe` with a GitHub release.
- [`.github/workflows/workflow-lint.yml`](.github/workflows/workflow-lint.yml) — lints workflows with `actionlint` and `zizmor`.
- [`.github/workflows/dependabot-auto-merge.yml`](.github/workflows/dependabot-auto-merge.yml) — auto-merges minor and patch Dependabot updates after checks pass.

## Status

Personal project, built with AI coding agents under my supervision. There is
no support and no stability guarantee; review the code carefully before you
rely on it. See [LICENSE](LICENSE) for the warranty terms.

## License

MIT — see [LICENSE](LICENSE).
