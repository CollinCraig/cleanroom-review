"""Identity signals: every spelling of a person, org, or machine that must not reach a judge.

Two things are built from the same list of signals, by different mechanisms:

- the redactor compiles them into regexes and replaces what it is allowed to;
- `IdentityScanner` searches the finished pack for the raw signals with plain
  string matching. It shares no regex with the redactor, so it cannot simply
  confirm that the redactor did what the redactor does.

Trust decides where a signal may be *replaced*. Names taken from commit
metadata (author, committer, trailers) are chosen by whoever wrote the change
under review, so they are never replaced inside code: a commit author called
`eval` must not be able to blank out a call the judges need to see. Such names
are replaced in prose (commit messages, title, description) only. If one still
appears in code, the scanner reports it and the pack fails closed.
"""

from __future__ import annotations

import builtins
import contextlib
import getpass
import keyword
import re
import socket
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from cleanroom.patterns import PLACEHOLDER_RE, fold_simple, fold_text

# Tokens that identify nobody: role mailboxes, service accounts, and placeholder names.
_GENERIC_WORDS = (
    "abuse account accounts admin administrator anon anonymous author authors billing bot "
    "bots build builds ci code coding contact contributor contributors dependabot dev "
    "developer developers devs email engineering example git github github-actions gitlab "
    "hello hi home hostmaster hr info jobs list lists localhost mail maintainer "
    "maintainers me no-reply nobody none noreply office opensource origin oss owner "
    "personal postmaster private project projects public release releases root runner "
    "sales security support team test ubuntu unknown user users webmaster work "
)
GENERIC_TOKENS = frozenset(_GENERIC_WORDS.split())

_EXTRA_CODE_WORDS = (
    "api app args argv array async auto await bash bool boolean break buffer byte bytes "
    "call case catch char check child class close cmd code command config const context "
    "continue copy core count data date debug default define delete diff do done double "
    "echo else end enum env err error eval event exec exit export extends extern fail "
    "false fetch file final finally find float fn for foreach free func function get go "
    "goto handle hash head http https id if impl import include index init input install "
    "int interface io item json key kill let lib line link list load local lock log long "
    "loop main make malloc map match memcpy mod module name namespace new next nil node "
    "null number object open os out package param parent parse pass path pickle pipe pop "
    "popen print printf private proc process protected public push put query queue raise "
    "read ref regex require result return run rust safe select self send server set sh "
    "shell short signal size sizeof sleep socket sql start stat state static status stop "
    "str strcpy string struct sub subprocess sudo super switch sys system task tee temp "
    "then this thread throw time tmp token true try type typedef typeof uint undefined "
    "union unlock unsafe unset update url use util utils val value var vec void volatile "
    "wait when where while with write xargs yield "
)

CODE_WORDS = frozenset(
    {word.lower() for word in keyword.kwlist}
    | {word.lower() for word in getattr(keyword, "softkwlist", [])}
    | {name.lower() for name in dir(builtins) if not name.startswith("_")}
    | set(_EXTRA_CODE_WORDS.split())
)

_HARD_KEYWORDS = frozenset(word.lower() for word in keyword.kwlist)
_CODE_PUNCTUATION = set('()[]{}=;<>"`$\\/|&*+!?#%^~@:')
_DOTTED_IDENTIFIER_RE = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+")

BOUNDARY_WORD = "word"  # neighbors may not be letters, digits, or underscore
BOUNDARY_ALNUM = "alnum"  # neighbors may not be letters or digits
BOUNDARY_NONE = "none"  # plain substring

_MIN_TOKEN = 3
_MIN_HANDLE = 4
_SUBSTRING_FROM = 6  # derived handles this long are distinctive enough to match as substrings


def is_code_word(token: str) -> bool:
    """A single word that is ordinary code vocabulary and identifies nobody by itself."""
    return token.strip().lower() in CODE_WORDS


def is_code_shaped(text: str) -> bool:
    """True if `text` could plausibly be code rather than a name.

    Code-shaped values are never replaced inside code unless the operator named
    them explicitly: keywords and builtins, dotted or underscored identifiers,
    anything carrying code punctuation, and phrases that start with a keyword.
    """
    text = " ".join(text.split())
    if not text:
        return False
    if _CODE_PUNCTUATION.intersection(text):
        return True
    words = text.split()
    if len(words) == 1:
        return is_code_word(text) or "_" in text or bool(_DOTTED_IDENTIFIER_RE.fullmatch(text))
    return words[0].lower() in _HARD_KEYWORDS or all(is_code_word(word) for word in words)


@dataclass(frozen=True)
class Signal:
    """One spelling to keep away from judges.

    `in_code` says whether the redactor may replace it inside code lines.
    `scan` says whether the independent scanner looks for it afterwards.
    """

    kind: str
    text: str  # folded (see `cleanroom.patterns.fold_text`), single spaces
    boundary: str
    in_code: bool
    scan: bool = True

    @property
    def category(self) -> str:
        return "author" if self.kind in ("name", "name-part") else "identity"


def ambient_handles() -> list[tuple[str, str]]:
    """(kind, token) for the operator's own machine: login name, home folder, host name."""
    found: list[tuple[str, str]] = []
    with contextlib.suppress(OSError, KeyError, ImportError):
        found.append(("os-user", getpass.getuser()))
    with contextlib.suppress(RuntimeError, OSError):
        found.append(("os-user", Path.home().name))
    with contextlib.suppress(OSError):
        found.append(("hostname", socket.gethostname().split(".")[0]))
    return found


class IdentityBuilder:
    """Collects identity sources and derives the spellings people actually use."""

    def __init__(self, ignore: Iterable[str] = ()) -> None:
        self._ignore = {" ".join(fold_simple(token).split()) for token in ignore}
        self._signals: dict[tuple[str, str], Signal] = {}
        self.name_count = 0

    def _add(self, kind: str, text: str, boundary: str, in_code: bool, scan: bool = True) -> None:
        text = " ".join(fold_simple(text).split())
        if not text or text in self._ignore:
            return
        key = (text, boundary)
        existing = self._signals.get(key)
        if existing is not None:
            in_code = in_code or existing.in_code
            scan = scan or existing.scan
            kind = existing.kind
        self._signals[key] = Signal(kind, text, boundary, in_code, scan)

    def _add_handle_variant(self, text: str, in_code: bool, minimum: int = _MIN_HANDLE) -> None:
        if len(text) < minimum or text in GENERIC_TOKENS or is_code_word(text):
            return
        boundary = BOUNDARY_NONE if len(text) >= _SUBSTRING_FROM else BOUNDARY_ALNUM
        self._add("handle", text, boundary, in_code)

    def add_name(self, name: str, *, trusted: bool, explicit: bool = False) -> None:
        """A person's or organization's name.

        `trusted` names come from the operator (git config, `--author`).
        `explicit` names were typed on the command line and are replaced
        everywhere exactly as given, even if they look like code.

        Every spelling is folded first (case, accents, fullwidth forms, lookalike
        letters), and the scanner and redactor fold the text they search the
        same way, so "José", "JOSE", and "Ｊｏｓé" are one name.
        """
        name = " ".join(fold_simple(name).split())
        if len(name) < 2 or name in GENERIC_TOKENS or name in self._ignore:
            return
        in_code = explicit or (trusted and not is_code_shaped(name))
        words = name.split()
        self.name_count += 1
        if len(words) == 1:
            # A bare code word in commit metadata is redacted in prose but is not
            # treated as a leak in code: `eval` identifies nobody.
            scan = explicit or not is_code_word(name)
            self._add("name", name, BOUNDARY_ALNUM, in_code, scan)
            return
        self._add("name", name, BOUNDARY_WORD, in_code)

        # Derived spellings never inherit "explicit": only the name as typed does.
        derived_in_code = in_code and not is_code_shaped(name)
        cores = [re.sub(r"[^\w]|_", "", word) for word in words]
        cores = [core for core in cores if core]
        for core in cores:
            if len(core) >= _MIN_TOKEN and core not in GENERIC_TOKENS and not is_code_word(core):
                self._add("name-part", core, BOUNDARY_WORD, derived_in_code)
        if len(cores) < 2:
            return
        first, last = cores[0], cores[-1]
        for separator in ("", "-", ".", "_"):
            self._add_handle_variant(first + separator + last, derived_in_code)
            self._add_handle_variant(last + separator + first, derived_in_code)
            if len(cores) > 2:
                self._add_handle_variant(separator.join(cores), derived_in_code)
            self._add_handle_variant(first[0] + separator + last, derived_in_code)
            self._add_handle_variant(first + separator + last[0], derived_in_code, minimum=5)

    def add_email(self, email: str, *, trusted: bool) -> None:
        """The local part of an address is very often a handle."""
        local = fold_simple(email.strip().strip("<>")).partition("@")[0]
        head, plus, tail = local.partition("+")
        if plus:
            # A numeric prefix (hosted no-reply addresses) puts the handle after the
            # plus; otherwise the part after the plus is only a tag.
            local = tail if head.isdigit() else head
        self.add_handle(local, "email-local", trusted=trusted)

    def add_handle(self, token: str, kind: str, *, trusted: bool) -> None:
        """A login, repository owner, organization slug, or host name."""
        token = fold_simple(token.strip()).strip()
        if (
            len(token) < _MIN_TOKEN
            or token in GENERIC_TOKENS
            or token.isdigit()
            or is_code_word(token)
        ):
            return
        self._add(kind, token, BOUNDARY_ALNUM, trusted and not is_code_shaped(token))

    def signals(self) -> list[Signal]:
        # Longest first, so the most specific spelling is reported and replaced first.
        return sorted(self._signals.values(), key=lambda s: (-len(s.text), s.text, s.boundary))


def _collapse(line: str) -> tuple[str, list[int]]:
    """Fold `line` and squeeze whitespace runs, keeping a map back to columns.

    Folding (see `cleanroom.patterns.fold_text`) is what the signals went
    through, so NFD accents, fullwidth letters, special casing, lookalike letters,
    and zero-width characters do not hide a name.
    """
    if line.isascii():
        folded, starts = line.lower(), list(range(len(line)))
    else:
        folded, starts, _ends = fold_text(line)
    chars: list[str] = []
    columns: list[int] = []
    in_space = False
    for char, index in zip(folded, starts, strict=True):
        if char.isspace():
            if not in_space:
                chars.append(" ")
                columns.append(index)
            in_space = True
            continue
        in_space = False
        chars.append(char)
        columns.append(index)
    return "".join(chars), columns


def _is_boundary(char: str, boundary: str) -> bool:
    if boundary == BOUNDARY_NONE:
        return True
    if boundary == BOUNDARY_WORD:
        return not (char.isalnum() or char == "_")
    return not char.isalnum()


class IdentityScanner:
    """Finds raw identity signals in finished pack text. Never reports matched text."""

    def __init__(self, signals: Iterable[Signal]) -> None:
        self._signals: list[tuple[str, Signal]] = []
        counters: dict[str, int] = {}
        for signal in signals:
            if not signal.scan:
                continue
            counters[signal.kind] = counters.get(signal.kind, 0) + 1
            self._signals.append((f"identity.{signal.kind}-{counters[signal.kind]}", signal))

    def __len__(self) -> int:
        return len(self._signals)

    def scan_line(self, line: str) -> list[tuple[int, str]]:
        """Return (column, rule id) for the first hit of each signal on one line."""
        masked = PLACEHOLDER_RE.sub(lambda match: "\x00" * len(match.group(0)), line)
        haystack, columns = _collapse(masked)
        hits: list[tuple[int, str]] = []
        for rule_id, signal in self._signals:
            start = 0
            while True:
                index = haystack.find(signal.text, start)
                if index < 0:
                    break
                end = index + len(signal.text)
                before = haystack[index - 1] if index else " "
                after = haystack[end] if end < len(haystack) else " "
                if _is_boundary(before, signal.boundary) and _is_boundary(after, signal.boundary):
                    hits.append((columns[index] + 1, rule_id))
                    break
                start = index + 1
        return hits
