"""Check that a release tag matches the package version and the changelog.

    python scripts/check_release.py v0.2.0 [--notes release-notes.md]

The tag must be vX.Y.Z, X.Y.Z must equal the version in pyproject.toml and
src/cleanroom/__init__.py, and CHANGELOG.md must have a "## [X.Y.Z]" section
with at least one line of text. --notes writes that section's body to a file
for the GitHub release. Exits 1 with a message when any check fails.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TAG_RE = re.compile(r"v(\d+\.\d+\.\d+)")


def read_version(path: Path, pattern: str) -> str:
    match = re.search(pattern, path.read_text(encoding="utf-8"), re.MULTILINE)
    if not match:
        raise ValueError(f"no version found in {path.name}")
    return match.group(1)


def read_pyproject_version(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    if sys.version_info >= (3, 11):
        import tomllib

        data = tomllib.loads(text)
        project = data.get("project")
        version = project.get("version") if isinstance(project, dict) else None
        if isinstance(version, str) and version:
            return version
        raise ValueError(f"no [project].version found in {path.name}")

    section: str | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line.strip("[]").strip()
            continue
        if section == "project":
            match = re.fullmatch(r'version\s*=\s*"([^"]+)"', line)
            if match:
                return match.group(1)
    raise ValueError(f"no [project].version found in {path.name}")


def changelog_section(text: str, version: str) -> str | None:
    """Return the body under "## [version]" up to the next "## " heading or link footer."""
    heading = re.compile(rf"^## \[{re.escape(version)}\](?:[ \t].*)?$", re.MULTILINE)
    match = heading.search(text)
    if not match:
        return None
    following = re.compile(r"^(?:## |\[[^\]]+\]:[ \t]+\S)", re.MULTILINE).search(text, match.end())
    end = following.start() if following else len(text)
    return text[match.end() : end].strip()


def check(tag: str, repo: Path = REPO) -> str:
    """Return the release notes for `tag`, or raise ValueError naming the problem."""
    match = TAG_RE.fullmatch(tag)
    if not match:
        raise ValueError(f"tag {tag!r} is not of the form vX.Y.Z")
    version = match.group(1)
    project = read_pyproject_version(repo / "pyproject.toml")
    package = read_version(repo / "src" / "cleanroom" / "__init__.py", r'^__version__ = "([^"]+)"$')
    if project != version:
        raise ValueError(f"tag {tag} does not match pyproject.toml version {project}")
    if package != version:
        raise ValueError(f"tag {tag} does not match cleanroom.__version__ {package}")
    notes = changelog_section((repo / "CHANGELOG.md").read_text(encoding="utf-8"), version)
    if not notes:
        raise ValueError(f"CHANGELOG.md has no non-empty '## [{version}]' section")
    return notes


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("tag")
    parser.add_argument("--notes", type=Path, help="write the changelog section to this file")
    args = parser.parse_args()
    try:
        notes = check(args.tag)
    except ValueError as exc:
        print(f"release check failed: {exc}", file=sys.stderr)
        return 1
    if args.notes:
        args.notes.write_text(notes + "\n", encoding="utf-8")
    print(f"release check passed for {args.tag}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
