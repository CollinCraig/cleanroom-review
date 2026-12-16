"""Parse a judge's free-text review into structured fields.

The parser reports what the judge wrote. A missing or ambiguous field becomes
`None` plus a warning; nothing is guessed or filled in.
"""

from __future__ import annotations

import re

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
_VERDICT_TOKEN_RE = re.compile(
    r"MERGE[\s_-]*QUALITY|REQUEST[\s_-]*CHANGES|CLOSE[\s_-]*IT", re.IGNORECASE
)
_SCORE_RE = re.compile(r"^\W*(\d+(?:\.\d+)?)(?:\s*(?:/|out of)\s*(\d+(?:\.\d+)?))?", re.IGNORECASE)
_BULLET_RE = re.compile(r"^\s*(?:[-*+" + "\N{BULLET}" + r"]|\d+[.)])\s+")
_SEVERITY_WORD = r"blocker|blocking|should(?:[- ]fix)?|nit(?:pick)?"
_SEVERITY_RE = re.compile(
    r"^(?:\[\s*(?P<a>" + _SEVERITY_WORD + r")\s*\]|\(\s*(?P<b>" + _SEVERITY_WORD + r")\s*\)"
    r"|(?P<c>" + _SEVERITY_WORD + r")\s*[:" + _DASHES + r"])\s*[:" + _DASHES + r"]?\s*",
    re.IGNORECASE,
)
# A bracketed or parenthesized tag anywhere near the start: "app.py:4 [blocker] ...".
_TAG_ANYWHERE_RE = re.compile(
    r"\s*(?:\[\s*(?P<a>" + _SEVERITY_WORD + r")\s*\]|\(\s*(?P<b>" + _SEVERITY_WORD + r")\s*\))"
    r"\s*[:" + _DASHES + r"]?\s*",
    re.IGNORECASE,
)
# A bare severity word that leads the finding with no punctuation: "Blocker app.py:5 ...".
_BARE_LEADING_RE = re.compile(r"^(?P<w>blocker|should[- ]fix|nit(?:pick)?)\s+", re.IGNORECASE)
_BLOCKER_WORD_RE = re.compile(r"\bblockers?\b", re.IGNORECASE)
_TAG_WINDOW = 80
_PATH_CHARS = r"A-Za-z0-9_./\\@+~\[\]-"
_LOCATION_RE = re.compile(
    r"^(?P<file>[" + _PATH_CHARS + r"]+):(?P<line>\d+)(?:[" + _DASHES + r"](?P<end>\d+))?(?::\d+)?"
)
_FILE_ONLY_RE = re.compile(
    r"^(?P<file>[" + _PATH_CHARS + r"]*[./\\][" + _PATH_CHARS + r"]*[A-Za-z0-9_\]])"
    r"(?=\s+[" + _DASHES + r"]\s|:\s|\s*$)"
)
_SEPARATOR_RE = re.compile(r"^\s*[:" + _DASHES + r"]+\s*")
_FIX_RE = re.compile(r"\s*\bfix\s*:\s*", re.IGNORECASE)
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
    items: list[str] = []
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
        if top_level or not items or (bullet and _find_severity(cleaned)[0]):
            items.append(cleaned)
        else:
            items[-1] = f"{items[-1]} {cleaned}"
    return [item for item in items if item]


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
    severity, text = _find_severity(text)
    if severity is None:
        if _BLOCKER_WORD_RE.search(text):
            # Fail closed: an untagged finding that calls itself a blocker is one.
            severity = "blocker"
            warning = "untagged finding mentions a blocker; counted as a blocker"
        else:
            warning = "finding without a recognizable severity tag"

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
    if not claim and not fix:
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
    """Bullets (with their indented continuation lines) from text outside FINDINGS."""
    items: list[str] = []
    open_item = False
    for raw in lines:
        if not raw.strip():
            open_item = False
            continue
        bullet = _BULLET_RE.match(raw)
        if bullet:
            items.append(_strip_markup(raw[bullet.end() :]))
            open_item = True
        elif open_item and raw[:1].isspace():
            items[-1] = f"{items[-1]} {_strip_markup(raw)}"
        else:
            open_item = False
    return [item for item in items if item]


def parse_review(text: str) -> dict:
    """Parse a judge response into verdict, score, summary, findings, and strengths.

    Fails closed on structure: a header-looking line inside a section only ends
    it when it is an unmistakable header, VERDICT and SCORE lines never end a
    section, and tagged findings found anywhere outside FINDINGS are kept (with a
    warning that fails the gate) rather than dropped.
    """
    warnings: list[str] = []
    sections: dict[str, list[str]] = {"summary": [], "findings": [], "strengths": []}
    seen_sections: set[str] = set()
    verdict_lines: list[str] = []
    score_lines: list[str] = []
    current: str | None = None
    lines = text.splitlines()
    # Where each line went: a section name, "header", or None (outside every section).
    placement: list[str | None] = []

    for raw in lines:
        header = _HEADER_RE.match(_strip_markup(raw))
        if header and (current is None or _is_section_boundary(raw, header)):
            key = header.group("key").lower()
            rest = (header.group("rest") or "").strip()
            placement.append("header")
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
        placement.append(current)
        if current:
            sections[current].append(raw)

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
    if "findings" in seen_sections:
        items = _bullet_items(sections["findings"])
    else:
        # No section header: recover only bullets that carry an explicit [severity] tag.
        items = [
            item
            for item in _bullet_items(text.splitlines())
            if _TAG_ANYWHERE_RE.search(item, 0, _TAG_WINDOW)
        ]
        warnings.append(
            f"no FINDINGS section found; recovered {len(items)} tagged finding(s) from the text"
        )
    for item in items:
        finding, warning = parse_finding(item)
        if finding is not None:
            findings.append(finding)
        if warning:
            warnings.append(warning)

    if "findings" in seen_sections:
        # Tagged bullets anywhere else in the reply are findings too. Finding one
        # means the section structure did not hold, so it is kept and flagged.
        runs: list[list[str]] = [[]]
        for raw, where in zip(lines, placement, strict=True):
            if where in ("findings", "header"):
                runs.append([])
            else:
                runs[-1].append(raw)
        for run in runs:
            for item in _outside_items(run):
                if not _TAG_ANYWHERE_RE.search(item, 0, _TAG_WINDOW):
                    continue
                finding, _warning = parse_finding(item)
                if finding is None:
                    continue
                findings.append(finding)
                warnings.append(f"{RECOVERED_OUTSIDE_WARNING} ([{finding['severity']}])")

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
