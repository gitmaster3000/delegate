#!/usr/bin/env python3
"""Capabilities store: what a run may use (browser_use and MCP connectors), set up once and enabled per run.

Lives in $DELEGATE_STATE/capabilities.json. The global `base` is inherited by every run; a workflow's top-level
`capabilities:` block and a run parameter override it. Everything is off unless enabled: resolve() is the only place
that decides. Pure functions; no I/O beyond load/save."""
import copy, itertools, json, os, re, subprocess, sys

import engine
import engines

DEFAULTS = {"browser_use": {"available": True, "profile": "delegate"}, "connectors": [], "secrets": [],
            "base": {}, "proposals_enabled": False, "preferences": {}}
# The secret-name rule, kept in step with mcp/vault.py NAME_RE (not imported: that module reads capabilities).
SECRET_NAME = re.compile(r"[A-Z][A-Z0-9_]{1,63}")
VALUES = ("enabled", "disabled", True, False)
TIERS = ("ro", "sh", "rw")


class CapsError(Exception):
    pass


def _path():
    return os.path.join(engine.STATE, "capabilities.json")


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else copy.deepcopy(v)
    return out


def load():
    """The saved capabilities with the defaults filled in. A missing or corrupt file gives the defaults."""
    try:
        with open(_path()) as f:
            return _merge(DEFAULTS, json.load(f))
    except (OSError, ValueError):
        return copy.deepcopy(DEFAULTS)


def validate(caps):
    """Check the whole shape or raise CapsError. Returns caps."""
    if not isinstance(caps, dict): raise CapsError("capabilities must be a mapping")
    conns = caps.get("connectors") or []
    if not isinstance(conns, list): raise CapsError("`connectors` must be a list")
    for c in conns:
        if not isinstance(c, dict): raise CapsError("each connector must be a mapping")
        name = c.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9_-]+", name) or name == "browser_use":
            raise CapsError(f"connector name '{name}' must be a-z, 0-9, _ or - and not 'browser_use'")
        cmd, url = c.get("command"), c.get("url")
        if (cmd is None) == (url is None): raise CapsError(f"connector '{name}' needs exactly one of command or url")
        if cmd is not None and not (isinstance(cmd, list) and all(isinstance(x, str) for x in cmd)):
            raise CapsError(f"connector '{name}' command must be a list of strings")
        if url is not None and not isinstance(url, str): raise CapsError(f"connector '{name}' url must be a string")
        if not isinstance(c.get("env", {}), dict): raise CapsError(f"connector '{name}' env must be a mapping")
        if not isinstance(c.get("available", False), bool): raise CapsError(f"connector '{name}' available must be true or false")
        secrets_ = c.get("secrets") or []
        if not isinstance(secrets_, list): raise CapsError(f"connector '{name}' secrets must be a list")
        for s in secrets_:
            if not isinstance(s, str) or not SECRET_NAME.fullmatch(s):
                raise CapsError(f"connector '{name}' secret name '{s}' must start with a capital letter and use only A-Z, 0-9 and _")
        if secrets_ and url is not None: raise CapsError("url connectors cannot use secrets yet")
    secs = caps.get("secrets") or []
    if not isinstance(secs, list): raise CapsError("`secrets` must be a list")
    for s in secs:
        if not isinstance(s, dict): raise CapsError("each secret must be a mapping")
        if not isinstance(s.get("name"), str) or not SECRET_NAME.fullmatch(s["name"]):
            raise CapsError(f"secret name '{s.get('name')}' must start with a capital letter and use only A-Z, 0-9 and _")
    for k in ("base", "preferences"):
        if not isinstance(caps.get(k, {}), dict): raise CapsError(f"`{k}` must be a mapping")
    return caps


def save(caps):
    """Validate and write the file atomically, then refresh the generated opencode config. Raises CapsError on a bad shape."""
    validate(caps)
    os.makedirs(engine.STATE, exist_ok=True)
    engine._atomic(_path(), json.dumps(caps, indent=1))
    write_generated()


def set_preferences(update):
    """Save any subset of the known preferences, each validated first; an unknown key or a bad value raises CapsError and
    nothing is written. use_git, task_model/task_engine/reviewer (in preferences.defaults), ui_port/ui_host (in preferences.ui) and
    the top-level proposals_enabled are the allowed keys. Returns the stored subset."""
    if not isinstance(update, dict): raise CapsError("preferences must be a mapping of key to value")
    caps = load()
    prefs = caps["preferences"]
    out = {}
    for key, val in update.items():
        if key == "use_git":
            if not isinstance(val, bool): raise CapsError("use_git must be true or false")
            prefs["use_git"] = val
        elif key in ("task_model", "reviewer"):
            if not isinstance(val, str) or not val.strip(): raise CapsError(f"{key} must be a model name")
            prefs.setdefault("defaults", {})[key] = val.strip()
            val = val.strip()
        elif key == "task_engine":   # the engine the Settings task model runs on; empty is the default (OpenCode)
            if not isinstance(val, str) or (val.strip() and engines.unknown(val.strip())): raise CapsError(engines.unknown(str(val).strip()) or "task_engine must be an engine name")
            prefs.setdefault("defaults", {})[key] = val.strip()
            val = val.strip()
        elif key == "proposals_enabled":
            if not isinstance(val, bool): raise CapsError("proposals_enabled must be true or false")
            caps["proposals_enabled"] = val
        elif key == "ui_port":
            if type(val) is not int or not 1024 <= val <= 65535:
                raise CapsError("ui_port must be a whole number from 1024 to 65535")
            prefs.setdefault("ui", {})["port"] = val
        elif key == "ui_host":
            if val not in ("localhost", "127.0.0.1"):
                raise CapsError('ui_host must be "localhost" or "127.0.0.1"')
            prefs.setdefault("ui", {})["host"] = val
        else:
            raise CapsError(f"unknown preference '{key}'")
        out[key] = val
    save(caps)
    return out


def step_models(workflow):
    """The models picked on the dashboard for a workflow's steps: {step id: model}; "*" is the workflow's default,
    used by every agent step that has no pick of its own."""
    m = (load()["preferences"].get("step_models") or {}).get(workflow) or {}
    return {k: v for k, v in m.items() if isinstance(v, str) and v}


def step_engines(workflow):
    """The engines picked on the dashboard for a workflow's steps: {step id: engine}, "*" being the workflow's default."""
    m = (load()["preferences"].get("step_engines") or {}).get(workflow) or {}
    return {k: v for k, v in m.items() if isinstance(v, str) and v}


def workflow_groups():
    """The groups picked for shipped workflows: {workflow: group} (a person's own workflow says its group in its file)."""
    m = load()["preferences"].get("workflow_groups") or {}
    return {k: v for k, v in m.items() if isinstance(v, str) and v}


def set_workflow_group(workflow, group):
    """Keep the group of a shipped workflow; an empty one takes it off."""
    if not isinstance(workflow, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", workflow): raise CapsError("workflow must be a name")
    caps = load()
    groups = caps["preferences"].setdefault("workflow_groups", {})
    if group: groups[workflow] = str(group)
    else: groups.pop(workflow, None)
    save(caps)


def rename_workflow(old, new):
    """Move what the preferences keep under a workflow's name to its new name."""
    caps = load()
    for key in ("step_models", "step_engines", "workflow_groups"):
        kept = caps["preferences"].get(key) or {}
        if old in kept: kept[new] = kept.pop(old)
    save(caps)


def set_step_model(workflow, step, model, engine=None):
    """The default model, and engine, of one workflow step, picked on the dashboard; an empty one goes back to what the
    workflow file says (an engine of None is left as it is). The step "*" sets the workflow's default for every step without its own pick. Returns the
    workflow's stored model picks."""
    for label, v in (("workflow", workflow), ("step", step)):
        # a step may also be "*", or an agent of a parallel step: "<step>.<agent>"
        if not isinstance(v, str) or not (re.fullmatch(r"[A-Za-z0-9_-]+", v) or (label == "step" and re.fullmatch(r"\*|[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", v))):
            raise CapsError(f"{label} must be a name")
    if not isinstance(model, str) or len(model) > 120 or re.search(r"\s", model.strip()): raise CapsError("model must be a model name")
    if engine is not None and (not isinstance(engine, str) or len(engine) > 40 or re.search(r"\s", engine.strip())): raise CapsError("engine must be an engine name")
    caps = load()
    picks = caps["preferences"].setdefault("step_models", {}).setdefault(workflow, {})
    if model.strip(): picks[step] = model.strip()
    else: picks.pop(step, None)
    if engine is not None:   # None leaves the engine pick as it is
        eng = caps["preferences"].setdefault("step_engines", {}).setdefault(workflow, {})
        if engine.strip(): eng[step] = engine.strip()
        else: eng.pop(step, None)
    save(caps)
    return dict(picks)


def set_use_git(on):
    """Turn git (one worktree and branch per run) on or off for every run. Returns the stored value."""
    set_preferences({"use_git": on})
    return on


def servers(caps):
    """Names that are set up and available: browser_use first, then the available connectors in order."""
    out = ["browser_use"] if (caps.get("browser_use") or {}).get("available") else []
    return out + [c["name"] for c in caps.get("connectors") or [] if c.get("available")]


def _resolve(run_caps, workflow_caps, caps):
    """Merge the three layers without checking the variant set (variant_sets uses this to avoid a loop).
    Raises CapsError for a value that is not enabled/disabled, an unknown name, or one that is not set up."""
    for layer in (run_caps, workflow_caps):
        if layer is not None and not isinstance(layer, dict): raise CapsError("capabilities must be a mapping of name -> enabled/disabled")
    names = ["browser_use"] + [c["name"] for c in caps.get("connectors") or []]
    merged, source = {}, {}
    for layer_name, layer in (("defaults", caps.get("base")), ("workflow", workflow_caps), ("run", run_caps)):
        for k, v in (layer or {}).items():
            if k in ("profile", "window"): continue
            if k not in names: raise CapsError(f"unknown capability '{k}'")
            if v not in VALUES: raise CapsError(f"'{k}' must be enabled or disabled")
            merged[k] = v; source[k] = layer_name
    enabled = [k for k, v in merged.items() if v in ("enabled", True)]
    available = servers(caps)
    for k in enabled:
        if k not in available: raise CapsError(f"{k} is not set up")
    profile = (run_caps or {}).get("profile") or (workflow_caps or {}).get("profile") or (caps.get("browser_use") or {}).get("profile")
    out = {"enabled": sorted(enabled), "profile": profile, "source": {k: source[k] for k in enabled}}
    window = (run_caps or {}).get("window")   # a run's place among tiled browser windows: {"slot": 2, "of": 5}
    if window is not None:
        ok = isinstance(window, dict) and set(window) == {"slot", "of"} and all(type(window[k]) is int for k in ("slot", "of"))
        if not ok or not 1 <= window["slot"] <= window["of"] <= 8:
            raise CapsError("`window` must be {slot, of} with 1 <= slot <= of <= 8")
        out["window"] = window
    return out


def variant_sets(caps):
    """Every enabled set the generated config needs. Up to five servers: every non-empty combination. Above five: each
    single server, all of them together, the base's enabled set, every installed workflow's `capabilities` set, and
    every loaded agent's own `tools` set."""
    srv = servers(caps)
    if len(srv) <= 5:
        out = []
        for r in range(1, len(srv) + 1):
            for combo in itertools.combinations(srv, r):
                out.append(sorted(combo))
        return out
    sets = [[s] for s in srv] + [sorted(srv)]
    def add(names):
        names = sorted(names)
        if names and names not in sets: sets.append(names)
    try: add(_resolve(None, None, caps)["enabled"])
    except CapsError: pass
    for w in engine.list_named():
        try: doc = engine.validate(engine.parse(engine.load_named(w["name"])))
        except Exception: continue
        try: add(_resolve(None, doc.get("capabilities"), caps)["enabled"])
        except CapsError: continue
    for ag in engine.load_agents().values():
        tools = ag.get("tools") or []
        if tools and all(t in srv for t in tools): add(tools)
    return sets


def resolve(run_caps, workflow_caps, caps):
    """Which capabilities a run may use: run parameter beats workflow beats base; missing means disabled.
    Returns {enabled, profile, source} where source names the layer each enabled name came from.
    Raises CapsError for a value that is not enabled/disabled, an unknown name, one that is not set up, or an enabled
    combination that has no variant in the generated config."""
    out = _resolve(run_caps, workflow_caps, caps)
    sets = variant_sets(caps)
    if out["enabled"] and out["enabled"] not in sets:
        combos = "; ".join("+".join(s) for s in sets) or "none"
        raise CapsError(f"no variant for the combination {', '.join(out['enabled'])}; available combinations: {combos}")
    return out


def agent_name(tier, enabled, role=None):
    """The opencode agent a step runs as: `role` (a named agent, e.g. "reviewer") when the step names one, else the
    plain tier; with capabilities enabled, that base name's allowed-set variant."""
    base = role or tier
    return base if not enabled else f"{base}--on-{'+'.join(sorted(enabled))}"


def variant_loaded(agent):
    """True when the running opencode service already has an agent with that name. Without a UI (tests) assume yes."""
    if os.environ.get("DELEGATE_NO_UI"): return True
    try:
        out = subprocess.run(["opencode", "debug", "agents"], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return agent in out


def _base_config():
    """The static opencode config with {PLUGIN} filled in. The Claude subscription models run through a node package
    (provider/); without its node_modules they are left out, so OpenRouter models work with no node on the machine."""
    skill = os.path.join(engine.PLUGIN, "skills", "delegating-to-cheap-models")
    with open(os.path.join(skill, "opencode.json")) as f:
        cfg = json.loads(f.read().replace("{PLUGIN}", engine.PLUGIN))
    if not os.path.isdir(os.path.join(skill, "provider", "node_modules")):
        for name in [p for p in cfg.get("provider") or {} if p.startswith("claude-code")]:
            del cfg["provider"][name]
    return cfg


def _claude_server(entry):
    """An opencode `mcp` entry as Claude Code names it (`mcpServers`). Claude Code starts its own copy of the server."""
    if entry.get("type") == "remote":
        return {"type": "http", "url": entry["url"]}
    cmd = list(entry.get("command") or [])
    out = {"type": "stdio", "command": cmd[0], "args": cmd[1:]}
    if entry.get("environment"): out["env"] = dict(entry["environment"])
    return out


def _connector_entry(c):
    if c.get("url"):
        e = {"type": "remote", "url": c["url"]}
    else:
        cmd = list(c.get("command") or [])
        if c.get("secrets"):
            # run through the secret store so the values reach the process as the environment, never as arguments
            cmd = [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vault.py"),
                   "exec", *c["secrets"], "--", *cmd]
        e = {"type": "local", "command": cmd}
    if c.get("env"): e["environment"] = dict(c["env"])
    return e


def render_opencode(base, caps, enabled_sets, agents=None):
    """The opencode config: an mcp entry per available server, deny-all of those servers for the plain ro/sh/rw tiers,
    one variant agent per enabled set that allows exactly that set (and keeps the tier's own rules), and one opencode
    agent per loaded agent (`agents`, from engine.load_agents()): a copy of its tier's entry, so the tier's
    permissions hold, with its own description and prompt (its instructions), plus the same capability variants as a
    tier gets. Claude Code runs its own tools and never sees these servers, so the Claude provider is handed a
    `bridge`: every server in Claude Code's form, which variant may use which, and where agents.sh records the agent
    of a Claude session (provider/mcp.js)."""
    cfg = copy.deepcopy(base)
    profile = (caps.get("browser_use") or {}).get("profile", "delegate")
    avail = servers(caps)
    mcp = cfg.setdefault("mcp", {})
    for name in avail:
        if name == "browser_use":
            import browser
            mcp[name] = browser.mcp_entry(profile)
        else:
            conn = next((c for c in caps.get("connectors") or [] if c.get("name") == name), None)
            if conn: mcp[name] = _connector_entry(conn)
    agent_cfg = cfg.setdefault("agent", {})
    granted = {}   # variant agent -> the servers it allows
    for tier in TIERS:
        e = agent_cfg.setdefault(tier, {})
        e.setdefault("description", f"{tier} tier")
        e.setdefault("mode", "primary")
        perm = e.setdefault("permission", {})
        for s in avail: perm[f"{s}_*"] = "deny"
    for set_ in enabled_sets:
        allowed = set(set_)
        for tier in TIERS:
            name = agent_name(tier, list(set_))
            if name == tier: continue   # an empty set is the plain tier, already covered
            e = copy.deepcopy(agent_cfg[tier])
            perm = e.setdefault("permission", {})
            for s in avail:
                if s in allowed: perm.pop(f"{s}_*", None)
                else: perm[f"{s}_*"] = "deny"
            agent_cfg[name] = e
            granted[name] = sorted(allowed)
    for role, ag in (agents or {}).items():
        base_e = copy.deepcopy(agent_cfg[ag["tier"]])   # the role's tier, with that tier's deny-all already applied
        base_e["description"] = ag.get("description", "")
        base_e["prompt"] = ag["instructions"]
        agent_cfg[role] = base_e
        for set_ in enabled_sets:
            allowed = set(set_)
            name = agent_name(ag["tier"], list(set_), role=role)
            if name == role: continue   # an empty set is the plain role, already covered
            e = copy.deepcopy(base_e)
            perm = e.setdefault("permission", {})
            for s in avail:
                if s in allowed: perm.pop(f"{s}_*", None)
                else: perm[f"{s}_*"] = "deny"
            agent_cfg[name] = e
            granted[name] = sorted(allowed)
    claude = (cfg.get("provider") or {}).get("claude-code")
    if claude is not None:
        claude.setdefault("options", {})["bridge"] = {
            "servers": {name: _claude_server(mcp[name]) for name in avail if name in mcp},
            "agents": granted, "sessions": os.path.join(engine.STATE, "claude-sessions")}
    return cfg


def generated_path():
    """Where the generated opencode config lives (STATE/opencode.generated.json)."""
    return os.path.join(engine.STATE, "opencode.generated.json")


def write_generated():
    """Render the generated opencode config from the global settings only (capabilities.json plus the static opencode.json),
    never from a run: the enabled sets are variant_sets(caps). Writes STATE/opencode.generated.json (mode 0600, no secrets)
    only when the content changed, and returns its path."""
    caps = load()
    cfg = render_opencode(_base_config(), caps, variant_sets(caps), engine.load_agents())
    path = generated_path()
    data = json.dumps(cfg, indent=2)
    os.makedirs(engine.STATE, exist_ok=True)
    try:
        if open(path).read() == data: return path
    except OSError:
        pass
    engine._atomic(path, data)
    os.chmod(path, 0o600)
    return path
