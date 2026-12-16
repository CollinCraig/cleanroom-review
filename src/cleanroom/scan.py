"""Leak scanner: checks pack files for recognized identity, path, and secret patterns."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from cleanroom.errors import CleanroomError
from cleanroom.identity import IdentityScanner
from cleanroom.patterns import PLACEHOLDER_RE, Rule, default_leak_rules, fold_text

MANIFEST_NAME = "manifest.json"


@dataclass(frozen=True)
class LeakFinding:
    """Where a rule fired. Deliberately carries no matched text."""

    file: str
    line: int
    column: int
    category: str
    rule: str

    def to_dict(self) -> dict[str, object]:
        return asdict(self)

    def render(self) -> str:
        return f"{self.file}:{self.line}:{self.column}: [{self.category}] {self.rule}"


@dataclass
class ScanResult:
    files_scanned: int = 0
    rules: int = 0
    findings: list[LeakFinding] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return not self.findings

    def to_dict(self) -> dict[str, object]:
        return {
            "clean": self.clean,
            "files_scanned": self.files_scanned,
            "rules": self.rules,
            "findings": [finding.to_dict() for finding in self.findings],
        }


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _mask_placeholders(line: str) -> str:
    return PLACEHOLDER_RE.sub(lambda match: " " * len(match.group(0)), line)


# Rule categories also checked against folded text (fullwidth, NFD, lookalikes).
FOLDED_RULE_CATEGORIES = frozenset({"email", "author"})


def _first_hit(rule: Rule, text: str) -> int | None:
    for match in rule.regex.finditer(text):
        if rule.validator is None or rule.validator(match):
            return match.start(rule.group)
    return None


def scan_line(line: str, rules: Iterable[Rule]) -> list[tuple[int, Rule]]:
    """Return (column, rule) for the first hit of each rule on one line."""
    hits: list[tuple[int, Rule]] = []
    masked = _mask_placeholders(line)
    folded = None if masked.isascii() else fold_text(masked)
    for rule in rules:
        column = _first_hit(rule, masked)
        if folded is not None and rule.category in FOLDED_RULE_CATEGORIES:
            index = _first_hit(rule, folded[0])
            if index is not None:
                original = folded[1][index]
                column = original if column is None else min(column, original)
        if column is not None:
            hits.append((column + 1, rule))
    return hits


def _check_integrity(
    pack_dir: Path, require_manifest: bool, expect_manifest_sha256: str | None
) -> list[LeakFinding]:
    """Compare packed files against the checksums recorded in the manifest."""
    manifest_path = pack_dir / MANIFEST_NAME
    if not manifest_path.is_file():
        if require_manifest or expect_manifest_sha256:
            return [LeakFinding(MANIFEST_NAME, 0, 0, "integrity", "integrity.manifest-missing")]
        return []
    if expect_manifest_sha256 and (
        sha256_file(manifest_path) != expect_manifest_sha256.strip().lower()
    ):
        # The manifest vouches for every other file, so nothing below can be trusted.
        return [LeakFinding(MANIFEST_NAME, 0, 0, "integrity", "integrity.manifest-hash-mismatch")]
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        entries = manifest["files"]
    except (OSError, ValueError, KeyError, TypeError):
        return [LeakFinding(MANIFEST_NAME, 0, 0, "integrity", "integrity.manifest-unreadable")]
    findings: list[LeakFinding] = []
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict) or "path" not in entry:
            continue
        rel = str(entry["path"])
        target = pack_dir / rel
        if not target.is_file():
            findings.append(LeakFinding(rel, 0, 0, "integrity", "integrity.missing-file"))
        elif sha256_file(target) != entry.get("sha256"):
            findings.append(LeakFinding(rel, 0, 0, "integrity", "integrity.checksum-mismatch"))
    return findings


def scan_pack(
    pack_dir: Path,
    extra_rules: Iterable[Rule] = (),
    *,
    identity: IdentityScanner | None = None,
    check_integrity: bool = True,
    require_manifest: bool = False,
    expect_manifest_sha256: str | None = None,
) -> ScanResult:
    """Scan every file under `pack_dir`, including file names, for leaks.

    `identity` adds the independent identity scan. A pack on disk does not
    record whose identity was removed, so only the caller can supply it.
    """
    pack_dir = Path(pack_dir)
    if not pack_dir.is_dir():
        raise CleanroomError(f"pack directory not found: {pack_dir}")
    rules = [*default_leak_rules(), *extra_rules]
    result = ScanResult(rules=len(rules) + (len(identity) if identity else 0))

    def identity_hits(rel: str, number: int, line: str) -> None:
        if identity is None:
            return
        for column, rule_id in identity.scan_line(line):
            result.findings.append(LeakFinding(rel, number, column, "identity", rule_id))

    files = sorted(path for path in pack_dir.rglob("*") if path.is_file())
    for path in files:
        rel = path.relative_to(pack_dir).as_posix()
        result.files_scanned += 1
        for column, rule in scan_line(rel, rules):
            result.findings.append(LeakFinding(rel, 0, column, rule.category, rule.rule_id))
        identity_hits(rel, 0, rel)
        text = path.read_bytes().decode("utf-8", errors="replace")
        for number, line in enumerate(text.splitlines(), start=1):
            for column, rule in scan_line(line, rules):
                result.findings.append(
                    LeakFinding(rel, number, column, rule.category, rule.rule_id)
                )
            identity_hits(rel, number, line)
    if check_integrity:
        result.findings.extend(_check_integrity(pack_dir, require_manifest, expect_manifest_sha256))
    return result
