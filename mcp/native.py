#!/usr/bin/env python3
"""Claude and Codex turns through the engine command (`qove-daemon runtime run claude|codex ...`), docs/adr/0012. One state folder per
Delegate session under <state>/native/<session>/ maps the session to the engine's own session id; turns.jsonl holds one
line per turn for the budgets and the Costs page. Functions only; the command is a child process and the two share the
contract in that record, nothing else.
  native.py run -E claude-code|codex -m MODEL -t TIER -d DIR -s SESSION -T TITLE [-a AGENT] PROMPT_FILE|-
  native.py stop SESSION | msg SESSION TEXT | messages SESSION"""
import argparse, contextlib, fcntl, json, os, signal, subprocess, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engines  # noqa: E402  (the engines a person can choose: names, labels, what each can run)

# Delegate's own tool server, denied to every delegated turn with `--deny-tool` (the daemon merges denials into the engine's one
# switch): an agent must not start workflows. The server as a plugin names it, and as a hand-registered one.
DENY_DELEGATE = ("mcp__plugin_delegate_delegate", "mcp__delegate")
PLUGIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUDGET = os.path.join(PLUGIN, "skills", "delegating-to-cheap-models", "budget.py")
LOST = "The earlier conversation could not be continued; the agent went on in a fresh session without it."
STOP = {"asked": False, "child": None}


def _root():
    return os.path.join(os.environ.get("DELEGATE_STATE") or os.path.expanduser("~/.local/state/delegate"), "native")


def _dir(session): return os.path.join(_root(), session)


# Everything under <state>/native is private to the user: folders 0700, files 0600. Set on the folders and files themselves, never
# with a process-wide umask: the engine command, Claude and its shell inherit that, and files an agent makes in the project
# must come out as they would for the person at a terminal.
def _mkdir(path):
    os.makedirs(path, mode=0o700, exist_ok=True); os.chmod(path, 0o700)


def _open(path, mode="w"):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | (os.O_APPEND if mode == "a" else os.O_TRUNC), 0o600)
    os.fchmod(fd, 0o600)
    return os.fdopen(fd, mode)


def _session_dir(session):
    _mkdir(_root()); _mkdir(_dir(session))


def is_native(session):
    """A chat that runs on this route: a turn ran here and left its state. A refused turn leaves only its lines (events.jsonl): it
    never changes which engine the chat belongs to."""
    return os.path.isfile(os.path.join(_dir(session), "state.json"))


def _load(session):
    try: return json.load(open(os.path.join(_dir(session), "state.json")))
    except (OSError, ValueError): return None


def _save(session, st):
    _session_dir(session)
    tmp = os.path.join(_dir(session), "state.json.tmp")
    with _open(tmp) as f: json.dump(st, f, indent=1)
    os.replace(tmp, os.path.join(_dir(session), "state.json"))


@contextlib.contextmanager
def _lock(session):
    _session_dir(session)
    with _open(os.path.join(_dir(session), "lock")) as f:
        fcntl.flock(f, fcntl.LOCK_EX); yield


def _stamp(pid):
    """When process `pid` started, as `ps` shows it; "" when there is no such process. A process id alone proves nothing after
    a crash (the number is reused), the id with its start time does."""
    try: return subprocess.run(["ps", "-o", "lstart=", "-p", str(int(pid))], capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, ValueError, subprocess.SubprocessError): return ""


def _owner(st):
    """Who the state's process id belongs to: "mine" (alive, and its start time is the recorded one), "unknown" (alive, but the
    start time cannot be compared: `ps` failed or none was recorded) or "none" (dead, or another process that reused the number)."""
    pid = st.get("pid")
    if not pid or pid < 1: return "none"
    try: os.kill(pid, 0)
    except ProcessLookupError: return "none"
    except PermissionError: pass
    now = _stamp(pid)
    if not now or not st.get("pid_start"): return "unknown"
    return "mine" if now == st["pid_start"] else "none"


def _mine(st):   # proof: the only state in which a process is signalled
    return _owner(st) == "mine"


def _busy(st):   # a turn may be running: a second run or message must wait for it, whatever `ps` says
    return _owner(st) != "none"


def _claim(st, pid):
    st["pid"], st["pid_start"] = pid, (_stamp(pid) if pid else "")


def _bucket(engine):
    """The budget a turn of this engine counts under."""
    return "codex" if engine == "codex" else "claude"


def _over_budget(engine="claude-code"):
    """Why a turn may not start now (budget.py's own check of the engine's bucket), or ""."""
    p = subprocess.run([sys.executable, BUDGET, "check", _bucket(engine)], capture_output=True, text=True)
    return "" if p.returncode == 0 else p.stdout.strip() or "[budget] not started: the budget check failed"


def _peek_queue(session):
    try: return "\n\n".join(json.loads(l) for l in open(os.path.join(_dir(session), "queue.jsonl")) if l.strip())
    except (OSError, ValueError): return ""


def _take_queue(session):
    text = _peek_queue(session)
    with contextlib.suppress(OSError): os.remove(os.path.join(_dir(session), "queue.jsonl"))
    return text


def _enqueue(session, text):
    with _open(os.path.join(_dir(session), "queue.jsonl"), "a") as f: f.write(json.dumps(text) + "\n")


def _events(session, **e):
    with _open(os.path.join(_dir(session), "events.jsonl"), "a") as f: f.write(json.dumps({"ts": round(time.time(), 3), **e}) + "\n")


def _servers(agent):
    """The agent variant `<role>--on-<a>+<b>`: its role's instructions (engine.load_agents) and the servers it enables in
    Claude Code's form (capabilities). Returns (instructions or "", {name: entry}, role's tools)."""
    import capabilities, engine
    role, _, on = (agent or "").partition("--on-")
    a = engine.load_agents().get(role) or {}
    caps, out = capabilities.load(), {}
    for name in on.split("+") if on else []:
        if name not in capabilities.servers(caps): continue
        if name == "browser_use":
            import browser
            entry = browser.mcp_entry((caps.get("browser_use") or {}).get("profile", "delegate"))
        else: entry = capabilities._connector_entry(next(c for c in caps["connectors"] if c["name"] == name))
        out[name] = capabilities._claude_server(entry)
    return a.get("instructions", ""), out, a.get("tools") or []


def _plugin_ids():
    """The ids (`name@marketplace`) this plugin is installed under for the person's Claude: the name is read from the plugin's own
    manifest, the ids from Claude's installed-plugins list and the user settings (keys only), so a rename needs no change here."""
    try: name = json.load(open(os.path.join(PLUGIN, ".claude-plugin", "plugin.json")))["name"]
    except (OSError, ValueError, KeyError): return []
    cfg, ids = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"), set()
    for f, key in (("plugins/installed_plugins.json", "plugins"), ("settings.json", "enabledPlugins")):
        try: ids |= set(json.load(open(os.path.join(cfg, f))).get(key) or {})
        except (OSError, ValueError, AttributeError): pass
    return sorted(i for i in ids if i.split("@")[0] == name)


def _command(st, session, tier, agent, prompt):
    """The command line of one turn, and the files it names written under the session's folder."""
    d = _dir(session)
    instructions, servers, tools = _servers(agent)
    for name, text in (("prompt.md", prompt), ("system.md", instructions), ("mcp.json", json.dumps({"mcpServers": servers}) if servers else "")):
        p = os.path.join(d, name)
        if text:
            with _open(p) as f: f.write(text)
        elif os.path.exists(p) and name != "prompt.md": os.remove(p)
    _open(os.path.join(d, "raw.log"), "a").close()   # made here, so the command appends to a file that is already private
    cmd = [engines.command_name(), "runtime", "run", engines.ENGINES[st["engine"]]["provider"]]
    if st["model"]: cmd += ["--model", st["model"]]
    cmd += ["--dir", st["dir"], "--access", "rw" if st["engine"] == "codex" else tier]   # codex has no narrower access
    if st["session_id"]: cmd += ["--resume", st["session_id"]]
    if instructions: cmd += ["--system-file", os.path.join(d, "system.md")]
    if servers: cmd += ["--mcp-config", os.path.join(d, "mcp.json")]
    end = ["--events", os.path.join(d, "events.jsonl"), "--raw-log", os.path.join(d, "raw.log"), os.path.join(d, "prompt.md")]
    if st["engine"] == "codex": return cmd + end   # the command offers codex no strict tool servers, no tool deny and no extra switches
    if os.environ.get("DELEGATE_EFFORT"): cmd += ["--engine-arg", "--effort", "--engine-arg", os.environ["DELEGATE_EFFORT"]]   # low|medium|high|xhigh|max
    if tier != "rw": cmd += ["--mcp-strict"]   # ro and sh get only the servers enabled in Delegate; rw also gets the owner's own
    if "delegate" not in tools:
        for name in DENY_DELEGATE: cmd += ["--deny-tool", name]
        if ids := _plugin_ids():   # and Delegate's plugin is not loaded at all (no server, no skills), for this one run only
            cmd += ["--engine-arg", "--settings", "--engine-arg", json.dumps({"enabledPlugins": {i: False for i in ids}})]
    return cmd + end


FULL_ACCESS = "Codex runs with full access: this step asked for less, but Codex can edit files and run commands."


def _events_size(session):
    try: return os.path.getsize(os.path.join(_dir(session), "events.jsonl"))
    except OSError: return 0


def _said_since(session, at):
    """The last thing the engine said after `at` bytes of the events file."""
    said = ""
    try:
        with open(os.path.join(_dir(session), "events.jsonl"), "rb") as f:
            f.seek(at)
            for line in f.read().decode("utf-8", "replace").splitlines():
                try: e = json.loads(line)
                except ValueError: continue
                if e.get("type") == "text" and e.get("text"): said = e["text"]
    except OSError: pass
    return said


def _codex_turn_usage(st, res):
    """On a resumed thread codex reports the thread's running token totals: keep them, and leave this turn's own part in `res`."""
    seen, keys = st.get("codex_seen") or {}, ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
    now = {k: int(res.get(k) or 0) for k in keys}
    if not res.get("ok") and not any(now.values()): return
    same = st["session_id"] and st["session_id"] == res.get("session_id") and all(now[k] >= seen.get(k, 0) for k in keys)
    if same: res.update({k: now[k] - seen.get(k, 0) for k in keys})
    st["codex_seen"] = now


def _turn(st, session, tier, agent, prompt):
    """One turn: (result dict or None, why it failed). Totals, the engine's session id and turns.jsonl are updated."""
    _events(session, type="user", text=prompt)
    if st["engine"] == "codex" and tier != "rw" and not st.get("full_access_said"):
        _events(session, type="note", text=FULL_ACCESS); st["full_access_said"] = True
    seen = _events_size(session)
    if STOP["asked"]: return None, _refused(session, "the turn was stopped before it started")
    try:
        p = subprocess.Popen(_command(st, session, tier, agent, prompt), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    except OSError as e:
        return None, _refused(session, f"the engine command {engines.command_name()} was not found or could not start ({e.strerror}); install it or set DELEGATE_ENGINE_BIN")
    STOP["child"] = p
    if STOP["asked"]: p.terminate()   # a stop that came while the child was being started: the handler could not see it yet
    out, err = p.communicate()
    STOP["child"] = None
    with contextlib.suppress(OSError): os.remove(os.path.join(_dir(session), "mcp.json"))   # the tool-server file is for this turn only
    try: res = json.loads(out.strip().splitlines()[-1])
    except (IndexError, ValueError): res = None
    if res is None: return None, (err.strip().splitlines() or [f"the command ended with exit {p.returncode} and no result"])[-1]
    res["error"] = str(res.get("error") or "").split("\n\n")[0]   # codex appends its own log to the reason
    if res.get("ok") and not res.get("text"): res["text"] = _said_since(session, seen)   # codex's answer is only in the events
    if st["engine"] == "codex": _codex_turn_usage(st, res)
    if res.get("session_id"): st["session_id"] = res["session_id"]
    if res.get("session_lost"): _events(session, type="note", text=LOST)
    t = st["totals"]
    for k, f in (("input", "input_tokens"), ("output", "output_tokens"), ("cache_read", "cache_read_tokens"), ("cache_write", "cache_write_tokens")):
        t[k] += int(res.get(f) or 0)
    t["cost_usd"] += float(res.get("cost_usd") or 0)
    st["turns"] += 1; st["resolved"] = res.get("model") or st.get("resolved", "")   # what the engine called the model: for display only
    with _open(os.path.join(_root(), "turns.jsonl"), "a") as f:
        f.write(json.dumps({"time": int(time.time() * 1000), "session": session, "engine": st["engine"], "model": st["model"], "resolved": st["resolved"], "agent": (agent or "").partition("--on-")[0],
                            "title": st["title"], "dir": st["dir"], "ok": bool(res.get("ok")), "input": int(res.get("input_tokens") or 0), "output": int(res.get("output_tokens") or 0),
                            "cache_read": int(res.get("cache_read_tokens") or 0), "cache_write": int(res.get("cache_write_tokens") or 0),
                            "cost_usd": float(res.get("cost_usd") or 0)}) + "\n")
    return res, "" if res.get("ok") else res.get("error") or "the turn failed"


def _listed(text, provider):
    """The entry for `provider` in `runtime list -o json`, or {}."""
    try: d = json.loads(text)
    except ValueError: return {}
    es = d if isinstance(d, list) else [x for v in d.values() if isinstance(v, list) for x in v] if isinstance(d, dict) else []
    return next((e for e in es if isinstance(e, dict) and provider in (e.get("provider"), e.get("name"), e.get("id"))), {})


def _list(path, *more):
    try: return subprocess.run([path, "runtime", "list", "-o", "json", *more], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError): return ""


def unavailable(engine="claude-code"):
    """Why this engine cannot run now, in one plain line naming what is missing, or "". The answer is kept in <state>/native/engine.ok
    (engine-codex.ok for Codex; `ok|no <path>`): a yes until the command's file changes, a no for ten minutes at most; asking is
    `runtime list -o json --quick`, which starts no engine. Claude needs all three access levels, Codex is offered with full access only."""
    short, provider = engines.short(engine), engines.ENGINES[engine]["provider"]
    name, path = engines.command_name(), engines.command()
    if not path:
        return f"{short} needs the {os.path.basename(name)} command, and it was not found. Install it or set DELEGATE_ENGINE_BIN, or choose the {engines.short(engines.DEFAULT)} engine."
    note = os.path.join(_root(), "engine.ok" if provider == "claude" else f"engine-{provider}.ok")
    try:
        ans, _, cb = open(note).read().strip().partition(" ")
        fresh = cb == path and os.path.getmtime(path) <= os.path.getmtime(note) and (ans == "ok" or time.time() - os.path.getmtime(note) < 600)
    except (OSError, ValueError): ans, fresh = "", False
    if not fresh:
        need = {"ro", "sh", "rw"} if provider == "claude" else {"rw"}
        ans = "ok" if need <= set(_listed(_list(path, "--quick"), provider).get("access_levels") or []) else "no"
        _mkdir(_root())
        with _open(note) as f: f.write(f"{ans} {path}\n")
    return "" if ans == "ok" else (f"{short} is not available: {os.path.basename(name)} is installed but does not offer {'Claude' if provider == 'claude' else short}. "
                                   f"Install or update {short}, or choose the {engines.short(engines.DEFAULT)} engine.")


def codex_models():
    """Codex's own model list as the command reports it (the account's catalog), [] when there is none. Kept for ten minutes:
    the full list asks every installed engine for its version, which takes a second or two."""
    path = engines.command()
    if not path: return []
    note = os.path.join(_root(), "codex.models")
    try:
        if time.time() - os.path.getmtime(note) < 600: return json.load(open(note))
    except (OSError, ValueError): pass
    models = [m for m in _listed(_list(path), "codex").get("models") or [] if isinstance(m, str)]
    _mkdir(_root())
    with _open(note) as f: json.dump(models, f)
    return models


def _refused(session, why):
    """A turn that never reached the engine command: the reason is put in the chat too (the command does that itself when it fails to start)."""
    _events(session, type="error", message=why)
    return why


def refuse(a, why):
    """Stop before any turn: the line goes to the chat of the session (its events; the chat keeps its engine) and to the caller."""
    _session_dir(a.session)
    text = sys.stdin.read() if a.prompt == "-" else open(a.prompt).read()
    _events(a.session, type="user", text=text.strip()); _refused(a.session, why)
    print(f"[agents] {why}", file=sys.stderr)
    print("[agents] session=%s model=%s/%s cost_usd=0.0000 cache_hit=0%% input=0 cache_read=0 cache_write=0 output=0 outcome=failed" % (
        a.session, engines.name_of(a.engine), a.model or "default"), file=sys.stderr)
    return 1


def run(a):
    session, tier = a.session, a.tier
    _mkdir(_root())
    wanted, kept = engines.name_of(a.engine), (_load(session) or {}).get("engine")
    why = engines.refusal(a.engine, a.model)
    if not why and kept and wanted != kept:   # a chat this route keeps is not moved: its memory is in that engine
        why = f"This chat already runs on {engines.short(kept)}, and its memory stays there. Start a new chat to use {engines.short(wanted)}."
    why = why or (unavailable(wanted) if wanted != engines.DEFAULT else "")
    if why: return refuse(a, why)
    text = sys.stdin.read() if a.prompt == "-" else open(a.prompt).read()
    no = _over_budget(wanted)   # after the engine's refusals: a used-up budget never hides them
    if no:
        _session_dir(session); _events(session, type="user", text=text.strip()); _refused(session, no); print(no, file=sys.stderr); return 1
    with _lock(session):
        st = _load(session) or {"engine": a.engine, "session_id": "", "totals": dict(input=0, output=0, cache_read=0, cache_write=0, cost_usd=0.0), "turns": 0}
        if _busy(st) and st["pid"] != os.getpid():
            print(f"[agents] {session} is running a turn; send it a message instead", file=sys.stderr); return 1
        st.update(dir=a.dir, model=a.model or st.get("model", ""), tier=tier, agent=a.agent or "", title=st.get("title") or a.title)
        st.setdefault("resolved", ""); _claim(st, os.getpid())
        _save(session, st)
    signal.signal(signal.SIGTERM, _stop); signal.signal(signal.SIGINT, _stop)
    res, why, answer = None, "", ""
    while True:
        res, why = _turn(st, session, tier, a.agent, text.strip())
        answer = (res or {}).get("text") or ""
        while True:   # a queued message is a turn like any other: the same budget check, asked outside the lock so a slow one never delays a stop
            with _lock(session): queued = "" if STOP["asked"] or not res else _peek_queue(session)
            no = _over_budget(st["engine"]) if queued else ""
            with _lock(session):
                if not queued or no: text = ""   # a refused text stays in the queue
                elif _peek_queue(session) != queued: continue   # more came in meanwhile: ask again with it
                else: text = _take_queue(session)
                if not text: _claim(st, 0)
                _save(session, st)
            break
        if no: print(no, file=sys.stderr); _events(session, type="user", text=queued); _refused(session, no)
        if not text: break
    t = st["totals"]
    if why: print(f"[agents] error: {why}", file=sys.stderr)
    tot = t["input"] + t["cache_read"] + t["cache_write"]
    print(answer)
    print("[agents] session=%s model=%s/%s cost_usd=%.4f cache_hit=%d%% input=%d cache_read=%d cache_write=%d output=%d outcome=%s" % (
        session, _bucket(st["engine"]), st["model"] or st["resolved"] or "default", t["cost_usd"], 100 * t["cache_read"] // tot if tot else 0, t["input"], t["cache_read"],
        t["cache_write"], t["output"], "failed" if why else "succeeded"), file=sys.stderr)
    return 1 if why else 0


def _stop(*_):
    STOP["asked"] = True
    if STOP["child"]:
        with contextlib.suppress(ProcessLookupError): STOP["child"].terminate()


def stop(session):
    """End the running turn (the command ends the engine's whole process group) and drop what was queued. Nothing to stop is fine."""
    st = _load(session)
    if not st: return
    with _lock(session):
        if _mine(st): _take_queue(session); os.kill(st["pid"], signal.SIGTERM)   # only a process proved to be this session's own turn is signalled
        elif not _busy(st) and st.get("pid"): _claim(st, 0); _save(session, st)   # a dead or foreign id left by a crash: cleared


def msg(session, text):
    """An idle session runs `text` as a turn in the background, resuming the engine's session; a running one queues it."""
    with _lock(session):
        st = _load(session)
        if not st: raise SystemExit(f"[agents] no native session {session}")
        if _busy(st) or os.environ.get("DELEGATE_MSG_QUEUE"): return _enqueue(session, text)   # set by the engine while a step runs: its turn may not have begun yet
    no = _over_budget(st["engine"])   # outside the lock: a slow check never delays a stop
    with _lock(session):
        st = _load(session)
        if _busy(st): return _enqueue(session, text)   # a turn started meanwhile
        if no:
            _events(session, type="user", text=text); _refused(session, no); print(no, file=sys.stderr); raise SystemExit(1)
        pf = os.path.join(_dir(session), "msg.md")
        with _open(pf) as f: f.write(text)
        cmd = [sys.executable, os.path.abspath(__file__), "run", "-E", st["engine"], "-m", st["model"], "-t", st["tier"], "-d", st["dir"], "-s", session, "-T", st["title"]]
        p = subprocess.Popen(cmd + (["-a", st["agent"]] if st["agent"] else []) + [pf], stdin=subprocess.DEVNULL, start_new_session=True,
                             stdout=_open(os.path.join(_dir(session), "background.log")), stderr=subprocess.STDOUT)
        _claim(st, p.pid); _save(session, st)   # marked running before the lock is let go, so a second message queues


def messages(session):
    """The session as opencode's messages API shows it ({"data": [...]} newest first), built from the events file."""
    out, last = [], None
    try: lines = open(os.path.join(_dir(session), "events.jsonl")).read().splitlines()
    except OSError: lines = []
    for line in lines:
        try: e = json.loads(line)
        except ValueError: continue
        kind = e.get("type")
        at = {"time": {"created": e["ts"] * 1000}} if isinstance(e.get("ts"), (int, float)) else {}   # as opencode: milliseconds
        if kind == "user": out.append({"type": "user", "content": [{"type": "text", "text": e.get("text", ""), **at}]}); last = None
        elif kind in ("error", "note"):
            out.append({"type": "assistant", "content": [{"type": "text", "text": ("Could not start: " + str(e.get("message") or e.get("error") or e.get("text") or "")) if kind == "error" else e.get("text", "")}]}); last = None
        elif kind in ("text", "tool_use", "tool_result", "result"):
            if last is None or (kind != "result" and out[-1]["type"] != "assistant"):
                last = {"type": "assistant", "content": []}; out.append(last)
            parts = last["content"]
            if kind == "text": parts.append({"type": "text", "text": e.get("text", ""), **at})
            elif kind == "tool_use": parts.append({"type": "tool", "id": e.get("id", ""), "name": e.get("tool", ""), "state": {"status": "running", "input": e.get("input") or {}, "content": []}, **at})
            elif kind == "tool_result":
                for p in parts:
                    if p.get("id") == e.get("id"): p["state"].update(status="completed", content=[{"type": "text", "text": e.get("output", "")}])
            elif not any(p["type"] == "text" for p in parts) and (e.get("text") or e.get("error")): parts.append({"type": "text", "text": e.get("text") or e["error"]})
    return {"data": list(reversed(out))}


def _states():
    for s in sorted(os.listdir(_root())) if os.path.isdir(_root()) else []:
        st = _load(s)
        if st: yield s, st


def running():
    """Sessions with a turn under way: [{"session", "title", "fresh"}], fresh being input + output + cache writes so far."""
    return [{"session": s, "title": st.get("title", ""), "engine": st.get("engine"), "fresh": sum(st["totals"][k] for k in ("input", "output", "cache_write"))}
            for s, st in _states() if _mine(st)]


def _turns(since_ms):
    try: rows = [json.loads(l) for l in open(os.path.join(_root(), "turns.jsonl")) if l.strip()]
    except (OSError, ValueError): return []
    return [r for r in rows if r["time"] >= since_ms]


def rows(since_ms):
    """One row per turn for budget.py: subscription use, in the shape of its opencode rows."""
    return [{"id": r["session"], "bucket": _bucket(r.get("engine")), "cost": r["cost_usd"], "fresh": r["input"] + r["output"] + r["cache_write"],
             "cacheRead": r["cache_read"], "created": r["time"]} for r in _turns(since_ms)]


def runs(since_ms):
    """One row per session for the Costs page, in the shape of report.load(): a Claude-login run, billed nothing."""
    by = {}
    for r in _turns(since_ms):
        x = by.setdefault(r["session"], {"id": r["session"], "title": r["title"], "provider": "codex" if r.get("engine") == "codex" else "claude-code", "model": r["model"], "agent": r.get("agent", ""),
                          "project": os.path.basename(r["dir"]) or "global", "cost": 0.0, "billed": 0, "in": 0, "out": 0, "cacheRead": 0, "cacheWrite": 0,
                          "created": r["time"], "engine": r.get("engine") or "claude-code"})
        x["cost"] += r["cost_usd"]; x["in"] += r["input"]; x["out"] += r["output"]; x["cacheRead"] += r["cache_read"]; x["cacheWrite"] += r["cache_write"]
        x.update(updated=r["time"], state="succeeded" if r["ok"] else "failed")
    return list(by.values())


def main(argv):
    ap = argparse.ArgumentParser(prog="native.py"); sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    for flag, dest in (("-E", "engine"), ("-m", "model"), ("-t", "tier"), ("-d", "dir"), ("-s", "session"), ("-T", "title"), ("-a", "agent")):
        r.add_argument(flag, dest=dest, default="")
    r.add_argument("prompt")
    for name, nargs in (("stop", 1), ("msg", 2), ("messages", 1)): sub.add_parser(name).add_argument("args", nargs=nargs)
    a = ap.parse_args(argv)
    if a.cmd == "run": return run(a)
    if a.cmd == "stop": stop(*a.args)
    elif a.cmd == "msg": msg(*a.args)
    else: print(json.dumps(messages(*a.args)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
