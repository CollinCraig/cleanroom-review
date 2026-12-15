"""`cleanroom verify-pack` and the leak scanner."""

from __future__ import annotations

import json

import pytest

from cleanroom.patterns import default_leak_rules
from cleanroom.scan import scan_line, scan_pack

# Secret-shaped strings are assembled at runtime so this file holds no token-like text.
GITHUB_TOKEN = "ghp_" + "a1B2c3D4" * 5
GITHUB_PAT = "github_pat_" + "11ABCDEFG0" + "x9Y8z7W6v5U4" * 3
SK_KEY = "sk-" + "proj-" + "Ab12Cd34Ef56Gh78Ij90"
AWS_KEY = "AKIA" + "IOSFODNN7EXAMPL1"
BEARER = "Authorization: Bearer " + "eyJhbGciOi" + "JIUzI1NiIsInR5cCI6IkpXVCJ9"
PRIVATE_KEY = "-----BEGIN " + "RSA PRIVATE KEY-----"
API_ASSIGNMENT = 'api_key = "' + "9f8e7d6c5b4a3f2e1d0c" + '"'
ENV_ASSIGNMENT = "export DB_PASSWORD=" + "hunter2hunter2hunter2"
STRIPE_KEY = "sk_" + "live_" + "4eC39HqLyjWDarjtT1zdp7dc"
SLACK_TOKEN = "xox" + "b-" + "2048273645-918273645564-AbCdEfGhIjKl"
GOOGLE_KEY = "AIza" + "SyD4" + "x9Kq2LmN8pQrS7tUvW1yZ3aBcD5eFgH"
JWT = ".".join(["eyJ" + "hbGciOiJIUzI1NiJ9", "eyJ" + "zdWIiOiIxMjM0NTYifQ", "c2lnbmF0dXJlLXZhbHVl"])

LEAKS = [
    ("email", "email.address", "reach me at dana@example.com"),
    ("home-path", "home-path.user-dir", r"log at C:\Users\dana\app.log"),
    ("home-path", "home-path.user-dir", "log at /home/dana/app.log"),
    ("home-path", "home-path.user-dir", "log at /Users/dana/app.log"),
    ("secret", "secret.private-key", PRIVATE_KEY),
    ("secret", "secret.github-token", f"token {GITHUB_TOKEN}"),
    ("secret", "secret.github-pat", f"token {GITHUB_PAT}"),
    ("secret", "secret.sk-key", f"key {SK_KEY}"),
    ("secret", "secret.aws-access-key", f"id {AWS_KEY}"),
    ("secret", "secret.bearer-token", BEARER),
    ("secret", "secret.key-assignment", API_ASSIGNMENT),
    ("secret", "secret.env-assignment", ENV_ASSIGNMENT),
    ("secret", "secret.stripe-key", f"key {STRIPE_KEY}"),
    ("secret", "secret.slack-token", f"token {SLACK_TOKEN}"),
    ("secret", "secret.google-api-key", f"key {GOOGLE_KEY}"),
    ("secret", "secret.jwt", f"session {JWT}"),
]


def inject(pack_dir, text, name="context/extra.txt"):
    target = pack_dir / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"first line is fine\n{text}\n", encoding="utf-8")
    return target


def test_clean_pack_passes(pack_dir, cli):
    code, stdout, _ = cli("verify-pack", pack_dir)
    assert code == 0
    assert stdout.startswith("cleanroom verify-pack: clean (4 files scanned")


@pytest.mark.parametrize(("category", "rule", "text"), LEAKS, ids=[leak[1] for leak in LEAKS])
def test_each_leak_category_is_caught(pack_dir, cli, category, rule, text):
    inject(pack_dir, text)
    code, stdout, _ = cli("verify-pack", pack_dir)
    assert code == 1
    assert "context/extra.txt:2:" in stdout
    assert f"[{category}] {rule}" in stdout
    # the report names the location and rule, never the matched text
    assert text not in stdout
    for raw in (GITHUB_TOKEN, GITHUB_PAT, SK_KEY, AWS_KEY, "dana"):
        assert raw not in stdout


def test_json_report_has_locations_but_no_matched_text(pack_dir, cli):
    inject(pack_dir, f"owner dana@example.com token {GITHUB_TOKEN}")
    code, stdout, _ = cli("verify-pack", pack_dir, "--json")
    assert code == 1
    envelope = json.loads(stdout)
    assert envelope["ok"] is False and envelope["exit_code"] == 1
    assert envelope["error"]["code"] == "leak_found"
    payload = envelope["data"]
    assert payload["clean"] is False
    assert payload["files_scanned"] == 5
    found = {(f["file"], f["line"], f["category"], f["rule"]) for f in payload["findings"]}
    assert ("context/extra.txt", 2, "email", "email.address") in found
    assert ("context/extra.txt", 2, "secret", "secret.github-token") in found
    assert all(
        set(f) == {"file", "line", "column", "category", "rule"} for f in payload["findings"]
    )
    assert "dana" not in stdout and GITHUB_TOKEN not in stdout


def test_custom_literal_and_regex_are_checked(pack_dir, cli):
    inject(pack_dir, "internal codename Bluebird, ticket OPS-4417")
    assert cli("verify-pack", pack_dir)[0] == 0

    code, stdout, _ = cli("verify-pack", pack_dir, "--redact", "bluebird")
    assert code == 1
    assert "context/extra.txt:2:19: [custom] custom.literal-1" in stdout
    assert "bluebird" not in stdout.lower()

    code, stdout, _ = cli("verify-pack", pack_dir, "--redact-regex", r"OPS-\d+")
    assert code == 1
    assert "[custom] custom.regex-1" in stdout
    assert "OPS-" not in stdout

    assert cli("verify-pack", pack_dir, "--redact", "not-present-anywhere")[0] == 0


def test_leak_in_a_file_name_is_reported(pack_dir, cli):
    inject(pack_dir, "harmless", name="context/from-dana@example.com/note.txt")
    code, stdout, _ = cli("verify-pack", pack_dir)
    assert code == 1
    assert "[email] email.address" in stdout


def test_placeholders_and_documentation_examples_are_not_leaks(pack_dir, cli):
    inject(
        pack_dir,
        "[REDACTED_EMAIL] at [REDACTED_PATH]; docs say /home/<name>/x, C:\\Users\\%USERNAME%, "
        "prefixes ghp_, github_pat_, sk-, AKIA; token = get_token_from_environment()",
    )
    assert cli("verify-pack", pack_dir, "--redact", "REDACTED")[0] == 0


def test_tampered_or_missing_packed_file_fails_integrity(pack_dir, cli):
    diff = pack_dir / "diff.patch"
    diff.write_text(diff.read_text(encoding="utf-8") + "+appended later\n", encoding="utf-8")
    code, stdout, _ = cli("verify-pack", pack_dir)
    assert code == 1
    assert "diff.patch:0:0: [integrity] integrity.checksum-mismatch" in stdout

    (pack_dir / "commits.txt").unlink()
    code, stdout, _ = cli("verify-pack", pack_dir)
    assert code == 1
    assert "commits.txt:0:0: [integrity] integrity.missing-file" in stdout


def test_verify_pack_works_on_a_plain_directory(tmp_path, cli):
    (tmp_path / "note.md").write_text("nothing to see\n", encoding="utf-8")
    assert cli("verify-pack", tmp_path, "--no-manifest")[0] == 0
    (tmp_path / "note.md").write_text("mail kim@example.com\n", encoding="utf-8")
    assert cli("verify-pack", tmp_path, "--no-manifest")[0] == 1


def test_verify_pack_usage_errors(tmp_path, cli):
    assert cli("verify-pack", tmp_path / "missing")[0] == 2
    assert cli("verify-pack", tmp_path, "--redact-regex", "(broken")[0] == 2


def test_scan_reports_one_finding_per_rule_per_line(tmp_path):
    (tmp_path / "a.txt").write_text("a@example.com b@example.com\n", encoding="utf-8")
    result = scan_pack(tmp_path)
    assert [(f.line, f.column, f.rule) for f in result.findings] == [(1, 1, "email.address")]


def test_ordinary_code_does_not_trip_secret_rules():
    rules = default_leak_rules(home="/nonexistent/home")
    for line in (
        "password = models.CharField(max_length=128)",
        "token = get_token_from_environment(request)",
        "api_key = settings.API_KEY_V2",
        'secret_name = "database-credentials-name"',
        "MAX_TOKENS=4096",
        ".sk-folding-cube-spinner-container { color: red; }",
        "Bearer authentication is described in the documentation",
        "sha256: 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
        "risk_level = sk_live_mode_enabled_for_checkout",
        "xoxo-and-other-greetings-in-the-readme",
        "const AIzaExample = load()",
    ):
        assert scan_line(line, rules) == [], line


def test_missing_manifest_is_a_finding_not_a_clean_pack(pack_dir, cli):
    (pack_dir / "manifest.json").unlink()
    code, stdout, _ = cli("verify-pack", pack_dir)
    assert code == 1
    assert "manifest.json:0:0: [integrity] integrity.manifest-missing" in stdout


def test_manifest_hash_can_be_pinned(pack_dir, cli):
    import hashlib

    good = hashlib.sha256((pack_dir / "manifest.json").read_bytes()).hexdigest()
    assert cli("verify-pack", pack_dir, "--expect-manifest-sha256", good)[0] == 0
    code, stdout, _ = cli("verify-pack", pack_dir, "--expect-manifest-sha256", "0" * 64)
    assert code == 1 and "integrity.manifest-hash-mismatch" in stdout
    assert cli("verify-pack", pack_dir, "--expect-manifest-sha256", "nothex")[0] == 2


def test_verify_pack_looks_for_a_named_author_in_any_spelling(pack_dir, cli):
    assert cli("verify-pack", pack_dir, "--author", "Dana Whitlock")[0] == 0
    inject(pack_dir, "ping @danawhitlock or see code.example.org/dwhitlock/tool")
    code, stdout, _ = cli("verify-pack", pack_dir, "--author", "Dana Whitlock")
    assert code == 1
    assert "context/extra.txt:2:" in stdout and "[identity] identity.handle-" in stdout
    assert "whitlock" not in stdout.lower()
