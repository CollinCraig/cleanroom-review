"""Evaluate a multi-judge report against the gate policy and render scorecards."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from cleanroom.errors import CleanroomError
from cleanroom.parser import MISSING_FINDINGS_WARNING, RECOVERED_OUTSIDE_WARNING

PASSING_VERDICT = "MERGE-QUALITY"
_SEVERITY_RANK = {"blocker": 0, "should": 1, None: 2, "nit": 3}
_SEVERITY_LABEL = {"blocker": "blocker", "should": "should", "nit": "nit", None: "untagged"}


@dataclass(frozen=True)
class Policy:
    fail_on_should: bool = False
    min_score: float | None = None
    require_clean_isolation: bool = True
    non_voting: frozenset[str] = frozenset()


@dataclass
class Evaluation:
    passed: bool
    reasons: list[str] = field(default_factory=list)
    consensus: list[dict] = field(default_factory=list)
    rows: list[dict] = field(default_factory=list)
    voting: int = 0

    def to_dict(self) -> dict:
        return {
            "passed": self.passed,
            "verdict": "PASS" if self.passed else "FAIL",
            "reasons": self.reasons,
            "voting_judges": self.voting,
            "consensus": self.consensus,
            "judges": self.rows,
        }


def load_report(path: Path) -> dict:
    path = Path(path)
    if not path.is_file():
        raise CleanroomError(f"report not found: {path}")
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise CleanroomError(f"report is not valid JSON: {exc}") from exc
    validate_report(report)
    return report


def _malformed(detail: str) -> CleanroomError:
    return CleanroomError(f"malformed report: {detail}", code="malformed_report")


def validate_report(report: object) -> None:
    """Reject a report the gate cannot evaluate, so bad input is never a gate result."""
    if not isinstance(report, dict) or not isinstance(report.get("judges"), list):
        raise CleanroomError(
            "report has no 'judges' list; is this a cleanroom report?", code="malformed_report"
        )
    for section in ("pack", "rubric", "vendor_rotation"):
        if not isinstance(report.get(section, {}), dict | None):
            raise _malformed(f"'{section}' must be an object")
    for index, judge in enumerate(report["judges"]):
        where = f"judges[{index}]"
        if not isinstance(judge, dict):
            raise _malformed(f"{where} must be an object")
        if not isinstance(judge.get("name"), str) or not judge["name"]:
            raise _malformed(f"{where} has no name")
        for key in ("status", "verdict", "error", "summary", "vendor"):
            if not isinstance(judge.get(key), str | None):
                raise _malformed(f"{where}.{key} must be a string or null")
        score = judge.get("score")
        if isinstance(score, bool) or not isinstance(score, int | float | None):
            raise _malformed(f"{where}.score must be a number or null")
        if not isinstance(judge.get("isolation_receipt"), dict | None):
            raise _malformed(f"{where}.isolation_receipt must be an object or null")
        findings = judge.get("findings")
        if not isinstance(findings, list | None):
            raise _malformed(f"{where}.findings must be a list")
        for number, finding in enumerate(findings or []):
            spot = f"{where}.findings[{number}]"
            if not isinstance(finding, dict):
                raise _malformed(f"{spot} must be an object")
            if not isinstance(finding.get("severity"), str | None):
                raise _malformed(f"{spot}.severity must be a string or null")
            if not isinstance(finding.get("file"), str | None):
                raise _malformed(f"{spot}.file must be a string or null")
            line = finding.get("line")
            if isinstance(line, bool) or not isinstance(line, int | None):
                raise _malformed(f"{spot}.line must be an integer or null")
        for key in ("parse_warnings", "strengths"):
            if not isinstance(judge.get(key), list | None):
                raise _malformed(f"{where}.{key} must be a list")


def _normalize_file(name: str) -> str:
    name = name.replace("\\", "/").strip()
    while name.startswith("./"):
        name = name[2:]
    if name[:2] in ("a/", "b/"):
        name = name[2:]
    return name.lower()


def _count(findings: list[dict], severity: str | None) -> int:
    return sum(1 for finding in findings if finding.get("severity") == severity)


def find_consensus(judges: list[dict]) -> list[dict]:
    """Group findings that two or more judges pinned to the same file:line."""
    groups: dict[tuple[str, int | None], list[tuple[str, dict]]] = {}
    for judge in judges:
        for finding in judge.get("findings") or []:
            if not finding.get("file"):
                continue
            key = (_normalize_file(str(finding["file"])), finding.get("line"))
            groups.setdefault(key, []).append((str(judge.get("name")), finding))
    consensus = []
    for entries in groups.values():
        names = sorted({name for name, _ in entries})
        if len(names) < 2:
            continue
        first = entries[0][1]
        severity = min(
            (finding.get("severity") for _, finding in entries),
            key=lambda value: _SEVERITY_RANK.get(value, 2),
        )
        consensus.append(
            {
                "file": first["file"],
                "line": first.get("line"),
                "severity": severity,
                "judges": names,
                "claims": [
                    {"judge": name, "claim": finding.get("claim", ""), "fix": finding.get("fix")}
                    for name, finding in entries
                ],
            }
        )
    consensus.sort(
        key=lambda item: (
            _SEVERITY_RANK.get(item["severity"], 2),
            -len(item["judges"]),
            str(item["file"]),
            item["line"] or 0,
        )
    )
    return consensus


def evaluate(report: dict, policy: Policy | None = None) -> Evaluation:
    """Apply the gate policy. Every failure adds a human-readable reason."""
    policy = policy or Policy()
    judges = [judge for judge in report["judges"] if isinstance(judge, dict)]
    names = {str(judge.get("name")) for judge in judges}
    unknown = sorted(policy.non_voting - names)
    if unknown:
        raise CleanroomError(f"--non-voting names a judge that is not in the report: {unknown[0]}")

    reasons: list[str] = []
    rows: list[dict] = []
    voting = 0
    blockers = shoulds = 0
    for judge in judges:
        name = str(judge.get("name"))
        votes = name not in policy.non_voting
        findings = judge.get("findings") or []
        receipt = judge.get("isolation_receipt")
        isolated = (
            isinstance(receipt, dict)
            and receipt.get("clean_before") is True
            and receipt.get("clean_after") is True
        )
        rows.append(
            {
                "name": name,
                "vendor": judge.get("vendor") or "unknown",
                "voting": votes,
                "same_vendor": bool(judge.get("same_vendor")),
                "status": judge.get("status"),
                "verdict": judge.get("verdict"),
                "score": judge.get("score"),
                "blocker": _count(findings, "blocker"),
                "should": _count(findings, "should"),
                "nit": _count(findings, "nit"),
                "untagged": _count(findings, None),
                "isolation": "clean" if isolated else "VIOLATED",
                "unexpected_files": (receipt or {}).get("unexpected_files", [])
                if isinstance(receipt, dict)
                else [],
            }
        )
        if policy.require_clean_isolation and not isolated:
            reasons.append(f"{name}: scratch directory isolation was violated")
        if not votes:
            continue
        voting += 1
        status = judge.get("status")
        if status != "ok":
            detail = f" ({judge['error']})" if judge.get("error") else ""
            reasons.append(f"{name}: judge did not complete, status {status}{detail}")
            continue
        verdict = judge.get("verdict")
        if verdict is None:
            reasons.append(f"{name}: verdict could not be parsed")
        elif verdict != PASSING_VERDICT:
            reasons.append(f"{name}: verdict {verdict}")
        blockers += _count(findings, "blocker")
        shoulds += _count(findings, "should") + _count(findings, None)
        warnings = [w for w in judge.get("parse_warnings") or [] if isinstance(w, str)]
        if any(warning.startswith(MISSING_FINDINGS_WARNING) for warning in warnings):
            # Malformed output never passes: without a FINDINGS section there is
            # no way to tell which findings, tagged or not, were lost.
            reasons.append(
                f"{name}: the review has no FINDINGS section; "
                "the review structure cannot be trusted"
            )
        recovered = sum(1 for warning in warnings if warning.startswith(RECOVERED_OUTSIDE_WARNING))
        if recovered:
            # The FINDINGS section did not hold together, so untagged findings may
            # have been lost with it. Fail closed rather than trust the rest.
            reasons.append(
                f"{name}: {recovered} tagged finding(s) appeared outside the FINDINGS "
                "section; the review structure cannot be trusted"
            )
        if policy.min_score is not None:
            score = judge.get("score")
            if score is None:
                reasons.append(
                    f"{name}: no score given, but --min-score {policy.min_score:g} is set"
                )
            elif score < policy.min_score:
                reasons.append(f"{name}: score {score:g} is below --min-score {policy.min_score:g}")

    if voting == 0:
        reasons.append("no voting judges in the report")
    if blockers:
        reasons.append(f"{blockers} blocker finding(s)")
    if policy.fail_on_should and shoulds:
        reasons.append(f"{shoulds} should-level finding(s) with --fail-on-should")

    return Evaluation(
        passed=not reasons,
        reasons=reasons,
        consensus=find_consensus([judge for judge in judges if judge.get("status") == "ok"]),
        rows=rows,
        voting=voting,
    )


def _location(item: dict) -> str:
    return f"{item['file']}:{item['line']}" if item.get("line") is not None else str(item["file"])


def _clip(text: str, limit: int = 200) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def _score(value: object) -> str:
    return "-" if value is None else f"{value:g}"


def _judge_cells(row: dict) -> list[str]:
    name = row["name"]
    if not row["voting"]:
        name += " (non-voting)"
    if row["same_vendor"]:
        name += " (same vendor)"
    findings = f"{row['blocker']}/{row['should']}/{row['nit']}"
    if row["untagged"]:
        findings += f" +{row['untagged']} untagged"
    return [
        name,
        row["vendor"],
        str(row["status"]),
        row["verdict"] or "-",
        _score(row["score"]),
        findings,
        row["isolation"],
    ]


_HEADERS = ["judge", "vendor", "status", "verdict", "score", "blocker/should/nit", "isolation"]


def _header(report: dict, evaluation: Evaluation) -> list[tuple[str, str]]:
    pack = report.get("pack") or {}
    rubric = report.get("rubric") or {}
    rotation = report.get("vendor_rotation") or {}
    if rotation.get("enforced"):
        rotation_text = f"enforced against author vendor {rotation.get('author_vendor')}"
        if rotation.get("same_vendor_seats"):
            rotation_text += ", same-vendor seats allowed: " + ", ".join(
                rotation["same_vendor_seats"]
            )
    else:
        rotation_text = "not enforced (no author vendor declared)"
    return [
        ("pack", str(pack.get("title") or "untitled")),
        ("rubric", str(rubric.get("name") or "unknown")),
        ("judges", f"{len(evaluation.rows)} ({evaluation.voting} voting)"),
        ("vendor rotation", rotation_text),
    ]


def render_terminal(report: dict, evaluation: Evaluation) -> str:
    """Plain-text summary: consensus first, then the per-judge table, then reasons."""
    out = [f"cleanroom gate: {'PASS' if evaluation.passed else 'FAIL'}"]
    out += [f"  {label}: {value}" for label, value in _header(report, evaluation)]

    out += ["", "Consensus findings (same file:line flagged by 2+ judges)"]
    if not evaluation.consensus:
        out.append("  none")
    for item in evaluation.consensus:
        label = _SEVERITY_LABEL[item["severity"]]
        out.append(f"  [{label}] {_location(item)}  ({', '.join(item['judges'])})")
        out += [f"      {claim['judge']}: {_clip(claim['claim'])}" for claim in item["claims"]]

    table = [_HEADERS] + [_judge_cells(row) for row in evaluation.rows]
    widths = [max(len(row[index]) for row in table) for index in range(len(_HEADERS))]
    out += ["", "Judges"]
    for row in table:
        cells = [cell.ljust(width) for cell, width in zip(row, widths, strict=True)]
        out.append("  " + "  ".join(cells).rstrip())
    for row in evaluation.rows:
        if row["unexpected_files"]:
            listed = ", ".join(row["unexpected_files"][:5])
            out.append(f"  {row['name']} left files in its scratch directory: {listed}")

    out += ["", "Result"]
    if evaluation.passed:
        out.append("  PASS: every voting judge returned MERGE-QUALITY with no blockers.")
    else:
        out += [f"  FAIL: {reason}" for reason in evaluation.reasons]
    return "\n".join(out) + "\n"


def _cell(text: object) -> str:
    return " ".join(str(text).split()).replace("|", "\\|")


def render_markdown(report: dict, evaluation: Evaluation) -> str:
    """Markdown scorecard suitable for a PR comment or a CI summary."""
    out = [f"# Cleanroom scorecard: {'PASS' if evaluation.passed else 'FAIL'}", ""]
    out += [f"- **{label}:** {_cell(value)}" for label, value in _header(report, evaluation)]

    out += ["", "## Consensus findings", ""]
    if not evaluation.consensus:
        out.append("No file:line was flagged by more than one judge.")
    for item in evaluation.consensus:
        label = _SEVERITY_LABEL[item["severity"]]
        out.append(f"- **[{label}] `{_location(item)}`** flagged by {', '.join(item['judges'])}")
        for claim in item["claims"]:
            fix = f" Fix: {_clip(claim['fix'])}" if claim.get("fix") else ""
            out.append(f"  - {claim['judge']}: {_clip(claim['claim'])}{fix}")

    out += ["", "## Judges", ""]
    out.append("| " + " | ".join(_HEADERS) + " |")
    out.append("|" + "|".join(" --- " for _ in _HEADERS) + "|")
    for row in evaluation.rows:
        out.append("| " + " | ".join(_cell(cell) for cell in _judge_cells(row)) + " |")

    out += ["", "## Gate result", ""]
    if evaluation.passed:
        out.append("PASS: every voting judge returned MERGE-QUALITY with no blockers.")
    else:
        out += [f"- {_cell(reason)}" for reason in evaluation.reasons]

    out += ["", "## Findings by judge", ""]
    for judge in report["judges"]:
        if not isinstance(judge, dict):
            continue
        out += [f"### {judge.get('name')}", ""]
        if judge.get("status") != "ok":
            out += [f"Did not complete: {judge.get('status')}.", ""]
            continue
        if judge.get("summary"):
            out += [_clip(judge["summary"], 600), ""]
        findings = sorted(
            judge.get("findings") or [],
            key=lambda finding: _SEVERITY_RANK.get(finding.get("severity"), 2),
        )
        if not findings:
            out.append("No findings.")
        for finding in findings:
            label = _SEVERITY_LABEL.get(finding.get("severity"), "untagged")
            where = f" `{_location(finding)}`" if finding.get("file") else ""
            fix = f" Fix: {_clip(finding['fix'])}" if finding.get("fix") else ""
            out.append(f"- **[{label}]**{where} {_clip(finding.get('claim', ''))}{fix}")
        for warning in judge.get("parse_warnings") or []:
            out.append(f"- _parse warning: {_cell(warning)}_")
        out.append("")
    return "\n".join(out).rstrip() + "\n"
