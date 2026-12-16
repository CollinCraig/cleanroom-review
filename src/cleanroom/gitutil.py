"""Thin, read-only wrappers around the git command line."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from cleanroom.errors import CleanroomError
from cleanroom.executables import ExecutableNotFound, resolve_executable

_FIELD = "\x1f"
_RECORD = "\x1e"

# Trailers and headers that name a person. They are dropped from commit text
# and mined for names to redact elsewhere.
IDENTITY_LINE_RE = re.compile(
    r"^[ \t]*(?:[A-Za-z][A-Za-z-]*-by|Cc|Author|Committer|From)[ \t]*:.*$", re.IGNORECASE
)
_IDENTITY_NAME_RE = re.compile(r":[ \t]*(?P<name>[^<>]+?)[ \t]*<(?P<email>[^>]*)>[ \t]*$")
_REMOTE_URL_RE = re.compile(
    r"^(?:[A-Za-z][A-Za-z0-9+.-]*://(?:[^@/]+@)?[^/]+/|(?:[^@/\\:]+@)?[^/\\:]{2,}:(?![/\\]))"
    r"(?P<path>.+?)(?:\.git)?/?$"
)


@dataclass(frozen=True)
class Commit:
    author: str
    committer: str
    subject: str
    body: str
    author_email: str = ""
    committer_email: str = ""


def git(repo: Path, *args: str, check: bool = True) -> str:
    """Run git in `repo` and return stdout as text.

    git is always started by absolute path, never out of the current directory
    or the repository under review (see `cleanroom.executables`).
    """
    executable = resolve_executable("git", untrusted=[repo])
    command = [executable, "-C", str(repo), "-c", "core.quotepath=off", *args]
    try:
        proc = subprocess.run(command, capture_output=True, check=False)
    except FileNotFoundError as exc:
        raise ExecutableNotFound("git") from exc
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
    except ExecutableNotFound:
        return False


def repo_root(path: Path) -> Path:
    return Path(git(path, "rev-parse", "--show-toplevel").strip())


def config_user_name(path: Path) -> str:
    try:
        return git(path, "config", "user.name", check=False).strip()
    except ExecutableNotFound:
        return ""


def config_user_email(path: Path) -> str:
    try:
        return git(path, "config", "user.email", check=False).strip()
    except ExecutableNotFound:
        return ""


def parse_remote_owners(url: str) -> list[str]:
    """Owner and group segments of a hosted remote URL; nothing for local paths."""
    match = _REMOTE_URL_RE.match(url.strip())
    if not match:
        return []
    segments = [part for part in match.group("path").split("/") if part]
    return segments[:-1]


def parse_remote_name(url: str) -> str:
    """Repository name of a hosted remote URL, or "" for local paths."""
    match = _REMOTE_URL_RE.match(url.strip())
    if not match:
        return ""
    segments = [part for part in match.group("path").split("/") if part]
    return segments[-1] if segments else ""


def _remote_urls(repo: Path) -> list[str]:
    try:
        raw = git(repo, "config", "--get-regexp", r"^remote\..*\.url$", check=False)
    except ExecutableNotFound:
        return []
    return [line.partition(" ")[2] for line in raw.splitlines()]


def remote_owners(repo: Path) -> list[str]:
    """Every account or organization named in this repository's remote URLs."""
    return sorted({owner for url in _remote_urls(repo) for owner in parse_remote_owners(url)})


def project_names(repo: Path) -> list[str]:
    """What the project itself is called: its remote repository names and its folder."""
    names = {parse_remote_name(url) for url in _remote_urls(repo)}
    names.add(repo_root(repo).name)
    return sorted(name for name in names if name)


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
    fmt = _RECORD + _FIELD.join(["%an", "%cn", "%ae", "%ce", "%s", "%b"])
    raw = git(repo, "log", "--no-color", "--reverse", f"--format={fmt}", f"{base}..{head}", "--")
    commits: list[Commit] = []
    for record in raw.split(_RECORD):
        if not record.strip():
            continue
        fields = [*record.split(_FIELD), "", "", "", "", "", ""][:6]
        author, committer, author_email, committer_email, subject = (
            field.strip() for field in fields[:5]
        )
        commits.append(Commit(author, committer, subject, fields[5], author_email, committer_email))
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


def strip_identity_lines(text: str) -> tuple[str, list[str], list[str]]:
    """Drop identity trailers from commit text; return the names and emails they carried."""
    kept: list[str] = []
    names: list[str] = []
    emails: list[str] = []
    for line in text.splitlines():
        if IDENTITY_LINE_RE.match(line):
            found = _IDENTITY_NAME_RE.search(line)
            if found:
                names.append(found.group("name").strip())
                if "@" in found.group("email"):
                    emails.append(found.group("email").strip())
            continue
        kept.append(line)
    return "\n".join(kept).strip(), names, emails
