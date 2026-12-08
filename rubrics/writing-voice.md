# Writing voice review

Judge whether this text reads like an engineer who did the work wrote it.

Apply this to READMEs, PR descriptions, commit messages, design notes, and
comments. The question is not whether a model wrote it. The question is
whether a reader can trust it and act on it.

## What to check

1. **Evidence.** Every claim of quality, speed, or safety should point at
   something checkable: a number with its unit, a command, a file, a test
   name, a measured before and after. Flag claims with nothing behind them.
2. **Specifics over adjectives.** Flag words that praise instead of describe:
   robust, seamless, powerful, comprehensive, cutting-edge, blazing,
   production-ready. Ask what fact the word was standing in for.
3. **Direct, active voice.** The subject does the thing. Flag passive
   constructions that hide who acts, and hedges stacked on hedges.
4. **No filler.** Flag openers that announce what the text will do, closers
   that restate what it just said, and sentences that could be deleted with
   no loss. Flag enthusiasm addressed at the reader.
5. **No synthetic cadence.** Flag reflexive groups of three, sentence pairs
   built as "not X, but Y" when nobody claimed X, a one-line moral at the
   end of each paragraph, and paragraphs that all share one rhythm.
6. **Punctuation tics.** Flag heavy use of em dashes, colons that set up a
   reveal, and bold scattered across ordinary phrases. One of these is
   style. A pattern of them is a tell.
7. **Honest scope.** The text should say what does not work, what was not
   tested, and what the reader must do themselves. Flag text that reports
   only success.
8. **Reader fit.** A newcomer can follow it without the author's context:
   terms are defined, steps are in order, and commands can be pasted.

## How to judge

- `MERGE-QUALITY`: concrete, direct, and trustworthy as written.
- `REQUEST-CHANGES`: the substance is there but the voice undermines it.
- `CLOSE-IT`: mostly filler; rewriting from the facts would be faster.

Severity: `blocker` for a false, unverifiable, or misleading claim. `should`
for a pattern that makes the reader distrust the text. `nit` for one-off
wording. Quote the offending phrase in each finding and give the rewrite.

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
- Cite `path:line` using the line numbers shown in the pack.
- Write `- none` under `FINDINGS:` if you have no findings.
