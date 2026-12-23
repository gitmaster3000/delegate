#!/usr/bin/env python3
"""Budgets for delegated agents. Two buckets, because they are paid differently:
  openrouter  billed dollars: per day, per month, per run
  claude      subscription runs, counted in tokens (input + cache writes + output; cache reads are cheap and left out):
              per rolling 5 hours, per rolling 7 days, per run
Limits live in budget.json (null = no limit). The subscription's real remaining quota is not readable from here, so the
token limits are yours: set them to what you want delegated runs to be allowed to use.
CLI:  budget.py check <openrouter|claude>   exit 1 and print the reason when a day/month/5h/week limit is used up
      budget.py enforce                      stop running sessions that broke a limit (the report server runs this every 10 s)"""
import json, os, re, sqlite3, subprocess, sys, time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import accounts  # noqa: E402
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "mcp"))
import native  # noqa: E402  (Claude turns through the engine command: docs/adr/0012)

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.expanduser("~/.local/share/opencode/opencode.db")
FILE = os.path.join(HERE, "budget.json")
EVENTS = os.path.join(HERE, "budget-events.json")
SKIP = {"rec"}
DEFAULT = {"openrouter": {"day_usd": None, "month_usd": None, "run_usd": None},
           "claude": {"window_tokens": None, "week_tokens": None, "run_tokens": None, "plan_session_pct": None, "plan_week_pct": None},
           "codex": {"window_tokens": None, "week_tokens": None, "run_tokens": None}}   # the Codex sign-in, counted apart from Claude
FIVE_H, WEEK = 5 * 3600 * 1000, 7 * 86400 * 1000


def limits():
    try:
        saved = json.load(open(FILE))
    except (OSError, ValueError):
        saved = {}
    return {b: {k: saved.get(b, {}).get(k) for k in keys} for b, keys in DEFAULT.items()}


def save(new):
    clean = {}
    for b, keys in DEFAULT.items():
        clean[b] = {}
        for k in keys:
            v = (new.get(b) or {}).get(k)
            clean[b][k] = float(v) if v not in (None, "") and float(v) > 0 else None
    json.dump(clean, open(FILE, "w"), indent=2)
    return clean


def _rows(since_ms):
    """Delegated sessions since since_ms. Claude-login runs carry the account logged in to ~/.claude when they started."""
    state, main = accounts.load(), os.path.expanduser("~/.claude")
    out = []
    try:
        rows = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=5).execute(
            "select id, model, cost, tokens_input, tokens_output, tokens_cache_read, tokens_cache_write, time_created "
            "from session_v2 where time_created >= ?", (since_ms,)).fetchall()
    except sqlite3.Error:   # no opencode database: nothing ran through opencode, only native turns count
        rows = []
    for sid, model, cost, ti, to, cr, cw, tc in rows:
        m = json.loads(model) if model else {}
        if not m or m.get("providerID") in SKIP:
            continue
        bucket = "claude" if m.get("providerID", "").startswith("claude-code") else "openrouter"
        out.append({"id": sid, "bucket": bucket, "cost": cost, "fresh": ti + to + cw, "cacheRead": cr, "created": tc,
                    "account": accounts.account_at(main, tc, state) if bucket == "claude" else None})
    return out + [{**r, "account": accounts.account_at(main, r["created"], state)} for r in native.rows(since_ms)]


_plan = {"at": 0, "data": None}
PLAN_KEYS = {"Current session": "plan_session_pct", "Current week (all models)": "plan_week_pct"}


def plan_usage(max_age=60):
    """The subscription's real quota for the account in ~/.claude (the one delegated runs use): the dashboard's last poll
    when there is one. Cached."""
    if time.time() - _plan["at"] < max_age:
        return _plan["data"]
    state, main = accounts.load(), os.path.expanduser("~/.claude")
    snap = state["snapshots"].get(accounts.account_at(main, int(time.time() * 1000), state)) or {}
    items = snap.get("windows")
    _plan.update(at=time.time(), data=items)
    return items


def _plan_row(w):
    """A plan window as the Budgets page reads it: {label, pct, resets}, from either reading format."""
    if not w.get("kind"):
        return w
    name = {"session": "This session", "week": "This week"}.get(w["kind"], "This week, " + str(w.get("label") or ""))
    at = w.get("reset_at")
    return {"label": name, "pct": w.get("used_pct"), "resets": datetime.fromtimestamp(at).strftime("%-d %b at %H:%M") if at else "at an unknown time"}


def usage(plan=True):
    now = time.time()
    midnight = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0)
    month = midnight.replace(day=1)
    since = int(min(month.timestamp(), now - 7 * 86400) * 1000)
    rows = _rows(since)
    state = accounts.load()
    if any(t["folder"] == os.path.expanduser("~/.claude") for t in state["timeline"]):
        # token limits judge only the account delegated runs use now; before any tracking, every run counts
        current = accounts.account_at(os.path.expanduser("~/.claude"), int(now * 1000), state)
        if current is not None:  # logged out: nothing to tell apart, so every run counts and limits stay on
            rows = [r for r in rows if r["bucket"] != "claude" or r["account"] == current]
    ms = lambda dt: int(dt.timestamp() * 1000)
    now_ms = int(now * 1000)
    sum_ = lambda b, f, after: sum(r[f] for r in rows if r["bucket"] == b and r["created"] >= after)
    cnt = lambda b, after: sum(1 for r in rows if r["bucket"] == b and r["created"] >= after)
    plan_items = plan_usage() if plan else None
    # Daemon-format windows use "kind" (session/week); legacy /usage labels also supported
    plan_pcts = {}
    for i in plan_items or []:
        kind = i.get("kind")
        pct = i.get("used_pct") if kind else i.get("pct")  # daemon: used_pct, legacy: pct
        if kind == "session":
            plan_pcts["plan_session_pct"] = pct
        elif kind == "week":
            plan_pcts["plan_week_pct"] = pct
        else:
            # Legacy /usage label format
            label = i.get("label", "")
            if label in PLAN_KEYS:
                plan_pcts[PLAN_KEYS[label]] = pct if pct is not None else i.get("pct")
    return {
        "plan": [_plan_row(i) for i in plan_items] if plan_items is not None else None,
        "openrouter": {"day_usd": sum_("openrouter", "cost", ms(midnight)), "month_usd": sum_("openrouter", "cost", ms(month)),
                       "runs_today": cnt("openrouter", ms(midnight))},
        "claude": {"window_tokens": sum_("claude", "fresh", now_ms - FIVE_H), "week_tokens": sum_("claude", "fresh", now_ms - WEEK),
                   "cache_read_week": sum_("claude", "cacheRead", now_ms - WEEK), "list_price_week": sum_("claude", "cost", now_ms - WEEK),
                   "runs_5h": cnt("claude", now_ms - FIVE_H), "runs_week": cnt("claude", now_ms - WEEK), **plan_pcts},
        "codex": {"window_tokens": sum_("codex", "fresh", now_ms - FIVE_H), "week_tokens": sum_("codex", "fresh", now_ms - WEEK),
                  "cache_read_week": sum_("codex", "cacheRead", now_ms - WEEK), "runs_5h": cnt("codex", now_ms - FIVE_H), "runs_week": cnt("codex", now_ms - WEEK)},
    }


LABEL = {"plan_session_pct": "your plan's current session", "plan_week_pct": "your plan's weekly quota", "day_usd": "today's spend", "month_usd": "this month's spend", "window_tokens": "the 5-hour token budget", "week_tokens": "the 7-day token budget"}


def exhausted(bucket, lim=None, use=None):
    """Reasons a bucket may not start new work (aggregate limits only)."""
    lim = lim or limits()
    use = use or usage(plan=any(lim["claude"][k] for k in ("plan_session_pct", "plan_week_pct")))
    out = []
    for k in {"openrouter": ("day_usd", "month_usd"), "codex": ("window_tokens", "week_tokens")}.get(bucket, ("window_tokens", "week_tokens", "plan_session_pct", "plan_week_pct")):
        cap = lim[bucket][k]
        if cap and use[bucket].get(k) is not None and use[bucket][k] >= cap:
            if k.endswith("_pct"):
                out.append(f"{LABEL[k]} is at {use[bucket][k]:.0f}% (limit {cap:.0f}%)")
                continue
            out.append(f"{LABEL[k]} is used up ({use[bucket][k]:,.2f} of {cap:,.2f})" if "usd" in k else f"{LABEL[k]} is used up ({use[bucket][k]:,.0f} of {cap:,.0f} tokens)")
    return out


def _cli(*a):
    return subprocess.run(["opencode", "api", *a], capture_output=True, text=True, timeout=20).stdout


def _log(event):
    try:
        ev = json.load(open(EVENTS))
    except (OSError, ValueError):
        ev = []
    ev.insert(0, {"time": int(time.time() * 1000), "text": event})
    json.dump(ev[:50], open(EVENTS, "w"))


def events():
    try:
        return json.load(open(EVENTS))
    except (OSError, ValueError):
        return []


def enforce():
    """Interrupt running sessions that went over a per-run cap, or whose bucket has used up a day/month/5h/week limit."""
    try:
        active = list((json.loads(_cli("GET", "/api/session/active") or "{}").get("data") or {}).keys())
    except Exception:   # no opencode (or no service): native turns are still watched
        active = []
    native_active = native.running()
    if not active and not native_active:
        return
    lim = limits()
    use = usage(plan=any(lim["claude"][k] for k in ("plan_session_pct", "plan_week_pct")))
    stopped = []
    for sid in active:
        try:
            s = json.loads(_cli("GET", f"/api/session/{sid}")).get("data") or {}
        except Exception:
            continue
        m = s.get("model") or {}
        if m.get("providerID") in SKIP or not m:
            continue
        bucket = "claude" if m.get("providerID", "").startswith("claude-code") else "openrouter"
        t = s.get("tokens") or {}
        fresh = t.get("input", 0) + t.get("output", 0) + (t.get("cache") or {}).get("write", 0)
        why = None
        if bucket == "openrouter" and lim["openrouter"]["run_usd"] and s.get("cost", 0) >= lim["openrouter"]["run_usd"]:
            why = f"it passed the per-run cap of ${lim['openrouter']['run_usd']:g}"
        elif bucket == "claude" and lim["claude"]["run_tokens"] and fresh >= lim["claude"]["run_tokens"]:
            why = f"it passed the per-run cap of {lim['claude']['run_tokens']:,.0f} tokens"
        else:
            r = exhausted(bucket, lim, use)
            if r:
                why = r[0]
        if why:
            _cli("POST", f"/api/session/{sid}/interrupt")
            _log(f"Stopped “{(s.get('title') or sid)[:60]}”: {why}.")
            stopped.append(sid)
    for n in native_active:   # a turn through the engine command: the limits of its own sign-in
        bucket = "codex" if n.get("engine") == "codex" else "claude"
        cap = lim[bucket]["run_tokens"]
        why = f"it passed the per-run cap of {cap:,.0f} tokens" if cap and n["fresh"] >= cap else (exhausted(bucket, lim, use) or [None])[0]
        if why:
            native.stop(n["session"]); _log(f"Stopped “{(n['title'] or n['session'])[:60]}”: {why}."); stopped.append(n["session"])
    return stopped


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "check":
        why = exhausted(sys.argv[2])
        if why:
            print("[budget] not started: " + "; ".join(why) + ". Raise it on the Budgets tab (agents.sh report -o).")
            sys.exit(1)
    elif cmd == "enforce":
        enforce()
    else:
        print(__doc__)
        sys.exit(2)
