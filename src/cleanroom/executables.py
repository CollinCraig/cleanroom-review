"""Locate the programs cleanroom starts without trusting the folder under review.

On Windows, `CreateProcess` and `shutil.which` (always before Python 3.12) look in
the current directory before PATH unless `NoDefaultCurrentDirectoryInExePath` is
set. People run cleanroom from inside the repository under review, which is
untrusted input: a `git.exe` or `gemini.exe` committed there would run as the
operator, and a planted judge could answer with a passing review.

So every program cleanroom starts by bare name is resolved here, to an absolute
path, by walking PATH directly:

- empty and relative PATH entries are skipped, because they mean "the current
  directory" or something under it;
- a match inside an untrusted directory (the current directory, the git work tree
  around it, the repository under review, the pack) is refused and the search
  moves on to later PATH entries;
- if nothing safe is found the caller gets an error, never the bare name.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterable
from pathlib import Path

from cleanroom.errors import CleanroomError

NO_CWD_SEARCH_ENV = "NoDefaultCurrentDirectoryInExePath"
_DEFAULT_PATHEXT = ".COM;.EXE;.BAT;.CMD"


class ExecutableNotFound(CleanroomError):
    """No program of that name on PATH."""

    def __init__(self, name: str) -> None:
        super().__init__(f"executable not found on PATH: {name}", code="executable_not_found")
        self.name = name


class UnsafeExecutable(CleanroomError):
    """The only programs of that name on PATH are inside an untrusted directory."""

    def __init__(self, name: str) -> None:
        super().__init__(
            f"refusing to run {name}: every match on PATH is inside the current directory, "
            "the repository under review, or the pack; put a trusted copy on PATH outside them",
            code="unsafe_executable",
        )
        self.name = name


def harden_process_search() -> None:
    """Stop Windows from searching the current directory for programs.

    Covers `shutil.which` on Python 3.12 and later and `CreateProcess` in every
    child that inherits the environment. Harmless elsewhere. The resolver below
    does not depend on it.
    """
    os.environ[NO_CWD_SEARCH_ENV] = "1"


def _normalized(path: str | Path) -> str:
    try:
        real = os.path.realpath(path)
    except (OSError, ValueError):
        real = os.path.abspath(path)
    return os.path.normcase(real)


def _within(child: str, root: str) -> bool:
    try:
        return os.path.commonpath([child, root]) == root
    except ValueError:  # different drives, or one relative and one absolute
        return False


def _home() -> str | None:
    try:
        return _normalized(Path.home())
    except (RuntimeError, OSError, KeyError):
        return None


def _work_tree(path: Path) -> Path | None:
    """The git work tree around `path`, found without running git (git is not trusted yet)."""
    for candidate in (path, *path.parents):
        try:
            if (candidate / ".git").exists():
                return candidate
        except OSError:
            return None
    return None


def untrusted_roots(extra: Iterable[Path | str | None] = ()) -> list[str]:
    """Normalized directories no program may be started from.

    Always the current directory and the git work tree around it, plus each of
    `extra` and the work tree around it. A directory that contains the user's
    home folder is left out: it would cover every per-user install, and the
    operator's home is theirs, not material under review.
    """
    bases: list[Path] = []
    with contextlib.suppress(OSError):
        bases.append(Path.cwd())
    bases += [Path(item) for item in extra if item is not None and str(item)]
    home = _home()
    roots: list[str] = []
    for base in bases:
        absolute = Path(os.path.abspath(base))
        for directory in (absolute, _work_tree(absolute)):
            if directory is None:
                continue
            root = _normalized(directory)
            if home is not None and _within(home, root):
                continue
            if root not in roots:
                roots.append(root)
    return roots


def _extensions() -> list[str]:
    if os.name != "nt":
        return []
    return [ext for ext in os.environ.get("PATHEXT", _DEFAULT_PATHEXT).split(";") if ext]


def _candidate_names(name: str) -> list[str]:
    extensions = _extensions()
    if not extensions or any(name.lower().endswith(ext.lower()) for ext in extensions):
        return [name]
    return [name + ext for ext in extensions]


def _is_program(path: str) -> bool:
    if not os.path.exists(path) or os.path.isdir(path):
        return False
    return os.name == "nt" or os.access(path, os.X_OK)


def _is_explicit_path(name: str) -> bool:
    separators = [os.sep] + ([os.altsep] if os.altsep else [])
    return any(sep in name for sep in separators) or bool(os.path.splitdrive(name)[0])


def resolve_executable(name: str, untrusted: Iterable[Path | str | None] = ()) -> str:
    """Absolute path of the program `name`, never from an untrusted directory.

    A bare name is looked up on PATH as described in the module docstring. A
    name that already contains a directory (only possible through
    `--custom-cmd`) is the operator's explicit choice: it is made absolute
    against the current directory and used as given.
    """
    if not name:
        raise ExecutableNotFound(name)
    if _is_explicit_path(name):
        absolute = os.path.abspath(name)
        for candidate in [absolute, *(absolute + ext for ext in _extensions())]:
            if _is_program(candidate):
                return candidate
        raise ExecutableNotFound(name)

    roots = untrusted_roots(untrusted)
    refused = False
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        entry = entry.strip().strip('"')
        if not entry or not Path(entry).is_absolute():
            continue  # "" and "." and "bin" all mean somewhere under the current directory
        for candidate_name in _candidate_names(name):
            candidate = os.path.join(entry, candidate_name)
            if not _is_program(candidate):
                continue
            spellings = {_normalized(candidate), os.path.normcase(os.path.abspath(candidate))}
            if any(_within(spelling, root) for spelling in spellings for root in roots):
                refused = True
                continue
            return candidate
    if refused:
        raise UnsafeExecutable(name)
    raise ExecutableNotFound(name)
