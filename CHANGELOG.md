# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.6.1] - 2027-01-02

### Fixed

- Show the ReadFrame logo, the picture frame with its red bookmark, beside the name again. The frame is black in the light theme and white in the dark theme.

## [0.6.0] - 2026-12-30

### Added

- Choose German or English and a light, dark or system theme per device. Language follows the browser by default.
- Browse pictures by book and favourites together, check the reading history and review the daily allowance before confirming a paid picture.

### Changed

- ReadFrame opens on the artwork with Display, Pictures, Books and More in a sidebar on desktop and a bottom bar on phones. Select a picture to see details before sending it to the display.
- Installed apps can move from 0.4.0 or 0.5.0 to the new offline shell without mixing old controls with new scripts.

### Fixed

- Only mark an image as displayed on the Frame after a successful upload. A failed transfer can be retried after reconnecting without changing the browser selection.
- Keep the original artwork and temporary upload references when the Frame is unavailable during restoration. Retry once Art Mode is available.

## [0.5.0] - 2026-12-30

### Added

- Signed-in users can create named, individually revocable program keys and check their last use in Settings. Each key can only read whether automatic painting is enabled.

### Fixed

- Start and stop shortcuts wait until the page is visible and active before changing the painting setting.
- Installed apps upgrading from 0.4.0 can still sign in with a cached page. The new page uses a separate script address to avoid loading old shortcut behaviour and offers a retry link if the download fails.

## [0.4.0] - 2026-12-29

### Added

- Set up an optional local account with a one-time server code. Sign in on each device, change or reset the password and resume interrupted edits after 90 days of inactivity. Existing shared tokens still work. Without a token the app remains open.

### Fixed

- Protected galleries now require access for thumbnails and originals. The public TV display receives only the current 1080p copy and dimming setting. Old display links expire on picture changes.
- Browser writes check the origin. Shared-token clients can still omit it.
- Settings controls wait for the initial server values before accepting changes, so an early click cannot silently get lost.
- Failed settings saves keep a visible draft and offer a manual retry. When editing the daily limit, the last confirmed limit stays visible.
- Expired sessions lock the gallery without interrupting background checks with a login form. Cancelling sign-in keeps drafts in the tab and cancels pending actions. Active sessions renew their cookies.

## [0.3.0] - 2026-12-29

### Added

- ReadFrame now verifies a database copy before each schema upgrade and keeps 14 daily SQLite backups. Settings shows the latest backup result. See the README for restoring artwork, books and TV pairing separately.

### Fixed

- Health and OpenAPI report the package version. Health returns HTTP 503 when the database is unavailable.

## [0.2.2] - 2026-12-27

### Fixed

- The Frame no longer goes into standby while you sit still and read. While **Paint while I read** is on, ReadFrame switches the TV's motion timer off, and sets it back to your own value when painting stops.

## [0.2.1] - 2026-12-26

### Security

- Unexpected errors no longer show internal details such as server paths, internal addresses or raw Gemini responses in the app or the API. The app names what failed and points to the server log. Messages such as the daily limit or a missing API key stay as they were.
- The pairing token of the Samsung TV no longer appears in the server log, also not when `SAMSUNG_FRAME_HOST` is mistyped. A value that is not a plain host name or IP address is now rejected, and the log says so. Logs written by earlier versions may still contain it.

## [0.2.0] - 2026-12-25

### Added

- ReadFrame logo, a picture frame with a bookmark hanging through it, as the app icon, the browser tab icon and the `README.md` header.

## [0.1.0] - 2026-12-25

### Added

- "Ambilight" web app: a full-screen player for the picture on display (browse a book's pictures along its reading progress, show, favorite, restore), an edge-to-edge picture library, a book list, and a style picker with previews. Installable as a PWA; the app shell opens offline when served over HTTPS.
- "Paint while I read" switch on the app's opening screen, plus "Start painting" and "Stop painting" shortcuts on the installed Android app's icon.
- Initial repository bootstrap on SG303 baseline v2 (`AGENTS.md`, `CLAUDE.md`, `README.md`, `LICENSE`, `.editorconfig`, `.gitignore`, and `.github/workflows/workflow-lint.yml`).
- v1 core application (`app/`): Readwise Books EPUB sync, cumulative character-offset spoiler-free passage extraction, Gemini curator & style-routed image generation (`x-goog-api-key` header), native Samsung The Frame 4K Art Mode session push/restore/cleanup, `/tv` fullscreen browser fallback with 1080p derivatives and night dimming, mobile control & favorites gallery UI, and local-time daily generation accounting.
- Docker (`Dockerfile`, `compose.yaml`), Python CI (`.github/workflows/ci.yml`), Dependabot (`.github/dependabot.yml`, `.github/workflows/dependabot-auto-merge.yml`), and automated `pytest` suite (`tests/test_core.py`).
- Hardened multi-stage container image (non-root UID 1000, read-only root filesystem support, built-in `/api/health` healthcheck) and automated GHCR release publishing (`ghcr.io/sg303/readframe`).
- Web app screenshots in `README.md`.
- Four example artworks across different novels and styles (`Museum Oil`, `Impressionism`, `65mm Cinema`, `Fine-Art B&W`) in `README.md`.

### Changed

- Automatic painting is off until you start it, and stops by itself after the idle time without reading progress. Continued reading now keeps your Frame session alive even when no new picture is painted.
- Settings save as soon as you change them, and deleting a picture asks for a second tap.

### Fixed

- The web app now works with `READFRAME_API_TOKEN` set: it asks for the token once and remembers it on the device.
- Deleting the picture shown on The Frame in the web app replaces it there with the current picture, or restores your own art when none is left.

[Unreleased]: https://github.com/SG303/readframe/compare/v0.6.1...HEAD
[0.6.1]: https://github.com/SG303/readframe/compare/v0.6.0...v0.6.1
[0.6.0]: https://github.com/SG303/readframe/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/SG303/readframe/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/SG303/readframe/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/SG303/readframe/compare/v0.2.2...v0.3.0
[0.2.2]: https://github.com/SG303/readframe/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/SG303/readframe/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/SG303/readframe/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/SG303/readframe/releases/tag/v0.1.0
