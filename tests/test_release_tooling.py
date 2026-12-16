"""Release tooling: the tag check, the README demo, and the workflow hardening."""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPTS = REPO / "scripts"
WORKFLOWS = REPO / ".github" / "workflows"

pytestmark = pytest.mark.skipif(
    not (SCRIPTS / "check_release.py").is_file() or not WORKFLOWS.is_dir(),
    reason="not running from a source checkout",
)


def load(name: str):
    path = SCRIPTS / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_cleanroom_scripts_{name}", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def check_release():
    return load("check_release")


@pytest.fixture(scope="module")
def readme_demo():
    return load("readme_demo")


def make_repo(root: Path, version: str, changelog: str, package: str | None = None) -> Path:
    (root / "src" / "cleanroom").mkdir(parents=True)
    (root / "pyproject.toml").write_text(f'[project]\nversion = "{version}"\n', "utf-8")
    (root / "src" / "cleanroom" / "__init__.py").write_text(
        f'__version__ = "{package or version}"\n', "utf-8"
    )
    (root / "CHANGELOG.md").write_text(changelog, "utf-8")
    return root


CHANGELOG = """# Changelog

## [Unreleased]

- Pending work.

## [0.2.0] - 2027-01-05

### Fixed

- A real fix.

## [0.1.0] - 2026-12-08

- First release.
"""


def test_current_version_has_a_changelog_section(check_release):
    version = check_release.read_pyproject_version(REPO / "pyproject.toml")
    notes = check_release.check(f"v{version}")
    assert notes
    assert f"[{version}]:" not in notes
    assert "[Unreleased]:" not in notes


def test_pyproject_version_reads_project_table_only(check_release, tmp_path):
    repo = make_repo(tmp_path, "0.2.0", CHANGELOG)
    (repo / "pyproject.toml").write_text(
        '[tool.other]\nversion = "0.1.0"\n\n[project]\nversion = "0.2.0"\n',
        "utf-8",
    )
    with pytest.raises(ValueError, match=r"pyproject\.toml"):
        check_release.check("v0.1.0", repo)
    assert check_release.check("v0.2.0", repo) == "### Fixed\n\n- A real fix."


def test_last_section_excludes_markdown_reference_links(check_release, tmp_path):
    changelog = (
        CHANGELOG
        + "\n[Unreleased]: https://example.com/compare/v0.2.0...HEAD\n[0.1.0]: https://example.com/tag/v0.1.0\n"
    )
    repo = make_repo(tmp_path, "0.1.0", changelog)
    assert check_release.check("v0.1.0", repo) == "- First release."


def test_release_notes_are_the_matching_section_only(check_release, tmp_path):
    repo = make_repo(tmp_path, "0.2.0", CHANGELOG)
    assert check_release.check("v0.2.0", repo) == "### Fixed\n\n- A real fix."


def test_last_section_runs_to_the_end_of_the_file(check_release, tmp_path):
    repo = make_repo(tmp_path, "0.1.0", CHANGELOG)
    assert check_release.check("v0.1.0", repo) == "- First release."


@pytest.mark.parametrize(
    ("tag", "version", "package", "changelog", "message"),
    [
        ("0.2.0", "0.2.0", None, CHANGELOG, "not of the form"),
        ("v0.2", "0.2.0", None, CHANGELOG, "not of the form"),
        ("v0.2.0-rc1", "0.2.0", None, CHANGELOG, "not of the form"),
        ("v0.2.0", "0.2.1", None, CHANGELOG, "pyproject.toml"),
        ("v0.2.0", "0.2.0", "0.1.0", CHANGELOG, "__version__"),
        ("v0.3.0", "0.3.0", None, CHANGELOG, "no non-empty"),
        ("v0.2.0", "0.2.0", None, "## [0.2.0]\n\n## [0.1.0]\n- x\n", "no non-empty"),
        ("v0.2.0", "0.2.0", None, "## [0.2.0.1]\n- x\n", "no non-empty"),
        ("v0.2.0", "0.2.0", None, "## [Unreleased]\n- 0.2.0\n", "no non-empty"),
    ],
)
def test_release_check_refuses(check_release, tmp_path, tag, version, package, changelog, message):
    repo = make_repo(tmp_path, version, changelog, package)
    with pytest.raises(ValueError, match=message):
        check_release.check(tag, repo)


def test_readme_shows_the_tested_demo(readme_demo):
    readme = (REPO / "README.md").read_text("utf-8")
    for step in readme_demo.STEPS:
        if step.command.startswith("cleanroom "):
            assert step.command in readme, step.command
    assert readme_demo.NOTES in readme
    assert readme_demo.CONFIG_COMMAND in readme
    assert readme_demo.MOCK_JSON in readme


def test_readme_config_command_writes_the_tested_token_line(readme_demo):
    # Run the README's python3 -c program and compare what it prints with the
    # file the demo tests.
    source = re.fullmatch(r"python3 -c '(.+)' > config\.py", readme_demo.CONFIG_COMMAND).group(1)
    proc = subprocess.run(
        [sys.executable, "-I", "-c", source], capture_output=True, text=True, check=True
    )
    assert proc.stdout.replace("\r\n", "\n") == readme_demo.CONFIG


def workflow_text() -> dict[str, str]:
    return {path.name: path.read_text("utf-8") for path in sorted(WORKFLOWS.glob("*.yml"))}


def test_every_action_is_pinned_to_a_full_commit_sha():
    uses = [
        (name, line.strip())
        for name, text in workflow_text().items()
        for line in text.splitlines()
        if re.match(r"\s*(?:-\s+)?uses:", line)
    ]
    assert uses
    for name, line in uses:
        assert re.fullmatch(r"(?:-\s+)?uses: [\w.-]+/[\w.-]+@[0-9a-f]{40} # v\d+\S*", line), (
            name,
            line,
        )


def job_block(text: str, job: str) -> str:
    match = re.search(rf"^  {job}:\n(.*?)(?=^  [\w-]+:\n|\Z)", text, re.M | re.S)
    assert match, job
    return match.group(1)


def test_release_and_publish_run_only_for_pushed_tags():
    text = workflow_text()["release.yml"]
    tag_only = "github.event_name == 'push' && github.ref_type == 'tag'"
    release = job_block(text, "github-release")
    publish = job_block(text, "pypi")
    assert f"if: {tag_only}\n" in release
    assert f"if: {tag_only} && vars.PYPI_PUBLISH == 'true'\n" in publish
    assert "needs: [test, build, github-release]" in publish
    assert "id-token: write" in publish and "name: pypi" in publish
    assert "gh release view" in release and "exit 1" in release
    assert "--clobber" not in text
    assert "scripts/check_release.py" in job_block(text, "build")
    assert re.search(r"^permissions: \{\}$", text, re.M)


def test_workflows_never_persist_checkout_credentials():
    for name, text in workflow_text().items():
        checkouts = text.count("uses: actions/checkout@")
        assert checkouts == text.count("persist-credentials: false"), name
