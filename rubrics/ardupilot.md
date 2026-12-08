# ArduPilot change review

Judge whether this change follows ArduPilot engineering conventions and is safe to fly.

Autopilot code runs on small microcontrollers and controls real vehicles.
Review for flight safety first, then for the conventions maintainers enforce.

## What to check

1. **One commit per subsystem.** Each commit touches a single library or
   vehicle directory and its subject starts with that name, for example
   `AP_Baro: reject samples during calibration`. A commit that mixes two
   libraries, or a library with a vehicle, must be split. Flag subjects that
   lack the prefix or describe the change vaguely.
2. **Parameter names.** A full parameter name, including its group prefix, is
   at most 16 characters. Check every new or renamed parameter. New parameters
   need display name, description, units, range, and a user level in their
   metadata comments, and must not reuse a retired table index.
3. **Comments explain why.** A comment should state the reason, the unit, or
   the constraint. Flag comments that restate the code, narrate the edit
   history, or describe what a reviewer asked for.
4. **No needless zero-init.** Objects from the project's zeroing allocators
   and static storage already start at zero. Flag constructors and init code
   that assign zero, `false`, or `nullptr` to fresh members for no reason.
5. **No local paths or machine details.** No absolute paths, usernames, host
   names, or developer-specific build settings in code, scripts, or docs.
6. **Embedded constraints.** Flag heap allocation after boot, unbounded loops
   or blocking calls in fast-loop code, `double` math where `float` is meant
   (missing `f` suffixes), large stack objects, and flash growth on small
   boards without a feature guard that can compile the code out.
7. **Hardware abstraction.** Board-specific code belongs behind the HAL.
   Flag direct register or OS access from libraries and vehicle code.
8. **SITL and autotest hygiene.** A behavior change needs an autotest or a
   stated reason it cannot have one. Tests must be deterministic, must not
   depend on wall-clock timing, and must restore any parameters they change.
   Flag tests that only pass on the author's machine or leave SITL dirty.
9. **Failure behavior.** Check what happens on sensor loss, bad parameter
   values, and arming checks. A new failure mode needs a pre-arm check or a
   failsafe, not a silent fallback.

## How to judge

- `MERGE-QUALITY`: safe, conventional, and ready for a maintainer to merge.
- `REQUEST-CHANGES`: sound idea with convention or safety defects to fix.
- `CLOSE-IT`: unsafe by design, or the wrong place to solve the problem.

Severity: `blocker` for anything that can affect flight safety, break a
board build, or violates a hard rule (commit split, 16-character names).
`should` for convention problems a maintainer would bounce. `nit` for style.

## Output format

Reply with exactly this structure and nothing before or after it:

```
VERDICT: MERGE-QUALITY | REQUEST-CHANGES | CLOSE-IT
SCORE: N/10

SUMMARY:
One or two sentences stating the overall judgment.

FINDINGS:
- [blocker] path/to/file:LINE - What is wrong and why it matters. Fix: the concrete change.
- [should] path/to/file:LINE - What should change before merge. Fix: the concrete change.
- [nit] path/to/file:LINE - Minor polish. Fix: the concrete change.

STRENGTHS:
- What the work does well, with evidence.
```

Rules for the format:

- Choose exactly one verdict. `SCORE` is a number from 1 to 10.
- One finding per line, each starting with `[blocker]`, `[should]`, or `[nit]`.
- Cite `path:line` using the new-file line numbers from the diff hunks. For a
  commit-structure problem, cite the first file of the offending commit.
- Write `- none` under `FINDINGS:` if you have no findings.
