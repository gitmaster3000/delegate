#!/usr/bin/env python3
"""Claude and ChatGPT accounts: login state and subscription quota per config folder.
Both Claude and ChatGPT quota read through `qove-daemon runtime usage <provider> --home PATH`.
Claude identity (name/email) still read through `claude auth status`. No token is ever read or stored."""
import contextlib, fcntl, json, os, re, shutil, subprocess, tempfile, time

PLUGIN = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _claude_bin():
    """`claude` on PATH, else where the installer puts it: a server started from the desktop app has no ~/.local/bin on PATH."""
    return shutil.which("claude") or next((p for p in (os.path.expanduser("~/.local/bin/claude"), "/opt/homebrew/bin/claude", "/usr/local/bin/claude") if os.access(p, os.X_OK)), "claude")


def _daemon_bin():
    """The plugin's own `qove-daemon`, or the one DELEGATE_ENGINE_BIN names."""
    return os.environ.get("DELEGATE_ENGINE_BIN") or os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "bin", "qove-daemon")


def _default():
    return os.path.expanduser("~/.claude")


def _default_codex_home():
    return os.path.expanduser("~/.codex")


def _config_folders():
    try: return json.load(open(os.path.join(PLUGIN, "config.json"))).get("accounts", {}).get("folders") or []
    except (OSError, ValueError, AttributeError): return []


def folders():
    """Config folders to read: ~/.claude first, then plugin config.json accounts.folders[].path."""
    out = [_default()]
    for f in _config_folders():
        p = os.path.expanduser(f.get("path") or "") if isinstance(f, dict) else ""
        if p and p not in out: out.append(p)
    return out


def _run(folder, *args):
    env = dict(os.environ)
    env.pop("CLAUDE_CONFIG_DIR", None)
    if folder != _default(): env["CLAUDE_CONFIG_DIR"] = folder
    r = subprocess.run([_claude_bin(), *args], capture_output=True, text=True, timeout=40, stdin=subprocess.DEVNULL, env=env)
    if r.returncode != 0: raise RuntimeError(f"claude {args[0]} exited {r.returncode}")
    return r.stdout


def read_folder(path):
    """The account logged in to one config folder (identity only, from `claude auth status`).
    "error" is True when `claude auth status` could not be read at all (timeout, missing, bad output): unknown, not logged out.
    Quota comes separately from the daemon."""
    out = {"folder": path, "logged_in": False, "id": None, "email": None, "plan_tier": None, "error": False}
    try:
        a = json.loads(_run(path, "auth", "status"))
        if not isinstance(a, dict): raise ValueError("auth status is not an object")
    except Exception:
        return {**out, "error": True}
    if not a.get("loggedIn") or not a.get("email"): return out
    out.update(logged_in=True, id=f"{a['email']}|{a.get('orgId') or ''}", email=a["email"], plan_tier=a.get("planTier"))
    return out


def _read_daemon(provider, home, timeout=15):
    """Shared daemon call for `qove-daemon runtime usage <provider> --home PATH`.
    Returns parsed dict or an error dict. Claude calls get 45 s timeout."""
    bin = _daemon_bin()
    if not shutil.which(bin) and not os.access(bin, os.X_OK):
        return {"login": "unknown", "account_key": None, "plan": None, "windows": None,
                "checked_at": int(time.time()), "read_at": None, "error": "missing", "home": home}
    try:
        r = subprocess.run([bin, "runtime", "usage", provider, "--home", home],
                           capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except (FileNotFoundError, PermissionError):
        return {"login": "unknown", "account_key": None, "plan": None, "windows": None,
                "checked_at": int(time.time()), "read_at": None, "error": "missing", "home": home}
    except subprocess.TimeoutExpired:
        return {"login": "unknown", "account_key": None, "plan": None, "windows": None,
                "checked_at": int(time.time()), "read_at": None, "error": "timeout", "home": home}
    if r.returncode == 2:
        return {"login": "unknown", "account_key": None, "plan": None, "windows": None,
                "checked_at": int(time.time()), "read_at": None, "error": "old", "home": home}
    if r.returncode != 0:
        return {"login": "unknown", "account_key": None, "plan": None, "windows": None,
                "checked_at": int(time.time()), "read_at": None, "error": "failed", "home": home}
    try:
        d = json.loads(r.stdout.strip().split("\n")[-1])  # last JSON line
    except (ValueError, json.JSONDecodeError):
        return {"login": "unknown", "account_key": None, "plan": None, "windows": None,
                "checked_at": int(time.time()), "read_at": None, "error": "bad output", "home": home}
    if not isinstance(d, dict) or d.get("v") != 1:
        return {"login": "unknown", "account_key": None, "plan": None, "windows": None,
                "checked_at": int(time.time()), "read_at": None, "error": "bad version", "home": home}

    login = d.get("login", "unknown")
    key = d.get("account_key")
    read_at = d.get("read_at")  # epoch seconds, nullable
    checked_at = d.get("checked_at") or int(time.time())

    windows = None
    if d.get("windows") and login == "in":
        windows = []
        for w in d["windows"]:
            kind = w.get("kind", "")
            used = w.get("used_pct")
            reset = w.get("reset_at")  # epoch seconds
            label = w.get("label")  # for week_model rows
            if isinstance(used, (int, float)) and isinstance(reset, (int, float)):
                entry = {"kind": kind, "used_pct": used, "reset_at": reset}
                if kind == "week_model" and label:
                    entry["label"] = label
                else:
                    entry["label"] = kind
                windows.append(entry)

    return {"login": login, "account_key": key, "plan": d.get("plan"), "windows": windows,
            "checked_at": checked_at, "read_at": read_at, "error": d.get("error"), "home": home}


def _read_codex(home):
    return _read_daemon("codex", home, timeout=15)


def _read_claude(home):
    """Claude subscription quota via `qove-daemon runtime usage claude --home PATH`."""
    return _read_daemon("claude", home, timeout=45)


# ---------------------------------------------------------------- state: accounts, login timeline, last readings

def _state_file():
    return os.path.join(os.environ.get("DELEGATE_STATE") or os.path.expanduser("~/.local/state/delegate"), "accounts.json")


def _empty():
    return {"accounts": {}, "timeline": [], "snapshots": {}, "live": []}


def _valid(s):
    return (isinstance(s, dict) and isinstance(s.get("accounts", {}), dict) and isinstance(s.get("snapshots", {}), dict)
            and isinstance(s.get("live", []), list) and isinstance(s.get("timeline", []), list)
            and all(isinstance(t, dict) and isinstance(t.get("folder"), str) and isinstance(t.get("from"), (int, float)) and "id" in t
                    for t in s.get("timeline", []))
            and all(isinstance(a, dict) and isinstance(a.get("name"), str) for a in s.get("accounts", {}).values()))


def load():
    """accounts.json, or the empty shape when it is missing, unreadable or not the expected shape."""
    try:
        s = json.load(open(_state_file()))
    except (OSError, ValueError):
        return _empty()
    return {**_empty(), **s} if _valid(s) else _empty()


def save(state):
    path = _state_file()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".accounts-", suffix=".tmp")
    with os.fdopen(fd, "w") as f: json.dump(state, f, indent=1)
    os.replace(tmp, path)


@contextlib.contextmanager
def _locked():
    """One writer at a time across threads and processes (the dashboard and `engine.py ensure-ui`)."""
    path = _state_file() + ".lock"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try: yield
        finally: fcntl.flock(f, fcntl.LOCK_UN)


def _folder_names():
    return {os.path.expanduser(f["path"]): f["name"] for f in _config_folders() if isinstance(f, dict) and f.get("path") and f.get("name")}


def _last(state, folder):
    entries = [t for t in state["timeline"] if t["folder"] == folder]
    return entries[-1] if entries else None


def poll(now_ms=None):
    """Read every folder once; record new accounts, the latest reading of each, and login changes per folder.
    Claude identity from `claude auth status`, quota from `qove-daemon runtime usage claude`.
    ChatGPT from `qove-daemon runtime usage codex`."""
    now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    # Claude: identity from auth status (per folder), quota from daemon
    auth_readings = {r["folder"]: r for r in [read_folder(f) for f in folders()]}
    daemon_readings = []
    for f in folders():
        dr = _read_claude(f)
        # Build a merged reading: identity from auth, quota from daemon
        auth = auth_readings.get(f, {})
        dr_id = dr.get("account_key")  # daemon's stable key
        auth_id = auth.get("id")       # auth-status identity (email|org)
        daemon_readings.append({
            "provider": "claude",
            "folder": f,  # use the expanded folder path, not daemon's tilde response
            "logged_in": dr.get("login") == "in" and bool(dr_id) and (auth.get("logged_in") or auth.get("error")),
            "id": dr_id,  # account key from daemon is the canonical ID
            "plan": dr.get("plan"),
            "windows": dr.get("windows"),
            "read_at": dr.get("read_at"),
            "checked_at": dr.get("checked_at"),
            "error": dr.get("error") or (dr.get("login") == "unknown"),
            # Identity fields from auth status (not in daemon reply)
            "email": auth.get("email"),
            "plan_tier": auth.get("plan_tier"),
            "auth_id": auth_id,  # for migration matching
        })
    # ChatGPT / Codex
    codex_home = _default_codex_home()
    codex = _read_codex(codex_home)
    daemon_readings.append({"provider": "codex",
                     "folder": codex_home,
                     "logged_in": codex.get("login") == "in",
                     "id": codex.get("account_key"),
                     "plan": codex.get("plan"),
                     "windows": codex.get("windows"),
                     "read_at": codex.get("read_at"),
                     "checked_at": codex.get("checked_at"),
                     "error": codex.get("error") or (codex.get("login") == "unknown")})
    with _locked():
        return _merge(load(), daemon_readings, now_ms)


def _merge(state, readings, now_ms):
    names, live = _folder_names(), []
    for r in readings:
        folder = r["folder"]
        provider = r.get("provider", "claude")
        rid = r.get("id")  # daemon account_key: the canonical account ID
        if r.get("error"):
            # Preserve old snapshots for known accounts on error
            continue
        last = _last(state, folder)
        last_id = last["id"] if last else None
        if r["logged_in"] and rid:
            live.append(rid)
            if rid not in state["accounts"]:
                # Migration: if this folder had a previous account under a legacy ID (email|org),
                # and the auth-status identity still matches that same identity, migrate.
                migrated = False
                auth_id = r.get("auth_id")
                if auth_id and last_id and last_id != rid and last_id in state["accounts"]:
                    old = state["accounts"][last_id]
                    if old.get("email") == r.get("email") and old.get("plan_tier") == r.get("plan_tier"):
                        state["accounts"][rid] = old
                        del state["accounts"][last_id]
                        for t in state["timeline"]:   # past chats keep their account
                            if t["id"] == last_id: t["id"] = rid
                        # Update any snapshots from old key to new
                        if last_id in state["snapshots"]:
                            state["snapshots"][rid] = state["snapshots"].pop(last_id)
                        migrated = True
                if not migrated:
                    name = names.get(folder)
                    if not name:
                        name = "ChatGPT" if provider == "codex" else (r.get("email") or "").split("@")[0]
                    acc = {"name": name, "first_seen": now_ms, "provider": provider}
                    if provider == "codex":
                        acc["plan"] = r.get("plan")
                    else:
                        acc["email"] = r.get("email")
                        acc["plan_tier"] = r.get("plan_tier")
                    state["accounts"][rid] = acc
            if provider == "codex":
                state["accounts"][rid]["plan"] = r.get("plan")
            else:
                state["accounts"][rid]["plan_tier"] = r.get("plan_tier")
                state["accounts"][rid]["email"] = r.get("email")
            if r["windows"]:
                read_at_ms = int(r.get("read_at") * 1000) if r.get("read_at") else now_ms
                state["snapshots"][rid] = {"windows": r["windows"], "read_at": read_at_ms}
        elif r.get("logged_in") is False and rid is None and last_id:
            # Explicit logout or switch to signed-out
            pass  # timeline already handled below
        if (last_id or None) != rid and (last_id or rid):
            state["timeline"].append({"folder": folder, "id": rid, "from": now_ms})
    state["live"] = sorted(set(live))
    save(state)
    return state


def account_at(folder, ts_ms, state=None):
    """Id of the account logged in to `folder` at `ts_ms`, or None (before tracking, or logged out)."""
    state = state or load()
    hit = None
    for t in state["timeline"]:
        if t["folder"] == folder and t["from"] <= ts_ms: hit = t["id"]
    return hit


def rename(account_id, name):
    name = (name or "").strip()
    if not name: raise ValueError("a name is required")
    with _locked():
        state = load()
        if account_id not in state["accounts"]: raise ValueError("unknown account")
        state["accounts"][account_id]["name"] = name
        save(state)


# ---------------------------------------------------------------- cards

def reset_ts(resets, now=None):
    """Reset time in seconds from a /usage reset string like 'Nov 7 at 1:09am (Europe/Berlin)', or None if unreadable."""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    m = re.match(r"(\w+ \d+) at (\d+)(?::(\d+))?(am|pm) \(([^)]+)\)", resets or "")
    if not m: return None
    try:
        tz = ZoneInfo(m.group(5))
        cur = datetime.fromtimestamp(now if now is not None else time.time(), tz)
        t = datetime.strptime(f"{m.group(1)} {cur.year} {m.group(2)}:{m.group(3) or '00'}{m.group(4)}", "%b %d %Y %I:%M%p").replace(tzinfo=tz)
        if t < cur - timedelta(days=1): t = t.replace(year=cur.year + 1)
        return t.timestamp()
    except Exception:
        return None


def cards(state=None, live_ids=None, now=None):
    """One card per known account: the ~/.claude account first, then by name.
    Accounts not logged in anywhere show their last reading; a window whose reset time has
    passed shows as reset (0% used). ChatGPT (provider=codex) cards appear before Claude cards."""
    state = state or load()
    live = set(live_ids if live_ids is not None else state.get("live") or [])
    now = now if now is not None else time.time()
    main = (_last(state, _default()) or {}).get("id")
    out = []
    for aid, a in state["accounts"].items():
        provider = a.get("provider", "claude")
        snap = state["snapshots"].get(aid) or {}
        windows = []
        read_at = snap.get("read_at") / 1000 if snap.get("read_at") else None
        for w in snap.get("windows") or []:
            kind = w.get("kind", "")
            used = w.get("used_pct", 0)
            reset_epoch = w.get("reset_at")
            label_from_w = w.get("label")

            if provider == "codex":
                label = {"session": "This session", "week": "This week"}.get(kind, kind)
                passed = aid not in live and isinstance(reset_epoch, (int, float)) and reset_epoch < now
                pct = 0 if passed else used
                windows.append({"kind": kind, "label": label, "pct": pct, "left": 100 - pct,
                                "resets": reset_epoch, "reset_at": reset_epoch, "reset_passed": passed})
            elif kind:   # Daemon-format Claude window (has "kind")
                if kind == "week_model" and label_from_w:
                    # week_model rows show as "This week, <label>"
                    display_label = f"This week, {label_from_w}"
                else:
                    display_label = {"session": "This session", "week": "This week"}.get(kind, kind)
                passed = aid not in live and isinstance(reset_epoch, (int, float)) and reset_epoch < now
                pct = 0 if passed else used
                windows.append({"kind": kind, "label": display_label, "pct": pct, "left": 100 - pct,
                                "resets": reset_epoch, "reset_at": reset_epoch, "reset_passed": passed})
            else:
                # Legacy Claude format (label, pct, resets as text string)
                r = reset_ts(w.get("resets"), read_at) if read_at else None
                passed = aid not in live and r is not None and r < now
                pct = 0 if passed else w.get("pct", 0)
                windows.append({"label": w.get("label", ""), "pct": pct, "left": 100 - pct,
                                "resets": w.get("resets", ""), "reset_passed": passed})

        stale = False
        if read_at is not None and snap.get("read_at"):
            stale = (aid not in live) or ((now * 1000) - snap["read_at"] > 120000)

        card = {"id": aid, "name": a["name"], "provider": provider, "live": aid in live,
                "read_at": snap.get("read_at"), "windows": windows, "stale": stale}
        if provider == "codex":
            card["plan"] = a.get("plan")
        else:
            card["email"] = a.get("email")
            card["plan_tier"] = a.get("plan_tier")
        out.append(card)

    # Sort: ChatGPT before Claude, then ~/.claude account first within Claude, then by name
    def _sort(c):
        p = 0 if c.get("provider") == "codex" else 1  # ChatGPT first
        is_main = 1 if c["id"] != main else 0
        return (p, is_main, c["name"].lower())
    return sorted(out, key=_sort)


def add_folder(name):
    """Make ~/.claude-<slug> for a second account and list it in the plugin config. Returns the lines the person runs."""
    slug = re.sub(r"[^a-z0-9-]+", "-", (name or "").strip().lower()).strip("-")
    if not slug: raise ValueError("give the account a name with letters or digits")
    short = f"~/.claude-{slug}"
    os.makedirs(os.path.expanduser(short), exist_ok=True)
    path = os.path.join(PLUGIN, "config.json")
    try: cfg = json.load(open(path))
    except (OSError, ValueError): cfg = {}
    fl = cfg.setdefault("accounts", {}).setdefault("folders", [])
    if not any(isinstance(f, dict) and os.path.expanduser(f.get("path") or "") == os.path.expanduser(short) for f in fl):
        fl.append({"path": short, "name": name.strip()})
        with open(path + ".tmp", "w") as f: json.dump(cfg, f, indent=2)
        os.replace(path + ".tmp", path)
    return {"folder": short, "login": f"CLAUDE_CONFIG_DIR={short} claude /login",
            "alias": f"alias claude-{slug}='CLAUDE_CONFIG_DIR={short} claude'"}
