"""`cleanroom pack` against real temporary git repositories and plain files."""

from __future__ import annotations

import hashlib
import json
import re

from conftest import AUTHOR, BRANCH, TRAILER_NAME, git, load_json, read_pack_text

HUNK_RE = re.compile(r"^@@ -\d+(,\d+)? \+\d+(,\d+)? @@", re.MULTILINE)


def test_pack_rev_range_writes_an_inspectable_pack(git_repo, tmp_path, cli):
    out = tmp_path / "pack"
    code, stdout, stderr = cli("pack", "main..HEAD", "--repo", git_repo, "--output", out)
    assert code == 0, stderr
    assert "leak check: clean" in stdout
    assert sorted(path.name for path in out.iterdir()) == [
        "artifact.md",
        "commits.txt",
        "diff.patch",
        "manifest.json",
    ]
    manifest = load_json(out / "manifest.json")
    assert manifest["schema"] == "cleanroom-pack/1"
    assert manifest["source"]["mode"] == "range"
    assert manifest["source"]["commit_count"] == 1
    assert manifest["leak_check"]["status"] == "clean"
    for entry in manifest["files"]:
        digest = hashlib.sha256((out / entry["path"]).read_bytes()).hexdigest()
        assert entry["sha256"] == digest
        assert entry["bytes"] == (out / entry["path"]).stat().st_size


def test_pack_redacts_every_identity_category(pack_dir):
    text = read_pack_text(pack_dir)
    diff = (pack_dir / "diff.patch").read_text(encoding="utf-8")
    commits = (pack_dir / "commits.txt").read_text(encoding="utf-8")

    # author and committer names, including the trailer name
    assert AUTHOR not in text and "Tester" not in text
    assert TRAILER_NAME not in text and "Signed-off-by" not in text
    assert "Written by [REDACTED_AUTHOR]" in commits
    # emails
    assert "example.org" not in text and "example.net" not in text and "@" not in commits
    assert "questions to [REDACTED_EMAIL]" in diff
    # Windows and POSIX home paths
    assert "jane" not in text.lower()
    assert "notes live in [REDACTED_PATH] and [REDACTED_PATH]" in diff
    # branch names, in the body and in the metadata
    assert BRANCH not in text and "falcon" not in text
    assert "on [REDACTED_BRANCH]." in commits
    # PR and issue numbers
    assert "#123" not in text and "#45" not in text and "GH-77" not in text
    assert "pull/88" not in text and "tracker.example.com" not in text
    assert "closes [REDACTED_REF]" in diff
    assert "calc: add main entry point ([REDACTED_REF])" in commits


def test_pack_preserves_diff_structure(pack_dir):
    diff = (pack_dir / "diff.patch").read_text(encoding="utf-8")
    assert "@@ -1,2 +1,8 @@" in diff
    assert len(HUNK_RE.findall(diff)) == 1
    assert "diff --git a/calc.py b/calc.py" in diff
    assert "--- a/calc.py" in diff and "+++ b/calc.py" in diff
    assert "+def main():" in diff and "-    return a + b" in diff
    artifact = (pack_dir / "artifact.md").read_text(encoding="utf-8")
    assert "@@ -1,2 +1,8 @@" in artifact
    assert "## Commit messages (1)" in artifact and "## Diff" in artifact


def test_pack_metadata_hides_the_packed_refs(pack_dir):
    manifest = load_json(pack_dir / "manifest.json")
    assert manifest["source"]["range"] == "[REDACTED_BRANCH]..HEAD"
    artifact = (pack_dir / "artifact.md").read_text(encoding="utf-8")
    assert "Source: git revision range [REDACTED_BRANCH]..HEAD (1 commit(s))" in artifact
    counts = manifest["redactions"]
    assert counts["author"] >= 1 and counts["email"] >= 1 and counts["path"] == 2
    assert counts["branch"] >= 2 and counts["ref"] >= 4


def test_commit_hashes_and_dates_are_not_packed(git_repo, tmp_path, cli):
    pack_dir = tmp_path / "pack"
    assert cli("pack", "main..HEAD", "--repo", git_repo, "--output", pack_dir)[0] == 0
    head = git(git_repo, "rev-parse", "HEAD").strip()
    commits = (pack_dir / "commits.txt").read_text(encoding="utf-8")
    assert head not in read_pack_text(pack_dir)
    assert head[:7] not in commits
    assert commits.startswith("Commit 1 of 1\nSubject: ")


def test_pack_single_revision_means_rev_to_head(git_repo, tmp_path, cli):
    out = tmp_path / "pack"
    code, _, stderr = cli("pack", "HEAD~1", "--repo", git_repo, "--output", out)
    assert code == 0, stderr
    manifest = load_json(out / "manifest.json")
    assert manifest["source"]["range"] == "HEAD~1..HEAD"
    assert manifest["source"]["commit_count"] == 1


def test_pack_staged_changes(git_repo, tmp_path, cli):
    (git_repo / "calc.py").write_text(
        "def add(a, b):\n    return a + b  # ping ops@example.com about #9\n", encoding="utf-8"
    )
    (git_repo / "unstaged.txt").write_text("not part of the pack\n", encoding="utf-8")
    git(git_repo, "add", "calc.py")
    out = tmp_path / "pack"
    code, _, stderr = cli("pack", "--staged", "--repo", git_repo, "--output", out)
    assert code == 0, stderr
    manifest = load_json(out / "manifest.json")
    assert manifest["source"]["mode"] == "staged"
    assert manifest["source"]["commit_count"] == 0
    assert not (out / "commits.txt").exists()
    diff = (out / "diff.patch").read_text(encoding="utf-8")
    assert "ping [REDACTED_EMAIL] about [REDACTED_REF]" in diff
    assert "unstaged" not in read_pack_text(out)
    assert "staged changes" in (out / "artifact.md").read_text(encoding="utf-8")


def test_pack_files_outside_a_git_repository(tmp_path, cli, monkeypatch):
    work = tmp_path / "plain"
    (work / "docs").mkdir(parents=True)
    (work / "docs" / "design.md").write_text(
        "# Design\n\nOwner: lee@example.com\nDraft at /Users/lee/draft.md (see issues/12)\n",
        encoding="utf-8",
    )
    (work / "notes.txt").write_text("plain notes\n", encoding="utf-8")
    monkeypatch.chdir(work)
    out = tmp_path / "pack"
    code, _, stderr = cli("pack", "--files", "docs/design.md", "notes.txt", "--output", out)
    assert code == 0, stderr
    manifest = load_json(out / "manifest.json")
    assert manifest["source"]["mode"] == "files"
    assert manifest["source"]["context_file_count"] == 2
    assert not (out / "diff.patch").exists()
    design = (out / "context" / "docs" / "design.md").read_text(encoding="utf-8")
    assert (
        design
        == "# Design\n\nOwner: [REDACTED_EMAIL]\nDraft at [REDACTED_PATH] (see [REDACTED_REF])\n"
    )
    artifact = (out / "artifact.md").read_text(encoding="utf-8")
    assert "### context/docs/design.md" in artifact
    assert "   3 | Owner: [REDACTED_EMAIL]" in artifact
    assert "lee" not in read_pack_text(out)


def test_pack_range_plus_context_files_and_directories(git_repo, tmp_path, cli, monkeypatch):
    (git_repo / "docs").mkdir()
    (git_repo / "docs" / "a.md").write_text("alpha\n", encoding="utf-8")
    (git_repo / "docs" / "b.md").write_text("beta\n", encoding="utf-8")
    (git_repo / "docs" / "blob.bin").write_bytes(b"\x00\x01\x02")
    monkeypatch.chdir(git_repo)
    out = tmp_path / "pack"
    code, stdout, stderr = cli("pack", "main..HEAD", "--files", "docs", "--output", out)
    assert code == 0, stderr
    assert (out / "context" / "docs" / "a.md").read_text(encoding="utf-8") == "alpha\n"
    assert (out / "context" / "docs" / "b.md").is_file()
    assert not (out / "context" / "docs" / "blob.bin").exists()
    assert "skipped 1 binary file(s)" in stdout
    assert load_json(out / "manifest.json")["source"]["skipped_binary_files"] == 1


def test_custom_redactions_apply_and_never_reach_the_manifest(git_repo, tmp_path, cli):
    out = tmp_path / "pack"
    code, _, stderr = cli(
        "pack",
        "main..HEAD",
        "--repo",
        git_repo,
        "--output",
        out,
        "--redact",
        "entry point",
        "--redact",
        "calc",
        "--redact-regex",
        r"def\s+main",
        "--title",
        "Calc entry point rework",
        "--description",
        f"{AUTHOR} says this calc change is ready.",
    )
    assert code == 0, stderr
    text = read_pack_text(out)
    assert "entry point" not in text.lower()
    assert "calc" not in text.lower()
    assert not re.search(r"def\s+main", text)
    assert "[REDACTED_CUSTOM]" in text
    assert (
        (out / "artifact.md")
        .read_text(encoding="utf-8")
        .startswith("# Review pack: [REDACTED_CUSTOM] [REDACTED_CUSTOM] rework")
    )
    assert "[REDACTED_AUTHOR] says this [REDACTED_CUSTOM] change is ready." in text

    manifest_text = (out / "manifest.json").read_text(encoding="utf-8")
    for raw in ("entry point", "calc", r"def\s+main", "def\\\\s+main", AUTHOR, BRANCH):
        assert raw.lower() not in manifest_text.lower()
    manifest = json.loads(manifest_text)
    rules = manifest["redaction_rules"]
    assert rules.pop("identity_signals") > 2  # names plus their derived spellings, as a count
    assert rules == {
        "author_names": 2,
        "branch_names": 1,
        "custom_literals": 2,
        "custom_regexes": 1,
        "explicit_authors": 0,
        "not_identity": 0,
        "trusted_commit_authors": False,
    }
    assert manifest["redactions"]["custom"] >= 4
    assert set(manifest["redactions"]) == {
        "author",
        "identity",
        "email",
        "path",
        "branch",
        "ref",
        "custom",
    }


def test_pack_json_output(git_repo, tmp_path, cli):
    out = tmp_path / "pack"
    code, stdout, _ = cli("pack", "main..HEAD", "--repo", git_repo, "--output", out, "--json")
    assert code == 0
    envelope = json.loads(stdout)
    assert envelope["schema"] == "cleanroom.pack/1" and envelope["command"] == "pack"
    assert envelope["ok"] is True and envelope["exit_code"] == 0 and envelope["error"] is None
    payload = envelope["data"]
    assert payload["clean"] is True and payload["leaks"] == []
    assert payload["manifest"]["source"]["mode"] == "range"
    assert payload["pack_dir"] == str(out)
    assert (
        payload["manifest_sha256"]
        == hashlib.sha256((out / "manifest.json").read_bytes()).hexdigest()
    )


def test_pack_default_output_is_a_new_directory(git_repo, cli):
    code, stdout, _ = cli("pack", "main..HEAD", "--repo", git_repo, "--json")
    assert code == 0
    from pathlib import Path

    created = Path(json.loads(stdout)["data"]["pack_dir"])
    try:
        assert created.name.startswith("cleanroom-pack-")
        assert (created / "manifest.json").is_file()
        assert git_repo not in created.parents
    finally:
        import shutil

        shutil.rmtree(created, ignore_errors=True)


def test_pack_fails_when_a_secret_survives_redaction(git_repo, tmp_path, cli):
    token = "ghp_" + "a1B2c3D4" * 5
    (git_repo / "settings.py").write_text(f'GITHUB = "{token}"\n', encoding="utf-8")
    git(git_repo, "add", "settings.py")
    out = tmp_path / "pack"
    code, stdout, stderr = cli("pack", "--staged", "--repo", git_repo, "--output", out)
    assert code == 1
    assert "leak check FAILED" in stderr
    assert "diff.patch:" in stderr and "[secret] secret.github-token" in stderr
    assert token not in stdout and token not in stderr
    assert load_json(out / "manifest.json")["leak_check"]["status"] == "failed"


def test_pack_usage_errors_exit_2(git_repo, tmp_path, cli):
    assert cli("pack", "--repo", git_repo)[0] == 2
    assert cli("pack", "main..HEAD", "--staged", "--repo", git_repo)[0] == 2
    assert cli("pack", "no-such-ref..HEAD", "--repo", git_repo)[0] == 2
    assert cli("pack", "HEAD..HEAD", "--repo", git_repo)[0] == 2
    assert cli("pack", "--files", tmp_path / "missing.txt")[0] == 2
    plain = tmp_path / "plain"
    plain.mkdir()
    code, _, stderr = cli("pack", "HEAD~1..HEAD", "--repo", plain)
    assert code == 2 and "not a git repository" in stderr
    busy = tmp_path / "busy"
    busy.mkdir()
    (busy / "keep.txt").write_text("x", encoding="utf-8")
    code, _, stderr = cli("pack", "main..HEAD", "--repo", git_repo, "--output", busy)
    assert code == 2 and "not empty" in stderr
    assert (busy / "keep.txt").read_text(encoding="utf-8") == "x"
