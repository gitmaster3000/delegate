"""Packaging for a one-line install on someone else's Mac: the plugin's key setting, the MCP launcher that brings its
own Python, no paths of this machine in the plugin, and install.sh driven with stand-in commands (nothing is downloaded)."""
import json, os, shutil, stat, subprocess, sys, tempfile, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "mcp"))
sys.path.insert(0, HERE)
import _env  # noqa: E402,F401

engine = caps = None


def setUpModule():
    global engine, caps
    import engine as e, capabilities as c
    engine, caps = e, c


def write(path, text, mode=0o755):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f: f.write(text)
    os.chmod(path, mode)


class Manifest(unittest.TestCase):
    def test_the_key_is_a_secret_plugin_setting(self):
        m = json.load(open(os.path.join(ROOT, ".claude-plugin", "plugin.json")))
        f = m["userConfig"]["openrouter_api_key"]
        self.assertEqual((f["type"], f["sensitive"], f.get("required", False)), ("string", True, False))
        self.assertIn("OpenRouter", f["title"]); self.assertIn("openrouter.ai/keys", f["description"])

    def test_the_mcp_server_starts_through_the_launcher_with_the_key(self):
        s = json.load(open(os.path.join(ROOT, ".mcp.json")))["mcpServers"]["delegate"]
        self.assertEqual(s["command"], "${CLAUDE_PLUGIN_ROOT}/bin/delegate-mcp")
        self.assertEqual(s["env"]["OPENROUTER_API_KEY"], "${user_config.openrouter_api_key}")
        self.assertTrue(os.access(os.path.join(ROOT, "bin", "delegate-mcp"), os.X_OK))
        self.assertTrue(os.access(os.path.join(ROOT, "install.sh"), os.X_OK))

    def test_no_path_of_this_machine_is_left_in_the_plugin(self):
        files = subprocess.run(["git", "ls-files", "mcp", "skills", "bin", "hooks", "workflows", "extension", ".mcp.json", ".claude-plugin",
                                "config.json", "install.sh"], cwd=ROOT, capture_output=True, text=True).stdout.split()
        for f in files:
            p = os.path.join(ROOT, f)
            if not os.path.isfile(p) or f.endswith(".lock") or f.endswith("package-lock.json"): continue
            try: text = open(p).read()
            except UnicodeDecodeError: continue
            self.assertNotIn("/Users/", text, f)


class BaseConfig(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        p = mock.patch.object(engine, "STATE", self.tmp); p.start(); self.addCleanup(p.stop)

    def test_plugin_paths_are_filled_in_where_the_plugin_lives(self):
        cfg = caps._base_config()
        self.assertEqual(cfg["instructions"], [os.path.join(engine.PLUGIN, "skills", "delegating-to-cheap-models", "agent-rules.md")])
        self.assertNotIn("{PLUGIN}", json.dumps(cfg))

    def test_claude_models_need_their_node_package_installed(self):
        prov = os.path.join(engine.PLUGIN, "skills", "delegating-to-cheap-models", "provider", "node_modules")
        with mock.patch.object(caps.os.path, "isdir", side_effect=lambda p: False if p == prov else os.path.isdir(p)):
            cfg = caps._base_config()
        self.assertEqual([p for p in cfg["provider"] if p.startswith("claude-code")], [])   # no node needed for OpenRouter models
        self.assertIn("openrouter", cfg["provider"])
        with mock.patch.object(caps.os.path, "isdir", side_effect=lambda p: True if p == prov else os.path.isdir(p)):
            cfg = caps._base_config()
        self.assertEqual(cfg["provider"]["claude-code"]["npm"], "file://" + os.path.join(engine.PLUGIN, "skills", "delegating-to-cheap-models", "provider", "index.js"))

    def test_claude_is_one_provider_with_each_model_named_by_its_version(self):
        prov = os.path.join(engine.PLUGIN, "skills", "delegating-to-cheap-models", "provider", "node_modules")
        with mock.patch.object(caps.os.path, "isdir", side_effect=lambda p: True if p == prov else os.path.isdir(p)):
            cfg = caps._base_config()
        self.assertEqual([p for p in cfg["provider"] if p.startswith("claude-code")], ["claude-code"])
        claude = cfg["provider"]["claude-code"]
        self.assertEqual(claude["name"], "Claude")
        self.assertEqual({k: m["name"] for k, m in claude["models"].items()},
                         {"fable": "Claude Fable 5.2", "opus": "Claude Opus 5.5", "sonnet": "Claude Sonnet 5.5", "haiku": "Claude Haiku 5.5"})
        self.assertEqual(sorted(claude["models"]), sorted(engine.SUB_MODELS))
        # access comes from the session's agent (provider/launch.js), not from a fixed list here
        self.assertEqual(claude["options"]["defaultSettings"], {"settingSources": []})


class Key(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.plugin = os.path.join(self.tmp, "plugin"); os.makedirs(self.plugin)
        for name, val in (("STATE", os.path.join(self.tmp, "state")), ("PLUGIN", self.plugin)):
            p = mock.patch.object(engine, name, val); p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(engine.os.path, "expanduser", side_effect=lambda s: s.replace("~", os.path.join(self.tmp, "home"))); p.start(); self.addCleanup(p.stop)

    def env(self, **kw):
        e = {k: v for k, v in os.environ.items() if k != "OPENROUTER_API_KEY"}; e.update(kw)
        return mock.patch.dict(os.environ, e, clear=True)

    def test_the_setting_wins(self):
        with self.env(OPENROUTER_API_KEY="sk-or-v1-fromsettings0000"):
            self.assertEqual(engine._openrouter_key(), ("Claude plugin settings", "sk-or-v1-fromsettings0000"))

    def test_an_unfilled_setting_is_not_a_key(self):
        with self.env(OPENROUTER_API_KEY="${user_config.openrouter_api_key}"):
            self.assertEqual(engine._openrouter_key(), ("not set", ""))

    def test_the_dashboard_saves_the_key_where_updates_do_not_remove_it(self):
        with self.env():
            r = engine.set_openrouter_key("sk-or-v1-fromdashboard000")
            self.assertTrue(r["ok"])
            path = os.path.join(engine.STATE, ".env")
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            write(os.path.join(self.plugin, ".env"), "OPENROUTER_API_KEY=sk-or-v1-oldplugincopy00\n", 0o600)
            self.assertEqual(engine._openrouter_key(), (path, "sk-or-v1-fromdashboard000"))

    def test_agents_sh_reads_the_same_places(self):
        text = open(os.path.join(ROOT, "skills", "delegating-to-cheap-models", "agents.sh")).read()
        self.assertIn('${DELEGATE_STATE:-$HOME/.local/state/delegate}/.env', text)
        self.assertIn("'${'*", text)   # an unfilled setting is dropped


class Launcher(unittest.TestCase):
    """bin/delegate-mcp builds a private Python with uv once and starts the server on it, whatever PATH Claude has."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.home = os.path.join(self.tmp, "home"); os.makedirs(self.home)
        self.state = os.path.join(self.tmp, "state")
        self.log = os.path.join(self.tmp, "uv.log")
        # a stand-in uv: `venv` makes a python that is this test's python, `pip install` records the call
        write(os.path.join(self.home, ".local", "bin", "uv"), f'''#!/bin/bash
echo "$*" >> "{self.log}"
if [ "$1" = venv ]; then d="${{@: -1}}"; mkdir -p "$d/bin"; ln -sf "{sys.executable}" "$d/bin/python"; ln -sf "{sys.executable}" "$d/bin/python3"; fi
exit 0
''')

    def launch(self, *args, path="/usr/bin:/bin", **env):
        e = {"HOME": self.home, "PATH": path, "DELEGATE_STATE": self.state, **env}
        return subprocess.run([os.path.join(ROOT, "bin", "delegate-mcp"), *args], env=e, capture_output=True, text=True, timeout=60)

    def test_builds_python_once_with_uv_found_outside_path(self):
        r = self.launch("--check")
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = open(self.log).read().splitlines()
        self.assertTrue(calls[0].startswith("venv") and "3.12" in calls[0], calls)
        self.assertTrue(any(c.startswith("pip install") and "requirements.txt" in c for c in calls), calls)
        info = json.loads(r.stdout)
        self.assertEqual(info["python"], os.path.join(self.state, "python", "bin", "python"))
        for d in (os.path.join(self.state, "python", "bin"), os.path.join(self.home, ".opencode", "bin"), os.path.join(self.home, ".local", "bin"), "/opt/homebrew/bin"):
            self.assertIn(d, info["path"].split(":"))
        self.assertLess(info["path"].split(":").index(os.path.join(self.home, ".opencode", "bin")), info["path"].split(":").index("/opt/homebrew/bin"))
        n = len(calls)
        self.assertEqual(self.launch("--check").returncode, 0)
        self.assertEqual(len(open(self.log).read().splitlines()), n)   # nothing rebuilt the second time

    def test_a_new_requirement_is_installed_on_the_next_start(self):
        self.launch("--check")
        with open(os.path.join(self.state, "python", ".requirements"), "w") as f: f.write("old")
        self.launch("--check")
        self.assertEqual(sum(1 for c in open(self.log).read().splitlines() if c.startswith("venv")), 1)
        self.assertEqual(sum(1 for c in open(self.log).read().splitlines() if c.startswith("pip install")), 2)

    def test_the_key_from_settings_is_passed_on_and_an_unfilled_one_dropped(self):
        self.assertTrue(json.loads(self.launch("--check", OPENROUTER_API_KEY="sk-or-v1-x").stdout)["key"])
        self.assertFalse(json.loads(self.launch("--check", OPENROUTER_API_KEY="${user_config.openrouter_api_key}").stdout)["key"])
        self.assertFalse(json.loads(self.launch("--check", OPENROUTER_API_KEY="").stdout)["key"])

    def test_without_uv_it_says_how_to_fix_it(self):
        os.remove(os.path.join(self.home, ".local", "bin", "uv"))
        with mock.patch.dict(os.environ, {}):
            r = self.launch("--check", path="/nonexistent", DELEGATE_UV="/nonexistent/uv")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("install.sh", r.stderr)


class SelfInstall(unittest.TestCase):
    """Installed with `/plugin install` alone: on its first start the launcher fetches uv and opencode 2 itself, into the
    home folder, with the same installers install.sh uses. Here curl hands back stand-in installers."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.home = os.path.join(self.tmp, "home"); os.makedirs(self.home)
        self.bin = os.path.join(self.tmp, "bin"); os.makedirs(self.bin)
        self.log = os.path.join(self.tmp, "calls.log")
        uv = f'''#!/bin/bash
echo "uv $*" >> "{self.log}"
if [ "$1" = venv ]; then d="${{@: -1}}"; mkdir -p "$d/bin"; ln -sf "{sys.executable}" "$d/bin/python"; ln -sf "{sys.executable}" "$d/bin/python3"; fi
exit 0
'''
        write(os.path.join(self.tmp, "uv.stub"), uv)
        write(os.path.join(self.tmp, "opencode.stub"), "#!/bin/bash\necho 2.2.6\n")
        # curl prints an installer; each one records its arguments and puts its tool where the real one does
        write(os.path.join(self.bin, "curl"), f'''#!/bin/bash
echo "curl $*" >> "{self.log}"
[ -n "${{CURL_FAILS:-}}" ] && exit 22
case "$*" in
  *astral.sh/uv*) echo 'echo "uv-installer $*" >> "{self.log}"; mkdir -p "$HOME/.local/bin"; cp "{self.tmp}/uv.stub" "$HOME/.local/bin/uv"' ;;
  *opencode.ai/v2/install*) echo 'echo "opencode-installer $*" >> "{self.log}"; mkdir -p "$HOME/.opencode/bin"; cp "{self.tmp}/opencode.stub" "$HOME/.opencode/bin/opencode"' ;;
esac
''')

    def launch(self, *args, **env):
        e = {"HOME": self.home, "PATH": f"{self.bin}:/usr/bin:/bin", "DELEGATE_STATE": os.path.join(self.tmp, "state"),
             "DELEGATE_SEARCH_PATH": f"{self.home}/.opencode/bin:{self.home}/.local/bin", **env}
        return subprocess.run([os.path.join(ROOT, "bin", "delegate-mcp"), *args], env=e, capture_output=True, text=True, timeout=60)

    def calls(self):
        return open(self.log).read().splitlines() if os.path.exists(self.log) else []

    def test_first_start_fetches_uv_and_opencode_2_then_never_again(self):
        r = self.launch("--check")
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self.calls()
        self.assertIn("curl -fsSL https://astral.sh/uv/install.sh", calls)
        self.assertIn("curl -fsSL https://opencode.ai/v2/install", calls)
        self.assertIn("opencode-installer --version 2.2.6 --no-modify-path", calls)
        self.assertTrue(any(c.startswith("uv venv") for c in calls))      # the fetched uv built the Python
        self.assertIn("first start", r.stderr)                             # says why it takes a while
        n = len(calls)
        self.assertEqual(self.launch("--check").returncode, 0)
        self.assertEqual(len(self.calls()), n)                             # nothing fetched or built the second time

    def test_an_old_opencode_is_replaced(self):
        write(os.path.join(self.home, ".opencode", "bin", "opencode"), "#!/bin/bash\necho 1.4.2\n")
        write(os.path.join(self.home, ".local", "bin", "uv"), open(os.path.join(self.tmp, "uv.stub")).read())
        self.launch("--check")
        self.assertIn("opencode-installer --version 2.2.6 --no-modify-path", self.calls())
        self.assertFalse(any("astral.sh" in c for c in self.calls()))

    def test_tools_that_are_there_are_left_alone(self):
        write(os.path.join(self.home, ".opencode", "bin", "opencode"), "#!/bin/bash\necho 2.3.0\n")
        write(os.path.join(self.home, ".local", "bin", "uv"), open(os.path.join(self.tmp, "uv.stub")).read())
        self.assertEqual(self.launch("--check").returncode, 0)
        self.assertFalse(any(c.startswith("curl") for c in self.calls()))

    def test_a_failed_start_leaves_no_lock_behind(self):
        r = self.launch("--check", CURL_FAILS="1")
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "state", "python.lock")))

    def test_no_internet_says_what_to_run(self):
        r = self.launch("--check", CURL_FAILS="1")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("install.sh | bash", r.stderr)

    def test_the_installer_and_the_launcher_pin_the_same_opencode(self):
        import re
        pin = lambda f: re.search(r'OPENCODE_VERSION="([^"]+)"', open(os.path.join(ROOT, f)).read()).group(1)
        self.assertEqual(pin("install.sh"), pin("bin/delegate-mcp"))


class Installer(unittest.TestCase):
    """install.sh with every outside command replaced by a stand-in that records how it was called."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.home = os.path.join(self.tmp, "home"); os.makedirs(self.home)
        self.bin = os.path.join(self.tmp, "bin"); os.makedirs(self.bin)
        self.log = os.path.join(self.tmp, "calls.log")
        self.plugin = os.path.join(self.home, ".claude", "plugins", "cache", "delegate-local", "delegate", "0.5.0")
        shutil.copytree(ROOT, self.plugin, ignore=shutil.ignore_patterns(".git", "tests", "node_modules", "__pycache__", ".pytest_cache"))
        self.tty = os.path.join(self.tmp, "tty")
        rec = f'echo "$(basename "$0") $*" >> "{self.log}"'
        # the stand-in Claude CLI: installing writes the plugin registry, configure records the JSON it is given on stdin
        write(os.path.join(self.bin, "claude"), f'''#!/bin/bash
{rec}
if [ "$1 $2" = "plugin install" ]; then mkdir -p "$HOME/.claude/plugins"
  printf '{{"version":2,"plugins":{{"delegate@delegate-local":[{{"scope":"user","installPath":"{self.plugin}"}}]}}}}' > "$HOME/.claude/plugins/installed_plugins.json"; fi
if [ "$1 $2" = "plugin configure" ]; then cat > "{self.tmp}/configure.stdin"; fi
exit 0
''')
        write(os.path.join(self.bin, "uv"), f'''#!/bin/bash
{rec}
if [ "$1" = venv ]; then d="${{@: -1}}"; mkdir -p "$d/bin"; ln -sf "{sys.executable}" "$d/bin/python"; ln -sf "{sys.executable}" "$d/bin/python3"; fi
if [ "$1" = run ]; then shift; while [ "$1" != python ]; do shift; done; shift; exec "{sys.executable}" "$@"; fi
exit 0
''')
        for name, body in (("opencode", 'echo "2.2.6"'), ("git", 'echo "git version 2.50"'), ("browser-use", "true"),
                           ("curl", 'echo "echo installer-ran-\\"$*\\""'), ("uname", 'echo Darwin')):
            write(os.path.join(self.bin, name), f"#!/bin/bash\n{rec}\n{body}\n")

    def install(self, key="sk-or-v1-testkey0000000000\n", **env):
        with open(self.tty, "w") as f: f.write(key)
        e = {"HOME": self.home, "PATH": f"{self.bin}:/usr/bin:/bin", "DELEGATE_TTY": self.tty, "DELEGATE_STATE": os.path.join(self.tmp, "state"),
             "DELEGATE_CHROME": "/bin/sh",
             "DELEGATE_SEARCH_PATH": f"{self.home}/.local/bin:{self.home}/.opencode/bin", **env}
        r = subprocess.run(["bash", os.path.join(ROOT, "install.sh")], env=e, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
        calls = open(self.log).read().splitlines() if os.path.exists(self.log) else []
        return r, calls

    def test_installs_the_plugin_and_saves_the_key_in_claude_settings(self):
        os.remove(os.path.join(self.bin, "browser-use"))
        r, calls = self.install()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("claude plugin install delegate --marketplace gitmaster3000/delegate --scope user", calls)
        self.assertIn("claude plugin configure delegate@delegate-local --values-stdin", calls)
        self.assertEqual(json.load(open(os.path.join(self.tmp, "configure.stdin"))), {"openrouter_api_key": "sk-or-v1-testkey0000000000"})
        self.assertTrue(any(c.startswith("uv tool install browser-use") for c in calls), calls)
        self.assertTrue(os.path.isfile(os.path.join(self.tmp, "state", "python", ".requirements")))   # the server's Python is ready
        for c in calls: self.assertNotIn("sk-or-v1-testkey", c)          # the key never appears on a command line
        self.assertNotIn("sk-or-v1-testkey", r.stdout + r.stderr)
        self.assertIn("/plugin", r.stdout)                               # says where to change the key later

    def test_an_empty_answer_keeps_the_key(self):
        r, calls = self.install(key="\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(any("configure" in c and "values-stdin" in c for c in calls))

    def test_tools_already_there_are_not_installed_again(self):
        r, calls = self.install()
        self.assertFalse(any(c.startswith("curl") for c in calls), calls)

    def test_missing_tools_are_installed_without_admin_rights(self):
        os.remove(os.path.join(self.bin, "opencode"))
        r, calls = self.install()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("curl -fsSL https://opencode.ai/v2/install", calls)
        os.remove(os.path.join(self.bin, "uv")); os.remove(self.log)
        r, calls = self.install()     # the stand-in installer installs nothing, so it stops there with a reason
        self.assertIn("curl -LsSf https://astral.sh/uv/install.sh", calls)
        self.assertIn("uv was installed but not found", r.stdout)
        self.assertNotIn("sudo", open(os.path.join(ROOT, "install.sh")).read())

    def test_an_old_opencode_is_replaced_by_version_2(self):
        write(os.path.join(self.bin, "opencode"), f'#!/bin/bash\necho "opencode $*" >> "{self.log}"\necho 1.4.2\n')
        r, calls = self.install()
        self.assertTrue(any(c.startswith("curl") and "opencode.ai/v2/install" in c for c in calls), calls)
        self.assertIn('OPENCODE_VERSION="2.', open(os.path.join(ROOT, "install.sh")).read())
        self.assertIn("opencode.ai/v2/install", open(os.path.join(ROOT, "install.sh")).read())   # opencode.ai/install refuses version 2   # the curl installer gives version 1 unless asked
        self.assertIn('--version "$OPENCODE_VERSION"', open(os.path.join(ROOT, "install.sh")).read())

    def test_no_chrome_is_a_warning_not_a_failure(self):
        r, _ = self.install(DELEGATE_CHROME="/nonexistent/Chrome")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Chrome", r.stdout)

    def test_windows_without_wsl_stops_with_a_reason(self):
        write(os.path.join(self.bin, "uname"), "#!/bin/bash\necho MINGW64_NT-10.0\n")
        r, calls = self.install()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("wsl --install", r.stdout + r.stderr)
        self.assertFalse(any(c.startswith("claude") for c in calls))


class BudgetGate(unittest.TestCase):
    def test_the_budget_gate_finds_the_skill_inside_the_plugin(self):
        text = open(os.path.join(ROOT, "bin", "budget_gate.py")).read()
        self.assertNotIn('expanduser("~/.claude/skills', text)


if __name__ == "__main__":
    unittest.main()
