---
description: Run tests, fix failures with a cheaper model (budget-gated), a second model reviews the diff
argument-hint: "<test command> [-d repo] [-r rounds] [-b] [notes]"
---

Run the delegated test-fix workflow for: $ARGUMENTS

1. Parse `$ARGUMENTS`: the test command is the quoted or first token group; `-d repo` defaults to the current folder, `-r` defaults to 3, `-b` runs detached.
2. Run `${CLAUDE_PLUGIN_ROOT}/bin/delegate-tests` with those options. It checks the budget first and stops with exit 2 if a limit is used up.
3. If it ran in foreground, read only the `[team] verdict=` line, the diff shortstat and the `TESTS:` / `FAILING:` lines of the review. Open the diff only for auth, deletes, money or data changes, or when the review looks thin.
4. If it ran detached (`-b`), tell the user the log path and stop. Do not poll.

Report: verdict, rounds used, cost, what changed (one line each), anything still failing. Keep it short.
