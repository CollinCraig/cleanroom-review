"""Install a built wheel into a fresh virtual environment and run the CLI from it.

    python scripts/wheel_smoke.py dist/cleanroom_review-0.1.0-py3-none-any.whl

The virtual environment and every command run inside a new temporary
directory, so the checks exercise the installed copy in site-packages and
never the source tree. The wheel is installed with --no-index, which also
proves it needs no runtime dependencies.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import venv
from pathlib import Path

from readme_demo import run_demo

BUILTIN_RUBRICS = ["ardupilot", "pcb", "pr", "security", "writing-voice"]


def isolated_env(home_dir: Path) -> dict[str, str]:
    env = os.environ.copy()
    for key in ("PYTHONPATH", "PYTHONSTARTUP", "PYTHONUSERBASE", "PYTHONHOME"):
        env.pop(key, None)
    env["PYTHONNOUSERSITE"] = "1"
    xdg_config = home_dir / "xdg-config"
    xdg_cache = home_dir / "xdg-cache"
    xdg_config.mkdir(parents=True, exist_ok=True)
    xdg_cache.mkdir(parents=True, exist_ok=True)
    env["HOME"] = str(home_dir)
    env["XDG_CONFIG_HOME"] = str(xdg_config)
    env["XDG_CACHE_HOME"] = str(xdg_cache)
    if os.name == "nt":
        appdata = home_dir / "appdata"
        localappdata = home_dir / "localappdata"
        appdata.mkdir(parents=True, exist_ok=True)
        localappdata.mkdir(parents=True, exist_ok=True)
        env["USERPROFILE"] = str(home_dir)
        env["APPDATA"] = str(appdata)
        env["LOCALAPPDATA"] = str(localappdata)
    return env


def run(args: list[str], cwd: Path, expect: int = 0, env: dict[str, str] | None = None) -> str:
    proc = subprocess.run(
        args,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
        check=False,
    )
    if proc.returncode != expect:
        sys.exit(
            f"FAILED ({proc.returncode}, expected {expect}): {' '.join(args)}\n"
            f"{proc.stdout}\n{proc.stderr}"
        )
    return proc.stdout


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("wheel", type=Path)
    wheel = parser.parse_args().wheel.resolve()
    if not wheel.is_file() or wheel.suffix != ".whl":
        sys.exit(f"not a wheel: {wheel}")
    version = wheel.name.split("-")[1]

    with tempfile.TemporaryDirectory(prefix="cleanroom-smoke-") as tmp:
        root = Path(tmp)
        env_dir = root / "venv"
        venv.EnvBuilder(with_pip=True).create(env_dir)
        bindir = env_dir / ("Scripts" if os.name == "nt" else "bin")
        suffix = ".exe" if os.name == "nt" else ""
        python = bindir / f"python{suffix}"
        cleanroom = bindir / f"cleanroom{suffix}"
        work = root / "work"
        work.mkdir()
        smoke_env = isolated_env(root / "home")

        run(
            [str(python), "-m", "pip", "install", "-q", "--no-index", str(wheel)],
            cwd=work,
            env=smoke_env,
        )

        location = run(
            [str(python), "-I", "-c", "import cleanroom; print(cleanroom.__file__)"],
            cwd=work,
            env=smoke_env,
        ).strip()
        installed = Path(location).resolve()
        assert installed.is_relative_to(env_dir.resolve()), location
        assert "site-packages" in installed.parts, location
        print(f"ok   import location: {installed.relative_to(root.resolve()).as_posix()}")

        assert (
            run([str(cleanroom), "--version"], cwd=work, env=smoke_env).strip()
            == f"cleanroom {version}"
        )
        print(f"ok   cleanroom --version: {version}")

        help_text = run([str(cleanroom), "--help"], cwd=work, env=smoke_env)
        for command in ("pack", "verify-pack", "run", "gate", "rubrics", "selftest"):
            assert command in help_text, command
        print("ok   cleanroom --help lists every command")

        selftest = json.loads(run([str(cleanroom), "selftest", "--json"], cwd=work, env=smoke_env))
        assert selftest["ok"] is True, selftest
        print("ok   cleanroom selftest --json")

        listing = json.loads(
            run([str(cleanroom), "rubrics", "list", "--json"], cwd=work, env=smoke_env)
        )
        rubrics = listing["data"]["rubrics"]
        assert [r["name"] for r in rubrics] == BUILTIN_RUBRICS, rubrics
        assert {r["source"] for r in rubrics} == {"builtin"}, rubrics
        print("ok   built-in rubrics load from the wheel")

        demo = work / "demo"
        demo.mkdir()
        for result in run_demo(cleanroom, demo, env=smoke_env):
            print(f"ok   exit {result.exit_code}: {result.step.command}")

    print(f"wheel smoke test passed on Python {sys.version.split()[0]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
