"""Detection patterns shared by the redactor and the leak scanner.

Keeping one definition per pattern means `pack` can never redact with a looser
rule than `verify-pack` scans with. Identity signals are the exception: they
are checked a second time by `cleanroom.identity.IdentityScanner`, which does
not use these regexes at all.
"""

from __future__ import annotations

import functools
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from cleanroom.errors import CleanroomError

PLACEHOLDER_RE = re.compile(r"(\[REDACTED_[A-Z]+\])")

# Unified diff hunk header. Group 1 is structural and must survive untouched.
HUNK_HEADER_RE = re.compile(r"^(@@+ (?:-\d+(?:,\d+)? )+\+\d+(?:,\d+)? @@+)")

# Email addresses, including non-ASCII local parts and domains (IDN), the
# URL-encoded "%40", and the "(at)" / "[at]" / " at " spellings people use to
# dodge scrapers. The fullwidth at sign is caught by matching folded text too
# (see `fold_text`). The reported address starts with a letter or digit, so a
# leading diff marker ("+" or "-") is never swallowed. Retina asset names such
# as "logo@2x.png" are not addresses.
_AT_SIGN = r"(?:@|%40|\s*[(\[{]\s*(?i:at)\s*[)\]}]\s*)"
_DOMAIN = r"(?:[\w-]+\.)+[^\W\d_]{2,}"
_NOT_ASSET = r"(?!\dx\.(?:png|jpe?g|gif|webp|svg|avif|ico|bmp)\b)"
# A match starts only where a run of address characters starts. Starting inside
# a run would re-scan it from every position: quadratic on a long dotted line.
# Any separators that lead the run ("+bob@..." after a diff marker, "+_jane@...",
# "--_jane@...") are matched but left outside the EMAIL_GROUP group, which is the
# part that is reported and replaced. Python's fixed-width lookbehind cannot skip
# a separator run of any length, so it is consumed instead. The lookahead after
# it fails at once on a run that holds no letter or digit, which keeps it linear.
_EMAIL_START = r"(?<![\w.%+-])[._%+-]*(?=[^\W_])"
_EMAIL_WRITTEN = r"[^\W_][\w.%+-]*?" + _AT_SIGN + _NOT_ASSET + _DOMAIN
# " at " only between a handle-shaped local part (it has a dot, underscore, or
# digit) and a domain, so prose such as "hosted at example.com" is left alone.
# The lookahead keeps this linear: no nested quantifiers over the same letters.
_EMAIL_SPOKEN = r"(?=[\w%+-]*[._\d])[^\W_][\w.%+-]*\s+(?i:at)\s+" + _DOMAIN
EMAIL_GROUP = "address"
EMAIL_RE = re.compile(
    _EMAIL_START + "(?P<" + EMAIL_GROUP + ">" + _EMAIL_WRITTEN + "|" + _EMAIL_SPOKEN + ")"
)

# Lookalike letters folded to the Latin letter they imitate, after case folding.
_CONFUSABLES = str.maketrans(
    {
        # Cyrillic
        "\u0430": "a", "\u0435": "e", "\u043e": "o", "\u0440": "p", "\u0441": "c",
        "\u0443": "y", "\u0445": "x", "\u043a": "k", "\u0456": "i", "\u0458": "j",
        "\u0455": "s", "\u0501": "d", "\u04bb": "h", "\u04cf": "l", "\u051b": "q",
        "\u051d": "w",
        # Greek
        "\u03b1": "a", "\u03bf": "o", "\u03c1": "p", "\u03bd": "v", "\u03b9": "i",
        "\u03ba": "k", "\u03c5": "u", "\u03c7": "x", "\u03f2": "c",
        # Latin letters with no decomposition that are written without the mark
        "\u0131": "i", "\u0261": "g", "\u00f8": "o", "\u0111": "d", "\u0142": "l",
        "\u0127": "h",
    }
)  # fmt: skip


@functools.lru_cache(maxsize=4096)
def _fold_piece(piece: str) -> str:
    decomposed = unicodedata.normalize("NFKD", piece)
    kept = "".join(
        char
        for char in decomposed
        if not unicodedata.category(char).startswith("M") and unicodedata.category(char) != "Cf"
    )
    return unicodedata.normalize("NFKC", kept.casefold()).translate(_CONFUSABLES)


def fold_text(text: str) -> tuple[str, list[int], list[int]]:
    """Fold text so spellings of the same thing compare equal.

    Folds compatibility forms (fullwidth letters and the fullwidth at sign,
    ligatures, NBSP), case (including special casing such as dotted capital I),
    accents (NFC or NFD alike), common Cyrillic and Greek lookalike letters, and
    drops invisible format characters such as zero-width spaces.

    Returns the folded text and, for each folded character, the start and end
    index of the original characters it came from, so a match found in the
    folded text can be replaced or reported at its place in the original.
    """
    out: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    index, length = 0, len(text)
    while index < length:
        end = index + 1
        while end < length and unicodedata.category(text[end]).startswith("M"):
            end += 1
        for char in _fold_piece(text[index:end]):
            out.append(char)
            starts.append(index)
            ends.append(end)
        index = end
    return "".join(out), starts, ends


def fold_simple(text: str) -> str:
    """`fold_text` without the index maps."""
    return fold_text(text)[0]


_NAME_CHAR = r"[^\\/\s\"'<>|:*?\[\]{}$%`,;()]"
_NAME = _NAME_CHAR + "+"
# Windows profile folders are often named after a display name ("Jane Doe"). A
# name with spaces is only taken when a path separator follows it, so prose
# after a bare profile path is not swallowed.
_PROFILE_NAME = r"(?:" + _NAME + r"(?: " + _NAME + r"){1,3}(?=[\\/])|" + _NAME + r")"
_REST = r"(?:[\\/][^\s\"'<>|*?`]*)?"

# What may come right before a POSIX home path. Not a letter, digit, underscore,
# or dot, so "src/home/x" and "example.com/home/x" are left alone; except the few
# things that sit glued to a real path: a JSON or C escape ("\n/home/jane" in a
# stack trace), a compiler or linker search flag ("-I/home/jane"), or an underscore.
_POSIX_LEAD = (
    r"(?:(?<![\w.])|(?<=\\[ntr])|(?<=-[ILBFR])|(?<=-isystem)|(?<=-iquote)|(?<=-idirafter)"
    r"|(?<=_))"
)
# Before a drive letter only another letter is ruled out ("\nC:\\Users" in JSON
# and "-IC:/Users/jane" or "/IC:\Users\jane" flags are still paths).
_DRIVE_LEAD = r"(?:(?<![A-Za-z])|(?<=\\[ntr])|(?<=[-/][ILBFR]))"
# Windows ignores case in paths, so "C:\USers\jane" is as real as "C:\Users\jane".
_WINDOWS_PROFILE_DIR = r"(?i:users|profiles|documents and settings)"
_UNC_PROFILE_DIR = r"(?i:users|profiles|documents and settings|home)"

# User home directories, in every spelling the redactor and the scanner must agree on:
# - Windows profiles on any drive, any slash style, JSON-escaped, with spaces;
# - UNC profile and home shares (\\server\Users\jane, \\?\UNC\server\home\jane);
# - MSYS and WSL spellings (/c/Users/jane, /mnt/c/Users/jane);
# - POSIX homes under /home and /Users, the root account's home, and the
#   /var/home, /export/home, /usr/home, ... roots other systems use;
# - the ~jane/ shell shorthand for another user's home.
# Placeholder names such as <name>, $USER or %USERNAME% are deliberately not matched.
#
# Every branch runs in linear time. Each repeated separator ([\\/]+, \\+) is
# followed by something that cannot be a separator, so giving characters back
# fails at once, and the UNC branch starts only where a backslash run starts
# (`(?<!\\)`): starting at every backslash of a long run re-scanned the run from
# each position, which was quadratic.
HOME_PATH_RE = re.compile(
    r"(?:"
    + _DRIVE_LEAD
    + r"[A-Za-z]:[\\/]+"
    + _WINDOWS_PROFILE_DIR
    + r"[\\/]+"
    + _PROFILE_NAME
    + r"|(?<!\\)\\{2,}(?:\?\\+(?i:unc)\\+)?[^\\/\s\"'<>|?*]+\\+"
    + _UNC_PROFILE_DIR
    + r"\\+"
    + _PROFILE_NAME
    + r"|"
    + _POSIX_LEAD
    + r"(?:/mnt)?/[A-Za-z]/"
    + _WINDOWS_PROFILE_DIR
    + r"/"
    + _PROFILE_NAME
    + r"|"
    + _POSIX_LEAD
    + r"(?:/System/Volumes/Data|/(?:var|export|data|usr|srv|nfs|net))?/(?:Users|home)/"
    + _NAME
    + r"|"
    + _POSIX_LEAD
    + r"/root(?![\w.-])"
    + r"|(?<![\w~)\]}])~[A-Za-z_][\w.-]+(?=[\\/](?:[A-Za-z._]|\s|$))"
    + r")"
    + _REST
)

# Tracker references. Order matters: URLs first, bare "#123" last.
# Linear time: a URL's host and path never run on past the next "://", so a
# line of many URLs is not re-scanned from each one, and an owner/repo prefix
# starts only where its run starts, not after every "." or "-" inside it. A bare
# "#123" is still not taken right after a word, "&" ("&#123;"), or "#".
#
# An owner/repo reference may also start right after "#12." or "#12-", with any
# number of digits: that "#12" ended a reference of its own and took the start
# of the run ("org/a#1234567890-org/b#2"). Python's lookbehind has a fixed width,
# so the last pattern matches the "#12-" instead and captures the reference that
# follows it, in a lookahead, as the REF_GROUP group: the part that is replaced.
# Matching only "#12-" leaves the next "#" free for the next reference in a
# chain. Each attempt starts at a "#" and reads one run of reference characters,
# which ends before the next "#", so the pattern stays linear.
REF_GROUP = "ref"
REF_RES = (
    re.compile(
        r"(?:https?://(?:(?!://)[^\s/])+/(?:(?:(?!://)\S)*?/)?)?"
        r"\b(?:pull|pulls|issues|merge_requests|discussions)/\d+\b(?:#[\w-]+)?"
    ),
    re.compile(r"\b(?:PR|MR|pull request|merge request|issue|bug)\s*#\d+\b", re.IGNORECASE),
    re.compile(r"\bGH-\d+\b", re.IGNORECASE),
    re.compile(r"(?:(?<![\w.-])[\w.-]+/[\w.-]+|(?<![\w&#]))#\d+\b"),
    re.compile(r"#\d+[.-](?=(?P<" + REF_GROUP + r">[\w.-]+/[\w.-]+#\d+\b))"),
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
    lead = _DRIVE_LEAD if re.match(r"[A-Za-z]:", segments[0]) else _POSIX_LEAD
    return re.compile(lead + prefix + body + r"(?![\w-])" + _REST, re.IGNORECASE)


@dataclass(frozen=True)
class Rule:
    """One leak-scanner rule. `rule_id` is safe to print; it never holds raw input.

    `group` names the part of a match that is reported (and, for the redactor's
    built-in stages, replaced); 0 means the whole match.
    """

    category: str
    rule_id: str
    regex: re.Pattern[str]
    validator: Callable[[re.Match[str]], bool] | None = None
    group: int | str = 0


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


# Key names a secret assignment carries somewhere in its name ("GITHUB_TOKEN",
# "dbPassword"). The assignment rules match the whole name from where it starts and
# look ahead for the key word inside it. Starting at every key word instead re-read
# the rest of the name from each one, which was quadratic on "tokentoken...".
_KEY_WORD = r"(?:api[_-]?key|secret|token|passwd|password|access[_-]?key)"
_ENV_KEY_WORD = r"(?:API_?KEY|SECRET|TOKEN|PASSWORD|ACCESS_?KEY)"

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
            r"(?i)(?<![A-Za-z0-9_-])(?=[A-Za-z0-9_-]*?" + _KEY_WORD + r")[A-Za-z0-9_-]+"
            r"[\"']?\s*[:=]\s*[\"']([A-Za-z0-9_\-/+=.]{16,})[\"']"
        ),
        _group_one_random,
    ),
    Rule(
        "secret",
        "secret.env-assignment",
        re.compile(
            r"^[+\- ]?\s*(?:export\s+)?"
            r"(?=[A-Z0-9_]*?" + _ENV_KEY_WORD + r")[A-Z0-9_]+"
            r"=([^\s\"']{16,})\s*$"
        ),
        _group_one_random,
    ),
)


def default_leak_rules(home: Path | str | None = None) -> list[Rule]:
    """Built-in rules: emails, user home paths, and common secret shapes."""
    rules = [
        Rule("email", "email.address", EMAIL_RE, group=EMAIL_GROUP),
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
