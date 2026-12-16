"""Parse a judge's free-text review into structured fields.

The parser reports what the judge wrote. A missing or ambiguous field becomes
`None` plus a warning; nothing is guessed or filled in.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

from cleanroom.patterns import fold_simple

VERDICTS = ("MERGE-QUALITY", "REQUEST-CHANGES", "CLOSE-IT")
SEVERITIES = ("blocker", "should", "nit")

OUTPUT_FORMAT = """\
VERDICT: MERGE-QUALITY | REQUEST-CHANGES | CLOSE-IT
SCORE: N/10

SUMMARY:
One or two sentences stating the overall judgment.

FINDINGS:
- [blocker] path/to/file:LINE - What is wrong and why it matters. Fix: the concrete change.
- [should] path/to/file:LINE - What should change before merge. Fix: the concrete change.
- [nit] path/to/file:LINE - Minor polish. Fix: the concrete change.

STRENGTHS:
- What the work does well, with evidence.
"""

_DASHES = "\N{EN DASH}\u2014-"  # hyphen last so it is literal inside a character class
_HEADER_RE = re.compile(
    r"^(?P<key>VERDICT|SCORE|SUMMARY|FINDINGS|STRENGTHS)\b\s*"
    r"(?:(?P<sep>[:=" + _DASHES + r"])\s*(?P<rest>.*)|)$",
    re.IGNORECASE,
)
# Markdown header decoration at the start of a raw line: "## ", "**", "__", "> ".
_DECORATED_RE = re.compile(r"^(?:>\s*)*(?:#+\s*|\*\*|__)")
# Prefix of the warning added for each tagged finding recovered from outside the
# FINDINGS section. The gate fails a judge whose review carries one.
RECOVERED_OUTSIDE_WARNING = "tagged finding outside the FINDINGS section was recovered"
# Prefix of the warning added when a review has no FINDINGS section at all. The
# gate fails a judge whose review carries it, whatever was recovered.
MISSING_FINDINGS_WARNING = "no FINDINGS section found"
_VERDICT_TOKEN_RE = re.compile(
    r"MERGE[\s_-]*QUALITY|REQUEST[\s_-]*CHANGES|CLOSE[\s_-]*IT", re.IGNORECASE
)
_SCORE_RE = re.compile(r"^\W*(\d+(?:\.\d+)?)(?:\s*(?:/|out of)\s*(\d+(?:\.\d+)?))?", re.IGNORECASE)
_BULLET_RE = re.compile(r"^\s*(?:[-*+" + "\N{BULLET}" + r"]|\d+[.)])\s+")
_SEVERITY_WORD = r"blocker|blocking|should(?:[- ]fix)?|nit(?:pick)?"
# Brackets may be backslash-escaped ("\[blocker\]"), as judges writing Markdown do.
_SEVERITY_RE = re.compile(
    r"^(?:\\?\[\s*(?P<a>" + _SEVERITY_WORD + r")\s*\\?\]"
    r"|\\?\(\s*(?P<b>" + _SEVERITY_WORD + r")\s*\\?\)"
    r"|(?P<c>" + _SEVERITY_WORD + r")\s*[:" + _DASHES + r"])\s*[:" + _DASHES + r"]?\s*",
    re.IGNORECASE,
)
# A bracketed or parenthesized tag anywhere near the start: "app.py:4 [blocker] ...".
_TAG_ANYWHERE_RE = re.compile(
    r"\s*(?:\\?\[\s*(?P<a>" + _SEVERITY_WORD + r")\s*\\?\]"
    r"|\\?\(\s*(?P<b>" + _SEVERITY_WORD + r")\s*\\?\))"
    r"\s*[:" + _DASHES + r"]?\s*",
    re.IGNORECASE,
)
# A bare severity word that leads the finding with no punctuation: "Blocker app.py:5 ...".
# Like the location patterns below, it has no "^": `.match` anchors it, at any position.
_BARE_LEADING_RE = re.compile(r"(?P<w>blocker|should[- ]fix|nit(?:pick)?)\s+", re.IGNORECASE)
# A bracketed or parenthesized tag anywhere in a line ("[blocker]", "( should fix )",
# "\[nit\]").
_TAG_IN_LINE_RE = re.compile(r"\\?[\[(]\s*(?P<w>" + _SEVERITY_WORD + r")\s*\\?[\])]", re.IGNORECASE)
# A severity word used as a label: "Blocker:", "Blocker - ...", "Blockers: ...",
# "Nit\N{EM DASH}...". A hyphen only counts with a space after it, so "Should-fix
# items" and "blocker-free" are prose. The separator takes the spaces after it.
_LABEL_WORD = r"blockers?|blocking|should(?:[- ]fix)?|nit(?:pick)?"
_LABEL_SEP = r"\s*(?::|[\N{EN DASH}\N{EM DASH}]|-(?=\s))\s*"
_LABEL_AT_RE = re.compile(r"(?P<w>" + _LABEL_WORD + r")" + _LABEL_SEP, re.IGNORECASE)
_LABEL_ANYWHERE_RE = re.compile(
    r"(?<![\w-])(?P<w>" + _LABEL_WORD + r")" + _LABEL_SEP, re.IGNORECASE
)
# "no " right before a mid-sentence label: "No blocker - ship it" is prose. Matched
# on the three characters before the label only, so it costs nothing per label.
_NO_BEFORE_RE = re.compile(r"(?<![\w-])no\s$", re.IGNORECASE)
# What a label may say when there is nothing under it: "Blockers: none."
_LABEL_NONE_RE = re.compile(
    r"\(?[ \t]*(?:none|no findings|n/a)(?:[ \t]+(?:found|identified|noted))?[ \t]*\)?[ \t]*"
    r"(?:[.;!?](?=\s|$)|\n|$)",
    re.IGNORECASE,
)
# Where a clause starts: the start of the text or of a line, or right after ":",
# ";", ".", "!" or "?" (so after "SUMMARY:", "Review notes:", or a sentence), past
# spaces, quote marks, and bullet or blockquote marks.
_CLAUSE_START_RE = re.compile(
    r"(?:^|(?<=[:;.!?\n]))[\s\"'>(\[+\N{BULLET}\N{LEFT DOUBLE QUOTATION MARK}"
    r"\N{LEFT SINGLE QUOTATION MARK}-]*"
)
# Markdown a judge may wrap a marker in, removed before looking for one: a
# backslash escape ("\[blocker\]", "Blocker\:"), emphasis ("*Blocker*:",
# "_nit_:"), and code ticks. An underscore inside a word ("my_file") stays. Each
# underscore branch starts only where a run of underscores starts, so a long run
# is not re-scanned from every position.
_MD_ESCAPE_RE = re.compile(r"\\([!-/:-@\[-`{-~])")
_EMPHASIS_RE = re.compile(r"[*`]+|(?<!\w)_+|(?<!_)_+(?!\w)")
_BLOCKER_WORD_RE = re.compile(r"\bblockers?\b", re.IGNORECASE)
_TAG_WINDOW = 80
_PATH_CHARS = r"A-Za-z0-9_./\\@+~\[\]-"
_LOCATION_RE = re.compile(
    r"(?P<file>[" + _PATH_CHARS + r"]+):(?P<line>\d+)(?:[" + _DASHES + r"](?P<end>\d+))?(?::\d+)?"
)
# A file name with no line: a run of path characters that holds ".", "/" or "\\"
# and ends in a letter, digit, "_" or "]". The run is always matched whole (what
# may follow it is not a path character), so checking for the separator with a
# lookahead first is the same test without the quadratic backtracking of
# "[...]*[./\\][...]*" on a long run of dots. Both location patterns are used
# with `.match`, which anchors them at the position it is given.
_FILE_ONLY_RE = re.compile(
    r"(?=[" + _PATH_CHARS + r"]*[./\\])(?P<file>[" + _PATH_CHARS + r"]*[A-Za-z0-9_\]])"
    r"(?=\s+[" + _DASHES + r"]\s|:\s|\s*$)"
)
_SEPARATOR_RE = re.compile(r"^\s*[:" + _DASHES + r"]+\s*")
# No leading "\s*": the claim is stripped anyway, and one made the search
# quadratic on a long run of spaces.
_FIX_RE = re.compile(r"\bfix\s*:\s*", re.IGNORECASE)
_NONE_RE = re.compile(
    r"^\(?\s*(?:none|no findings|n/a)(?:\s+(?:found|identified|noted))?\s*[.!]?\s*\)?$",
    re.IGNORECASE,
)


def _strip_markup(line: str) -> str:
    """Remove Markdown decoration that judges like to wrap labels in."""
    line = re.sub(r"^[\s>#]+", "", line)
    return line.replace("**", "").replace("__", "").replace("`", "").strip()


def _normalize_verdict(token: str) -> str:
    return re.sub(r"[\s_-]+", "-", token.strip().upper())


def _normalize_severity(word: str) -> str:
    word = word.lower()
    if word.startswith("block"):
        return "blocker"
    return "should" if word.startswith("should") else "nit"


def _number(value: float) -> int | float:
    return int(value) if float(value).is_integer() else value


def _bullet_items(lines: list[str]) -> list[str]:
    """Group lines into bullet items, folding wrapped lines and nested bullets in."""
    items: list[list[str]] = []
    base_indent: int | None = None
    for raw in lines:
        if not raw.strip():
            continue
        bullet = _BULLET_RE.match(raw)
        cleaned = _strip_markup(raw[bullet.end() :] if bullet else raw)
        indent = len(raw) - len(raw.lstrip())
        if bullet and base_indent is None:
            base_indent = indent
        top_level = bullet is not None and indent <= (base_indent or 0)
        # A nested bullet with a severity tag, or any line that leads with a
        # severity marker ("  Blocker: auth.py:5 ..."), is a finding of its own,
        # never the continuation of the one above it.
        starts_finding = _find_severity(cleaned)[0] if bullet else _leads_with_marker(cleaned)
        if top_level or not items or starts_finding:
            items.append([cleaned])
        else:
            items[-1].append(cleaned)
    # Joined once at the end: re-joining on every wrapped line was quadratic.
    return [item for item in (" ".join(parts) for parts in items) if item]


def _detection_text(text: str) -> str:
    """Text folded and stripped of Markdown, for finding severity markers only.

    Folding (see `fold_simple`) means fullwidth brackets, lookalike letters, or an
    invisible character inside a marker cannot hide it; removing escapes and
    emphasis means "\\[blocker\\]" or "*Blocker*:" cannot either.
    """
    return _EMPHASIS_RE.sub("", _MD_ESCAPE_RE.sub(r"\1", fold_simple(text)))


def _names_a_file(text: str, pos: int) -> bool:
    return bool(_LOCATION_RE.match(text, pos) or _FILE_ONLY_RE.match(text, pos))


def _marker_at(text: str, pos: int) -> str | None:
    """The severity of a marker that starts at `pos`: a tag, a label, or a bare word."""
    tag = _TAG_IN_LINE_RE.match(text, pos)
    if tag:
        return _normalize_severity(tag.group("w"))
    label = _LABEL_AT_RE.match(text, pos)
    if label:
        if _LABEL_NONE_RE.match(text, label.end()):
            return None
        return _normalize_severity(label.group("w"))
    bare = _BARE_LEADING_RE.match(text, pos)
    if bare and _names_a_file(text, bare.end()):
        return _normalize_severity(bare.group("w"))
    return None


def _markers(text: str) -> Iterator[tuple[int, str]]:
    """Every severity marker in `text`, as (start, severity), in no particular order.

    A marker is a bracketed or parenthesized tag anywhere; a label ("Blocker:",
    "Blocker - ") or a bare word before a file ("Blocker auth.py:5") where a
    clause starts; and, anywhere in the text, a "Blocker:" label or any label
    followed by a file. A label that says there is nothing ("Blockers: none.") is
    not a marker. Every pass is linear: each match attempt is anchored or bounded
    by the next separator, so no part of the text is re-scanned from each position.
    """
    for tag in _TAG_IN_LINE_RE.finditer(text):
        yield tag.start(), _normalize_severity(tag.group("w"))
    for lead in _CLAUSE_START_RE.finditer(text):
        severity = _marker_at(text, lead.end())
        if severity:
            yield lead.end(), severity
    for label in _LABEL_ANYWHERE_RE.finditer(text):
        if _LABEL_NONE_RE.match(text, label.end()):
            continue  # "Should-fix: n/a" says there is nothing; "n/a" is not a file
        word = label.group("w").lower()
        if _names_a_file(text, label.end()) or (
            word == "blocker"
            and not _NO_BEFORE_RE.match(text, max(0, label.start() - 3), label.start())
        ):
            yield label.start(), _normalize_severity(word)


def _most_severe(found: set[str]) -> str | None:
    return next((severity for severity in SEVERITIES if severity in found), None)


def _marker_severity(text: str) -> str | None:
    """The most severe marker anywhere in `text`, however it is spelled."""
    return _most_severe({severity for _, severity in _markers(_detection_text(text))})


def _leads_with_marker(text: str) -> bool:
    """Whether `text` opens with a severity marker, past any quote or bullet marks."""
    text = _detection_text(text)
    lead = _CLAUSE_START_RE.match(text)
    return lead is not None and _marker_at(text, lead.end()) is not None


def _find_severity(text: str) -> tuple[str | None, str]:
    """Find the severity tag wherever the judge put it. Returns (severity, remaining text).

    Judges do not reliably lead with the tag. "app.py:4 [blocker] ..." and
    "Blocker app.py:5 ..." are blockers and must not slip through as untagged.
    """
    match = _SEVERITY_RE.match(text)
    if match:
        word = match.group("a") or match.group("b") or match.group("c")
        return _normalize_severity(word), text[match.end() :]
    tag = _TAG_ANYWHERE_RE.search(text, 0, _TAG_WINDOW)
    if tag:
        rest = (text[: tag.start()] + " " + text[tag.end() :]).strip()
        return _normalize_severity(tag.group("a") or tag.group("b")), rest
    bare = _BARE_LEADING_RE.match(text)
    if bare:
        rest = text[bare.end() :]
        if _LOCATION_RE.match(rest) or _FILE_ONLY_RE.match(rest):
            return _normalize_severity(bare.group("w")), rest
    return None, text


def parse_finding(item: str) -> tuple[dict | None, str | None]:
    """Parse one findings bullet. Returns (finding, warning)."""
    text = _strip_markup(item)
    if _NONE_RE.match(text):
        return None, None
    warning = None
    marked = _marker_severity(text)
    severity, text = _find_severity(text)
    if severity is None:
        if _BLOCKER_WORD_RE.search(text):
            # Fail closed: an untagged finding that calls itself a blocker is one.
            severity = "blocker"
            warning = "untagged finding mentions a blocker; counted as a blocker"
        elif marked:
            # A marker past the start: a tag beyond the window, or "... Nit: ...".
            severity = marked
        else:
            warning = "finding without a recognizable severity tag"
    elif _most_severe({marked or "nit", severity}) != severity:
        # A second, more severe marker in the same finding ("[nit] a.py:1 - Style.
        # [blocker] auth.py:5 - ...") must not be hidden behind the first.
        severity = marked
        warning = "finding carries more than one severity tag; counted as the most severe"

    file = line = end_line = None
    location = _LOCATION_RE.match(text)
    if location:
        file = location.group("file")
        line = int(location.group("line"))
        end_line = int(location.group("end")) if location.group("end") else None
        text = text[location.end() :]
    else:
        file_only = _FILE_ONLY_RE.match(text)
        if file_only:
            file = file_only.group("file")
            text = text[file_only.end() :]
    text = _SEPARATOR_RE.sub("", text, count=1)

    parts = _FIX_RE.split(text, maxsplit=1)
    claim = parts[0].strip()
    fix = parts[1].strip() if len(parts) > 1 and parts[1].strip() else None
    if not claim and not fix and severity is None and file is None:
        return None, "finding with no claim text was skipped"
    finding = {
        "severity": severity,
        "file": file,
        "line": line,
        "end_line": end_line,
        "claim": claim,
        "fix": fix,
    }
    return finding, warning


def _is_section_boundary(raw: str, header: re.Match[str]) -> bool:
    """Inside a section, only an unmistakable header line counts as one.

    Judges wrap sentences and quote code. An indented line, a lowercase word, or
    `score - ...` / `verdict = eval(x)` inside FINDINGS is part of a finding, not
    a new header; treating it as one used to drop every finding after it.
    """
    if raw[:1].isspace() or header.group("sep") not in (None, ":"):
        return False
    return header.group("key")[0].isupper() or bool(_DECORATED_RE.match(raw))


def _outside_items(lines: list[str]) -> list[str]:
    """Every line of text outside FINDINGS as an item, bullet or not.

    An indented line that follows an item, and is not a bullet itself, continues it,
    unless it leads with a severity marker ("  Blocker: auth.py:5 ..."). The lines
    of an item are joined with newlines, so each one still starts a clause and
    "Blocker: none" on two lines never reads as "none Blocker: none".
    """
    items: list[list[str]] = []
    open_item = False
    for raw in lines:
        if not raw.strip():
            open_item = False
            continue
        bullet = _BULLET_RE.match(raw)
        text = _strip_markup(raw[bullet.end() :] if bullet else raw)
        if open_item and not bullet and raw[:1].isspace() and not _leads_with_marker(text):
            items[-1].append(text)
        else:
            items.append([text])
            open_item = True
    return [item for item in ("\n".join(parts).strip() for parts in items) if item]


def _recovered_finding(item: str, severity: str) -> dict:
    """A tagged finding from outside FINDINGS, at the most severe tag it carries.

    The line is also read from the first marker of that severity on, so prose
    before it ("Fine, but [blocker] app.py:5 - ...", "Review notes: Blocker -
    app.py:5 ...") does not hide the location; whichever reading finds a location
    wins, which keeps "app.py:4 [blocker] ..." working too.
    """
    start = min((at for at, found in _markers(item) if found == severity), default=0)
    item = item.replace("\n", " ")  # same length, so `start` still points at the marker
    readings = [parse_finding(text)[0] for text in ([item, item[start:]] if start else [item])]
    parsed = [finding for finding in readings if finding is not None]
    finding = next((finding for finding in parsed if finding["file"]), None)
    finding = finding or (parsed[0] if parsed else None)
    if finding is None:
        # A tag with no claim beside it ("SUMMARY: [blocker]") is still a finding.
        finding = {"file": None, "line": None, "end_line": None, "claim": item, "fix": None}
    return {**finding, "severity": severity}


def parse_review(text: str) -> dict:
    """Parse a judge response into verdict, score, summary, findings, and strengths.

    Fails closed on structure: a header-looking line inside a section only ends
    it when it is an unmistakable header, VERDICT and SCORE lines never end a
    section, and tagged findings found anywhere outside FINDINGS (any line, bullet
    or not, and the text after a VERDICT, SCORE, SUMMARY, or STRENGTHS header) are
    kept, with a warning that fails the gate, rather than dropped. A review with no
    FINDINGS section at all gets a warning that fails the gate too.
    """
    warnings: list[str] = []
    sections: dict[str, list[str]] = {"summary": [], "findings": [], "strengths": []}
    seen_sections: set[str] = set()
    verdict_lines: list[str] = []
    score_lines: list[str] = []
    current: str | None = None
    # Text outside FINDINGS, in runs that every header and FINDINGS line ends. The
    # text after a header other than FINDINGS opens the run that follows it.
    outside: list[list[str]] = [[]]

    for raw in text.splitlines():
        header = _HEADER_RE.match(_strip_markup(raw))
        if header and (current is None or _is_section_boundary(raw, header)):
            key = header.group("key").lower()
            rest = (header.group("rest") or "").strip()
            outside.append([rest] if rest and key != "findings" else [])
            if key == "verdict":
                verdict_lines.append(rest)
            elif key == "score":
                score_lines.append(rest)
            else:
                current = key
                seen_sections.add(key)
                if rest:
                    sections[key].append(rest)
            continue
        if current:
            sections[current].append(raw)
        if current == "findings":
            if outside[-1]:
                outside.append([])
        else:
            outside[-1].append(raw)

    # Verdict. A line listing several options is the echoed template, not an answer.
    candidates: set[str] = set()
    for line in verdict_lines:
        tokens = {_normalize_verdict(token) for token in _VERDICT_TOKEN_RE.findall(line)}
        if len(tokens) == 1:
            candidates |= tokens
    verdict = None
    if len(candidates) == 1:
        verdict = candidates.pop()
    elif len(candidates) > 1:
        warnings.append("conflicting VERDICT lines; verdict left unset")
    elif verdict_lines:
        warnings.append("VERDICT line present but not one of " + ", ".join(VERDICTS))
    else:
        warnings.append("no VERDICT line found")

    # Score. Only an explicit number from 1 to 10 counts.
    scores: set[float] = set()
    score_problem = None
    for line in score_lines:
        match = _SCORE_RE.match(line)
        if not match:
            continue
        value = float(match.group(1))
        scale = float(match.group(2)) if match.group(2) else 10.0
        if scale != 10.0:
            score_problem = "SCORE is not on a 10-point scale; score left unset"
        elif not 1.0 <= value <= 10.0:
            score_problem = "SCORE is outside 1-10; score left unset"
        else:
            scores.add(value)
    score = None
    if len(scores) == 1 and score_problem is None:
        score = _number(scores.pop())
    elif len(scores) > 1:
        warnings.append("conflicting SCORE lines; score left unset")
    elif score_problem:
        warnings.append(score_problem)
    else:
        warnings.append("no SCORE line found; score left unset")

    # Findings.
    findings: list[dict] = []
    for item in _bullet_items(sections["findings"]):
        finding, warning = parse_finding(item)
        if finding is not None:
            findings.append(finding)
        if warning:
            warnings.append(warning)

    # A tagged line anywhere outside FINDINGS is a finding too, whatever the line:
    # a bullet, prose, or the text after a header ("SUMMARY: [blocker] ...").
    recovered = [
        _recovered_finding(item, severity)
        for run in outside
        for item in _outside_items(run)
        if (severity := _marker_severity(item))
    ]
    findings += recovered
    if "findings" in seen_sections:
        # The section structure did not hold, so each one is flagged to fail the gate.
        warnings += [
            f"{RECOVERED_OUTSIDE_WARNING} ([{finding['severity']}])" for finding in recovered
        ]
    else:
        # Without the section the review is malformed; this warning fails the gate.
        count = len(recovered)
        warnings.append(
            f"{MISSING_FINDINGS_WARNING}; recovered {count} tagged finding(s) from the text"
        )

    strengths = [item for item in _bullet_items(sections["strengths"]) if not _NONE_RE.match(item)]
    summary_lines = [_strip_markup(line) for line in sections["summary"]]
    summary = " ".join(line for line in summary_lines if line) or None

    return {
        "verdict": verdict,
        "score": score,
        "summary": summary,
        "findings": findings,
        "strengths": strengths,
        "parse_warnings": warnings,
    }


def format_review(
    verdict: str | None,
    score: float | None,
    summary: str | None = None,
    findings: list[dict] | None = None,
    strengths: list[str] | None = None,
) -> str:
    """Render fields in the canonical output format (used by the mock judge)."""
    lines: list[str] = []
    if verdict is not None:
        lines.append(f"VERDICT: {verdict}")
    if score is not None:
        lines.append(f"SCORE: {_number(float(score))}/10")
    lines += ["", "SUMMARY:", summary or "No summary given.", "", "FINDINGS:"]
    for finding in findings or []:
        location = finding.get("file") or ""
        if location and finding.get("line") is not None:
            location += f":{finding['line']}"
        entry = f"- [{finding.get('severity', 'should')}] "
        entry += f"{location} - " if location else ""
        entry += str(finding.get("claim", "")).strip()
        if finding.get("fix"):
            entry += f" Fix: {finding['fix']}"
        lines.append(entry)
    if not findings:
        lines.append("- none")
    lines += ["", "STRENGTHS:"]
    lines += [f"- {strength}" for strength in strengths or []] or ["- none"]
    return "\n".join(lines) + "\n"
