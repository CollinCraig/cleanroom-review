"""Rubric discovery: built-in set, precedence, `rubrics list`, and `rubrics show`."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from cleanroom import rubrics
from cleanroom.parser import OUTPUT_FORMAT, SEVERITIES, VERDICTS, parse_review

BUILTIN = ["ardupilot", "pcb", "pr", "security", "writing-voice"]


def write_rubric(directory: Path, name: str, summary: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.md"
    path.write_text(f"# {name}\n\n{summary}\n\nVERDICT: x\n", encoding="utf-8")
    return path


@pytest.fixture
def project(tmp_path, monkeypatch) -> Path:
    """An empty project directory used as the working directory."""
    work = tmp_path / "project"
    work.mkdir()
    monkeypatch.chdir(work)
    return work


def user_rubrics_dir() -> Path:
    return Path(os.environ["XDG_CONFIG_HOME"]) / "cleanroom" / "rubrics"


def listing(cli, *flags) -> dict[str, dict]:
    code, stdout, _ = cli("rubrics", "list", "--json", *flags)
    assert code == 0
    return {entry["name"]: entry for entry in json.loads(stdout)["data"]["rubrics"]}


def test_five_builtin_rubrics_are_found(project, cli):
    found = listing(cli)
    assert sorted(found) == BUILTIN
    assert all(entry["source"] == "builtin" for entry in found.values())
    assert all(len(entry["summary"]) > 20 for entry in found.values())


def test_list_prints_name_source_and_summary(project, cli):
    code, stdout, _ = cli("rubrics", "list")
    assert code == 0
    lines = stdout.splitlines()
    assert lines[0].split() == ["NAME", "SOURCE", "SUMMARY"]
    assert [line.split()[0] for line in lines[1:]] == BUILTIN
    assert all(line.split()[1] == "builtin" for line in lines[1:])
    pr_line = next(line for line in lines if line.startswith("pr "))
    assert "Judge whether this change is correct, complete, and honest" in pr_line


@pytest.mark.parametrize("name", BUILTIN)
def test_each_builtin_rubric_ends_with_the_parser_output_format(name):
    text = (rubrics.builtin_dir() / f"{name}.md").read_text(encoding="utf-8")
    assert text.startswith("# ")
    tail = text[text.index("## Output format") :]
    assert OUTPUT_FORMAT.strip() in tail
    assert text.rstrip().endswith("- Write `- none` under `FINDINGS:` if you have no findings.")
    assert all(verdict in tail for verdict in VERDICTS)
    assert all(f"[{severity}]" in tail for severity in SEVERITIES)
    # the example block in the rubric is itself parseable in the expected shape
    example = parse_review(tail.split("```")[1])
    assert [finding["severity"] for finding in example["findings"]] == list(SEVERITIES)


def test_show_prints_the_rubric_markdown(project, cli):
    code, stdout, _ = cli("rubrics", "show", "security")
    assert code == 0
    assert stdout == (rubrics.builtin_dir() / "security.md").read_text(encoding="utf-8")
    assert stdout.startswith("# Defensive security review\n")


def test_show_unknown_rubric_exits_2_and_lists_what_exists(project, cli):
    code, _, stderr = cli("rubrics", "show", "nope")
    assert code == 2
    assert "unknown rubric 'nope'" in stderr and "writing-voice" in stderr
    assert cli("rubrics", "show", "missing/file.md")[0] == 2


def test_rubrics_without_an_action_prints_help_and_exits_2(cli):
    code, _, stderr = cli("rubrics")
    assert code == 2 and "list" in stderr and "show" in stderr


def test_discovery_precedence_dir_then_project_then_user_then_builtin(project, tmp_path, cli):
    write_rubric(user_rubrics_dir(), "pr", "User override of pr.")
    write_rubric(user_rubrics_dir(), "team", "User-level team rubric.")
    write_rubric(user_rubrics_dir(), "mine", "Only in the user directory.")
    found = listing(cli)
    assert (found["pr"]["source"], found["pr"]["summary"]) == ("user", "User override of pr.")
    assert found["team"]["source"] == "user" and found["mine"]["source"] == "user"
    assert found["security"]["source"] == "builtin"

    write_rubric(project / "rubrics", "pr", "Project override of pr.")
    write_rubric(project / "rubrics", "team", "Project-level team rubric.")
    found = listing(cli)
    assert (found["pr"]["source"], found["pr"]["summary"]) == ("project", "Project override of pr.")
    assert found["team"]["summary"] == "Project-level team rubric."
    assert found["mine"]["source"] == "user"

    extra = tmp_path / "extra"
    write_rubric(extra, "pr", "Explicit directory override of pr.")
    found = listing(cli, "--rubrics-dir", extra)
    assert (found["pr"]["source"], found["pr"]["summary"]) == (
        "dir",
        "Explicit directory override of pr.",
    )
    assert found["team"]["source"] == "project"
    assert sorted(found) == sorted([*BUILTIN, "mine", "team"])

    code, stdout, _ = cli("rubrics", "show", "pr", "--rubrics-dir", extra)
    assert code == 0 and "Explicit directory override of pr." in stdout
    code, stdout, _ = cli("rubrics", "show", "pr")
    assert code == 0 and "Project override of pr." in stdout


def test_explicit_file_path_beats_every_named_source(project, tmp_path):
    write_rubric(project / "rubrics", "pr", "Project override of pr.")
    explicit = write_rubric(tmp_path / "elsewhere", "pr", "Explicit file.")
    resolved = rubrics.resolve(str(explicit))
    assert (resolved.source, resolved.path) == ("file", explicit)
    assert rubrics.resolve("pr").source == "project"
    # a bare file in the working directory is also an explicit path
    (project / "pr").write_text("# Bare\n\nBare file named like a rubric.\n", encoding="utf-8")
    assert rubrics.resolve("pr").source == "file"


def test_user_directory_falls_back_to_dot_config(project, tmp_path, monkeypatch):
    monkeypatch.delenv("XDG_CONFIG_HOME")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "fakehome"))
    assert rubrics.user_dir() == tmp_path / "fakehome" / ".config" / "cleanroom" / "rubrics"
    write_rubric(rubrics.user_dir(), "homegrown", "From the home directory.")
    assert {r.name: r.source for r in rubrics.discover()}["homegrown"] == "user"


def test_run_uses_project_rubric_and_explicit_path(project, pack_dir, tmp_path, cli):
    write_rubric(project / "rubrics", "house", "House rules.")
    assert cli("run", "--pack", pack_dir, "--judges", "mock", "--rubric", "house")[0] == 0
    report = json.loads((pack_dir / "cleanroom-report.json").read_text(encoding="utf-8"))
    assert report["rubric"] == {"name": "house", "source": "project"}

    explicit = write_rubric(tmp_path / "elsewhere", "custom", "Explicit.")
    assert cli("run", "--pack", pack_dir, "--judges", "mock", "--rubric", explicit)[0] == 0
    report = json.loads((pack_dir / "cleanroom-report.json").read_text(encoding="utf-8"))
    assert report["rubric"] == {"name": "custom", "source": "file"}


def test_missing_rubrics_dir_is_a_usage_error(project, tmp_path, cli):
    assert cli("rubrics", "list", "--rubrics-dir", tmp_path / "nope")[0] == 2
