"""Mechanical redaction of identity, location, and tracker details."""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

from cleanroom.identity import BOUNDARY_ALNUM, BOUNDARY_WORD, Signal
from cleanroom.patterns import (
    EMAIL_GROUP,
    EMAIL_RE,
    HOME_PATH_RE,
    HUNK_HEADER_RE,
    PLACEHOLDER_RE,
    REF_GROUP,
    REF_RES,
    TRAILING_PUNCTUATION,
    Rule,
    custom_rules,
    fold_simple,
    fold_text,
    home_dir_pattern,
)

CATEGORIES = ("author", "identity", "email", "path", "branch", "ref", "custom")
IDENTITY_CATEGORIES = ("author", "identity")
# Categories also matched against folded text (see `fold_text`), so a name or
# address spelled in NFD, fullwidth forms, lookalike letters, or with an
# invisible character inside is still found.
FOLDED_CATEGORIES = frozenset({"author", "identity", "email"})

PLACEHOLDERS = {
    "author": "[REDACTED_AUTHOR]",
    "identity": "[REDACTED_IDENTITY]",
    "email": "[REDACTED_EMAIL]",
    "path": "[REDACTED_PATH]",
    "branch": "[REDACTED_BRANCH]",
    "ref": "[REDACTED_REF]",
    "custom": "[REDACTED_CUSTOM]",
}

# Names that identify nobody. Redacting them would only shred ordinary code.
GENERIC_AUTHOR_NAMES = frozenset(
    {
        "admin",
        "bot",
        "build",
        "ci",
        "dev",
        "developer",
        "git",
        "github",
        "nobody",
        "none",
        "root",
        "runner",
        "test",
        "ubuntu",
        "unknown",
        "user",
    }
)

# Branch names too common to redact inside diff bodies ("int main()" must survive).
# They are still redacted wherever the pack states which ref was packed.
GENERIC_BRANCH_NAMES = frozenset(
    {
        "dev",
        "develop",
        "development",
        "head",
        "main",
        "master",
        "next",
        "release",
        "stable",
        "staging",
        "trunk",
    }
)


def is_generic_branch(name: str) -> bool:
    return name.rsplit("/", 1)[-1].lower() in GENERIC_BRANCH_NAMES


def _clean_names(names: Iterable[str], generic: frozenset[str]) -> list[str]:
    seen: dict[str, str] = {}
    for raw in names:
        name = " ".join(raw.split())
        if len(name) < 2 or name.lower() in generic:
            continue
        seen.setdefault(name.lower(), name)
    # Longest first so "Jane Q. Tester" wins over a shorter overlapping name.
    return sorted(seen.values(), key=lambda value: (-len(value), value))


def _signal_regexes(signals: Iterable[Signal]) -> list[tuple[str, re.Pattern[str]]]:
    """One alternation per (category, boundary), longest spelling first.

    Signal texts are already folded, so these also match folded text.
    """
    groups: dict[tuple[str, str], list[str]] = {}
    for signal in signals:
        groups.setdefault((signal.category, signal.boundary), []).append(signal.text)
    compiled = []
    for (category, boundary), texts in sorted(groups.items()):
        body = "|".join(
            r"\s+".join(re.escape(part) for part in text.split())
            for text in sorted(set(texts), key=lambda value: (-len(value), value))
        )
        if boundary == BOUNDARY_WORD:
            pattern = rf"(?<!\w)(?:{body})(?!\w)"
        elif boundary == BOUNDARY_ALNUM:
            pattern = rf"(?<![^\W_])(?:{body})(?![^\W_])"
        else:
            pattern = rf"(?:{body})"
        compiled.append((category, re.compile(pattern, re.IGNORECASE)))
    return compiled


class Redactor:
    """Applies every redaction rule and counts what it replaced.

    Rules never rewrite an existing placeholder and never touch the structural
    part of a unified diff hunk header. Matching is per line.

    Text is redacted either as code (the default: diffs, files, file names) or
    as prose (`prose=True`: commit messages, title, description). Identity
    signals with `in_code=False` come from commit metadata, which the author of
    the change controls; they are replaced in prose only, so they can never
    blank out code. `authors` is for names the caller vouches for and applies
    everywhere.
    """

    def __init__(
        self,
        *,
        authors: Iterable[str] = (),
        signals: Iterable[Signal] = (),
        branches: Iterable[str] = (),
        literals: list[str] | None = None,
        regexes: list[str] | None = None,
        home: Path | str | None = None,
        tracker_refs: bool = True,
    ) -> None:
        self.counts: dict[str, int] = dict.fromkeys(CATEGORIES, 0)
        # Identity replacements made inside code, reported to the judges.
        self.code_identity_redactions = 0
        signals = list(signals)
        self._signal_names = sum(1 for signal in signals if signal.kind == "name")
        self.signal_count = len(signals)
        self._author_names = _clean_names(authors, GENERIC_AUTHOR_NAMES)
        self._branch_names = [
            name for name in _clean_names(branches, frozenset()) if not is_generic_branch(name)
        ]
        self._custom_rules = custom_rules(literals, regexes)
        self.literal_count = len(literals or [])
        self.regex_count = len(regexes or [])

        self._author_res = [
            re.compile(
                r"(?<!\w)"
                + r"\s+".join(re.escape(part) for part in fold_simple(name).split())
                + r"(?!\w)",
                re.IGNORECASE,
            )
            for name in self._author_names
        ]
        self._branch_res = [
            re.compile(r"(?<![\w-])" + re.escape(name) + r"(?![\w/-])")
            for name in self._branch_names
        ]
        self._home_re = home_dir_pattern(home)

        # (category, pattern, keep trailing punctuation outside the placeholder,
        #  the group that is replaced: 0 for the whole match)
        self._stages: list[tuple[str, re.Pattern[str], bool, int | str]] = []
        self._stages += [("custom", rule.regex, False, 0) for rule in self._custom_rules]
        self._stages.append(("email", EMAIL_RE, False, EMAIL_GROUP))
        if self._home_re is not None:
            self._stages.append(("path", self._home_re, True, 0))
        self._stages.append(("path", HOME_PATH_RE, True, 0))
        self._stages += [("author", regex, False, 0) for regex in self._author_res]
        self._stages += [
            (category, regex, False, 0)
            for category, regex in _signal_regexes(s for s in signals if s.in_code)
        ]
        self._stages += [("branch", regex, False, 0) for regex in self._branch_res]
        if tracker_refs:
            self._stages += [
                ("ref", regex, False, REF_GROUP if REF_GROUP in regex.groupindex else 0)
                for regex in REF_RES
            ]
        # Prose additionally gets the signals that must stay out of code.
        self._prose_stages = self._stages + [
            (category, regex, False, 0)
            for category, regex in _signal_regexes(s for s in signals if not s.in_code)
        ]

    @property
    def author_count(self) -> int:
        return len(self._author_names) + self._signal_names

    @property
    def branch_count(self) -> int:
        return len(self._branch_names)

    def redact(self, text: str, *, prose: bool = False) -> str:
        """Redact multi-line text, preserving diff hunk headers verbatim."""
        out: list[str] = []
        for line in text.splitlines(keepends=True):
            header = HUNK_HEADER_RE.match(line)
            if header:
                out.append(header.group(1) + self._redact_segment(line[header.end(1) :], prose))
            else:
                out.append(self._redact_segment(line, prose))
        return "".join(out)

    def _redact_segment(self, segment: str, prose: bool = False) -> str:
        if not segment.strip():
            return segment
        # Existing placeholders are passed through untouched, which keeps
        # redaction idempotent.
        parts = PLACEHOLDER_RE.split(segment)
        for index in range(0, len(parts), 2):
            if parts[index]:
                parts[index] = self._redact_plain(parts[index], prose)
        return "".join(parts)

    def _redact_plain(self, text: str, prose: bool = False) -> str:
        """Replace every match, merging overlaps so no fragment is left behind.

        All stages match against the original text. Where matches from
        different rules overlap, their union is replaced by one placeholder,
        labeled by the longest match (earlier stages win ties).
        """
        spans: list[tuple[int, int, int, str]] = []
        stages = self._prose_stages if prose else self._stages
        for priority, (category, pattern, keep_punctuation, group) in enumerate(stages):
            for match in pattern.finditer(text):
                start, end = match.span(group)
                if keep_punctuation:
                    end = start + len(match.group(group).rstrip(TRAILING_PUNCTUATION))
                if end > start:
                    spans.append((start, end, priority, category))
        if not text.isascii():
            # Identity and email rules also run on folded text; each hit is mapped
            # back to the original characters it came from. ASCII text folds to
            # itself (up to case, which these rules ignore), so it is skipped.
            folded, starts, ends = fold_text(text)
            for priority, (category, pattern, _keep, group) in enumerate(stages):
                if category not in FOLDED_CATEGORIES:
                    continue
                for match in pattern.finditer(folded):
                    start, end = match.span(group)
                    if end > start:
                        spans.append((starts[start], ends[end - 1], priority, category))
        if not spans:
            return text
        spans.sort()

        # Each merged entry: [start, end, (best length, -priority), category]
        merged: list[list] = []
        for start, end, priority, category in spans:
            rank = (end - start, -priority)
            if merged and start < merged[-1][1]:
                last = merged[-1]
                last[1] = max(last[1], end)
                if rank > last[2]:
                    last[2], last[3] = rank, category
            else:
                merged.append([start, end, rank, category])

        out: list[str] = []
        cursor = 0
        for start, end, _rank, category in merged:
            out.append(text[cursor:start])
            out.append(PLACEHOLDERS[category])
            self.counts[category] += 1
            if not prose and category in IDENTITY_CATEGORIES:
                self.code_identity_redactions += 1
            cursor = end
        out.append(text[cursor:])
        return "".join(out)

    def leak_rules(self) -> list[Rule]:
        """Scanner rules for everything this redactor was asked to remove.

        Used by `pack` to prove its own output; the rules live in memory only.
        """
        rules = list(self._custom_rules)
        rules += [
            Rule("author", f"author.name-{index}", regex)
            for index, regex in enumerate(self._author_res, start=1)
        ]
        rules += [
            Rule("branch", f"branch.name-{index}", regex)
            for index, regex in enumerate(self._branch_res, start=1)
        ]
        return rules


def scrub_text(text: str) -> str:
    """Remove emails and user home paths from text that was not packed (judge output)."""
    return Redactor(tracker_refs=False).redact(text)
