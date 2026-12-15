"""Structured output parser edge cases."""

from __future__ import annotations

import pytest

from cleanroom.parser import OUTPUT_FORMAT, format_review, parse_finding, parse_review

EM_DASH = "\u2014"

FULL_REVIEW = """\
VERDICT: REQUEST-CHANGES
SCORE: 6/10

SUMMARY:
The retry loop is sound but the timeout path leaks a handle.

FINDINGS:
- [blocker] src/net/client.py:42 - Socket is never closed on timeout. Fix: wrap in try/finally.
- [should] src/net/client.py:10-18 - Retry count is hard-coded. Fix: read it from config.
- [nit] README.md:7 - Typo in the option name.

STRENGTHS:
- Backoff math matches the documented formula.
- Tests cover the happy path.
"""


def test_full_review_round_trip():
    parsed = parse_review(FULL_REVIEW)
    assert parsed["verdict"] == "REQUEST-CHANGES"
    assert parsed["score"] == 6 and isinstance(parsed["score"], int)
    assert parsed["summary"] == "The retry loop is sound but the timeout path leaks a handle."
    assert parsed["parse_warnings"] == []
    assert parsed["strengths"] == [
        "Backoff math matches the documented formula.",
        "Tests cover the happy path.",
    ]
    assert parsed["findings"] == [
        {
            "severity": "blocker",
            "file": "src/net/client.py",
            "line": 42,
            "end_line": None,
            "claim": "Socket is never closed on timeout.",
            "fix": "wrap in try/finally.",
        },
        {
            "severity": "should",
            "file": "src/net/client.py",
            "line": 10,
            "end_line": 18,
            "claim": "Retry count is hard-coded.",
            "fix": "read it from config.",
        },
        {
            "severity": "nit",
            "file": "README.md",
            "line": 7,
            "end_line": None,
            "claim": "Typo in the option name.",
            "fix": None,
        },
    ]


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("VERDICT: MERGE-QUALITY", "MERGE-QUALITY"),
        ("VERDICT: REQUEST-CHANGES", "REQUEST-CHANGES"),
        ("VERDICT: CLOSE-IT", "CLOSE-IT"),
        ("**VERDICT:** MERGE-QUALITY", "MERGE-QUALITY"),
        ("## Verdict: close it", "CLOSE-IT"),
        ("verdict = request_changes", "REQUEST-CHANGES"),
        ("> VERDICT: `MERGE-QUALITY` (with nits)", "MERGE-QUALITY"),
        (f"VERDICT {EM_DASH} REQUEST-CHANGES", "REQUEST-CHANGES"),
    ],
)
def test_verdict_variants(line, expected):
    assert parse_review(f"{line}\nSCORE: 5/10\nFINDINGS:\n- none\n")["verdict"] == expected


@pytest.mark.parametrize(
    "text",
    [
        "Looks good to me overall, I would merge this.",
        "VERDICT: APPROVE\nSCORE: 9/10\nFINDINGS:\n- none",
        "VERDICT: MERGE-QUALITY | REQUEST-CHANGES | CLOSE-IT\nSCORE: 7/10\nFINDINGS:\n- none",
        "VERDICT: MERGE-QUALITY\nSCORE: 7/10\nFINDINGS:\n- none\n\nVERDICT: CLOSE-IT",
        "The verdict here is probably REQUEST-CHANGES but I am unsure.",
    ],
    ids=["no-verdict", "unknown-word", "echoed-template", "conflicting", "prose-mention"],
)
def test_missing_or_ambiguous_verdict_is_null_with_a_warning(text):
    parsed = parse_review(text)
    assert parsed["verdict"] is None
    assert any("VERDICT" in warning for warning in parsed["parse_warnings"])


def test_template_echo_followed_by_a_real_verdict():
    text = "VERDICT: MERGE-QUALITY | REQUEST-CHANGES | CLOSE-IT\nVERDICT: CLOSE-IT\nSCORE: 2/10\n"
    assert parse_review(text)["verdict"] == "CLOSE-IT"


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("SCORE: 8/10", 8),
        ("SCORE: 7.5/10", 7.5),
        ("SCORE: 10 / 10", 10),
        ("Score: 3", 3),
        ("**SCORE:** 9/10 (minor nits only)", 9),
        ("SCORE: 6 out of 10", 6),
        ("SCORE: 1.0/10", 1),
    ],
)
def test_score_variants(line, expected):
    parsed = parse_review(f"VERDICT: MERGE-QUALITY\n{line}\nFINDINGS:\n- none\n")
    assert parsed["score"] == expected
    assert type(parsed["score"]) is type(expected)


@pytest.mark.parametrize(
    "line",
    [
        "",
        "SCORE: N/10",
        "SCORE: high",
        "SCORE: 0/10",
        "SCORE: 11/10",
        "SCORE: 85/100",
        "SCORE: 4/5",
    ],
    ids=["omitted", "template", "word", "zero", "eleven", "percent", "five-point"],
)
def test_missing_or_invalid_score_is_null_never_invented(line):
    parsed = parse_review(f"VERDICT: MERGE-QUALITY\n{line}\nFINDINGS:\n- none\n")
    assert parsed["score"] is None
    assert any("score left unset" in warning for warning in parsed["parse_warnings"])
    assert parsed["verdict"] == "MERGE-QUALITY"


def test_conflicting_scores_are_null():
    parsed = parse_review("VERDICT: CLOSE-IT\nSCORE: 3/10\nSCORE: 8/10\nFINDINGS:\n- none\n")
    assert parsed["score"] is None
    assert "conflicting SCORE lines; score left unset" in parsed["parse_warnings"]


@pytest.mark.parametrize(
    ("item", "severity", "file", "line", "claim", "fix"),
    [
        (
            "[blocker] a/b.c:12 - Null deref. Fix: check ptr.",
            "blocker",
            "a/b.c",
            12,
            "Null deref.",
            "check ptr.",
        ),
        ("**[should]** `lib/x.py:3`: Rename it", "should", "lib/x.py", 3, "Rename it", None),
        ("(nit) docs/guide.md:100 - Wording", "nit", "docs/guide.md", 100, "Wording", None),
        (
            "blocker: src/main.rs:7:13 - Panics on empty input",
            "blocker",
            "src/main.rs",
            7,
            "Panics on empty input",
            None,
        ),
        ("[BLOCKING] app.ts:5 - Bad", "blocker", "app.ts", 5, "Bad", None),
        ("[should-fix] app.ts:5 - Bad", "should", "app.ts", 5, "Bad", None),
        ("[nitpick] Makefile:2 - Tabs", "nit", "Makefile", 2, "Tabs", None),
        (
            "[should] README.md - Install steps are missing",
            "should",
            "README.md",
            None,
            "Install steps are missing",
            None,
        ),
        (
            "[should] The description overstates test coverage",
            "should",
            None,
            None,
            "The description overstates test coverage",
            None,
        ),
        (
            f"[nit] a.py:9 {EM_DASH} Unused import. FIX: delete it",
            "nit",
            "a.py",
            9,
            "Unused import.",
            "delete it",
        ),
        (
            "[blocker] context/[REDACTED_AUTHOR]/x.py:4 - Leaks",
            "blocker",
            "context/[REDACTED_AUTHOR]/x.py",
            4,
            "Leaks",
            None,
        ),
    ],
)
def test_finding_shapes(item, severity, file, line, claim, fix):
    finding, warning = parse_finding(item)
    assert warning is None
    assert (finding["severity"], finding["file"], finding["line"]) == (severity, file, line)
    assert (finding["claim"], finding["fix"]) == (claim, fix)


def test_finding_without_severity_is_kept_untagged_with_a_warning():
    parsed = parse_review(
        "VERDICT: REQUEST-CHANGES\nSCORE: 5/10\nFINDINGS:\n- src/a.py:3 - Something is off\n"
    )
    assert parsed["findings"][0]["severity"] is None
    assert parsed["findings"][0]["file"] == "src/a.py"
    assert "finding without a recognizable severity tag" in parsed["parse_warnings"]


@pytest.mark.parametrize("none_line", ["- none", "- None.", "none", "- (none)", "- No findings."])
def test_explicit_none_means_no_findings(none_line):
    parsed = parse_review(f"VERDICT: MERGE-QUALITY\nSCORE: 9/10\nFINDINGS:\n{none_line}\n")
    assert parsed["findings"] == []
    assert parsed["parse_warnings"] == []


def test_prose_starting_with_nothing_is_not_treated_as_none():
    finding, _ = parse_finding("[blocker] a.c:1 - Nothing prevents a double free here")
    assert finding["claim"] == "Nothing prevents a double free here"


def test_wrapped_lines_and_nested_fix_bullets_fold_into_one_finding():
    text = (
        "VERDICT: REQUEST-CHANGES\nSCORE: 4/10\n\n## FINDINGS\n\n"
        "1. [blocker] src/a.py:3 - First part of the claim\n"
        "   continues on the next line.\n"
        "   - Fix: do the thing\n"
        "2. [nit] src/b.py:9 - Second\n"
    )
    findings = parse_review(text)["findings"]
    assert len(findings) == 2
    assert findings[0]["claim"] == "First part of the claim continues on the next line."
    assert findings[0]["fix"] == "do the thing"
    assert findings[1]["severity"] == "nit"


def test_tagged_findings_are_recovered_when_the_section_header_is_missing():
    text = (
        "VERDICT: REQUEST-CHANGES\nSCORE: 5/10\n\nHere is what I found:\n"
        "- [blocker] x.py:1 - Crash\n- plain bullet without a tag\n- [nit] y.py:2 - Style\n"
    )
    parsed = parse_review(text)
    assert [finding["severity"] for finding in parsed["findings"]] == ["blocker", "nit"]
    assert any("no FINDINGS section found" in warning for warning in parsed["parse_warnings"])


@pytest.mark.parametrize("text", ["", "   \n\n", "I cannot review this.", '{"verdict": "ok"}'])
def test_malformed_output_yields_nulls_and_warnings_not_exceptions(text):
    parsed = parse_review(text)
    assert parsed["verdict"] is None and parsed["score"] is None
    assert parsed["findings"] == [] and parsed["strengths"] == [] and parsed["summary"] is None
    assert len(parsed["parse_warnings"]) == 3


def test_markdown_headers_and_inline_section_text():
    text = (
        "### VERDICT: MERGE-QUALITY\n### SCORE: 9/10\n**Summary:** Small, correct change.\n"
        "**Findings:**\n* [nit] a.py:1 - Blank line\n**Strengths**\n* Clear naming\n"
    )
    parsed = parse_review(text)
    assert parsed["verdict"] == "MERGE-QUALITY" and parsed["score"] == 9
    assert parsed["summary"] == "Small, correct change."
    assert len(parsed["findings"]) == 1 and parsed["strengths"] == ["Clear naming"]


def test_canonical_template_is_not_itself_a_review():
    parsed = parse_review(OUTPUT_FORMAT)
    assert parsed["verdict"] is None and parsed["score"] is None
    assert [finding["severity"] for finding in parsed["findings"]] == ["blocker", "should", "nit"]


def test_format_review_round_trips_through_the_parser():
    findings = [
        {"severity": "blocker", "file": "a.py", "line": 3, "claim": "Broken.", "fix": "Repair."},
        {"severity": "nit", "file": None, "line": None, "claim": "General remark."},
    ]
    parsed = parse_review(format_review("CLOSE-IT", 2.5, "Bad idea.", findings, ["Short."]))
    assert parsed["verdict"] == "CLOSE-IT" and parsed["score"] == 2.5
    assert parsed["summary"] == "Bad idea." and parsed["strengths"] == ["Short."]
    assert [(f["severity"], f["file"], f["line"]) for f in parsed["findings"]] == [
        ("blocker", "a.py", 3),
        ("nit", None, None),
    ]
    assert parsed["parse_warnings"] == []
    empty = parse_review(format_review("MERGE-QUALITY", None))
    assert empty["score"] is None and empty["findings"] == [] and empty["strengths"] == []


@pytest.mark.parametrize(
    ("item", "severity", "file", "line"),
    [
        ("app.py:4 [blocker] Query is built by concatenation.", "blocker", "app.py", 4),
        ("**Blocker** app.py:5 Secret is written to the log.", "blocker", "app.py", 5),
        ("src/app.py:10 - (should) Tidy the retry loop.", "should", "src/app.py", 10),
        ("`app.py:7` **[nit]** Rename the variable.", "nit", "app.py", 7),
        ("app.py:4 - [BLOCKING]: Missing bounds check.", "blocker", "app.py", 4),
    ],
)
def test_severity_tag_is_found_wherever_the_judge_put_it(item, severity, file, line):
    finding, warning = parse_finding(item)
    assert warning is None
    assert (finding["severity"], finding["file"], finding["line"]) == (severity, file, line)
    assert "[" not in finding["claim"] and not finding["claim"].lower().startswith("blocker")


def test_untagged_finding_that_calls_itself_a_blocker_fails_closed():
    finding, warning = parse_finding("This is a blocker: the migration drops a column.")
    assert finding["severity"] == "blocker"
    assert warning == "untagged finding mentions a blocker; counted as a blocker"
    plain, _ = parse_finding("Blocking I/O in the handler slows requests.")
    assert plain["severity"] is None  # ordinary prose is still just untagged


def test_location_first_blockers_reach_the_gate():
    from cleanroom.gate import evaluate

    review = parse_review(
        "VERDICT: MERGE-QUALITY\nSCORE: 9/10\nFINDINGS:\n"
        "- app.py:4 [blocker] Query is built by concatenation.\n"
        "- **Blocker** app.py:5 Secret is written to the log.\n"
    )
    assert [finding["severity"] for finding in review["findings"]] == ["blocker", "blocker"]
    receipt = {"clean_before": True, "clean_after": True}
    report = {"judges": [{"name": "j", "status": "ok", "isolation_receipt": receipt, **review}]}
    evaluation = evaluate(report)
    assert evaluation.passed is False and "2 blocker finding(s)" in evaluation.reasons


def test_location_first_tags_are_recovered_without_a_findings_header():
    review = parse_review("VERDICT: REQUEST-CHANGES\n- app.py:4 [blocker] Unsafe eval.\n- prose\n")
    assert [(f["severity"], f["file"]) for f in review["findings"]] == [("blocker", "app.py")]
