"""The offline demo shown in README.md and docs/assets/cleanroom-preview.png.

It needs no network, no model, no git, and no API keys. `run_demo` writes the
three input files into an empty directory, runs each command with the given
`cleanroom` executable, and checks every exit code. wheel_smoke.py runs it
against a freshly installed wheel, and docs/assets/render_preview.py renders
its real output. tests/test_release_tooling.py checks that README.md shows the same
commands and files.
"""

from __future__ import annotations

import json
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path

NOTES = """\
# Upload retry notes

Owner: Jane Tester <jane.tester@example.com>
Repro logs live in /home/jane/upload-svc/logs.
Tracked in #482.
"""

# A fake GitHub token, built at run time so no token-shaped string sits in
# the repository. README.md builds it the same way with this exact command.
CONFIG_COMMAND = """python3 -c 'print("token = \\"ghp_" + "a1B2" * 9 + "\\"")' > config.py"""
CONFIG = 'token = "ghp_' + "a1B2" * 9 + '"\n'

MOCK_CONFIG = {
    "mock:strict": {
        "verdict": "REQUEST-CHANGES",
        "score": 4,
        "findings": [
            {
                "severity": "blocker",
                "file": "context/notes.md",
                "line": 4,
                "claim": "Log location is hard-coded.",
                "fix": "Read it from config.",
            }
        ],
    }
}
MOCK_JSON = json.dumps(MOCK_CONFIG) + "\n"


@dataclass(frozen=True)
class Step:
    command: str  # exactly as a person types it; the first word is `cat` or `cleanroom`
    expected_exit: int
    comment: str = ""  # shown above the command in README.md and the preview
    shown: bool = True  # included in the rendered preview


STEPS = (
    Step("cat notes.md", 0, "A note with a name, an email, a home path, and an issue number."),
    Step(
        'cleanroom pack --files notes.md config.py --author "Jane Tester" --output pack-leaky',
        1,
        "1. A pack that still holds a token is refused (exit 1).",
    ),
    Step(
        'cleanroom pack --files notes.md --author "Jane Tester" --output pack',
        0,
        "2. Without the token, the pack is written and leak-checked.",
    ),
    Step(
        "cat pack/context/notes.md",
        0,
        "The name, email, path, and issue number are now placeholders.",
    ),
    Step(
        "cleanroom verify-pack pack",
        0,
        "Scan the pack again and compare it with its manifest checksums.",
        shown=False,
    ),
    Step(
        "cleanroom run --pack pack --judges claude --rubric pr --author-vendor anthropic",
        1,
        "3. A judge from the author's vendor is refused before it starts (exit 1).",
    ),
    Step(
        "cleanroom run --pack pack --judges mock:a,mock:strict --rubric pr"
        " --author-vendor anthropic --mock-config mock.json --output report.json",
        0,
        "4. Two offline mock judges review the pack. mock:strict reports a blocker.",
    ),
    Step("cleanroom gate --report report.json", 1, "The gate fails on the blocker (exit 1)."),
)


@dataclass(frozen=True)
class Result:
    step: Step
    exit_code: int
    output: str  # stdout and stderr, interleaved as the terminal shows them


def write_inputs(workdir: Path) -> None:
    (workdir / "notes.md").write_text(NOTES, encoding="utf-8", newline="\n")
    (workdir / "config.py").write_text(CONFIG, encoding="utf-8", newline="\n")
    (workdir / "mock.json").write_text(MOCK_JSON, encoding="utf-8", newline="\n")


def run_demo(cleanroom: Path, workdir: Path, env: dict[str, str] | None = None) -> list[Result]:
    """Run every step in `workdir` and raise AssertionError on an unexpected exit code."""
    write_inputs(workdir)
    results = []
    for step in STEPS:
        program, *args = shlex.split(step.command)
        if program == "cat":
            (name,) = args
            text = (workdir / name).read_text(encoding="utf-8")
            results.append(Result(step, 0, text))
            continue
        assert program == "cleanroom", step.command
        proc = subprocess.run(
            [str(cleanroom), *args],
            cwd=workdir,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            timeout=120,
            check=False,
        )
        if proc.returncode != step.expected_exit:
            raise AssertionError(
                f"{step.command!r} exited {proc.returncode}, expected {step.expected_exit}\n"
                f"{proc.stdout}"
            )
        results.append(Result(step, proc.returncode, proc.stdout))
    check_redaction(workdir)
    return results


def check_redaction(workdir: Path) -> None:
    """The clean pack must hold placeholders and none of the original values."""
    redacted = (workdir / "pack" / "context" / "notes.md").read_text(encoding="utf-8")
    for placeholder in ("[REDACTED_AUTHOR]", "[REDACTED_EMAIL]", "[REDACTED_PATH]"):
        assert placeholder in redacted, placeholder
    assert "[REDACTED_REF]" in redacted
    for original in ("Jane", "Tester", "jane.tester", "/home/jane", "#482"):
        assert original not in redacted, original
