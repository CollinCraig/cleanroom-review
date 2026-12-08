"""Exit codes and the single user-facing error type."""

from __future__ import annotations

EXIT_OK = 0  # success, clean pack, gate passed
EXIT_FAIL = 1  # a check failed: leak found, gate failed, rotation blocked, judge failed
EXIT_USAGE = 2  # bad arguments or unusable input


class CleanroomError(Exception):
    """A failure that should be reported to the user and mapped to an exit code."""

    def __init__(self, message: str, exit_code: int = EXIT_USAGE) -> None:
        super().__init__(message)
        self.exit_code = exit_code
