#!/usr/bin/env python3
"""Run cards: what the live runs view shows, as data. Every host draws the same cards from this.

  cards.py json              the cards (JSON): name, elapsed, kind (task|workflow), what it can use, pipeline, steps, links
  cards.py text [--watch] [--advanced]    compact terminal rows, with optional steps and links
  cards.py dismiss <id>...   hide runs from the cards (a marker file; the run stays in the dashboard)
  cards.py stop <run_id>     stop a running run
  cards.py group <run_id> <name>  put a run in a group ("" takes it out)
  cards.py task <json>       start a task: {"task", "model", "tier", "capabilities", "dir"}
  cards.py say <run_id> <t> [step] [model] [engine]  a follow-up message: continue_task for a task (`model` switches it), message_run for a workflow (to `step`, else the running one)
  cards.py chat <run_id> [step]  the last 12 messages of a step's agent session (default: the running step): [{"role", "text", "tools"}]

A host adapter (the Claude Code desktop mod, an opencode plugin, a terminal) only draws this model.
What is shown, in which words, and what a press does all live here. The drawing itself is standard library only.
"""
import json, os, re, shutil, sys, textwrap, time

import engine
import engines
import questions

MAX_CARDS = 30   # ended runs beyond this are on the dashboard; a run that is live or waits for an answer always shows
LIVE = ("running", "starting")
OPEN = LIVE + ("waiting",)   # not over yet: running, or a person has to answer
MARK = {"waiting": "◐", "running": "●", "starting": "●", "passed": "✓", "failed": "✕", "crashed": "✕", "stopped": "■", "pending": "○", "skipped": "–", "exhausted": "✕"}
WORD = {"waiting": "needs an answer", "running": "running", "starting": "starting", "passed": "passed", "failed": "failed", "crashed": "crashed", "stopped": "stopped", "pending": "waiting", "skipped": "skipped", "exhausted": "gave up"}
TONE = {"waiting": "warn", "passed": "ok", "running": "run", "starting": "run", "failed": "fail", "crashed": "fail", "exhausted": "fail", "stopped": "warn", "pending": "wait", "skipped": "wait"}
ACCESS = {"ro": "read only", "sh": "shell", "rw": "edit"}
MODEL = {"flash": "DeepSeek Flash", "pro": "DeepSeek Pro", "gemini": "Gemini", "haiku": "Claude Haiku", "sonnet": "Claude Sonnet", "opus": "Claude Opus", "fable": "Claude Fable",
         "haiku-api": "Claude Haiku (API)", "sonnet-api": "Claude Sonnet (API)", "opus-api": "Claude Opus (API)"}


def runs_dir():
    return os.path.join(engine.STATE, "runs")


def can_use(names, profile="delegate"):
    """Plain labels for what a run or step may use: `Browser: on (Delegate profile)`, `github: on`, or `Nothing extra`."""
    out = ["Browser: on (%s)" % ("Delegate profile" if (profile or "delegate") == "delegate" else profile) if n == "browser_use" else "%s: on" % n
           for n in (names or [])]
    return out or ["Nothing extra"]



def elapsed(seconds):
    """How long a run took, the way Claude's Background tasks says it: 4s, 2m 05s, 1h 02m."""
    s = max(0, int(seconds or 0))
    if s < 60: return "%ds" % s
    if s < 3600: return "%dm %02ds" % (s // 60, s % 60)
    return "%dh %02dm" % (s // 3600, (s % 3600) // 60)


def short_name(text, n=46):
    """A row name from a task's own words: its first line, cut on a word, an ellipsis when cut."""
    line = next((l.strip() for l in (text or "").splitlines() if l.strip()), "")
    if len(line) <= n: return line.rstrip(".")
    cut = line[:n].rsplit(" ", 1)[0].rstrip(" ,.;:-")
    return cut + "…"


def money(v):
    return "$0" if not v else ("$%.4f" % v if v < 0.01 else "$%.2f" % v)


def cost_text(cost_usd, quota_usd, quota_pct=None, zero=""):
    """What a step or run cost: dollars for OpenRouter work; for subscription work its share of the plan's session, which
    the engine worked out when the step ended (`subscription` where it could not), never `$`. A run of both kinds shows
    both: `$0.012 · ≈ 0.4% of session quota`."""
    if quota_usd:
        q = "subscription" if quota_pct is None else "≈ %s%% of session quota" % ("%.1f" % quota_pct if quota_pct >= 0.1 else "<0.1")
        return " · ".join(x for x in (money(cost_usd) if cost_usd else "", q) if x)
    return money(cost_usd) if cost_usd else zero


def model_name(m):
    return MODEL.get(m) or (m or "").split("/")[-1]


def say(status):  # the word for a state, except where the mark already says it
    return "" if status == "passed" else WORD.get(status, status)


def _read(path, default=None):
    try:
        with open(path) as f: return json.load(f)
    except (OSError, ValueError): return default


def _flatten(steps, depth=0):
    out = []
    for s in steps or []:
        out.append({**s, "depth": depth})
        out += _flatten(s.get("steps"), depth + 1)
    return out


def _step(s, profile="delegate", task=False):
    loop = s.get("type") == "loop"
    name = engine.turn_label(s["id"]) if task else s["id"]
    secs = s.get("duration_s") or 0
    dur = "" if not secs else ("%ds" % round(secs) if secs < 60 else "%dm" % round(secs / 60))
    model = model_name(s["model"]) if s.get("model") and not loop else ""
    eng = engines.short(s["engine"]) if s.get("engine") and not loop else ""   # which engine ran the turn, in plain words
    if loop:
        detail = _rounds(s)
    else:
        detail = " · ".join(x for x in (say(s["status"]), model, eng, dur) if x)
    scaps = s.get("capabilities") if isinstance(s.get("capabilities"), list) else []
    return {"id": s["id"], "depth": s["depth"], "status": s["status"], "mark": MARK.get(s["status"], "●"), "tone": TONE.get(s["status"], "wait"),
            "name": name, "detail": detail, "state": "" if loop else say(s["status"]), "model": model, "model_id": (s.get("model") or "") if not loop else "", "engine": eng, "engine_id": (s.get("engine") or "") if not loop else "", "time": "" if loop else dur, "cost": cost_text(s.get("cost_usd"), s.get("quota_usd"), s.get("quota_pct")),
            "error": s.get("error") or "", "loop": loop, "chat": bool(s.get("session")), "session": s.get("session") or "", "can_use": can_use(scaps, profile),
            "access": ACCESS.get(s.get("tier")) or ("shell" if s.get("type") == "shell" else "read only")}


def _rounds(s):
    """A loop in words: its steps repeat, a round at a time, until the check passes or the rounds run out."""
    i, mx, st = s.get("iteration") or 0, s.get("max"), s["status"]
    if not i: return "up to %s rounds" % mx
    if st == "passed": return "passed in round %s of %s" % (i, mx)
    if st == "exhausted": return "not passed after %s rounds" % mx
    if st in LIVE: return "round %s of %s" % (i, mx)
    return "%s in round %s of %s" % (say(st), i, mx)


def _asked(req):
    """What a workflow run was asked: the value of its first required var (brief, task, url), for a run with no title."""
    try: declared = (engine.yaml.safe_load(req.get("yaml") or "") or {}).get("vars") or {}
    except Exception: declared = {}
    given = req.get("vars") or {}
    return next((str(given[k]) for k, v in declared.items() if v is None and str(given.get(k) or "").strip()), "")


def card(run_id, dash):
    d = os.path.join(runs_dir(), run_id)
    s = _read(os.path.join(d, "state.json"))
    if s is None: return None                      # the engine is still starting this run
    if s.get("status") == "running" and s.get("pid"):
        try: os.kill(s["pid"], 0)
        except ProcessLookupError: s["status"], s["error"] = "crashed", "engine process is gone"
        except PermissionError: pass
    req = _read(os.path.join(d, "request.json"), {})
    steps = _flatten(s.get("steps"))
    top = [x for x in steps if x["depth"] == 0]
    done = sum(1 for x in top if x["status"] == "passed")
    active = next((i for i, x in enumerate(top) if x["status"] != "passed"), -1)
    cur = next((x for x in steps if x["id"] == s.get("current")), None)
    st = s["status"]
    kind = req.get("kind") or s.get("kind") or "workflow"
    asked = questions.open_questions(run_id, s) if st in ("running", "waiting") else []
    if asked: st = "waiting"   # an agent of this run, or of one it started, asks something: it needs you, like a person step
    task = kind == "task"
    now = ""
    if s["status"] in LIVE and s.get("current"):
        now = engine.turn_label(s["current"]) if task else s["current"] + (" · round %s of %s" % (cur["iteration"], cur["max"]) if cur and cur.get("iteration") else "")
    caps = s.get("capabilities") if isinstance(s.get("capabilities"), dict) else {}
    enabled = caps.get("enabled") if isinstance(caps.get("enabled"), list) else (s.get("capabilities") if isinstance(s.get("capabilities"), list) else [])
    profile = caps.get("profile") or "delegate"
    name = s.get("name") or "Workflow"
    started = s.get("started") or 0
    # the pipeline's one line: a task counts turns, a workflow names the step it is on
    if not top: caption = ""
    elif task: caption = "All %d turns done" % len(top) if active == -1 else "Turn %d" % (active + 1)
    else: caption = "All %d %s done" % (len(top), "step is" if len(top) == 1 else "steps are") if active == -1 else "Step %d of %d · %s" % (active + 1, len(top), top[active]["id"])
    out = {
        "id": run_id, "title": "Task" if kind == "task" else name, "workflow": "Task" if kind == "task" else name,
        # the row's name: a title given at start, else a task's first words, else the workflow's name
        "name": (req.get("title") or "").strip() or short_name(req.get("task") if kind == "task" else _asked(req)) or name,
        "group": req.get("group") or "",
        "elapsed": elapsed(((s.get("ended") or time.time()) - started) if started else 0),
        "kind": kind, "can_use": can_use(enabled, profile),
        "status": st, "mark": MARK.get(st, "●"), "tone": TONE.get(st, "wait"),
        "summary": ("%d/%d steps" % (done, len(top))) if st in LIVE else (say(st) or "passed"),
        "cost": cost_text(s.get("cost_usd"), s.get("quota_usd"), s.get("quota_pct"), zero=money(0)), "now": now, "error": s.get("error") or "",
        "branch": s.get("branch") or "", "worktree": s.get("worktree") or "",
        "pipeline": {"steps": [{"id": x["id"], "status": x["status"]} for x in top], "caption": caption},
        "steps": [_step(x, profile, task) for x in steps],
        "file": req.get("file") or "", "dashboard": "%s#workflows/%s" % (dash, run_id), "dismissable": s["status"] not in LIVE,
        "questions": [] if s.get("parent") else asked,   # a child's question is its top run's
    }
    # a task is one conversation: each message is a turn of it (the engine runs a turn as a step, do, do-2, ...)
    # the chat a workflow opens on: the agent step running now, else the last one that ran
    talk = [x["id"] for x in steps if x.get("session")]
    out["chat_step"] = s["current"] if s.get("current") in talk else (talk[-1] if talk else "")
    if kind == "task": out["task"], out["turns"], out["model"] = req.get("task") or "", len(top), (top[-1].get("model") if top else "") or ""
    if kind == "task": out["engine"] = engines.short((top[-1].get("engine") if top else "") or "")
    return out


def dashboard_url():
    u = (_read(os.path.join(engine.STATE, "ui.json"), {}) or {}).get("url") or "http://localhost:49377/#workflows"
    return re.sub(r"#.*$", "", u)


def cards(include_archived=False):
    runs = runs_dir()
    if not os.path.isdir(runs): return []
    dash, out = dashboard_url(), []
    for rid in sorted(os.listdir(runs), reverse=True):
        if not include_archived and os.path.exists(os.path.join(runs, rid, "archived")): continue
        if len(out) >= MAX_CARDS and (_read(os.path.join(runs, rid, "state.json")) or {}).get("status") not in OPEN: continue
        c = card(rid, dash)
        if c and (len(out) < MAX_CARDS or c["status"] in OPEN): out.append(_plain(c))
    return out


def _plain(o):
    """Every string in a card or chat as plain text: a run saved before the engine cleaned its errors still draws."""
    if isinstance(o, str): return engine.plain(o)
    if isinstance(o, list): return [_plain(x) for x in o]
    if isinstance(o, dict): return {k: _plain(v) for k, v in o.items()}
    return o


def dismiss(ids):
    for rid in ids:
        if re.fullmatch(r"[0-9A-Za-z-]+", rid) and os.path.isdir(os.path.join(runs_dir(), rid)):
            engine.close_run(rid)   # a dismissed run releases its Chrome and profile folder before it is archived
            open(os.path.join(runs_dir(), rid, "archived"), "w").write(time.strftime("%Y-%m-%dT%H:%M:%S"))


# ---------------------------------------------------------------- commands the Claude pane calls

def task(a):
    """Start a task from the pane: {"task", "model", "engine"?, "tier", "capabilities", "dir", "title"?} -> start_task's result."""
    a = a or {}
    return engine.start_task(a.get("task") or "", a.get("model") or None, a.get("tier") or "ro", a.get("capabilities"), a.get("dir"), title=a.get("title"), engine=a.get("engine") or None, **({"group": a["group"]} if a.get("group") else {}))


def stop(run_id, step_only=False):
    """Stop a running run (the pane's stop button), or with `step_only` just the step running now: the run goes on."""
    return engine.stop_step(run_id) if step_only else engine.stop_run(run_id)


def models():
    """The pickers of the pane: {"default": the model a new chat starts with (Settings), "models": [{"value", "label"}],
    "default_engine", "engines": [{"value", "label", "models": [model values it can run]}]}; the engine is picked first and
    the model list is the engine's own. Models: the short names first, then every OpenRouter model."""
    names = engine.model_catalog()
    import native
    # Keep the access warning visible even in a narrow engine picker.
    labels = {"claude-code": "Claude Code", "codex": "Codex (full access)"}
    return {"default": engine.default_task_model(),
            "models": [{"value": m, "label": MODEL.get(m) or m.removeprefix("openrouter/")} for m in names],
            "default_engine": engines.offered_or_default(engine.default_task_engine()),
            "engines": [{"value": e["id"], "label": labels.get(e["id"], e["label"]), "models": e["models"]} for e in engines.catalog(names, codex=native.codex_models())]}


def title(run_id, text):
    """Rename a run from the pane: {"run_id", "title"} or {"errors": [...]}."""
    return engine.set_title(run_id, text)


def group(run_id, name):
    """Put a run in a group from the pane: {"run_id", "group"} or {"errors": [...]}."""
    return engine.set_group(run_id, name)


def send(run_id, text, step=None, model=None, engine_=None):
    """A follow-up message: continue_task for a task (`model` and `engine_` switch them from this turn on); for a workflow,
    message_run to the step running now, or to `step` (the chat being read), which takes it after it ended too
    (the CLI command is `say`)."""
    req = _read(os.path.join(runs_dir(), run_id, "request.json"), {}) or {}
    return (engine.continue_task(run_id, text, model or None, engine_ or None) if req.get("kind") == "task"
            else engine.message_run(run_id, text, step or None, model or None, engine_ or None))


def chat(run_id, step=None):
    """A step's agent session (default: the step running now, else the last that ran) as [{"role", "text", "tools"}]:
    the prompt the step was sent, whole, then its last 12 messages; {"errors": [...]} on failure."""
    t = engine.transcript(run_id, step or None, last=100000, max_chars=100000)
    if t.get("errors"): return {"errors": t["errors"]}
    ms = t.get("messages", [])
    ms = ms[:1] + ms[1:][-12:]
    return _plain([{"role": m.get("role"), "text": (m.get("text") or "") if i == 0 else (m.get("text") or "")[:1500], "tools": m.get("tools") or []} for i, m in enumerate(ms)])


# ---------------------------------------------------------------- a terminal drawing of the cards (Codex, opencode, tmux)

COL = {"ok": "32", "run": "36", "fail": "31", "warn": "33", "wait": "90"}


def _c(txt, code, on): return f"\033[{code}m{txt}\033[0m" if on else txt


def render(cs, width, color=True, advanced=False):
    """Show the name and current state first. Keep step logs and paths in --advanced."""
    if not cs:
        return ["No runs to show.", "New run", dashboard_url() + "#workflows/new"]
    if advanced:
        return _render_details(cs, width, color)
    out = []
    for c in cs:
        status = WORD.get(c["status"], c["status"])
        title = textwrap.shorten(c["name"], width=max(4, width - 3), placeholder="…")
        if title == "…":
            title = c["name"][:max(3, width - 4)] + "…"
        if out:
            out.append("")
        out.append(_c(c["mark"], COL[c["tone"]], color) + " " + _c(title, "1", color))
        info = [status.capitalize(), c["elapsed"], c["cost"]]
        out.extend(textwrap.wrap(" · ".join(info), max(8, width), initial_indent="  ", subsequent_indent="  "))
        if c["now"]:
            out.extend(textwrap.wrap(c["now"], max(8, width), initial_indent="  ", subsequent_indent="  "))
    out.extend(["", "All runs", dashboard_url() + "#workflows"])
    return out


def _render_details(cs, width, color):
    inner, out = max(30, width - 4), []
    for c in cs:
        rows = [_c(c["mark"], COL[c["tone"]], color) + " " + _c(c["name"], "1", color) + _c("  " + c["elapsed"] + " · " + c["cost"] + (" · " + c["now"] if c["now"] else ""), "90", color)]
        if c["error"]: rows.append("  " + _c(c["error"][:inner * 2], "31", color))
        rows.append("  " + _c(" · ".join(x for x in (c["workflow"], c["id"], ("branch " + c["branch"]) if c["branch"] else "") if x), "90", color))
        if c["pipeline"]["steps"]:
            rows += ["  ▼ " + _c("Progress", "1;90", color), "      " + "".join(_c("●" if p["status"] == "passed" else "◉" if p["status"] in LIVE else MARK.get(p["status"], "○"), COL[TONE.get(p["status"], "wait")], color) + ("──" if i < len(c["pipeline"]["steps"]) - 1 else "") for i, p in enumerate(c["pipeline"]["steps"])), "      " + _c(c["pipeline"]["caption"], "90", color)]
        rows.append("  ▼ " + _c("Steps (%d)" % len(c["steps"]), "1;90", color))
        for s in c["steps"]:
            pad = "      " + "  " * s["depth"]
            rows.append(pad + _c(s["mark"], COL[s["tone"]], color) + " " + _c(s["name"], "1" if s["status"] == "running" or s["loop"] else "0", color) + (_c("  " + s["cost"], "90", color) if s["cost"] else ""))
            if s["detail"]: rows.append(pad + "  " + _c(s["detail"], "90", color))
            if s["error"]: rows.append(pad + "  " + _c(s["error"][:inner], "31", color))
        foot = "dashboard: " + c["dashboard"] + ("   file: " + c["file"] if c["file"] else "") + ("   dismiss: cards.py dismiss " + c["id"] if c["dismissable"] else "")
        rows += ["", "  " + _c(foot, "90", color)]
        out += ["─" * inner] + rows + [""]
    return out


if __name__ == "__main__":
    a = sys.argv[1:]
    cmd = a[0] if a else "text"
    if cmd == "json": print(json.dumps(cards("--all" in a)))
    elif cmd == "task": print(json.dumps(task(json.loads(a[1]))))
    elif cmd == "models": print(json.dumps(models()))
    elif cmd == "title": print(json.dumps(title(a[1], a[2] if len(a) > 2 else "")))
    elif cmd == "group": print(json.dumps(group(a[1], a[2] if len(a) > 2 else "")))
    elif cmd == "say": print(json.dumps(send(a[1], a[2], a[3] if len(a) > 3 else None, a[4] if len(a) > 4 else None, a[5] if len(a) > 5 else None)))
    elif cmd == "chat": print(json.dumps(chat(a[1], a[2] if len(a) > 2 else None)))
    elif cmd == "stop": print(json.dumps(stop(a[1])))
    elif cmd == "stop-step": print(json.dumps(stop(a[1], True)))
    elif cmd == "dismiss": dismiss([x for x in a[1:] if not x.startswith("-")])
    elif cmd == "text":
        tty = sys.stdout.isatty() or "--color" in a
        while True:
            lines = render(cards("--all" in a), shutil.get_terminal_size((100, 30)).columns, tty, advanced="--advanced" in a)
            if "--watch" in a: sys.stdout.write("\033[2J\033[H")
            print("\n".join(lines)); sys.stdout.flush()
            if "--watch" not in a: break
            time.sleep(2)
    else: print(__doc__); sys.exit(2)
