"""Built-in claude, codex, and gemini adapters, driven against fake local executables.

No model is contacted. A stand-in program is placed on PATH under each CLI name; it
records how it was invoked and replies in the review format.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import pytest

from conftest import load_json

FAKE_CLI = '''\
"""Stand-in for a vendor CLI: record the invocation, then print a review."""
import json
import os
import sys
from pathlib import Path

tool = sys.argv[1]
args = sys.argv[2:]
record = {
    "args": args,
    "stdin": sys.stdin.read(),
    "cwd": os.getcwd(),
    "cwd_entries": os.listdir("."),
}
Path(os.environ["FAKE_CLI_LOG"], tool + ".json").write_text(json.dumps(record), encoding="utf-8")
finding = "- [nit] calc.py:1 - From " + tool
review = "\\n".join(["VERDICT: MERGE-QUALITY", "SCORE: 9/10", "FINDINGS:", finding, ""])
if tool == "codex":
    # codex prints progress on stdout and writes the answer to --output-last-message
    Path(args[args.index("--output-last-message") + 1]).write_text(review, encoding="utf-8")
    print("progress chatter that is not the review")
else:
    print(review)
'''


@pytest.fixture
def fake_clis(tmp_path, monkeypatch) -> Path:
    """Put fake `claude`, `codex`, and `gemini` executables first on PATH."""
    bin_dir = tmp_path / "bin"
    log_dir = tmp_path / "log"
    bin_dir.mkdir()
    log_dir.mkdir()
    script = bin_dir / "fake_cli.py"
    script.write_text(FAKE_CLI, encoding="utf-8")
    for tool in ("claude", "codex", "gemini"):
        if os.name == "nt":
            shim = bin_dir / f"{tool}.cmd"
            shim.write_text(f'@"{sys.executable}" "{script}" {tool} %*\r\n', encoding="utf-8")
        else:
            shim = bin_dir / tool
            shim.write_text(
                f'#!/bin/sh\nexec "{sys.executable}" "{script}" {tool} "$@"\n', encoding="utf-8"
            )
            shim.chmod(shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("FAKE_CLI_LOG", str(log_dir))
    return log_dir


def test_builtin_adapters_run_non_interactively_with_model_overrides(pack_dir, fake_clis, cli):
    code, _, stderr = cli(
        "run",
        "--pack",
        pack_dir,
        "--judges",
        "claude,codex,gemini",
        "--rubric",
        "pr",
        "--author-vendor",
        "meta",
        "--model",
        "claude=claude-test-model",
        "--model",
        "codex=codex-test-model",
        "--model",
        "gemini=gemini-test-model",
        "--judge-args",
        "claude=--effort high",
        "--pass-env",
        "FAKE_CLI_LOG",
    )
    assert code == 0, stderr
    report = load_json(pack_dir / "cleanroom-report.json")
    assert [
        (j["name"], j["vendor"], j["model"], j["status"], j["verdict"], j["score"])
        for j in report["judges"]
    ] == [
        ("claude", "anthropic", "claude-test-model", "ok", "MERGE-QUALITY", 9),
        ("codex", "openai", "codex-test-model", "ok", "MERGE-QUALITY", 9),
        ("gemini", "google", "gemini-test-model", "ok", "MERGE-QUALITY", 9),
    ]
    for judge in report["judges"]:
        assert judge["findings"][0]["claim"] == f"From {judge['name']}"
        assert judge["isolation_receipt"]["clean_after"] is True
    assert "progress chatter" not in report["judges"][1]["raw_output"]

    calls = {tool: load_json(fake_clis / f"{tool}.json") for tool in ("claude", "codex", "gemini")}
    for call in calls.values():
        # every judge got the same full prompt on stdin, in an empty scratch directory
        assert call["stdin"].startswith("You are an independent reviewer performing a cold review.")
        assert "# Pull request review" in call["stdin"] and "# Review pack:" in call["stdin"]
        assert call["cwd_entries"] == []
        assert Path(call["cwd"]).name.startswith("cleanroom-judge-")
    assert len({call["cwd"] for call in calls.values()}) == 3
    assert len({call["stdin"] for call in calls.values()}) == 1

    claude = calls["claude"]["args"]
    assert claude[0] == "-p"
    assert claude[claude.index("--model") + 1] == "claude-test-model"
    assert claude[-2:] == ["--effort", "high"]

    codex = calls["codex"]["args"]
    assert codex[0] == "exec" and codex[-1] == "-"
    assert codex[codex.index("--sandbox") + 1] == "read-only"
    assert codex[codex.index("--model") + 1] == "codex-test-model"
    last_message = Path(codex[codex.index("--output-last-message") + 1])
    assert Path(calls["codex"]["cwd"]) not in last_message.parents  # outside the scratch dir
    assert not last_message.exists()  # staging files are removed after the run

    gemini = calls["gemini"]["args"]
    assert gemini[gemini.index("--approval-mode") + 1] == "plan"
    assert gemini[gemini.index("--model") + 1] == "gemini-test-model"
    assert gemini[gemini.index("--prompt") + 1].startswith("Review the pack provided on stdin")


def test_adapters_without_model_override_pass_no_model_flag(pack_dir, fake_clis, cli):
    code, _, stderr = cli(
        "run",
        "--pack",
        pack_dir,
        "--judges",
        "codex,gemini",
        "--rubric",
        "pr",
        "--pass-env",
        "FAKE_CLI_LOG",
    )
    assert code == 0, stderr
    for tool in ("codex", "gemini"):
        assert "--model" not in load_json(fake_clis / f"{tool}.json")["args"]
    report = load_json(pack_dir / "cleanroom-report.json")
    assert all(judge["model"] is None for judge in report["judges"])
    assert json.dumps(report).count("cleanroom-judge-") == 2
