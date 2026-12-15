"""Shared fixtures: an isolated git environment, a sample repo, and a CLI runner."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from cleanroom.cli import main

AUTHOR = "Jane Q. Tester"
AUTHOR_EMAIL = "jane.tester@example.com"
TRAILER_NAME = "Riley Committer"
BRANCH = "feature/falcon-telemetry"

OLD_SOURCE = "def add(a, b):\n    return a + b\n"
NEW_SOURCE = (
    "def add(a, b):\n"
    "    # notes live in /home/jane/notes.txt and C:\\Users\\jane\\Desktop\\x.py\n"
    "    # questions to bob.builder@example.org\n"
    "    return a + b  # closes #123\n"
    "\n"
    "\n"
    "def main():\n"
    "    return add(1, 2)\n"
)
COMMIT_MESSAGE = (
    "calc: add main entry point (PR #45)\n"
    "\n"
    f"Written by {AUTHOR} on {BRANCH}. See GH-77 and\n"
    "https://tracker.example.com/acme/widgets/pull/88 for history.\n"
    "\n"
    f"Signed-off-by: {TRAILER_NAME} <riley@example.net>\n"
)


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path_factory, monkeypatch):
    """Keep the developer's git config, rubrics, and mock settings out of the tests."""
    base = tmp_path_factory.mktemp("env")
    gitconfig = base / "gitconfig"
    gitconfig.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(base / "xdg"))
    monkeypatch.delenv("CLEANROOM_MOCK_CONFIG", raising=False)
    monkeypatch.delenv("CLEANROOM_SCRATCH_ROOT", raising=False)
    # The login and host name of whoever runs the tests must not decide their outcome.
    monkeypatch.setattr("cleanroom.pack.ambient_handles", lambda: [])
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(name, raising=False)


def git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    )
    return proc.stdout


def build_repo(repo: Path) -> Path:
    """Create a repo with one base commit on main and one feature commit full of identifiers."""
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", AUTHOR)
    git(repo, "config", "user.email", AUTHOR_EMAIL)
    git(repo, "config", "commit.gpgsign", "false")
    git(repo, "config", "core.autocrlf", "false")
    (repo / "calc.py").write_text(OLD_SOURCE, encoding="utf-8", newline="\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "initial import")
    git(repo, "checkout", "-q", "-b", BRANCH)
    (repo / "calc.py").write_text(NEW_SOURCE, encoding="utf-8", newline="\n")
    git(repo, "commit", "-q", "-am", COMMIT_MESSAGE)
    return repo


@pytest.fixture
def git_repo(tmp_path) -> Path:
    return build_repo(tmp_path / "repo")


class Cli:
    """Run the CLI in-process and capture exit code, stdout, and stderr."""

    def __init__(self, capsys):
        self._capsys = capsys

    def __call__(self, *args: object) -> tuple[int, str, str]:
        self._capsys.readouterr()
        try:
            code = main([str(arg) for arg in args])
        except SystemExit as exc:  # argparse usage errors
            code = exc.code if isinstance(exc.code, int) else 1
        captured = self._capsys.readouterr()
        return code, captured.out, captured.err


@pytest.fixture
def cli(capsys) -> Cli:
    return Cli(capsys)


_PACK_TEMPLATE: list[Path] = []


@pytest.fixture
def pack_dir(tmp_path, tmp_path_factory, cli) -> Path:
    """A clean pack of the sample repo. Built once, then copied for each test."""
    if not _PACK_TEMPLATE:
        base = tmp_path_factory.mktemp("pack-template")
        repo = build_repo(base / "repo")
        code, _, err = cli("pack", "main..HEAD", "--repo", repo, "--output", base / "pack")
        assert code == 0, err
        _PACK_TEMPLATE.append(base / "pack")
    return Path(shutil.copytree(_PACK_TEMPLATE[0], tmp_path / "pack"))


def read_pack_text(pack: Path) -> str:
    """Every byte of every file in a pack, joined, for whole-pack assertions."""
    return "\n".join(
        path.read_text(encoding="utf-8") for path in sorted(pack.rglob("*")) if path.is_file()
    )


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))
