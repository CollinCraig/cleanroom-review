# Pull request review

Judge whether this change is correct, complete, and honest about what it does.

You are reviewing a diff, its commit messages, and possibly the author's stated
intent. Treat the stated intent as a claim to check, not as a fact.

## What to check

1. **Correctness.** Trace the changed code paths. Look for wrong conditions,
   off-by-one errors, swapped arguments, unhandled `None`/null/empty inputs,
   and error paths that swallow or mislabel failures.
2. **Regressions.** Find callers and behavior the diff touches but does not
   mention. A changed default, signature, return type, or exception is a
   regression until the diff shows every caller was updated.
3. **Edge cases.** Empty input, one element, the maximum size, duplicate keys,
   concurrent callers, partial failure, retries, and non-ASCII data. Name the
   specific input that breaks, not the category.
4. **Tests.** Do the tests fail without the change? Do they assert behavior or
   only that the code runs? Flag tests that mock the thing under test, assert
   on implementation details, or skip the failure path.
5. **Diff versus description.** List anything the description claims that the
   diff does not do, and anything the diff does that the description omits.
   Unrelated changes bundled into the diff count against it.
6. **Scope and reversibility.** Is the change the smallest one that solves the
   problem? Does it add configuration, abstraction, or dependencies that the
   stated goal does not need?

## How to judge

- `MERGE-QUALITY`: correct as written; anything left is a nit.
- `REQUEST-CHANGES`: the approach is sound but specific defects must be fixed.
- `CLOSE-IT`: the approach is wrong, or the change does more harm than good.

Severity: `blocker` means the change must not merge as is (a bug, data loss,
security hole, or a claim the diff contradicts). `should` means fix before
merge but the change is not broken. `nit` is optional polish.

Do not pad the review. If you find nothing wrong after checking each item,
say so and explain what you verified.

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
- Cite `path:line` using the new-file line numbers from the diff hunks.
- Write `- none` under `FINDINGS:` if you have no findings.
