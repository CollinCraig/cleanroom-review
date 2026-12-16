"""Judge runner adapters: claude, codex, gemini, mock, and custom commands."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import signal
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from cleanroom.errors import CleanroomError
from cleanroom.executables import resolve_executable
from cleanroom.parser import SEVERITIES, VERDICTS, format_review
from cleanroom.vendors import Judge

STATUS_OK = "ok"
STATUS_ERROR = "error"
STATUS_TIMEOUT = "timeout"

MOCK_CONFIG_ENV = "CLEANROOM_MOCK_CONFIG"
PLACEHOLDERS = ("{prompt_file}", "{pack_dir}", "{scratch_dir}", "{rubric}")

# Judges do not inherit the caller's environment. They get the variables a CLI
# needs to start and find its own login, plus the credentials for its own vendor.
# Anything else (other vendors' keys, cloud credentials, tokens) is withheld
# unless the operator passes it with --pass-env.
BASE_ENV = frozenset(
    {
        "PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC",
        "TEMP", "TMP", "TMPDIR",
        "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA",
        "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "COMMONPROGRAMFILES",
        "USER", "USERNAME", "LOGNAME", "SHELL", "TERM", "LANG", "LANGUAGE", "TZ",
        "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME",
        "XDG_RUNTIME_DIR",
        "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS", "REQUESTS_CA_BUNDLE",
        "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY",
        "NO_COLOR", "NODEFAULTCURRENTDIRECTORYINEXEPATH",
    }
)  # fmt: skip
BASE_ENV_PREFIXES = ("LC_",)
ADAPTER_ENV_PREFIXES = {
    "claude": ("ANTHROPIC_", "CLAUDE_"),
    "codex": ("OPENAI_", "CODEX_"),
    "gemini": ("GEMINI_", "GOOGLE_"),
    "custom": (),
    "mock": (),
}

_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@\[\]-]*$")
_GEMINI_INSTRUCTION = "Review the pack provided on stdin and reply in the required output format."


@dataclass
class RunContext:
    """Everything an adapter may use. Only `scratch_dir` is the judge's cwd."""

    prompt: str
    prompt_file: Path
    rubric_file: Path
    pack_dir: Path
    scratch_dir: Path
    stage_dir: Path
    timeout: float
    mock_config: dict = field(default_factory=dict)
    pass_env: tuple[str, ...] = ()


@dataclass
class RunnerResult:
    status: str
    output: str = ""
    error: str | None = None
    exit_code: int | None = None
    # What was actually launched, for the report. Empty for the in-process mock.
    argv: list[str] = field(default_factory=list)
    env_names: list[str] = field(default_factory=list)


def judge_env(adapter: str, pass_env: tuple[str, ...] = ()) -> dict[str, str]:
    """The allowlisted environment a judge process is started with."""
    prefixes = BASE_ENV_PREFIXES + ADAPTER_ENV_PREFIXES.get(adapter, ())
    extra = {name.upper() for name in pass_env}
    env: dict[str, str] = {}
    for name, value in os.environ.items():
        upper = name.upper()
        if upper in BASE_ENV or upper in extra or upper.startswith(prefixes):
            env[name] = value
    return env


def validate_model(model: str) -> str:
    if not _MODEL_RE.match(model):
        raise CleanroomError(f"invalid model id: {model!r}")
    return model


def load_mock_config(value: str | None) -> dict:
    """Load mock judge behavior from inline JSON, a JSON file, or the environment."""
    value = value if value is not None else os.environ.get(MOCK_CONFIG_ENV)
    if not value:
        return {}
    try:
        if value.lstrip().startswith("{"):
            config = json.loads(value)
        else:
            config = json.loads(Path(value).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CleanroomError(f"cannot read mock config: {exc}") from exc
    if not isinstance(config, dict) or not all(isinstance(v, dict) for v in config.values()):
        raise CleanroomError("mock config must be a JSON object mapping judge names to objects")
    return config


def _taskkill() -> str:
    """taskkill by absolute path, so a copy in the current directory is never run."""
    system_root = os.environ.get("SYSTEMROOT") or os.environ.get("WINDIR") or r"C:\Windows"
    return os.path.join(system_root, "System32", "taskkill.exe")


def _kill_tree(proc: subprocess.Popen) -> None:
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        if os.name == "nt":
            subprocess.run(
                [_taskkill(), "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                check=False,
            )
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(OSError):
        proc.kill()


def _tail(text: str, limit: int = 1500) -> str:
    text = text.strip()
    return text if len(text) <= limit else "..." + text[-limit:]


def run_process(
    argv: list[str],
    stdin_text: str,
    cwd: Path,
    timeout: float,
    env: dict[str, str] | None = None,
    untrusted: tuple[Path, ...] = (),
) -> RunnerResult:
    """Run one judge process with the scratch directory as its working directory.

    The program is resolved to an absolute path outside the current directory,
    `cwd`, and every directory in `untrusted` (see `cleanroom.executables`).
    """
    result = _run_process(argv, stdin_text, cwd, timeout, env, untrusted)
    result.argv = list(argv)
    result.env_names = sorted(env) if env is not None else []
    return result


def _run_process(
    argv: list[str],
    stdin_text: str,
    cwd: Path,
    timeout: float,
    env: dict[str, str] | None,
    untrusted: tuple[Path, ...] = (),
) -> RunnerResult:
    try:
        executable = resolve_executable(argv[0], untrusted=(cwd, *untrusted))
    except CleanroomError as exc:
        return RunnerResult(STATUS_ERROR, error=str(exc))
    options: dict = {"start_new_session": True} if os.name != "nt" else {}
    try:
        proc = subprocess.Popen(
            [executable, *argv[1:]],
            cwd=str(cwd),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            **options,
        )
    except OSError as exc:
        return RunnerResult(STATUS_ERROR, error=f"could not start {argv[0]}: {exc.strerror}")
    try:
        stdout, stderr = proc.communicate(stdin_text, timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        with contextlib.suppress(subprocess.SubprocessError, OSError, ValueError):
            proc.communicate(timeout=10)
        return RunnerResult(STATUS_TIMEOUT, error=f"timed out after {timeout:g}s")
    if proc.returncode != 0:
        detail = _tail(stderr) or _tail(stdout) or "no error output"
        return RunnerResult(
            STATUS_ERROR,
            output=stdout,
            error=f"exit code {proc.returncode}: {detail}",
            exit_code=proc.returncode,
        )
    if not stdout.strip():
        return RunnerResult(STATUS_ERROR, error="judge produced no output", exit_code=0)
    return RunnerResult(STATUS_OK, output=stdout, exit_code=0)


def _model_args(judge: Judge, flag: str) -> list[str]:
    return [flag, validate_model(judge.model)] if judge.model else []


def _run_claude(judge: Judge, ctx: RunContext) -> RunnerResult:
    # Print mode with customizations, code-running tools, and MCP servers off, so the
    # judge sees only the prompt on stdin.
    argv = [
        "claude",
        "-p",
        "--output-format",
        "text",
        "--restricted",
        "--safe-mode",
        "--strict-mcp-config",
        "--no-session-persistence",
        *_model_args(judge, "--model"),
        *judge.extra_args,
    ]
    return _launch(judge, ctx, argv)


def _launch(judge: Judge, ctx: RunContext, argv: list[str]) -> RunnerResult:
    env = judge_env(judge.adapter, ctx.pass_env)
    untrusted = (ctx.pack_dir, ctx.stage_dir)
    return run_process(argv, ctx.prompt, ctx.scratch_dir, ctx.timeout, env, untrusted)


def _run_codex(judge: Judge, ctx: RunContext) -> RunnerResult:
    # The final message is captured from a file outside the scratch directory so
    # progress output on stdout cannot pollute the review text.
    last_message = ctx.stage_dir / f"codex-last-message-{ctx.scratch_dir.name}.txt"
    argv = [
        "codex",
        "exec",
        "--skip-git-repo-check",
        "--sandbox",
        "read-only",
        "--ephemeral",
        # Keep the user's config.toml and project rule files out of the review.
        "--ignore-user-config",
        "--ignore-rules",
        "--color",
        "never",
        "--output-last-message",
        str(last_message),
        *_model_args(judge, "--model"),
        *judge.extra_args,
        "-",
    ]
    result = _launch(judge, ctx, argv)
    if last_message.is_file():
        message = last_message.read_text(encoding="utf-8", errors="replace")
        if message.strip() and result.status != STATUS_TIMEOUT and result.exit_code == 0:
            return RunnerResult(
                STATUS_OK, output=message, exit_code=0, argv=result.argv, env_names=result.env_names
            )
    return result


def _run_gemini(judge: Judge, ctx: RunContext) -> RunnerResult:
    # Headless mode: the prompt flag is appended to the pack read from stdin.
    # Extensions and MCP servers are switched off: "none" is the CLI's documented
    # value for no extensions, and no configured MCP server carries this name.
    argv = [
        "gemini",
        "--approval-mode",
        "plan",
        "--extensions",
        "none",
        "--allowed-mcp-server-names",
        "cleanroom-none",
        "--output-format",
        "text",
        *_model_args(judge, "--model"),
        *judge.extra_args,
        "--prompt",
        _GEMINI_INSTRUCTION,
    ]
    return _launch(judge, ctx, argv)


def _unquote(token: str) -> str:
    if len(token) >= 2 and token[0] == token[-1] and token[0] in "\"'":
        return token[1:-1]
    return token


def split_command(template: str) -> list[str]:
    """Split a command template into arguments on both POSIX and Windows shells."""
    if os.name == "nt":
        # Non-POSIX splitting keeps backslashes in paths but leaves the quotes on.
        return [_unquote(token) for token in shlex.split(template, posix=False)]
    return shlex.split(template)


def _run_custom(judge: Judge, ctx: RunContext) -> RunnerResult:
    values = {
        "{prompt_file}": str(ctx.prompt_file),
        "{pack_dir}": str(ctx.pack_dir),
        "{scratch_dir}": str(ctx.scratch_dir),
        "{rubric}": str(ctx.rubric_file),
    }
    try:
        tokens = split_command(judge.command or "")
    except ValueError as exc:
        return RunnerResult(STATUS_ERROR, error=f"cannot parse --custom-cmd: {exc}")
    if not tokens:
        return RunnerResult(STATUS_ERROR, error="--custom-cmd is empty")
    argv = []
    for token in tokens:
        for placeholder, value in values.items():
            token = token.replace(placeholder, value)
        argv.append(token)
    argv += judge.extra_args
    # The prompt is always offered on stdin too, for commands that prefer a pipe.
    return _launch(judge, ctx, argv)


def _run_mock(judge: Judge, ctx: RunContext) -> RunnerResult:
    """Deterministic offline judge driven entirely by the mock config."""
    config = {**ctx.mock_config.get("*", {}), **ctx.mock_config.get(judge.name, {})}

    if config.get("write_file"):
        leftover = ctx.scratch_dir / Path(str(config["write_file"])).name
        leftover.write_text("written by the mock judge\n", encoding="utf-8")

    if config.get("timeout"):
        return RunnerResult(STATUS_TIMEOUT, error=f"timed out after {ctx.timeout:g}s")
    delay = float(config.get("sleep", 0) or 0)
    if delay > 0:
        time.sleep(min(delay, ctx.timeout))
        if delay > ctx.timeout:
            return RunnerResult(STATUS_TIMEOUT, error=f"timed out after {ctx.timeout:g}s")
    if config.get("error"):
        code = int(config.get("exit_code", 1))
        return RunnerResult(STATUS_ERROR, error=str(config["error"]), exit_code=code)
    if "raw" in config:
        return RunnerResult(STATUS_OK, output=str(config["raw"]), exit_code=0)

    verdict = config.get("verdict", "MERGE-QUALITY")
    if verdict is not None and verdict not in VERDICTS:
        raise CleanroomError(f"mock config: unknown verdict {verdict!r} for judge {judge.name!r}")
    findings = config.get("findings", [])
    for finding in findings:
        if finding.get("severity", "should") not in SEVERITIES:
            raise CleanroomError(f"mock config: unknown severity for judge {judge.name!r}")
    output = format_review(
        verdict,
        config.get("score", 8),
        config.get("summary", "Mock judge response."),
        findings,
        config.get("strengths", ["Deterministic mock response."]),
    )
    return RunnerResult(STATUS_OK, output=output, exit_code=0)


ADAPTERS = {
    "claude": _run_claude,
    "codex": _run_codex,
    "gemini": _run_gemini,
    "mock": _run_mock,
    "custom": _run_custom,
}


def run_judge(judge: Judge, ctx: RunContext) -> RunnerResult:
    """Dispatch to the judge's adapter. Never substitutes another judge on failure."""
    return ADAPTERS[judge.adapter](judge, ctx)
