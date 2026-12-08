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

Every command exits 0 on success, 1 when a check fails, and 2 on a usage or
input error.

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
| Author and committer names of the packed commits, `user.name`, names in `Signed-off-by` style trailers (the trailer lines themselves are dropped) | `[REDACTED_AUTHOR]` |
| Email addresses | `[REDACTED_EMAIL]` |
| `C:\Users\<name>\...`, `/home/<name>/...`, `/Users/<name>/...`, forward-slash and escaped variants, and the current home directory | `[REDACTED_PATH]` |
| The current branch, refs named in the range, and those names wherever they appear in the text | `[REDACTED_BRANCH]` |
| `#123`, `GH-123`, `PR #123`, `pull/123`, `issues/123`, and tracker URLs | `[REDACTED_REF]` |
| `--redact` literals (case-insensitive) and `--redact-regex` matches | `[REDACTED_CUSTOM]` |

Diff hunk headers (`@@ -1,5 +1,7 @@`) are never altered. Common branch names
such as `main` are redacted where the pack states its source, but not inside
code, so `int main()` survives.

Redaction is mechanical and has limits. It does not know your GitHub handle,
your employer, or a project codename unless you pass them with `--redact`.
It does not remove secrets: if the diff contains a token or private key, the
built-in leak scan fails the pack with exit 1 so you can fix the source.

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

### `cleanroom verify-pack <pack_dir>`

Scans every file (and file name) in the directory for email addresses, user
home paths, and common secret shapes: private key headers, `ghp_` and
`github_pat_` tokens, `sk-` keys, `AKIA` access key IDs, bearer tokens, and
key or password assignments. Add `--redact` and `--redact-regex` to check for
your own strings. It also compares each file against the manifest checksums.

Findings print as `file:line:column: [category] rule`. The matched text is
never printed. `--json` gives the same data for scripts.

### `cleanroom run`

```
cleanroom run --pack <dir> --judges codex,gemini --rubric pr --author-vendor anthropic
```

In order, `run`:

1. Leak-scans the pack and stops with exit 1 if anything is found.
2. Maps each judge to a vendor and stops if one matches `--author-vendor`.
3. Creates a new empty scratch directory per judge and confirms it is empty.
4. Starts each judge with that directory as its working directory. The prompt
   (neutral opener, rubric, `artifact.md`) arrives on stdin, or as a read-only
   file outside the scratch directory for custom commands.
5. Lists the scratch directory afterwards and records an isolation receipt.
6. Parses each response and writes the report.

Judges run in parallel; use `--sequential` to run them one at a time and
`--timeout <seconds>` (default 600) to bound each one. A judge that fails or
times out is recorded with `status: error` or `status: timeout`. Nothing is
substituted for it. `run` exits 1 if any judge did not complete.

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
  "scratch_id": "cleanroom-judge-k2x9",
  "clean_before": true,
  "clean_after": false,
  "unexpected_files": ["notes.txt"],
  "unexpected_file_count": 1,
  "kept": false
}
```

The CLI scrubs recognized email addresses and home paths from judge output.
Inspect the report before sharing it.

### `cleanroom gate --report <json>`

Prints consensus findings first (the same `file:line` flagged by two or more
judges), then a per-judge table, then the reasons for the result.

The gate fails if any voting judge:

- failed, timed out, or gave no parseable verdict
- returned `REQUEST-CHANGES` or `CLOSE-IT`
- reported a `blocker` finding

and if any judge left files in its scratch directory.

| Flag | Effect |
| --- | --- |
| `--fail-on-should` | Also fail on `should` findings |
| `--min-score <float>` | Fail if a voting judge scores lower, or gives no score |
| `--no-require-clean-isolation` | Do not fail on scratch directory violations |
| `--non-voting <judge>` | Show a judge but leave it out of pass/fail |
| `--format terminal\|markdown\|both` | Output style (default `terminal`) |
| `--output-md <path>` | Write the Markdown scorecard to a file |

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
| `codex` | openai | `codex exec` with a read-only sandbox, ephemeral session |
| `gemini` | google | `gemini --prompt` in plan (read-only) approval mode |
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
