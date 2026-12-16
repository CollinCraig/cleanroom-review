"""Build a cold review pack: redacted diff, commit text, and context files."""

from __future__ import annotations

import json
import re
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from cleanroom import __version__, gitutil
from cleanroom.errors import CleanroomError
from cleanroom.identity import IdentityBuilder, IdentityScanner, ambient_handles
from cleanroom.redact import PLACEHOLDERS, Redactor
from cleanroom.scan import MANIFEST_NAME, ScanResult, scan_pack, sha256_file

PACK_SCHEMA = "cleanroom-pack/1"
ARTIFACT_NAME = "artifact.md"
DIFF_NAME = "diff.patch"
COMMITS_NAME = "commits.txt"
CONTEXT_DIR = "context"
DEFAULT_TITLE = "Change under review"

_SKIP_DIRS = {".git", "__pycache__", ".venv", "node_modules"}


@dataclass
class PackOptions:
    repo: Path
    rev_range: str | None = None
    staged: bool = False
    files: list[str] = field(default_factory=list)
    output: Path | None = None
    redact: list[str] = field(default_factory=list)
    redact_regex: list[str] = field(default_factory=list)
    title: str | None = None
    description: str | None = None
    # Names the operator vouches for; redacted everywhere, exactly as given.
    authors: list[str] = field(default_factory=list)
    # Tokens the operator declares are not identities; never redacted or flagged.
    not_identity: list[str] = field(default_factory=list)
    # Let names from commit metadata be replaced inside code as well as prose.
    trust_commit_authors: bool = False
    # Read git config, remotes, login name, and host name as identity sources.
    ambient_identity: bool = True


@dataclass
class PackResult:
    pack_dir: Path
    manifest: dict
    scan: ScanResult
    skipped_files: int = 0
    manifest_sha256: str = ""


def _fence(content: str) -> str:
    longest = max((len(run) for run in re.findall(r"`+", content)), default=0)
    return "`" * max(4, longest + 1)


def _numbered(content: str) -> str:
    lines = content.splitlines()
    width = max(4, len(str(len(lines))))
    return "\n".join(f"{number:>{width}} | {line}" for number, line in enumerate(lines, start=1))


def _prepare_output(output: Path | None) -> Path:
    if output is None:
        return Path(tempfile.mkdtemp(prefix="cleanroom-pack-"))
    output = Path(output)
    if output.exists():
        if not output.is_dir():
            raise CleanroomError(f"--output is not a directory: {output}")
        if any(output.iterdir()):
            raise CleanroomError(f"--output directory is not empty: {output}")
    else:
        output.mkdir(parents=True)
    return output


def _require_inside(child: Path, root: Path, raw: str) -> None:
    """Refuse a path that a symlink or junction carries outside the folder that was named."""
    try:
        child.resolve().relative_to(root)
    except (ValueError, OSError, RuntimeError) as exc:
        raise CleanroomError(
            f"--files {raw}: {child.name} resolves outside the named location "
            "(symlink or junction); refusing to pack it",
            code="path_escape",
        ) from exc


def _expand_files(paths: list[str]) -> list[Path]:
    found: list[Path] = []
    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            root = path.resolve()
            for child in sorted(path.rglob("*")):
                if _SKIP_DIRS.intersection(child.relative_to(path).parts):
                    continue
                if child.is_symlink() or child.is_file():
                    _require_inside(child, root, raw)
                if child.is_file():
                    found.append(child)
        elif path.is_file():
            if path.is_symlink():
                _require_inside(path, path.parent.resolve(), raw)
            found.append(path)
        else:
            raise CleanroomError(f"--files path not found: {raw}")
    return found


def _context_name(path: Path, bases: list[Path]) -> str:
    """Pack-relative name for a context file; never escapes the context directory."""
    resolved = path.resolve()
    relative: Path | None = None
    for base in bases:
        try:
            relative = resolved.relative_to(base.resolve())
            break
        except ValueError:
            continue
    parts = list(relative.parts) if relative is not None else [resolved.name]
    parts = [part for part in parts if part not in ("", ".", "..")] or [resolved.name]
    return "/".join(parts)


def _unique_name(name: str, files: set[str], dirs: set[str]) -> str:
    """`name`, with a numeric suffix where it would collide with a name already used.

    Called on the redacted name: different files can redact to the same name
    ("jane.tester.txt" and "jane-tester.txt" both become
    "[REDACTED_IDENTITY].txt"), and a file can redact to the name of another
    file's folder. Case is ignored, as on the file systems packs land on.
    """
    parts = name.split("/")
    for index, original in enumerate(parts):
        last = index == len(parts) - 1
        counter = 2
        while True:
            prefix = "/".join(parts[: index + 1]).lower()
            if prefix not in files and not (last and prefix in dirs):
                break
            stem, dot, suffix = original.rpartition(".")
            parts[index] = f"{stem}-{counter}.{suffix}" if dot and stem else f"{original}-{counter}"
            counter += 1
    unique = "/".join(parts)
    files.add(unique.lower())
    dirs.update("/".join(parts[:index]).lower() for index in range(1, len(parts)))
    return unique


def _describe_range(repo: Path, rev_range: str, branches: set[str], counts: dict) -> str:
    """Render the packed range for metadata without naming any ref or commit."""
    base, separator, head = gitutil.split_range(rev_range)
    rendered = []
    for rev in (base, head):
        kind, names = gitutil.resolve_ref_names(repo, rev)
        suffix = rev[len(re.sub(r"(?:[~^]\d*|@\{[^}]*\})+$", "", rev)) :]
        if kind == "head":
            rendered.append(rev)
        elif kind == "ref":
            branches.update(names)
            counts["branch"] += 1
            rendered.append(PLACEHOLDERS["branch"] + suffix)
        else:
            counts["ref"] += 1
            rendered.append(PLACEHOLDERS["ref"] + suffix)
    return separator.join(rendered)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def _render_commits(commits: list[tuple[str, str]]) -> str:
    total = len(commits)
    blocks = []
    for index, (subject, body) in enumerate(commits, start=1):
        block = f"Commit {index} of {total}\nSubject: {subject}\n"
        if body:
            block += f"\n{body}\n"
        blocks.append(block)
    return "\n---\n".join(blocks)


def _render_artifact(
    title: str,
    description: str | None,
    source_line: str,
    commits: list[tuple[str, str]],
    diff: str,
    context: list[tuple[str, str]],
    code_identity_redactions: int = 0,
) -> str:
    out = [
        f"# Review pack: {title}",
        "",
        "This is a cold review pack. Author identity, local paths, branch names, and",
        "tracker references were mechanically replaced with placeholders such as",
        f"{PLACEHOLDERS['author']}. Judge the material, not its origin.",
        "",
        f"Source: {source_line}",
        f"Identity placeholders inside code lines: {code_identity_redactions}",
        "",
    ]
    if description:
        out += ["## Stated intent (author's claim, unverified)", "", description.strip(), ""]
    if commits:
        out += [f"## Commit messages ({len(commits)})", ""]
        total = len(commits)
        for index, (subject, body) in enumerate(commits, start=1):
            out += [f"### Commit {index} of {total}: {subject}", ""]
            if body:
                out += [body, ""]
    if diff:
        fence = _fence(diff)
        out += ["## Diff", "", f"{fence}diff", diff.rstrip("\n"), fence, ""]
    if context:
        out += [f"## Context files ({len(context)})", ""]
        out += ["Line numbers are added for citation; they are not part of the files.", ""]
        for name, content in context:
            numbered = _numbered(content)
            fence = _fence(numbered)
            out += [f"### {CONTEXT_DIR}/{name}", "", f"{fence}text", numbered, fence, ""]
    return "\n".join(out)


def build_pack(options: PackOptions) -> PackResult:
    """Create the pack directory, then prove it leak-free with the scanner."""
    if options.rev_range and options.staged:
        raise CleanroomError("give either a revision range or --staged, not both")
    if not (options.rev_range or options.staged or options.files):
        raise CleanroomError("nothing to pack: give a revision range, --staged, or --files")

    repo = Path(options.repo)
    in_repo = repo.is_dir() and gitutil.is_repo(repo)
    if (options.rev_range or options.staged) and not in_repo:
        raise CleanroomError(f"not a git repository: {repo} (use --files outside git)")

    # A project cannot hide its own name from a review of its own code, so that
    # name is never an identity signal, even when a login or mailbox matches it.
    project = gitutil.project_names(repo) if in_repo and options.ambient_identity else []
    identity = IdentityBuilder(ignore=[*options.not_identity, *project])
    for author in options.authors:
        if not author.strip():
            raise CleanroomError("--author name must not be empty")
        identity.add_name(author, trusted=True, explicit=True)
    branches: set[str] = set()
    extra_counts = {"branch": 0, "ref": 0}
    raw_diff = ""
    raw_commits: list[tuple[str, str]] = []
    range_label: str | None = None

    if options.ambient_identity:
        # The operator's own git config and machine are theirs to vouch for.
        config_dir = repo if repo.is_dir() else Path.cwd()
        identity.add_name(gitutil.config_user_name(config_dir), trusted=True)
        identity.add_email(gitutil.config_user_email(config_dir), trusted=True)
        for kind, token in ambient_handles():
            identity.add_handle(token, kind, trusted=True)
        if in_repo:
            for owner in gitutil.remote_owners(repo):
                identity.add_handle(owner, "remote-owner", trusted=True)
    if in_repo:
        branch = gitutil.current_branch(repo)
        if branch:
            branches.add(branch)

    if options.rev_range:
        raw_diff = gitutil.diff_range(repo, options.rev_range)
        # Commit metadata is written by whoever made the change under review.
        # Unless the operator opts in, those names are replaced in prose only.
        trusted = options.trust_commit_authors
        for commit in gitutil.log_range(repo, options.rev_range):
            body, trailer_names, trailer_emails = gitutil.strip_identity_lines(commit.body)
            for name in (commit.author, commit.committer, *trailer_names):
                identity.add_name(name, trusted=trusted)
            for email in (commit.author_email, commit.committer_email, *trailer_emails):
                identity.add_email(email, trusted=trusted)
            raw_commits.append((commit.subject, body))
        range_label = _describe_range(repo, options.rev_range, branches, extra_counts)
        mode = "range"
    elif options.staged:
        raw_diff = gitutil.diff_staged(repo)
        mode = "staged"
    else:
        mode = "files"

    signals = identity.signals()
    redactor = Redactor(
        signals=signals,
        branches=branches,
        literals=options.redact,
        regexes=options.redact_regex,
    )

    context: list[tuple[str, str]] = []
    skipped = 0
    bases = [gitutil.repo_root(repo)] if in_repo else []
    bases.append(Path.cwd())
    used_files: set[str] = set()
    used_dirs: set[str] = set()
    for path in _expand_files(options.files):
        data = path.read_bytes()
        if b"\x00" in data:
            skipped += 1
            continue
        # De-duplicate after redaction, never before: two names that differ only
        # in the redacted part would otherwise overwrite each other.
        rel = _unique_name(redactor.redact(_context_name(path, bases)), used_files, used_dirs)
        context.append((rel, redactor.redact(data.decode("utf-8", errors="replace"))))

    if not raw_diff.strip() and not context:
        raise CleanroomError("nothing to pack: the diff is empty and no context files were read")

    diff = redactor.redact(raw_diff) if raw_diff.strip() else ""
    commits = [
        (redactor.redact(subject, prose=True), redactor.redact(body, prose=True))
        for subject, body in raw_commits
    ]
    title = redactor.redact(options.title.strip(), prose=True) if options.title else DEFAULT_TITLE
    description = redactor.redact(options.description, prose=True) if options.description else None

    if mode == "range":
        source_line = f"git revision range {range_label} ({len(commits)} commit(s))"
    elif mode == "staged":
        source_line = "staged changes (git index)"
    else:
        source_line = "standalone files"

    pack_dir = _prepare_output(options.output)
    written: list[str] = []
    if diff:
        _write(pack_dir / DIFF_NAME, diff)
        written.append(DIFF_NAME)
    if commits:
        _write(pack_dir / COMMITS_NAME, _render_commits(commits))
        written.append(COMMITS_NAME)
    for rel, content in context:
        _write(pack_dir / CONTEXT_DIR / rel, content)
        written.append(f"{CONTEXT_DIR}/{rel}")
    artifact = _render_artifact(
        title, description, source_line, commits, diff, context, redactor.code_identity_redactions
    )
    _write(pack_dir / ARTIFACT_NAME, artifact)
    written.insert(0, ARTIFACT_NAME)

    counts = dict(redactor.counts)
    for category, extra in extra_counts.items():
        counts[category] += extra

    # The manifest records what was redacted as counts only. Raw redaction
    # inputs (names, literals, regexes) are never written to disk.
    manifest = {
        "schema": PACK_SCHEMA,
        "tool_version": __version__,
        "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "title": title,
        "has_description": description is not None,
        "source": {
            "mode": mode,
            "range": range_label,
            "commit_count": len(commits),
            "context_file_count": len(context),
            "skipped_binary_files": skipped,
        },
        "redactions": counts,
        "code_line_identity_redactions": redactor.code_identity_redactions,
        "redaction_rules": {
            "author_names": redactor.author_count,
            "identity_signals": redactor.signal_count,
            "explicit_authors": len(options.authors),
            "not_identity": len(options.not_identity),
            "trusted_commit_authors": options.trust_commit_authors,
            "branch_names": redactor.branch_count,
            "custom_literals": redactor.literal_count,
            "custom_regexes": redactor.regex_count,
        },
        "files": [
            {
                "path": rel,
                "sha256": sha256_file(pack_dir / rel),
                "bytes": (pack_dir / rel).stat().st_size,
            }
            for rel in written
        ],
        "leak_check": {"status": "pending", "findings": 0},
    }

    def write_manifest() -> None:
        _write(pack_dir / MANIFEST_NAME, json.dumps(manifest, indent=2) + "\n")

    write_manifest()
    scan = scan_pack(pack_dir, redactor.leak_rules(), identity=IdentityScanner(signals))
    manifest["leak_check"] = {
        "status": "clean" if scan.clean else "failed",
        "findings": len(scan.findings),
        "files_scanned": scan.files_scanned,
        "rules": scan.rules,
    }
    write_manifest()
    return PackResult(
        pack_dir=pack_dir,
        manifest=manifest,
        scan=scan,
        skipped_files=skipped,
        manifest_sha256=sha256_file(pack_dir / MANIFEST_NAME),
    )
