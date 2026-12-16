"""Packaging and repository hygiene: rubric bundling, metadata, and banned content."""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

import cleanroom
from cleanroom import rubrics

REPO = Path(__file__).resolve().parents[1]
IS_CHECKOUT = (REPO / "pyproject.toml").is_file() and (REPO / "rubrics").is_dir()
needs_checkout = pytest.mark.skipif(not IS_CHECKOUT, reason="not running from a source checkout")

EM_DASH = "\u2014"
TEXT_SUFFIXES = {".py", ".md", ".toml", ".txt", ".json", ".cfg", ".yml", ".yaml", ""}


def tracked_files() -> list[Path]:
    """Files git tracks, or every source file when this is not a git checkout."""
    proc = subprocess.run(
        ["git", "-C", str(REPO), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        capture_output=True,
        check=False,
    )
    if proc.returncode == 0 and proc.stdout:
        names = [name for name in proc.stdout.decode("utf-8").split("\0") if name]
        return [REPO / name for name in names if (REPO / name).is_file()]
    skip = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", ".ruff_cache", "dist", "build"}
    return [
        path
        for path in REPO.rglob("*")
        if path.is_file() and not skip.intersection(path.relative_to(REPO).parts)
    ]


def text_files() -> list[Path]:
    return [path for path in tracked_files() if path.suffix in TEXT_SUFFIXES]


def test_version_matches_pyproject():
    if not IS_CHECKOUT:
        pytest.skip("not running from a source checkout")
    text = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'^version = "(.+)"$', text, re.MULTILINE).group(1) == cleanroom.__version__


@needs_checkout
def test_pyproject_declares_no_runtime_dependencies_and_the_entry_point():
    text = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    assert "\ndependencies = []\n" in text
    assert 'cleanroom = "cleanroom.cli:main"' in text
    assert 'requires-python = ">=3.10"' in text
    assert 'license = "MIT"' in text
    assert re.search(r'^dev = \["pytest[^"]*", "ruff[^"]*"\]$', text, re.MULTILINE)


@needs_checkout
def test_package_imports_only_the_standard_library():
    stdlib = set(sys.stdlib_module_names)
    for path in sorted((REPO / "src" / "cleanroom").glob("*.py")):
        for match in re.finditer(
            r"^\s*(?:from|import)\s+([A-Za-z_]\w*)", path.read_text("utf-8"), re.M
        ):
            module = match.group(1)
            assert module in stdlib or module == "cleanroom", f"{path.name} imports {module}"


@needs_checkout
def test_builtin_rubrics_are_the_top_level_rubrics_directory():
    top_level = sorted(path.name for path in (REPO / "rubrics").glob("*.md"))
    assert top_level == ["ardupilot.md", "pcb.md", "pr.md", "security.md", "writing-voice.md"]
    builtin = rubrics.builtin_dir()
    assert sorted(path.name for path in builtin.glob("*.md")) == top_level
    for name in top_level:
        assert (builtin / name).read_bytes() == (REPO / "rubrics" / name).read_bytes()
    # no second copy is committed inside the package, so nothing can drift
    assert not (REPO / "src" / "cleanroom" / "builtin_rubrics").exists()


@needs_checkout
@pytest.mark.skipif(importlib.util.find_spec("hatchling") is None, reason="hatchling not installed")
def test_wheel_bundles_the_same_rubrics_and_license(tmp_path):
    build = subprocess.run(
        [sys.executable, "-m", "hatchling", "build", "-t", "wheel", "-d", str(tmp_path)],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert build.returncode == 0, build.stderr
    (wheel,) = tmp_path.glob("cleanroom_review-*.whl")
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        bundled = sorted(name for name in names if name.startswith("cleanroom/builtin_rubrics/"))
        assert bundled == [
            f"cleanroom/builtin_rubrics/{name}"
            for name in ("ardupilot.md", "pcb.md", "pr.md", "security.md", "writing-voice.md")
        ]
        for name in bundled:
            assert archive.read(name) == (REPO / "rubrics" / Path(name).name).read_bytes()
        assert "cleanroom/cli.py" in names and "cleanroom/__main__.py" in names
        assert not any(name.startswith(("tests/", "rubrics/")) for name in names)
        metadata = archive.read(next(n for n in names if n.endswith(".dist-info/METADATA")))
        entry_points = archive.read(next(n for n in names if n.endswith("entry_points.txt")))
        assert any(name.endswith("licenses/LICENSE") for name in names)
    assert b"Requires-Dist: pytest" in metadata  # dev extra only
    assert b'extra == "dev"' in metadata or b"extra == 'dev'" in metadata
    runtime = [
        line
        for line in metadata.decode().splitlines()
        if line.startswith("Requires-Dist:") and "extra ==" not in line
    ]
    assert runtime == []
    assert b"cleanroom = cleanroom.cli:main" in entry_points


@needs_checkout
def test_license_is_mit_with_the_project_copyright():
    text = (REPO / "LICENSE").read_text(encoding="utf-8")
    assert text.startswith("MIT License\n\nCopyright (c) 2026 Collin Craig\n")
    assert "Permission is hereby granted, free of charge" in text


@needs_checkout
def test_discoverable_skill_matches_root_skill():
    skill = REPO / ".agents" / "skills" / "cleanroom-review" / "SKILL.md"
    assert skill.read_bytes() == (REPO / "SKILL.md").read_bytes()


@needs_checkout
def test_skill_frontmatter_and_agent_list():
    text = (REPO / "SKILL.md").read_text(encoding="utf-8")
    assert text.startswith("---\nname: cleanroom-review\n")
    frontmatter = text.split("---\n")[1]
    assert "license: MIT\n" in frontmatter and "description: " in frontmatter
    for agent in ("Claude Code", "Codex CLI", "Gemini CLI", "OpenBot"):
        assert agent in text
    for step in ("cleanroom pack", "cleanroom run", "cleanroom gate", "--author-vendor"):
        assert step in text


@needs_checkout
def test_no_em_dashes_anywhere_in_the_repository():
    offenders = [
        f"{path.relative_to(REPO).as_posix()}:{number}"
        for path in text_files()
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
        if EM_DASH in line
    ]
    assert offenders == []


@needs_checkout
def test_no_local_user_paths_or_secret_shaped_strings_in_the_repository():
    from cleanroom.patterns import HOME_PATH_RE, default_leak_rules

    secret_rules = [rule for rule in default_leak_rules(home="/x/y") if rule.category == "secret"]
    placeholder_users = {"alice", "dana", "jane", "lee", "zoe", "zed", "bob", "carol", "root"}
    offenders = []
    for path in text_files():
        rel = path.relative_to(REPO).as_posix()
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            for match in HOME_PATH_RE.finditer(line):
                user = re.split(r"[\\/\s~]+", match.group(0).rstrip("\\/"))
                names = {part.lower() for part in user}
                if not names & placeholder_users:
                    offenders.append(f"{rel}:{number}: home path")
            for rule in secret_rules:
                for match in rule.regex.finditer(line):
                    if rule.validator is None or rule.validator(match):
                        offenders.append(f"{rel}:{number}: {rule.rule_id}")
    assert offenders == []


@needs_checkout
def test_emails_in_the_repository_use_reserved_example_domains():
    from cleanroom.patterns import EMAIL_RE

    # Obfuscated spellings ("(at)", "[at]", " at ", "%40") count as addresses too.
    at_sign = r"(?:@|%40|\s*[(\[]at[)\]]\s*|\s+at\s+)"
    allowed = re.compile(
        at_sign + r"(?:[\w-]+\.)*example\.(?:com|org|net|co\.uk)$|@users\.noreply\.github\.com$"
    )
    offenders = [
        f"{path.relative_to(REPO).as_posix()}:{number}"
        for path in text_files()
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
        for match in EMAIL_RE.finditer(line)
        if not allowed.search(match.group(0))
    ]
    assert offenders == []
