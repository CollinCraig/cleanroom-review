"""Unit tests for the redactor."""

from __future__ import annotations

import pytest

from cleanroom.errors import CleanroomError
from cleanroom.redact import Redactor, scrub_text


def redact(text: str, **kwargs) -> str:
    return Redactor(**kwargs).redact(text)


@pytest.mark.parametrize(
    "text",
    [
        "contact jane.tester@example.com today",
        "From: First.Last+tag@sub.example.org",
        "+bob@example.org",
        "git@code.example.com:team/repo.git",
    ],
)
def test_emails_are_redacted(text):
    out = redact(text)
    assert "[REDACTED_EMAIL]" in out
    assert "@example" not in out and "@sub." not in out and "@code." not in out


def test_email_redaction_keeps_the_diff_marker():
    assert redact("+bob@example.org wrote this") == "+[REDACTED_EMAIL] wrote this"
    assert redact("-bob@example.org wrote this") == "-[REDACTED_EMAIL] wrote this"


def test_retina_asset_names_are_not_emails():
    assert redact("logo@2x.png") == "logo@2x.png"


@pytest.mark.parametrize(
    "path",
    [
        r"C:\Users\alice\project\main.py",
        r"c:\users\alice\project",
        "C:/Users/alice/project/main.py",
        r"C:\\Users\\alice\\AppData\\Local",
        "/c/Users/alice/project",
        "/mnt/c/Users/alice/project",
        "/home/alice/project/main.py",
        "/Users/alice/Library/Caches",
        "/home/alice",
    ],
)
def test_home_paths_are_redacted(path):
    out = redact(f'open("{path}")')
    assert out == 'open("[REDACTED_PATH]")'
    assert "alice" not in out


def test_home_path_on_removed_diff_line_and_trailing_punctuation():
    assert redact("-/home/alice/x.py") == "-[REDACTED_PATH]"
    assert redact("(see /home/alice/x.py).") == "(see [REDACTED_PATH])."


@pytest.mark.parametrize(
    "text",
    [
        "src/home/index.js",
        "https://example.com/home/page",
        "/home/<name>/project",
        "/home/$USER/project",
        r"C:\Users\%USERNAME%\project",
        "GET /users/42/profile",
    ],
)
def test_non_user_paths_are_left_alone(text):
    assert redact(text) == text


def test_current_home_directory_is_redacted_wherever_it_lives():
    out = redact("cache at /srv/people/zed/cache/db", home="/srv/people/zed")
    assert out == "cache at [REDACTED_PATH]"
    out = redact(r"cache at D:\profiles\zed\cache", home=r"D:\profiles\zed")
    assert out == "cache at [REDACTED_PATH]"


def test_author_names_are_redacted_case_insensitively():
    out = redact(
        "Written by Jane Q. Tester and reviewed by JANE Q.  TESTER.", authors=["Jane Q. Tester"]
    )
    assert out == "Written by [REDACTED_AUTHOR] and reviewed by [REDACTED_AUTHOR]."


def test_author_name_respects_word_boundaries():
    assert redact("the bobcat ran", authors=["bob"]) == "the bobcat ran"
    assert redact("ask bob.", authors=["bob"]) == "ask [REDACTED_AUTHOR]."


def test_generic_author_names_are_not_redacted():
    redactor = Redactor(authors=["root", "user", "Unknown"])
    assert redactor.author_count == 0
    assert redactor.redact("the root user is unknown") == "the root user is unknown"


def test_branch_names_are_redacted_but_generic_ones_are_not():
    redactor = Redactor(branches=["feature/falcon-telemetry", "main"])
    assert redactor.branch_count == 1
    out = redactor.redact("Merge branch 'feature/falcon-telemetry' into main; int main() {}")
    assert out == "Merge branch '[REDACTED_BRANCH]' into main; int main() {}"
    assert (
        redactor.redact("push origin/feature/falcon-telemetry") == "push origin/[REDACTED_BRANCH]"
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("fixes #123", "fixes [REDACTED_REF]"),
        ("see GH-123 now", "see [REDACTED_REF] now"),
        ("merged in PR #123.", "merged in [REDACTED_REF]."),
        ("pull/123 and issues/456", "[REDACTED_REF] and [REDACTED_REF]"),
        ("acme/widgets#99 broke", "[REDACTED_REF] broke"),
        ("https://code.example.com/acme/widgets/pull/123 landed", "[REDACTED_REF] landed"),
        ("https://code.example.com/acme/widgets/issues/9#note-4", "[REDACTED_REF]"),
        ("+closes #7", "+closes [REDACTED_REF]"),
    ],
)
def test_tracker_references_are_redacted(text, expected):
    assert redact(text) == expected


def test_html_entities_and_anchors_are_not_tracker_references():
    assert redact("&#123; and page#123") == "&#123; and page#123"


@pytest.mark.parametrize(
    "header",
    [
        "@@ -1,5 +1,7 @@",
        "@@ -12 +12 @@",
        "@@@ -1,5 -1,6 +1,9 @@@",
    ],
)
def test_hunk_headers_survive_even_hostile_custom_regexes(header):
    redactor = Redactor(regexes=[r"\d+", r"@@"])
    line = f"{header} def handler(request):  # see #42\n"
    out = redactor.redact(line)
    assert out.startswith(header + " ")
    assert out == f"{header} def handler(request):  # see [REDACTED_REF]\n"


def test_hunk_header_context_is_still_redacted():
    out = redact("@@ -1,5 +1,7 @@ owner = 'dev@example.com'\n")
    assert out == "@@ -1,5 +1,7 @@ owner = '[REDACTED_EMAIL]'\n"


def test_custom_literals_and_regexes():
    redactor = Redactor(literals=["Project Falcon"], regexes=[r"ACME-\d+"])
    out = redactor.redact("project falcon ships ACME-4412 and ACME-7")
    assert out == "[REDACTED_CUSTOM] ships [REDACTED_CUSTOM] and [REDACTED_CUSTOM]"
    assert redactor.counts["custom"] == 3


def test_overlapping_rules_leave_no_fragment_behind():
    redactor = Redactor(branches=["feature/falcon-telemetry"], literals=["falcon"])
    out = redactor.redact("on feature/falcon-telemetry today")
    assert out == "on [REDACTED_BRANCH] today"
    assert "feature" not in out and "telemetry" not in out


def test_redaction_is_idempotent_and_counts_each_replacement_once():
    redactor = Redactor(authors=["Jane Tester"], literals=["author"])
    once = redactor.redact("Jane Tester <jane@example.com> fixed #5 in /home/jane/x")
    assert once == "[REDACTED_AUTHOR] <[REDACTED_EMAIL]> fixed [REDACTED_REF] in [REDACTED_PATH]"
    counts = dict(redactor.counts)
    assert counts == {
        "author": 1,
        "identity": 0,
        "email": 1,
        "path": 1,
        "branch": 0,
        "ref": 1,
        "custom": 0,
    }
    assert redactor.redact(once) == once
    assert redactor.counts == counts


def test_line_endings_and_blank_lines_are_preserved():
    text = "a@example.com\r\n\r\n  \nlast line without newline"
    assert redact(text) == "[REDACTED_EMAIL]\r\n\r\n  \nlast line without newline"


@pytest.mark.parametrize("pattern", ["(unclosed", "a*", ""])
def test_bad_custom_regexes_are_rejected(pattern):
    with pytest.raises(CleanroomError):
        Redactor(regexes=[pattern])


def test_empty_custom_literal_is_rejected():
    with pytest.raises(CleanroomError):
        Redactor(literals=["  "])


def test_scrub_text_removes_emails_and_paths_only():
    out = scrub_text("judge saw /home/zoe/tmp and zoe@example.com in #12")
    assert out == "judge saw [REDACTED_PATH] and [REDACTED_EMAIL] in #12"
