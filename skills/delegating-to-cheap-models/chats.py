#!/usr/bin/env python3
"""Per-chat share of the Claude subscription usage, from Claude Code's own transcripts (~/.claude/projects/**/*.jsonl).
Each assistant message records its token usage. A chat's share is its list-price-weighted tokens divided by all chats' in the
same window, so Opus counts more than Haiku, and cache reads count little. Multiplying by the plan's own percentage
(`claude -p /usage`, via budget.plan_usage) gives an estimate of how much of the session / weekly quota that chat used.
It is an estimate: transcripts on this machine only, and Anthropic's real weighting is not published.
Every request is tagged with an origin: you (a prompt you typed), skill (inside a skill, named: one you ran as /name or one the
model invoked with the Skill tool, until your next prompt), subagent (a sidechain), or system (automated notifications)."""
import glob, json, os, re, sys, time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import accounts  # noqa: E402

# list price per million tokens: input, output; cache write x1.25, cache read x0.1
PRICE = {"haiku": (1, 5), "sonnet": (3, 15), "opus": (5, 25)}
_cache = {}  # path -> (mtime, size, entries, title, cwd)


def _price(model):
    for k, v in PRICE.items():
        if k in (model or ""):
            return v
    return PRICE["sonnet"]


SYSTEM_MARKS = ("[SYSTEM NOTIFICATION", "<task-notification", "<side-sessions-event", "<ci-monitor-event", "<system-notification")
CMD = re.compile(r"<command-name>/?([^<\s]+)</command-name>")


def _prompt_text(d):
    """Text of a real user prompt, or None for tool results and injected meta messages."""
    if d.get("isMeta") or d.get("isSidechain"):
        return None
    c = (d.get("message") or {}).get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list) and not any(isinstance(b, dict) and b.get("type") == "tool_result" for b in c):
        return " ".join(b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text")
    return None


def _parse(path):
    st = os.stat(path)
    hit = _cache.get(path)
    if hit and hit[0] == st.st_mtime and hit[1] == st.st_size:
        return hit[2:]
    msgs, title, cwd, sid = {}, "", "", os.path.basename(path)[:-6]
    kind, skill = "you", ""  # origin of the assistant messages that follow, until the next prompt you type
    with open(path, "rb") as f:
        for line in f:
            if b'"custom-title"' in line:
                try: title = json.loads(line).get("customTitle") or title
                except ValueError: pass
                continue
            is_user = b'"type":"user"' in line
            is_asst = b'"type":"assistant"' in line and b'"usage"' in line
            if not (is_user or is_asst):
                continue
            try: d = json.loads(line)
            except ValueError: continue
            if is_user:
                t = _prompt_text(d)
                if t is not None:
                    m = CMD.search(t)
                    if any(k in t for k in SYSTEM_MARKS): kind, skill = "system", ""
                    elif m: kind, skill = "skill", m.group(1)
                    else: kind, skill = "you", ""
                continue
            m, u = d.get("message") or {}, (d.get("message") or {}).get("usage") or {}
            if not u: continue
            cwd = d.get("cwd") or cwd
            sid = d.get("sessionId") or sid
            ts = datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00")).timestamp()
            pi, po = _price(m.get("model"))
            fresh_in = u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
            cost = (u.get("input_tokens", 0) * pi + u.get("cache_creation_input_tokens", 0) * pi * 1.25
                    + u.get("cache_read_input_tokens", 0) * pi * 0.1 + u.get("output_tokens", 0) * po) / 1e6
            if d.get("isSidechain"): k, s = "subagent", ""
            else: k, s = kind, skill
            msgs[m.get("id") or d.get("uuid")] = (ts, fresh_in + u.get("output_tokens", 0), cost, m.get("model") or "", k, s)
            for b in m.get("content") if isinstance(m.get("content"), list) else []:  # the model invoked a skill: it owns what follows
                if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "Skill" and not d.get("isSidechain"):
                    kind, skill = "skill", (b.get("input") or {}).get("skill", "?")
    entries = list(msgs.values())
    _cache[path] = (st.st_mtime, st.st_size, entries, title, cwd, sid)
    return entries, title, cwd, sid


def _reset_start(resets, span_s):
    """Start of the plan window: its reset time minus its length. resets looks like 'Nov 7 at 1:09am (Europe/Berlin)'."""
    r = accounts.reset_ts(resets)
    return None if r is None else r - span_s


def _windows(windows, now, read_at=None):
    """(sessionStart, weekStart) in seconds from an account's quota windows, read at `read_at` (default now); the last
    5 h / 7 d when unknown. Handles both daemon-format windows (kind, used_pct, reset_at as epoch) and legacy /usage
    windows (label, pct, resets as text)."""
    at = read_at or now
    sess = week = None
    for w in windows or []:
        kind = w.get("kind")
        if kind == "session" or (kind is None and w.get("label") == "Current session"):
            sess = w
        elif kind == "week" or (kind is None and w.get("label") == "Current week (all models)"):
            week = w
    def _start(w, span):
        if not w: return None
        if w.get("reset_at") and isinstance(w.get("reset_at"), (int, float)):
            return w["reset_at"] - span  # epoch seconds from daemon
        # Legacy: parse the text reset string
        r = accounts.reset_ts(w.get("resets"), at) if w.get("resets") else None
        return None if r is None else r - span
    return _start(sess, 5 * 3600) or now - 5 * 3600, _start(week, 7 * 86400) or now - 7 * 86400


def chat_usage(plan):
    """plan: budget.plan_usage() items (the ~/.claude account). Flat rows (account x chat x origin x skill x model) with
    [requests, tokens, weighted cost] for the current session and week of the row's own account; the page groups and
    filters them. Transcripts are read from every Claude config folder; each request goes to the account the login
    timeline says was in that folder then, or "unassigned" before tracking began."""
    now = time.time()
    state = accounts.load()
    # Look up session/week from plan (daemon-format: kind="session"/"week")
    sess = week = None
    for p in plan or []:
        k = p.get("kind")
        if k == "session": sess = p
        elif k == "week": week = p
        elif k is None:  # legacy label format
            lbl = p.get("label", "")
            if lbl == "Current session": sess = p
            elif lbl == "Current week (all models)": week = p
    snap = lambda aid: state["snapshots"].get(aid) or {}
    win = {aid: _windows(snap(aid).get("windows"), now, (snap(aid).get("read_at") or 0) / 1000 or None) for aid in state["accounts"]}
    win["unassigned"] = _windows(None, now)
    t5, tw = _windows(plan, now)
    oldest = min([tw] + [w[1] for w in win.values()])
    chats, rows = {}, {}
    for folder in accounts.folders():
        for path in glob.glob(os.path.join(folder, "projects", "**", "*.jsonl"), recursive=True):
            try:
                if os.stat(path).st_mtime < oldest:
                    continue
                entries, title, cwd, sid = _parse(path)
            except OSError:
                continue
            c = chats.setdefault(sid, {"title": "", "project": "", "last": 0})
            c["title"] = title or c["title"]
            c["project"] = os.path.basename(cwd) if cwd else c["project"]
            for ts, tokens, cost, model, kind, skill in entries:
                acct = accounts.account_at(folder, int(ts * 1000), state) or "unassigned"
                a5, aw = win.get(acct) or win["unassigned"]
                if ts < aw:
                    continue
                c["last"] = max(c["last"], int(ts * 1000))
                short = re.sub(r"^claude-|-\d+(-\d+)*$", "", model) or "?"
                if "synthetic" in short:
                    continue
                r = rows.setdefault((acct, sid, kind, skill, short), {"account": acct, "sid": sid, "kind": kind, "skill": skill, "model": short,
                                                                    "s": [0, 0, 0.0], "w": [0, 0, 0.0]})
                for k, start in (("w", aw), ("s", a5)):
                    if ts >= start:
                        r[k][0] += 1; r[k][1] += tokens; r[k][2] += cost
    for sid in list(chats):
        if not any(r["sid"] == sid for r in rows.values()):
            del chats[sid]
    for c in chats.values():
        c["title"] = c["title"] or "(untitled)"; c["project"] = c["project"] or "?"
    return {"rows": list(rows.values()), "chats": chats, "sessionStart": int(t5 * 1000), "weekStart": int(tw * 1000),
            "plan": {"session": sess, "week": week}, "accounts": accounts.cards(state),
            "windows": {aid: {"sessionStart": int(a * 1000), "weekStart": int(b * 1000)} for aid, (a, b) in win.items()}}


if __name__ == "__main__":
    import sys; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import budget
    t = time.time(); r = chat_usage(budget.plan_usage())
    print(f"{len(r['chats'])} chats, {len(r['rows'])} rows in {time.time()-t:.1f}s")
    for w in ("s", "w"):
        tot = sum(x[w][2] for x in r["rows"]) or 1; by = {}
        for x in r["rows"]:
            k = x["kind"] + (":" + x["skill"] if x["skill"] else ""); by[k] = by.get(k, 0) + x[w][2]
        print(w, [(k, round(100 * v / tot)) for k, v in sorted(by.items(), key=lambda kv: -kv[1])[:8]])
