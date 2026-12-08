"""Discover Markdown rubrics from project, user, and built-in locations."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from cleanroom.errors import CleanroomError

SOURCE_FILE = "file"
SOURCE_DIR = "dir"
SOURCE_PROJECT = "project"
SOURCE_USER = "user"
SOURCE_BUILTIN = "builtin"


@dataclass(frozen=True)
class Rubric:
    name: str
    source: str
    path: Path

    @property
    def text(self) -> str:
        return self.path.read_text(encoding="utf-8")

    @property
    def summary(self) -> str:
        """First prose line of the rubric, used in listings."""
        for line in self.text.splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith(("#", "<!--", "---")):
                return stripped if len(stripped) <= 110 else stripped[:107].rstrip() + "..."
        return ""


def _has_rubrics(directory: Path) -> bool:
    return directory.is_dir() and any(directory.glob("*.md"))


def builtin_dir() -> Path:
    """Locate the built-in rubrics.

    An installed wheel carries them inside the package. A source checkout (or an
    editable install) reads the top-level `rubrics/` directory directly, so the
    two can never drift.
    """
    here = Path(__file__).resolve().parent
    bundled = here / "builtin_rubrics"
    if _has_rubrics(bundled):
        return bundled
    checkout = here.parents[1]
    if (checkout / "pyproject.toml").is_file() and _has_rubrics(checkout / "rubrics"):
        return checkout / "rubrics"
    raise CleanroomError("built-in rubrics are missing from this installation")


def user_dir() -> Path:
    config_home = os.environ.get("XDG_CONFIG_HOME")
    base = Path(config_home) if config_home else Path.home() / ".config"
    return base / "cleanroom" / "rubrics"


def _search_path(rubrics_dir: str | Path | None, cwd: Path | None) -> list[tuple[str, Path]]:
    locations: list[tuple[str, Path]] = []
    if rubrics_dir:
        directory = Path(rubrics_dir)
        if not directory.is_dir():
            raise CleanroomError(f"--rubrics-dir not found: {rubrics_dir}")
        locations.append((SOURCE_DIR, directory))
    locations.append((SOURCE_PROJECT, (cwd or Path.cwd()) / "rubrics"))
    locations.append((SOURCE_USER, user_dir()))
    locations.append((SOURCE_BUILTIN, builtin_dir()))
    return locations


def discover(rubrics_dir: str | Path | None = None, cwd: Path | None = None) -> list[Rubric]:
    """All visible rubrics, highest-priority source first; earlier names shadow later ones."""
    builtin = builtin_dir().resolve()
    found: dict[str, Rubric] = {}
    for source, directory in _search_path(rubrics_dir, cwd):
        if not directory.is_dir():
            continue
        # Inside a checkout of this project, ./rubrics is the built-in set.
        if source != SOURCE_BUILTIN and directory.resolve() == builtin:
            continue
        for path in sorted(directory.glob("*.md")):
            found.setdefault(path.stem, Rubric(path.stem, source, path))
    return sorted(found.values(), key=lambda rubric: rubric.name)


def resolve(
    name_or_path: str,
    rubrics_dir: str | Path | None = None,
    cwd: Path | None = None,
) -> Rubric:
    """Resolve `--rubric`: an explicit file path wins, then discovery by name."""
    candidate = Path(name_or_path)
    if candidate.is_file():
        return Rubric(candidate.stem, SOURCE_FILE, candidate)
    looks_like_path = candidate.suffix == ".md" or any(sep in name_or_path for sep in "/\\")
    if looks_like_path:
        raise CleanroomError(f"rubric file not found: {name_or_path}")
    rubrics = discover(rubrics_dir, cwd)
    for rubric in rubrics:
        if rubric.name == name_or_path:
            return rubric
    available = ", ".join(rubric.name for rubric in rubrics) or "none"
    raise CleanroomError(f"unknown rubric {name_or_path!r} (available: {available})")
