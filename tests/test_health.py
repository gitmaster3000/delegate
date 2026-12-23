import json, logging, os, sys, tempfile, types, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "mcp"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _env  # noqa: E402,F401  (temp state folder and fake agents.sh before engine is imported)

engine = browser = None

IDS = ["key", "opencode", "service", "browser_use", "chrome", "profile", "self_test", "extension", "bridge", "proposals"]


def setUpModule():
    # imported here, not at module import: other test files set DELEGATE_STATE before they import engine
    global engine, browser
    import engine as e, browser as b
    engine, browser = e, b


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        for m in (mock.patch.object(engine, "STATE", self.tmp),
                  mock.patch.object(engine, "_openrouter_key", return_value=("not set", ""))):
            m.start(); self.addCleanup(m.stop)
        # app_log() binds its file handler to STATE the first time it is called; keep that from leaking into other tests
        lg, saved = logging.getLogger("delegate"), logging.getLogger("delegate").handlers[:]
        def restore():
            for h in lg.handlers[:]:
                if h not in saved: h.close()
            lg.handlers[:] = saved
        self.addCleanup(restore)

    def env_file(self):
        return os.path.join(self.tmp, ".env")


class Key(Base):
    KEY = "sk-or-v1-abcdefghijklmnop"

    def test_key_trims_quotes(self):
        res = engine.set_openrouter_key(f'  "{self.KEY}"  ', self.env_file())
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["masked"], engine._mask(self.KEY))
        self.assertEqual(open(self.env_file()).read().strip(), f"OPENROUTER_API_KEY={self.KEY}")

    def test_key_rejects_empty_and_spaces(self):
        for bad in ("", "   ", "sk or v1", "sk\nv1", '""'):
            res = engine.set_openrouter_key(bad, self.env_file())
            self.assertFalse(res["ok"], bad)
            self.assertTrue(res["errors"], bad)
        self.assertFalse(os.path.exists(self.env_file()))

    def test_key_file_mode_600(self):
        engine.set_openrouter_key(self.KEY, self.env_file())
        self.assertEqual(os.stat(self.env_file()).st_mode & 0o777, 0o600)

    def test_key_keeps_other_lines(self):
        open(self.env_file(), "w").write("OTHER=1\nOPENROUTER_API_KEY=old\n")
        engine.set_openrouter_key(self.KEY, self.env_file())
        text = open(self.env_file()).read()
        self.assertIn("OTHER=1", text)
        self.assertNotIn("old", text)
        self.assertEqual([l for l in text.splitlines() if l.startswith("OPENROUTER_API_KEY=")], [f"OPENROUTER_API_KEY={self.KEY}"])

    def test_key_never_in_log(self):
        lg = engine.app_log(); lg.info("before the key was set")
        engine.set_openrouter_key(self.KEY, self.env_file())
        for h in lg.handlers: h.flush()
        text = open(next(h.baseFilename for h in lg.handlers if hasattr(h, "baseFilename"))).read()
        self.assertNotIn(self.KEY, text)
        # and never in what was returned
        self.assertNotIn(self.KEY, json.dumps(engine.set_openrouter_key(self.KEY, self.env_file())))


class Health(Base):
    def test_health_lists_all_ids(self):
        rows = engine.health(home=self.tmp)
        self.assertEqual([r["id"] for r in rows], IDS)
        for r in rows:
            self.assertEqual(set(r), {"id", "ok", "what", "fix"})
            self.assertIsInstance(r["ok"], bool)
            self.assertIsInstance(r["what"], str)
            self.assertIsInstance(r["fix"], str)
            if r["ok"]: self.assertEqual(r["fix"], "")

    def test_health_without_key_says_which_models_need_it(self):
        with mock.patch.object(engine, "_openrouter_key", return_value=("not set", "")):
            rows = engine.health(home=self.tmp)
        key = next(r for r in rows if r["id"] == "key")
        self.assertFalse(key["ok"])
        for model in ("flash", "pro", "gemini"):
            self.assertIn(model, key["fix"])
        self.assertIn("OpenRouter", key["what"])

    def test_health_extension_and_bridge_follow_the_manifest(self):
        manifest = os.path.join(self.tmp, "Library", "Application Support", "Google", "Chrome", "NativeMessagingHosts", "com.delegate.bridge.json")
        os.makedirs(os.path.dirname(manifest), exist_ok=True); open(manifest, "w").write("{}")
        rows = {r["id"]: r for r in engine.health(home=self.tmp)}
        self.assertTrue(rows["extension"]["ok"]); self.assertTrue(rows["bridge"]["ok"])

    def test_health_reports_the_self_test(self):
        rows = {r["id"]: r for r in engine.health(home=self.tmp)}
        self.assertFalse(rows["self_test"]["ok"])
        self.assertIn("not run yet", rows["self_test"]["what"])
        self.assertTrue(rows["self_test"]["fix"])
        open(os.path.join(self.tmp, "selftest.json"), "w").write(json.dumps({"ok": True, "steps": []}))
        rows = {r["id"]: r for r in engine.health(home=self.tmp)}
        self.assertTrue(rows["self_test"]["ok"]); self.assertEqual(rows["self_test"]["fix"], "")


class SelfTest(Base):
    def green(self, title="Example Domain"):
        out = types.SimpleNamespace(stdout=title + "\n", returncode=0)
        return [mock.patch.object(browser, "find_chrome", return_value="/fake/chrome"),
                mock.patch.object(browser, "_spawn", return_value=4242),
                mock.patch.object(engine, "_openrouter_key", return_value=("test", "sk-or-v1-abcdefghijklmnop")),
                mock.patch.object(engine, "_browser_use", return_value=out)]

    def test_self_test_everything_green(self):
        pats = self.green()
        for p in pats: p.start(); self.addCleanup(p.stop)
        res = engine.self_test()
        self.assertTrue(res["ok"], res)
        self.assertTrue(all(s["ok"] for s in res["steps"]))

    def test_self_test_red_does_not_block_other_checks(self):
        pats = self.green(title="")           # the page title comes back empty: that one step is red
        for p in pats: p.start(); self.addCleanup(p.stop)
        res = engine.self_test()              # must not raise and must still report every step
        self.assertFalse(res["ok"])
        self.assertGreaterEqual(len(res["steps"]), 3)
        self.assertEqual([s for s in res["steps"] if s["name"] == "chrome"][0]["ok"], True)
        self.assertEqual([s for s in res["steps"] if s["name"] == "read title"][0]["ok"], False)


class Doctor(Base):
    def test_doctor_keeps_tuples_and_gains_new_checks(self):
        rows = [{"id": "browser_use", "ok": False, "what": "browser-use not installed", "fix": "install it"},
                {"id": "chrome", "ok": True, "what": "Chrome /fake/chrome", "fix": ""},
                {"id": "extension", "ok": False, "what": "Delegate Chrome extension not installed", "fix": "load it"}]
        with mock.patch.object(engine, "health", return_value=rows):
            res = engine.doctor()
        for row in res:
            self.assertIsInstance(row, tuple); self.assertEqual(len(row), 3)
        self.assertIn(("browser-use not installed", "install it"), [(w, f) for _, w, f in res])
        whats = " ".join(w for _, w, _ in res)
        self.assertIn("browser-use", whats); self.assertIn("extension", whats)

    def test_doctor_names_the_models_that_need_the_key(self):
        with mock.patch.object(engine, "health", return_value=[]):
            res = engine.doctor()
        fix = next(f for ok, w, f in res if "OpenRouter key" in w)
        for model in ("flash", "pro", "gemini", "*-api"):
            self.assertIn(model, fix)


if __name__ == "__main__":
    unittest.main()
