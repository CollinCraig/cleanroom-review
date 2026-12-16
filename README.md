# cleanroom-review

[![CI](https://github.com/CollinCraig/cleanroom-review/actions/workflows/ci.yml/badge.svg)](https://github.com/CollinCraig/cleanroom-review/actions/workflows/ci.yml)

Blind, vendor-rotated cold reviews for diffs and documents.

`cleanroom` packs a change into a redacted bundle, hands it to judges from
other model vendors when you specify the author's vendor, runs each judge in an empty
scratch directory, and turns their verdicts into a pass/fail gate.

- Python 3.10+, standard library only, no runtime dependencies.
- Works offline with a deterministic `mock` judge.
- MIT licensed. See [LICENSE](LICENSE).

The [CLI rubrics](rubrics/) define the verdict format used by the automated
gate. For reviews in web chats or IDEs, use the [standalone presets](presets/)
and the [manual review workflow](SKILL.md#manual-review-workflow).

| Standalone preset | Review focus |
| --- | --- |
| [Code PR](presets/code-pr.md) | Verbatim diff and optional read-only upstream context |
| [Site and portfolio](presets/site-portfolio.md) | Role-specific hiring feedback |
| [Writing](presets/writing.md) | Technical drafts and documentation |
| [Repo gardening](presets/repo-gardening.md) | Repository instructions, scripts, and checks |

## Quickstart

From the CLI source checkout (the directory containing `pyproject.toml`):

```
pipx install .
```

Then, inside a git repository:

```
cleanroom pack origin/main..HEAD --output .cleanroom/pack
cleanroom run --pack .cleanroom/pack --judges codex,gemini --rubric pr --author-vendor anthropic
cleanroom gate --report .cleanroom/pack/cleanroom-report.json
```

Add `.cleanroom/` to your `.gitignore`. `pack` writes the redacted bundle and leak-checks it. `run` needs the judge
CLIs you name (`codex`, `gemini`, `claude`) installed and signed in. `gate`
exits 0 on pass and 1 on fail.

`cleanroom selftest` checks an installation offline in under a second.

To try it with no model access at all:

```
cleanroom run --pack .cleanroom/pack --judges mock --rubric pr
```

Other ways to run it from the CLI source checkout:

```
pip install .
uvx --from . cleanroom --help
```

## What judges see

Each judge receives a neutral opener, the rubric, and the redacted artifact.
Use the author-vendor option to exclude the vendor that wrote the change.
Starting in an empty directory reduces incidental workspace context. A judge
can still see settings or files its own CLI makes available, and judges from
different vendors can share blind spots.

## How it works

```
  your repo                                              judges (other vendors)
 +-----------+   pack    +-------------------+   run   +--------------------+
 | git range | --------> | cold pack         | ------> | codex   (openai)   |
 | --staged  |  redact   |  manifest.json    | opener  |  empty scratch dir |
 | --files   |  + scan   |  artifact.md      | +rubric +--------------------+
 +-----------+           |  diff.patch       | +pack   | gemini  (google)   |
                         |  commits.txt      |         |  empty scratch dir |
                         |  context/...      |         +--------------------+
                         +-------------------+                   |
                               ^      |                          v
                               |      | leak scan      +--------------------+
                          verify-pack | before run     | cleanroom-report   |
                                      v                |  verdict, score,   |
                               blocked if leak or      |  findings, receipt |
                               same vendor as author   +--------------------+
                                                                 |
                                                                 v  gate
                                                       pass (0) / fail (1)
                                                       + scorecard
```

## Commands

Every command uses the same exit codes:

| Code | Meaning |
| --- | --- |
| 0 | Pass: the command did its job and every check passed |
| 1 | A check ran and failed: a leak was found, the gate failed, a judge did not complete |
| 2 | Bad input: wrong arguments, an unreadable report, or a pack that must not be used |
| 3 | Internal error in cleanroom itself (set `CLEANROOM_DEBUG=1` for a traceback) |

Every command also accepts `--json`. It prints one envelope on stdout and
moves all human-readable text to stderr:

```json
{
  "schema": "cleanroom.gate/1",
  "command": "gate",
  "ok": false,
  "exit_code": 1,
  "data": {"passed": false, "verdict": "FAIL", "reasons": ["1 blocker finding(s)"]},
  "error": {"code": "gate_failed", "message": "1 blocker finding(s)"}
}
```

`data` is the command's result and is present on failed checks too. `error`
is `null` on success. Its `code` is stable: `usage`, `bad_input`,
`leak_found`, `pack_not_clean`, `path_escape`, `malformed_report`,
`judge_failed`, `gate_failed`, `selftest_failed`, `internal_error`. Usage
errors produce an envelope as well.

### `cleanroom pack [rev_range]`

```
cleanroom pack origin/main..HEAD
cleanroom pack --staged --title "Retry logic for uploads"
cleanroom pack --files docs/design.md notes.md        # works outside git
cleanroom pack HEAD~3..HEAD --files README.md --redact "Project Falcon" --redact-regex "ACME-\d+"
```

A single revision `X` means `X..HEAD`. Give the range before `--files`.
Without `--output`, the pack goes to a new temporary directory, and the path
is printed.

What gets replaced:

| Found in the input | Becomes |
| --- | --- |
| Names: `user.name`, `--author`, and the author, committer, and `Signed-off-by` style trailer names of the packed commits (the trailer lines themselves are dropped), plus each word of a multi-word name | `[REDACTED_AUTHOR]` |
| Other spellings of those people and of you: handles derived from a name (`janetester`, `jane-tester`, `jtester`), email local parts, the owner in your git remote URLs, your login name, and your host name | `[REDACTED_IDENTITY]` |
| Email addresses, including non-ASCII and fullwidth spellings, `%40`, `name(at)example.com` style obfuscation, and addresses behind separators such as `+_name@...` (the separators and any diff marker stay) | `[REDACTED_EMAIL]` |
| `C:\Users\<name>\...` (also `Profiles` and `Documents and Settings`, in any letter case, names with spaces, any drive), UNC profile shares, `/home/<name>/...`, `/Users/<name>/...`, `/root`, `/var/home` and similar roots, `~name/`, forward-slash and escaped variants (including after `-I`, `-L`, or an escaped `\n`), and the current home directory | `[REDACTED_PATH]` |
| The current branch, refs named in the range, and those names wherever they appear in the text | `[REDACTED_BRANCH]` |
| `#123`, `GH-123`, `PR #123`, `pull/123`, `issues/123`, and tracker URLs | `[REDACTED_REF]` |
| `--redact` literals (case-insensitive) and `--redact-regex` matches | `[REDACTED_CUSTOM]` |

Names, handles, and emails are matched after folding case, accents (NFC or
NFD), fullwidth forms, common Cyrillic and Greek lookalike letters, and
zero-width characters, so those spellings do not slip past the redactor or the
scanner. Context files whose names redact to the same name are both kept, with
a numeric suffix.

Diff hunk headers (`@@ -1,5 +1,7 @@`) are never altered. Common branch names
such as `main` are redacted where the pack states its source, but not inside
code, so `int main()` survives.

**Who may change code.** Commit metadata is written by whoever made the
change under review, so it is not allowed to decide what the judges see. A
commit author named `eval` must not be able to blank out a call to `eval`.
The rule:

| Source of the name | Commit messages, title, description | Diff and `--files` content |
| --- | --- | --- |
| `--author NAME` | replaced | replaced, exactly as typed |
| Your git config, remote owner, login, host name | replaced | replaced, unless the value reads as code (`eval`, `subprocess.run`, `shell_exec`) |
| Commit author, committer, trailers, and their email handles | replaced | never replaced |

After redaction a second, independent scan searches the whole pack for every
one of those spellings with plain string matching. It shares no regex with
the redactor. If a name from commit metadata still sits in the code, the pack
fails with exit 1 and an `[identity]` finding that gives the location and
never the matched text. You then decide:

- `--author "Dana Whitlock"` redacts that name everywhere.
- `--trust-commit-authors` does the same for every commit author and email handle.
- `--not-identity tester` says a token is an ordinary word: never redact or flag it.

The artifact tells the judges how many identity placeholders sit inside code
lines, and the manifest records the same count.

Redaction is mechanical and has limits. It derives the usual spellings of a
name, but it does not know an unrelated handle, your employer, or a project
codename unless you pass them with `--author` or `--redact`. Bare code words
(`max`, `long`) and role mailboxes (`work`, `dev`) are not treated as
identity, and neither is the project's own name. It does not remove secrets:
if the diff contains a token or private key, the built-in leak scan fails the
pack with exit 1 so you can fix the source.

A symlink or junction inside a `--files` folder that leads outside that
folder is refused with exit 2. Links that stay inside it are packed.

The pack directory:

| File | Contents |
| --- | --- |
| `artifact.md` | The single document a judge reads: title, stated intent, commit messages, diff, context files with line numbers |
| `diff.patch` | The redacted diff on its own |
| `commits.txt` | Redacted commit subjects and bodies, with no hashes, authors, or dates |
| `context/...` | Redacted copies of `--files` |
| `manifest.json` | Redaction counts by category and a SHA-256 for each file |

`manifest.json` never stores `--redact` strings, regexes, discovered names,
or any redacted value. It also records the redacted title, source details, file sizes, checksums, and scan status.
`pack` prints the manifest's own SHA-256. Pass it to `run` or `verify-pack`
with `--expect-manifest-sha256` to prove the pack was not edited in between.

### `cleanroom verify-pack <pack_dir>`

Scans every file (and file name) in the directory for email addresses, user
home paths, and common secret shapes: private key headers, `ghp_` and
`github_pat_` tokens, `sk-` keys, Stripe `sk_live_` keys, Slack `xox` tokens,
Google `AIza` keys, JSON Web Tokens, `AKIA` access key IDs, bearer tokens, and
key or password assignments. Add `--redact` and `--redact-regex` to check for
your own strings. It also compares each file against the manifest checksums.
A missing manifest is a finding; use `--no-manifest` to scan a plain
directory.

A pack does not record whose identity was removed, so `verify-pack` cannot
look for names by itself. Pass `--author "Jane Tester"` to search for that
name and its common spellings. The full identity scan runs inside `pack`,
where the names are known, and its result is stored in the manifest.

Findings print as `file:line:column: [category] rule`. The matched text is
never printed. `--json` gives the same data for scripts.

### `cleanroom run`

```
cleanroom run --pack <dir> --judges codex,gemini --rubric pr --author-vendor anthropic
```

In order, `run`:

1. Refuses the pack with exit 2 unless its manifest records a clean leak
   check, every file matches its checksum, and a fresh scan finds nothing.
   `--allow-unclean-pack` overrides the first condition only.
2. Maps each judge to a vendor and stops if one matches `--author-vendor`.
3. Creates a new empty scratch directory per judge and confirms it is empty.
4. Starts each judge with that directory as its working directory and an
   allowlisted environment. The prompt (neutral opener, rubric, `artifact.md`)
   arrives on stdin, or as a read-only file outside the scratch directory for
   custom commands.
5. Lists the scratch directory afterwards and records an isolation receipt.
6. Parses each response and writes the report.

**Prompt delimiters.** The rubric and the pack are fenced by marker lines
that carry a random token generated for each run, and the judge is told that
only markers with that token are real. Pack content cannot contain a valid
end marker. If the pack holds text that imitates a marker, the report counts
it under `preflight.delimiter_lookalikes` and adds a warning.

**What isolation means here.** It is not an OS sandbox. Each judge:

- starts in an empty directory, checked before and after the run;
- receives only basic system variables (`PATH`, home and temp locations,
  locale, proxy and certificate settings) plus its own vendor's variables
  (`ANTHROPIC_*` and `CLAUDE_*`, `OPENAI_*` and `CODEX_*`, `GEMINI_*` and
  `GOOGLE_*`). Other tokens and cloud credentials in your shell are withheld.
  Use `--pass-env NAME` to let one through;
- is started with its own CLI's lock-down flags (see Judge adapters);
- is started by absolute path, found on `PATH` but never in the current
  directory, a relative `PATH` entry, the git work tree you are in, or the
  pack. `git` is found the same way, so a `git.exe` or `gemini.exe` committed
  to the repository under review is never run. A program named by path in
  `--custom-cmd` is used as given.

The judge process still runs as you. It can read your home directory, where
its own login lives, unless its CLI stops it, and a custom command gets
whatever that command does. For a hard boundary, run `cleanroom run` inside a
container or VM. On Windows the default scratch location is inside your user
profile, so its path contains your account name; set `--scratch-root` or
`CLEANROOM_SCRATCH_ROOT` to move it. The report records
`preflight.scratch_under_home`, and for each judge the command line that was
run (with local paths replaced) and the names, never the values, of the
environment variables it received.

Judges run in parallel; use `--sequential` to run them one at a time and
`--timeout <seconds>` (default 600) to bound each one. A judge that fails or
times out is recorded with `status: error` or `status: timeout`. Nothing is
substituted for it. `run` exits 1 if any judge did not complete. A CLI that
rejects a lock-down flag fails that way too, so an old judge CLI cannot run
unprotected without you noticing.

**Vendor rotation.** `claude` is `anthropic`, `codex` is `openai`, `gemini` is
`google`. `--author-vendor` accepts those vendor names or the tool names. A
judge from the author's vendor blocks the run unless you pass
`--allow-same-vendor`, which prints a warning and marks that seat
`same_vendor: true` in the report. Duplicate judge names are rejected, and two
judges from one vendor produce a warning. Without `--author-vendor`, rotation
is not enforced and the report says so.

**The report** goes to `<pack_dir>/cleanroom-report.json` unless you pass
`--output <path>` or `--stdout`. `--markdown <path>` also writes a scorecard.
Each judge entry has `status`, `verdict`, `score` (`null` if the judge gave
none), `findings` with `severity`, `file`, `line`, `claim`, and `fix`,
`strengths`, `parse_warnings`, the raw output, and an `isolation_receipt`:

```json
{
  "scope": "working-directory-only",
  "scratch_id": "cleanroom-judge-k2x9",
  "clean_before": true,
  "clean_after": false,
  "unexpected_files": ["notes.txt"],
  "unexpected_file_count": 1,
  "kept": false
}
```

The receipt proves what its `scope` says: the working directory was empty
before and after. It says nothing about what else the judge read.

The CLI scrubs recognized email addresses and home paths from judge output.
Inspect the report before sharing it.

### `cleanroom gate --report <json>`

Prints consensus findings first (the same `file:line` flagged by two or more
judges), then a per-judge table, then the reasons for the result.

The gate fails if any voting judge:

- failed, timed out, or gave no parseable verdict
- returned `REQUEST-CHANGES` or `CLOSE-IT`
- reported a `blocker` finding
- gave a review with no FINDINGS section at all, whatever else it recovered
- had a tagged finding outside its FINDINGS section, on any line, bullet or
  not, including the text after a header such as `SUMMARY: [blocker] ...` (the
  structure of the review did not hold, so untagged findings may have been
  lost with it)

and if any judge left files in its scratch directory.

Judges do not always lead with the severity tag. `- app.py:4 [blocker] ...`
and `- **Blocker** app.py:5 ...` both count as blockers, and an untagged
finding that calls itself a blocker is counted as one, with a parse warning.
Escaped tags (`\[blocker\]`) and labels (`Blocker:`, `Blocker - `,
`Blockers:`) count wherever a clause starts, including after `SUMMARY:` or on
an indented line; a label that says `none` does not. A finding with two tags
counts at the more severe one.
A report the gate cannot read is exit 2, never a pass or a fail.

| Flag | Effect |
| --- | --- |
| `--fail-on-should` | Also fail on `should` findings |
| `--min-score <float>` | Fail if a voting judge scores lower, or gives no score |
| `--no-require-clean-isolation` | Do not fail on scratch directory violations |
| `--non-voting <judge>` | Show a judge but leave it out of pass/fail |
| `--format terminal\|markdown\|both` | Output style (default `terminal`) |
| `--output-md <path>` | Write the Markdown scorecard to a file |

### `cleanroom selftest`

Packs, scans, runs a mock judge on, and gates a built-in fixture. It plants
an identity and a secret that must be caught, checks that a name from commit
metadata cannot alter code, that the prompt end marker cannot be forged, and
that an unclean pack is refused. It needs no network, model, or git, and
finishes in about a second. Each check has a stable id:

```
cleanroom selftest --json
```

A check that cannot run on the machine (symlinks on Windows without the
privilege) is reported as `skip`. Any `fail` makes the command exit 1.

### `cleanroom rubrics list` and `cleanroom rubrics show <name>`

Rubrics are Markdown files. `--rubric` takes a file path or a name, looked up
in this order:

1. An explicit file path
2. `--rubrics-dir <dir>`
3. `./rubrics/*.md` in the current project
4. `$XDG_CONFIG_HOME/cleanroom/rubrics/*.md`, or `~/.config/cleanroom/rubrics/*.md`
5. The built-in rubrics

A project or user rubric with the same name as a built-in one replaces it.

## Built-in rubrics

| Name | Use it for |
| --- | --- |
| `pr` | General pull requests: correctness, regressions, edge cases, test quality, whether the diff matches its description |
| `ardupilot` | ArduPilot changes: one commit per subsystem, parameter names of 16 characters or fewer, comments that explain why, no needless zero-init, no local paths, SITL and autotest hygiene |
| `security` | Defensive review: memory safety, races, authentication and authorization, input validation, path traversal, injection, secret hygiene |
| `writing-voice` | Prose: evidence-backed claims, direct active voice, no hype filler, no synthetic cadence |
| `pcb` | Schematics and layout: power rails, clearance and creepage, connector pinout and polarity, ESD and reverse-polarity protection, decoupling, thermal and mechanical checks |

To write your own, copy one and keep its `Output format` section. The parser
reads `VERDICT:`, `SCORE: N/10`, a `FINDINGS:` list of
`- [blocker|should|nit] path:line - claim. Fix: change.` lines, and a
`STRENGTHS:` list. If a rubric has no `VERDICT:` line, the standard format is
appended to the prompt for you.

## Judge adapters

| Judge | Vendor | Invocation |
| --- | --- | --- |
| `claude` | anthropic | `claude -p` in restricted, safe mode with no MCP servers and no session saved |
| `codex` | openai | `codex exec` with a read-only sandbox and an ephemeral session, ignoring the user's `config.toml` and rule files |
| `gemini` | google | `gemini --prompt` in plan (read-only) approval mode with extensions and MCP servers switched off |
| `mock` | mock | In-process and deterministic; no network |
| custom | you declare it | Any command you give with `--custom-cmd` |

If your installed version rejects one, the judge is recorded as
`status: error` with the CLI's message; swap in your own command with
`--custom-cmd`.

```
# model override, per judge
cleanroom run ... --judges codex,gemini --model codex=<model-id> --model gemini=<model-id>

# extra flags for a built-in adapter
cleanroom run ... --judges claude --judge-args claude="--effort high"

# two seats on one adapter
cleanroom run ... --judges codex:fast,codex:deep --model codex:fast=<id> --model codex:deep=<id>

# any other CLI, local or remote
cleanroom run ... --judges local@meta \
  --custom-cmd local="ollama run llama3"
cleanroom run ... --judges mine --judge-vendor mine=mistral \
  --custom-cmd mine="my-llm --prompt {prompt_file} --rubric {rubric}"
```

Custom command placeholders: `{prompt_file}` (the full prompt, read-only),
`{pack_dir}`, `{scratch_dir}`, and `{rubric}`. The prompt is also sent on
stdin. The command runs without a shell, in the scratch directory, and must
print the review to stdout.

The `mock` judge returns `MERGE-QUALITY` with score 8 unless configured with
`--mock-config` (inline JSON or a file) or `CLEANROOM_MOCK_CONFIG`:

```json
{
  "*": {"verdict": "MERGE-QUALITY", "score": 9},
  "mock:strict": {
    "verdict": "REQUEST-CHANGES",
    "score": 4,
    "findings": [
      {"severity": "blocker", "file": "src/app.py", "line": 42, "claim": "Unchecked index.", "fix": "Bounds-check it."}
    ]
  },
  "mock:down": {"error": "simulated failure"},
  "mock:slow": {"timeout": true},
  "mock:messy": {"write_file": "leftover.txt"},
  "mock:raw": {"raw": "free text returned verbatim"}
}
```

## CI and hooks

A job that fails when the review fails:

```
set -e
cleanroom pack "origin/${BASE_BRANCH}..HEAD" --output .cleanroom/pack
cleanroom run --pack .cleanroom/pack --judges codex,gemini --rubric pr \
  --author-vendor anthropic --markdown cleanroom-scorecard.md || true
cleanroom gate --report .cleanroom/pack/cleanroom-report.json --min-score 7
```

`|| true` lets `gate` print the scorecard even when a judge failed; `gate`
still exits 1 in that case. The judge CLIs need credentials in the job.

A `pre-push` hook (`.git/hooks/pre-push`, executable):

```sh
#!/bin/sh
set -e
pack="$(mktemp -d)/pack"
cleanroom pack origin/main..HEAD --output "$pack"
cleanroom run --pack "$pack" --judges codex,gemini --rubric pr --author-vendor anthropic || true
cleanroom gate --report "$pack/cleanroom-report.json"
```

`cleanroom pack --staged` on its own is a cheap secret check for a
`pre-commit` hook: it needs no model access and exits 1 when the staged diff
contains something the scanner flags and redaction cannot remove, such as a
token, private key, or password assignment.

## Agent skill

[SKILL.md](SKILL.md) teaches a coding agent to run this flow without
anchoring the judges. The skill gives shell commands that an agent can follow. Copy or
symlink this repository into your agent's skills directory.

## Limits

- Judges see the code you pack. Do not pack material you may not send to a
  third-party model.
- The scratch check verifies that the judge started in
  an empty directory and reports anything left behind. It does not stop a CLI
  from reading other files if that CLI's own settings allow it.
- The parser reads the format the rubrics ask for. A judge that ignores the
  format gets a `null` verdict and fails the gate; nothing is inferred.
- Redaction is pattern-based. Review `artifact.md` before sending a pack if
  the material is sensitive.

## Development

```
python -m venv .venv
.venv/bin/pip install hatchling
.venv/bin/pip install --no-build-isolation -e ".[dev]"
.venv/bin/pytest
.venv/bin/ruff check . && .venv/bin/ruff format --check .
```

On Windows the executables are under `.venv\Scripts\`. With `uv`:
`uv venv && uv pip install -e ".[dev]"`.

The rubrics in `rubrics/` are the only copy. The wheel build includes that
directory as `cleanroom/builtin_rubrics`, and a source checkout reads it in place.

## License

[MIT License](LICENSE). Copyright (c) 2026 Collin Craig.

The CLI source also carries the notice Copyright (c) 2026 cleanroom-review contributors.
