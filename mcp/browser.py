#!/usr/bin/env python3
"""Browser engine: browser-use on PATH or in the state venv, Chrome profiles, and a visible Chrome launch.

The agent drives Chrome over CDP in a profile folder of its own. Chrome refuses remote debugging on its own
user-data dir, so only the delegate profile is launched here; for any other profile browser-use attaches to the user's
running Chrome by itself (own_profile_ready says whether Chrome's one-time remote-debugging tick is in place).

Every run gets a Chrome of its own (start_run_browser): its own profile folder under $DELEGATE_STATE/chrome-profiles,
its own CDP port and its own window, closed and removed when the run ends (stop_run_browser). `delegate:<name>` is a
kept profile: its folder and login stay between runs, and one run at a time may use it. opencode starts one browser-use
MCP server per working folder, so the port belongs to the run's folder (port_for) and the MCP entry is this file run
as `browser.py mcp`, which looks the port up when the server starts. $DELEGATE_STATE/chrome-profile is the profile of
the setup self-test. Process starts go through _spawn / _run so tests patch them.

Reads engine.STATE at call time, so tests can point it at a temp dir."""
import fcntl, json, os, re, select, shutil, signal, socket, subprocess, sys, time

import engine

CHROME_DIR = os.path.expanduser("~/Library/Application Support/Google/Chrome" if sys.platform == "darwin" else "~/.config/google-chrome")
CHROME_APP = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
DELEGATE_NAME = "Delegate agent"
ACCENT = -38400


class BrowserError(Exception):
    pass


_PIPES = {}   # pid -> the DevTools pipe of a Chrome started with an extension; Chrome exits when it closes


def _spawn(cmd, extension=None):
    """Start a detached process, return its pid. Tests patch this so no real Chrome starts.

    Branded Chrome ignores --load-extension, so an `extension` folder is loaded the supported way: over the DevTools
    pipe (Chrome's fds 3 and 4) with Extensions.loadUnpacked. The pipe stays open as long as this process lives,
    because Chrome exits when it closes: a run's Chrome never outlives its engine."""
    io = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    if not extension:
        return subprocess.Popen(cmd, **io).pid
    to_r, to_w = os.pipe()
    from_r, from_w = os.pipe()
    high = [fcntl.fcntl(fd, fcntl.F_DUPFD, 20) for fd in (to_r, from_w)]   # clear of 3 and 4 before they are set in the child
    try:
        pid = subprocess.Popen(cmd + ["--remote-debugging-pipe", "--enable-unsafe-extension-debugging"], pass_fds=(3, 4),
                               preexec_fn=lambda: (os.dup2(high[0], 3), os.dup2(high[1], 4)), **io).pid
    except OSError:
        os.close(to_w); os.close(from_r)
        raise
    finally:
        for fd in (to_r, from_w, *high):
            os.close(fd)
    _PIPES[pid] = {"to": to_w, "from": from_r, "id": 0, "buf": b""}
    try:   # best effort: without the extension the run still works, only its bar is missing
        _pipe_call(pid, "Extensions.loadUnpacked", {"path": extension})
    except (OSError, BrowserError):
        pass
    return pid


def keep_alive(pid):
    """Hand the DevTools pipe this process holds for `pid` to a small detached process that keeps Chrome's input open
    and reads its output until Chrome exits, then exits, so a task's Chrome outlives the worker turn that started it.
    Returns False when this process holds no pipe for `pid` (a plain Chrome, or none of ours)."""
    p = _PIPES.pop(pid, None)
    if not p: return False
    high = [fcntl.fcntl(fd, fcntl.F_DUPFD, 20) for fd in (p["from"], p["to"])]   # clear of 3 and 4 before they are set in the child
    try:
        subprocess.Popen([sys.executable, "-c", "import os\nwhile os.read(3, 65536): pass"], pass_fds=(3, 4),
                         preexec_fn=lambda: (os.dup2(high[0], 3), os.dup2(high[1], 4)),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    finally:
        for fd in (p["from"], p["to"], *high): os.close(fd)
    return True


def _pipe_call(pid, method, params=None, session=None, timeout=15):
    """One DevTools command over the pipe of a Chrome started by _spawn with an extension; returns its result.
    Raises BrowserError when Chrome answers with an error or not at all."""
    p = _PIPES.get(pid)
    if not p:
        raise BrowserError("that Chrome has no DevTools pipe")
    p["id"] += 1
    msg = {"id": p["id"], "method": method, "params": params or {}}
    if session:
        msg["sessionId"] = session
    os.write(p["to"], json.dumps(msg).encode() + b"\0")
    end = time.time() + timeout
    while time.time() < end:
        while b"\0" in p["buf"]:
            raw, p["buf"] = p["buf"].split(b"\0", 1)
            try:
                reply = json.loads(raw)
            except ValueError:
                continue
            if reply.get("id") == p["id"]:   # anything else is an event or a late answer
                if "error" in reply:
                    raise BrowserError(f"{method}: {reply['error'].get('message')}")
                return reply.get("result") or {}
        if select.select([p["from"]], [], [], 0.5)[0]:
            chunk = os.read(p["from"], 65536)
            if not chunk:
                break
            p["buf"] += chunk
    raise BrowserError(f"{method}: Chrome did not answer")


MIN_WINDOW_WIDTH = 500   # Chrome does not make a window narrower than this


def grid_cell(slot, of, screen):
    """Where window `slot` (1-based) of `of` goes on `screen` ({left, top, width, height}: the usable area): a grid
    that fills the screen, no window over another. Up to three sit side by side, more make two rows, and rows are
    added while the windows would be narrower than Chrome allows."""
    rows = 1 if of <= 3 else 2
    while rows < of and screen["width"] // -(-of // rows) < MIN_WINDOW_WIDTH:
        rows += 1
    cols = -(-of // rows)
    w, h = screen["width"] // cols, screen["height"] // rows
    row, col = divmod(slot - 1, cols)
    return {"left": screen["left"] + col * w, "top": screen["top"] + row * h, "width": w, "height": h}


def place_window(pid, slot, of):
    """Tile the window of a run's Chrome: read the real screen over DevTools, then put the window in its grid cell,
    never minimised. Returns the cell, or None when it could not be done (the run goes on with Chrome's own placement)."""
    try:
        page = None
        for _ in range(20):   # the first window takes a moment to exist
            page = next((t["targetId"] for t in _pipe_call(pid, "Target.getTargets").get("targetInfos", []) if t.get("type") == "page"), None)
            if page:
                break
            time.sleep(0.5)
        session = _pipe_call(pid, "Target.attachToTarget", {"targetId": page, "flatten": True})["sessionId"]
        screen = json.loads(_pipe_call(pid, "Runtime.evaluate", {"returnByValue": True, "expression":
                            "JSON.stringify({left: screen.availLeft, top: screen.availTop, width: screen.availWidth, height: screen.availHeight})"},
                            session)["result"]["value"])
        window = _pipe_call(pid, "Browser.getWindowForTarget", {"targetId": page}, None)["windowId"]
        cell = grid_cell(slot, of, screen)
        _pipe_call(pid, "Browser.setWindowBounds", {"windowId": window, "bounds": {**cell, "windowState": "normal"}}, None)
        return cell
    except Exception:
        return None


def _run(cmd):
    """Run a short command to completion (install helpers). Tests patch this."""
    return subprocess.run(cmd, capture_output=True, text=True, timeout=600)


def profile_dir(profile):
    """`delegate` lives in the state dir; any other value is a directory under Chrome's user-data dir."""
    if profile == "delegate":
        return os.path.join(engine.STATE, "chrome-profile")
    for p in list_chrome_profiles():
        if p["id"] == profile or p["name"] == profile:
            return p["path"]
    return os.path.join(CHROME_DIR, profile)


def list_chrome_profiles():
    """The delegate profile first, then Chrome's own profiles from Local State, then the kept profiles under the state
    dir (chrome-profiles/<name>, minus a run's own transient run-<id> folder). Empty when Chrome is not installed."""
    if not os.path.isdir(CHROME_DIR):
        return []
    out = [{"id": "delegate", "name": DELEGATE_NAME, "path": os.path.join(engine.STATE, "chrome-profile"), "is_default_dir": False}]
    try:
        cache = (json.load(open(os.path.join(CHROME_DIR, "Local State"))) or {}).get("profile", {}).get("info_cache", {}) or {}
    except (OSError, ValueError):
        cache = {}
    base = os.path.abspath(CHROME_DIR)
    for pid, info in cache.items():
        path = os.path.join(CHROME_DIR, pid)
        out.append({"id": pid, "name": (info or {}).get("name") or pid, "path": path,
                    "is_default_dir": os.path.abspath(path).startswith(base + os.sep)})
    try: kept = sorted(os.listdir(os.path.join(engine.STATE, "chrome-profiles")))
    except OSError: kept = []
    for name in kept:
        d = os.path.join(engine.STATE, "chrome-profiles", name)
        if os.path.isdir(d) and not name.startswith("run-"):
            out.append({"id": name, "name": name, "path": d, "is_default_dir": False})
    return out


def clear_logins(profile_id):
    """Delete the folder of a profile the plugin keeps under engine.STATE, signing agents out of every site in it.
    Refuses anything outside the state dir (or a plain Chrome profile) with a plain reason. Returns the folder removed."""
    prof = next((p for p in list_chrome_profiles() if p["id"] == profile_id), None)
    if prof is None: raise BrowserError(f"no browser profile named '{profile_id}'")
    real, base = os.path.realpath(prof["path"]), os.path.realpath(engine.STATE)
    if not real.startswith(base + os.sep):
        raise BrowserError("only profiles the plugin keeps in its state folder can be cleared")
    if os.path.isdir(real):
        try: shutil.rmtree(real)
        except OSError as e: raise BrowserError(f"the profile could not be cleared: {e}")
    return real



def find_chrome():
    """The macOS app, else google-chrome / chromium on PATH, else None."""
    if os.path.exists(CHROME_APP):
        return CHROME_APP
    for name in ("google-chrome", "chromium"):
        p = shutil.which(name)
        if p:
            return p
    return None


def ensure_browser_use(install=True):
    """Path to the browser-use binary, installing it if needed. Raises BrowserError with a plain fix.
    With install=False it only looks it up, so a health check never installs anything as a side effect."""
    p = shutil.which("browser-use")
    if p:
        return p
    venv_bin = os.path.join(engine.STATE, "venv", "bin", "browser-use")
    if os.path.isfile(venv_bin):
        return venv_bin
    if not install:
        raise BrowserError("browser-use is not installed; install it with `uv tool install browser-use` and try again")
    try:
        if shutil.which("uv"):
            _run(["uv", "tool", "install", "browser-use"])
            p = shutil.which("browser-use")
            local = os.path.join(os.path.expanduser("~/.local/bin"), "browser-use")
            if p:
                return p
            if os.path.isfile(local):
                return local
            raise BrowserError("browser-use was installed but its command was not found; add ~/.local/bin to PATH and try again")
        venv = os.path.join(engine.STATE, "venv")
        _run([sys.executable, "-m", "venv", venv])
        _run([os.path.join(venv, "bin", "pip"), "install", "browser-use"])
        p = os.path.join(venv, "bin", "browser-use")
        if os.path.isfile(p):
            return p
        raise BrowserError("could not install browser-use; install it with `uv tool install browser-use` and try again")
    except BrowserError:
        raise
    except (OSError, subprocess.SubprocessError) as e:
        raise BrowserError(f"could not install browser-use ({e}); install it with `uv tool install browser-use` and try again")


def _alive(pid):
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _lock_pid(d):
    """The pid of the Chrome that has user-data dir `d` open (SingletonLock points at `<hostname>-<pid>`), else None."""
    try:
        pid = int(str(os.readlink(os.path.join(d, "SingletonLock"))).rsplit("-", 1)[-1])
    except (OSError, ValueError):
        return None
    return pid if _alive(pid) else None


def _in_use(d):
    """A Chrome user-data dir is in use when SingletonLock points at a live `<hostname>-<pid>`."""
    return _lock_pid(d) is not None


def is_up(port=9333):
    """True when something answers on the CDP port (a Chrome already running there). Tests patch this, so no socket is opened."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def run_browser_alive(info):
    """True when the Chrome a run recorded in its state is still there: its port answers and the profile's lock names a
    live process. `info` is the run's `state.browser`."""
    return bool(info) and is_up(info.get("port")) and _lock_pid(info.get("profile_dir")) is not None


def launch_chrome(profile, port=9333, d=None, name=None, extension=None):
    """Start Chrome on `profile` with CDP on `port`. Returns {"pid", "port", "profile"}; raises BrowserError.
    A run passes its own profile folder `d`, the `name` its window and profile show, and the `extension` folder to load."""
    d = d or profile_dir(profile)
    if os.path.abspath(d).startswith(os.path.abspath(CHROME_DIR) + os.sep):
        raise BrowserError("Chrome blocks remote debugging on its own profile; pick the Delegate profile, or use the extension route for your own Chrome profile")
    if _in_use(d):
        raise BrowserError("that Chrome profile is already open; close it or choose the Delegate profile")
    chrome = find_chrome()
    if not chrome:
        raise BrowserError("Chrome was not found; install Google Chrome, then try again")
    style_profile(profile, d, name)
    cmd = [chrome, f"--user-data-dir={d}", f"--remote-debugging-port={port}", "--no-first-run", "--no-default-browser-check"]
    if name:
        cmd.append(f"--window-name={name}")
    if extension:   # a run's window: keep it running at full speed also when another window is in front of it
        cmd += ["--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding", "--disable-background-timer-throttling"]
    return {"pid": _spawn(cmd, extension) if extension else _spawn(cmd), "port": port, "profile": profile}


def mcp_entry(profile, port=None):
    """The opencode `mcp` entry for browser-use.

    The delegate profile points browser-use at a CDP endpoint of its own: with no `port`, the one of the folder the
    MCP server is started in (this file run as `browser.py mcp`), so every run reaches its own Chrome. Any other
    profile is the user's own running Chrome: no BU_CDP_URL, so browser-use attaches to it by itself (decision 17)."""
    command = [ensure_browser_use(), "--cli-mcp"]
    helpers = {"BH_AGENT_WORKSPACE": install_helpers()}
    if profile != "delegate":
        return {"type": "local", "command": command, "environment": {"BU_NAME": "own", **helpers}}
    if port is None:
        return {"type": "local", "command": [sys.executable, os.path.abspath(__file__), "mcp"],
                "environment": {"DELEGATE_STATE": engine.STATE, **helpers}}
    return {"type": "local", "command": command,
            "environment": {"BU_CDP_URL": f"http://localhost:{port}", "BU_NAME": "delegate", **helpers}}


def install_helpers():
    """Put browser_helpers.py where browser-use loads it from (<workspace>/agent_helpers.py): real pointer input, the
    js() guard and wait_for_event (with its page monitor, browser_monitor.js) for every agent. Returns the workspace folder, a private one under the state dir."""
    ws = os.path.join(engine.STATE, "browser-workspace")
    here = os.path.dirname(os.path.abspath(__file__))
    for name, as_name in (("browser_helpers.py", "agent_helpers.py"), ("browser_monitor.js", "browser_monitor.js")):
        src = open(os.path.join(here, name)).read()
        dst = os.path.join(ws, as_name)
        try:
            same = open(dst).read() == src
        except OSError:
            same = False
        if not same:
            os.makedirs(ws, exist_ok=True)
            with open(dst + ".tmp", "w") as f:
                f.write(src)
            os.replace(dst + ".tmp", dst)
    return ws


# ---------------------------------------------------------------- one Chrome per run

FIRST_RUN_PORT = 9334   # 9333 stays the self-test's port


def _free_port(taken):
    for port in range(FIRST_RUN_PORT, FIRST_RUN_PORT + 2000):
        if port not in taken and not is_up(port):
            return port
    raise BrowserError("no free port for a browser; close some agent Chrome windows and try again")


def port_for(d):
    """The CDP port of working folder `d`: picked free on first use and kept while the folder exists, because the
    browser-use MCP server opencode keeps for that folder reads it once, when it starts."""
    d = os.path.realpath(d)
    path = os.path.join(engine.STATE, "browser-ports.json")
    os.makedirs(engine.STATE, exist_ok=True)
    with open(path + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            table = json.load(open(path))
        except (OSError, ValueError):
            table = {}
        if d not in table:
            table = {k: v for k, v in table.items() if os.path.isdir(k)}   # a run's temp worktree is gone: its port is free
            table[d] = _free_port(set(table.values()))
            tmp = path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(table, f)
            os.replace(tmp, path)
        return table[d]


def mcp_env(d):
    """What the browser-use MCP server started in folder `d` runs with: that folder's port and a daemon of its own."""
    port = port_for(d)
    return {"BU_CDP_URL": f"http://localhost:{port}", "BU_NAME": f"delegate-{port}"}


def run_profile(profile, run_id):
    """(folder, kept, name) of the profile a run uses: `delegate` is a folder of the run's own, removed when the run
    ends; `delegate:<name>` is chrome-profiles/<name>, kept with its login."""
    root = os.path.join(engine.STATE, "chrome-profiles")
    if profile == "delegate":
        return os.path.join(root, "run-" + run_id), False, run_id
    name = profile.split(":", 1)[1] if profile.startswith("delegate:") else ""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", name) or name.startswith("run-"):
        raise BrowserError(f"browser profile '{profile}' is not valid: use delegate:<name> with a name of letters, digits, _ or - that does not start with run-")
    return os.path.join(root, name), True, name


def install_run_extension(d, run_id):
    """Put the Delegate extension inside profile folder `d` with a run.json naming this run and the dashboard address,
    so the window draws the bar of its own run. The shipped extension/ folder has no run.json: no bar in the user's
    own Chrome. Returns the folder, or None when it could not be written (the run still works, without the bar)."""
    ext = os.path.join(d, "delegate-extension")
    try:
        shutil.copytree(os.path.join(engine.PLUGIN, "extension"), ext, dirs_exist_ok=True, ignore=shutil.ignore_patterns("test", "*.md"))
        c = engine.config()
        with open(os.path.join(ext, "run.json"), "w") as f:
            json.dump({"run_id": run_id, "ui": f"http://{c['host']}:{c['port']}"}, f)
    except OSError:
        return None
    return ext


def _claim(d, run_id, name):
    """One run at a time per profile folder. The claim is a file next to the folder naming the run and its engine pid."""
    path = d + ".claim"
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                owner = json.load(open(path))
            except (OSError, ValueError):
                owner = {}
            if owner.get("run") != run_id and ((isinstance(owner.get("pid"), int) and _alive(owner["pid"])) or _in_use(d)):
                raise BrowserError(f"browser profile '{name}' is in use by run {owner.get('run')}; wait for it to finish or use another profile name")
            try:
                os.unlink(path)   # our own claim (a resumed run) or one left by a run that died
            except OSError:
                pass
            continue
        with os.fdopen(fd, "w") as f:
            json.dump({"run": run_id, "pid": os.getpid()}, f)
        return
    raise BrowserError(f"browser profile '{name}' is in use by another run; wait for it to finish or use another profile name")


def _release(d):
    try:
        os.unlink(d + ".claim")
    except OSError:
        pass


def start_run_browser(run_id, profile, cwd, label=None):
    """Start the run's own Chrome for agent steps working in folder `cwd`. Returns what the run keeps in its state:
    {"profile", "port", "dir", "profile_dir", "persistent", "pid"}. Raises BrowserError with a plain reason."""
    d, persistent, name = run_profile(profile, run_id)
    os.makedirs(os.path.dirname(d), exist_ok=True)
    _claim(d, run_id, name)
    try:
        port = port_for(cwd)
        if is_up(port):
            h = engine.browser_holder(port)
            if h and h["run_id"] != run_id:   # this run's own record is not a holder to dismiss (its Chrome died, something else has the port)
                raise BrowserError(f"the browser of this folder is held by task '{h['name']}' ({h['run_id']}); dismiss that task to free it, then try again")
            raise BrowserError(f"browser port {port} of this folder is already in use: another browser run is working in the same folder, "
                               "or an earlier run left its Chrome open. Wait for that run or close that Chrome window, then try again")
        info = launch_chrome("delegate", port, d=d, name=label or f"Delegate {name}", extension=install_run_extension(d, run_id))
    except BrowserError:
        _release(d)
        raise
    return {"profile": profile, "port": port, "dir": os.path.realpath(cwd), "profile_dir": d, "persistent": persistent, "pid": info.get("pid")}


def open_for_login(name, url):
    """Open the kept profile `delegate:<name>` in a plain Chrome window (no agent, no remote debugging) so a person
    signs in by hand. The login stays in the profile folder for later runs. Returns the pid; raises BrowserError."""
    d, _, name = run_profile("delegate:" + name, "")
    if os.path.exists(d + ".claim") or _in_use(d):
        raise BrowserError(f"browser profile '{name}' is open or in use by a run; close that window or wait, then try again")
    chrome = find_chrome()
    if not chrome:
        raise BrowserError("Chrome was not found; install Google Chrome, then try again")
    os.makedirs(d, exist_ok=True)
    style_profile("delegate", d, f"Delegate {name}")
    return _spawn([chrome, f"--user-data-dir={d}", "--no-first-run", "--no-default-browser-check", url])


def stop_run_browser(info):
    """The run is over: close its Chrome, remove the profile folder unless it is a kept one, free the profile."""
    d = info["profile_dir"]
    pid = _lock_pid(d)   # the Chrome that has this folder open now, so a reused pid is never signalled
    if pid:
        for sig, wait in ((signal.SIGTERM, 10), (signal.SIGKILL, 3)):
            try:
                os.kill(pid, sig)
            except OSError:
                break
            end = time.time() + wait
            while time.time() < end and _alive(pid):
                try:
                    os.waitpid(pid, os.WNOHANG)   # Chrome is this engine's child: reap it, or it never looks gone
                except OSError:
                    pass
                time.sleep(0.1)
            if not _alive(pid):
                break
    if not info.get("persistent"):
        for _ in range(3):   # Chrome's helpers may still be writing for a moment
            shutil.rmtree(d, ignore_errors=True)
            if not os.path.exists(d):
                break
            time.sleep(0.5)
    _release(d)


def sweep():
    """Remove the `run-<id>` profile folders no run owns any more: its run folder is gone or archived, or its state says
    the browser is closed. Only folders older than 60 seconds, so a run that is just starting is never touched. A worker
    calls it on start; it never raises."""
    root = os.path.join(engine.STATE, "chrome-profiles")
    try: names = os.listdir(root)
    except OSError: return
    for name in names:
        if not name.startswith("run-"): continue
        d = os.path.join(root, name)
        try:
            if not os.path.isdir(d) or time.time() - os.path.getmtime(d) < 60: continue
        except OSError:
            continue
        rid = name[4:]
        run_d = os.path.join(engine.RUNS, rid)
        try: state = json.load(open(os.path.join(run_d, "state.json"))) or {}
        except (OSError, ValueError): state = {}
        b = state.get("browser") or {}
        if os.path.isdir(run_d) and not os.path.exists(os.path.join(run_d, "archived")) and not b.get("closed"):
            continue   # an open run still owns this folder
        try:
            stop_run_browser(b if b.get("profile_dir") == d else {"profile_dir": d, "persistent": False})
        except Exception:
            for _ in range(3):
                shutil.rmtree(d, ignore_errors=True)
                if not os.path.exists(d):
                    break
            _release(d)


OWN_FIX = ("Open chrome://inspect/#remote-debugging in your Chrome, tick \"Allow remote debugging for this browser "
           "instance\", then run `browser-use mac-approve` and approve the prompt")
_DEBUG_OFF = ("none of your browsers", "no remote debugging", "remote debugging is off",
              "remote debugging is not allowed", "remote debugging is disabled", "remote debugging: off")


def own_profile_ready():
    """Whether browser-use can attach to the user's own running Chrome, and the plain fix when it cannot.

    browser-use's own doctor is the source of truth, so this only reads its output."""
    try:
        r = _run([ensure_browser_use(), "--doctor"])
    except BrowserError as e:
        return {"ok": False, "fix": str(e)}
    except (OSError, subprocess.SubprocessError) as e:
        return {"ok": False, "fix": f"could not run browser-use --doctor ({e}); install it with `uv tool install browser-use` and try again"}
    out = f"{getattr(r, 'stdout', '') or ''}\n{getattr(r, 'stderr', '') or ''}".lower()
    if getattr(r, "returncode", 0) != 0 or any(s in out for s in _DEBUG_OFF):
        return {"ok": False, "fix": OWN_FIX}
    return {"ok": True, "fix": ""}


def _deep(dst, src):
    for k, v in src.items():
        dst[k] = _deep(dst.get(k, {}), v) if isinstance(v, dict) and isinstance(dst.get(k), dict) else v
    return dst


def _write_json(path, data):
    try:
        cur = json.load(open(path))
    except (OSError, ValueError):
        cur = {}
    if not isinstance(cur, dict):
        cur = {}
    _deep(cur, data)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cur, f)
    os.replace(tmp, path)


def style_profile(profile, d=None, name=None):
    """Before first launch, name the profile and give it an accent colour. Best effort; never raises."""
    try:
        d = d or profile_dir(profile)
        name = name or DELEGATE_NAME
        _write_json(os.path.join(d, "Local State"),
                    {"profile": {"info_cache": {"Default": {"name": name, "is_using_default_name": False,
                                                            "default_avatar_fill_color": ACCENT}}}})
        _write_json(os.path.join(d, "Default", "Preferences"),
                    {"profile": {"name": name},
                     "browser": {"theme": {"user_color2": ACCENT, "color_variant2": 1, "color_scheme2": 1}}})
    except Exception:
        pass


if __name__ == "__main__" and sys.argv[1:] == ["mcp"]:
    # The browser-use MCP server of the folder opencode started it in, pointed at that folder's own Chrome.
    os.environ.update(mcp_env(os.getcwd()))
    _bu = ensure_browser_use(install=False)
    os.execv(_bu, [_bu, "--cli-mcp"])
