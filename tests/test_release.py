from pathlib import Path

import pytest

from scripts.release import (
    bump_version,
    latest_release,
    read_lock_version,
    read_project_version,
    release_changelog,
    section_notes,
)

ROOT = Path(__file__).resolve().parent.parent

UNRELEASED = """# Changelog

## [Unreleased]

### Fixed

- Something.
"""


def test_bump_version() -> None:
    assert bump_version("0.0.0", "minor") == "0.1.0"
    assert bump_version("0.1.2", "patch") == "0.1.3"
    assert bump_version("0.1.2", "major") == "1.0.0"

    with pytest.raises(ValueError, match="Unknown kind"):
        bump_version("0.1.2", "mega")

    with pytest.raises(ValueError, match="plain"):
        bump_version("1.0.0-rc.1", "patch")


def test_release_changelog_first_and_subsequent() -> None:
    first = release_changelog(UNRELEASED, "0.1.0", "2026-12-25")
    assert section_notes(first, "Unreleased") == ""
    assert "## [0.1.0] - 2026-12-25" in first
    assert section_notes(first, "0.1.0") == "### Fixed\n\n- Something."
    assert "[Unreleased]: https://github.com/SG303/readframe/compare/v0.1.0...HEAD" in first
    assert "[0.1.0]: https://github.com/SG303/readframe/releases/tag/v0.1.0" in first

    second = release_changelog(
        first.replace("## [Unreleased]", "## [Unreleased]\n\n- More.", 1),
        "0.1.1",
        "2026-12-26",
    )
    assert latest_release(second) == "0.1.1"
    assert section_notes(second, "0.1.0") == "### Fixed\n\n- Something."
    assert section_notes(second, "0.1.1") == "- More."
    assert "[Unreleased]: https://github.com/SG303/readframe/compare/v0.1.1...HEAD" in second
    assert "[0.1.1]: https://github.com/SG303/readframe/compare/v0.1.0...v0.1.1" in second
    assert "[0.1.0]: https://github.com/SG303/readframe/releases/tag/v0.1.0" in second


def test_release_changelog_rejects_empty_or_duplicate() -> None:
    released = release_changelog(UNRELEASED, "0.1.0", "2026-12-25")
    with pytest.raises(ValueError, match="Nothing to release"):
        release_changelog(released, "0.1.1", "2026-12-26")

    with pytest.raises(ValueError, match="already has"):
        release_changelog(
            released.replace("## [Unreleased]", "## [Unreleased]\n\n- More.", 1),
            "0.1.0",
            "2026-12-26",
        )


def test_repository_version_consistency() -> None:
    pyproject_version = read_project_version((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    lock_version = read_lock_version((ROOT / "uv.lock").read_text(encoding="utf-8"))
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")

    assert lock_version == pyproject_version
    assert latest_release(changelog) == pyproject_version
    assert section_notes(changelog, pyproject_version)
