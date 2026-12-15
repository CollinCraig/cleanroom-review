"""End-to-end runs through real subprocesses: `python -m cleanroom` and the installed script."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from cleanroom import __version__
from conftest import AUTHOR, BRANCH, read_pack_text


def installed_script() -> str | None:
    """The `cleanroom` console script that belongs to this interpreter, if installed."""
    scripts = Path(sys.executable).parent
    for name in ("cleanroom.exe", "cleanroom"):
        if (scripts / name).is_file():
            return str(scripts / name)
    return shutil.which("cleanroom")


MODULE = [sys.executable, "-m", "cleanroom"]


def invoke(command: list[str], *args: object, cwd: Path, env: dict | None = None):
    return subprocess.run(
        [*command, *(str(arg) for arg in args)],
        cwd=cwd,
        env={**os.environ, **(env or {})},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )


@pytest.fixture(params=["module", "script"])
def command(request) -> list[str]:
    if request.param == "module":
        return MODULE
    script = installed_script()
    if script is None:
        pytest.skip("the cleanroom console script is not installed in this environment")
    return [script]


def test_version_and_help(command, tmp_path):
    version = invoke(command, "--version", cwd=tmp_path)
    assert version.returncode == 0
    assert version.stdout.strip() == f"cleanroom {__version__}"
    help_text = invoke(command, "--help", cwd=tmp_path)
    assert help_text.returncode == 0
    for word in ("pack", "verify-pack", "run", "gate", "rubrics", "Exit codes"):
        assert word in help_text.stdout
    for sub in ("pack", "verify-pack", "run", "gate"):
        assert invoke(command, sub, "--help", cwd=tmp_path).returncode == 0
    assert invoke(command, cwd=tmp_path).returncode == 2
    assert invoke(command, "bogus", cwd=tmp_path).returncode == 2


def test_builtin_rubrics_resolve_from_any_working_directory(command, tmp_path):
    result = invoke(command, "rubrics", "list", "--json", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    rubrics = json.loads(result.stdout)["data"]["rubrics"]
    names = {entry["name"]: entry["source"] for entry in rubrics}
    assert names == dict.fromkeys(
        ["ardupilot", "pcb", "pr", "security", "writing-voice"], "builtin"
    )


def test_pack_run_gate_pipeline_passes(command, git_repo, tmp_path):
    pack = tmp_path / "pack"
    packed = invoke(
        command, "pack", "main..HEAD", "--output", pack, "--title", "Calc", cwd=git_repo
    )
    assert packed.returncode == 0, packed.stderr
    assert "leak check: clean" in packed.stdout
    text = read_pack_text(pack)
    assert AUTHOR not in text and BRANCH not in text and "@example" not in text

    assert invoke(command, "verify-pack", pack, cwd=tmp_path).returncode == 0

    ran = invoke(
        command,
        "run",
        "--pack",
        pack,
        "--judges",
        "mock:a,mock:b",
        "--rubric",
        "pr",
        "--author-vendor",
        "anthropic",
        cwd=tmp_path,
    )
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout == ""
    assert "mock:a (mock): ok, MERGE-QUALITY, 8/10" in ran.stderr
    report = pack / "cleanroom-report.json"
    assert len(json.loads(report.read_text(encoding="utf-8"))["judges"]) == 2

    gated = invoke(command, "gate", "--report", report, "--format", "both", cwd=tmp_path)
    assert gated.returncode == 0, gated.stdout
    assert gated.stdout.startswith("cleanroom gate: PASS")
    assert "# Cleanroom scorecard: PASS" in gated.stdout


def test_pipeline_fails_the_gate_on_blockers_and_broken_judges(command, git_repo, tmp_path):
    pack = tmp_path / "pack"
    assert invoke(command, "pack", "--staged", cwd=git_repo).returncode == 2  # nothing staged
    assert invoke(command, "pack", "HEAD~1..HEAD", "--output", pack, cwd=git_repo).returncode == 0
    config = {
        "mock:strict": {
            "verdict": "REQUEST-CHANGES",
            "score": 3,
            "findings": [
                {"severity": "blocker", "file": "calc.py", "line": 4, "claim": "Untested."}
            ],
        },
        "mock:echo": {
            "findings": [
                {"severity": "should", "file": "calc.py", "line": 4, "claim": "Same spot."}
            ]
        },
        "mock:down": {"error": "no backend"},
    }
    ran = invoke(
        command,
        "run",
        "--pack",
        pack,
        "--judges",
        "mock:strict,mock:echo,mock:down",
        "--rubric",
        "security",
        cwd=tmp_path,
        env={"CLEANROOM_MOCK_CONFIG": json.dumps(config)},
    )
    assert ran.returncode == 1
    report = pack / "cleanroom-report.json"
    gated = invoke(command, "gate", "--report", report, cwd=tmp_path)
    assert gated.returncode == 1
    assert gated.stdout.startswith("cleanroom gate: FAIL")
    assert "[blocker] calc.py:4  (mock:echo, mock:strict)" in gated.stdout
    assert "FAIL: mock:strict: verdict REQUEST-CHANGES" in gated.stdout
    assert "FAIL: mock:down: judge did not complete, status error (no backend)" in gated.stdout
    assert "FAIL: 1 blocker finding(s)" in gated.stdout


def test_same_vendor_is_blocked_end_to_end(command, pack_dir, tmp_path):
    blocked = invoke(
        command,
        "run",
        "--pack",
        pack_dir,
        "--judges",
        "claude",
        "--rubric",
        "pr",
        "--author-vendor",
        "anthropic",
        cwd=tmp_path,
    )
    assert blocked.returncode == 1
    assert "vendor rotation violated" in blocked.stderr
    assert not (pack_dir / "cleanroom-report.json").exists()


def test_verify_pack_catches_a_leak_end_to_end(command, pack_dir, tmp_path):
    (pack_dir / "context").mkdir()
    (pack_dir / "context" / "oops.txt").write_text("call sam@example.com\n", encoding="utf-8")
    result = invoke(command, "verify-pack", pack_dir, "--json", cwd=tmp_path)
    assert result.returncode == 1
    payload = json.loads(result.stdout)["data"]
    assert payload["findings"] == [
        {
            "file": "context/oops.txt",
            "line": 1,
            "column": 6,
            "category": "email",
            "rule": "email.address",
        }
    ]
    assert "sam@" not in result.stdout
