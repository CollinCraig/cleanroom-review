"""`cleanroom run`: rotation, isolation, adapters, parallelism, and failure handling."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

from cleanroom.errors import CleanroomError
from cleanroom.run import OPENER, compose_prompt
from cleanroom.runners import split_command
from cleanroom.vendors import enforce_rotation, parse_judges
from conftest import load_json

FAKE_JUDGE = '''\
"""A stand-in model CLI used to test custom command templates."""
import os
import sys
import time
from pathlib import Path

mode, prompt_file, pack_dir, scratch_dir, rubric = sys.argv[1:6]
prompt = Path(prompt_file).read_text(encoding="utf-8")
stdin_prompt = sys.stdin.read()
if mode == "sleep":
    time.sleep(30)
if mode == "crash":
    print("model backend unavailable", file=sys.stderr)
    sys.exit(3)
if mode == "silent":
    sys.exit(0)
if mode == "litter":
    Path("judge-notes.txt").write_text("left behind", encoding="utf-8")
    os.makedirs("cache/deep")
outside = Path(scratch_dir).resolve() not in Path(prompt_file).resolve().parents
facts = [
    f"cwd_is_scratch={Path.cwd().resolve() == Path(scratch_dir).resolve()}",
    f"cwd_entries={len(os.listdir('.')) if mode != 'litter' else 'n/a'}",
    f"prompt_writable={os.access(prompt_file, os.W_OK)}",
    f"prompt_outside_scratch={outside}",
    f"stdin_matches={stdin_prompt == prompt}",
    f"has_opener={'independent reviewer performing a cold review' in prompt}",
    f"has_rubric={'# Pull request review' in prompt and Path(rubric).is_file()}",
    f"has_pack={'# Review pack:' in prompt and (Path(pack_dir) / 'manifest.json').is_file()}",
]
print("VERDICT: REQUEST-CHANGES")
print("SCORE: 6.5/10")
print("SUMMARY:")
print(" ".join(facts))
print("FINDINGS:")
print("- [should] calc.py:4 - Needs a test. Fix: add one.")
print("STRENGTHS:")
print("- Small diff.")
'''


def run_args(pack_dir, *extra):
    return ("run", "--pack", pack_dir, "--rubric", "pr", *extra)


def custom_cmd(tmp_path, name: str, mode: str) -> str:
    script = tmp_path / "fake_judge.py"
    script.write_text(FAKE_JUDGE, encoding="utf-8")
    return (
        f'{name}="{sys.executable}" "{script}" {mode} '
        "{prompt_file} {pack_dir} {scratch_dir} {rubric}"
    )


def report_of(pack_dir) -> dict:
    return load_json(pack_dir / "cleanroom-report.json")


def judge(report: dict, name: str) -> dict:
    return next(entry for entry in report["judges"] if entry["name"] == name)


# ---------------------------------------------------------------- vendors


def test_canonical_vendor_mapping():
    judges, warnings = parse_judges("claude,codex,gemini,mock")
    assert [(j.name, j.adapter, j.vendor) for j in judges] == [
        ("claude", "claude", "anthropic"),
        ("codex", "codex", "openai"),
        ("gemini", "gemini", "google"),
        ("mock", "mock", "mock"),
    ]
    assert warnings == []


def test_custom_judges_declare_vendors_inline_or_by_flag():
    judges, warnings = parse_judges(
        "local@Meta, other, codex:deep",
        judge_vendors={"other": "mistral"},
        custom_cmds={"local": "llm {prompt_file}", "other": "llm2"},
        models={"codex:deep": "some-model"},
    )
    assert [(j.name, j.adapter, j.vendor, j.model) for j in judges] == [
        ("local", "custom", "meta", None),
        ("other", "custom", "mistral", None),
        ("codex:deep", "codex", "openai", "some-model"),
    ]
    assert warnings == []


@pytest.mark.parametrize(
    ("judges", "kwargs", "message"),
    [
        ("claude,claude", {}, "duplicate judge name"),
        ("mock:a,codex,mock:a", {}, "duplicate judge name"),
        ("llama", {}, "unknown judge"),
        ("", {}, "at least one judge"),
        ("bad name", {}, "invalid judge name"),
        ("mock@a b", {}, "invalid vendor"),
        ("mock@x", {"judge_vendors": {"mock": "y"}}, "two different vendors"),
        ("mock", {"models": {"codex": "m"}}, "not in --judges"),
        ("mock", {"custom_cmds": {"other": "cmd"}}, "not in --judges"),
    ],
)
def test_bad_judge_lists_are_rejected(judges, kwargs, message):
    with pytest.raises(CleanroomError, match=message) as excinfo:
        parse_judges(judges, **kwargs)
    assert excinfo.value.exit_code == 2


def test_shared_vendor_family_warns():
    _, warnings = parse_judges("claude,mine@anthropic,gemini", custom_cmds={"mine": "x"})
    assert len(warnings) == 1
    assert "claude, mine share vendor family 'anthropic'" in warnings[0]


def test_rotation_blocks_same_vendor_and_accepts_aliases():
    judges, _ = parse_judges("claude,codex")
    for author in ("anthropic", "Claude", "ANTHROPIC"):
        with pytest.raises(CleanroomError, match="vendor rotation violated") as excinfo:
            enforce_rotation(judges, author, allow_same_vendor=False)
        assert excinfo.value.exit_code == 1
    assert enforce_rotation(judges, "google", allow_same_vendor=False) == []
    assert not any(j.same_vendor for j in judges)


def test_rotation_allow_flag_marks_seats_and_warns():
    judges, _ = parse_judges("claude,codex")
    warnings = enforce_rotation(judges, "gpt", allow_same_vendor=True)
    assert [j.same_vendor for j in judges] == [False, True]
    assert len(warnings) == 1 and "--allow-same-vendor" in warnings[0] and "codex" in warnings[0]


def test_rotation_needs_a_vendor_for_every_judge():
    judges, warnings = parse_judges("local", custom_cmds={"local": "x"})
    assert "no declared vendor" in warnings[0]
    with pytest.raises(CleanroomError, match="has no vendor"):
        enforce_rotation(judges, "openai", allow_same_vendor=True)
    assert "not enforced" in enforce_rotation(judges, None, allow_same_vendor=False)[0]


def test_run_blocks_same_vendor_before_any_judge_runs(pack_dir, tmp_path, cli):
    scratch = tmp_path / "scratch"
    code, _, stderr = cli(
        *run_args(pack_dir, "--judges", "mock@anthropic,mock:b", "--author-vendor", "claude"),
        "--scratch-root",
        scratch,
    )
    assert code == 1
    assert "vendor rotation violated" in stderr and "mock" in stderr
    assert not (pack_dir / "cleanroom-report.json").exists()
    assert not scratch.exists() or not any(scratch.iterdir())


def test_run_allow_same_vendor_warns_and_flags_the_seat(pack_dir, cli):
    code, _, stderr = cli(
        *run_args(pack_dir, "--judges", "mock@anthropic,mock:b@openai"),
        "--author-vendor",
        "anthropic",
        "--allow-same-vendor",
    )
    assert code == 0
    assert "warning: --allow-same-vendor: judge(s) mock share the author's vendor" in stderr
    report = report_of(pack_dir)
    assert judge(report, "mock")["same_vendor"] is True
    assert judge(report, "mock:b")["same_vendor"] is False
    assert report["vendor_rotation"] == {
        "author_vendor": "anthropic",
        "enforced": True,
        "allow_same_vendor": True,
        "same_vendor_seats": ["mock"],
    }
    assert any("--allow-same-vendor" in warning for warning in report["warnings"])


def test_run_without_author_vendor_records_that_rotation_was_not_enforced(pack_dir, cli):
    code, _, stderr = cli(*run_args(pack_dir, "--judges", "mock"))
    assert code == 0
    assert "vendor rotation was not enforced" in stderr
    assert report_of(pack_dir)["vendor_rotation"]["enforced"] is False


# ---------------------------------------------------------------- pre-flight


def test_run_aborts_on_a_leaky_pack_before_invoking_judges(pack_dir, cli):
    (pack_dir / "artifact.md").write_text("mail dana@example.com\n", encoding="utf-8")
    code, _, stderr = cli(
        *run_args(pack_dir, "--judges", "mock"), "--mock-config", '{"mock": {"write_file": "x"}}'
    )
    assert code == 2  # an unusable pack is bad input, not a failed review
    assert "pre-flight leak check failed" in stderr and "no judge was run" in stderr
    assert "artifact.md:1:6: [email] email.address" in stderr
    assert "dana" not in stderr
    assert not (pack_dir / "cleanroom-report.json").exists()


def test_run_rejects_things_that_are_not_packs(tmp_path, cli):
    assert cli(*run_args(tmp_path / "missing", "--judges", "mock"))[0] == 2
    code, _, stderr = cli(*run_args(tmp_path, "--judges", "mock"))
    assert code == 2 and "not a cleanroom pack" in stderr


# ---------------------------------------------------------------- isolation


def test_clean_run_produces_an_honest_isolation_receipt(pack_dir, tmp_path, cli):
    scratch = tmp_path / "scratch"
    code, _, stderr = cli(*run_args(pack_dir, "--judges", "mock"), "--scratch-root", scratch)
    assert code == 0, stderr
    receipt = judge(report_of(pack_dir), "mock")["isolation_receipt"]
    assert receipt["scratch_id"].startswith("cleanroom-judge-")
    assert receipt == {
        "scope": "working-directory-only",
        "scratch_id": receipt["scratch_id"],
        "clean_before": True,
        "clean_after": True,
        "unexpected_files": [],
        "unexpected_file_count": 0,
        "kept": False,
    }
    assert list(scratch.iterdir()) == []  # scratch and staging directories were removed


def test_dirty_scratch_directory_is_detected_and_reported(pack_dir, tmp_path, cli):
    scratch = tmp_path / "scratch"
    config = {"mock:messy": {"write_file": "notes.txt"}}
    code, _, stderr = cli(
        *run_args(pack_dir, "--judges", "mock:clean,mock:messy"),
        "--scratch-root",
        scratch,
        "--mock-config",
        json.dumps(config),
    )
    assert code == 0
    assert "isolation DIRTY SCRATCH" in stderr
    report = report_of(pack_dir)
    messy = judge(report, "mock:messy")["isolation_receipt"]
    assert messy["clean_before"] is True and messy["clean_after"] is False
    assert messy["unexpected_files"] == ["notes.txt"] and messy["unexpected_file_count"] == 1
    assert messy["kept"] is False
    assert judge(report, "mock:clean")["isolation_receipt"]["clean_after"] is True
    assert list(scratch.iterdir()) == []


def test_keep_scratch_preserves_directories_and_says_so(pack_dir, tmp_path, cli):
    scratch = tmp_path / "scratch"
    code, _, stderr = cli(
        *run_args(pack_dir, "--judges", "mock"),
        "--scratch-root",
        scratch,
        "--keep-scratch",
        "--mock-config",
        '{"mock": {"write_file": "kept.txt"}}',
    )
    assert code == 0
    receipt = judge(report_of(pack_dir), "mock")["isolation_receipt"]
    assert receipt["kept"] is True and receipt["clean_after"] is False
    kept = [path for path in scratch.iterdir() if path.name.startswith("cleanroom-judge-")]
    assert [path.name for path in kept] == [receipt["scratch_id"]]
    assert (kept[0] / "kept.txt").is_file()
    assert "scratch directory kept at" in stderr


def test_scratch_directories_default_to_the_system_temp_dir(pack_dir, tmp_path, cli, monkeypatch):
    import tempfile

    fake_tmp = tmp_path / "systemp"
    fake_tmp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(fake_tmp))
    code, _, _ = cli(*run_args(pack_dir, "--judges", "mock"), "--keep-scratch")
    assert code == 0
    names = sorted(path.name for path in fake_tmp.iterdir())
    assert len(names) == 1 and names[0].startswith("cleanroom-judge-")


# ---------------------------------------------------------------- custom commands


def test_custom_command_template_runs_in_an_empty_scratch_dir(pack_dir, tmp_path, cli):
    code, _, stderr = cli(
        *run_args(pack_dir, "--judges", "local@meta"),
        "--custom-cmd",
        custom_cmd(tmp_path, "local", "review"),
        "--author-vendor",
        "openai",
        "--scratch-root",
        tmp_path / "scratch",
    )
    assert code == 0, stderr
    entry = judge(report_of(pack_dir), "local")
    assert (entry["adapter"], entry["vendor"], entry["status"]) == ("custom", "meta", "ok")
    assert entry["verdict"] == "REQUEST-CHANGES" and entry["score"] == 6.5
    assert entry["findings"][0]["file"] == "calc.py" and entry["findings"][0]["line"] == 4
    facts = dict(item.split("=") for item in entry["summary"].split())
    assert facts == {
        "cwd_is_scratch": "True",
        "cwd_entries": "0",
        "prompt_writable": "False",
        "prompt_outside_scratch": "True",
        "stdin_matches": "True",
        "has_opener": "True",
        "has_rubric": "True",
        "has_pack": "True",
    }
    assert entry["isolation_receipt"]["clean_after"] is True


def test_custom_command_that_writes_files_violates_isolation(pack_dir, tmp_path, cli):
    code, _, _ = cli(
        *run_args(pack_dir, "--judges", "local@meta"),
        "--custom-cmd",
        custom_cmd(tmp_path, "local", "litter"),
    )
    assert code == 0
    receipt = judge(report_of(pack_dir), "local")["isolation_receipt"]
    assert receipt["clean_after"] is False
    assert receipt["unexpected_files"] == ["cache", "cache/deep", "judge-notes.txt"]


def test_split_command_handles_quotes_and_placeholders():
    assert split_command('tool --flag "two words" {prompt_file}') == [
        "tool",
        "--flag",
        "two words",
        "{prompt_file}",
    ]


# ---------------------------------------------------------------- parallelism and failures


def test_parallel_judges_keep_order_and_do_not_wait_on_each_other(pack_dir, cli):
    config = {
        "*": {"sleep": 1.0},
        "mock:b": {"sleep": 1.0, "verdict": "REQUEST-CHANGES", "score": 4},
        "mock:c": {"sleep": 1.0, "verdict": "CLOSE-IT", "score": 1.5},
    }
    args = (
        *run_args(pack_dir, "--judges", "mock:a,mock:b,mock:c"),
        "--mock-config",
        json.dumps(config),
    )

    started = time.monotonic()
    assert cli(*args)[0] == 0
    parallel = time.monotonic() - started
    report = report_of(pack_dir)
    assert [(e["name"], e["verdict"], e["score"]) for e in report["judges"]] == [
        ("mock:a", "MERGE-QUALITY", 8),
        ("mock:b", "REQUEST-CHANGES", 4),
        ("mock:c", "CLOSE-IT", 1.5),
    ]
    assert report["execution"]["mode"] == "parallel"
    assert len({e["isolation_receipt"]["scratch_id"] for e in report["judges"]}) == 3

    started = time.monotonic()
    assert cli(*args, "--sequential")[0] == 0
    sequential = time.monotonic() - started
    assert report_of(pack_dir)["execution"]["mode"] == "sequential"
    assert sequential >= 3.0
    assert parallel < sequential - 1.0


def test_failed_and_timed_out_judges_are_recorded_never_substituted(pack_dir, tmp_path, cli):
    config = {
        "mock:down": {"error": "backend exploded", "exit_code": 7},
        "mock:slow": {"timeout": True},
        "mock:sleepy": {"sleep": 30},
    }
    code, _, stderr = cli(
        *run_args(
            pack_dir, "--judges", "mock:ok,mock:down,mock:slow,mock:sleepy,crash@meta,ghost@x"
        ),
        "--mock-config",
        json.dumps(config),
        "--custom-cmd",
        custom_cmd(tmp_path, "crash", "crash"),
        "--custom-cmd",
        "ghost=cleanroom-no-such-binary-anywhere {prompt_file}",
        "--timeout",
        "0.5",
    )
    assert code == 1
    report = report_of(pack_dir)
    statuses = {entry["name"]: entry["status"] for entry in report["judges"]}
    assert statuses == {
        "mock:ok": "ok",
        "mock:down": "error",
        "mock:slow": "timeout",
        "mock:sleepy": "timeout",
        "crash": "error",
        "ghost": "error",
    }
    assert len(report["judges"]) == 6  # every requested seat is present, none replaced
    for name in ("mock:down", "mock:slow", "mock:sleepy", "crash", "ghost"):
        entry = judge(report, name)
        assert entry["verdict"] is None and entry["score"] is None and entry["findings"] == []
        assert entry["error"]
    assert judge(report, "mock:down")["error"] == "backend exploded"
    assert judge(report, "mock:down")["exit_code"] == 7
    assert "timed out after 0.5s" in judge(report, "mock:slow")["error"]
    assert "exit code 3: model backend unavailable" in judge(report, "crash")["error"]
    assert "executable not found on PATH" in judge(report, "ghost")["error"]
    assert judge(report, "mock:ok")["verdict"] == "MERGE-QUALITY"
    assert "mock:down (mock): error (backend exploded)" in stderr


def test_real_process_timeout_kills_the_judge(pack_dir, tmp_path, cli):
    started = time.monotonic()
    code, _, _ = cli(
        *run_args(pack_dir, "--judges", "slow@meta"),
        "--custom-cmd",
        custom_cmd(tmp_path, "slow", "sleep"),
        "--timeout",
        "1.5",
    )
    assert code == 1
    assert time.monotonic() - started < 25
    entry = judge(report_of(pack_dir), "slow")
    assert entry["status"] == "timeout" and "timed out after 1.5s" in entry["error"]


def test_silent_judge_is_an_error_not_an_empty_review(pack_dir, tmp_path, cli):
    code, _, _ = cli(
        *run_args(pack_dir, "--judges", "quiet@meta"),
        "--custom-cmd",
        custom_cmd(tmp_path, "quiet", "silent"),
    )
    assert code == 1
    entry = judge(report_of(pack_dir), "quiet")
    assert entry["status"] == "error" and entry["error"] == "judge produced no output"


def test_missing_cli_for_builtin_adapters_is_an_error(pack_dir, tmp_path, cli, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    code, _, _ = cli(*run_args(pack_dir, "--judges", "claude,codex,gemini"), "--author-vendor", "x")
    assert code == 1
    report = report_of(pack_dir)
    assert [entry["vendor"] for entry in report["judges"]] == ["anthropic", "openai", "google"]
    for entry in report["judges"]:
        assert entry["status"] == "error"
        assert entry["error"] == f"executable not found on PATH: {entry['name']}"
        assert entry["isolation_receipt"]["clean_after"] is True


def test_unparseable_judge_output_keeps_status_ok_with_null_verdict(pack_dir, cli):
    config = {"mock": {"raw": "I think this is fine.\nPing me at zed@example.com"}}
    code, _, _ = cli(*run_args(pack_dir, "--judges", "mock"), "--mock-config", json.dumps(config))
    assert code == 0
    entry = judge(report_of(pack_dir), "mock")
    assert entry["status"] == "ok" and entry["verdict"] is None and entry["score"] is None
    assert len(entry["parse_warnings"]) == 3
    assert entry["raw_output"] == "I think this is fine.\nPing me at [REDACTED_EMAIL]"


# ---------------------------------------------------------------- report and options


def test_report_outputs_stdout_file_and_markdown(pack_dir, tmp_path, cli, monkeypatch):
    monkeypatch.chdir(tmp_path)  # no project-local ./rubrics, so "pr" is the built-in one
    out_json = tmp_path / "out" / "report.json"
    out_md = tmp_path / "out" / "scorecard.md"
    code, stdout, _ = cli(
        *run_args(pack_dir, "--judges", "mock"),
        "--stdout",
        "--output",
        out_json,
        "--markdown",
        out_md,
    )
    assert code == 0
    report = json.loads(stdout)
    assert report == load_json(out_json)
    assert not (pack_dir / "cleanroom-report.json").exists()
    assert report["schema"] == "cleanroom-report/1"
    assert report["rubric"] == {"name": "pr", "source": "builtin"}
    assert report["preflight"]["leak_check"] == "clean"
    assert out_md.read_text(encoding="utf-8").startswith("# Cleanroom scorecard: PASS")

    code, stdout, _ = cli(*run_args(pack_dir, "--judges", "mock"), "--stdout")
    assert code == 0 and json.loads(stdout)["judges"][0]["name"] == "mock"
    assert not (pack_dir / "cleanroom-report.json").exists()


def test_report_never_contains_local_paths(pack_dir, tmp_path, cli):
    code, _, _ = cli(
        *run_args(pack_dir, "--judges", "mock,local@meta"),
        "--custom-cmd",
        custom_cmd(tmp_path, "local", "review"),
        "--scratch-root",
        tmp_path / "scratch",
        "--keep-scratch",
    )
    assert code == 0
    text = (pack_dir / "cleanroom-report.json").read_text(encoding="utf-8")
    assert str(tmp_path) not in text and tmp_path.as_posix() not in text
    assert str(Path.home()) not in text and sys.executable not in text
    # a pack that already holds a report still verifies clean and can be re-run
    assert cli("verify-pack", pack_dir)[0] == 0
    assert cli(*run_args(pack_dir, "--judges", "mock"))[0] == 0


def test_mock_config_from_file_and_environment(pack_dir, tmp_path, cli, monkeypatch):
    config_file = tmp_path / "mock.json"
    config_file.write_text('{"*": {"verdict": "CLOSE-IT", "score": 2}}', encoding="utf-8")
    assert cli(*run_args(pack_dir, "--judges", "mock"), "--mock-config", config_file)[0] == 0
    assert judge(report_of(pack_dir), "mock")["verdict"] == "CLOSE-IT"

    monkeypatch.setenv("CLEANROOM_MOCK_CONFIG", '{"mock": {"verdict": "REQUEST-CHANGES"}}')
    assert cli(*run_args(pack_dir, "--judges", "mock"))[0] == 0
    assert judge(report_of(pack_dir), "mock")["verdict"] == "REQUEST-CHANGES"

    assert cli(*run_args(pack_dir, "--judges", "mock"), "--mock-config", "{broken")[0] == 2
    assert cli(*run_args(pack_dir, "--judges", "mock"), "--mock-config", "[1]")[0] == 2


def test_run_usage_errors_exit_2(pack_dir, cli):
    assert cli("run", "--pack", pack_dir, "--judges", "mock")[0] == 2  # --rubric is required
    assert cli(*run_args(pack_dir, "--judges", "mock,mock"))[0] == 2
    assert cli(*run_args(pack_dir, "--judges", "nope"))[0] == 2
    assert cli("run", "--pack", pack_dir, "--judges", "mock", "--rubric", "no-such-rubric")[0] == 2
    assert cli(*run_args(pack_dir, "--judges", "mock"), "--timeout", "0")[0] == 2
    assert cli(*run_args(pack_dir, "--judges", "mock"), "--model", "mock")[0] == 2
    assert cli(*run_args(pack_dir, "--judges", "mock"), "--model", "mock=bad id;rm")[0] == 2
    assert not (pack_dir / "cleanroom-report.json").exists()


def test_prompt_is_opener_then_rubric_then_pack():
    prompt = compose_prompt("# My rubric\n\nVERDICT: x", "# Review pack: T\n\nbody")
    assert prompt.startswith(OPENER)
    assert prompt.index("# My rubric") < prompt.index("# Review pack: T")
    assert prompt.count("VERDICT:") == 1
    bare = compose_prompt("# Rubric without a format", "pack")
    assert "## Output format" in bare and "VERDICT: MERGE-QUALITY | REQUEST-CHANGES" in bare
