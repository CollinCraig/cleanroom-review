# cleanroom-review

[![CI](https://github.com/CollinCraig/cleanroom-review/actions/workflows/ci.yml/badge.svg)](https://github.com/CollinCraig/cleanroom-review/actions/workflows/ci.yml)

`cleanroom` packs a change into a redacted bundle, hands it to judges from
other model vendors when you specify the author's vendor, runs each judge in an empty
scratch directory, and turns their verdicts into a pass/fail gate.

![Terminal output of the offline demo: a pack holding a token is refused, the name, email, path, and issue number are redacted, a same-vendor judge is refused, and the gate fails on a mock judge's blocker](https://raw.githubusercontent.com/CollinCraig/cleanroom-review/main/docs/assets/cleanroom-preview.png)

[Quickstart](#quickstart) | [Try it offline](#try-it-offline) | [Commands](#commands) | [Limits](#limits) | [Full reference](https://github.com/CollinCraig/cleanroom-review/blob/main/docs/REFERENCE.md)

A reviewer model from the same vendor as the author, or one that can see who
wrote a change, may not judge it cold. A diff sent to an outside model can
also carry your name, email, home paths, and tokens along with the code.
`cleanroom` uses only the Python standard library, and a deterministic `mock`
judge lets you try the whole flow offline.

## Quickstart

Run it once without installing (needs [uv](https://docs.astral.sh/uv/)):

```
uvx --from git+https://github.com/CollinCraig/cleanroom-review.git cleanroom --help
```

Or install the `cleanroom` command with Python 3.10 or later:

```
uv tool install git+https://github.com/CollinCraig/cleanroom-review.git
pipx install git+https://github.com/CollinCraig/cleanroom-review.git
pip install git+https://github.com/CollinCraig/cleanroom-review.git
```

The package is not on PyPI yet. After the first release there, the same
commands work as `uvx --from cleanroom-review cleanroom --help` and
`pipx install cleanroom-review`.

`cleanroom selftest` checks an installation offline.

### Try it offline

This demo needs no network, no model, no git repository, and no API keys. It
uses the deterministic `mock` judge, and the commands below are the ones in
the preview image. Paste them into bash or zsh (macOS, Linux, WSL, or Git
Bash) with `cleanroom` installed.

Make a scratch folder with three inputs: a note that names a person, a fake
GitHub token for the leak check to catch, and a canned review for a mock
judge.

```sh
(
mkdir cleanroom-demo || exit 1
cd ./cleanroom-demo || exit 1
cat > notes.md <<'EOF'
# Upload retry notes

Owner: Jane Tester <jane.tester@example.com>
Repro logs live in /home/jane/upload-svc/logs.
Tracked in #482.
EOF
python3 -c 'print("token = \"ghp_" + "a1B2" * 9 + "\"")' > config.py
cat > mock.json <<'EOF'
{"mock:strict": {"verdict": "REQUEST-CHANGES", "score": 4, "findings": [{"severity": "blocker", "file": "context/notes.md", "line": 4, "claim": "Log location is hard-coded.", "fix": "Read it from config."}]}}
EOF
) && cd ./cleanroom-demo
```

Pack both files. The leak check finds the token and the command exits 1.
Pack the note alone and it passes. The packed copy has placeholders where the
name, email, home path, and issue number were, and `verify-pack` scans it
again against its manifest checksums:

```sh
cleanroom pack --files notes.md config.py --author "Jane Tester" --output pack-leaky
cleanroom pack --files notes.md --author "Jane Tester" --output pack
cat pack/context/notes.md
cleanroom verify-pack pack
```

Ask for a judge from the author's vendor and `run` refuses before starting
it (exit 1). Two mock judges then review the pack. `mock:strict` returns the
canned blocker from `mock.json`, so the gate fails with exit 1:

```sh
cleanroom run --pack pack --judges claude --rubric pr --author-vendor anthropic
cleanroom run --pack pack --judges mock:a,mock:strict --rubric pr --author-vendor anthropic --mock-config mock.json --output report.json
cleanroom gate --report report.json
```

### What a failed review looks like

The last command in the demo prints the judges table and the reasons the gate
failed:

```
cleanroom gate: FAIL
  ...
Judges
  judge        vendor  status  verdict          score  blocker/should/nit  isolation
  mock:a       mock    ok      MERGE-QUALITY    8      0/0/0               clean
  mock:strict  mock    ok      REQUEST-CHANGES  4      1/0/0               clean

Result
  FAIL: mock:strict: verdict REQUEST-CHANGES
  FAIL: 1 blocker finding(s)
```

One judge approving does not carry the gate. Any voting judge that asks for
changes, reports a blocker, or returns a review the parser cannot read fails
it.

### Review your own change

Inside a git repository:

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

## Commands

| Command | What it does |
| --- | --- |
| [`cleanroom pack [rev_range]`](https://github.com/CollinCraig/cleanroom-review/blob/main/docs/REFERENCE.md#pack) | Packs a git range, `--staged` changes, or `--files` (works outside git). Replaces names, handles, email addresses, home paths, branch names, and issue references with placeholders such as `[REDACTED_AUTHOR]`, then leak-checks the pack. |
| [`cleanroom verify-pack <pack_dir>`](https://github.com/CollinCraig/cleanroom-review/blob/main/docs/REFERENCE.md#verify-pack) | Scans every file for email addresses, user home paths, and common secret shapes, and compares each file against the manifest checksums. |
| [`cleanroom run`](https://github.com/CollinCraig/cleanroom-review/blob/main/docs/REFERENCE.md#run) | Refuses an unclean pack, stops if a judge matches `--author-vendor`, starts each judge in a new empty scratch directory with an allowlisted environment, and writes the report. |
| [`cleanroom gate --report <json>`](https://github.com/CollinCraig/cleanroom-review/blob/main/docs/REFERENCE.md#gate) | Fails if a voting judge failed, timed out, gave no parseable verdict, returned `REQUEST-CHANGES` or `CLOSE-IT`, reported a `blocker`, or gave a review whose FINDINGS structure did not hold, and if any judge left files in its scratch directory. |
| [`cleanroom selftest`](https://github.com/CollinCraig/cleanroom-review/blob/main/docs/REFERENCE.md#selftest) | Packs, scans, runs a mock judge on, and gates a built-in fixture. No network, model, or git. |
| [`cleanroom rubrics list`, `rubrics show <name>`](https://github.com/CollinCraig/cleanroom-review/blob/main/docs/REFERENCE.md#rubrics) | Rubrics are Markdown files. Built in: `pr`, `ardupilot`, `security`, `writing-voice`, `pcb`. |

Built-in judges are `claude` (anthropic), `codex` (openai), `gemini`
(google), and the offline `mock`. Any other CLI works with `--custom-cmd`.

Every command uses the same exit codes:

| Code | Meaning |
| --- | --- |
| 0 | Pass: the command did its job and every check passed |
| 1 | A check ran and failed: a leak was found, the gate failed, a judge did not complete |
| 2 | Bad input: wrong arguments, an unreadable report, or a pack that must not be used |
| 3 | Internal error in cleanroom itself (set `CLEANROOM_DEBUG=1` for a traceback) |

Every command also accepts `--json`. It prints one envelope on stdout and
moves all human-readable text to stderr.

## What judges see

Each judge receives a neutral opener, the rubric, and the redacted artifact.
Use the author-vendor option to exclude the vendor that wrote the change.
Starting in an empty directory reduces incidental workspace context. A judge
can still see settings or files its own CLI makes available, and judges from
different vendors can share blind spots.

## Limits

- Judges see the code you pack. Do not pack material you may not send to a
  third-party model.
- Isolation is not an OS sandbox. The judge process still runs as you. It can
  read your home directory, where its own login lives, unless its CLI stops
  it. For a hard boundary, run `cleanroom run` inside a container or VM.
- The scratch check verifies that the judge started in
  an empty directory and reports anything left behind. It does not stop a CLI
  from reading other files if that CLI's own settings allow it.
- The parser reads the format the rubrics ask for. A judge that ignores the
  format gets a `null` verdict and fails the gate; nothing is inferred.
- Redaction is pattern-based. It does not know an unrelated handle, your
  employer, or a project codename unless you pass them with `--author` or
  `--redact`. Review `artifact.md` before sending a pack if the material is
  sensitive.
- Redaction does not remove secrets: if the diff contains a token or private
  key, the built-in leak scan fails the pack with exit 1 so you can fix the
  source.

## Presets and the agent skill

The [CLI rubrics](https://github.com/CollinCraig/cleanroom-review/tree/main/rubrics) define the verdict format used by the automated
gate. For reviews in web chats or IDEs, use the [standalone presets](https://github.com/CollinCraig/cleanroom-review/tree/main/presets)
and the [manual review workflow](https://github.com/CollinCraig/cleanroom-review/blob/main/SKILL.md#manual-review-workflow).

| Standalone preset | Review focus |
| --- | --- |
| [Code PR](https://github.com/CollinCraig/cleanroom-review/blob/main/presets/code-pr.md) | Verbatim diff and optional read-only upstream context |
| [Site and portfolio](https://github.com/CollinCraig/cleanroom-review/blob/main/presets/site-portfolio.md) | Role-specific hiring feedback |
| [Writing](https://github.com/CollinCraig/cleanroom-review/blob/main/presets/writing.md) | Technical drafts and documentation |
| [Repo gardening](https://github.com/CollinCraig/cleanroom-review/blob/main/presets/repo-gardening.md) | Repository instructions, scripts, and checks |

### Install the agent skill

[SKILL.md](https://github.com/CollinCraig/cleanroom-review/blob/main/SKILL.md) teaches a coding agent to run this flow
without anchoring the judges. The skill gives shell commands that an agent can
follow, so the agent needs the `cleanroom` command on its `PATH`. For Claude
Code, install it as a personal skill:

```sh
mkdir -p ~/.claude/skills/cleanroom-review
curl -fsSL https://raw.githubusercontent.com/CollinCraig/cleanroom-review/main/SKILL.md -o ~/.claude/skills/cleanroom-review/SKILL.md
```

To share it with everyone working in one repository, commit the same file as
`.claude/skills/cleanroom-review/SKILL.md` there. This repository also keeps
a copy at `.agents/skills/cleanroom-review/SKILL.md` for agents that load
skills from `.agents/skills/`. For other agents, such as Codex CLI or Gemini
CLI, put `SKILL.md` wherever that agent loads skills or instructions from.

## Reference

Everything else lives in [docs/REFERENCE.md](https://github.com/CollinCraig/cleanroom-review/blob/main/docs/REFERENCE.md):

| Section | What is there |
| --- | --- |
| [How it works](https://github.com/CollinCraig/cleanroom-review/blob/main/docs/REFERENCE.md#how-it-works) | The pack, run, and gate flow as a diagram |
| [Commands](https://github.com/CollinCraig/cleanroom-review/blob/main/docs/REFERENCE.md#commands) | The `--json` envelope and error codes, the redaction table, who may change code, pack files, isolation, vendor rotation, the report, gate rules and flags |
| [Built-in rubrics](https://github.com/CollinCraig/cleanroom-review/blob/main/docs/REFERENCE.md#built-in-rubrics) | What each rubric covers and how to write your own |
| [Judge adapters](https://github.com/CollinCraig/cleanroom-review/blob/main/docs/REFERENCE.md#judge-adapters) | How each CLI is started, model overrides, custom commands, mock judge configuration |
| [CI and hooks](https://github.com/CollinCraig/cleanroom-review/blob/main/docs/REFERENCE.md#ci-and-hooks) | A CI job, a `pre-push` hook, a `pre-commit` secret check |
| [Development](https://github.com/CollinCraig/cleanroom-review/blob/main/docs/REFERENCE.md#development) and [releases](https://github.com/CollinCraig/cleanroom-review/blob/main/docs/REFERENCE.md#releases) | Source install, tests, the wheel smoke test, the release workflow |

Changes are listed in [CHANGELOG.md](https://github.com/CollinCraig/cleanroom-review/blob/main/CHANGELOG.md).

## License

[MIT License](https://github.com/CollinCraig/cleanroom-review/blob/main/LICENSE). Copyright (c) 2026 Collin Craig.

The CLI source also carries the notice Copyright (c) 2026 cleanroom-review contributors.
