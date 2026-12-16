"""Command line interface for cleanroom-review.

Exit codes: 0 pass; 1 a check failed (leak, gate, judge); 2 bad input or an
unusable pack; 3 internal error. Every command accepts `--json`, which prints
one JSON envelope on stdout and moves all human-readable text to stderr.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from dataclasses import dataclass
from pathlib import Path

from cleanroom import __version__, gate, rubrics
from cleanroom.errors import (
    EXIT_CODE_HELP,
    EXIT_FAIL,
    EXIT_INTERNAL,
    EXIT_OK,
    EXIT_USAGE,
    CleanroomError,
)
from cleanroom.executables import harden_process_search
from cleanroom.identity import IdentityBuilder, IdentityScanner
from cleanroom.pack import PackOptions, build_pack
from cleanroom.patterns import custom_rules
from cleanroom.run import DEFAULT_REPORT_NAME, DEFAULT_TIMEOUT, RunOptions, execute, write_json
from cleanroom.runners import MOCK_CONFIG_ENV, load_mock_config, split_command, validate_model
from cleanroom.scan import scan_pack
from cleanroom.selftest import run_selftest
from cleanroom.vendors import parse_judges

_EPILOG = EXIT_CODE_HELP
_DEBUG_ENV = "CLEANROOM_DEBUG"
_COMMANDS = ("pack", "verify-pack", "run", "gate", "rubrics", "selftest")

_IDENTITY_HINT = (
    "  [identity] findings mean a name, email handle, or account taken from commit metadata\n"
    "  or this machine still appears in the pack. Values from commit metadata are never\n"
    "  replaced inside code. Pass --author NAME to redact a name everywhere,\n"
    "  --trust-commit-authors to do that for every commit author and email handle, or\n"
    "  --not-identity TOKEN for an ordinary word."
)


@dataclass
class Outcome:
    """What a command produced: an exit code, JSON data, and an error if it failed."""

    exit_code: int = EXIT_OK
    data: object = None
    error_code: str | None = None
    error_message: str | None = None


def _failed(data: object, code: str, message: str) -> Outcome:
    return Outcome(EXIT_FAIL, data, code, message)


def _say(args: argparse.Namespace, text: str = "", end: str = "\n") -> None:
    """Human-readable output: stdout normally, stderr when stdout carries JSON."""
    print(text, end=end, file=sys.stderr if args.json else sys.stdout)


def _pairs(items: list[str] | None, flag: str) -> dict[str, str]:
    """Parse repeatable NAME=VALUE options."""
    pairs: dict[str, str] = {}
    for item in items or []:
        name, separator, value = item.partition("=")
        name = name.strip()
        if not separator or not name or not value.strip():
            raise CleanroomError(f"{flag} expects NAME=VALUE, got {item!r}")
        if name in pairs:
            raise CleanroomError(f"{flag} given twice for {name!r}")
        pairs[name] = value.strip()
    return pairs


def _sha256_arg(value: str | None, flag: str) -> str | None:
    if value is None:
        return None
    value = value.strip().lower()
    if len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
        raise CleanroomError(f"{flag} expects a 64-character hex SHA-256")
    return value


# ---------------------------------------------------------------- pack


def cmd_pack(args: argparse.Namespace) -> Outcome:
    result = build_pack(
        PackOptions(
            repo=Path(args.repo),
            rev_range=args.rev_range,
            staged=args.staged,
            files=args.files or [],
            output=Path(args.output) if args.output else None,
            redact=args.redact or [],
            redact_regex=args.redact_regex or [],
            title=args.title,
            description=args.description,
            authors=args.author or [],
            not_identity=args.not_identity or [],
            trust_commit_authors=args.trust_commit_authors,
        )
    )
    manifest = result.manifest
    data = {
        "pack_dir": str(result.pack_dir),
        "clean": result.scan.clean,
        "manifest_sha256": result.manifest_sha256,
        "manifest": manifest,
        "leaks": [finding.to_dict() for finding in result.scan.findings],
    }
    counts = " ".join(f"{name}={count}" for name, count in manifest["redactions"].items())
    _say(args, f"cleanroom pack: wrote {result.pack_dir}")
    _say(args, "  files: " + ", ".join(entry["path"] for entry in manifest["files"]))
    _say(args, f"  redactions: {counts}")
    _say(args, f"  identity placeholders in code: {manifest['code_line_identity_redactions']}")
    _say(args, f"  manifest sha256: {result.manifest_sha256}")
    if result.skipped_files:
        _say(args, f"  skipped {result.skipped_files} binary file(s)")
    if result.scan.clean:
        _say(args, f"  leak check: clean ({result.scan.files_scanned} files scanned)")
        return Outcome(EXIT_OK, data)
    message = (
        f"leak check FAILED with {len(result.scan.findings)} finding(s); "
        "do not hand this pack to a judge"
    )
    print(f"cleanroom pack: {message}", file=sys.stderr)
    for finding in result.scan.findings:
        print(f"  {finding.render()}", file=sys.stderr)
    if any(finding.category == "identity" for finding in result.scan.findings):
        print(_IDENTITY_HINT, file=sys.stderr)
    return _failed(data, "leak_found", message)


# ---------------------------------------------------------------- verify-pack


def cmd_verify_pack(args: argparse.Namespace) -> Outcome:
    identity = None
    if args.author:
        builder = IdentityBuilder()
        for author in args.author:
            builder.add_name(author, trusted=True, explicit=True)
        identity = IdentityScanner(builder.signals())
    result = scan_pack(
        Path(args.pack_dir),
        custom_rules(args.redact, args.redact_regex),
        identity=identity,
        require_manifest=not args.no_manifest,
        expect_manifest_sha256=_sha256_arg(args.expect_manifest_sha256, "--expect-manifest-sha256"),
    )
    data = result.to_dict()
    if result.clean:
        _say(
            args,
            f"cleanroom verify-pack: clean "
            f"({result.files_scanned} files scanned, {result.rules} rules)",
        )
        return Outcome(EXIT_OK, data)
    message = f"{len(result.findings)} leak(s) in {result.files_scanned} scanned file(s)"
    _say(args, f"cleanroom verify-pack: {message}")
    for finding in result.findings:
        _say(args, f"  {finding.render()}")
    return _failed(data, "leak_found", message)


# ---------------------------------------------------------------- run


def cmd_run(args: argparse.Namespace) -> Outcome:
    if args.timeout <= 0:
        raise CleanroomError("--timeout must be greater than zero")
    if args.json and args.stdout:
        raise CleanroomError("give either --json or --stdout, not both")
    models = _pairs(args.model, "--model")
    for model in models.values():
        validate_model(model)
    judge_args = {
        name: split_command(value)
        for name, value in _pairs(args.judge_args, "--judge-args").items()
    }
    judges, warnings = parse_judges(
        args.judges,
        _pairs(args.judge_vendor, "--judge-vendor"),
        _pairs(args.custom_cmd, "--custom-cmd"),
        models,
        judge_args,
    )
    pack_dir = Path(args.pack)
    scratch_root = args.scratch_root or os.environ.get("CLEANROOM_SCRATCH_ROOT")
    options = RunOptions(
        pack_dir=pack_dir,
        judges=judges,
        rubric=rubrics.resolve(args.rubric, args.rubrics_dir),
        author_vendor=args.author_vendor,
        allow_same_vendor=args.allow_same_vendor,
        scratch_root=Path(scratch_root) if scratch_root else None,
        keep_scratch=args.keep_scratch,
        sequential=args.sequential,
        timeout=args.timeout,
        mock_config=load_mock_config(args.mock_config),
        warnings=warnings,
        allow_unclean_pack=args.allow_unclean_pack,
        expect_manifest_sha256=_sha256_arg(args.expect_manifest_sha256, "--expect-manifest-sha256"),
        pass_env=tuple(args.pass_env or []),
    )
    report, code = execute(options)

    data: dict = {"report_path": None, "report": report}
    if args.stdout:
        print(json.dumps(report, indent=2))
    if args.output or not args.stdout:
        target = Path(args.output) if args.output else pack_dir / DEFAULT_REPORT_NAME
        write_json(target, report)
        data["report_path"] = str(target)
        print(f"[cleanroom] report written to {target}", file=sys.stderr)
    if args.markdown:
        markdown = gate.render_markdown(report, gate.evaluate(report))
        target = Path(args.markdown)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(markdown, encoding="utf-8")
        print(f"[cleanroom] markdown scorecard written to {target}", file=sys.stderr)
    if code != EXIT_OK:
        failed = [judge["name"] for judge in report["judges"] if judge["status"] != "ok"]
        return Outcome(
            code, data, "judge_failed", "judge(s) did not complete: " + ", ".join(failed)
        )
    return Outcome(EXIT_OK, data)


# ---------------------------------------------------------------- gate


def cmd_gate(args: argparse.Namespace) -> Outcome:
    report = gate.load_report(Path(args.report))
    policy = gate.Policy(
        fail_on_should=args.fail_on_should,
        min_score=args.min_score,
        require_clean_isolation=args.require_clean_isolation,
        non_voting=frozenset(args.non_voting or []),
    )
    evaluation = gate.evaluate(report, policy)
    markdown = gate.render_markdown(report, evaluation)
    if args.format in ("terminal", "both"):
        _say(args, gate.render_terminal(report, evaluation), end="")
    if args.format == "both":
        _say(args)
    if args.format in ("markdown", "both"):
        _say(args, markdown, end="")
    if args.output_md:
        target = Path(args.output_md)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(markdown, encoding="utf-8")
    data = {
        **evaluation.to_dict(),
        "policy": {
            "fail_on_should": policy.fail_on_should,
            "min_score": policy.min_score,
            "require_clean_isolation": policy.require_clean_isolation,
            "non_voting": sorted(policy.non_voting),
        },
    }
    if evaluation.passed:
        return Outcome(EXIT_OK, data)
    return _failed(data, "gate_failed", "; ".join(evaluation.reasons))


# ---------------------------------------------------------------- selftest


def cmd_selftest(args: argparse.Namespace) -> Outcome:
    result = run_selftest()
    for check in result["checks"]:
        _say(args, f"  {check['status'].upper():4}  {check['id']} - {check['detail']}")
    counts = result["counts"]
    summary = (
        f"{counts['pass']} passed, {counts['fail']} failed, {counts['skip']} skipped "
        f"in {result['seconds']:g}s"
    )
    _say(args, f"cleanroom selftest: {'PASS' if result['passed'] else 'FAIL'} ({summary})")
    if result["passed"]:
        return Outcome(EXIT_OK, result)
    failed = [check["id"] for check in result["checks"] if check["status"] == "fail"]
    return _failed(result, "selftest_failed", "failed checks: " + ", ".join(failed))


# ---------------------------------------------------------------- rubrics


def cmd_rubrics_list(args: argparse.Namespace) -> Outcome:
    found = rubrics.discover(args.rubrics_dir)
    data = {
        "rubrics": [
            {"name": rubric.name, "source": rubric.source, "summary": rubric.summary}
            for rubric in found
        ]
    }
    name_width = max([len(rubric.name) for rubric in found] + [4])
    _say(args, f"{'NAME'.ljust(name_width)}  {'SOURCE'.ljust(7)}  SUMMARY")
    for rubric in found:
        _say(args, f"{rubric.name.ljust(name_width)}  {rubric.source.ljust(7)}  {rubric.summary}")
    return Outcome(EXIT_OK, data)


def cmd_rubrics_show(args: argparse.Namespace) -> Outcome:
    rubric = rubrics.resolve(args.name, args.rubrics_dir)
    text = rubric.text
    _say(args, text, end="" if text.endswith("\n") else "\n")
    return Outcome(EXIT_OK, {"name": rubric.name, "source": rubric.source, "text": text})


# ---------------------------------------------------------------- parser


class _Parser(argparse.ArgumentParser):
    """Raises instead of exiting on bad arguments, so `--json` still gets an envelope."""

    def error(self, message: str) -> None:  # type: ignore[override]
        self.print_usage(sys.stderr)
        raise CleanroomError(message, EXIT_USAGE, "usage")


_JSON_HELP = "print one JSON envelope to stdout; human-readable text goes to stderr"


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="cleanroom",
        description="Blind, vendor-rotated cold reviews: pack a change, run judges, gate.",
        epilog=_EPILOG,
    )
    parser.add_argument("--version", action="version", version=f"cleanroom {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")

    pack = commands.add_parser(
        "pack",
        help="build a redacted cold pack from a diff and/or files",
        description="Build a redacted, leak-checked cold pack. Exits 1 if any leak remains.",
        epilog=_EPILOG,
    )
    pack.add_argument(
        "rev_range",
        nargs="?",
        help="git revision range, for example origin/main..HEAD (a single rev means rev..HEAD)",
    )
    pack.add_argument("--staged", action="store_true", help="pack the staged diff instead")
    pack.add_argument(
        "--files", nargs="+", metavar="PATH", help="extra files to include (works outside git)"
    )
    pack.add_argument("--repo", default=".", metavar="PATH", help="repository path (default: .)")
    pack.add_argument(
        "--output", metavar="DIR", help="pack directory; must be empty (default: a new temp dir)"
    )
    pack.add_argument(
        "--redact", action="append", metavar="LITERAL", help="extra literal to redact (repeatable)"
    )
    pack.add_argument(
        "--redact-regex", action="append", metavar="PATTERN", help="extra regex to redact"
    )
    pack.add_argument("--title", help="neutral title shown to judges")
    pack.add_argument("--description", help="the author's stated intent, shown as a claim")
    pack.add_argument(
        "--author",
        action="append",
        metavar="NAME",
        help="a name to redact everywhere, code included, exactly as given (repeatable)",
    )
    pack.add_argument(
        "--trust-commit-authors",
        action="store_true",
        help="also replace commit author and trailer names inside code (default: prose only)",
    )
    pack.add_argument(
        "--not-identity",
        action="append",
        metavar="TOKEN",
        help="an ordinary word that is not an identity: never redact or flag it (repeatable)",
    )
    pack.add_argument("--json", action="store_true", help=_JSON_HELP)
    pack.set_defaults(func=cmd_pack)

    verify = commands.add_parser(
        "verify-pack",
        help="scan a pack directory for leaks",
        description="Scan every file in a pack for emails, home paths, secrets, and custom "
        "patterns, and check it against its manifest. Exits 1 on any finding. Matched text "
        "is never printed. A pack does not record whose identity was removed: pass --author "
        "to look for a name and its common spellings.",
        epilog=_EPILOG,
    )
    verify.add_argument("pack_dir", help="pack directory to scan")
    verify.add_argument("--redact", action="append", metavar="LITERAL", help="literal to scan for")
    verify.add_argument(
        "--redact-regex", action="append", metavar="PATTERN", help="regex to scan for"
    )
    verify.add_argument(
        "--author", action="append", metavar="NAME", help="name to look for, in any spelling"
    )
    verify.add_argument(
        "--no-manifest",
        action="store_true",
        help="scan a plain directory that has no manifest.json (default: a missing manifest fails)",
    )
    verify.add_argument(
        "--expect-manifest-sha256", metavar="HEX", help="fail unless the manifest has this hash"
    )
    verify.add_argument("--json", action="store_true", help=_JSON_HELP)
    verify.set_defaults(func=cmd_verify_pack)

    run = commands.add_parser(
        "run",
        help="run judges against a pack in empty scratch directories",
        description="Leak-check the pack, enforce vendor rotation, then run each judge in its "
        "own empty scratch directory with an allowlisted environment. Refuses (exit 2) a pack "
        "that is not marked clean. Exits 1 if a judge fails or vendor rotation blocks the run. "
        "The scratch directory is not an OS sandbox.",
        epilog=_EPILOG,
    )
    run.add_argument("--pack", required=True, metavar="DIR", help="pack directory")
    run.add_argument(
        "--judges",
        required=True,
        metavar="LIST",
        help="comma-separated seats: claude, codex, gemini, mock, adapter:label, or name@vendor",
    )
    run.add_argument("--rubric", required=True, metavar="NAME_OR_PATH", help="rubric to apply")
    run.add_argument("--rubrics-dir", metavar="DIR", help="extra rubric directory")
    run.add_argument(
        "--author-vendor", metavar="VENDOR", help="vendor of the model that wrote the work"
    )
    run.add_argument(
        "--allow-same-vendor",
        action="store_true",
        help="permit judges from the author's vendor (flagged in the report)",
    )
    run.add_argument(
        "--judge-vendor", action="append", metavar="NAME=VENDOR", help="declare a judge's vendor"
    )
    run.add_argument("--model", action="append", metavar="NAME=ID", help="model override")
    run.add_argument(
        "--custom-cmd",
        action="append",
        metavar="NAME=TEMPLATE",
        help="command for a custom judge; placeholders: {prompt_file} {pack_dir} "
        "{scratch_dir} {rubric}",
    )
    run.add_argument(
        "--judge-args", action="append", metavar="NAME=ARGS", help="extra CLI args for a judge"
    )
    run.add_argument(
        "--mock-config",
        metavar="JSON",
        help=f"mock judge behavior as inline JSON or a file (env: {MOCK_CONFIG_ENV})",
    )
    run.add_argument(
        "--scratch-root",
        metavar="DIR",
        help="parent for scratch directories (env: CLEANROOM_SCRATCH_ROOT; default: system temp)",
    )
    run.add_argument(
        "--pass-env",
        action="append",
        metavar="VAR",
        help="also pass this environment variable to judges (repeatable); by default they get "
        "only system basics and their own vendor's variables",
    )
    run.add_argument(
        "--allow-unclean-pack",
        action="store_true",
        help="run even if the pack's manifest does not record a clean leak check",
    )
    run.add_argument(
        "--expect-manifest-sha256", metavar="HEX", help="refuse unless the manifest has this hash"
    )
    run.add_argument("--keep-scratch", action="store_true", help="do not delete scratch dirs")
    run.add_argument("--sequential", action="store_true", help="run judges one at a time")
    run.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        metavar="SECONDS",
        help=f"per-judge timeout (default: {DEFAULT_TIMEOUT:g})",
    )
    run.add_argument(
        "--output", metavar="PATH", help=f"JSON report path (default: <pack>/{DEFAULT_REPORT_NAME})"
    )
    run.add_argument("--stdout", action="store_true", help="print the JSON report to stdout")
    run.add_argument("--markdown", metavar="PATH", help="also write a Markdown scorecard")
    run.add_argument("--json", action="store_true", help=_JSON_HELP)
    run.set_defaults(func=cmd_run)

    gate_parser = commands.add_parser(
        "gate",
        help="apply the gate policy to a report and print a scorecard",
        description="Fail (exit 1) if any voting judge failed, asked for changes, found a "
        "blocker, or left files in its scratch directory. A report that cannot be read is "
        "exit 2, never a gate result.",
        epilog=_EPILOG,
    )
    gate_parser.add_argument("--report", required=True, metavar="JSON", help="report from run")
    gate_parser.add_argument(
        "--format", choices=("terminal", "markdown", "both"), default="terminal"
    )
    gate_parser.add_argument("--output-md", metavar="PATH", help="write the Markdown scorecard")
    gate_parser.add_argument(
        "--fail-on-should", action="store_true", help="fail on should-level findings too"
    )
    gate_parser.add_argument(
        "--min-score", type=float, metavar="FLOAT", help="fail if a voting judge scores lower"
    )
    gate_parser.add_argument(
        "--no-require-clean-isolation",
        dest="require_clean_isolation",
        action="store_false",
        help="do not fail on scratch directory isolation violations",
    )
    gate_parser.add_argument(
        "--non-voting",
        action="append",
        metavar="JUDGE",
        help="show this judge but exclude it from pass/fail (repeatable)",
    )
    gate_parser.add_argument("--json", action="store_true", help=_JSON_HELP)
    gate_parser.set_defaults(func=cmd_gate)

    selftest = commands.add_parser(
        "selftest",
        help="check this installation offline with a built-in fixture",
        description="Pack, scan, run a mock judge, and gate a built-in fixture, including a "
        "planted identity and a planted secret that must be caught. Needs no network, model, "
        "or git. Exits 1 if any check fails.",
        epilog=_EPILOG,
    )
    selftest.add_argument("--json", action="store_true", help=_JSON_HELP)
    selftest.set_defaults(func=cmd_selftest)

    rubrics_parser = commands.add_parser(
        "rubrics", help="list or show review rubrics", epilog=_EPILOG
    )
    rubric_commands = rubrics_parser.add_subparsers(dest="rubrics_command", metavar="ACTION")
    listing = rubric_commands.add_parser("list", help="list rubrics with source and summary")
    listing.add_argument("--rubrics-dir", metavar="DIR", help="extra rubric directory")
    listing.add_argument("--json", action="store_true", help=_JSON_HELP)
    listing.set_defaults(func=cmd_rubrics_list)
    show = rubric_commands.add_parser("show", help="print a rubric")
    show.add_argument("name", help="rubric name or path")
    show.add_argument("--rubrics-dir", metavar="DIR", help="extra rubric directory")
    show.add_argument("--json", action="store_true", help=_JSON_HELP)
    show.set_defaults(func=cmd_rubrics_show)
    rubrics_parser.set_defaults(func=None, _parser=rubrics_parser, json=False)
    parser.set_defaults(json=False)

    return parser


def _configure_streams() -> None:
    """Never crash on a console that cannot encode judge output."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(errors="replace")
            except (ValueError, OSError):
                continue


def _command_name(argv: list[str]) -> str:
    """Best-effort command name for the envelope, available even when parsing fails."""
    words = [arg for arg in argv if not arg.startswith("-")]
    if not words or words[0] not in _COMMANDS:
        return "cli"
    if words[0] == "rubrics" and len(words) > 1 and words[1] in ("list", "show"):
        return f"rubrics.{words[1]}"
    return words[0]


def _envelope(command: str, outcome: Outcome) -> dict:
    error = None
    if outcome.error_code:
        error = {"code": outcome.error_code, "message": outcome.error_message}
    return {
        "schema": f"cleanroom.{command}/1",
        "command": command,
        "ok": outcome.exit_code == EXIT_OK,
        "exit_code": outcome.exit_code,
        "data": outcome.data,
        "error": error,
    }


def _dispatch(argv: list[str]) -> Outcome:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
        handler = getattr(args, "func", None)
        if handler is None:
            getattr(args, "_parser", parser).print_help(sys.stderr)
            return Outcome(EXIT_USAGE, None, "usage", "no command given")
        return handler(args)
    except CleanroomError as exc:
        print(f"cleanroom: error: {exc}", file=sys.stderr)
        return Outcome(exc.exit_code, None, exc.code, str(exc))
    except KeyboardInterrupt:
        print("cleanroom: interrupted", file=sys.stderr)
        return Outcome(130, None, "interrupted", "interrupted")
    except Exception as exc:
        # Anything unplanned is cleanroom's own fault and must not look like a failed check.
        message = f"{type(exc).__name__}: {exc}"
        print(f"cleanroom: internal error: {message}", file=sys.stderr)
        if os.environ.get(_DEBUG_ENV):
            traceback.print_exc()
        else:
            print(f"cleanroom: set {_DEBUG_ENV}=1 for a traceback", file=sys.stderr)
        return Outcome(EXIT_INTERNAL, None, "internal_error", message)


def main(argv: list[str] | None = None) -> int:
    # First, before anything can start a process: Windows must never pick a
    # program up from the current directory, which is usually the repo under review.
    harden_process_search()
    _configure_streams()
    argv = list(sys.argv[1:] if argv is None else argv)
    outcome = _dispatch(argv)
    if "--json" in argv:
        print(json.dumps(_envelope(_command_name(argv), outcome), indent=2))
    return outcome.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
