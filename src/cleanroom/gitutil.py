"""Thin, read-only wrappers around the git command line."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from cleanroom.errors import CleanroomError

_FIELD = "\x1f"
_RECORD = "\x1e"

# Trailers and headers that name a person. They are dropped from commit text
# and mined for names to redact elsewhere.
IDENTITY_LINE_RE = re.compile(
    r"^[ \t]*(?:[A-Za-z][A-Za-z-]*-by|Cc|Author|Committer|From)[ \t]*:.*$", re.IGNORECASE
)
_IDENTITY_NAME_RE = re.compile(r":[ \t]*(?P<name>[^<>]+?)[ \t]*<[^>]*>[ \t]*$")


@dataclass(frozen=True)
class Commit:
    author: str
    committer: str
    subject: str
    body: str


def git(repo: Path, *args: str, check: bool = True) -> str:
    """Run git in `repo` and return stdout as text."""
    command = ["git", "-C", str(repo), "-c", "core.quotepath=off", *args]
    try:
        proc = subprocess.run(command, capture_output=True, check=False)
    except FileNotFoundError as exc:
        raise CleanroomError("git executable not found on PATH") from exc
    if proc.returncode != 0:
        if not check:
            return ""
        detail = proc.stderr.decode("utf-8", errors="replace").strip().splitlines()
        reason = detail[-1] if detail else f"exit code {proc.returncode}"
        raise CleanroomError(f"git {args[0]} failed: {reason}")
    return proc.stdout.decode("utf-8", errors="replace")


def is_repo(path: Path) -> bool:
    try:
        return git(path, "rev-parse", "--is-inside-work-tree", check=False).strip() == "true"
    except CleanroomError:
        return False


def repo_root(path: Path) -> Path:
    return Path(git(path, "rev-parse", "--show-toplevel").strip())


def config_user_name(path: Path) -> str:
    try:
        return git(path, "config", "user.name", check=False).strip()
    except CleanroomError:
        return ""


def current_branch(repo: Path) -> str:
    return git(repo, "symbolic-ref", "--short", "-q", "HEAD", check=False).strip()


def split_range(rev_range: str) -> tuple[str, str, str]:
    """Split a revision range into (base, separator, head). A single rev means rev..HEAD."""
    rev_range = rev_range.strip()
    if not rev_range or rev_range.startswith("-"):
        raise CleanroomError(f"invalid revision range: {rev_range!r}")
    match = re.match(r"^(.*?)(\.{2,3})(.*)$", rev_range)
    if not match:
        return rev_range, "..", "HEAD"
    return match.group(1) or "HEAD", match.group(2), match.group(3) or "HEAD"


def diff_range(repo: Path, rev_range: str) -> str:
    base, separator, head = split_range(rev_range)
    return git(repo, "diff", "--no-color", "--no-ext-diff", f"{base}{separator}{head}", "--")


def diff_staged(repo: Path) -> str:
    return git(repo, "diff", "--cached", "--no-color", "--no-ext-diff", "--")


def log_range(repo: Path, rev_range: str) -> list[Commit]:
    """Commits reachable from the range head but not its base, oldest first."""
    base, _separator, head = split_range(rev_range)
    fmt = _RECORD + _FIELD.join(["%an", "%cn", "%s", "%b"])
    raw = git(repo, "log", "--no-color", "--reverse", f"--format={fmt}", f"{base}..{head}", "--")
    commits: list[Commit] = []
    for record in raw.split(_RECORD):
        if not record.strip():
            continue
        fields = [*record.split(_FIELD), "", "", "", ""][:4]
        commits.append(Commit(fields[0].strip(), fields[1].strip(), fields[2].strip(), fields[3]))
    return commits


def resolve_ref_names(repo: Path, rev: str) -> tuple[str, list[str]]:
    """Classify one side of a range.

    Returns (kind, names) where kind is "head" (HEAD-relative, nothing to hide),
    "ref" (a branch or tag whose names are returned), or "other" (a raw commit).
    """
    base = re.sub(r"(?:[~^]\d*|@\{[^}]*\})+$", "", rev)
    if base in ("HEAD", "@", ""):
        return "head", []
    full = git(repo, "rev-parse", "--symbolic-full-name", base, check=False).strip()
    if not full.startswith("refs/"):
        return "other", []
    names = {base}
    for prefix in ("refs/heads/", "refs/tags/"):
        if full.startswith(prefix):
            names.add(full[len(prefix) :])
    if full.startswith("refs/remotes/"):
        qualified = full[len("refs/remotes/") :]
        names.add(qualified)
        if "/" in qualified:
            names.add(qualified.split("/", 1)[1])
    return "ref", sorted(names)


def strip_identity_lines(text: str) -> tuple[str, list[str]]:
    """Drop identity trailers from commit text and return the names they carried."""
    kept: list[str] = []
    names: list[str] = []
    for line in text.splitlines():
        if IDENTITY_LINE_RE.match(line):
            found = _IDENTITY_NAME_RE.search(line)
            if found:
                names.append(found.group("name").strip())
            continue
        kept.append(line)
    return "\n".join(kept).strip(), names
