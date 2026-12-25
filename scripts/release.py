"""Release helper for the version in pyproject.toml, uv.lock and CHANGELOG.md.

Usage:
  uv run python scripts/release.py <major|minor|patch>
      Moves [Unreleased] into a dated release section and bumps pyproject.toml + uv.lock.
  uv run python scripts/release.py notes [version]
      Prints the changelog section for a version (default: pyproject.toml version).

CI tags and releases a new version once it reaches main (see "Release" in AGENTS.md).
"""

from __future__ import annotations

import re
import subprocess
import sys
import tomllib
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
REPO_URL = "https://github.com/SG303/readframe"
SEMVER_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
RELEASE_HEADING_RE = re.compile(r"^## \[(\d+\.\d+\.\d+)\]", re.MULTILINE)
LINK_REF_RE = re.compile(r"^\[[^\]]+\]: ")


def bump_version(version: str, kind: str) -> str:
    match = SEMVER_RE.match(version)
    if not match:
        raise ValueError(f'"{version}" is not a plain MAJOR.MINOR.PATCH version')
    major, minor, patch = (int(part) for part in match.groups())
    if kind == "major":
        return f"{major + 1}.0.0"
    if kind == "minor":
        return f"{major}.{minor + 1}.0"
    if kind == "patch":
        return f"{major}.{minor}.{patch + 1}"
    raise ValueError(f'Unknown kind "{kind}", use major, minor or patch')


def section_notes(changelog: str, version: str) -> str | None:
    """Return text between a version heading and the next heading or link references."""
    lines = changelog.splitlines()
    prefix = f"## [{version}]"
    start = next((i for i, line in enumerate(lines) if line.startswith(prefix)), -1)
    if start == -1:
        return None
    rest = lines[start + 1 :]
    end = next(
        (i for i, line in enumerate(rest) if line.startswith("## [") or LINK_REF_RE.match(line)),
        len(rest),
    )
    return "\n".join(rest[:end]).strip()


def latest_release(changelog: str) -> str | None:
    """Return the newest released version in CHANGELOG.md, or None before the first release."""
    match = RELEASE_HEADING_RE.search(changelog)
    return match.group(1) if match else None


def release_changelog(changelog: str, version: str, date: str) -> str:
    """Move [Unreleased] into a dated release section and update compare links."""
    if not section_notes(changelog, "Unreleased"):
        raise ValueError("Nothing to release: [Unreleased] in CHANGELOG.md is empty")
    if section_notes(changelog, version) is not None:
        raise ValueError(f"CHANGELOG.md already has {version}")

    previous = latest_release(changelog)
    refs = "\n".join(
        [
            f"[Unreleased]: {REPO_URL}/compare/v{version}...HEAD",
            (
                f"[{version}]: {REPO_URL}/compare/v{previous}...v{version}"
                if previous
                else f"[{version}]: {REPO_URL}/releases/tag/v{version}"
            ),
        ]
    )
    released = changelog.replace(
        "## [Unreleased]",
        f"## [Unreleased]\n\n## [{version}] - {date}",
        1,
    )
    if re.search(r"^\[Unreleased\]: .*$", released, flags=re.MULTILINE):
        return re.sub(r"^\[Unreleased\]: .*$", refs, released, count=1, flags=re.MULTILINE)
    return f"{released.rstrip()}\n\n{refs}\n"


def read_project_version(pyproject_text: str) -> str:
    data = tomllib.loads(pyproject_text)
    version = data.get("project", {}).get("version")
    if not isinstance(version, str) or not version:
        raise ValueError("Missing [project].version in pyproject.toml")
    return version


def read_lock_version(lock_text: str, package_name: str = "readframe") -> str | None:
    data = tomllib.loads(lock_text)
    for pkg in data.get("package", []):
        if pkg.get("name") == package_name:
            version = pkg.get("version")
            return version if isinstance(version, str) else None
    return None


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    command = args[0] if args else ""
    arg = args[1] if len(args) > 1 else None

    pyproject_path = ROOT / "pyproject.toml"
    changelog_path = ROOT / "CHANGELOG.md"
    current_version = read_project_version(pyproject_path.read_text(encoding="utf-8"))

    if command == "notes":
        version = arg or current_version
        notes = section_notes(changelog_path.read_text(encoding="utf-8"), version)
        if not notes:
            raise ValueError(f"No changelog entry for {version}")
        print(notes)
        return 0

    new_version = bump_version(current_version, command)
    today = datetime.now(ZoneInfo("Europe/Zurich")).strftime("%Y-%m-%d")
    updated_changelog = release_changelog(
        changelog_path.read_text(encoding="utf-8"),
        new_version,
        today,
    )
    changelog_path.write_text(updated_changelog, encoding="utf-8")
    subprocess.run(["uv", "version", new_version], cwd=ROOT, check=True)
    print(
        f"Prepared {new_version}. Commit CHANGELOG.md, pyproject.toml and uv.lock in the pull request."
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from None
