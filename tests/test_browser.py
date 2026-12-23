import json, os, socket, sys, tempfile, time, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "mcp"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _env  # noqa: E402,F401  (temp state folder and fake agents.sh before engine is imported)

browser = engine = None


def setUpModule():
    # imported here, not at module import: the tests patch engine.STATE, and browser reads it at call time
    global browser, engine
    import engine as e, browser as b
    engine, browser = e, b


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        p = mock.patch.object(engine, "STATE", self.tmp); p.start(); self.addCleanup(p.stop)
        # never look at the real Chrome dir or home
        self.chrome_dir = os.path.join(self.tmp, "chrome")
        p2 = mock.patch.object(browser, "CHROME_DIR", self.chrome_dir); p2.start(); self.addCleanup(p2.stop)

    def local_state(self, cache):
        os.makedirs(self.chrome_dir, exist_ok=True)
        with open(os.path.join(self.chrome_dir, "Local State"), "w") as f:
            json.dump({"profile": {"info_cache": cache}}, f)


class Profiles(Base):
    def test_profile_dir_delegate_under_state(self):
        self.assertEqual(browser.profile_dir("delegate"), os.path.join(self.tmp, "chrome-profile"))
        self.local_state({"Default": {"name": "Person 1"}})
        self.assertEqual(browser.profile_dir("Default"), os.path.join(self.chrome_dir, "Default"))

    def test_list_profiles_parses_local_state(self):
        self.local_state({"Default": {"name": "Person 1"}, "Profile 1": {"name": "Work"}})
        ps = browser.list_chrome_profiles()
        self.assertEqual(ps[0]["id"], "delegate")
        self.assertFalse(ps[0]["is_default_dir"])
        ids = [p["id"] for p in ps]
        self.assertIn("Default", ids); self.assertIn("Profile 1", ids)
        d = next(p for p in ps if p["id"] == "Default")
        self.assertEqual(d["name"], "Person 1")
        self.assertEqual(d["path"], os.path.join(self.chrome_dir, "Default"))
        self.assertTrue(d["is_default_dir"])

    def test_list_profiles_empty_without_chrome(self):
        self.assertEqual(browser.list_chrome_profiles(), [])


class Launch(Base):
    def test_launch_refuses_locked_profile(self):
        d = browser.profile_dir("delegate"); os.makedirs(d)
        os.symlink(f"{socket.gethostname()}-{os.getpid()}", os.path.join(d, "SingletonLock"))
        with mock.patch.object(browser, "_spawn") as sp:
            with self.assertRaisesRegex(browser.BrowserError, "already open"):
                browser.launch_chrome("delegate")
            sp.assert_not_called()

    def test_launch_ignores_stale_lock(self):
        d = browser.profile_dir("delegate"); os.makedirs(d)
        os.symlink(f"{socket.gethostname()}-{999999}", os.path.join(d, "SingletonLock"))
        with mock.patch.object(browser, "find_chrome", return_value="/chrome"), \
             mock.patch.object(browser, "style_profile"), \
             mock.patch.object(browser, "_spawn", return_value=321) as sp:
            self.assertEqual(browser.launch_chrome("delegate"), {"pid": 321, "port": 9333, "profile": "delegate"})
            self.assertEqual(sp.call_args[0][0], ["/chrome", f"--user-data-dir={d}", "--remote-debugging-port=9333", "--no-first-run", "--no-default-browser-check"])

    def test_launch_refuses_default_chrome_dir(self):
        with self.assertRaisesRegex(browser.BrowserError, "extension"):
            browser.launch_chrome("Default")

    def test_mcp_entry_shape(self):
        with mock.patch.object(browser, "ensure_browser_use", return_value="/tmp/browser-use"):
            e = browser.mcp_entry("delegate", 9333)
        self.assertEqual(e["type"], "local")
        self.assertEqual(e["command"], ["/tmp/browser-use", "--cli-mcp"])
        self.assertEqual(e["environment"], {"BU_CDP_URL": "http://localhost:9333", "BU_NAME": "delegate", "BH_AGENT_WORKSPACE": os.path.join(self.tmp, "browser-workspace")})


class IsUp(Base):
    def test_is_up_true_when_port_answers(self):
        with mock.patch.object(browser.socket, "create_connection", return_value=mock.MagicMock()):
            self.assertTrue(browser.is_up(9333))

    def test_is_up_false_when_nothing_listens(self):
        with mock.patch.object(browser.socket, "create_connection", side_effect=OSError("refused")):
            self.assertFalse(browser.is_up(9333))


class OwnProfile(Base):
    """The user's own Chrome profile: browser-use attaches to it itself (no CDP relay), guided by its own doctor."""

    def test_mcp_entry_own_profile_has_no_cdp_url(self):
        with mock.patch.object(browser, "ensure_browser_use", return_value="/tmp/browser-use"):
            e = browser.mcp_entry("Profile 1", 9333)
        self.assertEqual(e["type"], "local")
        self.assertEqual(e["command"], ["/tmp/browser-use", "--cli-mcp"])
        self.assertNotIn("BU_CDP_URL", e["environment"])
        self.assertEqual(e["environment"], {"BU_NAME": "own", "BH_AGENT_WORKSPACE": os.path.join(self.tmp, "browser-workspace")})

    def test_own_profile_ready_reports_fix_when_debugging_off(self):
        out = "browser-use doctor\nnone of your browsers has remote debugging on\n"
        with mock.patch.object(browser, "ensure_browser_use", return_value="/tmp/browser-use") as bu, \
             mock.patch.object(browser, "_run", return_value=mock.Mock(stdout=out, stderr="", returncode=0)) as run:
            r = browser.own_profile_ready()
        self.assertEqual(run.call_args[0][0], ["/tmp/browser-use", "--doctor"])
        bu.assert_called_once()
        self.assertFalse(r["ok"])
        self.assertIn("chrome://inspect/#remote-debugging", r["fix"])
        self.assertIn("Allow remote debugging for this browser instance", r["fix"])
        self.assertIn("browser-use mac-approve", r["fix"])

    def test_own_profile_ready_ok(self):
        out = "browser-use doctor\nall checks passed\n"
        with mock.patch.object(browser, "ensure_browser_use", return_value="/tmp/browser-use"), \
             mock.patch.object(browser, "_run", return_value=mock.Mock(stdout=out, stderr="", returncode=0)):
            r = browser.own_profile_ready()
        self.assertTrue(r["ok"])
        self.assertEqual(r["fix"], "")


class Style(Base):
    def test_style_profile_writes_name(self):
        browser.style_profile("delegate")
        d = os.path.join(self.tmp, "chrome-profile")
        ls = json.load(open(os.path.join(d, "Local State")))
        self.assertEqual(ls["profile"]["info_cache"]["Default"]["name"], "Delegate agent")
        self.assertFalse(ls["profile"]["info_cache"]["Default"]["is_using_default_name"])
        self.assertEqual(ls["profile"]["info_cache"]["Default"]["default_avatar_fill_color"], -38400)
        prefs = json.load(open(os.path.join(d, "Default", "Preferences")))
        self.assertEqual(prefs["profile"]["name"], "Delegate agent")
        self.assertEqual(prefs["browser"]["theme"], {"user_color2": -38400, "color_variant2": 1, "color_scheme2": 1})

    def test_style_profile_keeps_existing_keys(self):
        d = os.path.join(self.tmp, "chrome-profile"); os.makedirs(d)
        with open(os.path.join(d, "Local State"), "w") as f:
            json.dump({"other": 1, "profile": {"info_cache": {"Default": {"gaia": "x"}}}}, f)
        browser.style_profile("delegate")
        ls = json.load(open(os.path.join(d, "Local State")))
        self.assertEqual(ls["other"], 1)
        self.assertEqual(ls["profile"]["info_cache"]["Default"]["gaia"], "x")

    def test_style_profile_missing_files_does_not_raise(self):
        browser.style_profile("delegate")  # nothing exists yet
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "chrome-profile", "Local State")))


class RunBrowsers(Base):
    """Every run drives a Chrome of its own: own profile folder, own port, own window."""

    def setUp(self):
        super().setUp()
        self.spawned, self.extensions = [], []
        for target, kw in (("find_chrome", {"return_value": "/chrome"}), ("is_up", {"return_value": False}),
                           ("_spawn", {"side_effect": lambda cmd, extension=None: (self.spawned.append(cmd), self.extensions.append(extension), 0)[2]})):
            p = mock.patch.object(browser, target, **kw); p.start(); self.addCleanup(p.stop)
        self.dir_a, self.dir_b = tempfile.mkdtemp(), tempfile.mkdtemp()

    def test_two_runs_get_different_ports_and_profile_dirs(self):
        a = browser.start_run_browser("run-a", "delegate", self.dir_a, "quick-task run-a")
        b = browser.start_run_browser("run-b", "delegate", self.dir_b, "quick-task run-b")
        self.assertNotEqual(a["port"], b["port"])
        self.assertNotEqual(a["profile_dir"], b["profile_dir"])
        self.assertEqual(a["profile_dir"], os.path.join(self.tmp, "chrome-profiles", "run-run-a"))
        self.assertFalse(a["persistent"])
        self.assertEqual(len(self.spawned), 2)
        for info, cmd in ((a, self.spawned[0]), (b, self.spawned[1])):
            self.assertIn(f"--user-data-dir={info['profile_dir']}", cmd)
            self.assertIn(f"--remote-debugging-port={info['port']}", cmd)

    def test_window_is_named_after_the_run(self):
        a = browser.start_run_browser("run-a", "delegate", self.dir_a, "quick-task run-a")
        ls = json.load(open(os.path.join(a["profile_dir"], "Local State")))
        self.assertEqual(ls["profile"]["info_cache"]["Default"]["name"], "quick-task run-a")
        self.assertIn("--window-name=quick-task run-a", self.spawned[0])

    def test_each_window_loads_the_extension_told_which_run_it_is(self):
        with mock.patch.object(engine, "config", return_value={"host": "localhost", "port": 51234}):
            a = browser.start_run_browser("run-a", "delegate", self.dir_a)
            b = browser.start_run_browser("run-b", "delegate", self.dir_b)
        for info, loaded, rid in ((a, self.extensions[0], "run-a"), (b, self.extensions[1], "run-b")):
            ext = os.path.join(info["profile_dir"], "delegate-extension")
            self.assertEqual(loaded, ext)   # handed to Chrome when it starts
            self.assertTrue(os.path.isfile(os.path.join(ext, "manifest.json")))
            self.assertTrue(os.path.isfile(os.path.join(ext, "runbar.js")))
            # the window's own run and the dashboard address from the config, never a fixed port
            self.assertEqual(json.load(open(os.path.join(ext, "run.json"))), {"run_id": rid, "ui": "http://localhost:51234"})

    def test_the_shipped_extension_names_no_run(self):
        # the copy a user loads into their own Chrome has no run.json, so the run bar never shows there
        self.assertFalse(os.path.exists(os.path.join(engine.PLUGIN, "extension", "run.json")))

    def test_mcp_env_carries_the_port_of_the_runs_folder(self):
        a = browser.start_run_browser("run-a", "delegate", self.dir_a)
        b = browser.start_run_browser("run-b", "delegate", self.dir_b)
        ea, eb = browser.mcp_env(self.dir_a), browser.mcp_env(self.dir_b)
        self.assertEqual(ea["BU_CDP_URL"], f"http://localhost:{a['port']}")
        self.assertEqual(eb["BU_CDP_URL"], f"http://localhost:{b['port']}")
        self.assertNotEqual(ea["BU_NAME"], eb["BU_NAME"])   # one browser-use daemon per run, never a shared one

    def test_mcp_entry_resolves_the_port_when_it_starts(self):
        with mock.patch.object(browser, "ensure_browser_use", return_value="/tmp/browser-use"):
            e = browser.mcp_entry("delegate")
        self.assertEqual(e["command"][-2:], [os.path.join(os.path.dirname(os.path.abspath(browser.__file__)), "browser.py"), "mcp"])
        self.assertEqual(e["environment"], {"DELEGATE_STATE": self.tmp, "BH_AGENT_WORKSPACE": os.path.join(self.tmp, "browser-workspace")})

    def test_mcp_entry_installs_the_real_input_helpers_for_browser_use(self):
        # browser-use loads <workspace>/agent_helpers.py over its own helpers: real pointer input and the js() guard
        with mock.patch.object(browser, "ensure_browser_use", return_value="/tmp/browser-use"):
            for profile in ("delegate", "Profile 1"):
                ws = browser.mcp_entry(profile)["environment"]["BH_AGENT_WORKSPACE"]
                self.assertEqual(open(os.path.join(ws, "agent_helpers.py")).read(),
                                 open(os.path.join(os.path.dirname(os.path.abspath(browser.__file__)), "browser_helpers.py")).read())
                self.assertEqual(open(os.path.join(ws, "browser_monitor.js")).read(),   # the page monitor wait_for_event installs
                                 open(os.path.join(os.path.dirname(os.path.abspath(browser.__file__)), "browser_monitor.js")).read())

    def test_mcp_launcher_starts_browser_use_on_the_folders_port(self):
        import subprocess
        fake = os.path.join(self.tmp, "bin", "browser-use"); os.makedirs(os.path.dirname(fake))
        open(fake, "w").write('#!/bin/sh\necho "$BU_CDP_URL $BU_NAME $1"\n'); os.chmod(fake, 0o755)
        port = browser.port_for(self.dir_a)
        env = {**os.environ, "DELEGATE_STATE": self.tmp, "PATH": os.path.dirname(fake) + os.pathsep + os.environ["PATH"]}
        out = subprocess.run([sys.executable, browser.__file__, "mcp"], cwd=self.dir_a, env=env, capture_output=True, text=True)
        self.assertEqual(out.stdout.strip(), f"http://localhost:{port} delegate-{port} --cli-mcp", out.stderr)

    def test_port_is_kept_for_a_folder_and_dropped_when_the_folder_is_gone(self):
        pa = browser.port_for(self.dir_a)
        self.assertEqual(browser.port_for(self.dir_a), pa)
        os.rmdir(self.dir_a)
        self.assertEqual(browser.port_for(self.dir_b), pa)   # the freed port is handed out again

    def test_busy_port_is_refused_not_shared(self):
        browser.port_for(self.dir_a)
        with mock.patch.object(browser, "is_up", return_value=True):
            with self.assertRaisesRegex(browser.BrowserError, "same folder"):
                browser.start_run_browser("run-a", "delegate", self.dir_a)
        self.assertEqual(self.spawned, [])
        browser.start_run_browser("run-b", "delegate", self.dir_a)   # the refused run left no claim behind

    def test_busy_port_names_the_open_task_that_holds_it(self):
        runs = os.path.join(self.tmp, "runs"); os.makedirs(runs, exist_ok=True)
        port = browser.port_for(self.dir_a)
        rid = "20261113-120000-held"
        d = os.path.join(runs, rid); os.makedirs(d)
        json.dump({"run_id": rid, "status": "passed", "browser": {"port": port, "profile_dir": "/x", "closed": False}}, open(os.path.join(d, "state.json"), "w"))
        json.dump({"kind": "task", "task": "book a table somewhere", "title": "Book a table"}, open(os.path.join(d, "request.json"), "w"))
        with mock.patch.object(engine, "RUNS", runs), mock.patch.object(browser, "is_up", return_value=True):
            with self.assertRaisesRegex(browser.BrowserError, f"held by task 'Book a table' \\({rid}\\)"):
                browser.start_run_browser("run-a", "delegate", self.dir_a)
        self.assertEqual(self.spawned, [])

    def test_stop_closes_chrome_and_removes_the_run_profile(self):
        import subprocess
        a = browser.start_run_browser("run-a", "delegate", self.dir_a)
        chrome = subprocess.Popen(["sleep", "60"])
        self.addCleanup(chrome.kill)
        os.symlink(f"{socket.gethostname()}-{chrome.pid}", os.path.join(a["profile_dir"], "SingletonLock"))
        browser.stop_run_browser(a)
        self.assertFalse(browser._alive(chrome.pid))
        self.assertFalse(os.path.exists(a["profile_dir"]))

    def test_named_profile_is_reused_and_never_removed(self):
        a = browser.start_run_browser("run-a", "delegate:shop", self.dir_a)
        self.assertEqual(a["profile_dir"], os.path.join(self.tmp, "chrome-profiles", "shop"))
        self.assertTrue(a["persistent"])
        open(os.path.join(a["profile_dir"], "Cookies"), "w").write("login")
        browser.stop_run_browser(a)
        b = browser.start_run_browser("run-b", "delegate:shop", self.dir_b)
        self.assertEqual(b["profile_dir"], a["profile_dir"])
        self.assertEqual(open(os.path.join(b["profile_dir"], "Cookies")).read(), "login")
        browser.stop_run_browser(b)
        self.assertTrue(os.path.exists(os.path.join(b["profile_dir"], "Cookies")))

    def test_second_concurrent_use_of_a_named_profile_is_refused(self):
        browser.start_run_browser("run-a", "delegate:shop", self.dir_a)
        with self.assertRaisesRegex(browser.BrowserError, "'shop' is in use by run run-a"):
            browser.start_run_browser("run-b", "delegate:shop", self.dir_b)
        self.assertEqual(len(self.spawned), 1)

    def test_login_window_is_a_plain_chrome_on_the_kept_profile(self):
        browser.open_for_login("shop-1", "https://example.test/login")
        cmd = self.spawned[0]
        self.assertIn(f"--user-data-dir={os.path.join(self.tmp, 'chrome-profiles', 'shop-1')}", cmd)
        self.assertEqual(cmd[-1], "https://example.test/login")
        self.assertFalse(any("remote-debugging" in a for a in cmd))   # a person signs in; no agent is attached
        self.assertEqual(self.extensions, [None])

    def test_login_window_is_refused_while_a_run_uses_the_profile(self):
        browser.start_run_browser("run-a", "delegate:shop-1", self.dir_a)
        with self.assertRaisesRegex(browser.BrowserError, "in use"):
            browser.open_for_login("shop-1", "https://example.test/login")

    def test_bad_profile_name_is_refused(self):
        for bad in ("delegate:", "delegate:../x", "delegate:run-1"):
            with self.assertRaises(browser.BrowserError, msg=bad):
                browser.start_run_browser("run-a", bad, self.dir_a)


class BrowserUse(Base):
    def test_ensure_uses_path_first(self):
        with mock.patch.object(browser.shutil, "which", return_value="/usr/bin/browser-use"):
            self.assertEqual(browser.ensure_browser_use(), "/usr/bin/browser-use")

    def test_ensure_uses_state_venv(self):
        venv = os.path.join(self.tmp, "venv", "bin", "browser-use")
        os.makedirs(os.path.dirname(venv)); open(venv, "w").close()
        with mock.patch.object(browser.shutil, "which", return_value=None):
            self.assertEqual(browser.ensure_browser_use(), venv)

    def test_ensure_installs_with_uv(self):
        installed = {"done": False}
        def which(name):
            if name == "uv": return "/usr/local/bin/uv"
            if name == "browser-use": return "/usr/local/bin/browser-use" if installed["done"] else None
            return None
        def run(cmd): installed["done"] = True
        with mock.patch.object(browser.shutil, "which", side_effect=which), \
             mock.patch.object(browser, "_run", side_effect=run):
            self.assertEqual(browser.ensure_browser_use(), "/usr/local/bin/browser-use")


class KeepAlive(Base):
    """A task's Chrome outlives the worker: its DevTools pipe is handed to a small keeper process."""

    def test_false_for_a_pid_with_no_pipe(self):
        browser._PIPES.pop(4242, None)
        self.assertFalse(browser.keep_alive(4242))

    def test_hands_the_pipe_to_a_keeper(self):
        r, w = os.pipe()
        browser._PIPES[4242] = {"to": w, "from": r, "id": 0, "buf": b""}
        with mock.patch.object(browser.subprocess, "Popen") as pop:
            self.assertTrue(browser.keep_alive(4242))
        self.assertNotIn(4242, browser._PIPES)   # this process no longer holds it
        self.assertEqual(pop.call_count, 1)


class Alive(Base):
    """`run_browser_alive` reads the recorded Chrome as alive only when the port answers and the lock names a live pid."""

    INFO = {"port": 9400, "profile_dir": "/x"}

    def test_alive_when_port_answers_and_lock_is_live(self):
        with mock.patch.object(browser, "is_up", return_value=True), mock.patch.object(browser, "_lock_pid", return_value=os.getpid()):
            self.assertTrue(browser.run_browser_alive(self.INFO))

    def test_not_alive_when_the_port_is_silent(self):
        with mock.patch.object(browser, "is_up", return_value=False), mock.patch.object(browser, "_lock_pid", return_value=os.getpid()):
            self.assertFalse(browser.run_browser_alive(self.INFO))


class Sweep(Base):
    """A worker sweeps the `run-*` profile folders no run owns any more."""

    def setUp(self):
        super().setUp()
        self.runs = os.path.join(self.tmp, "runs"); os.makedirs(self.runs, exist_ok=True)
        p = mock.patch.object(engine, "RUNS", self.runs); p.start(); self.addCleanup(p.stop)

    def profile(self, rid, age=120):
        d = os.path.join(self.tmp, "chrome-profiles", "run-" + rid)
        os.makedirs(d, exist_ok=True)
        old = time.time() - age
        os.utime(d, (old, old))
        return d

    def run_folder(self, rid, state=None, archived=False):
        d = os.path.join(self.runs, rid); os.makedirs(d, exist_ok=True)
        if state is not None: json.dump(state, open(os.path.join(d, "state.json"), "w"))
        if archived: open(os.path.join(d, "archived"), "w").write("x")

    def test_removes_an_archived_runs_profile(self):
        rid = "20261113-120000-arch"
        d = self.profile(rid)
        self.run_folder(rid, {"run_id": rid, "status": "passed", "browser": {"port": 9401, "profile_dir": d, "closed": False}}, archived=True)
        browser.sweep()
        self.assertFalse(os.path.exists(d))

    def test_leaves_an_open_tasks_profile(self):
        rid = "20261113-120000-open"
        d = self.profile(rid)
        self.run_folder(rid, {"run_id": rid, "status": "passed", "browser": {"port": 9402, "profile_dir": d, "closed": False}})
        browser.sweep()
        self.assertTrue(os.path.exists(d))

    def test_leaves_a_profile_younger_than_a_minute(self):
        rid = "20261113-120000-young"
        d = self.profile(rid, age=5)
        self.run_folder(rid, archived=True)
        browser.sweep()
        self.assertTrue(os.path.exists(d))


if __name__ == "__main__":
    unittest.main()
