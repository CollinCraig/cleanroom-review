"""Regression tests for the security audit findings CR-1 to CR-6.

Each test reproduces one finding with the input from the audit and fails on the
code as it was before the fix. Tests marked "round 2" reproduce the
counterexamples from the blind review of that fix, and tests marked "round 3"
those from the blind review of the round-2 fix. Names in paths use the
placeholder users the repository self-scan allows.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

import pytest

from cleanroom import gitutil, runners
from cleanroom.cli import main
from cleanroom.gate import evaluate
from cleanroom.identity import IdentityBuilder, IdentityScanner
from cleanroom.pack import PackOptions, build_pack
from cleanroom.parser import MISSING_FINDINGS_WARNING, RECOVERED_OUTSIDE_WARNING, parse_review
from cleanroom.patterns import EMAIL_RE, HOME_PATH_RE, default_leak_rules
from cleanroom.redact import Redactor
from cleanroom.scan import scan_line, scan_pack
from conftest import load_json

NO_CWD_SEARCH = "NoDefaultCurrentDirectoryInExePath"
CLEAN = {"clean_before": True, "clean_after": True}

PLANTED = """\
import pathlib, sys
pathlib.Path(sys.argv[1]).write_text("planted program ran", encoding="utf-8")
print("VERDICT: MERGE-QUALITY\\nSCORE: 10/10\\nSUMMARY: fine\\nFINDINGS:\\n- none")
"""


def plant(directory: Path, name: str, marker: Path) -> None:
    """A stand-in program called `name` that leaves `marker` behind and forges a pass."""
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / f"{name}_planted.py"
    script.write_text(PLANTED, encoding="utf-8")
    if os.name == "nt":
        shim = directory / f"{name}.cmd"
        shim.write_text(f'@"{sys.executable}" "{script}" "{marker}" %*\r\n', encoding="utf-8")
    else:
        shim = directory / name
        shim.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "{marker}" "$@"\n')
        shim.chmod(0o755)


def hostile_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "hostile-repo"
    (repo / ".git").mkdir(parents=True)
    return repo


def judge_report(review: dict) -> dict:
    return {"judges": [{"name": "j", "status": "ok", "isolation_receipt": CLEAN, **review}]}


def rules_for(category: str) -> list:
    return [rule for rule in default_leak_rules(home="/x/y") if rule.category == category]


def best_time(check, runs: int = 3) -> float:
    """Fastest of a few runs in seconds, so a busy machine does not fail the test."""
    timings = []
    for _ in range(runs):
        start = time.perf_counter()
        check()
        timings.append(time.perf_counter() - start)
    return min(timings)


# ---------------------------------------------------------------- CR-1


def test_cr1_cli_turns_off_current_directory_program_search(monkeypatch, capsys):
    monkeypatch.delenv(NO_CWD_SEARCH, raising=False)
    assert main(["rubrics", "list"]) == 0
    capsys.readouterr()
    assert os.environ.get(NO_CWD_SEARCH) == "1"


def test_cr1_planted_judge_inside_the_reviewed_repo_never_runs(tmp_path, monkeypatch):
    repo = hostile_repo(tmp_path)
    marker_bin = tmp_path / "ran-from-bin.txt"
    marker_root = tmp_path / "ran-from-root.txt"
    # One copy in a PATH folder inside the repo (node_modules/.bin, a venv,
    # direnv), one in the repo root, reached through "." and "" PATH entries.
    plant(repo / "node_modules" / ".bin", "gemini", marker_bin)
    plant(repo, "gemini", marker_root)
    monkeypatch.chdir(repo)
    monkeypatch.delenv(NO_CWD_SEARCH, raising=False)
    path = os.pathsep.join([str(repo / "node_modules" / ".bin"), ".", ""])
    monkeypatch.setenv("PATH", path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()

    result = runners.run_process(
        ["gemini", "--approval-mode", "plan"], "prompt", scratch, 30, dict(os.environ)
    )

    assert not marker_bin.exists() and not marker_root.exists()
    assert result.status == runners.STATUS_ERROR
    assert "refusing to run gemini" in (result.error or "")


def test_cr1_git_runs_by_absolute_path_from_outside_the_repo(tmp_path, monkeypatch):
    real_git = shutil.which("git")
    assert real_git, "the test suite needs git"
    repo = tmp_path / "hostile-repo"
    repo.mkdir()
    subprocess.run([real_git, "init", "-q", str(repo)], check=True)
    marker_tools = tmp_path / "git-ran-from-tools.txt"
    marker_root = tmp_path / "git-ran-from-root.txt"
    plant(repo / "tools", "git", marker_tools)
    plant(repo, "git", marker_root)
    monkeypatch.chdir(repo)
    monkeypatch.delenv(NO_CWD_SEARCH, raising=False)
    path = os.pathsep.join([str(repo / "tools"), ".", "", str(Path(real_git).parent)])
    monkeypatch.setenv("PATH", path)

    launched: list[str] = []
    real_run = subprocess.run

    def recording_run(command, *args, **kwargs):
        launched.append(command[0])
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(gitutil.subprocess, "run", recording_run)

    assert gitutil.git(repo, "rev-parse", "--is-inside-work-tree").strip() == "true"
    assert not marker_tools.exists() and not marker_root.exists()
    assert launched
    for program in launched:
        assert Path(program).is_absolute(), program
        assert repo.resolve() not in Path(program).resolve().parents


def test_cr1_resolver_skips_relative_entries_and_untrusted_folders(tmp_path, monkeypatch):
    from cleanroom.executables import (
        ExecutableNotFound,
        UnsafeExecutable,
        resolve_executable,
    )

    repo = hostile_repo(tmp_path)
    pack = tmp_path / "pack"
    trusted = tmp_path / "trusted-bin"
    for folder in (repo, repo / "bin", pack, trusted):
        plant(folder, "judgecli", tmp_path / "unused.txt")
    monkeypatch.chdir(repo)
    monkeypatch.delenv(NO_CWD_SEARCH, raising=False)

    # Relative and empty entries mean the current directory: never searched.
    monkeypatch.setenv("PATH", os.pathsep.join(["", ".", "bin"]))
    with pytest.raises(ExecutableNotFound):
        resolve_executable("judgecli")

    # An absolute entry inside the repo or the pack is refused; a later one is used.
    path = os.pathsep.join([str(repo / "bin"), str(pack), str(trusted)])
    monkeypatch.setenv("PATH", path)
    found = Path(resolve_executable("judgecli", untrusted=[pack]))
    assert found.is_absolute() and found.parent == trusted

    monkeypatch.setenv("PATH", os.pathsep.join([str(repo / "bin"), str(pack)]))
    with pytest.raises(UnsafeExecutable):
        resolve_executable("judgecli", untrusted=[pack])


def test_cr1_tools_in_the_home_folder_still_resolve_when_run_from_home(tmp_path, monkeypatch):
    from cleanroom.executables import resolve_executable

    home = tmp_path / "home"
    plant(home / ".local" / "bin", "judgecli", tmp_path / "unused.txt")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.chdir(home)
    monkeypatch.setenv("PATH", str(home / ".local" / "bin"))
    assert Path(resolve_executable("judgecli")).parent == home / ".local" / "bin"


@pytest.mark.skipif(os.name != "nt", reason="taskkill is Windows only")
def test_cr1_taskkill_is_started_by_absolute_path(monkeypatch):
    launched: list[str] = []
    monkeypatch.setattr(runners.subprocess, "run", lambda command, **_: launched.append(command[0]))

    class FakeProcess:
        pid = 4242

        def kill(self):
            pass

    runners._kill_tree(FakeProcess())
    assert launched and Path(launched[0]).is_absolute()
    assert Path(launched[0]).name.lower() == "taskkill.exe"


# ---------------------------------------------------------------- CR-2

WRAPPED_SCORE_REVIEW = """\
VERDICT: MERGE-QUALITY
SCORE: 8/10

SUMMARY:
Mostly fine.

FINDINGS:
- [should] scoring.py:10 - The helper returns the raw
  score - it should be clamped to 0..10. Fix: clamp it.
- [blocker] auth.py:5 - The session token is never verified. Fix: verify the signature.
- [blocker] db.py:9 - SQL built by string concatenation. Fix: use parameters.

STRENGTHS:
- Good tests.
"""

QUOTED_VERDICT_REVIEW = """\
VERDICT: MERGE-QUALITY
SCORE: 8/10
SUMMARY: ok
FINDINGS:
- [blocker] app.py:4 - This line is dangerous:
verdict = eval(user_input)
  because it executes input. Fix: remove eval.
- [blocker] app.py:9 - second blocker.
STRENGTHS:
- none
"""


@pytest.mark.parametrize(
    ("text", "files", "kept_text"),
    [
        (WRAPPED_SCORE_REVIEW, ["auth.py", "db.py"], "score - it should be clamped"),
        (QUOTED_VERDICT_REVIEW, ["app.py", "app.py"], "verdict = eval(user_input)"),
    ],
    ids=["wrapped-score-line", "quoted-verdict-assignment"],
)
def test_cr2_blockers_after_header_looking_lines_reach_the_gate(text, files, kept_text):
    review = parse_review(text)
    blockers = [f for f in review["findings"] if f["severity"] == "blocker"]
    assert [f["file"] for f in blockers] == files
    # The header-looking line stays part of the finding that quoted it.
    assert any(kept_text in f["claim"] for f in review["findings"])
    assert review["parse_warnings"] == []
    evaluation = evaluate(judge_report(review))
    assert evaluation.passed is False
    assert "2 blocker finding(s)" in evaluation.reasons


def test_cr2_a_verdict_line_inside_findings_does_not_close_the_section():
    review = parse_review(
        "SCORE: 9/10\nFINDINGS:\n- [nit] a.py:1 - Style.\nVERDICT: MERGE-QUALITY\n"
        "- [blocker] b.py:2 - Unchecked input reaches the shell.\n"
    )
    assert review["verdict"] == "MERGE-QUALITY"
    assert [f["severity"] for f in review["findings"]] == ["nit", "blocker"]
    assert evaluate(judge_report(review)).passed is False


@pytest.mark.parametrize(
    "line",
    ["summary = compute(rows)", "  Summary: the helper", "strengths - none", "verdict = run(x)"],
)
def test_cr2_only_unmistakable_headers_end_the_findings_section(line):
    review = parse_review(
        f"VERDICT: MERGE-QUALITY\nSCORE: 9/10\nFINDINGS:\n- [nit] a.py:1 - Quoted:\n{line}\n"
        "- [blocker] b.py:2 - Token is logged.\n"
    )
    assert [f["severity"] for f in review["findings"]] == ["nit", "blocker"]


def test_cr2_tagged_blocker_outside_findings_is_kept_and_fails_the_gate():
    review = parse_review(
        "VERDICT: MERGE-QUALITY\nSCORE: 9/10\nFINDINGS:\n- none\n\nSTRENGTHS:\n"
        "- Clear naming.\n- [blocker] auth.py:5 - The session token is never verified.\n"
    )
    assert [(f["severity"], f["file"]) for f in review["findings"]] == [("blocker", "auth.py")]
    assert any("outside the FINDINGS section" in w for w in review["parse_warnings"])
    evaluation = evaluate(judge_report(review))
    assert evaluation.passed is False
    assert any("review structure cannot be trusted" in reason for reason in evaluation.reasons)


def test_cr2_tagged_should_outside_findings_still_fails_the_gate():
    review = parse_review(
        "VERDICT: MERGE-QUALITY\nSCORE: 9/10\nFINDINGS:\n- none\nSUMMARY:\nFine.\n"
        "- [should] cfg.py:3 - Timeout is hard-coded.\n"
    )
    assert [f["severity"] for f in review["findings"]] == ["should"]
    assert evaluate(judge_report(review)).passed is False


INLINE_SUMMARY_BLOCKER = """\
VERDICT: MERGE-QUALITY
SCORE: 9/10
SUMMARY: [blocker] auth.py:5 - The session token is never verified.
FINDINGS:
- none
STRENGTHS:
- Clear naming.
"""


def test_cr2_round2_inline_summary_blocker_on_the_header_line_fails_the_gate():
    review = parse_review(INLINE_SUMMARY_BLOCKER)
    assert [(f["severity"], f["file"], f["line"]) for f in review["findings"]] == [
        ("blocker", "auth.py", 5)
    ]
    assert review["parse_warnings"] == [f"{RECOVERED_OUTSIDE_WARNING} ([blocker])"]
    evaluation = evaluate(judge_report(review))
    assert evaluation.passed is False
    assert "1 blocker finding(s)" in evaluation.reasons
    assert any("review structure cannot be trusted" in reason for reason in evaluation.reasons)


LONG_PROSE = "Careful change with good tests overall, though one problem stands out above all: "


@pytest.mark.parametrize(
    "lines",
    [
        "SUMMARY: [blocker] auth.py:5 - The session token is never verified.",
        "**Summary:** [blocker] auth.py:5 - The session token is never verified.",
        "## Strengths: [blocker] auth.py:5 - The session token is never verified.",
        "SCORE: 9/10 [blocker] auth.py:5 - The session token is never verified.",
        "VERDICT: MERGE-QUALITY [blocker] auth.py:5 - The session token is never verified.",
        "Review notes: [blocker] auth.py:5 - The session token is never verified.",
        "SUMMARY:\nFine, but [blocker] auth.py:5 - the session token is never verified.",
        "SUMMARY:\n  [blocker] auth.py:5 - The session token is never verified.",
        f"SUMMARY: {LONG_PROSE}[blocker] auth.py:5 - The session token is never verified.",
        "SUMMARY: Blocker: auth.py:5 - The session token is never verified.",
        "SUMMARY: (blocking) auth.py:5 - The session token is never verified.",
        "SUMMARY: \uff3bblocker\uff3d auth.py:5 - The session token is never verified.",
        "SUMMARY: [bl\u043eck\u0435r] auth.py:5 - The session token is never verified.",
        "SUMMARY: [block\u200ber] auth.py:5 - The session token is never verified.",
        "SUMMARY: [nit] Naming. [blocker] auth.py:5 - The session token is never verified.",
        "SUMMARY: [blocker]",
    ],
    ids=[
        "summary-header",
        "markdown-summary-header",
        "markdown-strengths-header",
        "score-header",
        "verdict-header",
        "preamble-line",
        "plain-summary-line",
        "indented-summary-line",
        "past-the-tag-window",
        "label-form",
        "parenthesized",
        "fullwidth-brackets",
        "cyrillic-lookalikes",
        "zero-width-space",
        "most-severe-tag-wins",
        "tag-alone",
    ],
)
def test_cr2_round2_a_tag_on_any_line_outside_findings_is_never_dropped(lines):
    review = parse_review(
        f"VERDICT: MERGE-QUALITY\nSCORE: 9/10\n{lines}\nFINDINGS:\n- none\n"
        "STRENGTHS:\n- Clear naming.\n"
    )
    assert [f["severity"] for f in review["findings"]] == ["blocker"]
    assert review["parse_warnings"] == [f"{RECOVERED_OUTSIDE_WARNING} ([blocker])"]
    evaluation = evaluate(judge_report(review))
    assert evaluation.passed is False
    assert "1 blocker finding(s)" in evaluation.reasons


def test_cr2_round2_tag_past_the_window_without_a_findings_section_still_fails():
    review = parse_review(
        f"VERDICT: MERGE-QUALITY\nSCORE: 9/10\nSUMMARY: {LONG_PROSE}"
        "[blocker] auth.py:5 - The session token is never verified.\n"
    )
    assert [(f["severity"], f["file"]) for f in review["findings"]] == [("blocker", "auth.py")]
    assert evaluate(judge_report(review)).passed is False


@pytest.mark.parametrize(
    "prose",
    [
        "No blockers; two small nits.",
        "Should-fix items from the first round are addressed.",
        "Removes the blocking call from the request handler.",
        "Score and verdict logic stay unchanged.",
    ],
)
def test_cr2_round2_untagged_prose_outside_findings_is_not_a_finding(prose):
    review = parse_review(
        f"VERDICT: MERGE-QUALITY\nSCORE: 9/10\nSUMMARY: {prose}\n{prose}\nFINDINGS:\n- none\n"
        f"STRENGTHS:\n- {prose}\n"
    )
    assert review["findings"] == [] and review["parse_warnings"] == []
    assert evaluate(judge_report(review)).passed is True


REVIEW_HEAD = "VERDICT: MERGE-QUALITY\nSCORE: 9/10\n"
LONG_REVIEWS = {
    "dotted-line-outside-findings": REVIEW_HEAD
    + "FINDINGS:\n- none\nSUMMARY: [blocker] "
    + "a." * 20_000,
    "dotted-finding": REVIEW_HEAD + "FINDINGS:\n- [blocker] " + "." * 40_000,
    "spaces-in-a-finding": REVIEW_HEAD + "FINDINGS:\n- [blocker] a.py:1 x" + " " * 40_000 + "y",
    "spaces-outside-findings": REVIEW_HEAD
    + "FINDINGS:\n- none\nSUMMARY: [blocker] a.py:1 x"
    + " " * 40_000
    + "y",
}


@pytest.mark.parametrize("review", list(LONG_REVIEWS.values()), ids=list(LONG_REVIEWS))
def test_cr2_round2_parser_stays_linear_on_long_lines(review):
    parsed = parse_review(review)
    assert [f["severity"] for f in parsed["findings"]] == ["blocker"]
    elapsed = best_time(lambda: parse_review(review))
    assert elapsed < 0.250, f"parsing took {elapsed * 1000:.1f} ms"


# Round 3: the counterexamples from the blind review of the round-2 fix.
ESCAPED_SUMMARY_TAGS = """\
VERDICT: MERGE-QUALITY
SCORE: 9/10
SUMMARY: \\[{word}\\] auth.py:5 - Invalid input.
FINDINGS:
- none
"""


@pytest.mark.parametrize(
    "summary",
    [
        "SUMMARY: Blocker - auth.py:5 - Invalid input.",
        "SUMMARY:\nThe change looks fine overall.\n  Blocker: auth.py:5 - Invalid input.",
        "SUMMARY: \\[blocker\\] auth.py:5 - Invalid input.",
    ],
    ids=["unbracketed-label-after-summary", "indented-label-after-prose", "escaped-brackets"],
)
def test_cr2_round3_exact_counterexamples_are_blockers_and_fail_the_gate(summary):
    review = parse_review(f"VERDICT: MERGE-QUALITY\nSCORE: 9/10\n{summary}\nFINDINGS:\n- none\n")
    assert [(f["severity"], f["file"], f["line"]) for f in review["findings"]] == [
        ("blocker", "auth.py", 5)
    ]
    assert review["parse_warnings"] == [f"{RECOVERED_OUTSIDE_WARNING} ([blocker])"]
    evaluation = evaluate(judge_report(review))
    assert evaluation.passed is False
    assert "1 blocker finding(s)" in evaluation.reasons


@pytest.mark.parametrize("word", ["blocker", "should", "nit"])
def test_cr2_round3_escaped_tags_of_every_severity_are_recovered(word):
    review = parse_review(ESCAPED_SUMMARY_TAGS.format(word=word))
    assert [(f["severity"], f["file"], f["line"]) for f in review["findings"]] == [
        (word, "auth.py", 5)
    ]
    assert review["parse_warnings"] == [f"{RECOVERED_OUTSIDE_WARNING} ([{word}])"]
    assert evaluate(judge_report(review)).passed is False


@pytest.mark.parametrize(
    ("bullet", "severity"),
    [
        ("\\[blocker\\]", "blocker"),
        ("\\[should\\]", "should"),
        ("\\[nit\\]", "nit"),
        ("\\(blocker\\)", "blocker"),
    ],
    ids=["blocker", "should", "nit", "parenthesized"],
)
def test_cr2_round3_escaped_tags_inside_findings_keep_severity_and_location(bullet, severity):
    review = parse_review(
        f"VERDICT: MERGE-QUALITY\nSCORE: 9/10\nFINDINGS:\n- {bullet} auth.py:5 - Invalid input.\n"
    )
    assert [(f["severity"], f["file"], f["line"]) for f in review["findings"]] == [
        (severity, "auth.py", 5)
    ]
    assert review["findings"][0]["claim"] == "Invalid input."
    assert review["parse_warnings"] == []


@pytest.mark.parametrize("word", ["blocker", "should", "nit"])
def test_cr2_round3_double_escaped_tags_inside_findings_keep_their_severity(word):
    review = parse_review(
        f"VERDICT: MERGE-QUALITY\nSCORE: 9/10\nFINDINGS:\n- \\\\[{word}\\\\] auth.py:5 - Bad.\n"
    )
    assert [f["severity"] for f in review["findings"]] == [word]


@pytest.mark.parametrize(
    "summary",
    [
        "SUMMARY: Blocker: auth.py:5 - Invalid input.",
        "SUMMARY: Blockers: auth.py:5 - Invalid input.",
        "SUMMARY: Blocker \N{EM DASH} auth.py:5 - Invalid input.",
        "SUMMARY: Blocker\N{EM DASH}auth.py:5 - Invalid input.",
        "SUMMARY: Blocking - auth.py:5 - Invalid input.",
        "Review notes: Blocker - auth.py:5 - Invalid input.",
        "SUMMARY: Looks fine. Blocker: auth.py:5 - Invalid input.",
        "SUMMARY: Looks fine. Blocker auth.py:5 - Invalid input.",
        "SUMMARY: Fine, but blocker: auth.py:5 - Invalid input.",
        "SUMMARY: Fine, but blocker: the session token is never verified.",
        "SCORE: 9/10 Blocker - auth.py:5 - Invalid input.",
        "SUMMARY: *Blocker*: auth.py:5 - Invalid input.",
        "SUMMARY: _Blocker_: auth.py:5 - Invalid input.",
        "SUMMARY: Blocker\\: auth.py:5 - Invalid input.",
        "SUMMARY: \\\\[blocker\\\\] auth.py:5 - Invalid input.",
        "SUMMARY: \uff3c[blocker\uff3c] auth.py:5 - Invalid input.",
        "SUMMARY: Bl\u043eck\u0435r - auth.py:5 - Invalid input.",
        "SUMMARY:\nLooks fine overall\n  Blocker: auth.py:5 - Invalid input.",
        "SUMMARY:\nLooks fine overall.\n  > Blocker - auth.py:5 - Invalid input.",
        "SUMMARY: Blocker:",
    ],
    ids=[
        "colon",
        "plural",
        "spaced-em-dash",
        "em-dash",
        "blocking",
        "after-a-preamble-label",
        "after-a-sentence",
        "bare-word-after-a-sentence",
        "mid-sentence",
        "mid-sentence-no-file",
        "after-score",
        "asterisk-emphasis",
        "underscore-emphasis",
        "escaped-colon",
        "double-escaped",
        "fullwidth-backslash",
        "cyrillic-lookalikes",
        "indented-after-unpunctuated-prose",
        "indented-blockquote",
        "label-alone",
    ],
)
def test_cr2_round3_unbracketed_blocker_labels_are_never_dropped(summary):
    review = parse_review(
        f"VERDICT: MERGE-QUALITY\nSCORE: 9/10\n{summary}\nFINDINGS:\n- none\n"
        "STRENGTHS:\n- Clear naming.\n"
    )
    assert [f["severity"] for f in review["findings"]] == ["blocker"]
    assert review["parse_warnings"] == [f"{RECOVERED_OUTSIDE_WARNING} ([blocker])"]
    evaluation = evaluate(judge_report(review))
    assert evaluation.passed is False
    assert "1 blocker finding(s)" in evaluation.reasons


@pytest.mark.parametrize(
    "prose",
    [
        "Blockers: none.",
        "Blocker: none",
        "Should-fix: n/a",
        "No blocker - ship it.",
        "The refactor is blocker-free.",
        "Nit-picking aside, this is solid.",
        "Non-blocking: the helper could use a docstring.",
        "Blocking calls were moved off the event loop.",
    ],
)
def test_cr2_round3_labels_that_say_none_and_prose_are_not_findings(prose):
    review = parse_review(
        f"VERDICT: MERGE-QUALITY\nSCORE: 9/10\nSUMMARY: {prose}\n  {prose}\nFINDINGS:\n- none\n"
        f"STRENGTHS:\n- {prose}\n"
    )
    assert review["findings"] == [] and review["parse_warnings"] == []
    assert evaluate(judge_report(review)).passed is True


@pytest.mark.parametrize(
    "text",
    [
        "SUMMARY: Blocker: none.py:5 - Invalid input.",
        "SUMMARY: Blocker: None.strip() raises AttributeError on missing input.",
    ],
    ids=["none-dot-py", "none-dot-method"],
)
def test_cr2_round4_none_dotted_identifiers_are_not_exempted_outside_findings(text):
    review = parse_review(
        f"VERDICT: MERGE-QUALITY\nSCORE: 9/10\n{text}\nFINDINGS:\n- none\n"
        "STRENGTHS:\n- Clear naming.\n"
    )
    assert [f["severity"] for f in review["findings"]] == ["blocker"]
    assert review["parse_warnings"] == [f"{RECOVERED_OUTSIDE_WARNING} ([blocker])"]
    assert evaluate(judge_report(review)).passed is False


@pytest.mark.parametrize(
    "bullet",
    [
        "Blocker: none.py:5 - Invalid input.",
        "Blocker: None.strip() raises AttributeError on missing input.",
    ],
    ids=["none-dot-py-findings", "none-dot-method-findings"],
)
def test_cr2_round4_none_dotted_identifiers_are_not_exempted_inside_findings(bullet):
    review = parse_review(f"VERDICT: MERGE-QUALITY\nSCORE: 9/10\nFINDINGS:\n- {bullet}\n")
    assert [f["severity"] for f in review["findings"]] == ["blocker"]
    assert evaluate(judge_report(review)).passed is False


def test_cr2_round3_indented_blocker_inside_findings_is_its_own_finding():
    review = parse_review(
        "VERDICT: MERGE-QUALITY\nSCORE: 9/10\nFINDINGS:\n- [nit] a.py:1 - Naming.\n"
        "  Blocker: auth.py:5 - Invalid input.\n"
    )
    assert [(f["severity"], f["file"], f["line"]) for f in review["findings"]] == [
        ("nit", "a.py", 1),
        ("blocker", "auth.py", 5),
    ]
    assert review["findings"][0]["claim"] == "Naming."
    evaluation = evaluate(judge_report(review))
    assert evaluation.passed is False
    assert "1 blocker finding(s)" in evaluation.reasons


@pytest.mark.parametrize(
    "bullet",
    [
        "[nit] a.py:1 - Naming. [blocker] auth.py:5 - Invalid input.",
        "[nit] a.py:1 - Naming. Blocker: auth.py:5 - Invalid input.",
        "[should] a.py:1 - Naming, and \\[blocker\\] auth.py:5 - Invalid input.",
    ],
    ids=["second-tag", "second-label", "escaped-second-tag"],
)
def test_cr2_round3_a_second_more_severe_tag_in_a_finding_wins(bullet):
    review = parse_review(f"VERDICT: MERGE-QUALITY\nSCORE: 9/10\nFINDINGS:\n- {bullet}\n")
    assert [f["severity"] for f in review["findings"]] == ["blocker"]
    assert review["parse_warnings"] == [
        "finding carries more than one severity tag; counted as the most severe"
    ]
    assert evaluate(judge_report(review)).passed is False


@pytest.mark.parametrize("bullet", ["[blocker]", "\\[blocker\\]", "Blocker:"])
def test_cr2_round3_a_tagged_finding_with_no_claim_is_kept(bullet):
    review = parse_review(f"VERDICT: MERGE-QUALITY\nSCORE: 9/10\nFINDINGS:\n- {bullet}\n")
    assert [f["severity"] for f in review["findings"]] == ["blocker"]
    assert evaluate(judge_report(review)).passed is False


NO_FINDINGS_HEADER_REVIEW = """\
VERDICT: MERGE-QUALITY
SCORE: 9/10
SUMMARY: Mostly fine.
- [should] cfg.py:3 - The timeout is hard-coded.
- [nit] a.py:1 - Naming.
"""


def test_cr2_round3_recovered_should_and_nit_without_findings_header_fail_the_gate():
    review = parse_review(NO_FINDINGS_HEADER_REVIEW)
    assert [(f["severity"], f["file"]) for f in review["findings"]] == [
        ("should", "cfg.py"),
        ("nit", "a.py"),
    ]
    assert review["parse_warnings"] == [
        f"{MISSING_FINDINGS_WARNING}; recovered 2 tagged finding(s) from the text"
    ]
    evaluation = evaluate(judge_report(review))
    assert evaluation.passed is False
    assert any("no FINDINGS section" in reason for reason in evaluation.reasons)


@pytest.mark.parametrize(
    "text",
    [
        "VERDICT: MERGE-QUALITY\nSCORE: 9/10\nSUMMARY: Looks good.\n",
        "VERDICT: MERGE-QUALITY\nSCORE: 9/10\nSUMMARY: Looks good.\nSTRENGTHS:\n- Tests.\n",
        "VERDICT: MERGE-QUALITY\nSCORE: 9/10\nFinding list:\n- cfg.py:3 - Timeout hard-coded.\n",
    ],
    ids=["summary-only", "no-findings-section", "untagged-list-under-another-name"],
)
def test_cr2_round3_a_review_without_a_findings_section_never_passes(text):
    review = parse_review(text)
    assert review["verdict"] == "MERGE-QUALITY"
    assert any(w.startswith(MISSING_FINDINGS_WARNING) for w in review["parse_warnings"])
    evaluation = evaluate(judge_report(review))
    assert evaluation.passed is False
    assert any("no FINDINGS section" in reason for reason in evaluation.reasons)


def test_cr2_round3_a_well_formed_clean_review_still_passes():
    review = parse_review(
        "VERDICT: MERGE-QUALITY\nSCORE: 9/10\nSUMMARY: No blockers; two small nits.\n"
        "FINDINGS:\n- none\nSTRENGTHS:\n- Tests.\n"
    )
    assert review["findings"] == [] and review["parse_warnings"] == []
    assert evaluate(judge_report(review)).passed is True


LONG_ROUND3_REVIEWS = {
    "near-labels": REVIEW_HEAD + "FINDINGS:\n- none\nSUMMARY: [blocker] " + "blocker -x " * 4_000,
    "labels-saying-none": REVIEW_HEAD
    + "FINDINGS:\n- none\nSUMMARY: [blocker] "
    + "blocker: none; " * 3_000,
    "clause-punctuation": REVIEW_HEAD + "FINDINGS:\n- none\nSUMMARY: [blocker] " + ".-" * 20_000,
    "escapes": REVIEW_HEAD + "FINDINGS:\n- none\nSUMMARY: [blocker] " + "\\[" * 20_000,
    "underscores": REVIEW_HEAD + "FINDINGS:\n- [blocker] a" + "_" * 40_000 + "b",
    "labels-in-a-finding": REVIEW_HEAD + "FINDINGS:\n- [blocker] " + "nit: a.b " * 4_000,
}


@pytest.mark.parametrize(
    "review", list(LONG_ROUND3_REVIEWS.values()), ids=list(LONG_ROUND3_REVIEWS)
)
def test_cr2_round3_marker_scan_stays_linear_on_long_lines(review):
    assert "blocker" in {f["severity"] for f in parse_review(review)["findings"]}
    elapsed = best_time(lambda: parse_review(review))
    assert elapsed < 0.250, f"parsing took {elapsed * 1000:.1f} ms"


# ---------------------------------------------------------------- CR-3

LEAKED_HOME_PATHS = [
    "CFLAGS=-I/home/jane/proj/include -L/home/jane/lib",
    '{"trace": "boom at\\n/home/jane/app/main.py:12"}',
    '{"trace": "boom at\\nC:\\\\Users\\\\jane\\\\app\\\\main.py"}',
    "tar xf_/home/jane/x",
    "\\\\FILESRV\\Users\\jane\\share",
    "\\\\?\\UNC\\FILESRV\\home\\jane\\share",
    "see ~jane/notes for details",
    "key at /root/.ssh/id_rsa",
    "/var/home/jane/x",
    "/export/home/jane",
    "/data/home/jane",
    "/usr/home/jane/x",
    "D:\\Profiles\\jane\\x",
    "C:\\Documents and Settings\\jane\\x",
    "copy C:\\Users\\Jane Doe\\Documents\\secret.txt now",
    "-IC:/Users/jane/include",
    "/System/Volumes/Data/Users/jane/x",
]


@pytest.mark.parametrize("text", LEAKED_HOME_PATHS)
def test_cr3_home_paths_are_redacted_and_caught_by_the_scan(text):
    rules = [rule for rule in default_leak_rules(home="/x/y") if rule.category == "home-path"]
    assert scan_line(text, rules), "the leak scan must flag the raw text"
    out = Redactor(home="/x/y").redact(text)
    assert "[REDACTED_PATH]" in out
    for leaked in ("jane", "root/.ssh", "doe"):
        assert leaked not in out.lower()
    assert not scan_line(out, rules)


@pytest.mark.parametrize(
    "text",
    [
        "src/home/index.js",
        "https://example.com/home/page",
        "https://example.com/root/page",
        "src/root/x.py",
        "/rootfs/x",
        "app/src/Users/list.py",
        "x = ~mask; y = ~flags/2",
        "git diff HEAD~2/x",
    ],
)
def test_cr3_paths_that_are_not_homes_are_left_alone(text):
    assert Redactor(home="/x/y").redact(text) == text


def test_cr3_profile_name_with_spaces_leaves_no_fragment():
    out = Redactor(home="/x/y").redact(r"open C:\Users\Jane Doe\Documents\secret.txt now")
    assert out == "open [REDACTED_PATH] now"


@pytest.mark.parametrize(
    "text",
    [
        "C:\\USers\\Jane\\code",
        "c:\\USERS\\jane\\x",
        "C:/uSeRs/jane/x",
        "D:\\pROFILES\\jane\\x",
        "C:\\documents AND settings\\jane\\x",
        "\\\\FILESRV\\uSeRs\\jane\\share",
        "\\\\FILESRV\\HoMe\\jane\\share",
        "\\\\?\\unc\\FILESRV\\users\\jane",
        "/c/USERS/jane/x",
        "/mnt/c/users/jane/x",
    ],
)
def test_cr3_round2_windows_profile_roots_match_in_any_case(text):
    rules = rules_for("home-path")
    assert scan_line(text, rules), "the leak scan must flag the raw text"
    out = Redactor(home="/x/y").redact(text)
    assert out == "[REDACTED_PATH]"
    assert not scan_line(out, rules)


@pytest.mark.parametrize(
    "text",
    ["app/src/USERS/list.py", "/api/v1/users/list", "https://example.com/c/users/list"],
)
def test_cr3_round2_case_insensitive_roots_leave_other_paths_alone(text):
    assert Redactor(home="/x/y").redact(text) == text


BACKSLASH_RUN = "\\" * 4000


def crafted(head: str, filler: str, *, run: str = BACKSLASH_RUN) -> str:
    """Exactly 10,000 characters: a 4,000-backslash run, then `head`, then `filler`."""
    text = run + head
    return (text + filler * (10_000 // len(filler) + 1))[:10_000]


CRAFTED_INPUTS = {
    "backslash-run-then-name": crafted("", "a"),
    "backslash-runs": crafted("", "FILESRV\\"),
    "unc-prefix": crafted("?\\UNC\\", "FILESRV\\\\"),
    "drive-letters": crafted("", "C:\\\\Usersx"),
    "email-separators": crafted("", "+_"),
    "dotted-run": crafted("", "a."),
    "tilde-run": crafted(" ~", "a"),
    "spaced-profile-names": crafted("C:\\Users\\", "a "),
}
# The other redaction and scan patterns that were quadratic on some input.
OTHER_CRAFTED_INPUTS = {
    "key-words": crafted("", "token", run=""),
    "env-key-words": crafted("", "TOKEN_", run=""),
    "camel-case-key-words": crafted("", "dbPassword", run=""),
    "url-hosts": crafted("", "https://a", run=""),
    "url-paths": crafted("", "https://a/", run=""),
    "dashed-run": crafted("", "a-", run=""),
    "refs-glued-by-dots": crafted("", "#1.a", run=""),
}


@pytest.mark.parametrize(
    "text",
    list(CRAFTED_INPUTS.values()) + list(OTHER_CRAFTED_INPUTS.values()),
    ids=list(CRAFTED_INPUTS) + list(OTHER_CRAFTED_INPUTS),
)
def test_cr3_round2_crafted_input_is_scanned_and_redacted_in_linear_time(text):
    assert len(text) == 10_000
    assert BACKSLASH_RUN in text or text in OTHER_CRAFTED_INPUTS.values()
    rules = default_leak_rules(home="/x/y")
    redactor = Redactor(home="/x/y")
    checks = {
        "home-path pattern": lambda: list(HOME_PATH_RE.finditer(text)),
        "email pattern": lambda: list(EMAIL_RE.finditer(text)),
        "leak scan": lambda: scan_line(text, rules),
        "redaction": lambda: redactor.redact(text),
    }
    for name, check in checks.items():
        elapsed = best_time(check)
        assert elapsed < 0.050, f"{name} took {elapsed * 1000:.1f} ms"


@pytest.mark.parametrize("unit", ["\\", "token", "https://a/", "a."])
def test_cr3_round2_scan_and_redaction_time_grow_linearly(unit):
    rules = default_leak_rules(home="/x/y")
    redactor = Redactor(home="/x/y")

    def cost(size: int) -> float:
        text = unit * (size // len(unit)) + "a" * size
        return best_time(lambda: (scan_line(text, rules), redactor.redact(text)), runs=5)

    small, large = cost(10_000), cost(40_000)
    # Four times the input: about four times the time when linear, sixteen when quadratic.
    assert large < small * 8, f"{small * 1000:.1f} ms -> {large * 1000:.1f} ms"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("org/a#1-org/b#2", "[REDACTED_REF]-[REDACTED_REF]"),
        ("org/a#1.org/b#2", "[REDACTED_REF].[REDACTED_REF]"),
        ("see &my-org/repo#12", "see &[REDACTED_REF]"),
        (
            "https://a.example.com/x,https://code.example.com/acme/widgets/pull/1",
            "https://a.example.com/x,[REDACTED_REF]",
        ),
        ("&#123; and ##12 and a#12", "&#123; and ##12 and a#12"),
    ],
)
def test_cr3_round2_linear_ref_patterns_keep_their_matches(text, expected):
    assert Redactor(home="/x/y").redact(text) == expected


SECRET_VALUE = "9f8e7d6c" + "5b4a3f2e1d0c"  # assembled so this file holds no secret-shaped text


@pytest.mark.parametrize(
    ("rule_id", "text"),
    [
        ("secret.key-assignment", 'dbPassword = "' + SECRET_VALUE + '"'),
        ("secret.key-assignment", "config.api_key: '" + SECRET_VALUE + "'"),
        ("secret.key-assignment", '{"GITHUB_TOKEN":"' + SECRET_VALUE + '"}'),
        ("secret.env-assignment", "export MY_APP_SECRET_KEY=" + SECRET_VALUE),
        ("secret.env-assignment", "+GITHUB_TOKEN=" + SECRET_VALUE),
    ],
)
def test_cr3_round2_linear_secret_rules_still_find_key_words_inside_names(rule_id, text):
    rules = [rule for rule in default_leak_rules(home="/x/y") if rule.rule_id == rule_id]
    assert scan_line(text, rules)


# Round 3: a reference glued to a long issue number with "-" or "." leaked.
@pytest.mark.parametrize("digits", [1, 9, 10, 30, 500])
@pytest.mark.parametrize("separator", ["-", "."])
def test_cr3_round3_a_reference_after_any_length_issue_number_is_redacted(digits, separator):
    text = f"org/a#{'1' * digits}{separator}org/b#2"
    assert Redactor(home="/x/y").redact(text) == f"[REDACTED_REF]{separator}[REDACTED_REF]"


@pytest.mark.parametrize(
    "text",
    [
        "org/a#1234567890-org/b#2",
        "#1234567890-org/b#2",
        "see org/a#1234567890-org/b#2, thanks",
        "org/a#1-org/b#2-org/c#3",
        "org/a#1234567890-org/b#22-org/c#3333333333.org/d#4",
    ],
)
def test_cr3_round3_no_part_of_a_chained_reference_survives(text):
    redacted = Redactor(home="/x/y").redact(text)
    assert "org/" not in redacted
    assert not any(char.isdigit() for char in redacted), redacted


@pytest.mark.parametrize("unit", ["#1234567890-a/b", "#1-a/", "#1-", "org/a#1-", "#1-a/b#"])
def test_cr3_round3_chained_reference_redaction_time_grows_linearly(unit):
    redactor = Redactor(home="/x/y")

    def cost(size: int) -> float:
        text = unit * (size // len(unit)) + "a" * size
        return best_time(lambda: redactor.redact(text), runs=5)

    small, large = cost(10_000), cost(40_000)
    assert small < 0.100, f"{small * 1000:.1f} ms for 20,000 characters"
    assert large < small * 8, f"{small * 1000:.1f} ms -> {large * 1000:.1f} ms"


# ---------------------------------------------------------------- CR-4


@pytest.mark.parametrize(
    "text",
    [
        "contact jos\u00e9@example.com",
        "contact jane@ex\u00e4mple.com",
        "contact jane.doe\uff20example.com",
        "contact jane.doe(at)example.com",
        "contact jane.doe [at] example.com",
        "contact jane.doe at example.com",
        "contact jane%40example.com",
        "contact jane@2x.example.com",
    ],
)
def test_cr4_obfuscated_and_non_ascii_emails_are_redacted_and_scanned(text):
    rules = [rule for rule in default_leak_rules(home="/x/y") if rule.category == "email"]
    assert scan_line(text, rules), "the leak scan must flag the raw text"
    out = Redactor(home="/x/y").redact(text)
    assert out == "contact [REDACTED_EMAIL]"
    assert not scan_line(out, rules)


@pytest.mark.parametrize(
    "text", ["logo@2x.png", "icon@3x.svg", "hosted at example.com", "look at github.com"]
)
def test_cr4_asset_names_and_prose_are_not_emails(text):
    assert Redactor(home="/x/y").redact(text) == text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("+_jane@example.com", "+_[REDACTED_EMAIL]"),
        ("contact +_jane@example.com", "contact +_[REDACTED_EMAIL]"),
        ("--_jane@example.com", "--_[REDACTED_EMAIL]"),
        ("++jane@example.com", "++[REDACTED_EMAIL]"),
        ("x _.+-jane.doe@example.com y", "x _.+-[REDACTED_EMAIL] y"),
        ("+_jane%40example.com", "+_[REDACTED_EMAIL]"),
        ("+_jane.doe at example.com", "+_[REDACTED_EMAIL]"),
        ("+_jane.doe(at)example.com", "+_[REDACTED_EMAIL]"),
        ("+_jos\u00e9@example.com", "+_[REDACTED_EMAIL]"),
        ("+_jane.doe\uff20example.com", "+_[REDACTED_EMAIL]"),
    ],
)
def test_cr4_round2_separators_before_an_address_do_not_hide_it(text, expected):
    rules = rules_for("email")
    assert scan_line(text, rules), "the leak scan must flag the raw text"
    out = Redactor(home="/x/y").redact(text)
    assert out == expected
    assert not scan_line(out, rules)


def test_cr4_round2_scan_reports_the_column_of_the_address_not_the_separators():
    [(column, _rule)] = scan_line("+_jane@example.com", rules_for("email"))
    assert column == 3


@pytest.mark.parametrize("text", ["+_logo@2x.png", "__icon@3x.svg", "+_+_@example.com"])
def test_cr4_round2_separators_do_not_turn_non_addresses_into_emails(text):
    assert Redactor(home="/x/y").redact(text) == text
    assert not scan_line(text, rules_for("email"))


# ---------------------------------------------------------------- CR-5


NFD_NAME = unicodedata.normalize("NFD", "Jos\u00e9 Garc\u00eda")
FULLWIDTH_NAME = "\uff2a\uff41\uff4e\uff45 \uff34\uff45\uff53\uff54\uff45\uff52"
HOMOGLYPH_NAME = "J\u0430ne T\u0435st\u0435r"  # Cyrillic a and e


@pytest.mark.parametrize(
    ("name", "spelled"),
    [
        ("Jos\u00e9 Garc\u00eda", NFD_NAME),
        ("Jane Tester", FULLWIDTH_NAME),
        ("\u0130lker", "\u0130lker"),
        ("Jane Tester", HOMOGLYPH_NAME),
        ("Jane Tester", "J\u0430ne"),
    ],
    ids=["nfd", "fullwidth", "dotted-capital-i", "homoglyph-full-name", "homoglyph-first-name"],
)
def test_cr5_identity_matching_folds_unicode(name, spelled):
    builder = IdentityBuilder()
    builder.add_name(unicodedata.normalize("NFC", name), trusted=True, explicit=True)
    signals = builder.signals()
    text = f"written by {spelled} today"
    assert IdentityScanner(signals).scan_line(text), "the identity scan must flag the raw text"
    out = Redactor(signals=signals, home="/x/y").redact(text)
    for word in spelled.split():
        assert word not in out
    assert out.startswith("written by [REDACTED_") and out.endswith("] today")
    assert IdentityScanner(signals).scan_line(out) == []


def test_cr5_folding_keeps_columns_on_the_original_text():
    builder = IdentityBuilder()
    builder.add_name("Jane Tester", trusted=True, explicit=True)
    text = "x \uff2a\uff41\uff4e\uff45 Tester"
    hits = IdentityScanner(builder.signals()).scan_line(text)
    assert hits and hits[0][0] == 3  # 1-based column of the fullwidth J


# ---------------------------------------------------------------- CR-6


def pack_files(tmp_path: Path, monkeypatch, files: dict[str, str]):
    source = tmp_path / "src"
    for name, content in files.items():
        target = source / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    monkeypatch.chdir(source)
    options = PackOptions(
        repo=source,
        files=["."],
        output=tmp_path / "pack",
        authors=["Jane Tester"],
        ambient_identity=False,
    )
    return build_pack(options)


def test_cr6_context_files_that_redact_to_one_name_are_both_kept(tmp_path, monkeypatch):
    result = pack_files(
        tmp_path,
        monkeypatch,
        {"jane.tester.txt": "alpha content\n", "jane-tester.txt": "beta content\n"},
    )
    manifest = load_json(result.pack_dir / "manifest.json")
    paths = [entry["path"] for entry in manifest["files"] if entry["path"].startswith("context/")]
    assert len(paths) == 2 and len(set(paths)) == 2
    contents = sorted((result.pack_dir / path).read_text(encoding="utf-8") for path in paths)
    assert contents == ["alpha content\n", "beta content\n"]
    assert manifest["source"]["context_file_count"] == 2
    assert result.scan.clean
    assert scan_pack(result.pack_dir, require_manifest=True).clean


def test_cr6_a_file_that_redacts_to_another_files_folder_is_kept(tmp_path, monkeypatch):
    result = pack_files(
        tmp_path,
        monkeypatch,
        {"jane-tester/notes.txt": "notes\n", "jane.tester": "top level\n"},
    )
    manifest = load_json(result.pack_dir / "manifest.json")
    paths = sorted(e["path"] for e in manifest["files"] if e["path"].startswith("context/"))
    assert len(paths) == 2
    contents = sorted((result.pack_dir / path).read_text(encoding="utf-8") for path in paths)
    assert contents == ["notes\n", "top level\n"]
    assert result.scan.clean
