"""Detection patterns shared by the redactor and the leak scanner.

Keeping one definition per pattern means `pack` can never redact with a looser
rule than `verify-pack` scans with. Identity signals are the exception: they
are checked a second time by `cleanroom.identity.IdentityScanner`, which does
not use these regexes at all.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from cleanroom.errors import CleanroomError

PLACEHOLDER_RE = re.compile(r"(\[REDACTED_[A-Z]+\])")

# Unified diff hunk header. Group 1 is structural and must survive untouched.
HUNK_HEADER_RE = re.compile(r"^(@@+ (?:-\d+(?:,\d+)? )+\+\d+(?:,\d+)? @@+)")

# The local part must start with an alphanumeric so a leading diff marker
# ("+" or "-") is never swallowed into the match.
EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9])[A-Za-z0-9][A-Za-z0-9._%+-]*@(?!\dx\.)(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}"
)

_NAME = r"[^\\/\s\"'<>|:*?\[\]{}$%`,;()]+"
_REST = r"(?:[\\/][^\s\"'<>|*?`]*)?"

# Windows profile paths (any slash style, including JSON-escaped), their
# MSYS/WSL spellings, and POSIX home directories. Placeholder names such as
# <name>, $USER or %USERNAME% are deliberately not matched.
HOME_PATH_RE = re.compile(
    r"(?<![\w.])(?:"
    r"[A-Za-z]:[\\/]+[Uu]sers[\\/]+"
    r"|(?:/mnt)?/[A-Za-z]/Users/"
    r"|/(?:Users|home)/"
    r")" + _NAME + _REST
)

# Tracker references. Order matters: URLs first, bare "#123" last.
REF_RES = (
    re.compile(
        r"(?:https?://[^\s/]+/(?:\S*?/)?)?"
        r"\b(?:pull|pulls|issues|merge_requests|discussions)/\d+\b(?:#[\w-]+)?"
    ),
    re.compile(r"\b(?:PR|MR|pull request|merge request|issue|bug)\s*#\d+\b", re.IGNORECASE),
    re.compile(r"\bGH-\d+\b", re.IGNORECASE),
    re.compile(r"(?<![\w&#])(?:[\w.-]+/[\w.-]+)?#\d+\b"),
)

TRAILING_PUNCTUATION = ".,;:)]}"


def home_dir_pattern(home: Path | str | None = None) -> re.Pattern[str] | None:
    """Pattern for the current user's home directory, wherever it lives."""
    try:
        home_text = str(home if home is not None else Path.home())
    except (RuntimeError, OSError):
        return None
    segments = [part for part in re.split(r"[\\/]+", home_text) if part]
    if len(segments) < 2:
        return None
    prefix = r"[\\/]" if home_text.startswith(("/", "\\")) else ""
    body = r"[\\/]+".join(re.escape(part) for part in segments)
    return re.compile(r"(?<![\w.])" + prefix + body + r"(?![\w-])" + _REST, re.IGNORECASE)


@dataclass(frozen=True)
class Rule:
    """One leak-scanner rule. `rule_id` is safe to print; it never holds raw input."""

    category: str
    rule_id: str
    regex: re.Pattern[str]
    validator: Callable[[re.Match[str]], bool] | None = None


_FAKE_VALUE_HINTS = ("example", "placeholder", "redacted", "changeme", "xxxx", "your")


def _looks_random(value: str) -> bool:
    has_digit = any(ch.isdigit() for ch in value)
    has_alpha = any(ch.isalpha() for ch in value)
    lowered = value.lower()
    return has_digit and has_alpha and not any(hint in lowered for hint in _FAKE_VALUE_HINTS)


def _whole_match_random(match: re.Match[str]) -> bool:
    return _looks_random(match.group(0))


def _group_one_random(match: re.Match[str]) -> bool:
    return _looks_random(match.group(1))


_SECRET_RULES = (
    Rule(
        "secret",
        "secret.private-key",
        re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"),
    ),
    Rule("secret", "secret.github-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}")),
    Rule("secret", "secret.github-pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}")),
    Rule(
        "secret",
        "secret.sk-key",
        re.compile(r"(?<![A-Za-z0-9_-])sk-[A-Za-z0-9_-]{20,}"),
        _whole_match_random,
    ),
    Rule("secret", "secret.aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    Rule(
        "secret",
        "secret.stripe-key",
        re.compile(r"(?<![A-Za-z0-9])[sr]k_(?:live|test)_[A-Za-z0-9]{16,}"),
        _whole_match_random,
    ),
    Rule("secret", "secret.slack-token", re.compile(r"\bxox[abeoprs]-[0-9]{8,}-[A-Za-z0-9-]{8,}")),
    Rule(
        "secret",
        "secret.google-api-key",
        re.compile(r"\bAIza[0-9A-Za-z_-]{35}(?![0-9A-Za-z_-])"),
    ),
    Rule(
        "secret",
        "secret.jwt",
        re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    ),
    Rule(
        "secret",
        "secret.bearer-token",
        re.compile(r"\b[Bb]earer\s+([A-Za-z0-9._~+/-]{20,}=*)"),
        _group_one_random,
    ),
    Rule(
        "secret",
        "secret.key-assignment",
        re.compile(
            r"(?i)(?:api[_-]?key|secret|token|passwd|password|access[_-]?key)[A-Za-z0-9_-]*"
            r"[\"']?\s*[:=]\s*[\"']([A-Za-z0-9_\-/+=.]{16,})[\"']"
        ),
        _group_one_random,
    ),
    Rule(
        "secret",
        "secret.env-assignment",
        re.compile(
            r"^[+\- ]?\s*(?:export\s+)?"
            r"[A-Z0-9_]*(?:API_?KEY|SECRET|TOKEN|PASSWORD|ACCESS_?KEY)[A-Z0-9_]*"
            r"=([^\s\"']{16,})\s*$"
        ),
        _group_one_random,
    ),
)


def default_leak_rules(home: Path | str | None = None) -> list[Rule]:
    """Built-in rules: emails, user home paths, and common secret shapes."""
    rules = [
        Rule("email", "email.address", EMAIL_RE),
        Rule("home-path", "home-path.user-dir", HOME_PATH_RE),
    ]
    home_re = home_dir_pattern(home)
    if home_re is not None:
        rules.append(Rule("home-path", "home-path.current-user", home_re))
    rules.extend(_SECRET_RULES)
    return rules


def compile_user_regex(pattern: str, flag: str) -> re.Pattern[str]:
    """Compile a user-supplied regex, rejecting broken or match-everything patterns."""
    try:
        compiled = re.compile(pattern)
    except re.error as exc:
        raise CleanroomError(f"invalid {flag} pattern: {exc}") from exc
    if compiled.search("") is not None:
        raise CleanroomError(f"{flag} pattern must not match the empty string")
    return compiled


def custom_rules(literals: list[str] | None, regexes: list[str] | None) -> list[Rule]:
    """Scanner rules for user-supplied literals and regexes, identified by index only."""
    rules: list[Rule] = []
    for index, literal in enumerate(literals or [], start=1):
        if not literal.strip():
            raise CleanroomError("--redact literal must not be empty")
        regex = re.compile(re.escape(literal), re.IGNORECASE)
        rules.append(Rule("custom", f"custom.literal-{index}", regex))
    for index, pattern in enumerate(regexes or [], start=1):
        regex = compile_user_regex(pattern, "--redact-regex")
        rules.append(Rule("custom", f"custom.regex-{index}", regex))
    return rules
