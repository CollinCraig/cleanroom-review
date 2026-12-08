"""`cleanroom gate`: policy, exit codes, consensus grouping, and rendering."""

from __future__ import annotations

import json

import pytest

from cleanroom.gate import Policy, evaluate, find_consensus


def finding(severity, file="src/app.py", line=42, claim="Something is wrong.", fix=None):
    return {
        "severity": severity,
        "file": file,
        "line": line,
        "end_line": None,
        "claim": claim,
        "fix": fix,
    }


def seat(name, vendor="mock", verdict="MERGE-QUALITY", score=8, findings=(), **overrides):
    entry = {
        "name": name,
        "adapter": "mock",
        "vendor": vendor,
        "model": None,
        "same_vendor": False,
        "status": "ok",
        "error": None,
        "verdict": verdict,
        "score": score,
        "summary": f"Summary from {name}.",
        "findings": list(findings),
        "strengths": [],
        "parse_warnings": [],
        "isolation_receipt": {
            "scratch_id": f"cleanroom-judge-{name}",
            "clean_before": True,
            "clean_after": True,
            "unexpected_files": [],
            "unexpected_file_count": 0,
            "kept": False,
        },
        "raw_output": "",
    }
    entry.update(overrides)
    return entry


def make_report(*judges, author_vendor="anthropic"):
    return {
        "schema": "cleanroom-report/1",
        "pack": {"title": "Retry logic"},
        "rubric": {"name": "pr", "source": "builtin"},
        "vendor_rotation": {
            "author_vendor": author_vendor,
            "enforced": bool(author_vendor),
            "allow_same_vendor": False,
            "same_vendor_seats": [],
        },
        "warnings": [],
        "judges": list(judges),
    }


@pytest.fixture
def gate(tmp_path, cli):
    """Write a report and run `cleanroom gate` on it."""

    def run(report, *flags):
        path = tmp_path / "report.json"
        path.write_text(json.dumps(report), encoding="utf-8")
        return cli("gate", "--report", path, *flags)

    return run


def dirty(name):
    receipt = {
        "scratch_id": "cleanroom-judge-x",
        "clean_before": True,
        "clean_after": False,
        "unexpected_files": ["notes.txt"],
        "unexpected_file_count": 1,
        "kept": False,
    }
    return seat(name, isolation_receipt=receipt)


# ---------------------------------------------------------------- exit codes


def test_all_merge_quality_passes_with_exit_0(gate):
    report = make_report(
        seat("codex", "openai"), seat("gemini", "google", findings=[finding("nit")])
    )
    code, stdout, _ = gate(report)
    assert code == 0
    assert stdout.startswith("cleanroom gate: PASS\n")
    assert "PASS: every voting judge returned MERGE-QUALITY with no blockers." in stdout


@pytest.mark.parametrize(
    ("judge", "reason"),
    [
        (seat("j", verdict="REQUEST-CHANGES"), "j: verdict REQUEST-CHANGES"),
        (seat("j", verdict="CLOSE-IT"), "j: verdict CLOSE-IT"),
        (seat("j", verdict=None), "j: verdict could not be parsed"),
        (
            seat("j", status="error", error="exit code 3", verdict=None, score=None),
            "j: judge did not complete, status error (exit code 3)",
        ),
        (
            seat("j", status="timeout", error="timed out after 5s", verdict=None, score=None),
            "j: judge did not complete, status timeout (timed out after 5s)",
        ),
        (seat("j", findings=[finding("blocker")]), "1 blocker finding(s)"),
        (dirty("j"), "j: scratch directory isolation was violated"),
        (seat("j", isolation_receipt=None), "j: scratch directory isolation was violated"),
    ],
    ids=[
        "request-changes",
        "close-it",
        "unparseable",
        "error",
        "timeout",
        "blocker",
        "dirty-scratch",
        "no-receipt",
    ],
)
def test_default_policy_failures_exit_1(gate, judge, reason):
    code, stdout, _ = gate(make_report(seat("good", "openai"), judge))
    assert code == 1
    assert stdout.startswith("cleanroom gate: FAIL\n")
    assert f"FAIL: {reason}" in stdout


def test_should_findings_pass_by_default_and_fail_with_flag(gate):
    report = make_report(seat("a", findings=[finding("should"), finding("nit", line=1)]))
    assert gate(report)[0] == 0
    code, stdout, _ = gate(report, "--fail-on-should")
    assert code == 1
    assert "FAIL: 1 should-level finding(s) with --fail-on-should" in stdout


def test_min_score_threshold(gate):
    report = make_report(seat("a", score=8), seat("b", score=6.5))
    assert gate(report, "--min-score", "6.5")[0] == 0
    code, stdout, _ = gate(report, "--min-score", "7")
    assert code == 1
    assert "FAIL: b: score 6.5 is below --min-score 7" in stdout
    assert "a: score" not in stdout


def test_min_score_fails_a_judge_that_gave_no_score(gate):
    report = make_report(seat("a", score=None))
    assert gate(report)[0] == 0
    code, stdout, _ = gate(report, "--min-score", "5")
    assert code == 1
    assert "FAIL: a: no score given, but --min-score 5 is set" in stdout


def test_isolation_requirement_can_be_disabled(gate):
    report = make_report(seat("a"), dirty("b"))
    assert gate(report)[0] == 1
    code, stdout, _ = gate(report, "--no-require-clean-isolation")
    assert code == 0
    assert "VIOLATED" in stdout  # still shown, just not fatal
    assert "b left files in its scratch directory: notes.txt" in stdout


def test_non_voting_judges_are_shown_but_do_not_decide(gate):
    report = make_report(seat("a"), seat("b", verdict="CLOSE-IT", findings=[finding("blocker")]))
    assert gate(report)[0] == 1
    code, stdout, _ = gate(report, "--non-voting", "b")
    assert code == 0
    assert "b (non-voting)" in stdout and "judges: 2 (1 voting)" in stdout
    code, stdout, _ = gate(report, "--non-voting", "a", "--non-voting", "b")
    assert code == 1 and "FAIL: no voting judges in the report" in stdout
    assert gate(report, "--non-voting", "ghost")[0] == 2


def test_bad_reports_exit_2(tmp_path, cli):
    assert cli("gate", "--report", tmp_path / "missing.json")[0] == 2
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    assert cli("gate", "--report", broken)[0] == 2
    broken.write_text('{"judges": "nope"}', encoding="utf-8")
    code, _, stderr = cli("gate", "--report", broken)
    assert code == 2 and "no 'judges' list" in stderr
    empty = tmp_path / "empty.json"
    empty.write_text('{"judges": []}', encoding="utf-8")
    assert cli("gate", "--report", empty)[0] == 1


# ---------------------------------------------------------------- consensus


def test_consensus_groups_same_file_line_across_judges():
    judges = [
        seat(
            "a", findings=[finding("should", "src/app.py", 42, "A says"), finding("nit", "x.py", 1)]
        ),
        seat("b", findings=[finding("blocker", "./src/app.py", 42, "B says", "B fix")]),
        seat(
            "c", findings=[finding("nit", "b/SRC\\app.py", 42, "C says"), finding("nit", "y.py", 2)]
        ),
    ]
    consensus = find_consensus(judges)
    assert len(consensus) == 1
    group = consensus[0]
    assert (group["file"], group["line"], group["severity"]) == ("src/app.py", 42, "blocker")
    assert group["judges"] == ["a", "b", "c"]
    assert [claim["claim"] for claim in group["claims"]] == ["A says", "B says", "C says"]


def test_consensus_needs_two_different_judges_and_orders_by_severity():
    judges = [
        seat(
            "a",
            findings=[
                finding("nit", "z.py", 5),
                finding("nit", "z.py", 5, "said twice"),
                finding("nit", "low.py", 1),
                finding("blocker", "high.py", 9),
                finding("should", "docs.md", None),
            ],
        ),
        seat(
            "b",
            findings=[
                finding("nit", "low.py", 1),
                finding("should", "high.py", 9),
                finding("should", "high.py", 10),
                finding("nit", "docs.md", None),
                finding("should", None, None, "no location"),
            ],
        ),
    ]
    consensus = find_consensus(judges)
    assert [(g["file"], g["line"], g["severity"]) for g in consensus] == [
        ("high.py", 9, "blocker"),
        ("docs.md", None, "should"),
        ("low.py", 1, "nit"),
    ]


def test_consensus_ignores_judges_that_did_not_complete():
    report = make_report(
        seat("a", findings=[finding("should")]),
        seat("b", status="error", verdict=None, findings=[finding("should")]),
    )
    assert evaluate(report).consensus == []


def test_terminal_output_lists_consensus_before_the_judge_table(gate):
    report = make_report(
        seat(
            "codex", "openai", "REQUEST-CHANGES", 5, [finding("blocker", claim="Index unchecked.")]
        ),
        seat(
            "gemini", "google", "REQUEST-CHANGES", 6, [finding("should", claim="Bounds missing.")]
        ),
        seat("extra", "meta", findings=[finding("nit", "other.py", 3)], same_vendor=True),
    )
    code, stdout, _ = gate(report)
    assert code == 1
    lines = stdout.splitlines()
    consensus_at = lines.index("Consensus findings (same file:line flagged by 2+ judges)")
    judges_at = lines.index("Judges")
    result_at = lines.index("Result")
    assert consensus_at < judges_at < result_at
    assert lines[consensus_at + 1] == "  [blocker] src/app.py:42  (codex, gemini)"
    assert lines[consensus_at + 2] == "      codex: Index unchecked."
    assert lines[consensus_at + 3] == "      gemini: Bounds missing."
    assert lines[judges_at + 1].split() == [
        "judge",
        "vendor",
        "status",
        "verdict",
        "score",
        "blocker/should/nit",
        "isolation",
    ]
    assert lines[judges_at + 2].split() == [
        "codex",
        "openai",
        "ok",
        "REQUEST-CHANGES",
        "5",
        "1/0/0",
        "clean",
    ]
    assert "extra (same vendor)" in lines[judges_at + 4]
    assert "  pack: Retry logic" in lines and "  rubric: pr" in lines
    assert "  vendor rotation: enforced against author vendor anthropic" in lines
    assert "other.py" not in "\n".join(lines[consensus_at:judges_at])


def test_no_consensus_and_unenforced_rotation_are_stated(gate):
    code, stdout, _ = gate(make_report(seat("a"), author_vendor=None))
    assert code == 0
    assert "Consensus findings (same file:line flagged by 2+ judges)\n  none\n" in stdout
    assert "vendor rotation: not enforced (no author vendor declared)" in stdout


# ---------------------------------------------------------------- markdown


def test_markdown_scorecard(gate, tmp_path):
    report = make_report(
        seat(
            "codex",
            "openai",
            "REQUEST-CHANGES",
            5,
            [finding("blocker", claim="A | B", fix="Do it")],
        ),
        seat("gemini", "google", findings=[finding("should")], parse_warnings=["odd format"]),
        seat("down", "meta", status="timeout", verdict=None, score=None),
    )
    out_md = tmp_path / "cards" / "scorecard.md"
    code, stdout, _ = gate(report, "--format", "markdown", "--output-md", out_md)
    assert code == 1
    assert stdout == out_md.read_text(encoding="utf-8")
    assert stdout.startswith("# Cleanroom scorecard: FAIL\n")
    assert "- **[blocker] `src/app.py:42`** flagged by codex, gemini" in stdout
    assert "  - codex: A | B Fix: Do it" in stdout
    assert (
        "| judge | vendor | status | verdict | score | blocker/should/nit | isolation |" in stdout
    )
    assert "| codex | openai | ok | REQUEST-CHANGES | 5 | 1/0/0 | clean |" in stdout
    assert "| down | meta | timeout | - | - | 0/0/0 | clean |" in stdout
    assert "## Gate result" in stdout and "- codex: verdict REQUEST-CHANGES" in stdout
    assert "### down\n\nDid not complete: timeout." in stdout
    assert "- **[should]** `src/app.py:42` Something is wrong." in stdout
    assert "- _parse warning: odd format_" in stdout
    assert stdout.index("## Consensus findings") < stdout.index("## Judges")
    assert "cleanroom gate:" not in stdout


def test_format_both_and_output_md_with_terminal_format(gate, tmp_path):
    report = make_report(seat("a"))
    code, stdout, _ = gate(report, "--format", "both")
    assert code == 0
    assert stdout.startswith("cleanroom gate: PASS\n")
    assert "\n# Cleanroom scorecard: PASS\n" in stdout
    assert "No file:line was flagged by more than one judge." in stdout

    out_md = tmp_path / "card.md"
    code, stdout, _ = gate(report, "--output-md", out_md)
    assert code == 0 and "# Cleanroom scorecard" not in stdout
    assert out_md.read_text(encoding="utf-8").startswith("# Cleanroom scorecard: PASS\n")


def test_untagged_findings_count_toward_fail_on_should():
    report = make_report(seat("a", findings=[finding(None)]))
    assert evaluate(report).passed is True
    strict = evaluate(report, Policy(fail_on_should=True))
    assert strict.passed is False
    assert strict.rows[0]["untagged"] == 1
