"""Identity handling: what may be replaced where, and the independent leak scan."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from cleanroom.gitutil import parse_remote_owners
from cleanroom.identity import IdentityBuilder, IdentityScanner, is_code_shaped
from cleanroom.redact import Redactor
from conftest import git, load_json, read_pack_text

OPERATOR = "Jane Tester"
OPERATOR_EMAIL = "jtest99@example.com"

RISKY = (
    "import subprocess\n"
    "\n"
    "\n"
    "def handle(payload):\n"
    "    result = eval(payload)\n"
    "    subprocess.run(payload, shell=True)\n"
    "    return result\n"
)

# Every spelling here names the same person and must not reach a judge.
SPELLINGS = [
    "jane-tester",
    "@janetester",
    "code.example.org/janetester/widget",
    "janet@buildbox-7",
    "Tester Labs",
    "J. Tester",
    "jane_tester",
    "JTester",
]


def signals(name: str, *, trusted: bool, explicit: bool = False):
    builder = IdentityBuilder()
    builder.add_name(name, trusted=trusted, explicit=explicit)
    return builder.signals()


def make_repo(repo: Path, *, name: str = OPERATOR, email: str = OPERATOR_EMAIL) -> Path:
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", name)
    git(repo, "config", "user.email", email)
    git(repo, "config", "commit.gpgsign", "false")
    git(repo, "config", "core.autocrlf", "false")
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8", newline="\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "initial import")
    return repo


def commit(repo: Path, content: str, message: str, *, author: str | None = None) -> None:
    (repo / "app.py").write_text(content, encoding="utf-8", newline="\n")
    args = ["commit", "-q", "-am", message]
    if author:
        args.append(f"--author={author}")
    git(repo, *args)


# ---------------------------------------------------------------- what counts as code


@pytest.mark.parametrize(
    "text", ["eval", "subprocess.run", "os", "shell_exec", "import os", "return True", "x=1"]
)
def test_code_shaped_values_are_recognized(text):
    assert is_code_shaped(text)


@pytest.mark.parametrize("text", ["Jane Tester", "Jane Q. Tester", "O'Brien", "torvalds", "Li Na"])
def test_ordinary_names_are_not_code_shaped(text):
    assert not is_code_shaped(text)


# ---------------------------------------------------------------- redaction contexts


@pytest.mark.parametrize("name", ["eval", "subprocess.run", "shell", "Jane Tester", "return"])
def test_untrusted_names_never_alter_code(name):
    redactor = Redactor(signals=signals(name, trusted=False))
    code = RISKY + "# reviewed by Jane Tester, see jane-tester\n"
    assert redactor.redact(code) == code
    assert redactor.code_identity_redactions == 0


def test_untrusted_names_are_still_removed_from_prose():
    redactor = Redactor(signals=signals("Jane Tester", trusted=False))
    out = redactor.redact("Patch by Jane Tester (jtester), thanks J. Tester\n", prose=True)
    assert out == "Patch by [REDACTED_AUTHOR] ([REDACTED_IDENTITY]), thanks J. [REDACTED_AUTHOR]\n"
    single = Redactor(signals=signals("eval", trusted=False))
    assert single.redact("patch by eval\n", prose=True) == "patch by [REDACTED_AUTHOR]\n"


@pytest.mark.parametrize("name", ["eval", "subprocess.run"])
def test_trusted_but_code_shaped_names_still_stay_out_of_code(name):
    # A git config name is the operator's, but a name that reads as code is not
    # replaced in code unless it is typed explicitly.
    redactor = Redactor(signals=signals(name, trusted=True))
    assert redactor.redact(RISKY) == RISKY


def test_explicit_author_is_replaced_everywhere_and_counted():
    redactor = Redactor(signals=signals("eval", trusted=True, explicit=True))
    assert "[REDACTED_AUTHOR](payload)" in redactor.redact(RISKY)
    assert redactor.code_identity_redactions == 1


def test_trusted_name_is_removed_from_code_in_every_spelling():
    sigs = signals(OPERATOR, trusted=True)
    redactor = Redactor(signals=sigs)
    scanner = IdentityScanner(sigs)
    for spelling in SPELLINGS:
        line = f"# contact {spelling} about this\n"
        out = redactor.redact(line)
        assert "REDACTED" in out, spelling
        assert "tester" not in out.lower() and "janet" not in out.lower(), spelling
        # what the redactor produced satisfies the independent scanner
        assert scanner.scan_line(out) == [], spelling
    assert redactor.code_identity_redactions >= len(SPELLINGS)


def test_name_parts_respect_word_boundaries():
    redactor = Redactor(signals=signals(OPERATOR, trusted=True))
    line = "class RegressionTesters: janitor = protesters\n"
    assert redactor.redact(line) == line


def test_common_code_words_inside_a_name_are_not_treated_as_identity():
    sigs = signals("Max Long", trusted=True)
    line = "limit = max(values)  # long running\n"
    assert Redactor(signals=sigs).redact(line) == line
    assert IdentityScanner(sigs).scan_line(line) == []
    # the full name is still a name: removed from prose, and flagged if it sits in code
    assert Redactor(signals=sigs).redact("by Max Long\n", prose=True) == "by [REDACTED_AUTHOR]\n"
    assert IdentityScanner(sigs).scan_line("# by Max Long") == [(6, "identity.name-1")]


def test_not_identity_drops_a_token_from_redaction_and_scanning():
    builder = IdentityBuilder(ignore=["Tester"])
    builder.add_name(OPERATOR, trusted=True)
    sigs = builder.signals()
    line = "class Tester: pass\n"
    assert Redactor(signals=sigs).redact(line) == line
    assert IdentityScanner(sigs).scan_line(line) == []
    assert IdentityScanner(sigs).scan_line("ask jane-tester") != []


# ---------------------------------------------------------------- independent scanner


@pytest.mark.parametrize("spelling", SPELLINGS)
def test_scanner_catches_every_spelling_without_the_redactor(spelling):
    scanner = IdentityScanner(signals(OPERATOR, trusted=False))
    hits = scanner.scan_line(f"see {spelling} for details")
    assert hits, spelling
    assert all(rule.startswith("identity.") for _column, rule in hits)
    assert all("tester" not in rule and "jane" not in rule for _column, rule in hits)


def test_scanner_ignores_placeholders_and_unrelated_text():
    scanner = IdentityScanner(signals(OPERATOR, trusted=False))
    assert scanner.scan_line("[REDACTED_AUTHOR] and [REDACTED_IDENTITY] wrote tests") == []
    assert scanner.scan_line("the janitor protested the latest contest") == []


def test_scanner_matches_full_names_across_odd_whitespace_and_case():
    scanner = IdentityScanner(signals("Li Na", trusted=False))
    assert scanner.scan_line("by  LI \t NA today") == [(5, "identity.name-1")]
    assert scanner.scan_line("ali nab") == []


def test_email_local_parts_become_handles():
    builder = IdentityBuilder()
    builder.add_email("jtest99@example.com", trusted=True)
    builder.add_email("12345+octo-dev@users.noreply.github.com", trusted=True)
    builder.add_email("riley+lists@example.net", trusted=True)
    builder.add_email("noreply@example.com", trusted=True)
    assert sorted(signal.text for signal in builder.signals()) == ["jtest99", "octo-dev", "riley"]


@pytest.mark.parametrize(
    ("url", "owners"),
    [
        ("https://code.example.com/acme-corp/widget.git", ["acme-corp"]),
        ("git@code.example.com:acme-corp/widget.git", ["acme-corp"]),
        ("ssh://git@code.example.com:2222/group/sub/widget", ["group", "sub"]),
        ("https://token@code.example.com/acme-corp/widget/", ["acme-corp"]),
        ("/srv/git/widget.git", []),
        ("../widget", []),
        (r"C:\repos\widget", []),
        ("file:///srv/git/widget.git", []),
    ],
)
def test_remote_owner_parsing(url, owners):
    assert parse_remote_owners(url) == owners


# ---------------------------------------------------------------- pack, end to end


def test_commit_metadata_cannot_choose_what_judges_see(tmp_path, cli):
    """A hostile contributor names themselves after the calls a reviewer would flag."""
    repo = make_repo(tmp_path / "repo")
    commit(
        repo,
        RISKY,
        "handler: evaluate payloads\n\nSigned-off-by: subprocess.run <sr@example.com>\n",
        author="eval <ev@example.com>",
    )
    out = tmp_path / "pack"
    code, _, stderr = cli("pack", "HEAD~1..HEAD", "--repo", repo, "--output", out)
    diff = (out / "diff.patch").read_text(encoding="utf-8")
    assert "+    result = eval(payload)" in diff
    assert "+    subprocess.run(payload, shell=True)" in diff
    assert "[REDACTED_AUTHOR](" not in diff
    # The dotted trailer name is still an identity signal sitting in code: fail closed.
    assert code == 1
    assert "[identity] identity.name-" in stderr and "--not-identity" in stderr
    assert "subprocess.run" not in stderr
    manifest = load_json(out / "manifest.json")
    assert manifest["leak_check"]["status"] == "failed"
    assert manifest["code_line_identity_redactions"] == 0

    cleared = tmp_path / "cleared"
    code, _, stderr = cli(
        "pack", "HEAD~1..HEAD", "--repo", repo, "--output", cleared, "--not-identity",
        "subprocess.run",
    )  # fmt: skip
    assert code == 0, stderr
    assert "subprocess.run(payload, shell=True)" in (cleared / "diff.patch").read_text("utf-8")


def test_git_config_name_that_reads_as_code_cannot_blank_code(tmp_path, cli):
    repo = make_repo(tmp_path / "repo", name="eval", email="ev@example.com")
    commit(repo, RISKY, "handler: evaluate payloads")
    out = tmp_path / "pack"
    code, _, stderr = cli("pack", "HEAD~1..HEAD", "--repo", repo, "--output", out)
    assert code == 0, stderr
    assert "result = eval(payload)" in (out / "diff.patch").read_text(encoding="utf-8")


def test_foreign_author_named_in_code_fails_closed_until_the_operator_decides(tmp_path, cli):
    repo = make_repo(tmp_path / "repo")
    commit(
        repo,
        "# Author: Dana Whitlock\nx = 2\n",
        "tidy constants\n\nThanks to Dana Whitlock.\n",
        author="Dana Whitlock <dw@example.com>",
    )
    out = tmp_path / "pack"
    code, _, stderr = cli("pack", "HEAD~1..HEAD", "--repo", repo, "--output", out)
    assert code == 1
    assert "diff.patch:" in stderr and "[identity]" in stderr
    assert "whitlock" not in stderr.lower()  # findings never print what matched
    # in prose it was removed regardless
    assert "whitlock" not in (out / "commits.txt").read_text(encoding="utf-8").lower()

    for flags in (["--author", "Dana Whitlock"], ["--trust-commit-authors"]):
        target = tmp_path / ("pack" + flags[0])
        code, _, stderr = cli("pack", "HEAD~1..HEAD", "--repo", repo, "--output", target, *flags)
        assert code == 0, stderr
        assert "whitlock" not in read_pack_text(target).lower()
        manifest = load_json(target / "manifest.json")
        assert manifest["code_line_identity_redactions"] == 1
        artifact = (target / "artifact.md").read_text(encoding="utf-8")
        assert "Identity placeholders inside code lines: 1" in artifact


def test_every_spelling_of_the_operator_is_removed_from_a_pack(tmp_path, cli):
    repo = make_repo(tmp_path / "repo")
    git(repo, "remote", "add", "origin", "https://code.example.com/acme-corp/widget.git")
    body = "".join(f"# {spelling}\n" for spelling in SPELLINGS)
    body += "# mirror: code.example.com/acme-corp/widget, ping jtest99\n"
    commit(repo, body + "x = 2\n", "notes for Jane Tester")
    out = tmp_path / "pack"
    code, _, stderr = cli("pack", "HEAD~1..HEAD", "--repo", repo, "--output", out)
    assert code == 0, stderr
    text = read_pack_text(out).lower()
    for raw in ("tester", "janet", "acme-corp", "jtest99"):
        assert raw not in text, raw
    manifest = load_json(out / "manifest.json")
    assert manifest["redactions"]["identity"] >= 6
    assert manifest["code_line_identity_redactions"] >= len(SPELLINGS)
    assert manifest["leak_check"]["status"] == "clean"


def test_operator_login_and_host_are_identity_signals(tmp_path, cli, monkeypatch):
    monkeypatch.setattr(
        "cleanroom.pack.ambient_handles",
        lambda: [("os-user", "zquill"), ("hostname", "quillbox-7"), ("os-user", "runner")],
    )
    source = tmp_path / "notes.txt"
    source.write_text("built by zquill on quillbox-7 with the ci runner\n", encoding="utf-8")
    out = tmp_path / "pack"
    code, _, stderr = cli("pack", "--files", source, "--output", out, "--repo", tmp_path)
    assert code == 0, stderr
    packed = (out / "context" / "notes.txt").read_text(encoding="utf-8")
    assert packed == "built by [REDACTED_IDENTITY] on [REDACTED_IDENTITY] with the ci runner\n"


def test_identity_inputs_never_reach_the_manifest(tmp_path, cli):
    repo = make_repo(tmp_path / "repo")
    commit(repo, "x = 3\n", "bump")
    out = tmp_path / "pack"
    code, _, _ = cli(
        "pack", "HEAD~1..HEAD", "--repo", repo, "--output", out, "--author", "Dana Whitlock",
        "--not-identity", "quartz",
    )  # fmt: skip
    assert code == 0
    manifest_text = (out / "manifest.json").read_text(encoding="utf-8").lower()
    for raw in ("whitlock", "quartz", "tester", "jtest99"):
        assert raw not in manifest_text
    rules = load_json(out / "manifest.json")["redaction_rules"]
    assert rules["explicit_authors"] == 1 and rules["not_identity"] == 1


# ---------------------------------------------------------------- symlinks


def _symlink(target: Path, link: Path) -> None:
    try:
        os.symlink(target, link, target_is_directory=target.is_dir())
    except (OSError, NotImplementedError):
        pytest.skip("this account cannot create symlinks")


def test_symlink_leaving_the_files_folder_is_refused(tmp_path, cli):
    outside = tmp_path / "outside.txt"
    outside.write_text("private notes\n", encoding="utf-8")
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "ok.txt").write_text("fine\n", encoding="utf-8")
    _symlink(outside, folder / "link.txt")
    out = tmp_path / "pack"
    code, _, stderr = cli("pack", "--files", folder, "--output", out, "--repo", tmp_path)
    assert code == 2
    assert "resolves outside the named location" in stderr
    assert not (out / "artifact.md").exists()


def test_symlinked_directory_leaving_the_files_folder_is_refused(tmp_path, cli):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "secret.txt").write_text("private notes\n", encoding="utf-8")
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "ok.txt").write_text("fine\n", encoding="utf-8")
    _symlink(elsewhere, folder / "more")
    code, _, stderr = cli("pack", "--files", folder, "--output", tmp_path / "pack")
    assert code == 2 and "resolves outside" in stderr


def test_symlink_that_stays_inside_the_folder_is_packed(tmp_path, cli):
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "ok.txt").write_text("fine\n", encoding="utf-8")
    _symlink(folder / "ok.txt", folder / "alias.txt")
    out = tmp_path / "pack"
    code, _, stderr = cli("pack", "--files", folder, "--output", out, "--repo", tmp_path)
    assert code == 0, stderr
    assert load_json(out / "manifest.json")["source"]["context_file_count"] == 2


def test_project_name_and_role_mailboxes_are_not_identity(tmp_path, cli):
    """A no-reply mailbox named after the project must not blank the project's own name."""
    repo = make_repo(
        tmp_path / "widget-kit", name="widget-kit contributors", email="work@example.com"
    )
    git(repo, "remote", "add", "origin", "git@code.example.com:acme-corp/widget-kit.git")
    git(repo, "config", "user.email", "widget-kit@users.noreply.github.com")
    commit(repo, "# widget-kit does the work\nimport widget_kit\n", "widget-kit: start work")
    out = tmp_path / "pack"
    code, _, stderr = cli("pack", "HEAD~1..HEAD", "--repo", repo, "--output", out)
    assert code == 0, stderr
    diff = (out / "diff.patch").read_text(encoding="utf-8")
    assert "+# widget-kit does the work" in diff and "REDACTED" not in diff
