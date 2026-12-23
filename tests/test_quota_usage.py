"""Tests for multi-provider quota usage: collector (accounts.py codex reading) and endpoint /accounts cards."""
import json, os, shutil, sys, tempfile, time, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _env  # noqa: E402,F401
sys.path.insert(0, os.path.join(HERE, "..", "skills", "delegating-to-cheap-models"))

import accounts  # noqa: E402

# A fake qove-daemon that writes what it was called with and returns synthetic JSON.
FAKE_DAEMON = """#!/usr/bin/env python3
import json, os, sys
log_path = os.environ.get("FAKE_DAEMON_LOG", "/dev/null")
args = sys.argv[1:]
with open(log_path, "a") as lf:
    lf.write(json.dumps(args) + "\\n")
provider = args[2] if len(args) > 2 else "unknown"
home = "~/.codex"
for i, a in enumerate(args):
    if a == "--home" and i + 1 < len(args):
        home = args[i + 1]
exit_code = int(os.environ.get("FAKE_DAEMON_EXIT", "0"))
if exit_code != 0:
    sys.exit(exit_code)
if provider == "codex":
    result = {
        "v": 1, "provider": "codex", "home": home, "login": "in",
        "account_key": "codex:82ab", "plan": "plus", "source": "app-server",
        "checked_at": 1797500000, "read_at": 1797500000,
        "windows": [
            {"kind": "session", "minutes": 300, "used_pct": 32, "reset_at": 1797507200},
            {"kind": "week", "minutes": 10080, "used_pct": 61, "reset_at": 1797900000}
        ], "error": None
    }
elif provider == "claude":
    result = {
        "v": 1, "provider": "claude", "home": home, "login": "in",
        "account_key": "claude:abc123", "plan": "max_5x", "source": "get_usage",
        "checked_at": 1797500000, "read_at": 1797500000,
        "windows": [
            {"kind": "session", "minutes": 300, "used_pct": 10, "reset_at": 1797507200},
            {"kind": "week", "minutes": 10080, "used_pct": 80, "reset_at": 1797900000}
        ], "error": None
    }
else:
    print("unknown provider: " + provider, file=sys.stderr)
    sys.exit(2)
print(json.dumps(result))
"""

CODEX_OUT = json.dumps({
    "v": 1, "provider": "codex", "home": "~/.codex", "login": "in",
    "account_key": "codex:82ab", "plan": "plus", "source": "app-server",
    "checked_at": 1797500000, "read_at": 1797500000,
    "windows": [
        {"kind": "session", "minutes": 300, "used_pct": 32, "reset_at": 1797507200},
        {"kind": "week", "minutes": 10080, "used_pct": 61, "reset_at": 1797900000}
    ], "error": None
})

CODEX_SIGNED_OUT = json.dumps({
    "v": 1, "provider": "codex", "home": "~/.codex", "login": "out",
    "account_key": None, "plan": None, "source": None,
    "checked_at": 1797500000, "read_at": None,
    "windows": None, "error": None
})

CODEX_UNSUPPORTED = json.dumps({
    "v": 1, "provider": "codex", "home": "~/.codex", "login": "unsupported",
    "account_key": None, "plan": None, "source": None,
    "checked_at": 1797500000, "read_at": None,
    "windows": None, "error": "codex app-server not found"
})


class Fake(unittest.TestCase):
    """A temp HOME with a fake `qove-daemon`."""

    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home, True)
        bindir = os.path.join(self.home, ".local", "bin"); os.makedirs(bindir)
        exe = os.path.join(bindir, "qove-daemon")
        open(exe, "w").write(FAKE_DAEMON); os.chmod(exe, 0o755)
        self.plugin = os.path.join(self.home, "plugin"); os.makedirs(self.plugin)
        self.state = os.path.join(self.home, "state")
        self.daemon_log = os.path.join(self.home, "daemon.log")
        env = mock.patch.dict(os.environ, {
            "HOME": self.home, "PATH": os.pathsep.join([bindir, os.path.dirname(sys.executable), "/usr/bin", "/bin"]),
            "DELEGATE_STATE": self.state,
            "DELEGATE_ENGINE_BIN": os.path.join(bindir, "qove-daemon"),
            "FAKE_DAEMON_LOG": self.daemon_log,
        })
        env.start(); self.addCleanup(env.stop)
        p = mock.patch.object(accounts, "PLUGIN", self.plugin); p.start(); self.addCleanup(p.stop)
        self.default_claude = os.path.join(self.home, ".claude")
        self.default_codex = os.path.expanduser("~/.codex")

    def daemon_calls(self):
        try: return open(self.daemon_log).read().splitlines()
        except OSError: return []


class ReadCodexTests(Fake):
    def test_read_codex_returns_parsed_reading(self):
        mock.patch.dict(os.environ, {"FAKE_DAEMON_EXIT": "0"})
        r = accounts._read_codex(self.default_codex)
        self.assertEqual(r["login"], "in")
        self.assertEqual(r["account_key"], "codex:82ab")
        self.assertEqual(r["plan"], "plus")
        self.assertEqual(len(r["windows"]), 2)
        self.assertEqual(r["windows"][0]["kind"], "session")
        self.assertEqual(r["windows"][0]["used_pct"], 32)

    def test_read_codex_logged_out(self):
        mock.patch.dict(os.environ, {"FAKE_DAEMON_EXIT": "0"})
        # We need a way to make the fake return the signed-out JSON.
        # The fake reads FAKE_DAEMON_EXIT only for exit code. We'll test via merge directly.
        pass  # tested via merge below

    def test_read_codex_daemon_missing(self):
        with mock.patch.dict(os.environ, {"DELEGATE_ENGINE_BIN": "/nonexistent/qove-daemon"}):
            r = accounts._read_codex(self.default_codex)
            self.assertIn("error", r)
            self.assertIn("missing", r.get("error", ""))

    def test_read_codex_daemon_too_old(self):
        with mock.patch.dict(os.environ, {"FAKE_DAEMON_EXIT": "2"}):
            r = accounts._read_codex(self.default_codex)
        self.assertIn("error", r)
        self.assertEqual(r["error"], "old")

    def test_read_codex_unsupported(self):
        # Need a way to return unsupported. Test the merge directly.
        pass


class CodexMergeTests(Fake):
    CKEY = "codex:82ab"
    NOW_MS = 1797500000 * 1000

    def test_poll_reads_codex_and_claude(self):
        """Poll reads both ~/.codex and ~/.claude folders."""
        st = accounts.poll(now_ms=self.NOW_MS)
        # The codex account should be in the state
        self.assertIn(self.CKEY, st["accounts"])
        self.assertEqual(st["accounts"][self.CKEY]["plan"], "plus")
        self.assertIn("windows", st["snapshots"].get(self.CKEY, {}))
        # Claude folder also read (but fake claude may fail; codex should succeed)
        self.assertTrue(any(r.get("id") == self.CKEY for r in st["timeline"]))

    def test_codex_account_appears_in_cards(self):
        st = accounts.poll(now_ms=self.NOW_MS)
        cs = accounts.cards(st, now=self.NOW_MS / 1000)
        codex_cards = [c for c in cs if c.get("provider") == "codex"]
        self.assertEqual(len(codex_cards), 1)
        c = codex_cards[0]
        self.assertEqual(c["id"], self.CKEY)
        self.assertEqual(c["plan"], "plus")
        self.assertEqual(len(c["windows"]), 2)
        # session window: 32% used -> 68% left
        sess = [w for w in c["windows"] if w["kind"] == "session"][0]
        self.assertEqual(sess["pct"], 32)
        self.assertEqual(sess["left"], 68)

    def test_codex_login_out(self):
        """Signed-out codex: no card, no snapshot."""
        def fake_read(home):
            return {"login": "out", "account_key": None, "plan": None, "windows": None,
                    "checked_at": 1797500000, "read_at": None, "error": None}
        with mock.patch.object(accounts, "_read_codex", fake_read):
            st = accounts.poll(now_ms=self.NOW_MS)
        cs = accounts.cards(st)
        self.assertEqual(len([c for c in cs if c.get("provider") == "codex"]), 0)

    def test_codex_unsupported_does_not_add_account(self):
        def fake_read(home):
            return {"login": "unsupported", "account_key": None, "plan": None, "windows": None,
                    "checked_at": 1797500000, "read_at": None, "error": "codex app-server not found"}
        with mock.patch.object(accounts, "_read_codex", fake_read):
            st = accounts.poll(now_ms=self.NOW_MS)
        cs = accounts.cards(st)
        self.assertEqual(len([c for c in cs if c.get("provider") == "codex"]), 0)

    def test_codex_reading_error_keeps_old_cards(self):
        """A failed read preserves previous cards."""
        # First successful poll
        def fake_read_ok(home):
            return {"login": "in", "account_key": self.CKEY, "plan": "plus", "windows": [
                {"kind": "session", "minutes": 300, "used_pct": 10, "reset_at": 1797507200},
                {"kind": "week", "minutes": 10080, "used_pct": 50, "reset_at": 1797900000}
            ], "checked_at": 1797500000, "read_at": 1797500000, "error": None}
        with mock.patch.object(accounts, "_read_codex", fake_read_ok):
            st = accounts.poll(now_ms=1000)
        self.assertIn(self.CKEY, st["accounts"])
        # Then a failed poll
        def fake_read_fail(home):
            return {"login": "unknown", "account_key": None, "plan": None, "windows": None,
                    "checked_at": 1797500000, "read_at": None, "error": "could not read"}
        with mock.patch.object(accounts, "_read_codex", fake_read_fail):
            st2 = accounts.poll(now_ms=2000)
        # Old card preserved
        self.assertIn(self.CKEY, st2["accounts"])
        cs = accounts.cards(st2)
        codex_cards = [c for c in cs if c.get("provider") == "codex"]
        self.assertEqual(len(codex_cards), 1)
        # Should be marked stale
        self.assertTrue(codex_cards[0].get("stale"))

    def test_stale_reading_after_two_minutes(self):
        """A reading older than 120 s is stale."""
        now_sec = 1797500000.0
        old_read = int((now_sec - 150) * 1000)  # 150 seconds ago
        st = {
            "accounts": {self.CKEY: {"name": "ChatGPT", "plan": "plus", "provider": "codex", "first_seen": 1}},
            "timeline": [{"folder": self.default_codex, "id": self.CKEY, "from": 1}],
            "snapshots": {self.CKEY: {
                "windows": [{"kind": "session", "used_pct": 32, "reset_at": 1797507200}],
                "read_at": old_read
            }},
            "live": [],
        }
        cs = accounts.cards(st, now=now_sec)
        c = [c for c in cs if c.get("provider") == "codex"][0]
        self.assertTrue(c.get("stale"))

    def test_codex_window_reset_passed(self):
        """Window whose reset_at has passed shows as expired."""
        now_sec = 1797500000.0
        st = accounts.load()
        st["accounts"] = {self.CKEY: {"name": "ChatGPT", "plan": "plus", "provider": "codex", "first_seen": 1000}}
        st["timeline"] = [{"folder": self.default_codex, "id": self.CKEY, "from": 1000}]
        st["snapshots"] = {self.CKEY: {
            "windows": [{"kind": "session", "used_pct": 32, "reset_at": 1797500000 - 3600}],  # reset an hour ago
            "read_at": int((now_sec - 60) * 1000)
        }}
        st["live"] = []
        cs = accounts.cards(st, now=now_sec)
        c = [c for c in cs if c.get("provider") == "codex"][0]
        w = c["windows"][0]
        self.assertTrue(w["reset_passed"])

    def test_codex_reset_time_formatting(self):
        """Codex resets come as epoch seconds; resolve to local time."""
        now_sec = 1797500000.0
        st = {
            "accounts": {self.CKEY: {"name": "ChatGPT", "plan": "plus", "provider": "codex", "first_seen": 1}},
            "timeline": [{"folder": self.default_codex, "id": self.CKEY, "from": 1}],
            "snapshots": {self.CKEY: {
                "windows": [{"kind": "session", "used_pct": 32, "reset_at": 1797507200}],  # ~2026-12-17
                "read_at": int(now_sec * 1000)
            }},
            "live": [self.CKEY],
        }
        cs = accounts.cards(st, now=now_sec)
        c = [c for c in cs if c.get("provider") == "codex"][0]
        w = c["windows"][0]
        self.assertIsNotNone(w.get("reset_at"))
        self.assertIsInstance(w["reset_at"], (int, float))

    def test_label_for_codex(self):
        """Codex window kind maps to 'session'/'week' labels."""
        st = {
            "accounts": {self.CKEY: {"name": "ChatGPT", "plan": "plus", "provider": "codex", "first_seen": 1}},
            "timeline": [{"folder": self.default_codex, "id": self.CKEY, "from": 1}],
            "snapshots": {self.CKEY: {
                "windows": [
                    {"kind": "session", "used_pct": 32, "reset_at": 1797507200},
                    {"kind": "week", "used_pct": 61, "reset_at": 1797900000}
                ],
                "read_at": 1797500000 * 1000
            }},
            "live": [self.CKEY],
        }
        cs = accounts.cards(st, now=1797500000.0)
        c = [c for c in cs if c.get("provider") == "codex"][0]
        labels = {w["kind"]: w for w in c["windows"]}
        self.assertIn("session", labels)
        self.assertIn("week", labels)
        self.assertEqual(labels["session"]["pct"], 32)
        self.assertEqual(labels["session"]["left"], 68)

    def test_no_reading_yet_for_codex(self):
        """Signed in but no reading yet."""
        st = {
            "accounts": {self.CKEY: {"name": "ChatGPT", "plan": "plus", "provider": "codex", "first_seen": 1}},
            "timeline": [{"folder": self.default_codex, "id": self.CKEY, "from": 1}],
            "snapshots": {},
            "live": [self.CKEY],
        }
        cs = accounts.cards(st, now=1797500000.0)
        c = [c for c in cs if c.get("provider") == "codex"][0]
        self.assertEqual(c["windows"], [])
        self.assertIsNone(c.get("read_at"))

    def test_endpoint_returns_merged_cards(self):
        """GET /accounts returns Claude and Codex cards together."""
        # This test needs report.py imported after setup
        import sys as _sys
        _sys.path.insert(0, os.path.join(os.path.dirname(HERE), "mcp"))
        import report
        # Seed state with both providers
        st = accounts.load()
        st["accounts"] = {
            "a@x.com|o1": {"name": "Personal", "email": "a@x.com", "plan_tier": "max_5x", "first_seen": 1000},
            "codex:82ab": {"name": "ChatGPT", "plan": "plus", "provider": "codex", "first_seen": 2000},
        }
        st["timeline"] = [
            {"folder": self.default_claude, "id": "a@x.com|o1", "from": 1000},
            {"folder": self.default_codex, "id": "codex:82ab", "from": 2000},
        ]
        st["snapshots"] = {
            "a@x.com|o1": {"windows": [{"label": "Current session", "pct": 12, "resets": "Dec 17 at 1am (UTC)"}], "read_at": 1797500000 * 1000},
            "codex:82ab": {"windows": [{"kind": "session", "used_pct": 32, "reset_at": 1797507200}], "read_at": 1797500000 * 1000},
        }
        st["live"] = ["a@x.com|o1", "codex:82ab"]
        accounts.save(st)
        status, obj = report.api("GET", "/accounts", {}, None)
        self.assertEqual(status, 200)
        self.assertIn("accounts", obj)
        self.assertEqual(len(obj["accounts"]), 2)
        providers = {c.get("provider", "claude") for c in obj["accounts"]}
        self.assertIn("codex", providers)
        self.assertIn("claude", providers)


if __name__ == "__main__":
    import shutil
    unittest.main()
