# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Initial repository bootstrap on SG303 baseline v2 (`AGENTS.md`, `CLAUDE.md`, `README.md`, `LICENSE`, `.editorconfig`, `.gitignore`, and `.github/workflows/workflow-lint.yml`).
- v1 core application (`app/`): Readwise Books EPUB sync, cumulative character-offset spoiler-free passage extraction, Gemini curator & style-routed image generation (`x-goog-api-key` header), native Samsung The Frame 4K Art Mode session push/restore/cleanup, `/tv` fullscreen browser fallback with 1080p derivatives and night dimming, mobile control & favorites gallery UI, and local-time daily generation accounting.
- Docker (`Dockerfile`, `compose.yaml`), Python CI (`.github/workflows/ci.yml`), Dependabot (`.github/dependabot.yml`, `.github/workflows/dependabot-auto-merge.yml`), and automated `pytest` suite (`tests/test_core.py`).
- Four example artworks across different novels and styles (`Museum Oil`, `Impressionism`, `65mm Cinema`, `Fine-Art B&W`) in `README.md`.
