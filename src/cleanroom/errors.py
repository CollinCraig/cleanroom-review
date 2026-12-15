"""Exit codes and the single user-facing error type.

The exit code says which kind of thing happened, so a calling agent can branch
on it without reading text:

    0  pass      the command did its job and every check passed
    1  failed    a check ran and failed (leak found, gate failed, judge failed)
    2  input     bad arguments, unusable input, or a pack that must not be used
    3  internal  an unexpected error inside cleanroom itself
"""

from __future__ import annotations

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_USAGE = 2
EXIT_INTERNAL = 3

EXIT_CODE_HELP = (
    "Exit codes: 0 pass; 1 a check failed (leak, gate, judge); "
    "2 bad input or unusable pack; 3 internal error."
)

_DEFAULT_CODES = {EXIT_FAIL: "check_failed", EXIT_USAGE: "bad_input", EXIT_INTERNAL: "internal"}


class CleanroomError(Exception):
    """A failure that should be reported to the user and mapped to an exit code.

    `code` is a stable machine-readable slug carried in the `--json` envelope.
    """

    def __init__(self, message: str, exit_code: int = EXIT_USAGE, code: str | None = None) -> None:
        super().__init__(message)
        self.exit_code = exit_code
        self.code = code or _DEFAULT_CODES.get(exit_code, "error")
