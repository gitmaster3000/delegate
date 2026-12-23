#!/usr/bin/env python3
"""Daily and monthly OpenRouter budget gate for delegated work.

Reads limits and spend from the delegating-to-cheap-models skill's budget.py, so the
numbers match the Budgets tab. Prints one status line.

  budget_gate.py            exit 0 when ok or warn, exit 2 when a limit is used up
  budget_gate.py --json     same, as JSON

Env: DELEGATE_SKILL_DIR overrides the skill folder (default: skills/delegating-to-cheap-models in this plugin).
"""
import importlib.util
import json
import os
import sys

SKILL_DIR = os.environ.get("DELEGATE_SKILL_DIR") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "skills", "delegating-to-cheap-models")
WARN_AT = 0.8
WINDOWS = (("day_usd", "today"), ("month_usd", "this month"))


def evaluate(limits, spend):
    """Pure check. limits: {"day_usd": cap|None, ...}; spend: {"day_usd": x, "month_usd": y}.
    Returns (rows, blocked) where rows is a list of per-window dicts."""
    rows, blocked = [], False
    for key, label in WINDOWS:
        cap = limits.get(key)
        used = float(spend.get(key) or 0.0)
        if not cap:
            state, frac = "no limit", None
        else:
            frac = used / cap
            if frac >= 1:
                state, blocked = "blocked", True
            elif frac >= WARN_AT:
                state = "warn"
            else:
                state = "ok"
        rows.append({"window": label, "spent": round(used, 4), "cap": cap, "fraction": frac, "state": state})
    return rows, blocked


def line(rows, blocked):
    parts = []
    for r in rows:
        if r["cap"]:
            parts.append(f"{r['window']} ${r['spent']:.2f} / ${r['cap']:.2f} ({r['fraction'] * 100:.0f}%, {r['state']})")
        else:
            parts.append(f"{r['window']} ${r['spent']:.2f} (no limit)")
    verdict = "BLOCKED" if blocked else ("WARN" if any(r["state"] == "warn" for r in rows) else "OK")
    return f"[delegate-budget] OpenRouter {' · '.join(parts)} → {verdict}"


def load_skill_budget():
    path = os.path.join(SKILL_DIR, "budget.py")
    spec = importlib.util.spec_from_file_location("budget", path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"[delegate-budget] cannot load {path}; set DELEGATE_SKILL_DIR")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main(argv):
    mod = load_skill_budget()
    limits = mod.limits()["openrouter"]
    spend = mod.usage(plan=False)["openrouter"]
    rows, blocked = evaluate(limits, spend)
    if "--json" in argv:
        print(json.dumps({"blocked": blocked, "windows": rows}, indent=2))
    else:
        print(line(rows, blocked))
    return 2 if blocked else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
