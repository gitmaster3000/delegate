---
description: Show today's and this month's spend on delegated models against the budget
---

Run `python3 ${CLAUDE_PLUGIN_ROOT}/bin/budget_gate.py` and show its one line verbatim.

If it says BLOCKED, say which window is used up and that delegated runs will stop until the limit is raised on the Budgets tab (`agents.sh report -o`). Route the remaining work per the delegation-routing skill (a Claude subscription model or in-session), not a paid model.
