"""Regression tests for the security audit findings CR-1 to CR-6.

Each test reproduces one finding with the input from the audit and fails on the
code as it was before the fix. Names in paths use the placeholder users the
repository self-scan allows.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import unicodedata
from pathlib import Path

import pytest

from cleanroom import gitutil, runners
from cleanroom.cli import main
from cleanroom.gate import evaluate
from cleanroom.identity import IdentityBuilder, IdentityScanner
from cleanroom.pack import PackOptions, build_pack
from cleanroom.parser import parse_review
from cleanroom.patterns import default_leak_rules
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
