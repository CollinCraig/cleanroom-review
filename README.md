# Cleanroom Review

**Blind, cross-family cold reviews for AI-assisted work. They reduce sycophancy and homogenization and keep hidden workspace memory out of the review.**

An open-source [Agent Skill](SKILL.md) plus 4 standalone review presets for multi-model CLI, IDE, and web-chat workflows.

---

## Why Cleanroom Review Exists

Asking the same assistant that helped build your PR, essay, or website to *"be brutally honest"* usually fails in four predictable ways:

1. **Shared-context sycophancy:** It remembers your intent, trade-offs, and effort, so it grades what you *meant* instead of what a cold stranger sees.
2. **Hidden workspace context:** Modern agent harnesses silently inject `CLAUDE.md`, `AGENTS.md`, `MEMORY.md`, global skills, or sibling session context. Even a "fresh" chat in the same repo isn't blind.
3. **Self-preference bias:** Models often favor outputs from their own family and share its blind spots. Stacking two variants from the same vendor doesn't give you an independent second opinion.
4. **Sterile homogenization (the opposite trap):** Naive harsh red-team prompts sand down everything distinctive until your writing sounds like a compliance memo and your site looks like every other SaaS template.

> **10-Second Blindness Canary:** Open what you think is a "fresh" chat or CLI session and ask: *"List the categories of instruction files, skills, memories, or extra directories visible to you beyond this message."* If anything shows up, your reviewer isn't blind.

**Cleanroom Review defends against both sides:**
- **Minimized, disclosed isolation:** Reviewers run in a fresh empty directory (or memory-off temporary chat) with explicit read-only rules, observable filesystem checks, and mandatory disclosure of any residual harness-injected context.
- **Cross-family rotation:** Exclude the vendor family that primarily authored the artifact and review with **2–3 distinct remaining vendor families** (on a 3-vendor stack like Claude / OpenAI / Gemini, the 2 non-authoring families form a complete blind panel; add a 4th family or human authorship for 3 non-authoring seats).
- **Protect the Soul + 1 Wildcard Craft Touch:** Every seat names **1–2 genuine strengths worth keeping** (so edits never flatten the voice) plus **1 concrete craft idea** that makes a cold visitor remember the work without scope bloat.
- **Bounded rounds:** Default 2 rounds (a 3rd only for open security/data-loss blockers; never a 4th). Nits never reopen the loop.
- **Hybrid 2-Tier for code PRs:** One seat reviews the verbatim diff fully blind; a second seat from another non-authoring family checks it read-only against the real repo and public upstream GitHub. See [Hybrid 2-Tier Mode](#hybrid-2-tier-mode-code-prs).
- **Multi-role hiring panel for portfolios:** For portfolio, profile, and career pages, each blind seat takes a different target-role lens (for example, software/autonomy engineer, hardware/flight-test engineer, technical recruiter) and scores out of 10 for that track, with fixes and next projects to reach 10/10. Author-family seats run only as non-voting controls. See [`presets/site-portfolio.md`](presets/site-portfolio.md).

---

## Quickstart (Zero Install Required)

Have **2+ non-authoring vendor chats** (web or CLI) and a redacted artifact ready. No orchestrator is needed:

1. **Open 2–3 isolated sessions across distinct non-authoring vendor families:**
   - **Web/desktop apps:** Start temporary/incognito chats with account memory and custom instructions turned off.
   - **Coding CLIs:** Launch each CLI from a fresh empty temp directory (POSIX: `cd "$(mktemp -d)"`; PowerShell: `cd (New-Item -ItemType Directory -Path ([IO.Path]::GetTempPath() + [guid]::NewGuid()))`), with no `CLAUDE.md`, `AGENTS.md`, or workspace auto-memory. *(User-level instructions and skills may still load; check each seat's context-disclosure line.)*
2. **Pick a preset from [`presets/`](presets/)** (`code-pr.md`, `site-portfolio.md`, `writing.md`, or `repo-gardening.md`) and copy its fenced prompt verbatim.
3. **Redact & paste the cold artifact inline:** Strip secrets, internal URLs, and personal paths, then paste the **exact same** diff, draft, or HTML into the `[PASTE ... HERE]` block of every seat. For code, paste the raw `git diff` output itself, never a retyped or summarized version.
4. **Compare the finding ledgers (blocker / should / nit) side by side:** Record the artifact revision, mark any harness telemetry you cannot observe (for example, no tool-call log) as `unverified`, fix agreed blockers first while preserving *Protect the Soul*, and re-run **fresh sessions** for Round 2 only if blockers or `should` findings remain.

---

## Hybrid 2-Tier Mode (Code PRs)

A fully blind seat cannot see callers, CI filters, or the maintainers' contribution rules, so it cannot tell whether a patch fits the real repo. A seat with full context loses the cold read. For upstream code PRs, split the non-authoring panel into two seats from **distinct vendor families**:

| Seat | Scope | Catches |
| --- | --- | --- |
| **Seat A: Pure Blind Static** | Empty directory, 0 tool calls. Gets only the verbatim `git diff`, commit messages, issue text, and PR body. | Sycophancy, unclear diffs, PR-body claims the diff does not back. |
| **Seat B: Read-Only Upstream Context** | Read-only tools on the **target repo checkout and public upstream GitHub only** (the issue, recent maintainer PRs, CI workflows, `CONTRIBUTING.md`, `AGENTS.md`, surrounding callers). No writes, pushes, comments, or memory saves, and no access to personal notes, private ops folders, sibling sessions, or prior review chats. | Missed callers, language/CI fit, competing PRs, contribution and AI-disclosure policy. |

Report Seat A and Seat B **separately**, each with the exact scope it was observed to use. Both seats run in the same round, so Hybrid mode does not add a round. Prompts for both seats are in [`presets/code-pr.md`](presets/code-pr.md).

**Verbatim diff, delivered escape-safe.** Never paraphrase hunks or test literals for a seat. Orchestrators that pass text through JSON tool parameters can also silently unescape it: a test literal written as `"Z\u00FCrich"` (an escape sequence) arrives as `"Zürich"` (a raw character), and the seat reports a "raw non-ASCII literal" defect that is not in the code. We hit exactly this on a real PR review. Generate the seat's artifact straight from `git diff` output and attach it as a read-only file, or double-escape backslashes and confirm one escape sequence arrived intact.

---

## Install as an Agent Skill (Optional)

From the root of a local checkout of this repo, copy `SKILL.md`, `LICENSE`, and `presets/` into your harness's skill directory:

```bash
# Claude Code
mkdir -p ~/.claude/skills/cleanroom-review/presets
cp SKILL.md LICENSE ~/.claude/skills/cleanroom-review/
cp presets/*.md ~/.claude/skills/cleanroom-review/presets/

# Codex / OpenCode / Agent Skills standard (~/.agents/skills)
mkdir -p ~/.agents/skills/cleanroom-review/presets
cp SKILL.md LICENSE ~/.agents/skills/cleanroom-review/
cp presets/*.md ~/.agents/skills/cleanroom-review/presets/
```

On Windows, use the same folders under `$HOME\.claude\skills\` or `$HOME\.agents\skills\`.

Then ask your agent, for example: *"Run a cleanroom review on this diff using presets/code-pr.md."* If your harness can only reach one vendor's models, it will print the seat prompts for you to paste into other vendors' chats (the copy-paste fallback in [`SKILL.md`](SKILL.md)).

> **Isolation & orchestration notes:**
> - **Prefer fresh temp dirs (`mktemp -d`):** Coding CLIs key transcripts and workspace memory by directory path, so reusing one permanent folder can accumulate hidden session state even when `ls -A` is empty.
> - **User-level install visibility:** Installing globally places `cleanroom-review` in your harness's skill catalog for sessions on that harness (reviewers will report it in their disclosure line).
> - **Single-vendor CLIs:** A single-vendor CLI cannot natively spawn other vendors' models. Asking one to *"use 3 distinct model families"* may silently fall back to same-family subagents. Use the **Quickstart (Zero Install Required)** above unless you run a multi-provider orchestrator.

---

## What's Inside

| Path | Purpose |
| --- | --- |
| [`SKILL.md`](SKILL.md) | Complete Cleanroom Review protocol (isolation hygiene, model rotation, structured output, optional modes, bounded rounds) |
| [`presets/code-pr.md`](presets/code-pr.md) | Cold upstream maintainer audit for PR diffs, descriptions, and commit hygiene, with Seat A (pure blind) and Seat B (read-only upstream context) prompts |
| [`presets/site-portfolio.md`](presets/site-portfolio.md) | 90-second cold visitor audit for websites and portfolios, with a multi-role hiring panel for career pages |
| [`presets/writing.md`](presets/writing.md) | Skeptical senior-engineer audit for blog posts, docs, READMEs, and RFCs |
| [`presets/repo-gardening.md`](presets/repo-gardening.md) | `KEEP / MODERNIZE / CUT` audit for stale AI guardrails, rules, and script bloat |
| [`LICENSE`](LICENSE) | MIT License |

---

## Real Dogfooded Receipt (This Repo, Rounds 1 → 2)

Here is the actual 2-round blind Cleanroom Review run on pre-release drafts of this bundle (static inline inspection, 0 reviewer tool calls, authoring family excluded from the blind panel). The raw ledgers came from private pre-release runs and are not committed here.

| Blind Seat (Non-Authoring Family) | Round 1 | Round 2 | Top Finding Caught | Protect the Soul |
| --- | --- | --- | --- | --- |
| Seat A *(Claude family)* | `GOOD-WITH-EDITS` (6/10) | `GOOD-WITH-EDITS` (6.5/10) | R1: Quickstart paths & single-vendor trap · R2: Untrusted-data guard & receipt panel rule | Honesty rules (`no score`, `unverified`, `No silent substitution`) |
| Seat B *(OpenAI/Codex)* | `GOOD-WITH-EDITS` (7/10) | `GOOD-WITH-EDITS` (7/10) | R1: Missing `REQUEST-CHANGES` PR tier · R2: Receipt self-check leak & URL opener mismatch | Body-vs-diff honesty + `Nits never reopen review` |

*Excluded non-voting author-family control (Google Gemini): R1 `7.5/10` → R2 `8/10` (excluded from panel decisions per Principle #2; surfaced the same `Cold Stranger Checkout` and `site-portfolio.md` opener contradictions).*

- **Isolation accounting:** Cleanroom directory verified empty before and after each run; workspace memory directory verified empty before and after each run; reviewer tool-call traces inspected (`0` calls). **Residual context disclosed:** Both seats reported harness-injected user-level skills/preferences (none invoked, 0 tool calls; text in the context can still influence output). That is why the context-disclosure line is mandatory: an empty folder alone does not make a reviewer blind.
- **Consensus fixes applied after Round 2 (bounded at 2 rounds):** the drafting family moved out of the blind panel, the untrusted-data and no-browse guards were extended to all presets, and the URL-fetch opener in `presets/site-portfolio.md` was fixed.

---

## Optional Modes & Limits

- **Optional modes** (details & openers in [`SKILL.md`](SKILL.md)): **Blind A/B Mode** (unlabeled `Option A`/`Option B` forced pick), **Cold Stranger Checkout** (disposable sandbox clone + 5-minute README run), and **Stage-2 Blind Cross-Exam** (1 informed rebuttal round on sharp splits; counts toward the 2-round cap).
- **Limits:** Different vendors still share public training corpora and RLHF conventions, so cross-family agreement reduces (rather than eliminates) correlated blind spots. Prompt-level rules cannot guarantee isolation in opaque harnesses; always read the disclosure line and treat `unverified` telemetry honestly.

---

## Design Principles

1. **Fix known bugs first:** Spend blind seats on *unknown* blind spots, not lint failures you already saw.
2. **Never grade your own homework:** Exclude the authoring vendor family; report missing seats instead of silently stacking duplicates.
3. **Falsifiable findings only:** Every finding cites a line, commit, screenshot, or claim plus a minimal fix, and labels unobservable checks `unverified`.
4. **Never auto-ship:** A Cleanroom Review produces evidence and recommendations; humans approve pushes, PR edits, and publishes.

---

## License

[MIT](LICENSE)
