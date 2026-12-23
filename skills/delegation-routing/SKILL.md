---
name: delegation-routing
description: Use when deciding whether a task goes to a cheaper delegated model (via agents.sh), a Claude subscription model, or stays in the session model, especially when the delegate budget is low or the user asks to save tokens. Covers test-fix loops, triage and survey work.
---

# Delegation routing

## Budget state first
Run `bin/budget_gate.py` (or `/delegate-budget`). Its state decides the route:

| State | Coding and test fixes | Triage, surveys, log tails | Judgment |
|---|---|---|---|
| OK | `delegate-tests` (task model writes, reviewer model checks) | `agents.sh run -m flash -t ro` | session model |
| WARN (≥80%) | `delegate-tests` only for small diffs (≤3 files) | `agents.sh run -m haiku -t ro` | session model |
| BLOCKED | no paid models. Haiku via `agents.sh run -m haiku`, or in-session | Haiku | session model |

The day cap is the working limit. The month cap only matters near month end.

## What goes where
- **Test-fix loops**: `delegate-tests`. The task model runs the command, reads the output, edits, re-runs. The reviewer model re-runs the checks and gives PASS/FAIL. Session reads the verdict only.
- **Triage**: "which test failed and why", log tails, grep surveys. Read-only tier (`-t ro`). Cheapest that answers.
- **Judgment stays in-session**: deciding what to fix, whether a test is wrong, design choices, review of risky diffs.

## Brief rules (cheap models are only cheap when the brief is exact)
- Repo path, exact command, exact success criterion.
- What not to touch (uncommitted work, generated files, heavy tests).
- Final answer format, so the session reads a few lines, not a transcript.
- Never ask a cheap model whether something should be done.

## Do not
- Delegate a task whose result the session must reason about step by step.
- Use `rw` tier for a read-only survey.
- Re-run a delegated test loop more than once without changing the brief. Fix the brief first.
