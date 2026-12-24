#!/usr/bin/env python3
"""Workflow engine: runs a YAML workflow of agent / shell / diff / loop steps through agents.sh and records everything.

A run lives in $DELEGATE_STATE/runs/<run_id>/ (default ~/.local/state/delegate):
  request.json   workflow yaml + vars + dir, as submitted
  state.json     live status of the run and of every step (rewritten atomically after each change)
  events.jsonl   one JSON object per event: seq, ts, level, event, step, msg, plus fields (the log a model reads)
  steps/         full output of every step execution
  diff.patch     changes made since the run started (written by `diff` steps)
Application diagnostics (debug/info/error with tracebacks, all runs, all tools) go to $DELEGATE_STATE/delegate.log.

CLI: engine.py run <run_id> | resume <run_id> | validate <file.yaml> | verify <file.yaml> [project_dir] | doctor | triggers | fire | watch
     | ui-url [view [run_id]] | ensure-ui | account-add <name> | ui-port | ui-host | swarm | swarm-login <name> <count> <url>"""
import contextlib, copy, fcntl, hashlib, json, logging, logging.handlers, os, re, signal, subprocess, sys, tempfile, threading, time, traceback
from datetime import datetime
from typing import Any, Mapping
import yaml
import engines
import verify

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
STATE = os.environ.get("DELEGATE_STATE") or os.path.expanduser("~/.local/state/delegate")
WORKTREES = os.environ.get("DELEGATE_WORKTREES") or os.path.expanduser("~/tmp/delegate-worktrees")
RUNS = os.path.join(STATE, "runs")
USER_WORKFLOWS = os.path.join(STATE, "workflows")
BUILTIN_WORKFLOWS = os.path.join(PLUGIN, "workflows")
AGENTS_SH = os.environ.get("AGENTS_SH") or os.path.join(PLUGIN, "skills", "delegating-to-cheap-models", "agents.sh")
MAX_ITER = 3
MAX_DEPTH = 3   # a workflow step may nest at most this many levels below the run the user started
TIERS = {"ro", "sh", "rw"}
# Agent files: ("yours" | "shipped", folder), first dir wins on a shared name. "ro", "sh", "rw" and "build" are tier /
# agent.sh names already, so they are not allowed as agent names. Tests patch this tuple to point at small fixture folders.
AGENT_DIRS = (("yours", os.path.join(STATE, "agents")), ("shipped", os.path.join(PLUGIN, "delegate-agents")))   # not `agents/`: Claude Code reads that folder as its own subagents
AGENT_NAME_RE = re.compile(r"[a-z][a-z0-9-]*")
AGENT_RESERVED_NAMES = {"ro", "sh", "rw", "build"}
AGENT_MEMORY_DIR = os.path.join(STATE, "agent-memory")   # <agent>/MEMORY.md (agent-wide), <agent>/projects/<slug>.md (one project)
MEMORY_KINDS = {"none", "agent", "project", "both"}
SKILLS_CHAR_LIMIT = 12000   # total skill text over this: the rest are listed with their path instead of their full text
MEMORY_CHAR_LIMIT = 4000    # each memory text in the prompt is cut to its last this many characters
DEFAULT_TIMEOUT = 1800
RETRY_WAITS = (15, 60, 180)   # seconds before each new try of a turn that failed for a technical reason
# what agents.sh says when the turn, not the work, went wrong: the next try usually succeeds. A spent budget, a wrong key or an interrupted
# turn (a person or the run's cap ended it) is not here.
TECHNICAL = re.compile(r"config not applied yet|Model unavailable|JSONDecodeError|Invalid JSON input|overloaded|rate.?limit"
                       r"|(?:status|error|http)\D{0,12}(?:429|5\d\d)\b|ECONN|ETIMEDOUT|socket hang up|fetch failed|connection (?:error|reset|refused|closed)", re.I)
TRY_AGAIN = ("The last turn broke off for a technical reason, not because of your work. If you had already begun, go on where you stopped and do not "
             "repeat what is done. If this is the first you see of it, this is the task:\n\n")
AUTO_RESUMES = 2   # times a run whose process died is started again without anybody asking
CHILD_POLL = 1.0   # seconds between looks at a workflow step's child run (tests set it to 0.05)
# The Claude subscription aliases: a run of one of these spends quota, not money, so its list price only estimates quota.
SUB_MODELS = ("haiku", "sonnet", "opus", "fable")
CAPS_NOT_APPLIED = "capabilities config not applied yet: it applies when the running agents finish. Try again in a moment."
TEMPLATE = re.compile(r"\{\{\s*([^}]+?)\s*\}\}")
LEVELS = {"debug": 10, "info": 20, "warn": 30, "error": 40}
# A terminal's escape sequences ("\x1b[91m") and other control characters, newline and tab kept: agents colour their stderr,
# and a pane refuses to draw text that holds one.
CONTROL = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b[@-_]|[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def plain(text):
    """Text with no escape sequences or control characters, as everything shown to a person must be."""
    return CONTROL.sub("", text)


def app_log():
    """Rotating application log: DEBUG and up by default, DELEGATE_LOG_LEVEL changes it. Never writes to stdout (MCP uses it)."""
    lg = logging.getLogger("delegate")
    if not any(isinstance(h, logging.handlers.RotatingFileHandler) for h in lg.handlers):
        os.makedirs(STATE, exist_ok=True)
        h = logging.handlers.RotatingFileHandler(os.path.join(STATE, "delegate.log"), maxBytes=5_000_000, backupCount=3)
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)-5s pid=%(process)d %(message)s"))
        lg.addHandler(h)
        lg.setLevel(os.environ.get("DELEGATE_LOG_LEVEL", "DEBUG").upper())
        lg.propagate = False
    return lg


def subscription_model(model, engine=None):
    """Whether a resolved model runs on the Claude subscription (an opencode provider whose id starts with `claude-code`, or the
    Claude Code engine, which only runs Claude): its list price only estimates quota, it is not money spent. The `*-api`
    aliases are OpenRouter and stay dollars."""
    m = str(model or "").strip().lower()
    if engines.ENGINES.get(engines.name_of(engine), {}).get("provider"): return True   # Claude Code and Codex: the person's own sign-in
    if m.endswith("-api"): return False
    return m in SUB_MODELS or m.startswith("claude-")


def quota_share(list_price):
    """A subscription step's list price as a percentage of the plan's current session, or None when it cannot be told.
    The plan's own percentage covers everything the account did, so the step's part of it is its list price over the
    list price of every Claude request on this machine in that session (chats.py reads Claude's transcripts)."""
    try:
        skill = os.path.join(PLUGIN, "skills", "delegating-to-cheap-models")
        if skill not in sys.path: sys.path.insert(0, skill)
        import budget, chats
        d = chats.chat_usage(budget.plan_usage())
        pct = ((d.get("plan") or {}).get("session") or {}).get("pct")
        total = sum(r["s"][2] for r in d.get("rows") or [])
        if pct is None or total <= 0: return None
        return round(min(list_price / total, 1.0) * pct, 2)
    except Exception:
        return None


LOCAL_HOSTS = ("localhost", "127.0.0.1")   # the dashboard has no login, so it only ever listens on this computer


def config():
    """config.json at the plugin root (ui.host, ui.port). A saved preference beats it; DELEGATE_UI_PORT / DELEGATE_UI_HOST
    beat both; an address other computers could reach is not used. preferences["ui"] is read straight from capabilities.json (capabilities imports engine, so no import here)."""
    try: c = json.load(open(os.path.join(PLUGIN, "config.json"))).get("ui", {})
    except (OSError, ValueError): c = {}
    try: ui = (json.load(open(os.path.join(STATE, "capabilities.json"))).get("preferences") or {}).get("ui") or {}
    except (OSError, ValueError, AttributeError): ui = {}
    if not isinstance(ui, dict): ui = {}
    host = os.environ.get("DELEGATE_UI_HOST") or ui.get("host") or c.get("host")
    return {"host": host if host in LOCAL_HOSTS else "localhost",
            "port": int(os.environ.get("DELEGATE_UI_PORT") or ui.get("port") or c.get("port") or 49377)}


def ui_url(view="workflows", run_id=None):
    c = config()
    return f"http://{c['host']}:{c['port']}/#{view}" + (f"/{run_id}" if run_id else "")


def write_info():
    """Where a host's run view finds the dashboard and the run-card command (written whenever the plugin starts)."""
    try:
        os.makedirs(STATE, exist_ok=True)
        open(os.path.join(STATE, "ui.json"), "w").write(json.dumps({"url": ui_url("workflows"), "python": sys.executable, "cards": os.path.join(HERE, "cards.py")}))
    except OSError: pass


def ensure_ui():
    """Make sure the dashboard server answers on the configured port; start it detached if not. Returns True if it is up."""
    import socket
    if os.environ.get("DELEGATE_NO_UI"): return False   # tests
    c = config()
    write_info()
    def up():
        try:
            with socket.create_connection((c["host"], c["port"]), timeout=0.5): return True
        except OSError: return False
    if up(): return True
    try:
        subprocess.Popen([sys.executable, os.path.join(PLUGIN, "skills", "delegating-to-cheap-models", "report.py"), "--port", str(c["port"])],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as e:
        app_log().error(f"could not start the dashboard: {e}"); return False
    for _ in range(20):
        time.sleep(0.25)
        if up(): return True
    return False


# ---------------------------------------------------------------- parsing and validation

class WorkflowError(Exception):
    def __init__(self, errors):
        self.errors = errors if isinstance(errors, list) else [errors]
        super().__init__("; ".join(self.errors))


STEP_KEYS = {"id", "agent", "shell", "diff", "loop", "workflow", "vars", "prompt", "prompt_retry", "dir", "on_error", "timeout", "steps", "until", "max", "on_exhausted", "description", "signals", "next", "tags", "person", "show", "decide", "given", "model", "engine", "parallel", "min_ok"}
CHILD_KEYS = {"id", "agent", "prompt", "dir", "timeout", "description"}   # what a `parallel:` child may carry: an agent step's own fields, nothing that routes
MIN_PARALLEL, MAX_PARALLEL = 2, 8
AGENT_KEYS = {"model", "tier", "session", "title", "name", "engine"}


def _engine_refusal(engine_, model):
    """The plain line that says why `engine_` cannot run `model`, or "". A name or model that comes from a var (`{{...}}`) is
    only known when the step runs, and is checked then, by the launcher."""
    if TEMPLATE.search(str(engine_ or "")): return ""
    if TEMPLATE.search(str(model or "")): return engines.unknown(engine_)
    return engines.refusal(engine_, model)


def _front_matter(text):
    """`---`-fenced front matter as {key: value}, one `key: value` per line (not run through yaml.safe_load as one
    block: a `description` is free text and may itself hold a colon, which a block YAML mapping cannot), and the
    body after it. Raises ValueError saying why the text has no usable front matter."""
    m = re.match(r"^---\n(.*?)\n---\n?(.*)\Z", text, re.S)
    if not m: raise ValueError("no `---` front matter")
    front = {}
    for line in m.group(1).splitlines():
        if not line.strip(): continue
        k, sep, v = line.partition(":")
        if not sep: raise ValueError(f"front matter line '{line}' is not `key: value`")
        front[k.strip()] = v.strip()
    return front, m.group(2).strip()


def _parse_list(v):
    """A front matter value that names a list of capabilities: `[a, b]` (inline YAML) or `a, b` (comma-separated).
    An empty value is an empty list."""
    v = (v or "").strip()
    if not v: return []
    if v.startswith("["):
        try: parsed = yaml.safe_load(v)
        except yaml.YAMLError: return []
        return [str(x).strip() for x in parsed] if isinstance(parsed, list) else []
    return [x.strip() for x in v.split(",") if x.strip()]


def _load_agent_file(path, name):
    """One agent file (`<name>.md`, or a folder's `AGENT.md`): {"name", "description", "model", "tier",
    "instructions", "folder": None, "skills": [], "tools", "memory"}, or raises ValueError saying why it does not
    make a usable agent."""
    if not AGENT_NAME_RE.fullmatch(name) or name in AGENT_RESERVED_NAMES:
        raise ValueError(f"'{name}' is not a usable agent name (letters, digits and - only, and not ro/sh/rw/build)")
    try: text = open(path).read()
    except OSError as e: raise ValueError(str(e))
    front, body = _front_matter(text)
    if not front.get("model"): raise ValueError("front matter needs a `model`")
    if front.get("tier") not in TIERS: raise ValueError("front matter `tier` must be ro, sh or rw")
    memory = front.get("memory", "").strip() or "none"
    if memory not in MEMORY_KINDS: raise ValueError("front matter `memory` must be none, agent, project or both")
    if not body: raise ValueError("the body (the agent's instructions) is empty")
    engine_ = front.get("engine", "").strip()
    why = engines.refusal(engine_, front["model"]) if engine_ else ""
    if why: raise ValueError(why)
    return {"name": name, "description": front.get("description", ""), "model": front["model"], "engine": engine_, "tier": front["tier"],
            "instructions": body, "folder": None, "skills": [], "tools": _parse_list(front.get("tools", "")), "memory": memory}


def _load_skills(folder, problems):
    """Every `skills/<skill>/SKILL.md` of an agent folder: [{"name", "description", "path", "text"}]. A skill with no
    `---` front matter or no `description` is left out and named in `problems`."""
    out = []
    d = os.path.join(folder, "skills")
    if not os.path.isdir(d): return out
    for f in sorted(os.listdir(d)):
        path = os.path.join(d, f, "SKILL.md")
        if not os.path.isfile(path): continue
        try:
            front, body = _front_matter(open(path).read())
            if not front.get("description"): raise ValueError("skill has no `description`")
        except ValueError as e:
            problems.append(f"{path}: {e}"); continue
        out.append({"name": front.get("name") or f, "description": front["description"], "path": path, "text": body})
    return out


def _load_agent_folder(folder, name, problems):
    """An agent folder: its `AGENT.md` plus the skills under `skills/`."""
    a = _load_agent_file(os.path.join(folder, "AGENT.md"), name)
    a["folder"] = folder
    a["skills"] = _load_skills(folder, problems)
    return a


def _agents_and_problems():
    """Every usable agent in AGENT_DIRS order (first dir wins on a shared name; a name that fails there falls back to
    a later dir), and one string per file or skill left out, or named thing overridden, naming it and why. An agent
    is `<name>.md` or `<name>/AGENT.md`; both present for the same name: the folder wins, named in the problems."""
    agents, problems = {}, []
    for source, d in AGENT_DIRS:
        if not os.path.isdir(d): continue
        found = {}   # name -> {"file": path} and/or {"folder": path}
        for f in sorted(os.listdir(d)):
            full = os.path.join(d, f)
            if f.endswith(".md") and os.path.isfile(full):
                found.setdefault(f[:-3], {})["file"] = full
            elif os.path.isdir(full) and os.path.isfile(os.path.join(full, "AGENT.md")):
                found.setdefault(f, {})["folder"] = full
        for name in sorted(found):
            if name in agents: continue
            kinds = found[name]
            if "file" in kinds and "folder" in kinds:
                problems.append(f"{d}/{name}: both {name}.md and {name}/AGENT.md exist; the folder wins")
            try:
                a = _load_agent_folder(kinds["folder"], name, problems) if "folder" in kinds else _load_agent_file(kinds["file"], name)
            except ValueError as e:
                problems.append(f"{kinds.get('folder') or kinds.get('file')}: {e}"); continue
            a["source"] = source
            agents[name] = a
    return agents, problems


def load_agents():
    """{name: {"name", "description", "model", "tier", "instructions", "source", "folder", "skills", "tools",
    "memory"}}: delegate-agents/*.md (or /AGENT.md) of the plugin ("shipped") and <state>/agents/*.md (the person's
    own, "yours"); the same name wins (yours over shipped). A broken file is left out; see agent_problems()."""
    return _agents_and_problems()[0]


def agent_problems():
    """One string per agent file or skill that could not be loaded, or that was overridden by a folder of the same
    name, naming it and why."""
    return _agents_and_problems()[1]


def _project_slug(project_dir):
    """The project a memory file is filed under: the folder's base name, a dash, and the first 8 hex chars of the
    sha1 of its real path (so two folders of the same name never collide)."""
    real = os.path.realpath(project_dir)
    h = hashlib.sha1(real.encode()).hexdigest()[:8]
    return f"{os.path.basename(real.rstrip(os.sep)) or 'root'}-{h}"


def _memory_path(name, scope, project_dir=None):
    d = os.path.join(AGENT_MEMORY_DIR, name)
    return os.path.join(d, "projects", _project_slug(project_dir) + ".md") if scope == "project" else os.path.join(d, "MEMORY.md")


def agent_memory(name, project_dir=None):
    """{"agent": text, "project": text}: `name`'s memory everywhere, and (when `project_dir` is given) in that
    project; an empty string when there is none of that kind yet."""
    def read(path):
        try: return open(path).read()
        except OSError: return ""
    return {"agent": read(_memory_path(name, "agent")), "project": read(_memory_path(name, "project", project_dir)) if project_dir else ""}


def _append_memory_line(path, fact, project_dir=None):
    """Append `- <today> <fact>` to `path`, making its folder if needed; does nothing and returns False when a line
    with that exact text is already there. Returns True when the line was added. With `project_dir` (project memory)
    the folder's real path is kept next to it in `<slug>.dir`, so the Agents page can say which project it is."""
    try: existing = open(path).read()
    except OSError: existing = ""
    for line in existing.splitlines():
        m = re.match(r"^- \d{4}-\d{2}-\d{2} (.*)$", line)
        if m and m.group(1) == fact: return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as f:
        if existing and not existing.endswith("\n"): f.write("\n")
        f.write(f"- {time.strftime('%Y-%m-%d')} {fact}\n")
    if project_dir: _atomic(path[:-3] + ".dir", os.path.realpath(project_dir) + "\n")
    return True


def agent_get(name, dir=None):
    """One agent as the controller sees it: description, model, tier, instructions, its skills (name, description),
    tools, memory setting and its memory texts (project memory under `dir` when given). Returns {"ok": False,
    "error"} for an unknown name."""
    defs = load_agents()
    if name not in defs:
        return {"ok": False, "error": f"unknown agent '{name}' (agents: {', '.join(sorted(defs)) or 'none'})"}
    a = defs[name]
    return {"ok": True, "name": name, "description": a["description"], "model": a["model"], "engine": a.get("engine") or engines.DEFAULT, "tier": a["tier"],
            "instructions": a["instructions"], "skills": [{"name": s["name"], "description": s["description"]} for s in a.get("skills") or []],
            "tools": a.get("tools") or [], "memory": a.get("memory", "none"), "memory_text": agent_memory(name, dir)}


def agent_remember(name, text, dir=None):
    """The controller adds one line to `name`'s memory (project memory under `dir` when given, else agent-wide);
    same format and same skip of an already-present line as a step's own REMEMBER lines. Returns {"ok": False,
    "error"} for an unknown name or empty text."""
    defs = load_agents()
    if name not in defs:
        return {"ok": False, "error": f"unknown agent '{name}' (agents: {', '.join(sorted(defs)) or 'none'})"}
    text = (text or "").strip()
    if not text: return {"ok": False, "error": "empty text"}
    scope = "project" if dir else "agent"
    path = _memory_path(name, scope, dir)
    return {"ok": True, "name": name, "scope": scope, "added": _append_memory_line(path, text, dir), "path": path}


# -- the Agents page: change agents, skills and memory without editing files. Only the "yours" folder is ever written.

SKILL_NAME_RE = re.compile(r"[a-z][a-z0-9-]*")
SLUG_RE = re.compile(r"[A-Za-z0-9._-]+")


def _yours_dir():
    return dict(AGENT_DIRS)["yours"]


def _shipped_path(name):
    """The shipped agent's folder or file of that name, or None."""
    d = dict(AGENT_DIRS).get("shipped")
    if not d: return None
    for p in (os.path.join(d, name), os.path.join(d, name + ".md")):
        if os.path.isfile(os.path.join(p, "AGENT.md")) or (p.endswith(".md") and os.path.isfile(p)): return p
    return None


def _check_name(name, what="agent"):
    rx = AGENT_NAME_RE if what == "agent" else SKILL_NAME_RE
    if not isinstance(name, str) or not rx.fullmatch(name) or (what == "agent" and name in AGENT_RESERVED_NAMES):
        raise ValueError(f"'{name}' is not a usable {what} name (small letters, digits and - only, starting with a letter"
                         + (", and not ro/sh/rw/build)" if what == "agent" else ")"))


def _one_line(v):
    return " ".join(str(v or "").split())


def _agent_text(f):
    """AGENT.md text from the page's fields: description, model, tier, tools, memory, instructions."""
    tools = f.get("tools") or []
    if not isinstance(tools, list): raise ValueError("tools must be a list of capability names")
    front = (f"description: {_one_line(f.get('description'))}\nmodel: {_one_line(f.get('model'))}\n" + (f"engine: {_one_line(f.get('engine'))}\n" if _one_line(f.get("engine")) else "") + f"tier: {_one_line(f.get('tier'))}\n"
             + (f"tools: {', '.join(_one_line(t) for t in tools)}\n" if tools else "") + f"memory: {_one_line(f.get('memory')) or 'none'}\n")
    return f"---\n{front}---\n{str(f.get('instructions') or '').strip()}\n"


def _yours_folder(name):
    """`name`'s folder under "yours", made when needed: your `<name>.md` moves into `<name>/AGENT.md`, and a shipped
    agent is copied there (with its skills) the first time it is changed. Raises ValueError for an unknown name."""
    import shutil
    folder = os.path.join(_yours_dir(), name)
    if os.path.isfile(os.path.join(folder, "AGENT.md")): return folder
    file = folder + ".md"
    if os.path.isfile(file):
        os.makedirs(folder, exist_ok=True); os.replace(file, os.path.join(folder, "AGENT.md")); return folder
    src = _shipped_path(name)
    if not src: raise ValueError(f"unknown agent '{name}'")
    if os.path.isdir(src): shutil.copytree(src, folder, dirs_exist_ok=True)
    else: os.makedirs(folder, exist_ok=True); shutil.copyfile(src, os.path.join(folder, "AGENT.md"))
    return folder


def save_agent(name, fields, new=False):
    """Write `name`'s AGENT.md under "yours" from the page's fields, after the engine's own loader accepted it (a file
    it rejects is not written: ValueError says why). `new` refuses a name that exists; otherwise the name must exist,
    and a shipped one gets your copy. A tool must be a capability that is set up. Returns the saved agent."""
    import capabilities as capsmod
    _check_name(name)
    taken = name in load_agents() or os.path.exists(os.path.join(_yours_dir(), name)) or os.path.exists(os.path.join(_yours_dir(), name + ".md"))
    if new and taken: raise ValueError(f"an agent named '{name}' already exists")
    if not new and not taken: raise ValueError(f"unknown agent '{name}'")
    missing = [t for t in fields.get("tools") or [] if t not in capsmod.servers(capsmod.load())]
    if missing: raise ValueError(f"not set up: {', '.join(map(str, missing))} (set it up on the Capabilities page first)")
    text = _agent_text(fields)
    with tempfile.TemporaryDirectory() as t:
        open(os.path.join(t, "AGENT.md"), "w").write(text)
        _load_agent_file(os.path.join(t, "AGENT.md"), name)   # raises ValueError for what the loader would leave out
    if new: folder = os.path.join(_yours_dir(), name); os.makedirs(folder, exist_ok=True)
    else: folder = _yours_folder(name)
    _atomic(os.path.join(folder, "AGENT.md"), text)
    return load_agents()[name]


def delete_agent(name):
    """Remove your copy of `name`. For your own agent that deletes it, with its memory; for a shipped one it is the
    reset to the shipped agent (memory kept). Refused for a shipped agent you have no copy of. Returns {"removed",
    "shipped": whether a shipped agent of that name is left}."""
    import shutil
    _check_name(name)
    folder = os.path.join(_yours_dir(), name)
    if not os.path.exists(folder) and not os.path.isfile(folder + ".md"):
        raise ValueError(f"'{name}' is a shipped agent and cannot be deleted" if _shipped_path(name) else f"unknown agent '{name}'")
    if os.path.isdir(folder): shutil.rmtree(folder)
    if os.path.isfile(folder + ".md"): os.remove(folder + ".md")
    shipped = bool(_shipped_path(name))
    if not shipped: shutil.rmtree(os.path.join(AGENT_MEMORY_DIR, name), ignore_errors=True)
    return {"removed": name, "shipped": shipped}


def save_skill(agent, skill, description, text):
    """Write `skills/<skill>/SKILL.md` of your copy of `agent` (made from the shipped one when needed). Refused when
    the loader would leave the skill out (no description). Returns the agent's skills."""
    _check_name(agent); _check_name(skill, "skill")
    if agent not in load_agents(): raise ValueError(f"unknown agent '{agent}'")
    description = _one_line(description)
    if not description: raise ValueError("a skill needs a description")
    folder = _yours_folder(agent)
    path = os.path.join(folder, "skills", skill, "SKILL.md")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    _atomic(path, f"---\nname: {skill}\ndescription: {description}\n---\n{str(text or '').strip()}\n")
    return load_agents()[agent]["skills"]


def delete_skill(agent, skill):
    """Remove one skill from your copy of `agent` (made from the shipped one when needed). Returns the agent's skills."""
    import shutil
    _check_name(agent); _check_name(skill, "skill")
    a = load_agents().get(agent)
    if not a: raise ValueError(f"unknown agent '{agent}'")
    if not any(os.path.basename(os.path.dirname(s["path"])) == skill for s in a.get("skills") or []):
        raise ValueError(f"unknown skill '{skill}' of '{agent}'")
    shutil.rmtree(os.path.join(_yours_folder(agent), "skills", skill))
    return load_agents()[agent]["skills"]


def agent_memories(name):
    """{"agent": text, "projects": [{"slug", "dir", "text"}]}: `name`'s memory everywhere and in every project it
    has one for; `dir` is the project folder, or None when it was remembered before folders were kept."""
    _check_name(name)
    d = os.path.join(AGENT_MEMORY_DIR, name, "projects")
    projects = []
    for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if not f.endswith(".md"): continue
        try: pdir = open(os.path.join(d, f[:-3] + ".dir")).read().strip() or None
        except OSError: pdir = None
        projects.append({"slug": f[:-3], "dir": pdir, "text": open(os.path.join(d, f)).read()})
    return {"agent": agent_memory(name)["agent"], "projects": projects}


def write_memory(name, scope, text, slug=None):
    """Replace `name`'s agent-wide memory (scope "agent") or one project's (scope "project", `slug` one that exists)
    with `text`; empty text clears it. Returns agent_memories(name)."""
    _check_name(name)
    if name not in load_agents(): raise ValueError(f"unknown agent '{name}'")
    if scope == "agent": path = _memory_path(name, "agent")
    elif scope == "project":
        if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug) or slug not in {p["slug"] for p in agent_memories(name)["projects"]}:
            raise ValueError(f"'{name}' has no project memory '{slug}'")
        path = os.path.join(AGENT_MEMORY_DIR, name, "projects", slug + ".md")
    else: raise ValueError("scope must be agent or project")
    text = str(text or "").strip()
    if text:
        os.makedirs(os.path.dirname(path), exist_ok=True); _atomic(path, text + "\n")
    else:
        for p in (path, path[:-3] + ".dir"):
            if os.path.exists(p): os.remove(p)
    return agent_memories(name)


def _memory_rule(memory):
    """The REMEMBER-lines instruction, mentioning only the kind(s) `memory` allows."""
    opts = []
    if memory in ("agent", "both"): opts.append("REMEMBER: (for every project)")
    if memory in ("project", "both"): opts.append("REMEMBER(project): (for this project only)")
    return ("If you learned something that will matter the next time you do this job, end your reply with lines "
            f"that start with {' or '.join(opts)}. One fact per line, at most 5 lines. Only lasting facts: never "
            "what you just did.")


def _memory_block(name, memory, project_dir):
    mem = agent_memory(name, project_dir)
    parts = []
    if memory in ("agent", "both") and mem["agent"].strip(): parts.append(mem["agent"].strip()[-MEMORY_CHAR_LIMIT:])
    if memory in ("project", "both") and mem["project"].strip(): parts.append(mem["project"].strip()[-MEMORY_CHAR_LIMIT:])
    return "What you remember\n\n" + ("\n\n".join(parts) if parts else "Nothing yet.")


def _skills_block(skills):
    total = sum(len(s["text"]) for s in skills)
    lines = ["Your skills"]
    running = 0
    for s in skills:
        running += len(s["text"])
        if total <= SKILLS_CHAR_LIMIT or running <= SKILLS_CHAR_LIMIT:
            lines.append(f"\n### {s['name']}\n{s['description']}\n\n{s['text']}")
        else:
            lines.append(f"\n### {s['name']}\n{s['description']}\nRead it at {s['path']}")
    return "\n".join(lines)


def agent_kit(agent_def, project_dir):
    """The block put in front of a workflow prompt for a step naming `agent_def` (one entry of load_agents()): its
    skills, what it remembers, and the REMEMBER rule. Empty when it has neither skills nor memory."""
    if not agent_def: return ""
    skills, memory = agent_def.get("skills") or [], agent_def.get("memory", "none")
    if not skills and memory == "none": return ""
    parts = []
    if skills: parts.append(_skills_block(skills))
    if memory != "none":
        parts.append(_memory_block(agent_def["name"], memory, project_dir))
        parts.append(_memory_rule(memory))
    return "\n\n".join(parts) + "\n\n"


REMEMBER_RE = re.compile(r"^REMEMBER(\(project\))?:\s*(.+)$", re.M)


def read_yaml(text):
    """A workflow's text as data. YAML reads a bare `yes` or `no` as true or false; in `signals:` and as a key of `next:`
    they are the words a step ends with, so there they stay words."""
    loader = yaml.SafeLoader(text)
    def words(node):
        if isinstance(node, yaml.MappingNode):
            for k, v in node.value:
                if k.value == "signals" and isinstance(v, yaml.SequenceNode): said = v.value
                elif k.value == "next" and isinstance(v, yaml.MappingNode): said = [key for key, _ in v.value]
                else: said = []
                for w in said:
                    if w.tag == "tag:yaml.org,2002:bool": w.tag = "tag:yaml.org,2002:str"
                words(v)
        elif isinstance(node, yaml.SequenceNode):
            for v in node.value: words(v)
    try:
        node = loader.get_single_node()
        words(node)
        return loader.construct_document(node) if node is not None else None
    finally: loader.dispose()


def parse(text):
    try:
        doc = read_yaml(text)
    except yaml.YAMLError as e:
        raise WorkflowError(f"YAML does not parse: {e}")
    if not isinstance(doc, dict):
        raise WorkflowError("workflow must be a YAML mapping with `steps`")
    return doc


def _refs(s):
    return [m.group(1) for m in TEMPLATE.finditer(s)] if isinstance(s, str) else []


def validate(doc):
    """Returns the normalised workflow or raises WorkflowError listing every problem found."""
    from steps import kinds_of   # imported here, under an alias: `steps` below is the doc's own step list
    from steps.checks import find_problems
    errs = []
    steps = doc.get("steps")
    if not isinstance(steps, list) or not steps:
        raise WorkflowError("`steps` must be a non-empty list")
    variables = doc.get("vars") or {}
    if not isinstance(variables, dict):
        errs.append("`vars` must be a mapping of name -> default (null means required)")
        variables = {}
    ids = {}
    child_ids = {}   # "parent.child" -> parent id, for the children of parallel steps

    def check_agent(st, at):
        """An agent step's own fields (also a parallel child's): the `agent` mapping, normalised in place, and `prompt`."""
        a = st["agent"]
        if isinstance(a, str): a = {"name": a}
        if not isinstance(a, dict):
            errs.append(f"{at}: `agent` must be an agent name or a mapping")
        else:
            for k in a:
                if k not in AGENT_KEYS: errs.append(f"{at}: unknown agent key `{k}`")
            name = a.get("name") or ""
            if name:
                defs = load_agents()
                if name not in defs:
                    errs.append(f"{at}: unknown agent '{name}' (agents: {', '.join(sorted(defs)) or 'none'})")
                else:
                    a.setdefault("model", defs[name]["model"]); a.setdefault("tier", defs[name]["tier"])
                    if defs[name].get("engine"): a.setdefault("engine", defs[name]["engine"])
            else:
                a["name"] = ""
                if not a.get("model"): errs.append(f"{at}: `agent` needs at least `model` (flash, pro, gemini, haiku, sonnet, opus, fable or provider/model)")
            if a.get("tier", "ro") not in TIERS and not TEMPLATE.fullmatch(str(a.get("tier"))): errs.append(f"{at}: tier must be ro, sh or rw")
            why = _engine_refusal(a.get("engine"), a.get("model"))
            if why: errs.append(f"{at}: {why}")
            st["agent"] = a   # normalised once, early: the rest of the engine reads a mapping with model/tier/name filled in
        if not isinstance(st.get("prompt"), str) or not st["prompt"].strip(): errs.append(f"{at}: agent step needs a `prompt`")

    def walk(items, where, in_loop):
        for n, st in enumerate(items, 1):
            at = f"{where}[{n}]"
            if not isinstance(st, dict):
                errs.append(f"{at}: step must be a mapping"); continue
            sid = st.get("id")
            if not isinstance(sid, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", sid or ""):
                errs.append(f"{at}: `id` is required (letters, digits, _ and -)"); continue
            at = f"step '{sid}'"
            if sid in ids: errs.append(f"{at}: duplicate id")
            ids[sid] = st
            for k in st:
                if k not in STEP_KEYS: errs.append(f"{at}: unknown key `{k}`")
            if "tags" in st:
                tags = st["tags"]
                if not isinstance(tags, list) or not all(isinstance(t, str) and t.strip() for t in tags):
                    errs.append(f"{at}: `tags` must be a list of non-empty words")
                else:
                    seen_tags = set()
                    for t in tags:
                        if t in seen_tags: errs.append(f"{at}: `tags` repeats '{t}'")
                        seen_tags.add(t)
            kinds = [*kinds_of(st), *(["loop"] if "loop" in st else [])]
            if len(kinds) != 1:
                errs.append(f"{at}: needs exactly one of agent / shell / diff / loop / workflow / person / decide / parallel (found {kinds or 'none'})"); continue
            kind = kinds[0]
            if "vars" in st:
                if kind != "workflow": errs.append(f"{at}: `vars` only belongs on a workflow step")
                elif not isinstance(st["vars"], dict): errs.append(f"{at}: `vars` must be a mapping of name -> value")
            if kind == "workflow":
                w = st["workflow"]
                if not isinstance(w, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", w):
                    errs.append(f"{at}: `workflow` must be the name of a saved workflow")
            if kind == "agent": check_agent(st, at)
            if kind == "parallel":
                kids = st["parallel"]
                if in_loop: errs.append(f"{at}: a parallel step inside a loop is not supported yet")
                if "prompt" in st: errs.append(f"{at}: `prompt` belongs on the children of a parallel step, not on the step itself")
                if not isinstance(kids, list) or not MIN_PARALLEL <= len(kids) <= MAX_PARALLEL:
                    errs.append(f"{at}: `parallel` must list 2 to {MAX_PARALLEL} agent steps")
                else:
                    seen = set()
                    for cn, kid in enumerate(kids, 1):
                        kat = f"{at}, child {cn}"
                        if not isinstance(kid, dict): errs.append(f"{kat}: must be a mapping"); continue
                        kid_id = kid.get("id")
                        if not isinstance(kid_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", kid_id or ""):
                            errs.append(f"{kat}: `id` is required (letters, digits, _ and -)"); continue
                        kat = f"{at}, child '{kid_id}'"
                        if kid_id in seen: errs.append(f"{kat}: duplicate id")
                        seen.add(kid_id)
                        child_ids[f"{sid}.{kid_id}"] = sid
                        for k in kid:
                            if k not in CHILD_KEYS: errs.append(f"{kat}: unknown key `{k}`")
                        if "agent" not in kid: errs.append(f"{kat}: a child of a parallel step is an agent step: it needs `agent`")
                        else: check_agent(kid, kat)
            if "min_ok" in st:
                mo = st["min_ok"]
                if kind != "parallel": errs.append(f"{at}: `min_ok` only belongs on a parallel step")
                elif isinstance(mo, bool) or not isinstance(mo, int) or not 1 <= mo <= (len(st["parallel"]) if isinstance(st["parallel"], list) else MAX_PARALLEL):
                    errs.append(f"{at}: `min_ok` must be a whole number from 1 to the number of children")
            if kind == "shell" and not (isinstance(st["shell"], str) and st["shell"].strip()):
                errs.append(f"{at}: `shell` must be a command string")
            if kind == "person":
                if not (isinstance(st["person"], str) and st["person"].strip()): errs.append(f"{at}: `person` must be the question to ask, a non-empty string")
                if in_loop: errs.append(f"{at}: a person step inside a loop is not supported yet")
            if "show" in st:
                if kind != "person": errs.append(f"{at}: `show` only belongs on a person step")
                elif not isinstance(st["show"], str): errs.append(f"{at}: `show` must be a string")
            if kind == "decision":
                if not (isinstance(st["decide"], str) and st["decide"].strip()): errs.append(f"{at}: `decide` must be the question to answer, a non-empty string")
                if not isinstance(st.get("signals"), list) or len(st["signals"]) < 2: errs.append(f"{at}: a decision step needs `signals` with at least 2 words, the only answers it may give")
            for k in ("given", "model", "engine"):
                if k in st:
                    if kind != "decision": errs.append(f"{at}: `{k}` only belongs on a decide step")
                    elif not isinstance(st[k], str) or not st[k].strip(): errs.append(f"{at}: `{k}` must be a non-empty string")
            if kind == "decision":
                why = _engine_refusal(st.get("engine"), st.get("model"))
                if why: errs.append(f"{at}: {why}")
            if "prompt_retry" in st and not in_loop: errs.append(f"{at}: `prompt_retry` only makes sense inside a loop")
            if st.get("on_error", "stop") not in ("stop", "continue"): errs.append(f"{at}: on_error must be stop or continue")
            if kind == "loop":
                if in_loop: errs.append(f"{at}: loops cannot be nested")
                mx = st.get("max", MAX_ITER)
                if not isinstance(mx, int) or not 1 <= mx <= MAX_ITER: errs.append(f"{at}: `max` must be 1..{MAX_ITER} (hard limit)")
                if st.get("on_exhausted", "fail") not in ("fail", "continue"): errs.append(f"{at}: on_exhausted must be fail or continue")
                inner = st.get("steps")
                if not isinstance(inner, list) or not inner: errs.append(f"{at}: loop needs `steps`")
                else: walk(inner, f"{sid}.steps", True)
                u = st.get("until")
                if not isinstance(u, dict) or "step" not in u or "matches" not in u:
                    errs.append(f"{at}: loop needs `until: {{step: <id>, matches: <regex>}}`")
                else:
                    if u["step"] not in [x.get("id") for x in (inner or []) if isinstance(x, dict)]: errs.append(f"{at}: until.step '{u['step']}' is not a step inside the loop")
                    try: re.compile(u["matches"], re.M)
                    except re.error as e: errs.append(f"{at}: until.matches is not a valid regex: {e}")

    walk(steps, "steps", False)
    errs.extend(find_problems(steps))   # `signals:`/`next:` misuse: see steps/checks.py
    # template references: vars must be declared, steps must exist (and come from earlier or the same loop)
    def check_refs(text, at, beside=None):
        """`beside` is the parallel step whose child's text this is: it may not read that step's own outputs, which are not there yet."""
        for r in _refs(text):
            head = r.split(".")
            if head[0] == "vars" and len(head) == 2:
                if head[1] not in variables and head[1] not in ("dir",): errs.append(f"{at}: `{{{{{r}}}}}` uses an undeclared var")
            elif head[0] == "steps" and len(head) == 3 and head[2] in ("output", "status", "signal"):
                if head[1] not in ids: errs.append(f"{at}: `{{{{{r}}}}}` refers to an unknown step")
                elif head[1] == beside: errs.append(f"{at}: `{{{{{r}}}}}` reads the parallel step it belongs to; its children run at the same time and the combined output does not exist yet")
            elif head[0] == "steps" and len(head) == 4 and head[3] in ("output", "status", "signal"):
                if f"{head[1]}.{head[2]}" not in child_ids: errs.append(f"{at}: `{{{{{r}}}}}` refers to an unknown step")
                elif head[1] == beside: errs.append(f"{at}: `{{{{{r}}}}}` reads a sibling that runs at the same time; a child cannot use another child's output")
            elif r in ("loop.i", "loop.max", "run.id", "run.dir", "run.diff", "run.origin"): pass
            else: errs.append(f"{at}: unknown reference `{{{{{r}}}}}` (use vars.X, steps.ID.output, steps.ID.status, steps.ID.signal, steps.PARALLEL.CHILD.output, loop.i, run.id, run.dir, run.diff, run.origin)")
    def refs_walk(items):
        for st in items:
            if not isinstance(st, dict): continue
            for k in ("prompt", "prompt_retry", "shell", "dir", "person", "show", "decide", "given", "model"):
                check_refs(st.get(k), f"step '{st.get('id')}' {k}")
            if isinstance(st.get("agent"), dict): check_refs(st["agent"].get("session"), f"step '{st.get('id')}' session")
            if isinstance(st.get("vars"), dict):
                for k, v in st["vars"].items(): check_refs(v, f"step '{st.get('id')}' vars.{k}")
            if "steps" in st and isinstance(st["steps"], list): refs_walk(st["steps"])
            if isinstance(st.get("parallel"), list):
                for kid in st["parallel"]:
                    if not isinstance(kid, dict): continue
                    kat = f"step '{st.get('id')}', child '{kid.get('id')}'"
                    for k in ("prompt", "dir"): check_refs(kid.get(k), f"{kat} {k}", st.get("id"))
                    if isinstance(kid.get("agent"), dict):
                        for k in ("session", "tier"): check_refs(kid["agent"].get(k), f"{kat} {k}", st.get("id"))
    refs_walk(steps)
    check_refs(doc.get("output"), "output")
    br = doc.get("branch")
    if br is not None and not isinstance(br, str): errs.append("`branch` must be a string")
    for r in _refs(br):   # a branch is made before any step runs, so it may only use the vars it is started with
        h = r.split(".")
        if h[0] == "vars" and len(h) == 2:
            if h[1] not in variables: errs.append(f"`branch`: `{{{{{r}}}}}` uses an undeclared var")
        else: errs.append(f"`branch`: `{{{{{r}}}}}` is not allowed (branch may only use vars.X)")
    wc = doc.get("capabilities")
    if wc is not None:
        if not isinstance(wc, dict):
            errs.append("`capabilities` must be a mapping of name -> enabled/disabled")
        else:
            for k, v in wc.items():
                if k == "profile":
                    if not isinstance(v, str): errs.append("`capabilities.profile` must be a string")
                elif v not in ("enabled", "disabled", True, False):
                    errs.append(f"`capabilities.{k}` must be enabled or disabled")
    props = doc.get("properties")
    if props is not None: errs.extend(verify.problems(props))
    errs.extend(_trigger_problems(doc, variables))
    for k in doc:
        if k not in ("name", "description", "vars", "steps", "output", "worktree", "branch", "capabilities", "properties", "triggers", "group"): errs.append(f"unknown top-level key `{k}`")
    if doc.get("group") is not None and not isinstance(doc["group"], str): errs.append("`group` must be a few words in plain text")
    if not errs and props:   # a workflow with no properties costs nothing: no model is built (ADR 0010 decision 2)
        model = verify.build(doc, load=_verify_load)
        for f in verify.check(model, verify.parse(props)):
            if f.verdict == "broken":
                errs.append(f"property '{f.name}' is broken: {f.text}. A run that breaks it: {' -> '.join(f.path)}")
    if errs: raise WorkflowError(errs)
    return doc


def _trigger_problems(doc: Mapping[str, Any], variables: Mapping[str, Any]) -> list[str]:
    """What is wrong with the workflow's `triggers:` list, one sentence each, starting `trigger <n>:`."""
    from triggers import find as find_trigger, kinds as trigger_kinds   # imported here, like the step kinds in `validate`
    items = doc.get("triggers")
    if items is None: return []
    if not isinstance(items, list) or not all(isinstance(t, dict) for t in items): return ["`triggers` must be a list of mappings"]
    errs = []
    for n, t in enumerate(items, 1):
        at = f"trigger {n}:"
        found = [k for k in trigger_kinds() if k in t]
        if len(found) != 1:
            errs.append(f"{at} needs exactly one of {' / '.join(trigger_kinds())} (found {found or 'none'})"); continue
        errs.extend(f"{at} unknown key `{k}`" for k in t if k not in (*trigger_kinds(), "dir", "vars"))
        if not isinstance(t.get("dir"), str) or not t["dir"].strip(): errs.append(f"{at} `dir` is required (the folder its runs start in)")
        given = t.get("vars") or {}
        if not isinstance(given, dict): errs.append(f"{at} `vars` must be a mapping of name -> value"); given = {}
        errs.extend(f"{at} `vars.{k}` is not a var of this workflow" for k in given if k not in variables)
        problems = find_trigger(t).problems(t)
        errs.extend(f"{at} {p}" for p in problems)
        if found[0] == "file" and not problems:
            var = t["file"].get("var") or "file"
            if var not in variables: errs.append(f"{at} the file lands in var `{var}`, which is not a var of this workflow")
            if isinstance(t.get("dir"), str) and t["dir"].strip():
                watched, start = (os.path.abspath(os.path.expanduser(p)) for p in (t["file"]["folder"], t["dir"]))
                if any(a == b or a.startswith(b.rstrip(os.sep) + os.sep) for a, b in ((watched, start), (start, watched))):
                    errs.append(f"{at} the watched folder `{t['file']['folder']}` is `dir` or inside it, or holds it: a run could write a file there and start itself")
            given = {**given, var: None}
        errs.extend(f"{at} required var `{k}` is given by neither `vars` nor the trigger" for k, v in variables.items() if v is None and k not in given)
    return errs


def branch_name(doc, vars_):
    """The run's branch: the workflow's `branch:` rendered from its vars, or None when it has none. Refuses a name git
    cannot use safely, so a bad name is reported before anything is written. Substitutes vars itself, since `Run.render`
    logs an event and needs a run that does not exist yet when the branch is chosen."""
    tmpl = doc.get("branch")
    if tmpl is None: return None
    full = {k: v for k, v in (doc.get("vars") or {}).items()}
    full.update(vars_ or {})
    name = TEMPLATE.sub(lambda m: str(full.get(m.group(1).split(".")[-1], "")), tmpl)
    if (not name or not re.fullmatch(r"[A-Za-z0-9._/-]+", name) or name[0] in "-/" or name.endswith("/")
            or name.endswith(".lock") or ".." in name or "//" in name):
        raise WorkflowError(f"branch '{name}' is not a safe branch name")
    return name


def load_named(name):
    """Workflow text by name: the user's own folder wins over the built-ins."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name): raise WorkflowError(f"'{name}' is not a workflow name")
    for d in (USER_WORKFLOWS, BUILTIN_WORKFLOWS):
        p = os.path.join(d, name + ".yaml")
        if os.path.isfile(p): return open(p).read()
    raise WorkflowError(f"no workflow named '{name}' (see workflow_list)")


def _verify_load(name: str) -> Mapping[str, Any] | None:
    """A child workflow's own document, for `verify.build` (ADR 0010 decision 1): found the way the engine
    finds a saved workflow (`load_named`: the person's copy first, then the shipped one), parsed as YAML.
    A name that cannot be found or does not parse gives None, so the model keeps that child closed instead
    of raising."""
    try:
        text = load_named(name)
    except WorkflowError:
        return None
    try:
        return parse(text)
    except WorkflowError:
        return None


def var_help(text):
    """{var: comment} of a workflow's text: the comment at the end of a var's line explains it
    (`brief: null   # what to build`)."""
    return {m.group(1): m.group(2).strip() for m in re.finditer(r"^  (\w+):[^#\n]*#\s*(.+)$", text, re.M)}


class _WorkflowDumper(yaml.SafeDumper):
    """Writes every string holding a newline as a literal block, so a prompt stays readable in the file."""


def _represent_str(dumper, data):
    return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="|" if "\n" in data else None)


_WorkflowDumper.add_representer(str, _represent_str)


def dump_workflow(doc, help_=None):
    """The workflow as YAML text: keys in the order of `doc`, a string holding a newline written as a literal block,
    long lines left unfolded, non-ASCII kept. Each top-level var named in `help_` gets `# <help>` at the end of its
    line, so `var_help` of the result reads the same help back."""
    text = yaml.dump(doc, Dumper=_WorkflowDumper, default_flow_style=False, allow_unicode=True, sort_keys=False, indent=2, width=10 ** 9)
    if not help_: return text
    out, in_vars = [], False
    for line in text.splitlines(True):
        if line.startswith("vars:"): in_vars = True
        elif in_vars and line[:1] not in (" ", "\n"): in_vars = False
        m = re.match(r"^  (\w+):", line)
        if in_vars and m and m.group(1) in help_ and "#" not in line:
            line = line.rstrip("\n") + "   # " + help_[m.group(1)] + "\n"
        out.append(line)
    return "".join(out)


def check_children(doc, name=None, depth=0, chain=()):
    """Check every `workflow` step's child before a run starts: the child exists and parses, the step's `vars` fit the
    child's declared vars, no workflow includes itself and nothing nests more than MAX_DEPTH deep. `depth` is how deep
    the workflow being checked already sits (0 for the run the user started); `chain` is the names above it, for the
    self-inclusion message. Raises one WorkflowError listing every problem found."""
    errs = []

    def walk(steps, name, depth, chain):
        for st in steps if isinstance(steps, list) else []:
            if not isinstance(st, dict): continue
            if "workflow" not in st:
                walk(st.get("steps"), name, depth, chain); continue   # a loop's inner steps sit at the same workflow depth
            x, sid = st["workflow"], st.get("id")
            if not isinstance(x, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", x): continue   # `validate` reported a bad name already
            path = " > ".join(str(p) for p in chain + (name, x))
            if x in chain or x == name:
                errs.append(f"workflow '{x}' includes itself: {path}"); continue
            if depth + 1 > MAX_DEPTH:
                errs.append(f"workflows are nested more than {MAX_DEPTH} deep: {path}"); continue
            try: text = load_named(x)
            except WorkflowError:
                errs.append(f"step '{sid}': no workflow named '{x}' (see workflow_list)"); continue
            try: child = validate(parse(text))
            except WorkflowError as e:
                errs.extend(f"workflow '{x}': {m}" for m in e.errors); continue
            given = st["vars"] if isinstance(st.get("vars"), dict) else {}
            declared = child.get("vars") or {}
            unknown = [k for k in given if k not in declared]
            if unknown: errs.append(f"step '{sid}': unknown vars: {', '.join(unknown)} (declared: {', '.join(declared) or 'none'})")
            missing = [k for k, v in declared.items() if v is None and not str(given.get(k, "")).strip()]
            if missing: errs.append(f"step '{sid}': missing required vars: {', '.join(missing)}")
            walk(child.get("steps"), x, depth + 1, chain + (name,))

    walk(doc.get("steps"), name, depth, chain)
    if errs: raise WorkflowError(errs)


def _house_files(project_dir: str | None) -> list[tuple[str, str]]:
    """Where house rules may live (ADR 0010 decision 6): the project's file first, when `project_dir` is
    given, then the machine's."""
    out = []
    if project_dir: out.append(("project", os.path.join(project_dir, ".delegate", "properties.yaml")))
    out.append(("machine", os.path.join(STATE, "properties.yaml")))
    return out


def _read_properties_file(path: str) -> list[dict]:
    """One house-rule file's own `properties:`-shaped list. A missing file gives nothing; a file that cannot
    be read as a YAML list of properties, or whose entries are not valid properties (checked the way `validate`
    checks a workflow's own `properties:`, via `verify.problems`), raises WorkflowError naming it."""
    if not os.path.isfile(path): return []
    try:
        data = yaml.safe_load(open(path)) or []
    except yaml.YAMLError as e:
        raise WorkflowError(f"{path}: YAML does not parse: {e}")
    if not isinstance(data, list):
        raise WorkflowError(f"{path}: must be a list of properties")
    probs = verify.problems(data)
    if probs:
        raise WorkflowError([f"{path}: {m}" for m in probs])
    return data


def house_properties(project_dir: str | None) -> list[dict]:
    """Every house rule that applies to a run (ADR 0010 decision 6): the project's `.delegate/properties.yaml`
    (when `project_dir` is given) and the machine's `<state folder>/properties.yaml`, combined. A missing file
    gives nothing; a file that cannot be read as a YAML list of properties raises WorkflowError naming it."""
    out = []
    for _, path in _house_files(project_dir):
        out.extend(_read_properties_file(path))
    return out


def verify_workflow(doc: Mapping[str, Any], project_dir: str | None = None) -> list[dict]:
    """Every property that applies to `doc` - its own `properties:` and every house rule - checked against its
    model (ADR 0010 decisions 2, 4 and 6), each finding as {"name", "text", "verdict", "path", "from"} with
    `from` one of `workflow`, `project` or `machine`. Raises WorkflowError if `doc`'s own `properties:` is badly
    written, checked the same way `validate` checks it (a house rule file is checked the same way by
    `_read_properties_file`, which raises first)."""
    props = doc.get("properties") or []
    probs = verify.problems(props)
    if probs: raise WorkflowError(probs)
    model = verify.build(doc, load=_verify_load)
    out = []
    for f in verify.check(model, verify.parse(props)):
        out.append({"name": f.name, "text": f.text, "verdict": f.verdict, "path": f.path, "from": "workflow"})
    for origin, path in _house_files(project_dir):
        for f in verify.check(model, verify.parse(_read_properties_file(path))):
            out.append({"name": f.name, "text": f.text, "verdict": f.verdict, "path": f.path, "from": origin})
    return out


def _house_refusals(doc: Mapping[str, Any], project_dir: str | None) -> list[str]:
    """Every house rule `doc` breaks (ADR 0010 decision 5), as the message a broken property gets in `validate`,
    ending in ` (house rule, <file>)` naming the file it came from. An empty list means every house rule holds."""
    model = verify.build(doc, load=_verify_load)
    errs = []
    for origin, path in _house_files(project_dir):
        for f in verify.check(model, verify.parse(_read_properties_file(path))):
            if f.verdict == "broken":
                errs.append(f"property '{f.name}' is broken: {f.text}. A run that breaks it: "
                            f"{' -> '.join(f.path)} (house rule, {path})")
    return errs


def named_path(name):
    """The file a saved workflow is read from (user folder first, then the shipped ones)."""
    for d in (USER_WORKFLOWS, BUILTIN_WORKFLOWS):
        p = os.path.join(d, name + ".yaml")
        if os.path.isfile(p): return p
    return None


def save_named(name, doc):
    """Write `doc` as the person's own copy of workflow `name` (<state>/workflows/<name>.yaml) and return its path;
    the copy wins over a shipped workflow of that name. The copy is checked the same way a run checks a workflow,
    and `doc` itself is kept as it was passed (validation fills things in on a copy). The help comments of the file
    this replaces are kept. Raises WorkflowError."""
    if not isinstance(doc, dict): raise WorkflowError("workflow must be a YAML mapping with `steps`")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name or ""): raise WorkflowError(f"'{name}' is not a workflow name")
    check = copy.deepcopy(doc)
    validate(check)
    check_children(check, name)
    path = named_path(name)
    help_ = var_help(open(path).read()) if path else None
    os.makedirs(USER_WORKFLOWS, exist_ok=True)
    dest = os.path.join(USER_WORKFLOWS, name + ".yaml")
    _atomic(dest, dump_workflow(doc, help_))
    app_log().info(f"save_named name={name} path={dest}")
    return dest


def reset_named(name):
    """Remove the person's copy of a workflow that also ships with the plugin, so the shipped one is used again.
    True when a copy was removed, False when there was none; a name with no shipped workflow raises WorkflowError."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name or ""): raise WorkflowError(f"'{name}' is not a workflow name")
    if not os.path.isfile(os.path.join(BUILTIN_WORKFLOWS, name + ".yaml")):
        raise WorkflowError(f"'{name}' has no shipped version to go back to")
    p = os.path.join(USER_WORKFLOWS, name + ".yaml")
    if not os.path.isfile(p): return False
    os.remove(p)
    app_log().info(f"reset_named name={name} path={p}")
    return True



def _no_workflow(name): return f'There is no saved workflow named "{name}".'


def set_workflow_group(name, group):
    """File a saved workflow under a group on the Workflows page; an empty group takes it out. A person's own workflow says so
    in its file (only the `group:` line changes); a shipped one is not edited, the choice is kept in the preferences."""
    import capabilities as capsmod
    path = named_path(name) if re.fullmatch(r"[A-Za-z0-9_-]+", name or "") else None
    if not path: return {"errors": [_no_workflow(name)]}
    group = _group_name(group) or ""
    if not path.startswith(USER_WORKFLOWS + os.sep):
        capsmod.set_workflow_group(name, group)
        return {"name": name, "group": group}
    text = re.sub(r"(?m)^group:.*\n?", "", open(path).read())
    if group:
        line = yaml.safe_dump({"group": group}, allow_unicode=True, width=1000)
        first = re.search(r"(?m)^(description|name):.*\n", text)
        at = first.end() if first else 0
        text = text[:at] + line + text[at:]
    try: validate(parse(text))
    except WorkflowError as e: return {"errors": e.errors}
    _atomic(path, text)
    return {"name": name, "group": group}


def rename_workflow(old, new):
    """Rename a person's own saved workflow: move its file, and take along what names it (the saved engine and model picks, its
    triggers, and other saved workflows that call it as a child). Refused in one plain line; nothing changes then."""
    import capabilities as capsmod
    old, new = str(old or "").strip(), str(new or "").strip()
    src = named_path(old) if re.fullmatch(r"[A-Za-z0-9_-]+", old) else None
    if not src: return {"errors": [_no_workflow(old)]}
    if os.path.isfile(os.path.join(BUILTIN_WORKFLOWS, old + ".yaml")):
        return {"errors": [f'"{old}" ships with the plugin, so it cannot be renamed. Only workflows you made yourself can.']}
    if not re.fullmatch(r"[A-Za-z0-9_-]+", new):
        return {"errors": [f'"{new}" is not a name that can be used. Use letters, numbers, - and _.']}
    if named_path(new): return {"errors": [f'A workflow named "{new}" already exists. Pick another name.']}
    quoted = re.escape(old)
    with _triggers_lock(wait=True):   # no trigger fires while the name and what hangs on it are moving
        text = re.sub(r"(?m)^(name:[ \t]*)([\"']?)" + quoted + r"\2(?=[ \t]*(#.*)?$)", lambda m: m.group(1) + new, open(src).read())
        _atomic(os.path.join(USER_WORKFLOWS, new + ".yaml"), text)
        os.remove(src)
        for f in os.listdir(USER_WORKFLOWS):
            if not f.endswith(".yaml"): continue
            p = os.path.join(USER_WORKFLOWS, f)
            before = open(p).read()
            after = re.sub(r"(\bworkflow:[ \t]*)([\"']?)" + quoted + r"\2(?![\w-])", lambda m: m.group(1) + new, before)
            if after != before: _atomic(p, after)
        saved = _read_triggers()
        moved = {(new + k[len(old):] if k.split("#")[0] == old else k): v for k, v in saved.items()}
        if list(moved) != list(saved): _write_triggers(moved)
        capsmod.rename_workflow(old, new)
    return {"name": new}

def _outline(steps, vars_):
    """Steps as the page shows them: id, what kind, which model (var defaults filled in), and the repeat count of a group."""
    out = []
    for st in steps if isinstance(steps, list) else []:
        if not isinstance(st, dict): continue
        kind = "group" if "loop" in st else "agent" if "agent" in st else "shell" if "shell" in st else "diff" if "diff" in st else "workflow" if "workflow" in st else "person" if "person" in st else "decision" if "decide" in st else "parallel" if "parallel" in st else "step"
        model = ""
        if kind == "agent" and isinstance(st["agent"], dict):
            model = str(st["agent"].get("model", ""))
            m = re.fullmatch(r"\{\{vars\.(\w+)\}\}", model)
            if m: model = str((vars_ or {}).get(m.group(1)) or model)
        out.append({"id": st.get("id", ""), "kind": kind, "model": model, "workflow": st.get("workflow", ""), "max": st.get("max"), "steps": _outline(st.get("steps") or st.get("parallel"), vars_)})
    return out


def list_named():
    import capabilities as capsmod
    out, chosen = {}, capsmod.workflow_groups()
    for src, d in (("builtin", BUILTIN_WORKFLOWS), ("user", USER_WORKFLOWS)):
        if not os.path.isdir(d): continue
        for f in sorted(os.listdir(d)):
            if not f.endswith(".yaml"): continue
            text = open(os.path.join(d, f)).read()
            try: doc = read_yaml(text) or {}
            except yaml.YAMLError: doc = {"description": "(does not parse)"}
            help_ = var_help(text)  # the comment after a var line explains it: `brief: null   # what to build`
            vars_ = doc.get("vars") or {}
            # a shipped workflow's file is not edited: the group the person picked for it is in the preferences
            group = (chosen.get(f[:-5]) if src == "builtin" else None) or _group_name(doc.get("group")) or ""
            out[f[:-5]] = {"name": f[:-5], "source": src, "file": os.path.join(d, f), "description": doc.get("description", ""), "vars": vars_, "group": group,
                           "help": help_, "outline": _outline(doc.get("steps"), vars_)}
    return list(out.values())


# ---------------------------------------------------------------- the run

def tree_of(folder):
    """A folder's files as a git tree object (tracked, changed and untracked; ignored files left out), without
    touching the real index. None when git gives no tree."""
    gd = subprocess.run(["git", "rev-parse", "--git-dir"], cwd=folder, capture_output=True, text=True, check=True).stdout.strip()
    gd = gd if os.path.isabs(gd) else os.path.join(folder, gd)
    fd, idx = tempfile.mkstemp()
    os.close(fd)
    try:
        if os.path.exists(os.path.join(gd, "index")):
            import shutil; shutil.copy(os.path.join(gd, "index"), idx)
        env = {**os.environ, "GIT_INDEX_FILE": idx}
        subprocess.run(["git", "add", "-A"], cwd=folder, env=env, capture_output=True)
        return subprocess.run(["git", "write-tree"], cwd=folder, env=env, capture_output=True, text=True).stdout.strip() or None
    finally: os.unlink(idx)


# Put in front of every agent prompt of a run that works in a copy of the folder it was started from (ADR 0002).
WORKSPACE_NOTE = """Workspace: you are in {work}. It is this run's own copy of {origin}, with the same files as that
folder had when the run started, uncommitted ones included. Do all your work here, with relative paths. A path
under {origin} in the instructions means the same path here. Never write under {origin}: the checks, the review
and the result of this run only see this folder. If `pwd` shows another folder, start every shell command with
`cd "{work}" &&`.

"""

# Put in front of every agent prompt of a workflow run (ADR 0003): this turn is the whole job, so nothing may be left
# running or left "for later". A question it cannot go on without reaches whoever started the run (ADR 0014, questions.py).
def _needs_you():
    """The rules of `skills/needs-you/SKILL.md`, as one paragraph: what every agent is told about asking the person."""
    with open(os.path.join(PLUGIN, "skills", "needs-you", "SKILL.md")) as f: body = f.read().split("---\n", 2)[2]
    return "\n".join(l for l in body.splitlines() if l.strip() and not l.startswith("#"))


# The mark (questions.MARK) stays inside a line there: an agent that repeats its instructions must not look like one that asks.
NEEDS_YOU = _needs_you()
TURN_CONTRACT = f"""Finish the work in this turn. Never end your turn while a command you started is still running: wait
for its output. Never leave work "for later". Decide small things yourself and go on.
{NEEDS_YOU}

"""

# Sent once, in the same session, when an `rw` agent step in a loop ends without changing any file (ADR 0003).
NUDGE_NO_CHANGES = "You ended your turn without changing any file. Do the work now, in this turn. If nothing needs to change, reply with a first line of exactly NO CHANGES NEEDED and say why."


def _atomic(path, data):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
    with os.fdopen(fd, "w") as f: f.write(data)
    os.replace(tmp, path)


def _release_browser(state):
    """Stop the Chrome a run owns (if any) and mark it closed in `state`. The one place a run's browser resources are
    freed, shared by a worker ending a workflow and by close_run, which any process may call. Returns
    (browser dict that was closed, error text or None)."""
    b = state.get("browser")
    if not b or b.get("closed"): return None, None
    err = None
    try:
        import browser
        browser.stop_run_browser(b)
    except Exception as ex:
        err = f"{type(ex).__name__}: {ex}"
    finally:
        b["closed"] = True
    return b, err


def _next_seq(d):
    """The next `seq` for a run's events.jsonl, so a process that did not open the run can still append in order."""
    try: return max(json.loads(l)["seq"] for l in open(os.path.join(d, "events.jsonl"))) + 1
    except (OSError, ValueError): return 1


def needs_workspace(step: Mapping[str, Any]) -> bool:
    """Whether `step` must run in this run's own workspace: an agent step talks to opencode through the generated
    config and the prepared agents, and a diff step reads the tree against `base_tree`, which only means anything
    once there is a workspace to compare against. Every other step kind runs wherever the run already is."""
    return "agent" in step or "diff" in step or "decide" in step or "parallel" in step


class Run:
    def __init__(self, run_id, resume=False):
        self.id = run_id
        self.resumed = resume
        self.dir = os.path.join(RUNS, run_id)
        self.req = json.load(open(os.path.join(self.dir, "request.json")))
        self.depth = self.req.get("depth", 0)      # how deep below the run the user started; a child carries its own depth in the request
        self.parent = self.req.get("parent")       # the parent run id, on a child run
        self.parent_step = self.req.get("parent_step")   # the parent's step that started this child
        self.doc = validate(parse(self.req["yaml"]))
        import capabilities
        self.caps = capabilities.resolve(self.req.get("capabilities"), self.doc.get("capabilities"), capabilities.load())
        self.gen_config = None
        self.vars = {k: v for k, v in (self.doc.get("vars") or {}).items()}
        self.vars.update(self.req.get("vars") or {})
        self.restart_from = None    # resume.json "from": the step/loop id a restart redoes from on; None for a plain resume
        self.step_notes = {}        # step id -> note added to its next prompt only (resume.json "notes")
        self.loop_rounds = {}       # step/loop id -> rounds a restart grants that loop, overriding its max
        if self.req.get("step_agents"): self._apply_agents(self.req["step_agents"])   # earlier restarts' agents, kept across resumes
        if self.req.get("step_models"): self._apply_models(self.req["step_models"])   # earlier restarts' models, kept across resumes (applied after: an explicit model wins)
        if self.req.get("step_engines"): self._apply_engines(self.req["step_engines"])   # and their engines
        self.origin = os.path.abspath(self.req.get("dir") or os.getcwd())
        self.root_origin = os.path.abspath(self.req.get("origin") or self.origin)   # the folder the top-most run was started from (a child carries it in `origin`)
        self.workdir, self.branch, self.wt_note = self.origin, None, None   # resolved by _ensure_workspace, once a step needs it (or at once, below, for a named `branch:`)
        self.vars.setdefault("dir", self.workdir)
        self._workspace_ready = False   # _ensure_workspace does its real work once per process; later calls are a no-op
        self.out = {}      # step id -> latest output
        self.status = {}   # step id -> latest status
        self.signal = {}   # step id -> latest signal
        self.seq = 0
        self.cost = 0.0
        self.tokens = 0    # fresh tokens (input + cache_write + output) this run's agent steps spent
        self.quota = 0.0   # subscription list price (quota spent), kept apart from the dollars OpenRouter steps spend
        self.quota_pct = None   # the same as a share of the plan's session, summed over the steps where it could be told
        self.sess_cost = {}  # session id -> cost already counted
        self.sess_tokens = {}  # session id -> fresh tokens already counted
        self.sessions = {}  # session name -> opencode session id
        self.child = None
        self.procs = set()      # every command running now: a parallel step has several at once (stop reaches them all)
        self.lock = threading.RLock()   # parallel children share the run's counters, events and state file
        self.child_run = None   # the child run a workflow step is waiting for, so `stop` can reach it
        self.stopping = False
        self.skipping = False   # stop this step only: the run goes on with the next one
        self.asking = set()     # the steps whose agent waits for an answer now (questions.py)
        self.retrying = 0       # turns waiting for their next try
        self.child_counted = {}   # child run id -> cost/quota/tokens already folded in, so a resumed child is counted once
        self._resumed_children = set()   # step ids whose recorded child this process already tried to resume
        self.base_tree = None
        self.log = app_log()
        self.state = {"run_id": run_id, "name": self.doc.get("name", ""), "kind": self.req.get("kind", "workflow"), "task": self.req.get("task"),
                      "status": "running", "dir": self.origin, "pid": os.getpid(),
                      # "worktree" and "branch" start out None: a run that never needs a workspace keeps them None,
                      # so run_state/list_runs/the dashboard show nothing for it; _ensure_workspace fills them in
                      # for real once a step needs one
                      "branch": None, "worktree": None,
                      "started": time.time(), "ended": None, "cost_usd": 0.0, "tokens": 0, "quota_usd": 0.0, "current": None, "error": None, "output": None, "capabilities": self.caps, "steps": []}
        self.state["parent"] = self.parent; self.state["parent_step"] = self.parent_step   # how the run list links a child to its parent
        if self.req.get("trigger"): self.state["trigger"] = self.req["trigger"]   # the trigger that started this run, and why
        self.index = {}    # step id -> state entry (one per step id, latest execution)
        self.state["steps"] = self._plan(self.doc["steps"])
        os.makedirs(os.path.join(self.dir, "steps"), exist_ok=True)
        # ADR 0010 decisions 5 and 6: one Watch over this run's own `properties:` plus its start folder's house
        # rules, combined - no properties at all (from either) means no Watch, and nothing below costs anything.
        props = list(self.doc.get("properties") or []) + house_properties(self.root_origin)
        self.watch = verify.Watch(verify.parse(props)) if props else None
        if resume:
            self._restore()   # feeds this Watch the saved trace, including whatever a parent had already given it
        elif self.watch is not None and self.req.get("trace"):
            self.watch.feed(self.req["trace"])   # a child: see what its parent had already done, before this run's own first step

    def _worktree(self):
        """Each run works in its own git worktree so runs never touch each other or the checkout: branch `delegate/<run id>`,
        or the workflow's own `branch:` when it names one. Returns (workdir, branch|None, note). Reused on resume. Not a git
        repo, `worktree: false` in the workflow, or git off on the Settings page: the folder itself — but a workflow that
        names a branch must get it or the run fails, so the note then says why and no fallback happens."""
        if self.req.get("worktree") is False: return self.origin, None, None   # a child works in its parent's folder, whatever the workflow file says
        try: named = branch_name(self.doc, self.req.get("vars") or {})
        except WorkflowError as e: return self.origin, None, "; ".join(e.errors)
        bad = lambda why: (self.origin, named, f"branch '{named}' could not be used: {why}")
        if self.doc.get("worktree") is False or not use_git():
            if named: return bad("git is switched off" if not use_git() else "`worktree: false` cannot be combined with `branch`")
            return self.origin, None, None
        try:
            top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=self.origin, capture_output=True, text=True, check=True).stdout.strip()
        except Exception:
            if named: return bad("not a git repo")
            return self.origin, None, "not a git repo: running in the folder itself"
        path, branch = os.path.join(WORKTREES, self.id), named or "delegate/" + self.id
        if not os.path.isdir(path):
            have = subprocess.run(["git", "rev-parse", "--verify", "-q", "refs/heads/" + branch], cwd=top, capture_output=True).returncode == 0
            cmd = ["git", "worktree", "add", path, branch] if have else ["git", "worktree", "add", "-b", branch, path, "HEAD"]   # branch exists: a resumed run or another run of the same workflow
            r = subprocess.run(cmd, cwd=top, capture_output=True, text=True)
            if r.returncode != 0:
                why = (r.stderr.strip().splitlines() or ["?"])[-1]
                if named: return bad(why)
                return self.origin, None, "worktree failed, running in the folder itself: " + why
            if not have: self._carry_over(top, path)
        rel = os.path.relpath(self.origin, os.path.realpath(top))
        return (path if rel in (".", "") or rel.startswith("..") else os.path.join(path, rel)), branch, None

    def _carry_over(self, top, path):
        """A new worktree holds the last commit; the person sees their folder. Make the worktree that folder: edited,
        new and deleted files (never ignored ones), as one commit of their own, so the run's commit holds only what
        the run did. A branch that already has work is never reset (see _worktree)."""
        try:
            tree = tree_of(top)
            head = subprocess.run(["git", "rev-parse", "HEAD^{tree}"], cwd=path, capture_output=True, text=True).stdout.strip()
            if not tree or tree == head: return
            git = ["git", "-c", "user.name=delegate", "-c", "user.email=delegate@localhost"]
            subprocess.run(git + ["read-tree", "-u", "--reset", tree], cwd=path, capture_output=True, check=True)
            subprocess.run(git + ["commit", "-q", "--no-verify", "-m", "uncommitted files of the start folder"], cwd=path, capture_output=True, check=True)
        except Exception as ex:
            self.wt_carry = f"the folder's uncommitted files could not be copied into the worktree: {type(ex).__name__}: {ex}"

    def _ensure_workspace(self):
        """Make this run's own workspace: the git worktree/branch decision (`_worktree`), the shared opencode
        config and the prepared agents - the moment a step first needs them (ADR 0002), once. Safe to call again:
        after the first real call it does nothing. A workflow that names `branch:` calls this at once, before its
        first step, so it keeps failing before that step when the branch cannot be had; every other run calls it
        from `run_step`, right before the first step that `needs_workspace`."""
        if self._workspace_ready: return
        self._workspace_ready = True
        self.workdir, self.branch, self.wt_note = self._worktree()
        self.vars["dir"] = self.workdir
        self.state["branch"] = self.branch
        self.state["worktree"] = self.workdir if self.branch else None
        if self.wt_note: self.event("warn", "worktree", self.wt_note)
        if getattr(self, "wt_carry", None): self.event("warn", "worktree", self.wt_carry)
        import capabilities
        self.gen_config = capabilities.write_generated()   # the config depends only on the global settings, never on this run
        self._ensure_agents()
        self._check_variants()   # right after ensure, before any step that needs this workspace actually runs
        self.event("info", "workspace", f"working in {self.workdir}" + (f", branch {self.branch}" if self.branch else ""))
        self.save()

    def _step_model(self, a, loop=None):
        """The model a step runs on: what the step says. An empty answer (a model var left empty) means the named
        agent's own model."""
        m = self.render(a["model"], loop)
        if not str(m).strip() and a.get("name"): m = (load_agents().get(a["name"]) or {}).get("model", "")
        return m

    def _step_engine(self, a, loop=None):
        """The engine a step runs on: what the step says, else its named agent's own engine, else "" (the default, OpenCode)."""
        e = str(self.render(a.get("engine") or "", loop)).strip()
        if not e and a.get("name"): e = (load_agents().get(a["name"]) or {}).get("engine") or ""
        return e

    def _apply_engines(self, picks):
        """Point the given step ids at another engine, in the doc and, once planned, in the state tree (see _apply_models)."""
        index = getattr(self, "index", None) or {}
        def walk(steps):
            for s in steps or []:
                if s.get("id") in picks and isinstance(s.get("agent"), dict):
                    s["agent"]["engine"] = picks[s["id"]]
                    if s["id"] in index: index[s["id"]]["engine"] = engines.name_of(picks[s["id"]])
                for c in s.get("parallel") or []:
                    qid = f"{s['id']}.{c['id']}"
                    if qid in picks and isinstance(c.get("agent"), dict):
                        c["agent"]["engine"] = picks[qid]
                        if qid in index: index[qid]["engine"] = engines.name_of(picks[qid])
                walk(s.get("steps"))
        walk(self.doc.get("steps"))

    def _apply_models(self, models):
        """Point the given step ids at a new model, in the doc (so the step itself picks it up next time it runs) and,
        once planned, in the state tree (so the dashboard shows it). `models` is {step id: model}."""
        index = getattr(self, "index", None) or {}
        def walk(steps):
            for s in steps or []:
                if s.get("id") in models and isinstance(s.get("agent"), dict):
                    s["agent"]["model"] = models[s["id"]]
                    if s["id"] in index: index[s["id"]]["model"] = self.render(models[s["id"]])
                for c in s.get("parallel") or []:
                    qid = f"{s['id']}.{c['id']}"
                    if qid in models and isinstance(c.get("agent"), dict):
                        c["agent"]["model"] = models[qid]
                        if qid in index: index[qid]["model"] = self.render(models[qid])
                walk(s.get("steps"))
        walk(self.doc.get("steps"))

    def _apply_agents(self, agents):
        """Point the given step ids at a new named agent: its model and tier (unless a model is also given in the same
        request, applied right after and so wins), in the doc and, once planned, in the state tree. `agents` is
        {step id: agent name}; an unknown name is skipped (the caller already refused it in words)."""
        defs = load_agents()
        index = getattr(self, "index", None) or {}
        def walk(steps):
            for s in steps or []:
                if s.get("id") in agents and isinstance(s.get("agent"), dict):
                    ag = defs.get(agents[s["id"]])
                    if ag:
                        s["agent"]["name"] = ag["name"]; s["agent"]["tier"] = ag["tier"]; s["agent"]["model"] = ag["model"]; s["agent"]["engine"] = ag.get("engine", "")
                        if s["id"] in index:
                            index[s["id"]]["agent"] = ag["name"]; index[s["id"]]["tier"] = ag["tier"]; index[s["id"]]["model"] = self.render(ag["model"])
                            index[s["id"]]["engine"] = engines.name_of(ag.get("engine"))
                for c in s.get("parallel") or []:
                    qid = f"{s['id']}.{c['id']}"
                    ag = defs.get(agents.get(qid)) if qid in agents and isinstance(c.get("agent"), dict) else None
                    if ag:
                        c["agent"]["name"] = ag["name"]; c["agent"]["tier"] = ag["tier"]; c["agent"]["model"] = ag["model"]; c["agent"]["engine"] = ag.get("engine", "")
                        if qid in index: index[qid]["agent"] = ag["name"]; index[qid]["tier"] = ag["tier"]; index[qid]["model"] = self.render(ag["model"]); index[qid]["engine"] = engines.name_of(ag.get("engine"))
                walk(s.get("steps"))
        walk(self.doc.get("steps"))

    def _contains_from(self, st):
        """Whether this top-level step is, or holds, the resume cursor `self.restart_from` (a loop id, or one of its
        inner step ids)."""
        if not self.restart_from: return False
        if st["id"] == self.restart_from: return True
        if "parallel" in st: return any(f"{st['id']}.{c['id']}" == self.restart_from for c in st["parallel"])
        return "loop" in st and any(s["id"] == self.restart_from for s in st.get("steps") or [])

    def _accept_loop_now(self, loop_id):
        """A resume request's `accept`: end the named loop as passed before the run goes on, whatever its reviewer said."""
        e = self.index.get(loop_id)
        if not e or e.get("type") != "loop": return
        e["status"] = "passed"; e["stopped_on"] = "accepted by the controller"
        self.status[loop_id] = "passed"
        self.event("warn", "loop.accepted", f"'{loop_id}' accepted by the controller", loop_id)

    def _read_resume_request(self):
        """`<run dir>/resume.json`, written by `restart_run` / `accept_loop`: read once, applied, then deleted. See
        docs/adr/0005 and the controller-tools plan for the keys."""
        path = os.path.join(self.dir, "resume.json")
        if not os.path.exists(path): return
        try: req = json.load(open(path))
        except (OSError, ValueError): req = {}
        try: os.remove(path)
        except OSError: pass
        self.event("info", "run.restart", "resume request: " + (", ".join(sorted(req)) or "(empty)"), request=req)
        frm = req.get("from")
        if frm: self.restart_from = frm
        agents = req.get("agents") or {}
        models = req.get("models") or {}
        picks = req.get("engines") or {}
        notes = req.get("notes") or {}
        vars_ = req.get("vars") or {}
        if notes: self.step_notes.update(notes)
        rounds = req.get("rounds")
        if rounds is not None and frm is not None: self.loop_rounds[frm] = rounds
        if agents:
            self._apply_agents(agents)   # before models: an explicit model in the same request still wins
            for k in agents: (self.req.get("step_engines") or {}).pop(k, None)   # the new agent brings its own engine
            persisted = dict(self.req.get("step_agents") or {}); persisted.update(agents)
            self.req["step_agents"] = persisted
        if models:
            self._apply_models(models)
            persisted = dict(self.req.get("step_models") or {}); persisted.update(models)
            self.req["step_models"] = persisted
        if picks:
            self._apply_engines(picks)   # after agents: an explicit engine in the same request wins, like a model
            persisted = dict(self.req.get("step_engines") or {}); persisted.update(picks)
            self.req["step_engines"] = persisted
        if vars_:
            self.vars.update(vars_)
            persisted = dict(self.req.get("vars") or {}); persisted.update(vars_)
            self.req["vars"] = persisted
        if agents or models or picks or vars_:
            _atomic(os.path.join(self.dir, "request.json"), json.dumps(self.req, indent=1))
        accept = req.get("accept")
        if accept: self._accept_loop_now(accept)

    def _restore(self):
        """Pick up a finished-or-failed run: keep what passed (status, outputs, cost, sessions), redo the rest."""
        prev = json.load(open(os.path.join(self.dir, "state.json")))
        def walk(items):
            for e in items:
                yield e
                yield from walk(e.get("steps", []))
        for old in walk(prev.get("steps", [])):
            cur = self.index.get(old["id"])
            if not cur: continue
            for k in ("status", "signal", "runs", "cost_usd", "tokens", "quota_usd", "quota_pct", "duration_s", "last_output_file", "session", "outcome", "error", "iteration", "stopped_on", "output_preview", "child_run", "workflow"):
                if k in old: cur[k] = old[k]
            if cur.get("last_output_file") and os.path.exists(cur["last_output_file"]):
                self.out[old["id"]] = open(cur["last_output_file"]).read().split("\n--- stderr ---\n")[0].strip()
            self.status[old["id"]] = cur["status"]
            if "signal" in cur: self.signal[old["id"]] = cur["signal"]
        self.cost = prev.get("cost_usd", 0.0); self.quota = prev.get("quota_usd", 0.0); self.quota_pct = prev.get("quota_pct"); self.sess_cost = prev.get("sess_cost", {})
        self.tokens = prev.get("tokens", 0); self.sess_tokens = prev.get("sess_tokens", {})
        self.child_counted = prev.get("child_counted") or {}
        if self.watch is not None: self.watch.feed(prev.get("trace") or [])   # the whole earlier trace, so a resumed run's Watch stands where it stood
        self.base_tree = prev.get("base_tree")
        if prev.get("branch") is not None:   # this run already made a workspace before: execute() reconnects to it at once, not at the next step that needs one
            self.state["branch"] = prev["branch"]; self.state["worktree"] = prev.get("worktree")
        if prev.get("branch_cursor") is not None:   # a run using `next:` jumps: pick up exactly where it stopped, not by list order
            self.state["branch_cursor"] = prev["branch_cursor"]
        if prev.get("browser") and not prev["browser"].get("closed"): self.state["browser"] = prev["browser"]   # the run still owns its Chrome across a resume
        self.state["started"] = prev.get("started", self.state["started"])
        try: self.seq = max(json.loads(l)["seq"] for l in open(os.path.join(self.dir, "events.jsonl")))
        except (OSError, ValueError): pass
        try: os.remove(os.path.join(self.dir, "pause"))   # resume always clears a hold, whether or not it asked for one
        except OSError: pass
        self._read_resume_request()

    def _plan(self, steps):
        from steps import kinds_of
        out = []
        for st in steps:
            e = {"id": st["id"], "type": next(iter([*kinds_of(st), *(["loop"] if "loop" in st else [])])), "status": "pending", "runs": 0, "cost_usd": 0.0}
            if e["type"] == "agent":
                e["model"] = self._step_model(st["agent"]); e["tier"] = st["agent"].get("tier", "ro")
                e["engine"] = engines.name_of(self._step_engine(st["agent"]))
                e["agent"] = st["agent"].get("name") or ""
                e["capabilities"] = list(self.caps.get("enabled") or [])
            if e["type"] == "decision": e["model"] = self.render(st.get("model") or default_task_model()); e["tier"] = "ro"; e["engine"] = engines.name_of(self.render(st.get("engine") or ""))
            if e["type"] == "workflow": e["workflow"] = st["workflow"]
            if e["type"] == "parallel":
                e["min_ok"] = st.get("min_ok", len(st["parallel"]))
                e["steps"] = self._plan([{**c, "id": f"{st['id']}.{c['id']}"} for c in st["parallel"]])
            if e["type"] == "loop": e["max"] = st.get("max", MAX_ITER); e["iteration"] = 0; e["steps"] = self._plan(st["steps"])
            self.index[st["id"]] = e
            out.append(e)
        return out

    def take_answer(self, sid: str) -> dict | None:
        """The answer a person gave to step `sid` (`<run dir>/answers/<sid>.json`), or None. It is renamed to
        `<sid>.<n>.used.json` by `_use_answer` once the step's end is saved, so a crash or a stop before that keeps it
        for the next try, and a second visit to the step waits for an answer of its own."""
        path = os.path.join(self.dir, "answers", f"{sid}.json")
        if not os.path.exists(path): return None
        with open(path) as f: answer = json.load(f)
        self.event("info", "step.answered", f"answered '{answer['signal']}' by {answer.get('by')}", sid, signal=answer["signal"], by=answer.get("by"))
        self.state.pop("waiting", None)
        return answer

    def _use_answer(self, sid: str) -> None:
        """The person step `sid` has ended and that is saved: its answer is used, renamed `<sid>.<n>.used.json`."""
        path = os.path.join(self.dir, "answers", f"{sid}.json")
        if not os.path.exists(path): return
        used = [n for n in os.listdir(os.path.dirname(path)) if n.startswith(f"{sid}.") and n.endswith(".used.json")]
        os.rename(path, os.path.join(os.path.dirname(path), f"{sid}.{len(used) + 1}.used.json"))

    @staticmethod
    def _person_open(e) -> bool:
        """A person step whose start is in the trace and whose end is not: it waits, or a stop or a crash came
        between its answer and its end. Entering it again is not a new start."""
        return e.get("type") == "person" and e.get("status") in ("waiting", "running", "stopped")

    def ask(self, sid: str, question: str, show: str, signals: list[str]) -> None:
        """Record what a waiting run asks, for the page and `answer_run` to read, and save."""
        self.state["waiting"] = {"step": sid, "question": question, "show": show, "signals": list(signals), "since": time.time()}
        self.save()

    # -- logging: events.jsonl for the model reading progress, delegate.log for diagnosis
    def event(self, level, event, msg, step=None, **fields):
        with self.lock:
            self.seq += 1
            seq = self.seq
        rec = {"seq": seq, "ts": round(time.time(), 3), "level": level, "event": event, "step": step, "msg": msg, **fields}
        with open(os.path.join(self.dir, "events.jsonl"), "a") as f: f.write(json.dumps(rec) + "\n")
        getattr(self.log, {"warn": "warning"}.get(level, level))(f"run={self.id} event={event} step={step} {msg} {json.dumps(fields) if fields else ''}")

    def save(self):
        for attempt in range(5):   # a parallel child may add a key to its entry while this one is written out
            try: return self._save_once()
            except RuntimeError:
                if attempt == 4: raise
                time.sleep(0.01)

    def _save_once(self):
        with self.lock:
            self.state["cost_usd"] = round(self.cost, 6); self.state["tokens"] = self.tokens; self.state["sess_tokens"] = self.sess_tokens; self.state["quota_usd"] = round(self.quota, 6); self.state["quota_pct"] = self.quota_pct; self.state["sess_cost"] = self.sess_cost; self.state["base_tree"] = self.base_tree; self.state["child_counted"] = self.child_counted
            if self.watch is not None:   # ADR 0010 decision 5: how each property stands, and the trace a resume or a parent can replay
                self.state["properties"] = self.watch.status(); self.state["trace"] = self.watch.events
            _atomic(os.path.join(self.dir, "state.json"), json.dumps(self.state, indent=1))

    # -- templating
    def render(self, text, loop=None):
        def sub(m):
            r = m.group(1).split(".")
            try:
                if r[0] == "vars": return str(self.vars.get(r[1], ""))
                if r[0] == "steps" and len(r) == 4: return {"output": self.out, "signal": self.signal}.get(r[3], self.status).get(f"{r[1]}.{r[2]}", "")   # a parallel step's child
                if r[0] == "steps": return {"output": self.out, "signal": self.signal}.get(r[2], self.status).get(r[1], "")
                if r[0] == "loop": return str((loop or {}).get(r[1], ""))
                if r[0] == "run": return {"id": self.id, "dir": self.dir, "diff": os.path.join(self.dir, "diff.patch"), "origin": self.root_origin}[r[1]]
            except (IndexError, KeyError):
                pass
            self.event("warn", "template", f"unresolved reference {{{{{m.group(1)}}}}} rendered empty")
            return ""
        return TEMPLATE.sub(sub, text)

    # -- step execution
    def env(self):
        """Environment for shell steps: values are passed as variables, so quotes and newlines in model output cannot break a command.
        VAR_<name> (workflow vars), STEP_<id>_OUTPUT / STEP_<id>_STATUS (latest), RUN_ID, RUN_DIR, RUN_DIFF, RUN_ORIGIN, AGENTS_SH,
        DELEGATE_PYTHON and DELEGATE_ENGINE (this engine, for steps that call it, e.g. `swarm`)."""
        k = lambda x: re.sub(r"\W", "_", x)
        import capabilities
        e = {**os.environ, "RUN_ID": self.id, "RUN_DIR": self.dir, "RUN_DIFF": os.path.join(self.dir, "diff.patch"), "RUN_ORIGIN": self.root_origin, "AGENTS_SH": AGENTS_SH,
             "DELEGATE_PYTHON": sys.executable, "DELEGATE_ENGINE": os.path.abspath(__file__),
             "DELEGATE_OPENCODE_CONFIG": self.gen_config or capabilities.generated_path(),
             "DELEGATE_PROPOSALS": os.path.join(STATE, "proposals")}
        e.update({f"VAR_{k(n)}": str(v) for n, v in self.vars.items()})
        e.update({f"STEP_{k(n)}_OUTPUT": v for n, v in self.out.items()})
        e.update({f"STEP_{k(n)}_STATUS": v for n, v in self.status.items()})
        return e

    # -- capabilities: the generated config, the service check, and the agent browser
    def _ensure_agents(self):
        """Point the opencode service at the generated config before the first agent step. The service restarts only when
        no session is active, so a variant may not be loaded yet; _check_variants fails the run plainly when it is not."""
        self.event("info", "agents.ensure", "checking the agents service config")
        code, out, err = self.sh([AGENTS_SH, "ensure"], self.workdir, 120)
        if code != 0:
            tail = (err or "").strip().splitlines()
            self.event("warn", "agents.ensure", f"agents.sh ensure exited {code}" + (f": {tail[-1]}" if tail else ""))

    def _needed_agents(self):
        """The variant agents this run's agent steps need (empty when nothing is enabled and no named agent of this
        run's steps asks for tools of its own)."""
        import capabilities
        enabled = self.caps.get("enabled") or []
        out = []
        def walk(steps):
            for st in steps:
                if not isinstance(st, dict): continue
                if isinstance(st.get("agent"), dict):
                    role = self.render(st["agent"].get("name", "")) or None
                    tools = (load_agents().get(role) or {}).get("tools") or [] if role else []
                    full = sorted(set(enabled) | set(tools))
                    if full:
                        a = capabilities.agent_name(self.render(st["agent"].get("tier", "ro")), full, role=role)
                        if a not in out: out.append(a)
                for key in ("steps", "parallel"):
                    if isinstance(st.get(key), list): walk(st[key])
        walk(self.doc.get("steps") or [])
        return out

    def _check_variants(self):
        """Fail the run plainly when a needed variant is not loaded yet, instead of running with the wrong tools."""
        import capabilities
        for a in self._needed_agents():
            if not capabilities.variant_loaded(a):
                raise StepFailed(self.doc["steps"][0]["id"], CAPS_NOT_APPLIED)

    def _browser_ready(self, cwd):
        """Make Chrome usable for a browser step working in `cwd`. `delegate` and `delegate:<name>` start a Chrome of this
        run's own (own profile folder, port and window; the port is kept in the run's state); the user's own profile is
        never launched here (browser-use attaches itself). A run that already has a browser reuses it; a resumed worker
        checks the one it read from state is still alive and, when it is not, starts it again on the same profile.
        Returns (ok, fix)."""
        import browser
        profile = self.caps.get("profile") or "delegate"
        if profile != "delegate" and not profile.startswith("delegate:"):
            r = browser.own_profile_ready()
            return bool(r.get("ok")), r.get("fix") or "the browser profile is not ready"
        b, restart = self.state.get("browser"), False
        if b and not b.get("closed"):
            if b["dir"] != os.path.realpath(cwd):
                return False, f"this run's browser belongs to {b['dir']}; browser steps of one run must work in the same folder"
            if not self.resumed or browser.run_browser_alive(b):
                if self.resumed: self.event("info", "browser.adopt", "using the Chrome this run already has")
                return True, ""   # a browser this worker started itself is alive; only a resumed worker must check the one it read from state
            restart = True
        try:
            self.state["browser"] = browser.start_run_browser(self.id, profile, cwd, f"{self.doc.get('name') or 'delegate'} {self.id}")
        except browser.BrowserError as e:
            return False, str(e)
        w = self.caps.get("window")
        if w: self.state["browser"]["window"] = browser.place_window(self.state["browser"]["pid"], w["slot"], w["of"])   # tiled beside the other runs' windows
        if restart:
            self.event("info", "browser.restart", "Chrome was closed; started again on the same profile (logins are kept, open pages are not)")
        else:
            self.event("info", "browser.start", f"own Chrome started on port {self.state['browser']['port']}, profile {self.state['browser']['profile_dir']}")
        self.save()
        return True, ""

    def _close_browser(self):
        """Run is over: close this run's Chrome and remove its profile folder (a kept `delegate:<name>` profile stays)."""
        b, err = _release_browser(self.state)
        if not b: return
        if err: self.event("warn", "browser.close", err)
        else: self.event("info", "browser.closed", "Chrome closed; " + ("the kept profile stays" if b.get("persistent") else "its profile folder was removed"))

    def _finish_browser(self):
        """A workflow closes its Chrome at the run's end, as today. A task does not: the worker hands the DevTools pipe to
        a keeper process so Chrome stays as this turn left it for the task's next turn."""
        b = self.state.get("browser")
        if not b or b.get("closed"): return
        if self.state.get("kind") != "task":
            self._close_browser()
            return
        try:
            import browser
            browser.keep_alive(b.get("pid"))
            self.event("info", "browser.kept", "Chrome stays open for the next turn")
        except Exception as ex: self.event("warn", "browser.keep", f"{type(ex).__name__}: {ex}")

    def _notify(self, msg):
        """Queue a bridge message for the extension; agent_tab messages are also kept in run state (engine.agent_tabs)."""
        try:
            import bridge
            bridge.notify(msg)
        except Exception as ex:
            self.event("debug", "bridge", f"could not queue bridge message {msg.get('type')}: {ex}")
        if msg.get("type") == "agent_tab":
            self.state.setdefault("agent_tabs", []).append(msg)
            self.save()

    def sh(self, cmd, cwd, timeout):
        p = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True, stdin=subprocess.DEVNULL, env=self.env())
        self.child = p; self.procs.add(p)
        try:
            out, err = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL); out, err = p.communicate()
            return 124, out or "", (err or "") + f"\n[timeout after {timeout}s]"
        finally:
            self.procs.discard(p)
            self.child = next(iter(self.procs), None)
        return p.returncode, out, err

    def turn(self, cmd, cwd, timeout, sid):
        """`sh` for an agent's turn (`cmd` ends with the prompt file): one that failed for a technical reason is tried again
        in the same chat after a wait, all tries inside the step's one time limit. The errors of every try are returned: the
        last figures in them are the session's totals."""
        deadline, errs = time.time() + timeout, []
        for wait in (*RETRY_WAITS, None):
            code, out, err = self.sh(cmd, cwd, max(1, deadline - time.time()))
            errs.append(err)
            why = (plain(err).strip().splitlines() or [""])[-1][:300]
            if code in (0, 124) or wait is None or not TECHNICAL.search(why) or time.time() + wait >= deadline: break
            with self.lock:
                self.index[sid]["retries"] = self.index[sid].get("retries", 0) + 1
                self.retrying += 1
            self.event("warn", "step.retry", f"{why}; trying again in {wait}s", sid)
            self.save()
            until = time.time() + wait
            while time.time() < until and not (self.stopping or self.skipping): time.sleep(min(1, wait))
            with self.lock: self.retrying -= 1
            if self.stopping or self.skipping: break
            if len(errs) == 1:
                with open(cmd[-1]) as f: again = TRY_AGAIN + f.read()
                cmd = [*cmd[:-1], cmd[-1][:-3] + ".again.md"]
                with open(cmd[-1], "w") as f: f.write(again)
        return code, out, "\n".join(e for e in errs if e)

    def _wait_child(self, child, sid, timeout):
        """Wait for a child run to end: return its final state and whether the step timed out. While waiting, ask the
        child to stop at every look once the run is stopping or this step is being skipped (a child still `starting`
        refuses a stop, so keep asking). A new and a resumed child both wait here."""
        import questions
        deadline, timed_out, cst = time.time() + timeout, False, {}
        while True:
            cst = run_state(child)
            if cst.get("status") not in ("starting", "running"): break
            if self.stopping or self.skipping or timed_out: stop_run(child)
            elif questions.open_questions(child, cst): deadline += CHILD_POLL   # waiting for an answer is not the child's work time
            elif time.time() > deadline:
                timed_out = True
                self.event("warn", "step.timeout", f"child {child} still running after {timeout}s; stopping it", sid)
            time.sleep(CHILD_POLL)
        return cst, timed_out

    def _resume_child(self, sid, e, loop):
        """A resumed run that reaches a workflow step it did not pass picks up the child it recorded when that child
        failed, stopped or crashed and lets it run on. A loop round, or a step already handled in this process, starts a
        new child; so does a child that cannot be resumed. Returns the child run id, or None to start a new one."""
        if not self.resumed or loop is not None or sid in self._resumed_children: return None
        self._resumed_children.add(sid)
        child = e.get("child_run")
        if not child or run_state(child).get("status") not in ("failed", "stopped", "crashed"): return None
        try:
            if resume_run(child).get("resumed"): return child
        except Exception as ex: self.event("warn", "step.resume", f"could not resume child {child}: {ex}", sid)
        return None

    def _watch_fail(self, sid, name, why):
        """A property this run's `Watch` names as broken, `why` either "would be" (before the step) or "was"
        (after it): fails the run the way `run_step`/`run_loop` fail on any other broken step (ADR 0010
        decision 5)."""
        msg = f"property '{name}' {why} broken by step '{sid}'"
        e = self.index.get(sid)
        if e is not None: e["status"] = "failed"; e["error"] = msg
        self.status[sid] = "failed"
        self.event("error", "property.broken", msg, sid)
        self.save()
        raise StepFailed(sid, msg)

    def _watch_before(self, sid, tags):
        """Right before `sid` is run: ask this run's `Watch`, if it has one. A name back means the step is left
        unrun and the run fails (ADR 0010 decision 5)."""
        if self.watch is None: return
        broken = self.watch.before(sid, tags)
        if broken is not None: self._watch_fail(sid, broken, "would be")

    def _watch_after(self, sid, signal):
        """Right after `sid` has ended with `signal`: feed this run's `Watch`, if it has one. A name back fails
        the run the same way (ADR 0010 decision 5)."""
        if self.watch is None: return
        broken = self.watch.after(sid, signal)
        if broken is not None: self._watch_fail(sid, broken, "was")

    def _merge_child_trace(self, sid, child, given):
        """A `workflow` step's child has ended: fold the events it added beyond the `given` events this run's
        own `Watch` already had when it started the child into this run's `Watch`, step ids prefixed `<sid>/`
        (tags as they are), before this step's own end event is fed (ADR 0010 decision 5). `feed`, not
        `before`/`after`: what the child did is not judged again here - its own `Watch` already judged it."""
        if self.watch is None or not child: return
        added = (run_state(child).get("trace") or [])[given:]
        if not added: return
        self.watch.feed([[n if n.startswith("#") else f"{sid}/{n}" for n in names] for names in added])

    def run_step(self, st, loop=None):
        import steps
        sid, e = st["id"], self.index[st["id"]]
        kind = e["type"]
        if os.path.exists(os.path.join(self.dir, "pause")): raise Paused(sid)
        if self.stopping: raise Stopped()
        answered_again = self._person_open(e)   # entered again after an answer (or a stop or crash): its start is already in the trace
        if not answered_again: self._watch_before(sid, st.get("tags") or [])
        if needs_workspace(st): self._ensure_workspace()
        if not answered_again: e["runs"] += 1
        e["status"] = "running"; e["started"] = time.time(); self.state["current"] = sid
        n = e["runs"]
        self.event("info", "step.start", f"{kind} step started" + (f" (iteration {loop['i']}/{loop['max']})" if loop else ""), sid, run=n, type=kind)
        self.save()
        t0 = time.time()
        given = len(self.watch.events) if self.watch is not None else 0   # this run's own Watch, before the step runs: what a child it starts (if any) is given
        try:
            result = steps.find(st)().run(self, st, loop)
            data = result.data or {}
            ok = result.signal != "failed"
            e["signal"] = result.signal; self.signal[sid] = result.signal
            out, err = result.text, data.get("err", "")
            code = data.get("code", 0 if ok else 1)
            cost, session, model = data.get("cost", 0.0), data.get("session"), data.get("model", "")
            if self.stopping:
                e["status"] = "stopped"; self.status[sid] = "stopped"
                self.event("warn", "step.stopped", "interrupted by a stop request", sid); self.save()
                raise Stopped()
            skipped, self.skipping = self.skipping, False
            if not ok and not out.strip(): out = ""
            text = out.strip()
            of = os.path.join(self.dir, "steps", f"{self.seq:03d}-{sid}.out")
            open(of, "w").write(out + ("\n--- stderr ---\n" + err if err.strip() else ""))
            self.out[sid] = text
            e["status"] = "stopped" if skipped else "passed" if ok else "failed"; self.status[sid] = e["status"]
            self.charge(e, cost, model)
            e["last_output_file"] = of; e["duration_s"] = round(time.time() - t0, 1)
            e["output_preview"] = text[:300]
            if skipped: ok = True; self.event("warn", "step.stopped", "this step was stopped; the run goes on", sid)
            if not ok: e["error"] = (plain(err).strip().splitlines() or [f"exit {code}"])[-1][:300]
            self.event("info" if ok else "error", "step.end", f"{e['status']} in {e['duration_s']}s, ${cost:.4f}" + ("" if ok else f": {e['error']}"), sid, run=n, exit=code, cost_usd=round(cost, 6), output_file=of, output_chars=len(text), session=session, outcome=e.get("outcome"))
            self.save()
            if kind == "person": self._use_answer(sid)   # only now: a crash before this keeps the answer for the next try
            if kind == "workflow": self._merge_child_trace(sid, e.get("child_run"), given)
            self._watch_after(sid, e["signal"])
            if kind == "agent" and e["status"] == "passed": self._remember(sid, st["agent"], text)
            if not ok and st.get("on_error", "stop") == "stop":
                raise StepFailed(sid, e.get("error", f"exit {code}"))
        except (Stopped, StepFailed): raise
        except Waiting as w:
            e["status"] = "waiting"; self.status[sid] = "waiting"
            self.event("info", "step.waiting", (self.state.get("waiting") or {}).get("question", ""), w.step)
            self.save()
            raise
        except Exception as ex:
            e["status"] = "failed"; e["error"] = str(ex); self.status[sid] = "failed"; e["signal"] = "failed"; self.signal[sid] = "failed"
            self.event("error", "step.crash", f"{type(ex).__name__}: {ex}", sid, traceback=traceback.format_exc())
            self.save()
            raise StepFailed(sid, str(ex))

    def charge(self, e, cost, model):
        """Add one step's cost to its entry `e` and to the run: a subscription model spends quota (its list price is
        not money), any other model spends dollars."""
        with self.lock:
            if subscription_model(model, e.get("engine")):
                e["quota_usd"] = round(e.get("quota_usd", 0.0) + cost, 6); self.quota += cost
                share = quota_share(cost) if cost else None
                if share is not None:
                    e["quota_pct"] = round((e.get("quota_pct") or 0) + share, 2); self.quota_pct = round((self.quota_pct or 0) + share, 2)
            else:
                e["cost_usd"] = round(e["cost_usd"] + cost, 6); self.cost += cost

    def _remember(self, sid, a, text):
        """REMEMBER / REMEMBER(project) lines of a passed agent step's output, appended to the named agent's memory
        (ADR: at most 5 per turn, a kind the agent's `memory` does not allow is dropped with a warn event)."""
        name = a.get("name")
        if not name: return
        memory = (load_agents().get(name) or {}).get("memory", "none")
        if memory == "none": return
        counts = {"agent": 0, "project": 0}
        for m in list(REMEMBER_RE.finditer(text))[:5]:
            scope, fact = ("project" if m.group(1) else "agent"), m.group(2).strip()
            if not fact: continue
            if memory != "both" and memory != scope:
                self.event("warn", "agent.memory.refused", f"'{name}' may not keep {scope} memory; a REMEMBER line was dropped", sid)
                continue
            pdir = self.root_origin if scope == "project" else None
            if _append_memory_line(_memory_path(name, scope, pdir), fact, pdir):
                counts[scope] += 1
        total = counts["agent"] + counts["project"]
        if total:
            scope = "+".join(k for k in ("agent", "project") if counts[k])
            self.event("info", "agent.remembered", f"remembered {total} line(s)", sid, scope=scope)

    def snapshot(self):
        """The working tree as a git tree object (tracked, changed and untracked), without touching the real index."""
        try: return tree_of(self.workdir)
        except Exception as ex:
            self.event("debug", "snapshot", f"no git snapshot: {ex}")
            return None

    def diff(self):
        if not self.base_tree: return 1, "", "workdir is not a git repo, no diff available"
        now = self.snapshot()
        p = subprocess.run(["git", "diff", self.base_tree, now], cwd=self.workdir, capture_output=True, text=True)
        path = os.path.join(self.dir, "diff.patch"); open(path, "w").write(p.stdout)
        stat = subprocess.run(["git", "diff", "--shortstat", self.base_tree, now], cwd=self.workdir, capture_output=True, text=True).stdout.strip()
        return 0, (f"{path}\n{stat}" if p.stdout else f"{path}\n(no changes since the run started)"), ""

    def _loop_resume_plan(self, st):
        """How this loop goes on, worked out before the first round of this execute() call:
        (start_i, mx, keep) - the round to start at, the last round allowed, and the inner step ids (a prefix of
        `st["steps"]`) that are kept from before instead of run again in that first round. (1, max, []) is a plain
        fresh run (not resumed, already passed but redone because an earlier step was restarted, or never reached)."""
        sid, e = st["id"], self.index[st["id"]]
        base_max = st.get("max", MAX_ITER)
        inner_ids = [s["id"] for s in st["steps"]]
        if self.resumed and self._contains_from(st):
            cursor = self.restart_from if self.restart_from in inner_ids else inner_ids[0]
            start_i = max(e.get("iteration") or 0, 1)
            keep = []
            for sid2 in inner_ids:
                if sid2 == cursor: break
                keep.append(sid2)
            rounds = self.loop_rounds.get(self.restart_from) or self.loop_rounds.get(sid)
            if rounds: mx = start_i + rounds - 1
            elif e["status"] == "exhausted": mx = start_i + base_max - 1
            else: mx = base_max
            return start_i, mx, keep
        if self.resumed and e["status"] not in ("passed", "pending", "skipped"):
            if e["status"] == "exhausted":
                start_i = (e.get("iteration") or 0) + 1
                return start_i, start_i + base_max - 1, []
            start_i = max(e.get("iteration") or 0, 1)
            keep = []
            for s in st["steps"]:
                ie = self.index[s["id"]]
                if ie.get("status") == "passed" and ie.get("runs", 0) >= start_i: keep.append(s["id"])
                else: break
            return start_i, base_max, keep
        return 1, base_max, []

    def run_loop(self, st):
        sid = st["id"]; e = self.index[sid]; u = st["until"]
        self._watch_before(sid, st.get("tags") or [])
        start_i, mx, keep = self._loop_resume_plan(st)
        e["status"] = "running"; e["runs"] = e.get("runs", 0) + 1
        rx = re.compile(u["matches"], re.M)
        i = start_i
        while i <= mx:
            e["iteration"] = i; loop = {"i": i, "max": mx}
            self.event("info", "loop.iter", f"iteration {i}/{mx}", sid, iteration=i)
            self.save()
            if i == start_i and keep and len(keep) == len(st["steps"]):
                pass   # every inner step of this round had already passed: nothing to run, only `until` to check
            else:
                for inner in st["steps"]:
                    if i == start_i and inner["id"] in keep:
                        self.event("info", "step.skip", "already passed, kept", inner["id"]); continue
                    self.run_step(inner, loop)
            if rx.search(self.out.get(u["step"], "")):
                e["status"] = "passed"; e["stopped_on"] = f"matched on iteration {i}"; e["signal"] = "done"; self.signal[sid] = "done"
                self.event("info", "loop.done", f"`{u['step']}` matched /{u['matches']}/ on iteration {i}", sid); self.save()
                self._watch_after(sid, "done"); return
            i += 1
        e["status"] = "exhausted"; self.status[sid] = "exhausted"
        msg = f"no match for /{u['matches']}/ in `{u['step']}` after {mx} iterations"
        self.event("warn" if st.get("on_exhausted") == "continue" else "error", "loop.exhausted", msg, sid, iterations=mx)
        self.save()
        if st.get("on_exhausted", "fail") == "fail": raise StepFailed(sid, msg)
        e["signal"] = "done"; self.signal[sid] = "done"   # `on_exhausted: continue`: the run goes on, so a `next:` on this step follows its "done" entry
        self._watch_after(sid, "done")

    def _run_steps(self, steps):
        """Run the top-level steps, in order or by jump, and return the id of the last one actually run (for
        `output`'s default). No top-level step declares `signals` or `next`: the plain list order, unchanged
        from before this feature existed. Otherwise `_run_branches` follows each step's `next:` map."""
        if self.state["kind"] != "task" and any("signals" in st or "next" in st for st in steps):
            return self._run_branches(steps)
        last = steps[-1]["id"] if steps else None   # a resumed task runs its last turn and no other: earlier turns stay as they ended
        redo_from_here = False   # set once we reach the top-level step/loop that holds a restart's `from` cursor
        # a run that waited for a person goes on from that step: the steps before it stay as they ended, whatever that was
        held = next((st["id"] for st in steps if self.resumed and not self.restart_from and self._person_open(self.index[st["id"]])), None)
        for st in steps:
            sid = st["id"]
            if held:
                if sid != held:
                    self.event("info", "step.skip", "before the step that waited for a person, kept as it ended", sid); continue
                held = None
            if self.resumed and self.state["kind"] == "task":
                if sid != last:
                    self.event("info", "step.skip", "earlier turn, kept as it ended", sid); continue
            elif self.resumed and not redo_from_here and not self._contains_from(st) and self.index[sid]["status"] == "passed":
                self.event("info", "step.skip", "already passed, kept", sid); continue
            if self._contains_from(st): redo_from_here = True   # this step and everything after it is redone, passed or not
            if "loop" in st: self.run_loop(st)
            else: self.run_step(st)
        return last

    def _run_branches(self, steps):
        """Follow `next:` between top-level steps instead of the plain list order (signals.py / ADR: branches and
        arrows). Starts at the step this run stopped at (`branch_cursor`) when resuming, so a jump is never
        replayed from the top; starts at the first step otherwise. After a step runs, its recorded signal
        (`self.index[id]["signal"]`, set by `run_step`/`run_loop`) picks the next step through that step's own
        `next` map, or the step that follows it in the list when the signal has no entry there - `failed` with
        no entry still fails the run, exactly as before `next` existed. The target `end` stops the run as
        passed. A step reached more than 20 times fails the run before running it again."""
        order = [st["id"] for st in steps]
        by_id = {st["id"]: st for st in steps}
        cur = self.state.get("branch_cursor")
        if self.resumed and self.restart_from:   # a restart goes back to the top-level step that holds its `from`, not where the run stopped
            cur = next((st["id"] for st in steps if self._contains_from(st)), cur)
        if not self.resumed or cur not in by_id:
            cur = order[0] if order else None
        visits, last = {}, None
        while cur is not None:
            st = by_id[cur]
            visits[cur] = visits.get(cur, 0) + 1
            if visits[cur] > 20: raise StepFailed(cur, f"step '{cur}' ran 20 times")
            self.state["branch_cursor"] = cur; self.save()
            if "loop" in st: self.run_loop(st)
            else: self.run_step(st)
            last = cur
            sig = self.index[cur].get("signal", "done")
            target = (st.get("next") or {}).get(sig)
            if target is None:
                i = order.index(cur)
                cur = order[i + 1] if i + 1 < len(order) else None
            elif target == "end":
                cur = None
            else:
                cur = target
        return last

    def execute(self):
        signal.signal(signal.SIGTERM, lambda *_: self.stop())
        signal.signal(signal.SIGUSR1, lambda *_: self.stop_step())
        try:
            import browser
            browser.sweep()   # pick up the profile folders no run owns any more; a failure here must never stop the run
        except Exception as ex:
            self.event("warn", "browser.sweep", f"{type(ex).__name__}: {ex}")
        # a workflow that names `branch:`, or a child explicitly started with its own worktree (the wave runner's
        # tasks: isolation is the point, whatever their steps are), needs its workspace from the start. A resumed
        # run that already made one reconnects to it now too. Every other run makes one only once a step needs it
        # (run_step). This must happen before the base_tree snapshot below: made this early, `diff` compares
        # against the workspace, as it always did; made later, it compares against the start folder, so a `diff`
        # step also sees what the run's own earlier steps wrote there.
        if self.doc.get("branch") or self.req.get("worktree") is True or (self.resumed and self.state.get("branch") is not None):
            self._ensure_workspace()
        if not self.resumed:
            self.base_tree = self.snapshot()
        if not self.resumed:
            self.event("info", "run.start", f"workflow '{self.state['name']}' started in {self.workdir}" + (f" (worktree of {self.origin}, branch {self.branch})" if self.branch else ""), vars={k: str(v)[:200] for k, v in self.vars.items()}, pid=os.getpid())
        else:
            self.event("info", "run.resume", f"resuming; passed steps are kept: {[i for i, e in self.index.items() if e['status'] == 'passed']}", pid=os.getpid())
        self.save()
        try:
            if self.doc.get("branch") and self.wt_note:   # a named branch the run could not get: fail before the first step, never in the folder itself
                raise StepFailed(self.doc["steps"][0]["id"], self.wt_note)
            steps = self.doc["steps"]
            last_id = self._run_steps(steps)
            owed = self.watch.owed() if self.watch is not None else []   # ADR 0010 decision 5: a passed run still owes a liveness property
            if owed:
                msg = f"property '{owed[0]}' is still owed at the end"
                self.event("error", "property.broken", msg)
                self.state["status"] = "failed"; self.state["error"] = msg
            else:
                self.state["status"] = "passed"
                out = self.doc.get("output")
                self.state["output"] = self.render(out) if out else self.out.get(last_id, "")
        except Stopped:
            self.state["status"] = "stopped"
            self.event("warn", "run.stopped", "stopped on request")
        except Paused as p:
            self.state["status"] = "stopped"; self.state["paused"] = True
            self.event("warn", "run.paused", f"paused before step '{p.step}'")
        except Waiting as w:
            self.state["status"] = "waiting"
            self.event("info", "run.waiting", f"waiting for a person at step '{w.step}'")
        except StepFailed as f:
            self.state["status"] = "failed"; self.state["error"] = f"step '{f.step}': {f.msg}"
            self.event("error", "run.failed", self.state["error"], f.step)
        except Exception as ex:
            self.state["status"] = "failed"; self.state["error"] = f"{type(ex).__name__}: {ex}"
            self.event("error", "run.crash", self.state["error"], traceback=traceback.format_exc())
        self.state["ended"] = time.time(); self.state["current"] = None
        for e in self.index.values():
            if e["status"] == "running": e["status"] = "stopped"   # a "waiting" step keeps its status
            elif e["status"] == "pending" and self.state["status"] != "waiting": e["status"] = "skipped"   # a run that waits for an answer still goes on to them
        self.event("info", "run.end", f"{self.state['status']} in {round(self.state['ended'] - self.state['started'], 1)}s, ${self.cost:.4f}", cost_usd=round(self.cost, 6))
        self._finish_browser()
        self._retire_worktree()
        self.save()
        self._notify({"type": "run_ended", "run_id": self.id})
        if self.state["status"] == "waiting" and self.req.get("callback"):   # saved first: the answer may come at once
            import questions
            w = self.state.get("waiting") or {}
            questions.post(self.req["callback"], {"event": "question", "kind": "person", "run_id": self.id, "workflow": self.doc.get("name", ""), "step": w.get("step"), "question": w.get("question"),
                                                  "show": w.get("show"), "signals": w.get("signals"),
                                                  "answer_with": {"post": "/wf/answer", "body": {"id": self.id, "signal": "<one of signals>", "note": "<optional>"}}}, self)

    def _retire_worktree(self):
        """Run is over: commit whatever the agents left on branch delegate/<run id>, then delete the temp worktree. The branch keeps the work."""
        if not self.branch or not os.path.isdir(self.workdir) or os.path.realpath(self.workdir) == os.path.realpath(self.origin): return
        path = os.path.join(WORKTREES, self.id)
        if not os.path.isdir(path): return
        try:
            git = ["git", "-c", "user.name=delegate", "-c", "user.email=delegate@localhost"]
            subprocess.run(git + ["add", "-A"], cwd=path, capture_output=True)
            subprocess.run(git + ["commit", "-q", "-m", f"delegate run {self.id}", "--no-verify"], cwd=path, capture_output=True)
            r = subprocess.run(["git", "worktree", "remove", "--force", path], cwd=path, capture_output=True, text=True)
            if r.returncode == 0: self.event("info", "worktree.removed", f"temp worktree removed; work is on branch {self.branch}")
            else: self.event("warn", "worktree.remove", (r.stderr.strip().splitlines() or ["?"])[-1])
        except Exception as ex: self.event("warn", "worktree.remove", f"{type(ex).__name__}: {ex}")

    def stop(self):
        self.stopping = True
        self.event("warn", "run.stop", "stop requested")
        for p in list(self.procs):
            try: os.killpg(p.pid, signal.SIGTERM)
            except ProcessLookupError: pass
        if self.child_run:
            try: stop_run(self.child_run)
            except Exception: pass
        for sid in self.sessions.values():
            subprocess.run([AGENTS_SH, "stop", sid], capture_output=True, timeout=20)


    def stop_step(self):
        """End the step running now and go on with the next: its command is ended and its agent interrupted. What it
        wrote so far is its output. Nothing happens between steps."""
        if self.procs or self.asking:
            self.skipping = True
            for p in list(self.procs):
                try: os.killpg(p.pid, signal.SIGTERM)
                except ProcessLookupError: pass
            cur = self.index.get(self.state.get("current")) or {}
            for e in [cur, *cur.get("steps", [])]:   # a parallel step: every child's agent
                if e.get("session") and e.get("status") == "running": subprocess.run([AGENTS_SH, "stop", e["session"]], capture_output=True, timeout=20)
        elif self.child_run:   # a workflow step: stop the child it waits for; the wait loop then ends the step as stopped
            self.skipping = True
            stop_run(self.child_run)
        elif self.retrying: self.skipping = True   # between two tries of a turn: the next one does not start


class Stopped(Exception): pass


class Paused(Exception):
    """A `pause` file sat in the run dir when a step was about to start."""
    def __init__(self, step): self.step = step; super().__init__(step)


# `Waiting` lives in steps/base.py, not here: a run's own process executes this file as `__main__`, so a class
# defined here and raised by a step through `import engine` would be a different class, and `except Waiting`
# would never match it (the step would end as a crash).
from steps.base import Waiting  # noqa: E402


class StepFailed(Exception):
    def __init__(self, step, msg): self.step, self.msg = step, msg; super().__init__(f"{step}: {msg}")


def _group_name(text):
    """A group as it is stored: a few plain words on one line, or None for no group."""
    return " ".join(str(text or "").split())[:60] or None


def new_run(yaml_text, vars_, workdir, file=None, capabilities=None, kind="workflow", task=None, title=None, extra=None, group=None):
    run_id = time.strftime("%Y%m%d-%H%M%S") + "-" + os.urandom(2).hex()
    d = os.path.join(RUNS, run_id); os.makedirs(d)
    req = {"yaml": yaml_text, "file": file, "vars": vars_ or {}, "dir": workdir, "created": time.time(), "capabilities": capabilities,
           "kind": kind, "task": task, "title": (str(title).strip()[:80] or None) if title else None, "group": _group_name(group)}
    req.update(extra or {})   # the parent, depth and folder a child run carries
    json.dump(req, open(os.path.join(d, "request.json"), "w"), indent=1)
    return run_id


# ---------------------------------------------------------------- shared by the MCP server and the dashboard

def run_dir(run_id):
    if not re.fullmatch(r"[0-9A-Za-z-]+", run_id or "") or not os.path.isdir(os.path.join(RUNS, run_id)):
        raise ValueError(f"unknown run_id '{run_id}'")
    return os.path.join(RUNS, run_id)


def run_state(run_id):
    """state.json of a run, with a run whose process vanished reported as crashed instead of running forever."""
    d = run_dir(run_id)
    try: st = json.load(open(os.path.join(d, "state.json")))
    except (OSError, ValueError):
        st = {"run_id": run_id, "status": "starting", "steps": []}
        try:  # no state yet: fine for a moment, but if the engine process already died it crashed before starting
            os.kill(int(open(os.path.join(d, "engine.pid")).read()), 0)
        except (ProcessLookupError, ValueError):
            tail = open(os.path.join(d, "engine.out")).read()[-600:] if os.path.exists(os.path.join(d, "engine.out")) else ""
            st = {"run_id": run_id, "status": "crashed", "error": "engine died before starting: " + (tail.strip().splitlines() or ["no output"])[-1], "steps": []}
        except OSError: pass
    if st.get("status") == "running" and st.get("pid"):
        try: os.kill(st["pid"], 0)
        except ProcessLookupError: st["status"] = "crashed"; st["error"] = "engine process is gone; see delegate.log"
        except PermissionError: pass
    return st


def close_run(run_id):
    """The one place a run's resources are released, working from `state.json` alone so any process (the pane, the
    dashboard) can call it. Refuses a run that is running. Closes the run's Chrome if it has one, marks it closed,
    writes `state.json` atomically and appends a `browser.closed` event. Returns `{"closed": True}`, else
    `{"closed": False, "errors": [...]}`."""
    d = run_dir(run_id)
    st = run_state(run_id)
    if st.get("status") == "running":
        return {"closed": False, "errors": [f"run {run_id} is running; stop it before closing"]}
    b, err = _release_browser(st)
    if b:
        if err: app_log().warning(f"close_run run={run_id} browser close failed: {err}")
        _atomic(os.path.join(d, "state.json"), json.dumps(st, indent=1))
        rec = {"seq": _next_seq(d), "ts": round(time.time(), 3), "level": "info", "event": "browser.closed", "step": None,
               "msg": "Chrome closed; " + ("the kept profile stays" if b.get("persistent") else "its profile folder was removed")}
        with open(os.path.join(d, "events.jsonl"), "a") as f: f.write(json.dumps(rec) + "\n")
    app_log().info(f"close_run run={run_id} closed={bool(b)}")
    return {"closed": True}


def browser_holder(port):
    """The open run whose state says it owns the Chrome on `port`, so a busy port can name who holds it:
    {"run_id", "name"} of the newest such run, else None. Reads the newest 50 run folders, no process needed."""
    try: ids = sorted(os.listdir(RUNS), reverse=True)[:50]
    except OSError: return None
    for rid in ids:
        try: state = json.load(open(os.path.join(RUNS, rid, "state.json"))) or {}
        except (OSError, ValueError): continue
        b = state.get("browser") or {}
        if b.get("port") != port or b.get("closed"): continue
        try: req = json.load(open(os.path.join(RUNS, rid, "request.json"))) or {}
        except (OSError, ValueError): req = {}
        import cards
        name = (req.get("title") or "").strip() or cards.short_name(req.get("task") or "") or rid
        return {"run_id": rid, "name": name}
    return None


def _spawn(run_id, verb, workdir):
    d = os.path.join(RUNS, run_id)
    p = subprocess.Popen([sys.executable, os.path.join(HERE, "engine.py"), verb, run_id], cwd=workdir, start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=open(os.path.join(d, "engine.out"), "a"), stderr=subprocess.STDOUT)
    open(os.path.join(d, "engine.pid"), "w").write(str(p.pid))
    return p.pid


def apply_step_models(doc, picks, given=None, engine_picks=None):
    """Put the models (and engines, `engine_picks`) picked on the dashboard into a workflow's agent steps: a step's own pick,
    else the workflow's default ("*"). A step whose model comes from a var the caller filled in for this run keeps that model:
    what a run is told wins over the default model. An engine pick applies either way. Returns how many steps changed."""
    engine_picks = engine_picks or {}
    n = 0
    def walk(steps, parent=""):
        nonlocal n
        for st in steps or []:
            sid = parent + str(st.get("id"))   # a parallel child is picked as "<parallel step>.<child>"
            a, pick = st.get("agent"), picks.get(sid) or picks.get("*")
            eng = engine_picks.get(sid) or engine_picks.get("*")
            if isinstance(a, dict) and (pick or eng):
                m = re.fullmatch(r"\{\{\s*vars\.(\w+)\s*\}\}", str(a.get("model") or ""))
                if m and str((given or {}).get(m.group(1), "")).strip(): pick = None
                if pick: a["model"] = pick
                if eng: a["engine"] = eng
                if pick or eng: n += 1
            walk(st.get("steps")); walk(st.get("parallel"), sid + ".")
    walk(doc.get("steps"))
    return n


def _filled_refusal(doc, vars_):
    """The plain line that says why an agent step's engine cannot run the model a var gives it for this run, or "". A model that
    is a single var is known once the run is told its vars (a blank one falls back to the agent's own model, checked when saved)."""
    declared, defs = doc.get("vars") or {}, load_agents()
    for st in _walk_steps(doc.get("steps")):
        a = st.get("agent")
        if not isinstance(a, dict) or not a.get("engine"): continue
        m = re.fullmatch(r"\{\{\s*vars\.(\w+)\s*\}\}", str(a.get("model") or ""))
        if not m: continue
        model = str((vars_ or {}).get(m.group(1)) or declared.get(m.group(1)) or "").strip() or (defs.get(a.get("name") or "") or {}).get("model")
        why = _engine_refusal(a["engine"], model)
        if why: return why
    return ""


def check_step_picks(doc, picks, engine_picks):
    """The plain line that says why the dashboard's picks cannot run, or "": the picks are put into a copy of the workflow, and
    every agent step that then names an engine is asked whether that engine can run its model. A model that comes from a var is
    only known when the run starts, and is checked then, by the launcher."""
    doc = copy.deepcopy(doc)
    apply_step_models(doc, picks, None, engine_picks)
    return _pair_refusal(doc)


def _pair_refusal(doc):
    """The plain line for the first agent step of `doc` whose engine cannot run its model, or ""."""
    defs = load_agents()
    for st in _walk_steps(doc.get("steps")):
        a = st.get("agent")
        if not isinstance(a, dict): continue
        ag = defs.get(a.get("name") or "") or {}
        why = _engine_refusal(a.get("engine") or ag.get("engine"), a.get("model") or ag.get("model"))
        if why: return why
    return ""


def _parent_trace(run_id):
    """The parent's current trace (ADR 0010 decision 5: what its `Watch` had already seen, for a child's own
    `Watch` to be fed first), or None when there is nothing to give - no `Watch` there, or (a test's own
    stand-in parent id) no such run at all."""
    try: return run_state(run_id).get("trace")
    except ValueError: return None


def start_run(workflow, vars_=None, workdir=None, capabilities=None, title=None, parent=None, trigger=None, engine=None, model=None, group=None, callback=None):
    """Start a saved workflow by name. Returns {"started": True, run_id...} or {"started": False, "errors": [...]}.
    `capabilities` is this run's own parameter: {name: enabled|disabled}; it is refused when it turns on a capability
    that is not set up. `parent` is {"run_id", "step", "depth", "origin", "own_worktree"} when a workflow step or the
    wave runner starts this as a child: the child sits one level deeper and carries the top run's start folder. It works
    in the parent's folder (no worktree) unless `own_worktree` is set: then it makes its own worktree on branch
    `delegate/<child id>`, branched from the HEAD of the folder it is started in (the wave runner's tasks).
    `trigger` is {"workflow", "index", "kind", "reason"} when a trigger starts this run; it is kept in the run's state.
    `engine` and `model` are the pick made where the run is started: the default of its agent steps for this run only. They win over
    the saved picks and over models filled in as vars; a pair the engine cannot run is refused in one plain line.
    `callback` is an http address on this computer that gets each question of the run (questions.py); a child has its parent's."""
    import capabilities as capsmod
    import questions
    log = app_log()
    try:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", (workflow or "").strip()):
            raise WorkflowError("`workflow` must be the name of a saved workflow (see workflow_list); inline YAML is not accepted")
        if parent and not callback:
            try: callback = json.load(open(os.path.join(RUNS, parent["run_id"], "request.json"))).get("callback")
            except (OSError, ValueError): pass
        if callback and questions.callback_error(callback): raise WorkflowError(questions.callback_error(callback))
        depth = parent["depth"] + 1 if parent else 0
        if depth > MAX_DEPTH: raise WorkflowError(f"workflows are nested more than {MAX_DEPTH} deep")
        text = load_named(workflow.strip())
        doc = validate(parse(text))
        check_children(doc, workflow.strip(), depth=depth)   # every child the run would start exists and fits, before anything starts
        wd = os.path.abspath(workdir or os.getcwd())
        if not os.path.isdir(wd): raise WorkflowError(f"dir '{wd}' does not exist")
        if parent is not None and any("person" in s for s in _walk_steps(doc.get("steps"))):
            raise WorkflowError("a person step in a child workflow is not supported yet")
        if parent is None:   # a child's model already sits inside its parent's; only the top run is checked here
            house_errs = _house_refusals(doc, wd)
            if house_errs: raise WorkflowError(house_errs)
        declared = doc.get("vars") or {}
        unknown = [k for k in (vars_ or {}) if k not in declared]
        if unknown: raise WorkflowError(f"unknown vars: {', '.join(unknown)} (declared: {', '.join(declared) or 'none'})")
        missing = [k for k, v in declared.items() if v is None and not str((vars_ or {}).get(k, "")).strip()]
        if missing: raise WorkflowError(f"missing required vars: {', '.join(missing)}")
        branch_name(doc, vars_)   # refuse an unusable branch name before anything starts
        caps_cfg = capsmod.load()
        capsmod.resolve(capabilities, doc.get("capabilities"), caps_cfg)
        avail = capsmod.servers(caps_cfg)
        for s in _walk_steps(doc.get("steps")):
            ag_name = s.get("agent", {}).get("name") if isinstance(s.get("agent"), dict) else None
            if not ag_name: continue
            for tool in (load_agents().get(ag_name) or {}).get("tools") or []:
                if tool not in avail:
                    raise WorkflowError(f"agent '{ag_name}' needs '{tool}', which is not set up")
        picks, given = ({"*": model}, None) if model else (capsmod.step_models(workflow.strip()), vars_)   # a pick made here is not held back by a filled var
        if apply_step_models(doc, picks, given, {"*": engine} if engine else capsmod.step_engines(workflow.strip())): text = yaml.safe_dump(doc, sort_keys=False)
        why = (_pair_refusal(doc) if engine or model else "") or _filled_refusal(doc, vars_)
        if why: raise WorkflowError([why])
    except WorkflowError as e:
        log.warning(f"start_run rejected: {e.errors}")
        return {"started": False, "errors": e.errors}
    except capsmod.CapsError as e:
        log.warning(f"start_run rejected: {e}")
        return {"started": False, "errors": [str(e)]}
    rid = new_run(text, {k: v for k, v in (vars_ or {}).items() if str(v).strip() != ""}, wd, named_path(workflow.strip()), capabilities=capabilities, title=title, group=group,
                  extra={**({"parent": parent["run_id"], "parent_step": parent["step"], "depth": depth, "origin": parent.get("origin"),
                            "worktree": bool(parent.get("own_worktree")),
                            "trace": _parent_trace(parent["run_id"])} if parent else {}), **({"trigger": trigger} if trigger else {}), **({"callback": callback} if callback else {})})   # own_worktree: the child branches from the folder it starts in, not the parent's
    pid = _spawn(rid, "run", wd)
    log.info(f"start_run run={rid} workflow={workflow} dir={wd} pid={pid}")
    d = os.path.join(RUNS, rid)
    return {"started": True, "run_id": rid, "workflow": workflow, "run_dir": d, "log": os.path.join(d, "events.jsonl"),
            "ui": ui_url("workflows", rid) if ensure_ui() else None, "dashboard": ui_url("workflows"),
            "next": "poll workflow_status(run_id); read workflow_logs(run_id, since=<last seq>) for what happened"}


def resume_run(run_id):
    """Rerun a failed, stopped or crashed run: steps that passed are kept, the rest run again. The run reads as
    running under its new process at once, so a parent run that resumed it as its child waits for it instead of reading
    its old end, and still sees it crash if that process dies before it writes a state of its own."""
    st = run_state(run_id)
    # a passed run only resumes when a restart/accept request is waiting for it (resume.json): otherwise there is nothing to redo
    has_request = os.path.exists(os.path.join(run_dir(run_id), "resume.json"))
    if st["status"] == "waiting":   # a waiting run goes on only with the answer of its waiting step
        step = (st.get("waiting") or {}).get("step")
        if not (step and os.path.exists(os.path.join(run_dir(run_id), "answers", f"{step}.json"))):
            return {"resumed": False, "errors": ["run is waiting for a person; answer it with workflow_answer"]}
    elif st["status"] not in ("failed", "stopped", "crashed") and not (st["status"] == "passed" and has_request):
        return {"resumed": False, "errors": [f"run is {st['status']}; only failed, stopped or crashed runs can be resumed"]}
    req = json.load(open(os.path.join(run_dir(run_id), "request.json")))
    pid = _spawn(run_id, "resume", req["dir"])
    try: os.remove(os.path.join(run_dir(run_id), "pause"))
    except OSError: pass
    new_state = {**st, "status": "running", "pid": pid, "ended": None, "error": None}
    new_state.pop("paused", None)
    _atomic(os.path.join(run_dir(run_id), "state.json"), json.dumps(new_state, indent=1))
    app_log().info(f"resume_run run={run_id} pid={pid}")
    return {"resumed": True, "run_id": run_id}


def auto_resumed(run_id: str) -> int:
    """How often a run was started again after its process died. A file of its own: the restarted run writes state.json anew."""
    try: return int(open(os.path.join(run_dir(run_id), "auto_resumed")).read())
    except (OSError, ValueError): return 0


def recover_crashed() -> list[str]:
    """Start again the runs whose own process died in the last hour (a crash, a restarted computer), each at most
    AUTO_RESUMES times. A child run is left to its parent. Returns the ids. Called by the dashboard's tick."""
    back = []
    with _triggers_lock(wait=False) as mine:   # two dashboards never start the same run
        if not mine or not os.path.isdir(RUNS): return back
        for rid in os.listdir(RUNS):
            path = os.path.join(RUNS, rid, "state.json")
            try:
                if time.time() - os.path.getmtime(path) > 3600: continue
                st = run_state(rid)
            except (OSError, ValueError): continue
            n = auto_resumed(rid)
            if st.get("status") != "crashed" or st.get("parent") or n >= AUTO_RESUMES or not os.path.exists(path): continue
            if os.path.exists(os.path.join(RUNS, rid, "pause")): continue   # a person is holding it
            _atomic(os.path.join(RUNS, rid, "auto_resumed"), str(n + 1))
            if not resume_run(rid).get("resumed"): continue
            app_log().info(f"recover_crashed run={rid} time={n + 1}"); back.append(rid)
    return back


def answer_run(run_id: str, signal: str, note: str | None = None, by: str | None = None) -> dict:
    """Give a waiting run its answer: `signal` is one of the buttons of its person step, `note` is read by later steps
    as that step's output. The run starts again from the step. Returns {"answered": True, "run_id", "step", "signal"},
    or {"answered": False, "errors": [...]}."""
    st = run_state(run_id)
    waiting = st.get("waiting") or {}
    if st["status"] != "waiting" or not waiting.get("step"):
        return {"answered": False, "errors": [f"run is {st['status']}; only a waiting run can be answered"]}
    if signal not in waiting["signals"]:
        return {"answered": False, "errors": [f"'{signal}' is not one of this step's answers ({', '.join(waiting['signals'])})"]}
    d = os.path.join(run_dir(run_id), "answers"); os.makedirs(d, exist_ok=True)
    path = os.path.join(d, f"{waiting['step']}.json")
    try: fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)   # exclusive: of two answers at once, one wins
    except FileExistsError: return {"answered": False, "errors": [f"step '{waiting['step']}' is already answered; the run goes on with that answer"]}
    with os.fdopen(fd, "w") as f: f.write(json.dumps({"signal": signal, "note": note, "by": by or "someone", "at": time.time()}, indent=1))
    res = resume_run(run_id)
    if not res.get("resumed"):
        try: os.remove(path)   # not taken: the next answer may try again
        except OSError: pass
        return {"answered": False, "errors": res.get("errors") or ["could not resume"]}
    app_log().info(f"answer_run run={run_id} step={waiting['step']} signal={signal}")
    return {"answered": True, "run_id": run_id, "step": waiting["step"], "signal": signal}


TRIGGERS_FILE = os.path.join(STATE, "triggers.json")   # {"<workflow>#<n>": {"on", "spec", "memory", "runs", "refused"}}, per machine
TRIGGER_CHANGED = "changed since it was switched on; switch it on again"


@contextlib.contextmanager
def _triggers_lock(wait: bool):
    """Hold the lock of `triggers.json` (a flock on a file next to it): yields True, or False at once when `wait` is
    false and another holds it. `fire_due` and `set_trigger` read and write the file only inside it."""
    os.makedirs(os.path.dirname(TRIGGERS_FILE), exist_ok=True)
    with open(TRIGGERS_FILE + ".lock", "a") as f:   # closing the file lets the lock go
        try: fcntl.flock(f, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False; return
        yield True


def _trigger_print(spec: Mapping) -> str:
    """What a trigger is: its kind and that kind's value. Its switch and memory belong to this, not to its position."""
    from triggers import find as find_trigger
    kind = find_trigger(spec).kind
    return json.dumps({kind: spec[kind]}, sort_keys=True)


def _trigger_changed(entry: dict, spec: Mapping, now: datetime) -> bool:
    """When an "on" entry was switched on for another trigger than the one now at its position (edited, moved), switch
    it off, forget its memory and say why in `refused`. True when it did."""
    if not entry.get("on") or entry.get("spec") == _trigger_print(spec): return False
    entry.update(on=False, memory={}, refused={"at": now.timestamp(), "errors": [TRIGGER_CHANGED]})
    return True


def _read_triggers() -> dict:
    """The saved trigger state; a missing or broken file reads as empty."""
    try: data = json.load(open(TRIGGERS_FILE))
    except (OSError, ValueError): return {}
    return data if isinstance(data, dict) else {}


def _write_triggers(saved: dict) -> None:
    os.makedirs(os.path.dirname(TRIGGERS_FILE), exist_ok=True)
    _atomic(TRIGGERS_FILE, json.dumps(saved, indent=1))


def _trigger_specs() -> list[tuple[str, int, dict]]:
    """(workflow, index from 1, spec) of every trigger of every saved workflow that validates."""
    out = []
    for w in list_named():
        try: doc = validate(parse(open(w["file"]).read()))
        except (OSError, WorkflowError): continue
        out.extend((w["name"], n, spec) for n, spec in enumerate(doc.get("triggers") or [], 1))
    return out


def list_triggers() -> list[dict]:
    """One dict per trigger of every saved workflow: workflow, index (from 1), kind, text (when it fires, in words), dir,
    on, last_run (a run id or None) and refused ({"at", "errors"} or None)."""
    from triggers import find as find_trigger
    saved = _read_triggers()
    out = []
    for wf, n, spec in _trigger_specs():
        cls = find_trigger(spec)
        entry = dict(saved.get(f"{wf}#{n}") or {})
        _trigger_changed(entry, spec, datetime.now())   # shown as off here; `fire_due` saves it so
        out.append({"workflow": wf, "index": n, "kind": cls.kind, "text": cls(spec).text(), "dir": spec["dir"], "on": bool(entry.get("on")),
                    "last_run": (entry.get("runs") or [None])[-1], "refused": entry.get("refused")})
    return out


def set_trigger(workflow: str, index: int, on: bool) -> dict:
    """Switch one trigger on or off. Switching on clears its memory and its last refusal, so nothing from before is
    made up for, and ties the switch to the trigger as it is now written."""
    spec = next((s for wf, n, s in _trigger_specs() if wf == workflow and n == index), None)
    if spec is None:
        return {"ok": False, "error": f"no trigger {index} in a saved workflow named '{workflow}'"}
    with _triggers_lock(wait=True):
        saved = _read_triggers()
        entry = saved.setdefault(f"{workflow}#{index}", {"on": False, "memory": {}, "runs": [], "refused": None})
        entry.update(on=bool(on), spec=_trigger_print(spec))
        if on: entry.update(memory={}, refused=None)
        _write_triggers(saved)
    return {"ok": True, "workflow": workflow, "index": index, "on": bool(on)}


def _trigger_step(wf: str, n: int, spec: dict, entry: dict, now: datetime, save) -> list[dict]:
    """Start the runs one trigger has due; one result dict per request. Stores the started runs and any refusal or
    skip in `entry`. `save()` writes the trigger file: called once the memory says what is asked for, before any start."""
    from triggers import find as find_trigger
    trigger = find_trigger(spec)(spec)
    going = []
    for rid in entry["runs"]:
        try:
            if run_state(rid)["status"] in ("starting", "running", "waiting"): going.append(rid)
        except ValueError: pass   # the run's folder is gone
    reqs = trigger.due(now, entry["memory"], max(0, trigger.at_once - len(going)))
    save()   # a crash from here on loses a start at worst, never makes one twice
    results = []
    for req in reqs:
        if req.skipped:
            entry["refused"] = {"at": now.timestamp(), "errors": [f"skipped: an earlier run is still going ({(going or entry['runs'] or ['?'])[-1]})"]}
            continue
        res = start_run(wf, {**(spec.get("vars") or {}), **req.vars}, os.path.expanduser(spec["dir"]), title=f"{wf} ({req.reason})",
                        trigger={"workflow": wf, "index": n, "kind": trigger.kind, "reason": req.reason})
        base = {"workflow": wf, "index": n, "reason": req.reason, "started": bool(res.get("started"))}
        if res.get("started"):
            entry["runs"] = (entry["runs"] + [res["run_id"]])[-20:]; entry["refused"] = None
            results.append({**base, "run_id": res["run_id"]})
        else:
            trigger.refused(entry["memory"], req, now)
            entry["refused"] = {"at": now.timestamp(), "errors": res.get("errors") or ["refused"]}
            results.append({**base, "errors": entry["refused"]["errors"]})
    return results


def fire_due(now: datetime | None = None) -> list[dict]:
    """Start the runs every trigger that is on has due (a later task calls this every 30 seconds). A refusal is stored on
    the trigger and never raises; a trigger that raises is stored as refused and the others still fire. Returns one
    {"workflow", "index", "reason", "started", "run_id" | "errors"} per request. Returns [] at once when another
    `fire_due` holds the lock, so ticks never pile up and two dashboards never start the same run."""
    now = now or datetime.now()
    with _triggers_lock(wait=False) as got:
        if not got: return []
        saved = _read_triggers()
        results = []
        try:
            for wf, n, spec in _trigger_specs():
                entry = saved.get(f"{wf}#{n}")
                if not entry or not entry.get("on") or _trigger_changed(entry, spec, now): continue
                entry.setdefault("memory", {}); entry.setdefault("runs", [])
                # any Exception: one trigger's fault must never stop the others, nor leave the file unsaved so that a run
                # already started is started again on the next tick
                try: results.extend(_trigger_step(wf, n, spec, entry, now, lambda: _write_triggers(saved)))
                except Exception as e:
                    entry["refused"] = {"at": now.timestamp(), "errors": [f"{type(e).__name__}: {e}"]}
        finally:
            if saved: _write_triggers(saved)
        return results


def stop_run(run_id):
    st = run_state(run_id)
    if st.get("status") == "waiting":   # no process to signal: the run is a saved state; a resume asks the person again
        d = run_dir(run_id)
        st["status"] = "stopped"; st.pop("waiting", None)
        _atomic(os.path.join(d, "state.json"), json.dumps(st, indent=1))
        rec = {"seq": _next_seq(d), "ts": round(time.time(), 3), "level": "warn", "event": "run.stopped", "step": None, "msg": "stopped while waiting for a person"}
        with open(os.path.join(d, "events.jsonl"), "a") as f: f.write(json.dumps(rec) + "\n")
        app_log().info(f"stop_run run={run_id} (was waiting)")
        return {"stopped": True}
    if st.get("status") != "running": return {"stopped": False, "status": st.get("status")}
    try: os.kill(st["pid"], signal.SIGTERM)
    except ProcessLookupError: return {"stopped": False, "status": "crashed"}
    app_log().info(f"stop_run run={run_id}")
    return {"stopped": True}


def stop_step(run_id):
    """Stop only the step running now: the run goes on with its next step (a loop with its next round)."""
    st = run_state(run_id)
    if st.get("status") != "running": return {"stopped": False, "status": st.get("status")}
    try: os.kill(st["pid"], signal.SIGUSR1)
    except ProcessLookupError: return {"stopped": False, "status": "crashed"}
    app_log().info(f"stop_step run={run_id} step={st.get('current')}")
    return {"stopped": True, "step": st.get("current") or ""}


def _walk_steps(steps):
    """Every step dict in a workflow doc, top-level and nested inside loops, in document order."""
    for s in steps or []:
        if not isinstance(s, dict): continue
        yield s
        for c in s.get("parallel") or []:
            if isinstance(c, dict): yield {**c, "id": f"{s.get('id')}.{c.get('id')}"}   # a child is named "<parallel step>.<child>" everywhere
        yield from _walk_steps(s.get("steps"))


def _wait_not_running(run_id, timeout_s=60):
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if run_state(run_id).get("status") != "running": return True
        time.sleep(0.1)
    return run_state(run_id).get("status") != "running"


WAITING_REFUSAL = "the run waits for a person; answer or stop it first"


def restart_run(run_id, step, model=None, note=None, rounds=None, vars=None, agent=None, engine=None):
    """Redo `step` and everything from it on, in `run_id`: writes `resume.json`, stops the run if it is running (and
    waits up to 60s for it to leave `running`), then resumes it. `agent` switches the step to that named agent (its
    model, tier, engine and role) from now on; `agent` and `model` together use that agent with that model. `engine`
    gives the step another engine (OpenCode or Claude Code) from now on, refused in words when it cannot run the step's model. Returns
    {"ok": True, "run_id", "from"} or {"ok": False, "error"}. See docs/adr/0005 and the controller-tools plan."""
    try: d = run_dir(run_id)
    except ValueError as e: return {"ok": False, "error": str(e)}
    try: req = json.load(open(os.path.join(d, "request.json")))
    except (OSError, ValueError) as e: return {"ok": False, "error": f"could not read run {run_id}: {e}"}
    if req.get("parent"):
        return {"ok": False, "error": f"run {run_id} is a child of {req['parent']}; call this on the parent's step"}
    try: doc = validate(parse(req["yaml"]))
    except WorkflowError as e: return {"ok": False, "error": "; ".join(e.errors)}
    found = next((s for s in _walk_steps(doc.get("steps")) if s.get("id") == step), None)
    if not found: return {"ok": False, "error": f"unknown step '{step}' in run {run_id}"}
    is_agent = isinstance(found.get("agent"), dict)
    if (model is not None or agent is not None or engine is not None) and not is_agent:
        kind = next((k for k in ("shell", "diff", "loop", "workflow", "parallel") if k in found), "step")
        return {"ok": False, "error": f"step '{step}' is a {kind} step, not an agent; model or agent cannot be set"}
    if agent is not None:
        defs = load_agents()
        if agent not in defs:
            return {"ok": False, "error": f"unknown agent '{agent}' (agents: {', '.join(sorted(defs)) or 'none'})"}
    if is_agent and (model or engine is not None or agent):
        ag = (load_agents().get(agent) or {}) if agent else {}
        a = found["agent"]
        eng = engine if engine is not None else (ag.get("engine", "") if agent else a.get("engine") or "")
        mod = model or (ag.get("model") if agent else a.get("model"))
        why = _engine_refusal(eng, mod)
        if why: return {"ok": False, "error": why}
    if vars:
        declared = doc.get("vars") or {}
        unknown = [k for k in vars if k not in declared]
        if unknown: return {"ok": False, "error": f"unknown vars: {', '.join(unknown)} (declared: {', '.join(declared) or 'none'})"}
    resume_req = {"from": step}
    if agent: resume_req["agents"] = {step: agent}
    if model: resume_req["models"] = {step: model}
    if engine is not None: resume_req["engines"] = {step: engine}
    if note:   # only agent steps read notes: a loop's note goes to its first agent step
        to = next((s["id"] for s in found.get("steps") or [] if isinstance(s.get("agent"), dict)), step) if "loop" in found else step
        resume_req["notes"] = {to: note}
    if rounds is not None: resume_req["rounds"] = rounds
    if vars: resume_req["vars"] = vars
    if run_state(run_id).get("status") == "waiting": return {"ok": False, "error": WAITING_REFUSAL}
    _atomic(os.path.join(d, "resume.json"), json.dumps(resume_req, indent=1))
    if run_state(run_id).get("status") == "running":
        stop_run(run_id)
        if not _wait_not_running(run_id, 60):
            return {"ok": False, "error": f"run {run_id} is still running; try again"}
    r = resume_run(run_id)
    if not r.get("resumed"): return {"ok": False, "error": "; ".join(r.get("errors") or ["could not resume"])}
    app_log().info(f"restart_run run={run_id} step={step} model={model} engine={engine} agent={agent} rounds={rounds}")
    return {"ok": True, "run_id": run_id, "from": step}


def accept_loop(run_id, loop=None):
    """End a top-level loop of `run_id` as passed, whatever its reviewer said, and let the run go on with the step
    after it. `loop` defaults to the run's only top-level loop that has not passed. Returns {"ok": True, "run_id",
    "loop"} or {"ok": False, "error"}."""
    try: d = run_dir(run_id)
    except ValueError as e: return {"ok": False, "error": str(e)}
    try: req = json.load(open(os.path.join(d, "request.json")))
    except (OSError, ValueError) as e: return {"ok": False, "error": f"could not read run {run_id}: {e}"}
    if req.get("parent"):
        return {"ok": False, "error": f"run {run_id} is a child of {req['parent']}; call this on the parent's step"}
    try: doc = validate(parse(req["yaml"]))
    except WorkflowError as e: return {"ok": False, "error": "; ".join(e.errors)}
    loops = [s["id"] for s in (doc.get("steps") or []) if isinstance(s, dict) and "loop" in s]
    if loop is None:
        st = run_state(run_id)
        statuses = {e["id"]: e.get("status") for e in st.get("steps", []) if e.get("type") == "loop"}
        candidates = [lid for lid in loops if statuses.get(lid) != "passed"]
        if not candidates: return {"ok": False, "error": "no loop in this run needs accepting"}
        if len(candidates) > 1: return {"ok": False, "error": f"name a loop: {', '.join(candidates)}"}
        loop = candidates[0]
    elif loop not in loops:
        return {"ok": False, "error": f"unknown loop '{loop}'; this run's top-level loops: {', '.join(loops) or 'none'}"}
    if run_state(run_id).get("status") == "waiting": return {"ok": False, "error": WAITING_REFUSAL}
    _atomic(os.path.join(d, "resume.json"), json.dumps({"accept": loop}, indent=1))
    if run_state(run_id).get("status") == "running":
        stop_run(run_id)
        if not _wait_not_running(run_id, 60):
            return {"ok": False, "error": f"run {run_id} is still running; try again"}
    r = resume_run(run_id)
    if not r.get("resumed"): return {"ok": False, "error": "; ".join(r.get("errors") or ["could not resume"])}
    app_log().info(f"accept_loop run={run_id} loop={loop}")
    return {"ok": True, "run_id": run_id, "loop": loop}


def pause_run(run_id, now=False):
    """Hold a running run: it ends after the step running now (`stopped`, `paused: true`); `workflow_resume` goes on
    from there. `now=True` also ends the step running now at once (it is redone on resume). Returns {"ok": True,
    "run_id", "now"} or {"ok": False, "error"}."""
    st = run_state(run_id)
    if st.get("status") != "running":
        return {"ok": False, "error": f"run is {st.get('status')}; only a running run can be paused"}
    d = run_dir(run_id)
    open(os.path.join(d, "pause"), "w").close()
    if now: stop_step(run_id)
    app_log().info(f"pause_run run={run_id} now={now}")
    return {"ok": True, "run_id": run_id, "now": now}


def message_run(run_id, text, step=None, model=None, engine=None):
    """Talk to the agent of the step that is running now (or of `step`): the text goes into that step's opencode session.
    A named step that has a session takes a message after it ended too: a side conversation in that session, which
    does not change the run's result. `model` and `engine` answer this message with another model or engine (the session, and so
    its memory, stays); they are ignored while the step runs. A pair the engine cannot run is refused in words, never switched."""
    text = (text or "").strip()
    if not text: return {"sent": False, "errors": ["empty message"]}
    st = run_state(run_id)
    # an agent that waits for an answer (in this run, or without `step` in one it started) gets the text as its answer
    import questions
    asked = [q for q in questions.open_questions(run_id, st) if q["kind"] == "agent" and (step is None or not step or (q["run_id"], q["step"]) == (run_id, step))]
    if len(asked) > 1: return {"sent": False, "errors": ["several agents wait for an answer; name the step: " + ", ".join(q["do"] for q in asked)]}
    if asked:
        q = asked[0]
        if not questions.answer(q["run_id"], q["step"], q["id"].split("/")[2], text): return {"sent": False, "errors": ["this question was just answered"]}
        app_log().info(f"message_run run={q['run_id']} step={q['step']} answered a question chars={len(text)}")
        return {"sent": True, "step": q["step"], "run_id": q["run_id"], "answered": q["question"]}
    def walk(items):
        for e in items:
            yield e
            yield from walk(e.get("steps", []))
    want = step or st.get("current")
    e = next((x for x in walk(st.get("steps", [])) if x["id"] == want), None)
    if not e or (st.get("status") != "running" and not (step and e.get("session"))):
        return {"sent": False, "errors": [f"run is {st.get('status')}; messages go to the step that is running"]}
    if e["type"] != "agent":
        return {"sent": False, "errors": [f"step '{want}' is a {e['type']} step, not an agent; nothing to talk to"]}
    if not e.get("session"):
        return {"sent": False, "errors": [f"step '{want}' is still starting; try again in a moment"]}
    now = e.get("engine") or engines.DEFAULT
    if (model and model != e.get("model") or engine is not None and engines.name_of(engine) != now) and e.get("status") != "running":
        want_engine = engines.name_of(now if engine is None else engine)
        why = engines.refusal(want_engine, model or e.get("model"))
        if why: return {"sent": False, "errors": [why]}
        req = json.load(open(os.path.join(run_dir(run_id), "request.json")))
        wd = st.get("workdir") if st.get("workdir") and os.path.isdir(st["workdir"]) else req.get("dir")
        p = subprocess.run([AGENTS_SH, "run", "-b", "-m", model or e.get("model"), "-t", e.get("tier") or "ro", "-d", wd, "-s", e["session"],
                            *(["-E", want_engine] if want_engine != engines.DEFAULT else []), text],
                           capture_output=True, text=True, timeout=30)
    else:
        env = {**os.environ, **({"DELEGATE_MSG_QUEUE": "1"} if e.get("status") == "running" else {})}   # never a turn of its own: that locks the step out
        p = subprocess.run([AGENTS_SH, "msg", e["session"], text], capture_output=True, text=True, timeout=30, env=env)
    app_log().info(f"message_run run={run_id} step={want} session={e['session']} exit={p.returncode} chars={len(text)}")
    if p.returncode: return {"sent": False, "errors": [(p.stderr.strip().splitlines() or ["send failed"])[-1]]}
    return {"sent": True, "step": want, "session": e["session"]}


def _step_entry(run_id, step=None):
    st = run_state(run_id)
    def walk(items):
        for e in items:
            yield e
            yield from walk(e.get("steps", []))
    flat = list(walk(st.get("steps", [])))
    want = step or st.get("current")
    if not want:  # nothing running: the last agent step that ran
        ran = [e for e in flat if e.get("session")]
        return st, (ran[-1] if ran else None)
    return st, next((e for e in flat if e["id"] == want), None)


def turn_label(step_id):
    """A task's step id in a person's words: `do` and `do-N` are "Turn 1", "Turn N"; any other id comes back unchanged.
    Only what a person reads uses this: the stored ids stay raw in state, events and the tools' answers."""
    m = re.fullmatch(r"do(?:-(\d+))?", step_id or "")
    return "Turn %s" % (m.group(1) or 1) if m else step_id


def run_bar(run_id):
    """What the bar on top of a run's own Chrome window shows: the run's details, refreshed while it is live, and the
    dashboard links to the run and to the run on the chat of the step running now (else the last agent step that ran)."""
    st, e = _step_entry(run_id)
    e = e or {}
    started = st.get("started")
    sid = e.get("id") or ""
    return {"run_id": run_id, "short": run_id[-4:], "workflow": st.get("name") or "", "step": turn_label(sid) if st.get("kind") == "task" else sid, "model": e.get("model") or "",
            "status": st.get("status"), "live": st.get("status") in ("starting", "running"),
            "elapsed_s": int((st.get("ended") or time.time()) - started) if started else 0, "cost_usd": st.get("cost_usd") or 0.0,
            "run_url": ui_url("workflows", run_id), "chat_url": ui_url("workflows", run_id) + (f"/{sid}" if e.get("session") else "")}


def _opencode_api(*args):
    # stdout goes to a file, not a pipe: `opencode api` exits before a pipe has drained and cuts a large reply at 64 KB
    with tempfile.TemporaryFile("w+") as f:
        subprocess.run(["opencode", "api", *args], stdout=f, stderr=subprocess.DEVNULL, text=True, timeout=30)
        f.seek(0); return f.read()


def _messages(session):
    """A session's messages, newest first: from native.py when the session runs through the engine command, else opencode's, with
    the lines of a refused turn (kept by native.py, they never change the session's engine) above them."""
    import native
    if native.is_native(session): return native.messages(session)["data"]
    refused = native.messages(session)["data"]
    try: history = json.loads(_opencode_api("GET", f"/api/session/{session}/message") or "{}").get("data", [])
    except ValueError:
        if refused: return refused
        raise
    return refused + history


def transcript(run_id, step=None, last=6, max_chars=1500):
    """The latest messages of a step's agent session (default: the running step, else the last agent step that ran):
    what it said and which tools it called. Use after workflow_message to read the reply."""
    st, e = _step_entry(run_id, step)
    if not e or not e.get("session"): return {"errors": ["no agent session for that step yet"]}
    try: msgs = _messages(e["session"])
    except ValueError: return {"errors": ["could not read the session from opencode (is the service running? try `agents.sh ui`)"]}
    out = []
    for m in msgs[:last]:  # newest first
        if m.get("type") not in ("user", "assistant"): continue
        parts = m.get("content") if isinstance(m.get("content"), list) else []
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and p.get("type") == "text") or (m.get("content") if isinstance(m.get("content"), str) else "") or (m.get("text") if isinstance(m.get("text"), str) else "")
        tools = [f"{p.get('name')}" for p in parts if isinstance(p, dict) and p.get("type") == "tool"]
        # `opencode run` wraps a prompt of several words in quotes; they are not what was sent
        if m["type"] == "user" and len(text) > 1 and text[0] == text[-1] == '"' and '"' not in text[1:-1]: text = text[1:-1]
        out.append({"role": m["type"], "text": text[:max_chars], **({"tools": tools} if tools else {})})
    return {"step": e["id"], "session": e["session"], "run_status": st.get("status"), "messages": list(reversed(out))}


def _said_at(part, message):
    """{"at": epoch seconds} of a message part, from its own time or its message's; {} when neither has one."""
    for x in (part, message):
        t = x.get("time")
        t = t.get("created") if isinstance(t, dict) else None
        if isinstance(t, (int, float)): return {"at": round(t / 1000, 3)}
    return {}


def step_prompts(run_id, cut=20000):
    """{step id: {"text", "added"}} for every agent step of a run that started: what its agent was told in the latest round,
    filled in; `added` is what Delegate put in front of the workflow's own words (the workspace, the memory, the contract)."""
    d, out = os.path.join(run_dir(run_id), "steps"), {}
    for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        m = re.fullmatch(r"\d+-(.+)\.prompt\.md", f)
        if not m: continue
        with open(os.path.join(d, f), errors="replace") as fh: text = fh.read(cut + 1)
        text = text[:cut] + ("\n…" if len(text) > cut else "")
        head, mid, tail = text.partition("\n\n" + NEEDS_YOU.split("\n")[0])   # a task: the rules come after the person's own words
        if mid and not re.search(r"^Finish the work in this turn\.", head, re.M): out[m.group(1)] = {"text": head, "added": (mid + tail).strip()}; continue
        c = re.search(r"^Finish the work in this turn\..*?\n\n", text, re.S | re.M)   # the contract, in its words of any version
        out[m.group(1)] = {"text": text[c.end():], "added": text[:c.end()].strip()} if c else {"text": text, "added": ""}
    return out


def conversation(run_id, step=None):
    """The whole chat of a step's agent session (default: the running step, else the last agent step that ran), oldest
    first, for a page that draws it: {"step", "session", "messages": [{"role", "parts": [...]}]}. A part is what was
    said ({"type": "text", "text"}), what the agent thought ({"type": "thinking", "text"}) or a tool call
    ({"type": "tool", "id", "name", "status", "what", "output"}): `what` is the one thing it was called with (a command,
    a path, a pattern), `output` what came back (for an edit, the change it made), cut to 4000 characters."""
    st, e = _step_entry(run_id, step)
    if not e or not e.get("session"): return {"errors": ["no agent session for that step yet"]}
    try: msgs = _messages(e["session"])
    except ValueError: return {"errors": ["could not read the session from opencode (is the service running? try `agents.sh ui`)"]}
    out = []
    for m in reversed(msgs):  # newest first
        if m.get("type") not in ("user", "assistant"): continue
        content, parts = m.get("content"), []
        for p in content if isinstance(content, list) else []:
            if not isinstance(p, dict): continue
            if p.get("type") in ("text", "reasoning") and p.get("text"):
                parts.append({"type": "text" if p["type"] == "text" else "thinking", "text": plain(p["text"]), **_said_at(p, m)})
            elif p.get("type") == "tool":
                s = p.get("state") if isinstance(p.get("state"), dict) else {}
                given = s.get("input") if isinstance(s.get("input"), dict) else {}
                what = plain(next((given[k] for k in ("command", "path", "filePath", "pattern", "url", "query", "description") if isinstance(given.get(k), str)),
                            next((v for v in given.values() if isinstance(v, str)), "")))
                meta = s.get("metadata") if isinstance(s.get("metadata"), dict) else {}
                changed = [f.get("patch") for f in meta.get("files") or [] if isinstance(f, dict) and f.get("patch")]
                back = plain("\n".join(changed) or "".join(c.get("text", "") for c in s.get("content") or [] if isinstance(c, dict)) or (s.get("error") if isinstance(s.get("error"), str) else ""))
                parts.append({**_said_at(p, m), "type": "tool", "id": p.get("id") or "", "name": p.get("name") or "tool", "status": s.get("status") or "", "what": what[:300],
                              "output": back[:4000] + ("\n…" if len(back) > 4000 else "")})
        if not parts:
            text = (content if isinstance(content, str) else "") or (m.get("text") if isinstance(m.get("text"), str) else "")
            if text: parts.append({"type": "text", "text": plain(text), **_said_at({}, m)})
        # `opencode run` wraps a prompt of several words in quotes; they are not what was sent
        if m["type"] == "user" and parts:
            t = parts[0]["text"]
            if len(t) > 1 and t[0] == t[-1] == '"' and '"' not in t[1:-1]: parts[0]["text"] = t[1:-1]
        if parts: out.append({"role": m["type"], "parts": parts})
    return {"step": e["id"], "session": e["session"], "messages": out}


def agent_tabs(run_id):
    """The `agent_tab` bridge messages a run has sent (recorded in its run state), in the order they were sent."""
    return list(run_state(run_id).get("agent_tabs") or [])


def read_events(run_id, since=0, level="info", limit=60):
    floor = LEVELS.get(level, 20); rows = []; last = since
    try:
        for line in open(os.path.join(run_dir(run_id), "events.jsonl")):
            r = json.loads(line)
            if r["seq"] <= since: continue
            last = max(last, r["seq"])
            if LEVELS.get(r["level"], 20) < floor: continue
            if level != "debug": r.pop("traceback", None)
            rows.append(r)
    except FileNotFoundError: pass
    more = len(rows) > limit
    return {"events": rows[:limit], "next_since": rows[limit - 1]["seq"] if more else last, "more": more}


def list_runs(limit=30):
    if not os.path.isdir(RUNS): return []
    out = []
    for rid in sorted(os.listdir(RUNS), reverse=True)[:limit]:
        try: s = run_state(rid)
        except ValueError: continue
        row = {k: s.get(k) for k in ("run_id", "name", "kind", "status", "cost_usd", "quota_usd", "tokens", "current", "error", "dir", "worktree", "branch", "parent", "started", "ended")}
        row["kind"] = row.get("kind") or "workflow"
        try:
            rq = json.load(open(os.path.join(RUNS, rid, "request.json")))
            row["vars"] = rq.get("vars") or {}
            row["title"] = rq.get("title") or ""
            row["group"] = rq.get("group") or ""
            row["kind"] = s.get("kind") or rq.get("kind") or "workflow"
            if row["kind"] == "task": row["task"] = (rq.get("task") or "")[:200]
        except (OSError, ValueError): row["vars"] = {}
        out.append(row)
    return out


# ---------------------------------------------------------------- tasks and workflow proposals (never through MCP)

PROPOSAL_MARK = "# delegate: user-started"


def _proposals_dir():
    return os.path.join(STATE, "proposals")


SHORT_MODELS = ("flash", "pro", "gemini", "haiku", "sonnet", "opus", "fable")


def default_task_model():
    """The model a new task or chat starts with: the one picked on the Settings page, else flash."""
    import capabilities as capsmod
    try: return str(((capsmod.load().get("preferences") or {}).get("defaults") or {}).get("task_model") or "flash")
    except Exception: return "flash"


def default_task_engine():
    """The engine the Settings task model runs on: the one picked there, else "" (the default, OpenCode)."""
    import capabilities as capsmod
    try: return str(((capsmod.load().get("preferences") or {}).get("defaults") or {}).get("task_engine") or "")
    except Exception: return ""


def model_catalog(refresh=False):
    """Every model a step or a chat can be given: the short names first, then every model opencode knows, which is
    every OpenRouter model of every provider (`opencode models`). The list is kept in a file for a day."""
    cache = os.path.join(STATE, "models.json")
    found = None
    if not refresh:
        try:
            c = json.load(open(cache))
            if time.time() - c.get("at", 0) < 86400: found = c.get("models")
        except (OSError, ValueError): pass
    if found is None:
        try:
            out = subprocess.run(["opencode", "models"], capture_output=True, text=True, timeout=30).stdout
            found = sorted({l.strip() for l in out.splitlines() if "/" in l and not l.startswith("claude-code")})
            if found: _atomic(cache, json.dumps({"at": time.time(), "models": found}))
        except (OSError, subprocess.SubprocessError): found = []
    return list(SHORT_MODELS) + [m for m in found if m not in SHORT_MODELS]


def start_task(task, model=None, tier="ro", capabilities=None, workdir=None, title=None, engine=None, group=None, asks=True):
    """Start a task: one agent doing one job given in plain words. It uses the same machinery as start_run (new_run +
    _spawn), so stop, resume, status, cost and capabilities work unchanged. Returns start_run's shape, or
    {"started": False, "errors": [...]} for empty text, a bad tier or a capability that is not set up. `asks=False`: one of
    many agents nobody watches one by one; it is not told it can ask."""
    import capabilities as capsmod
    log = app_log()
    task = (task or "").strip()
    if not model and not engine: engine = default_task_engine()   # the Settings pair is used together, or not at all
    model = model or default_task_model()
    errors = []
    if not task: errors.append("task text is required")
    if tier not in TIERS: errors.append("tier must be ro, sh or rw")
    if engines.refusal(engine, model): errors.append(engines.refusal(engine, model))
    if errors: return {"started": False, "errors": errors}
    agent = {"model": model, "tier": tier, "session": "main", **({"engine": engine} if engine else {})}
    text = yaml.safe_dump({"name": "task", "worktree": tier == "rw", "vars": {"task": None},
                           "steps": [{"id": "do", "agent": agent, "prompt": "{{vars.task}}"}]}, sort_keys=False)
    try:
        doc = validate(parse(text))
        wd = os.path.abspath(workdir or os.getcwd())
        if not os.path.isdir(wd): raise WorkflowError(f"dir '{wd}' does not exist")
        capsmod.resolve(capabilities, doc.get("capabilities"), capsmod.load())
    except WorkflowError as e:
        log.warning(f"start_task rejected: {e.errors}")
        return {"started": False, "errors": e.errors}
    except capsmod.CapsError as e:
        log.warning(f"start_task rejected: {e}")
        return {"started": False, "errors": [str(e)]}
    rid = new_run(text, {"task": task}, wd, capabilities=capabilities, kind="task", task=task, title=title, group=group, **({} if asks else {"extra": {"asks": False}}))
    pid = _spawn(rid, "run", wd)
    log.info(f"start_task run={rid} model={model} engine={engine or engines.DEFAULT} tier={tier} dir={wd} pid={pid}")
    d = os.path.join(RUNS, rid)
    return {"started": True, "run_id": rid, "workflow": "task", "run_dir": d, "log": os.path.join(d, "events.jsonl"),
            "ui": ui_url("workflows", rid) if ensure_ui() else None, "dashboard": ui_url("workflows"),
            "next": "poll workflow_status(run_id); read workflow_logs(run_id, since=<last seq>) for what happened"}


def continue_task(run_id, text, model=None, engine=None):
    """A follow-up for a task. While the task runs the text goes to the running agent; after it finished another step runs
    in the same agent session (do-2, do-3, ...) and the run goes back to running. Refused for a workflow run.
    `model` and `engine` switch them from this turn on (the session, and so its memory, stays); they are ignored while the task runs.
    A pair the engine cannot run is refused in words, never switched."""
    text = (text or "").strip()
    if not text: return {"continued": False, "errors": ["empty message"]}
    req = json.load(open(os.path.join(run_dir(run_id), "request.json")))
    if req.get("kind") != "task":
        return {"continued": False, "errors": ["only tasks can be continued; a running workflow takes workflow_message"]}
    st = run_state(run_id)
    if st.get("status") == "running": return message_run(run_id, text)
    if st.get("status") not in ("passed", "failed", "stopped", "crashed"):
        return {"continued": False, "errors": [f"run is {st.get('status')}; try again in a moment"]}
    doc = validate(parse(req["yaml"]))
    n = 1 + len([s for s in doc["steps"] if re.fullmatch(r"do(-\d+)?", s.get("id", ""))])
    sid, var = f"do-{n}", f"turn_{n}"
    agent = dict(doc["steps"][-1]["agent"])   # the last turn's agent: a model switched earlier stays switched
    if model: agent["model"] = model
    if engine is not None: agent["engine"] = engine
    why = engines.refusal(agent.get("engine"), agent.get("model"))
    if why: return {"continued": False, "errors": [why]}
    doc["steps"].append({"id": sid, "agent": agent, "prompt": f"{{{{vars.{var}}}}}"})
    doc["vars"] = {**(doc.get("vars") or {}), var: None}   # declared, so the saved YAML stays valid
    req["yaml"] = yaml.safe_dump(doc, sort_keys=False)
    req["vars"] = {**(req.get("vars") or {}), var: text}   # this turn's own text; vars.task is the first turn's and never changes
    _atomic(os.path.join(run_dir(run_id), "request.json"), json.dumps(req, indent=1))
    pid = _spawn(run_id, "resume", req.get("dir"))
    try: os.kill(pid, 0)   # the new turn's process is there: write `running` now, so a caller that reads run_state at once never sees the previous turn's end
    except OSError: pass   # it already ended and wrote its own state (an in-process spawn in tests, or a turn that died at once)
    else:
        new_state = {**st, "status": "running", "pid": pid, "ended": None, "error": None}
        new_state.pop("paused", None)
        _atomic(os.path.join(run_dir(run_id), "state.json"), json.dumps(new_state, indent=1))
    app_log().info(f"continue_task run={run_id} step={sid} pid={pid}")
    return {"continued": True, "run_id": run_id, "step": sid}


def set_title(run_id, title):
    """Give a run (a task or a workflow run) a title, or change it: a short name shown in the pane and the dashboard
    in place of its first words. An empty title takes it off again."""
    try: req = json.load(open(os.path.join(run_dir(run_id), "request.json")))
    except (OSError, ValueError): return {"errors": [f"no run {run_id}"]}
    req["title"] = " ".join(str(title or "").split())[:80] or None
    _atomic(os.path.join(run_dir(run_id), "request.json"), json.dumps(req, indent=1))
    return {"run_id": run_id, "title": req["title"] or ""}


def set_group(run_id, group):
    """Put a run (a task or a workflow run) in a group, a few words of the person's own that the Runs list files it under.
    An empty group takes it out of its group."""
    try: req = json.load(open(os.path.join(run_dir(run_id), "request.json")))
    except (OSError, ValueError): return {"errors": [f"no run {run_id}"]}
    req["group"] = _group_name(group)
    _atomic(os.path.join(run_dir(run_id), "request.json"), json.dumps(req, indent=1))
    return {"run_id": run_id, "group": req["group"] or ""}


def task_to_proposal(run_id, name):
    """Save a task as a one-step workflow proposal (var `task`, the task's model, tier and capabilities). It is marked
    user-started, so scan_proposals lists it even while the proposals switch is off. Returns the proposal file path."""
    if not re.fullmatch(r"[a-z0-9-]+", name or ""): raise ValueError("proposal name must be a-z, 0-9 and -")
    req = json.load(open(os.path.join(run_dir(run_id), "request.json")))
    if req.get("kind") != "task": raise ValueError("not a task run")
    doc = validate(parse(req["yaml"]))
    first = doc["steps"][0]
    out = {"name": name, "worktree": bool(doc.get("worktree")),
           "vars": {"task": req.get("task") or (req.get("vars") or {}).get("task") or None},
           "steps": [{"id": "do", "agent": dict(first["agent"]), "prompt": "{{vars.task}}"}]}
    if req.get("capabilities"): out["capabilities"] = req["capabilities"]
    text = PROPOSAL_MARK + "\n" + yaml.safe_dump(out, sort_keys=False)
    d = _proposals_dir(); os.makedirs(d, exist_ok=True)
    path = os.path.join(d, name + ".yaml"); open(path, "w").write(text)
    app_log().info(f"task_to_proposal run={run_id} name={name} path={path}")
    return path


def scan_proposals():
    """Pending workflow proposals written by agents: [{name, yaml, errors}], sorted by name. While the proposals switch
    is off, anything not marked user-started is moved to proposals/refused/ and left out."""
    try:
        import capabilities as capsmod
        enabled = bool(capsmod.load().get("proposals_enabled"))
    except Exception:
        enabled = False
    d = _proposals_dir()
    out = []
    if not os.path.isdir(d): return out
    for f in sorted(os.listdir(d)):
        if not f.endswith(".yaml"): continue
        p = os.path.join(d, f); text = open(p).read()
        if not enabled and PROPOSAL_MARK not in text:
            refused = os.path.join(d, "refused"); os.makedirs(refused, exist_ok=True)
            os.replace(p, os.path.join(refused, f))
            app_log().warning(f"proposal refused: proposals are switched off ({f[:-5]})")
            continue
        try:
            validate(parse(text)); errs = []
        except WorkflowError as e:
            errs = e.errors
        out.append({"name": f[:-5], "yaml": text, "errors": errs})
    return out


def save_proposal(name):
    """Accept a pending proposal: validate it, then move it into the user's workflows folder. Returns the new path."""
    if not re.fullmatch(r"[a-z0-9-]+", name or ""): raise ValueError("proposal name must be a-z, 0-9 and -")
    if os.path.isfile(os.path.join(BUILTIN_WORKFLOWS, name + ".yaml")):
        raise ValueError(f"'{name}' is a shipped workflow; choose another name")
    dest = os.path.join(USER_WORKFLOWS, name + ".yaml")
    if os.path.exists(dest): raise ValueError(f"'{name}' already exists in your workflows")
    src = os.path.join(_proposals_dir(), name + ".yaml")
    text = open(src).read()
    validate(parse(text))
    os.makedirs(USER_WORKFLOWS, exist_ok=True)
    os.replace(src, dest)
    app_log().info(f"save_proposal name={name} path={dest}")
    return dest


def reject_proposal(name):
    """Drop a pending proposal. A name that is not a-z, 0-9 and - is refused before any path is built; a missing file is ignored."""
    if not re.fullmatch(r"[a-z0-9-]+", name or ""): raise ValueError("proposal name must be a-z, 0-9 and -")
    p = os.path.join(_proposals_dir(), name + ".yaml")
    if os.path.isfile(p): os.remove(p)
    app_log().info(f"reject_proposal name={name}")


def _mask(v):
    return "" if not v else (v[:7] + "…" + v[-4:] if len(v) > 14 else "•" * len(v))


def _size(p):
    try: return _human(os.path.getsize(p))
    except OSError: return ""


def _human(n):
    return f"{n / 1e6:.1f} MB" if n > 1e6 else f"{n / 1e3:.0f} KB"


def use_git():
    """True unless the person turned git off (Settings page or setup). Off: runs work in the folder itself, with no
    worktree and no delegate/<run id> branch. Read straight from capabilities.json (capabilities imports engine)."""
    try: prefs = json.load(open(os.path.join(STATE, "capabilities.json"))).get("preferences") or {}
    except (OSError, ValueError, AttributeError): return True
    return prefs.get("use_git") is not False


def settings():
    """Where everything lives and what is set, for the dashboard's Settings page. Secrets are masked, never returned whole."""
    import shutil
    home = os.path.expanduser("~")
    skill = os.path.join(PLUGIN, "skills", "delegating-to-cheap-models")
    def path(label, p, note="", must=True, extra=""):
        ok = os.path.exists(p)
        return {"label": label, "value": p, "kind": "path", "ok": ok if must else None, "note": (note + (" · " if note and extra else "") + extra) if ok or not must else (note + " · missing").strip(" ·")}
    def text(label, v, note="", ok=None): return {"label": label, "value": str(v), "kind": "text", "ok": ok, "note": note}
    def dir_size(p):
        total = 0
        for root, _dirs, files in os.walk(p):
            for f in files:
                try: total += os.path.getsize(os.path.join(root, f))
                except OSError: pass
        return _human(total) if total else ""
    def model_options(current=""):
        names = model_catalog()
        return names if not current or current in names else [current] + names
    try: ver = json.load(open(os.path.join(PLUGIN, ".claude-plugin", "plugin.json"))).get("version", "")
    except (OSError, ValueError): ver = ""
    c = config()
    # opencode's background service holds the config path and key the agents actually use
    svc, svc_env = "", {}
    try:
        svc = subprocess.run(["opencode", "service", "status"], capture_output=True, text=True, timeout=10).stdout.strip().splitlines()[0]
        g = subprocess.run(["opencode", "service", "get"], capture_output=True, text=True, timeout=10).stdout
        svc_env = json.loads(g).get("env", {})
    except Exception: pass
    oc_cfg = svc_env.get("OPENCODE_CONFIG") or os.path.join(skill, "opencode.json")
    try: models = sum(len(p.get("models", {})) for p in json.load(open(oc_cfg)).get("provider", {}).values())
    except (OSError, ValueError): models = None
    # OpenRouter key: the first source that has it wins, in the order agents.sh reads them
    legacy, dotenv = os.path.join(home, ".config", "qove", "openrouter.env"), os.path.join(PLUGIN, ".env")
    def from_file(f):
        try:
            for line in open(f):
                line = line.strip().removeprefix("export ")
                if line.startswith("OPENROUTER_API_KEY="): return line.split("=", 1)[1].strip().strip("'\"")
        except OSError: pass
        return ""
    sources = [("environment variable OPENROUTER_API_KEY", os.environ.get("OPENROUTER_API_KEY", "")), (f"{dotenv}", from_file(dotenv)), (f"{legacy} (old location)", from_file(legacy))]
    src, key = next(((n, v) for n, v in sources if v), ("not set", ""))
    svc_key = svc_env.get("OPENROUTER_API_KEY", "")
    rd = lambda p: len(os.listdir(p)) if os.path.isdir(p) else 0
    secrets = [
        {"label": "OpenRouter API key", "value": _mask(key) or "not set", "kind": "secret", "ok": bool(key), "note": f"read from {src}" if key else "needed only for OpenRouter models (flash, pro, gemini, *-api). Put OPENROUTER_API_KEY=... in " + dotenv},
        {"label": "Key in the opencode service", "value": _mask(svc_key) or "not set", "kind": "secret", "ok": bool(svc_key), "note": "the running agents use this one; agents.sh copies the key there on the next run" + ("" if not key or not svc_key or key == svc_key else " (differs from the key above: it updates on the next run)")},
        path("Key file (plugin)", dotenv, "gitignored; create it to store the key with the plugin", must=False),
        text("Claude subscription", "login of the claude CLI" if shutil.which("claude") else "claude CLI not found", "haiku, sonnet and opus use it; no API key", bool(shutil.which("claude"))),
    ]
    import capabilities as capsmod
    caps = capsmod.load()
    prefs = caps.get("preferences") or {}
    defaults = prefs.get("defaults") or {}
    task_model, reviewer = defaults.get("task_model") or "flash", defaults.get("reviewer") or "gemini"
    def login_rows():
        import browser
        rows, base = [], os.path.realpath(STATE)
        try: profiles = browser.list_chrome_profiles()
        except Exception: profiles = []
        for p in profiles:
            real = os.path.realpath(p["path"])
            if not real.startswith(base + os.sep): continue
            size = dir_size(real)
            note = (f"{size} · " if size else "") + "logins you signed into by hand for agents; stays on this computer"
            rows.append(path(p["name"], p["path"], note, must=False))
            rows.append({"label": f"Clear logins: {p['name']}", "value": p["id"], "kind": "action", "id": p["id"], "ok": None,
                         "note": "signs agents out of every site in this profile and cannot be undone"})
        return rows
    d = engines.daemon()
    daemon_rows = [text("qove-daemon", (d["version"].split() or ["not found"])[-1], "comes with Delegate; lets agents run on your own Claude and ChatGPT plans" if d["bundled"] else f"{d['path'] or 'not found'} (set by DELEGATE_ENGINE_BIN)", bool(d["path"]))]
    daemon_rows += [text(name, "Ready" if where else "Not installed", f"found at {where}; uses the account you are signed in to there" if where else f"install {name} and sign in to use that plan") for name, where in d["engines"]]
    return [
        {"title": "Preferences", "rows": [
            {"label": "Use git", "value": use_git(), "kind": "toggle", "key": "use_git", "ok": None,
             "note": "on: each run gets its own git worktree and branch delegate/<run id>. Off: runs work in the folder itself (for people who do not use git or do not write code)"},
            {"label": "Task model", "value": task_model, "kind": "select", "key": "task_model", "options": model_options(task_model), "ok": None,
             "note": "the model a new task starts with"},
            {"label": "Task engine", "value": engines.offered_or_default(default_task_engine()), "kind": "select", "key": "task_engine", "ok": None,
             "options": [{"value": k, "label": v["label"]} for k, v in engines.ENGINES.items() if k in engines.offered()],
             "note": "what runs the task model above. Claude Code only runs Claude models and loads your own Claude setup; a pair it cannot run is refused, not changed"},
            {"label": "Reviewer", "value": reviewer, "kind": "select", "key": "reviewer", "options": model_options(reviewer), "ok": None,
             "note": "the model that checks the work"},
            {"label": "Offer saved workflows", "value": bool(caps.get("proposals_enabled")), "kind": "toggle", "key": "proposals_enabled", "ok": None,
             "note": "on: a finished run may offer a workflow you can keep"},
            {"label": "Dashboard port", "value": c["port"], "kind": "number", "key": "ui_port", "ok": None,
             "note": "a change applies after the dashboard restarts"},
            {"label": "Dashboard address", "value": c["host"], "kind": "select", "key": "ui_host", "options": list(LOCAL_HOSTS), "ok": None,
             "note": "the address the dashboard listens on; a change applies after the dashboard restarts"},
        ]},
        {"title": "Daemon", "main": True, "rows": daemon_rows},
        {"title": "Plugin", "rows": [
            path("Plugin folder", PLUGIN, f"version {ver}" if ver else ""),
            path("MCP server", os.path.join(HERE, "server.py"), "started by Claude Code from the plugin's .mcp.json"),
            path("Plugin settings", os.path.join(PLUGIN, "config.json"), f"dashboard at http://{c['host']}:{c['port']} (ui.host, ui.port; DELEGATE_UI_HOST / DELEGATE_UI_PORT override)"),
            path("Shipped workflows", BUILTIN_WORKFLOWS, f"{rd(BUILTIN_WORKFLOWS)} files"),
            path("Your workflows", USER_WORKFLOWS, "put .yaml files here to add or override a workflow", must=False),
            path("Agent launcher", AGENTS_SH, "agents.sh: run, team, image, report, ls, stop, msg"),
        ]},
        {"title": "opencode", "rows": [
            text("Binary", shutil.which("opencode") or "not found", "", bool(shutil.which("opencode"))),
            text("Service", svc or "not running", "the shared background service every agent session runs on; agents.sh ui starts it", bool(svc)),
            path("Config in use", oc_cfg, f"{models} models pinned to providers" if models is not None else "OPENCODE_CONFIG of the service"),
            path("Claude provider", os.path.join(skill, "provider"), "runs the claude CLI for haiku, sonnet, opus"),
            path("Database", os.path.join(home, ".local", "share", "opencode", "opencode.db"), "all sessions, messages and cost", extra=_size(os.path.join(home, ".local", "share", "opencode", "opencode.db"))),
            path("Your own opencode config", os.path.join(home, ".config", "opencode"), "opencode's usual user config; the service ignores it while OPENCODE_CONFIG is set", must=False),
        ]},
        {"title": "Secrets", "rows": secrets},
        {"title": "Runs and state", "rows": [
            path("State folder", STATE, "everything the plugin keeps; DELEGATE_STATE changes it"),
            path("Runs", RUNS, f"{rd(RUNS)} runs: request.json, state.json, events.jsonl, steps/", must=False),
            path("Worktrees", WORKTREES, ("not used: git is off under Preferences. " if not use_git() else "") + f"{rd(WORKTREES)} temp; one per run, deleted when the run ends. The work stays on branch delegate/<run id>", must=False),
            path("Application log", os.path.join(STATE, "delegate.log"), "rotating, DEBUG by default (DELEGATE_LOG_LEVEL)", must=False),
            path("Budget limits", os.path.join(skill, "budget.json"), "edited on Costs & budgets > Limits", must=False),
            path("Budget stops", os.path.join(skill, "budget-events.json"), "runs stopped by a limit", must=False),
            path("Dashboard info for other hosts", os.path.join(STATE, "ui.json"), "the run view of Claude Code, opencode or a terminal reads the address and cards.py from here", must=False),
        ]},
        {"title": "Website logins", "rows": login_rows() or [text("No kept profiles", "", "sign in for agents with `agents.sh swarm-login`; the login stays in a profile here")]},
        {"title": "Environment overrides", "rows": [text(k, os.environ[k], "") for k in sorted(os.environ) if k.startswith("DELEGATE_") or k in ("AGENTS_SH", "OPENCODE_CONFIG")] or [text("None set", "", "defaults are in use")]},
    ]


def doctor():
    """Setup check: returns [(ok, what, how to fix)]."""
    import shutil
    checks = []
    def add(ok, what, fix=""): checks.append((bool(ok), what, "" if ok else fix))
    for mod, pip in (("yaml", "pyyaml"), ("mcp", "mcp")):
        try: __import__(mod); add(True, f"python module {mod}")
        except ImportError: add(False, f"python module {mod}", f"pip install {pip}")
    add(os.access(AGENTS_SH, os.X_OK), f"agents.sh at {AGENTS_SH}", "reinstall the plugin: agents.sh is missing or not executable")
    add(shutil.which("opencode"), "opencode on PATH", "install opencode (https://opencode.ai)")
    add(shutil.which("git"), "git on PATH (diff steps need it)", "install git")
    _src, key = _openrouter_key()
    add(bool(key), "OpenRouter key (OPENROUTER_API_KEY, <plugin>/.env or ~/.config/qove/openrouter.env)",
        "put OPENROUTER_API_KEY=... in the plugin folder's .env, or export it; the OpenRouter models (flash, pro, gemini, *-api) need it")
    try:
        out = subprocess.run(["opencode", "service", "status"], capture_output=True, text=True, timeout=15).stdout
        add("http" in out.lower(), "opencode background service running", "run: agents.sh ui")
    except Exception: add(False, "opencode background service running", "run: agents.sh ui")
    add(ensure_ui(), f"dashboard answers at {ui_url('runs')}", "run: agents.sh report")
    bad = []
    for w in list_named():
        try: validate(parse(load_named(w["name"])))
        except WorkflowError as e: bad.append(f"{w['name']}: {e.errors[0]}")
    add(not bad, f"all {len(list_named())} workflows valid", "; ".join(bad))
    add(os.access(os.path.dirname(STATE) if not os.path.isdir(STATE) else STATE, os.W_OK), f"state folder writable ({STATE})", "check permissions")
    try:
        for row in health():
            if row["id"] in ("browser_use", "chrome", "profile", "extension", "bridge", "proposals"):
                add(row["ok"], row["what"], row["fix"])
    except Exception as e:
        add(False, "capabilities health checks", f"could not run them: {e}")
    return checks


def _openrouter_key():
    """The first OpenRouter key in the order agents.sh reads it: the environment (the plugin setting in Claude reaches
    the MCP server as OPENROUTER_API_KEY), <state>/.env (saved from the dashboard), <plugin>/.env (older installs), the
    old location. Returns (where it came from, the key); ("not set", "") when there is none."""
    def from_file(f):
        try:
            for line in open(f):
                line = line.strip().removeprefix("export ")
                if line.startswith("OPENROUTER_API_KEY="): return line.split("=", 1)[1].strip().strip("'\"")
        except OSError: pass
        return ""
    env = os.environ.get("OPENROUTER_API_KEY", "")
    if env.startswith("${"): env = ""   # the plugin setting was never filled in
    state, dotenv, legacy = os.path.join(STATE, ".env"), os.path.join(PLUGIN, ".env"), os.path.join(os.path.expanduser("~"), ".config", "qove", "openrouter.env")
    for name, val in (("Claude plugin settings", env), (state, from_file(state)), (dotenv, from_file(dotenv)), (legacy + " (old location)", from_file(legacy))):
        if val: return name, val
    return "not set", ""


def set_openrouter_key(key, env_file=None):
    """Save the OpenRouter key to <state>/.env (mode 0600), keeping the file's other lines. The state folder, not the
    plugin's, because an update of the plugin replaces its folder. The key is never logged
    or returned whole. Trims whitespace and surrounding quotes; rejects an empty key or one with spaces or line breaks."""
    k = key.strip() if isinstance(key, str) else ""
    if len(k) >= 2 and k[0] == k[-1] and k[0] in "\"'": k = k[1:-1].strip()
    if not k: return {"ok": False, "errors": ["the key is empty; copy it from openrouter.ai/keys"]}
    if any(c.isspace() for c in k): return {"ok": False, "errors": ["the key must not contain spaces or line breaks; copy it again, whole"]}
    path = env_file or os.path.join(STATE, ".env")
    keep = []
    try:
        for line in open(path):
            if not line.strip().removeprefix("export ").startswith("OPENROUTER_API_KEY="): keep.append(line.rstrip("\n"))
    except OSError: pass
    while keep and not keep[-1]: keep.pop()
    keep.append(f"OPENROUTER_API_KEY={k}")
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f: f.write("\n".join(keep) + "\n")
    os.replace(tmp, path); os.chmod(path, 0o600)
    app_log().info("openrouter key saved to %s (%s)", path, _mask(k))
    return {"ok": True, "masked": _mask(k)}


def health(home=None):
    """One row per part of the setup: {"id", "ok", "what", "fix"}. Each fix is one plain sentence. A red row never
    stops the others; nothing here installs anything or starts Chrome. `home` is only for tests."""
    import shutil, capabilities
    home = home or os.path.expanduser("~")
    rows = []
    def add(id_, ok, what, fix=""): rows.append({"id": id_, "ok": bool(ok), "what": what, "fix": "" if ok else fix})
    src, key = _openrouter_key()
    add("key", bool(key), f"OpenRouter key {_mask(key)} (from {src})" if key else "OpenRouter key not set",
        "add it in Claude: /plugin, then delegate, then Configure options (or paste it on the dashboard's Setup page); the OpenRouter models (flash, pro, gemini, *-api) need it")
    oc = shutil.which("opencode")
    add("opencode", bool(oc), "opencode " + (oc or "not found"), "install opencode (https://opencode.ai)")
    svc = ""
    try: svc = subprocess.run(["opencode", "service", "status"], capture_output=True, text=True, timeout=15).stdout
    except Exception: svc = ""
    up = "http" in svc.lower()
    add("service", up, "opencode background service " + ("running" if up else "not running"), "run: agents.sh ui")
    try:
        import browser
        bu = browser.ensure_browser_use(install=False)
    except Exception: bu = ""
    add("browser_use", bool(bu), "browser-use " + (bu or "not installed"), "install it with `uv tool install browser-use`, then open the browser setup in the dashboard")
    try:
        import browser
        chrome = browser.find_chrome() or ""
    except Exception: chrome = ""
    add("chrome", bool(chrome), "Chrome " + (chrome or "not found"), "install Google Chrome, then try again")
    try:
        import browser
        prof = browser.profile_dir("delegate")
    except Exception: prof = os.path.join(STATE, "chrome-profile")
    add("profile", os.path.isdir(prof), "Delegate profile " + (prof if os.path.isdir(prof) else "not created yet"),
        "open the browser setup in the dashboard to create the Delegate profile")
    self_test_fix = "run the self-test from the dashboard's Health section"
    try: selftest = json.load(open(os.path.join(STATE, "selftest.json")))
    except (OSError, ValueError): selftest = None
    if selftest is None:
        add("self_test", False, "browser self-test not run yet", self_test_fix)
    else:
        add("self_test", bool(selftest.get("ok")), "browser self-test " + ("passed" if selftest.get("ok") else "failed"), "" if selftest.get("ok") else self_test_fix)
    manifest = os.path.join(home, "Library", "Application Support", "Google", "Chrome", "NativeMessagingHosts", "com.delegate.bridge.json")
    have = os.path.isfile(manifest)
    add("extension", have, "Delegate Chrome extension " + ("installed" if have else "not installed"),
        "load the Delegate extension in Chrome (see the README), then reload the dashboard")
    add("bridge", have, "extension bridge " + ("installed" if have else "not installed"),
        "run the bridge installer, then reload the Delegate extension")
    try: prop = bool(capabilities.load().get("proposals_enabled"))
    except Exception: prop = False
    add("proposals", True, "workflow proposals " + ("on" if prop else "off (the default)"))
    return rows


def _browser_use(args, timeout=180):
    """Run browser-use for the self-test. Tests patch this, so no real browser ever starts in a test."""
    import browser
    return subprocess.run([browser.ensure_browser_use(install=False)] + list(args), capture_output=True, text=True, timeout=timeout)


def self_test():
    """Open a page in the agent profile and read its <title> through browser-use. Every step is independent, so a red
    one does not stop the others; a first run may finish red and the rest of the setup still works."""
    steps = []
    def step(name, ok, detail=""): steps.append({"name": name, "ok": bool(ok), "detail": detail})
    try: import browser
    except Exception as e:
        browser = None; step("browser-use", False, f"the browser module is missing: {e}")
    try: _, key = _openrouter_key()
    except Exception: key = ""
    step("key", bool(key), _mask(key) if key else "the OpenRouter models need it")
    chrome = ""
    if browser is not None:
        try: chrome = browser.find_chrome() or ""
        except Exception as e: step("chrome", False, str(e))
        else: step("chrome", bool(chrome), chrome or "Chrome was not found; install Google Chrome")
        if chrome:
            try: info = browser.launch_chrome("delegate")
            except Exception as e: step("chrome profile", False, str(e))
            else: step("chrome profile", True, str(info.get("profile", "delegate")))
    try:
        out = _browser_use(["open", "about:blank"], timeout=180)
        title, err = (getattr(out, "stdout", "") or "").strip(), ""
    except Exception as e:
        title, err = "", str(e)
    step("read title", bool(title), title.splitlines()[0] if title else (err or "browser-use did not report a page title"))
    res = {"ok": all(s["ok"] for s in steps), "steps": steps}
    try:
        os.makedirs(STATE, exist_ok=True)
        _atomic(os.path.join(STATE, "selftest.json"), json.dumps(res))
    except OSError: pass
    return res


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "run":
        r = Run(sys.argv[2])
        try: r.execute()
        except BaseException as ex:
            app_log().error(f"run={sys.argv[2]} engine crashed: {traceback.format_exc()}"); raise
    elif cmd == "resume":
        r = Run(sys.argv[2], resume=True)
        try: r.execute()
        except BaseException:
            app_log().error(f"run={sys.argv[2]} engine crashed on resume: {traceback.format_exc()}"); raise
    elif cmd == "ui-url":
        print(ui_url(*(sys.argv[2:4])))
    elif cmd == "ensure-ui":
        try:  # catch an account switch made while the dashboard was down
            sys.path.insert(0, os.path.join(PLUGIN, "skills", "delegating-to-cheap-models")); import accounts; accounts.poll()
        except Exception as e:
            app_log().error(f"account poll failed: {e}")
        up = ensure_ui(); print("up" if up else "down"); sys.exit(0 if up else 1)
    elif cmd == "account-add":
        sys.path.insert(0, os.path.join(PLUGIN, "skills", "delegating-to-cheap-models")); import accounts
        try: r = accounts.add_folder(" ".join(sys.argv[2:]))
        except ValueError as e: print(e); sys.exit(2)
        print(f"Folder: {r['folder']}\nLog in:  {r['login']}\nShortcut: {r['alias']}")
    elif cmd == "ui-port":
        print(config()["port"])
    elif cmd == "ui-host":
        print(config()["host"])
    elif cmd == "doctor":
        res = doctor()
        for ok, what, fix in res: print(("ok   " if ok else "FAIL ") + what + (f"  -> {fix}" if fix else ""))
        sys.exit(0 if all(o for o, _, _ in res) else 1)
    elif cmd == "swarm":          # the `testers` step of the swarm-test workflow: reads VAR_* and RUN_ID
        import swarm; sys.exit(swarm.main())
    elif cmd == "swarm-login":    # swarm-login <name> <count> <url>: open the kept profiles for signing in by hand
        import swarm; sys.exit(swarm.login(*sys.argv[2:5]))
    elif cmd == "validate":
        try: validate(parse(open(sys.argv[2]).read())); print("ok")
        except WorkflowError as e: print("\n".join(e.errors)); sys.exit(1)
    elif cmd == "verify":
        try: findings = verify_workflow(parse(open(sys.argv[2]).read()), sys.argv[3] if len(sys.argv) > 3 else None)
        except WorkflowError as e: print("\n".join(e.errors)); sys.exit(1)
        for f in findings:
            where = f" {' -> '.join(f['path'])}" if f["verdict"] == "broken" else ""
            print(f"{f['verdict']}{where}: {f['name']}")
        sys.exit(1 if any(f["verdict"] == "broken" for f in findings) else 0)
    elif cmd == "triggers":
        for t in list_triggers(): print(f"{'on ' if t['on'] else 'off'}  {t['workflow']}  {t['text']}")
    elif cmd == "fire":
        for r in fire_due(): print(f"{r['workflow']}#{r['index']} {r['reason']}: " + (f"started {r['run_id']}" if r["started"] else "refused: " + "; ".join(r["errors"])))
    elif cmd == "watch":          # one line for every run that ends, waits for a person or tries something again; until stopped
        import stats
        seen = {}
        while True:
            for line in stats.changes(seen): print(line, flush=True)
            time.sleep(10)
    elif cmd == "wave":           # the `work` step of the wave workflow: reads VAR_wave, RUN_ID, RUN_ORIGIN and the cwd
        import wave; sys.exit(wave.main())
    else:
        print(__doc__); sys.exit(2)
