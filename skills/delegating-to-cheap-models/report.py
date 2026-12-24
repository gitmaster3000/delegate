#!/usr/bin/env python3
"""Local dashboard for delegated agent runs: recent runs, costs, analysis. Reads opencode's database read-only.
Usage: report.py [--port N]   serves http://HOST:PORT (both from config.json ui.host / ui.port) (page: report.html, data: /data.json, live on every request)."""
import argparse, hmac, json, os, re, secrets, sqlite3, threading, time, webbrowser
from urllib.parse import parse_qs
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
import sys; sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "mcp"))
import accounts, browser, budget, capabilities, cards, chats, engine, engines, native, questions, recommend, vault
from bridge_install import EXTENSION_ID
DB = os.path.expanduser("~/.local/share/opencode/opencode.db")
# Sessions made by opencode's own test harness, not delegated agents.
SKIP_PROVIDERS = {"rec"}
# JSON routes answered by api() below, so a test can call them without a server.
API_GET = ("/accounts", "/wf/caps", "/wf/secrets", "/wf/health", "/wf/proposals", "/wf/recommend", "/bridge/session", "/bridge/bar",
           "/wf/cards", "/wf/chat", "/wf/agents", "/wf/agent", "/wf/def", "/wf/triggers", "/wf/questions")
API_POST = ("/wf/caps", "/wf/prefs", "/wf/stepmodel", "/wf/logins/clear", "/wf/selftest", "/wf/key", "/wf/task", "/wf/task/continue", "/wf/title", "/wf/task/save-as-workflow",
            "/wf/proposal/save", "/wf/proposal/reject", "/wf/recommend", "/accounts/rename", "/accounts/add", "/bridge/open",
            "/wf/secrets/set", "/wf/secrets/delete", "/wf/connectors/save", "/wf/connectors/delete",
            "/wf/def/save", "/wf/def/reset", "/wf/def/group", "/wf/def/rename", "/wf/group", "/wf/restart", "/wf/accept", "/wf/pause", "/wf/answer", "/wf/trigger/set",
            "/wf/agents/save", "/wf/agents/delete", "/wf/agents/reset", "/wf/agents/skill/save", "/wf/agents/skill/delete", "/wf/agents/memory")


def load(days):
    since = 0 if not days else int((time.time() - days * 86400) * 1000)
    # no file yet: opencode has not run on this computer, so nothing is spent (not an error)
    rows = [] if not os.path.exists(DB) else sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=5).execute(
        """select s.id, s.title, s.model, s.agent, s.directory, s.cost, s.tokens_input, s.tokens_output,
                  s.tokens_cache_read, s.tokens_cache_write, s.time_created, s.time_updated, s.idle_outcome, p.worktree
           from session_v2 s left join project p on p.id = s.project_id
           where s.time_created >= ? and s.parent_id is null order by s.time_created desc""", (since,)).fetchall()
    runs = []
    for (sid, title, model, agent, directory, cost, ti, to, cr, cw, tc, tu, outcome, worktree) in rows:
        m = json.loads(model) if model else {}
        if not m or m.get("providerID") in SKIP_PROVIDERS:  # no model = a session that never ran an agent
            continue
        prov, mid = m.get("providerID", "?"), m.get("id", "?")
        runs.append({
            "id": sid, "title": title or "", "provider": prov, "model": mid, "agent": agent or "",
            "project": os.path.basename(worktree or directory or "") or "global",
            # cost is the list price; a run on the Claude login spends plan quota, so none of it is money billed
            "cost": cost, "billed": 0 if prov.startswith("claude-code") else cost,
            "in": ti, "out": to, "cacheRead": cr, "cacheWrite": cw,
            "created": tc, "updated": tu, "state": outcome or "running", "engine": engines.DEFAULT,   # opencode's own rows, Claude through its shim too
        })
    runs = sorted(runs + native.runs(since), key=lambda r: -r["created"])
    for r in runs: r["engine_name"] = engines.short(r["engine"])   # Claude turns through the engine command (docs/adr/0012): subscription use, billed 0
    return {"generated": int(time.time() * 1000), "days": days, "runs": runs}


def budget_state():
    return {"limits": budget.limits(), "usage": {**budget.usage(), "accounts": accounts.cards()}, "events": budget.events(), "engines": engines.offered()}


def watch_accounts():
    """Every 60 s: which account is in each Claude config folder, and its plan usage. Its own thread, so a slow `claude`
    never holds up budget enforcement."""
    while True:
        try:
            accounts.poll()
        except Exception as e:
            engine.app_log().error(f"account poll failed: {e}")
        time.sleep(60)


def watch():
    threading.Thread(target=watch_accounts, daemon=True).start()
    while True:
        try:
            budget.enforce()
        except Exception:
            pass
        time.sleep(10)


def tick_triggers(stop=None, every=30):
    """Start the runs the triggers have due and the ones whose process died, every `every` seconds until `stop` (a threading.Event) is set."""
    stop = stop or threading.Event()
    while not stop.is_set():
        try:
            engine.fire_due()
        except Exception as e:
            engine.app_log().error(f"trigger tick failed: {e}")
        try: engine.recover_crashed()
        except Exception as e: engine.app_log().error(f"restarting crashed runs failed: {e}")
        stop.wait(every)


def can_use_labels(caps, profile=None):
    """Plain-word chips for what a run or step may use. `caps` is a run's {enabled, profile} or a step's [names].
    "Nothing extra" when all are off; the browser chip names the profile."""
    enabled = list((caps.get("enabled") if isinstance(caps, dict) else caps) or [])
    if isinstance(caps, dict): profile = caps.get("profile") or profile
    if not enabled: return ["Nothing extra"]
    out = []
    for name in enabled:
        if name == "browser_use":
            out.append("Browser: on (Delegate profile)" if (profile or "delegate") == "delegate"
                       else f"Browser: on (your Chrome profile {profile})")
        else:
            out.append(f"{name}: on")
    return out


def _prefs():
    """The saved preference form and its per-job overrides, both from capabilities.json."""
    p = capabilities.load().get("preferences") or {}
    return p, (p.get("overrides") or {})


def _result(r, key):
    """A start/continue result as (status, dict): a success is 200, a refusal is 400 with its first plain reason."""
    if r.get(key): return 200, r
    errors = r.get("errors") or ["the request could not be completed"]
    return 400, {"error": errors[0], "errors": errors}


def _session(query):
    """The running agent's session for the extension: status, what it can use and its latest messages."""
    run_id = (query or {}).get("run_id")
    st = engine.run_state(run_id)
    tr = engine.transcript(run_id)
    def walk(items):
        for e in items:
            yield e
            yield from walk(e.get("steps") or [])
    step = next((e for e in walk(st.get("steps") or []) if e.get("model")), None)
    caps = st.get("capabilities")
    return {"run_id": st.get("run_id") or run_id, "status": st.get("status"), "title": st.get("name") or st.get("task") or "",
            "model": (step or {}).get("model") or "", "can_use": can_use_labels(caps, (caps or {}).get("profile") if isinstance(caps, dict) else None),
            "opencode_url": None,
            "messages": [{"role": m.get("role"), "text": m.get("text", ""), "at": None,
                          "tools": [{"name": n, "summary": ""} for n in m.get("tools") or []]} for m in tr.get("messages") or []]}


def _save_connector(connector):
    """Add or replace one connector (matched by name) and return the stored list. Raises CapsError on a bad shape."""
    if not isinstance(connector, dict): raise capabilities.CapsError("connector must be a mapping")
    c = capabilities.load()
    conns = [dict(x) for x in (c.get("connectors") or []) if isinstance(x, dict)]
    for i, x in enumerate(conns):
        if x.get("name") == connector.get("name"):
            if "env" not in connector and x.get("env"): connector = {**connector, "env": x["env"]}   # the form has no env field: keep it
            conns[i] = connector
            break
    else:
        conns.append(connector)
    c["connectors"] = conns
    capabilities.save(c)
    return capabilities.load().get("connectors") or []


def _delete_connector(name):
    """Remove one connector by name (and its base entry) and return the stored list."""
    c = capabilities.load()
    c["connectors"] = [dict(x) for x in (c.get("connectors") or []) if isinstance(x, dict) and x.get("name") != name]
    if isinstance(c.get("base"), dict) and name in c["base"]:
        del c["base"][name]
    capabilities.save(c)
    return capabilities.load().get("connectors") or []


def _agents():
    """The Agents page's list: one row per agent, the files the loader left out and why, and the tools that are set up."""
    rows = [{"name": a["name"], "description": a["description"], "model": a["model"], "engine": a.get("engine") or engines.DEFAULT, "tier": a["tier"], "tools": a.get("tools") or [],
             "memory": a.get("memory", "none"), "skills": len(a.get("skills") or []), "source": a["source"],
             "overrides_shipped": a["source"] == "yours" and bool(engine._shipped_path(a["name"]))}
            for a in sorted(engine.load_agents().values(), key=lambda a: a["name"])]
    return {"agents": rows, "problems": engine.agent_problems(), "tools": capabilities.servers(capabilities.load())}


def _agent(name):
    """One agent in full for the Agents page: its fields, skills with their text, and every memory it keeps."""
    engine._check_name(name)
    a = engine.load_agents().get(name)
    if not a: raise ValueError(f"unknown agent '{name}'")
    shipped = bool(engine._shipped_path(name))
    return {"name": name, "description": a["description"], "model": a["model"], "engine": a.get("engine") or engines.DEFAULT, "tier": a["tier"], "tools": a.get("tools") or [],
            "memory": a.get("memory", "none"), "instructions": a["instructions"], "source": a["source"], "has_shipped": shipped,
            "overrides_shipped": a["source"] == "yours" and shipped,
            "skills": [{"name": os.path.basename(os.path.dirname(s["path"])), "description": s["description"], "text": s["text"]} for s in a.get("skills") or []],
            "memory_text": engine.agent_memories(name)}


def _start(b):
    """Start a workflow from the Runs page; the engine and model picked there are this run's default for its agent steps."""
    return engine.start_run(b.get("workflow"), b.get("vars"), b.get("dir"), b.get("capabilities"), engine=b.get("engine") or None, model=b.get("model") or None, group=b.get("group") or None, callback=b.get("callback") or None)


def _models():
    """The pickers' lists: every model, the engines with the models each can run, and the Settings defaults."""
    models = engine.model_catalog()
    return {"models": models, "default": engine.default_task_model(), "engines": engines.catalog(models, codex=native.codex_models()),
            "default_engine": engines.offered_or_default(engine.default_task_engine())}


def _stepmodel(data):
    """A workflow step's model and engine picks from the dashboard. A wrong pair (counting what is already stored for the step)
    is refused in one plain line, never saved."""
    wf, step = data.get("workflow"), data.get("step")
    stored_m, stored_e = capabilities.step_models(wf or "").get(step, ""), capabilities.step_engines(wf or "").get(step, "")
    model, eng = (data.get("model") or "") if "model" in data else stored_m, data.get("engine")   # a missing field is left as it is
    why = engines.refusal(stored_e if eng is None else eng, model)
    if not why:   # the workflow file's own models count too: the pick must leave every step runnable
        try: doc = engine.parse(engine.load_named(wf))
        except (engine.WorkflowError, TypeError, ValueError): doc = None
        if isinstance(doc, dict):
            picks, epicks = dict(capabilities.step_models(wf)), dict(capabilities.step_engines(wf))
            for d, k, v in ((picks, step, model), (epicks, step, stored_e if eng is None else eng)):
                if v: d[k] = v
                else: d.pop(k, None)
            why = engine.check_step_picks(doc, picks, epicks)
    if why: return 400, {"error": why}
    return 200, {"step_models": capabilities.set_step_model(wf, step, model, eng), "step_engines": capabilities.step_engines(wf)}


def _agent_post(path, data):
    """The Agents page's changes, each through one engine helper; answers with the agent as it is now (or the list)."""
    name = data.get("agent") if "/skill/" in path or path.endswith("/memory") else data.get("name")
    if path == "/wf/agents/save":
        fields = {k: data.get(k) for k in ("description", "model", "engine", "tier", "tools", "memory", "instructions")}
        engine.save_agent(name, fields, new=bool(data.get("new")))
    elif path == "/wf/agents/delete":
        if engine._shipped_path(name or ""): raise ValueError(f"'{name}' is a shipped agent and cannot be deleted; use reset to go back to the shipped one")
        engine.delete_agent(name)
        return _agents()
    elif path == "/wf/agents/reset":
        if not engine._shipped_path(name or ""): raise ValueError(f"'{name}' has no shipped agent to go back to")
        engine.delete_agent(name)
    elif path == "/wf/agents/skill/save": engine.save_skill(name, data.get("skill"), data.get("description"), data.get("text"))
    elif path == "/wf/agents/skill/delete": engine.delete_skill(name, data.get("skill"))
    elif path == "/wf/agents/memory": engine.write_memory(name, data.get("scope"), data.get("text"), data.get("slug"))
    return _agent(name)


_CACHE, _CACHE_LOCK = {}, threading.Lock()


def _cached(path, query, build):
    """What the pane's read routes answer, kept for one second, keyed by path and query: ten open panes cost one read.
    `fresh=1` in the query skips what is kept (the poll after an action asks for a fresh answer)."""
    key = (path, tuple(sorted((k, v) for k, v in (query or {}).items() if k != "fresh")))
    if (query or {}).get("fresh") != "1":
        with _CACHE_LOCK:
            hit = _CACHE.get(key)
            if hit and time.time() - hit[0] < 1: return hit[1]
    val = build()
    with _CACHE_LOCK:
        _CACHE[key] = (time.time(), val)
    return val


def api(method, path, query, body):
    """One JSON endpoint behind the HTTP handler: (status, dict), so tests call it without a server. Bad input is a 400
    with a plain sentence in "error". The OpenRouter key is never returned."""
    try:
        data = json.loads(body or b"{}") if body else {}
        if not isinstance(data, dict): raise ValueError("the request body must be a JSON object")
    except (TypeError, ValueError):
        return 400, {"error": "the request body is not valid JSON"}
    try:
        if method == "GET":
            if path == "/accounts":
                return 200, {"accounts": accounts.cards(), "quota": bool(engines.command())}
            if path == "/wf/caps":
                c = capabilities.load()
                return 200, {**c, "servers": capabilities.servers(c), "profiles": browser.list_chrome_profiles()}
            if path == "/wf/secrets": return 200, {"secrets": vault.list_secrets()}
            if path == "/wf/health": return 200, {"rows": engine.health()}
            if path == "/wf/proposals": return 200, {"proposals": engine.scan_proposals()}
            if path == "/wf/recommend":
                prefs, overrides = _prefs()
                return 200, recommend.recommend(prefs, overrides)
            if path == "/wf/questions": return 200, _cached(path, query, lambda: {"questions": questions.everywhere()})
            if path == "/wf/triggers": return 200, {"triggers": engine.list_triggers()}
            if path == "/wf/def":
                name = (query or {}).get("name") or ""
                f = engine.named_path(name); doc = {}
                if not f: raise KeyError("no workflow named " + name)
                text = open(f).read()
                try: doc = engine.read_yaml(text) or {}
                except Exception: pass
                # ADR 0010 decision 7: the page of a workflow also gets its properties, proven/broken/cannot be
                # shown; a workflow whose own `properties:` does not validate carries none rather than breaking.
                try: properties = engine.verify_workflow(doc, None)
                except engine.WorkflowError: properties = []
                return 200, {"name": name, "file": f, "yaml": text, "doc": doc, "source": "builtin" if f.startswith(engine.BUILTIN_WORKFLOWS) else "user",
                             "has_builtin": os.path.isfile(os.path.join(engine.BUILTIN_WORKFLOWS, name + ".yaml")),
                             "step_models": capabilities.step_models(name), "step_engines": capabilities.step_engines(name), "properties": properties}
            if path == "/wf/cards": return 200, _cached(path, query, cards.cards)
            if path == "/wf/chat":
                rid, step = (query or {}).get("id") or "", (query or {}).get("step") or ""
                if not re.fullmatch(r"[0-9A-Za-z_-]+", rid): return 400, {"error": "the run id is not valid"}
                if step and not re.fullmatch(r"[0-9A-Za-z_-]+", step): return 400, {"error": "the step is not valid"}
                if (query or {}).get("full") == "1":   # the whole chat with its tool calls, for the run's page
                    return 200, _cached(path, query, lambda: engine.conversation(rid, step or None))
                return 200, _cached(path, query, lambda: cards.chat(rid, step or None))
            if path == "/wf/agents": return 200, _agents()
            if path == "/wf/agent": return 200, _agent((query or {}).get("name") or "")
            if path == "/bridge/session": return 200, _session(query)
            if path == "/bridge/bar": return 200, engine.run_bar((query or {}).get("run_id"))
            return 404, {"error": "not found"}
        if method == "POST":
            if path == "/wf/caps":
                capabilities.save(data)
                c = capabilities.load()
                return 200, {**c, "servers": capabilities.servers(c), "profiles": browser.list_chrome_profiles()}
            if path == "/wf/prefs": return 200, capabilities.set_preferences(data)
            if path == "/wf/stepmodel":
                return _stepmodel(data)
            if path == "/wf/secrets/set":
                vault.set_secret(data.get("name"), data.get("value"), data.get("description") or "")
                return 200, {"secrets": vault.list_secrets()}
            if path == "/wf/secrets/delete":
                vault.delete_secret(data.get("name"))
                return 200, {"secrets": vault.list_secrets()}
            if path == "/wf/connectors/save": return 200, {"connectors": _save_connector(data.get("connector"))}
            if path == "/wf/connectors/delete": return 200, {"connectors": _delete_connector(data.get("name"))}
            if path.startswith("/wf/agents/"): return 200, _agent_post(path, data)
            if path == "/wf/logins/clear": return 200, {"cleared": browser.clear_logins(data.get("id"))}
            if path == "/wf/selftest": return 200, engine.self_test()
            if path == "/wf/key":
                r = engine.set_openrouter_key(data.get("key", ""))
                return (200 if r.get("ok") else 400), {"ok": bool(r.get("ok")), "masked": r.get("masked", "")}
            if path == "/wf/task":
                return _result(engine.start_task(data.get("task"), data.get("model") or None, data.get("tier") or "ro",
                                                 data.get("capabilities"), data.get("dir"), engine=data.get("engine") or None, **({"group": data["group"]} if data.get("group") else {})), "started")
            if path == "/wf/task/continue": return _result(engine.continue_task(data.get("run_id"), data.get("text"), data.get("model") or None, engine=data.get("engine") or None), "continued")
            if path == "/wf/title":
                r = engine.set_title(data.get("id"), data.get("title"))
                return (400 if r.get("errors") else 200), r
            if path == "/wf/group":
                r = engine.set_group(data.get("id"), data.get("group"))
                return (400 if r.get("errors") else 200), r
            if path == "/wf/task/save-as-workflow": return 200, {"path": engine.task_to_proposal(data.get("run_id"), data.get("name"))}
            if path == "/wf/proposal/save": return 200, {"path": engine.save_proposal(data.get("name"))}
            if path == "/wf/proposal/reject":
                engine.reject_proposal(data.get("name"))
                return 200, {"ok": True}
            if path == "/wf/def/save":
                doc = data.get("doc")
                if not isinstance(doc, dict): return 400, {"error": "the workflow must be a mapping"}
                return 200, {"saved": True, "file": engine.save_named(data.get("name"), doc)}
            if path == "/wf/def/reset": return 200, {"reset": engine.reset_named(data.get("name"))}
            if path == "/wf/def/group":
                r = engine.set_workflow_group(data.get("name"), data.get("group"))
                return (400, {"error": r["errors"][0]}) if r.get("errors") else (200, r)
            if path == "/wf/def/rename":
                r = engine.rename_workflow(data.get("name"), data.get("to"))
                return (400, {"error": r["errors"][0]}) if r.get("errors") else (200, r)
            if path == "/wf/restart":
                r = engine.restart_run(data.get("id"), data.get("step"), model=data.get("model") or None, note=data.get("note") or None,
                                       agent=data.get("agent") or None, engine=data.get("engine") or None)
                return (200 if r.get("ok") else 400), r
            if path == "/wf/accept":
                r = engine.accept_loop(data.get("id"), data.get("loop") or None)
                return (200 if r.get("ok") else 400), r
            if path == "/wf/pause":
                r = engine.pause_run(data.get("id"))
                return (200 if r.get("ok") else 400), r
            if path == "/wf/answer":
                r = engine.answer_run(data.get("id"), data.get("signal"), data.get("note"), data.get("by"))
                return (200 if r.get("answered") else 400), r
            if path == "/wf/trigger/set":
                r = engine.set_trigger(data.get("workflow"), data.get("index"), bool(data.get("on")))
                return (200 if r.get("ok") else 400), r
            if path == "/bridge/open":   # a link on a run window's bar: open it in the user's own browser, not the agent's
                url = engine.run_bar(data.get("run_id"))[{"run": "run_url", "chat": "chat_url"}[data.get("view")]]
                webbrowser.open(url)
                return 200, {"opened": url}
            if path == "/accounts/rename":
                accounts.rename(data.get("id"), data.get("name"))
                return 200, {"ok": True}
            if path == "/accounts/add":
                return 200, accounts.add_folder(data.get("name") or "")
            if path == "/wf/recommend":
                prefs = data.get("prefs") if isinstance(data.get("prefs"), dict) else {}
                overrides = data.get("overrides") if isinstance(data.get("overrides"), dict) else {}
                c = capabilities.load()
                p = c.get("preferences") if isinstance(c.get("preferences"), dict) else {}
                p.update(prefs); p["overrides"] = overrides; c["preferences"] = p
                capabilities.save(c)
                return 200, recommend.recommend(prefs, overrides)
            return 404, {"error": "not found"}
    except capabilities.CapsError as e:
        return 400, {"error": str(e)}
    except vault.SecretsError as e:
        return 400, {"error": str(e)}
    except browser.BrowserError as e:
        return 400, {"error": str(e)}
    except engine.WorkflowError as e:
        return 400, {"error": "; ".join(e.errors)}
    except (ValueError, KeyError) as e:
        return 400, {"error": str(e)}
    except Exception as e:
        return 500, {"error": str(e)}
    return 404, {"error": "not found"}


_TOKEN_LOCK = threading.Lock()


def _token():
    """This install's own token, made once in <state>/dashboard.token (readable by the user only). The page gets it when it is
    served and sends it back with every change; a script on this computer reads the file."""
    path = os.path.join(engine.STATE, "dashboard.token")
    with _TOKEN_LOCK:
        try: t = open(path).read().strip()
        except OSError: t = ""
        if not t:
            t = secrets.token_hex(32)
            os.makedirs(engine.STATE, exist_ok=True)
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f: f.write(t + "\n")
    return t


def _host_ok(host):
    """Whether the request was made to this computer by its own name. A website can point a name of its own at 127.0.0.1; its
    requests then arrive here and look same-origin, but they still carry that name."""
    return re.sub(r":\d+$", "", host or "").lower() in (*engine.LOCAL_HOSTS, "[::1]")


def _post_refusal(headers):
    """Why this POST may not go on, or "". A POST changes settings and secrets and starts agents, so it must come from the Delegate
    extension (Chrome vouches for its id), or carry this install's token and, from a browser, come from the dashboard's own page."""
    origin, host = headers.get("Origin"), headers.get("Host")
    if origin == f"chrome-extension://{EXTENSION_ID}": return ""
    if origin and origin != f"http://{host}": return "requests from other websites are not allowed"
    if not hmac.compare_digest((headers.get("X-Delegate-Token") or "").encode(), _token().encode()):
        return "This page is out of date. Reload it and try again."
    return ""


IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}
IMAGE_MAX = 20 * 1024 * 1024


def image_response(query):
    """GET /wf/image?run=<id>&path=<file>: a picture a person step shows. Returns (status, content type, bytes). Only a picture file
    inside the run's start folder or the run's own folder is served; anything else is a plain 404 that says nothing about why."""
    no = (404, "text/plain", b"not found")
    q = parse_qs(query)
    run, path = (q.get("run") or [""])[0], (q.get("path") or [""])[0]
    ctype = IMAGE_TYPES.get(os.path.splitext(path)[1].lower())
    if not re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{4}", run) or not path or "\0" in path or not ctype: return no
    try:
        engine.run_state(run)
        try: start = json.load(open(os.path.join(engine.RUNS, run, "request.json"))).get("dir")
        except (OSError, ValueError, AttributeError): start = None
        start = start if isinstance(start, str) and start else None
        if not start and not os.path.isabs(path): return no
        full = os.path.realpath(os.path.join(start or "/", path))
        roots = [os.path.realpath(r) for r in (start, os.path.join(engine.RUNS, run)) if r]
        if not any(full == r or full.startswith(r.rstrip(os.sep) + os.sep) for r in roots): return no
        if not os.path.isfile(full) or os.path.getsize(full) > IMAGE_MAX: return no
        with open(full, "rb") as f: return 200, ctype, f.read()
    except (OSError, ValueError): return no


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def parse_request(self):   # before any route, GET and POST alike
        if not super().parse_request(): return False
        if _host_ok(self.headers.get("Host")): return True
        self.refuse("The dashboard only answers on localhost.")
        return False

    def refuse(self, why):
        n = self.headers.get("Content-Length") or "0"   # take the body first: closing on unread data resets the connection, and the answer is lost
        if n.isdigit(): self.rfile.read(min(int(n), 1 << 20))
        self.close_connection = True
        self.send(403, "application/json", json.dumps({"error": why, "errors": [why]}).encode())

    def send(self, code, ctype, body):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")   # no other page may show the dashboard in a frame and collect clicks on it
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        why = _post_refusal(self.headers)
        if why: return self.refuse(why)
        path, _, query = self.path.partition("?")
        if path in API_POST:
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            q = dict(kv.split("=", 1) for kv in query.split("&") if "=" in kv)
            status, obj = api("POST", path, q, raw)
            return self.send(status, "application/json", json.dumps(obj).encode())
        if self.path.startswith("/wf/"):
            try:
                b = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                verb = self.path[4:]
                start = lambda: _start(b)
                r = {"start": start, "run": start, "stop": lambda: engine.stop_run(b.get("id")),
                     "resume": lambda: engine.resume_run(b.get("id")), "msg": lambda: engine.message_run(b.get("id"), b.get("text"), b.get("step"), b.get("model") or None, b.get("engine") or None)}[verb]()
                self.send(200, "application/json", json.dumps(r).encode())
            except (KeyError, ValueError) as e:
                self.send(400, "application/json", json.dumps({"errors": [str(e)]}).encode())
        elif self.path == "/budget":
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            try:
                budget.save(body)
                budget.enforce()
                self.send(200, "application/json", json.dumps(budget_state()).encode())
            except (ValueError, TypeError) as e:
                self.send(400, "application/json", json.dumps({"error": str(e)}).encode())
        else:
            self.send(404, "text/plain", b"not found")

    def do_GET(self):
        path, _, query = self.path.partition("?")
        if path in API_GET:
            q = dict(kv.split("=", 1) for kv in query.split("&") if "=" in kv)
            status, obj = api("GET", path, q, None)
            return self.send(status, "application/json", json.dumps(obj).encode())
        if path == "/wf/image":
            return self.send(*image_response(query))
        if path == "/budget":
            self.send(200, "application/json", json.dumps(budget_state()).encode())
        elif path.startswith("/wf/"):
            q = dict(kv.split("=", 1) for kv in query.split("&") if "=" in kv)
            try:
                if path == "/wf/list": r = engine.list_named()
                elif path == "/wf/runs": r = engine.list_runs(max(1, min(int(q.get("limit", 30)), 1000)))
                elif path == "/wf/models": r = _models()
                elif path == "/wf/run":
                    try: req = json.load(open(os.path.join(engine.run_dir(q["id"]), "request.json")))
                    except (OSError, ValueError): req = {}
                    try: doc = engine.read_yaml(req.get("yaml") or "") or {}
                    except Exception: doc = {}
                    if not isinstance(doc, dict): doc = {}
                    r = {"state": engine.run_state(q["id"]), "workflow": {"file": req.get("file"), "yaml": req.get("yaml", ""), "vars": req.get("vars") or {}, "title": req.get("title") or "", "doc": doc},
                         "prompts": engine.step_prompts(q["id"]), "questions": questions.open_questions(q["id"]),
                         **engine.read_events(q["id"], int(q.get("since", 0)), q.get("level", "info"), 200)}
                else: return self.send(404, "text/plain", b"not found")
                self.send(200, "application/json", json.dumps(r).encode())
            except (KeyError, ValueError) as e:
                self.send(400, "application/json", json.dumps({"errors": [str(e)]}).encode())
        elif path == "/config":
            try: self.send(200, "application/json", json.dumps(engine.settings()).encode())
            except Exception as e: self.send(500, "application/json", json.dumps({"error": str(e)}).encode())
        elif path == "/chatusage":
            try:
                self.send(200, "application/json", json.dumps(chats.chat_usage(budget.plan_usage())).encode())
            except Exception as e:
                self.send(500, "application/json", json.dumps({"error": str(e)}).encode())
        elif path == "/data.json":
            days = 0
            for kv in query.split("&"):
                if kv.startswith("days="): days = int(kv[5:] or 0)
            try:
                self.send(200, "application/json", json.dumps(load(days)).encode())
            except Exception as e:
                self.send(500, "application/json", json.dumps({"error": str(e)}).encode())
        elif path in ("/", "/index.html"):
            page = open(os.path.join(HERE, "report.html"), "rb").read()
            self.send(200, "text/html; charset=utf-8", page.replace(b"{{delegate-token}}", _token().encode(), 1))
        elif path in ("/wfgraph.js", "/wfmap.js", "/wfmap.css"):   # the map's own files, from this folder (never a path from the request)
            try: body = open(os.path.join(HERE, path[1:]), "rb").read()
            except OSError: return self.send(404, "text/plain", b"not found")
            self.send(200, "text/javascript; charset=utf-8" if path.endswith(".js") else "text/css; charset=utf-8", body)
        else:
            self.send(404, "text/plain", b"not found")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=engine.config()["port"])
    a = ap.parse_args()
    threading.Thread(target=watch, daemon=True).start()
    if os.environ.get("DELEGATE_NO_TRIGGERS") != "1": threading.Thread(target=tick_triggers, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1" if engine.config()["host"] == "localhost" else engine.config()["host"], a.port), Handler).serve_forever()
