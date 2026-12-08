"""Command line interface for cleanroom-review.

Exit codes: 0 success, 1 a check failed (leak, gate, vendor rotation, judge
failure), 2 usage or input error.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from cleanroom import __version__, gate, rubrics
from cleanroom.errors import EXIT_FAIL, EXIT_OK, EXIT_USAGE, CleanroomError
from cleanroom.pack import PackOptions, build_pack
from cleanroom.patterns import custom_rules
from cleanroom.run import DEFAULT_REPORT_NAME, DEFAULT_TIMEOUT, RunOptions, execute, write_json
from cleanroom.runners import MOCK_CONFIG_ENV, load_mock_config, split_command, validate_model
from cleanroom.scan import scan_pack
from cleanroom.vendors import parse_judges

_EPILOG = "Exit codes: 0 success; 1 a check failed; 2 usage or input error."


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


def _print_json(payload: object) -> None:
    print(json.dumps(payload, indent=2))


# ---------------------------------------------------------------- pack


def cmd_pack(args: argparse.Namespace) -> int:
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
        )
    )
    manifest = result.manifest
    if args.json:
        _print_json(
            {
                "pack_dir": str(result.pack_dir),
                "clean": result.scan.clean,
                "manifest": manifest,
                "leaks": [finding.to_dict() for finding in result.scan.findings],
            }
        )
    else:
        counts = " ".join(f"{name}={count}" for name, count in manifest["redactions"].items())
        print(f"cleanroom pack: wrote {result.pack_dir}")
        print("  files: " + ", ".join(entry["path"] for entry in manifest["files"]))
        print(f"  redactions: {counts}")
        if result.skipped_files:
            print(f"  skipped {result.skipped_files} binary file(s)")
        if result.scan.clean:
            print(f"  leak check: clean ({result.scan.files_scanned} files scanned)")
    if not result.scan.clean:
        print(
            f"cleanroom pack: leak check FAILED with {len(result.scan.findings)} finding(s); "
            "do not hand this pack to a judge",
            file=sys.stderr,
        )
        for finding in result.scan.findings:
            print(f"  {finding.render()}", file=sys.stderr)
        return EXIT_FAIL
    return EXIT_OK


# ---------------------------------------------------------------- verify-pack


def cmd_verify_pack(args: argparse.Namespace) -> int:
    result = scan_pack(Path(args.pack_dir), custom_rules(args.redact, args.redact_regex))
    if args.json:
        _print_json(result.to_dict())
    elif result.clean:
        print(
            f"cleanroom verify-pack: clean "
            f"({result.files_scanned} files scanned, {result.rules} rules)"
        )
    else:
        print(
            f"cleanroom verify-pack: {len(result.findings)} leak(s) "
            f"in {result.files_scanned} scanned file(s)"
        )
        for finding in result.findings:
            print(f"  {finding.render()}")
    return EXIT_OK if result.clean else EXIT_FAIL


# ---------------------------------------------------------------- run


def cmd_run(args: argparse.Namespace) -> int:
    if args.timeout <= 0:
        raise CleanroomError("--timeout must be greater than zero")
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
    options = RunOptions(
        pack_dir=pack_dir,
        judges=judges,
        rubric=rubrics.resolve(args.rubric, args.rubrics_dir),
        author_vendor=args.author_vendor,
        allow_same_vendor=args.allow_same_vendor,
        scratch_root=Path(args.scratch_root) if args.scratch_root else None,
        keep_scratch=args.keep_scratch,
        sequential=args.sequential,
        timeout=args.timeout,
        mock_config=load_mock_config(args.mock_config),
        warnings=warnings,
    )
    report, code = execute(options)

    if args.stdout:
        print(json.dumps(report, indent=2))
    if args.output or not args.stdout:
        target = Path(args.output) if args.output else pack_dir / DEFAULT_REPORT_NAME
        write_json(target, report)
        print(f"[cleanroom] report written to {target}", file=sys.stderr)
    if args.markdown:
        markdown = gate.render_markdown(report, gate.evaluate(report))
        target = Path(args.markdown)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(markdown, encoding="utf-8")
        print(f"[cleanroom] markdown scorecard written to {target}", file=sys.stderr)
    return code


# ---------------------------------------------------------------- gate


def cmd_gate(args: argparse.Namespace) -> int:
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
        print(gate.render_terminal(report, evaluation), end="")
    if args.format == "both":
        print()
    if args.format in ("markdown", "both"):
        print(markdown, end="")
    if args.output_md:
        target = Path(args.output_md)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(markdown, encoding="utf-8")
    return EXIT_OK if evaluation.passed else EXIT_FAIL


# ---------------------------------------------------------------- rubrics


def cmd_rubrics_list(args: argparse.Namespace) -> int:
    found = rubrics.discover(args.rubrics_dir)
    if args.json:
        _print_json(
            [
                {"name": rubric.name, "source": rubric.source, "summary": rubric.summary}
                for rubric in found
            ]
        )
        return EXIT_OK
    name_width = max([len(rubric.name) for rubric in found] + [4])
    print(f"{'NAME'.ljust(name_width)}  {'SOURCE'.ljust(7)}  SUMMARY")
    for rubric in found:
        print(f"{rubric.name.ljust(name_width)}  {rubric.source.ljust(7)}  {rubric.summary}")
    return EXIT_OK


def cmd_rubrics_show(args: argparse.Namespace) -> int:
    rubric = rubrics.resolve(args.name, args.rubrics_dir)
    text = rubric.text
    print(text, end="" if text.endswith("\n") else "\n")
    return EXIT_OK


# ---------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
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
    pack.add_argument("--json", action="store_true", help="print a JSON result to stdout")
    pack.set_defaults(func=cmd_pack)

    verify = commands.add_parser(
        "verify-pack",
        help="scan a pack directory for leaks",
        description="Scan every file in a pack for emails, home paths, secrets, and custom "
        "patterns. Exits 1 on any finding. Matched text is never printed.",
        epilog=_EPILOG,
    )
    verify.add_argument("pack_dir", help="pack directory to scan")
    verify.add_argument("--redact", action="append", metavar="LITERAL", help="literal to scan for")
    verify.add_argument(
        "--redact-regex", action="append", metavar="PATTERN", help="regex to scan for"
    )
    verify.add_argument("--json", action="store_true", help="print JSON to stdout")
    verify.set_defaults(func=cmd_verify_pack)

    run = commands.add_parser(
        "run",
        help="run judges against a pack in empty scratch directories",
        description="Leak-check the pack, enforce vendor rotation, then run each judge in its "
        "own empty scratch directory. Exits 1 if a judge fails or a check blocks the run.",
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
    run.add_argument("--scratch-root", metavar="DIR", help="parent for scratch directories")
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
    run.set_defaults(func=cmd_run)

    gate_parser = commands.add_parser(
        "gate",
        help="apply the gate policy to a report and print a scorecard",
        description="Fail (exit 1) if any voting judge failed, asked for changes, found a "
        "blocker, or broke scratch isolation.",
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
    gate_parser.set_defaults(func=cmd_gate)

    rubrics_parser = commands.add_parser(
        "rubrics", help="list or show review rubrics", epilog=_EPILOG
    )
    rubric_commands = rubrics_parser.add_subparsers(dest="rubrics_command", metavar="ACTION")
    listing = rubric_commands.add_parser("list", help="list rubrics with source and summary")
    listing.add_argument("--rubrics-dir", metavar="DIR", help="extra rubric directory")
    listing.add_argument("--json", action="store_true", help="print JSON to stdout")
    listing.set_defaults(func=cmd_rubrics_list)
    show = rubric_commands.add_parser("show", help="print a rubric")
    show.add_argument("name", help="rubric name or path")
    show.add_argument("--rubrics-dir", metavar="DIR", help="extra rubric directory")
    show.set_defaults(func=cmd_rubrics_show)
    rubrics_parser.set_defaults(func=None, _parser=rubrics_parser)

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


def main(argv: list[str] | None = None) -> int:
    _configure_streams()
    parser = build_parser()
    args = parser.parse_args(argv)
    handler = getattr(args, "func", None)
    if handler is None:
        getattr(args, "_parser", parser).print_help(sys.stderr)
        return EXIT_USAGE
    try:
        return handler(args)
    except CleanroomError as exc:
        print(f"cleanroom: error: {exc}", file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        print("cleanroom: interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
