# Defensive security review

Judge whether this change introduces or leaves open a security weakness.

This is a defensive review. Report weaknesses and how to close them. Do not
write exploit code; a one-line description of the triggering input is enough.

## What to check

1. **Memory safety.** Buffer bounds, integer overflow before allocation or
   indexing, use after free, double free, uninitialized reads, unchecked
   return values, and length fields taken from untrusted input.
2. **Concurrency.** Shared state touched without a lock, check-then-act races
   (including file system time-of-check to time-of-use), lock ordering,
   non-atomic updates to flags or counters, and signal or callback reentrancy.
3. **Authentication and authorization.** Every new entry point must check who
   is calling and whether they may act on that specific object. Look for
   checks made on the client, checks that can be skipped by another route,
   and object IDs taken from the request without an ownership test.
4. **Input validation.** Identify every value that crosses a trust boundary
   and confirm it is validated for type, length, range, and encoding before
   use. Parsers must fail closed on malformed input.
5. **Path traversal.** File names or paths built from input need
   canonicalization and a containment check against the intended root.
   Watch for `..`, absolute paths, symlinks, and archive extraction.
6. **Injection.** Input reaching a shell, SQL, a template, HTML, a log line,
   a regular expression, or a deserializer. Prefer argument arrays and
   parameterized queries; flag string concatenation into any interpreter.
7. **Secret hygiene.** Credentials, tokens, or keys in code, tests, fixtures,
   logs, or error messages. Secrets compared with non-constant-time equality.
   Secrets passed on a command line or written to world-readable files.
8. **Failure mode.** Errors must deny, not allow. Flag broad exception
   handlers that continue, default-allow branches, and disabled verification
   (TLS, signatures, checksums) left on outside tests.
9. **Dependencies and defaults.** New dependencies, widened permissions,
   debug endpoints, and insecure defaults introduced by the change.

## How to judge

- `MERGE-QUALITY`: no exploitable weakness found; residual risk is stated.
- `REQUEST-CHANGES`: specific weaknesses that have clear fixes.
- `CLOSE-IT`: the design cannot be made safe without starting over.

Severity: `blocker` for a weakness an attacker can reach (memory corruption,
auth bypass, injection, leaked secret). `should` for missing hardening or
defense in depth. `nit` for clarity. State the attacker's required position
(remote, authenticated, local) in each blocker.

If the pack does not show enough code to decide, say what is missing rather
than assuming it is safe.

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
