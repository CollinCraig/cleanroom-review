# Changelog

All notable changes to this project are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Tag-triggered release workflow: tests on Python 3.10, 3.12, and 3.13,
  builds the sdist and wheel, checks them with `twine check --strict`, smoke
  tests the installed wheel, creates the GitHub release, and publishes to PyPI
  through Trusted Publishing when the `PYPI_PUBLISH` repository variable is
  `true`. It refuses a tag that does not match the package version or this
  changelog, and it never overwrites an existing release.
- CI builds the wheel and smoke tests it from a fresh virtual environment on
  Python 3.10 and 3.13.
- `scripts/wheel_smoke.py`, `scripts/check_release.py`, and
  `scripts/readme_demo.py`, the offline demo shown in the README.
- `docs/assets/cleanroom-preview.png`, rendered from real CLI output by
  `docs/assets/render_preview.py`.
- Agent-first CLI: `--json` on every command prints one envelope on stdout,
  stable error codes, and exit codes 0 (pass), 1 (check failed), 2 (bad input
  or unusable pack), 3 (internal error).
- Identity module: derives the usual spellings of a name and independently
  scans the finished pack for them with plain string matching.
- Secret rules for Stripe, Slack, Google API keys, and JSON Web Tokens.
- `cleanroom selftest`, an offline check of the installation.
- `--expect-manifest-sha256` on `run` and `verify-pack`.

### Changed

- Names from commit metadata are replaced in commit messages, title, and
  description only, never inside diffs or files, so a commit author cannot
  blank out code. `--author`, `--trust-commit-authors`, and `--not-identity`
  are the explicit overrides.
- `run` refuses (exit 2) a pack whose manifest is not marked clean, whose
  files changed, or whose manifest hash does not match. `verify-pack` treats
  a missing manifest as a finding.
- Prompt delimiters carry a random token per run, so pack content cannot
  contain a valid end marker.
- Judges start with an allowlisted environment (`--pass-env` to extend) and
  their CLI's lock-down flags.
- README: badges, preview image, install from Git with `uvx` or `pipx`, a
  copy-paste offline demo, and agent skill install steps. Links are absolute
  so they also work on PyPI.
- The README is now a short landing page. The full command, redaction,
  isolation, gate, rubric, judge adapter, and CI reference moved to
  `docs/REFERENCE.md`.

### Security

- Programs are never started from the folder under review: git, judge CLIs,
  and `taskkill` are started by absolute path, and matches inside the current
  directory, the git work tree, the repository under review, or the pack are
  refused.
- The review parser no longer drops findings after a stray header, recovers
  tagged findings outside the FINDINGS section, and fails the gate when that
  happens or when FINDINGS is missing. Unbracketed, escaped, and labelled
  blockers count as blockers.
- More home path, email, and tracker reference spellings are redacted and
  scanned, including Windows profile roots in any letter case, UNC shares,
  fullwidth and obfuscated emails, and chained references.
- Identity matching folds case, accents, fullwidth forms, common Cyrillic and
  Greek lookalikes, and zero-width characters.
- Redaction, scan, and parser patterns that were quadratic on long inputs now
  run in linear time.
- A symlink or junction that leads outside a `--files` folder is refused.

## [0.1.0] - 2026-12-08

### Added

- The `cleanroom` CLI: `pack`, `verify-pack`, `run`, `gate`, and `rubrics`,
  with judge adapters for Claude, Codex, and Gemini, a
  deterministic `mock` judge, and custom commands.
- Built-in rubrics: `pr`, `ardupilot`, `security`, `writing-voice`, `pcb`.
- Ubuntu CI on Python 3.10 and 3.12, the discoverable agent skill in
  `.agents/skills/`, and the command reference in `llms.txt`.
- Standalone review presets for code PRs, sites and portfolios, writing, and
  repository gardening.

[Unreleased]: https://github.com/CollinCraig/cleanroom-review/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/CollinCraig/cleanroom-review/releases/tag/v0.1.0
