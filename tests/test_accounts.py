import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _env  # noqa: E402,F401
sys.path.insert(0, os.path.join(HERE, "..", "skills", "delegating-to-cheap-models"))

import accounts  # noqa: E402

FAKE_CLAUDE = """#!/bin/sh
# answers like `claude auth status`, per config folder: files <fake>/<key>.auth, <key>.exit (key = folder name or "default")
key=default
[ -n "$CLAUDE_CONFIG_DIR" ] && key=$(basename "$CLAUDE_CONFIG_DIR")
echo "$key $*" >> "{fake}/calls"
[ -f "{fake}/$key.exit" ] && exit $(cat "{fake}/$key.exit")
case "$1" in
  auth) cat "{fake}/$key.auth" ;;
esac
"""

FAKE_DAEMON = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
log_path = os.environ.get("FAKE_DAEMON_LOG", "/dev/null")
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
# Allow FAKE_DAEMON_JSON env var to override the response
custom = os.environ.get("FAKE_DAEMON_JSON")
if custom:
    print(custom)
    sys.exit(0)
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
        "account_key": "claude:abc123", "plan": "max_5x", "source": "stream-json",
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


def auth(email, org, tier="max_20x"):
    return json.dumps({"loggedIn": True, "email": email, "orgId": org, "planTier": tier})


class Fake(unittest.TestCase):
    """A temp HOME with a fake `claude` and `qove-daemon` in ~/.local/bin."""

    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home, True)
        self.fake = os.path.join(self.home, "fake"); os.makedirs(self.fake)
        bindir = os.path.join(self.home, ".local", "bin"); os.makedirs(bindir)

        exe = os.path.join(bindir, "claude")
        open(exe, "w").write(FAKE_CLAUDE.replace("{fake}", self.fake)); os.chmod(exe, 0o755)

        daemon_exe = os.path.join(bindir, "qove-daemon")
        open(daemon_exe, "w").write(FAKE_DAEMON); os.chmod(daemon_exe, 0o755)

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
        self.default = os.path.join(self.home, ".claude")
        self.work = os.path.join(self.home, ".claude-work")

    def answer(self, key, auth_json=None, exit_code=None):
        if auth_json is not None: open(os.path.join(self.fake, key + ".auth"), "w").write(auth_json)
        if exit_code is not None: open(os.path.join(self.fake, key + ".exit"), "w").write(str(exit_code))

    def config(self, folders):
        json.dump({"accounts": {"folders": folders}}, open(os.path.join(self.plugin, "config.json"), "w"))

    def calls(self):
        try: return open(os.path.join(self.fake, "calls")).read().splitlines()
        except OSError: return []

    def daemon_calls(self):
        try: return open(self.daemon_log).read().splitlines()
        except OSError: return []


class ReadFolderTests(Fake):
    def test_read_default_folder(self):
        self.answer("default", auth("a@x.com", "o1"))
        self.assertEqual(accounts.read_folder(self.default), {
            "folder": self.default, "logged_in": True, "id": "a@x.com|o1", "email": "a@x.com", "plan_tier": "max_20x",
            "error": False})

    def test_read_other_folder_sets_config_dir(self):
        self.answer("default", auth("a@x.com", "o1"))
        self.answer(".claude-work", auth("b@y.com", "o2"))
        self.assertEqual(accounts.read_folder(self.work)["id"], "b@y.com|o2")

    def test_logged_out_folder(self):
        self.answer("default", json.dumps({"loggedIn": False}))
        r = accounts.read_folder(self.default)
        self.assertEqual((r["logged_in"], r["id"]), (False, None))
        self.assertFalse(any(" -p" in c for c in self.calls()))  # no /usage call

    def test_one_folder_failing_does_not_hide_others(self):
        self.answer("default", auth("a@x.com", "o1"))
        self.answer(".claude-work", exit_code=1)
        self.assertFalse(accounts.read_folder(self.work)["logged_in"])
        self.assertTrue(accounts.read_folder(self.default)["logged_in"])

    def test_folders_default_and_config(self):
        self.assertEqual(accounts.folders(), [self.default])
        self.config([{"path": "~/.claude-work"}])
        self.assertEqual(accounts.folders(), [self.default, self.work])


class TimelineTests(Fake):
    A = "claude:abc123"  # daemon account_key
    A_ALT = "claude:def456"

    def _set_daemon_json(self, js):
        mock.patch.dict(os.environ, {"FAKE_DAEMON_JSON": js}).start()

    def _cleanup_json(self):
        mock.patch.dict(os.environ, {"FAKE_DAEMON_JSON": ""}).start()

    def test_poll_records_account_snapshot_and_timeline(self):
        self.answer("default", auth("a@x.com", "o1"))
        st = accounts.poll(now_ms=1000)
        self.assertEqual(st["accounts"][self.A]["name"], "a")
        self.assertIn({"folder": self.default, "id": self.A, "from": 1000}, st["timeline"])
        self.assertIn("session", [w["kind"] for w in st["snapshots"][self.A]["windows"]])
        self.assertIsNotNone(st["snapshots"][self.A]["read_at"])

    def test_switch_in_folder_appends_timeline(self):
        self.answer("default", auth("a@x.com", "o1"))
        accounts.poll(now_ms=1000)
        # Simulate different account_key from daemon (switch)
        self._set_daemon_json(json.dumps({
            "v": 1, "provider": "claude", "home": self.default, "login": "in",
            "account_key": self.A_ALT, "plan": "max_5x", "source": "stream-json",
            "checked_at": 1797500000, "read_at": 1797500000,
            "windows": [{"kind": "session", "minutes": 300, "used_pct": 10, "reset_at": 1797507200}], "error": None
        }))
        self.answer("default", auth("b@y.com", "o2"))
        accounts.poll(now_ms=2000)
        self._cleanup_json()
        self.assertEqual(accounts.account_at(self.default, 1500), self.A)
        self.assertEqual(accounts.account_at(self.default, 2500), self.A_ALT)
        self.assertIsNone(accounts.account_at(self.default, 500))

    def test_no_duplicate_timeline_when_unchanged(self):
        self.answer("default", auth("a@x.com", "o1"))
        accounts.poll(now_ms=1000); st = accounts.poll(now_ms=2000)
        # Two entries: one for Claude folder, one for Codex folder
        self.assertEqual(len(st["timeline"]), 2)

    def test_logout_ends_attribution(self):
        self.answer("default", auth("a@x.com", "o1"))
        accounts.poll(now_ms=1000)
        self._set_daemon_json(json.dumps({
            "v": 1, "provider": "claude", "home": self.default, "login": "out",
            "account_key": None, "plan": None, "source": None,
            "checked_at": 1797500000, "read_at": None, "windows": None, "error": None
        }))
        self.answer("default", json.dumps({"loggedIn": False}))
        accounts.poll(now_ms=2000)
        self._cleanup_json()
        self.assertIsNone(accounts.account_at(self.default, 2500))

    def test_same_account_two_folders_one_card(self):
        self.config([{"path": "~/.claude-work"}])
        self.answer("default", auth("a@x.com", "o1"))
        self.answer(".claude-work", auth("a@x.com", "o1"))
        # Same account_key from daemon for both folders -> one Claude card; Codex adds one more
        st = accounts.poll(now_ms=1000)
        claude_cards = sum(1 for a in st["accounts"].values() if a.get("provider") != "codex")
        self.assertEqual(claude_cards, 1)

    def test_name_from_account_add_folder(self):
        self.config([{"path": "~/.claude-work", "name": "Work"}])
        self.answer("default", json.dumps({"loggedIn": False}))
        self.answer(".claude-work", auth("b@y.com", "o2"))
        st = accounts.poll(now_ms=1000)
        # The work account got account_key from daemon
        work_id = next(aid for aid in st["accounts"] if st["accounts"][aid]["name"] == "Work")
        self.assertIsNotNone(work_id)

    def test_rename(self):
        self.answer("default", auth("a@x.com", "o1"))
        accounts.poll(now_ms=1000)
        accounts.rename(self.A, " Personal ")
        self.assertEqual(accounts.load()["accounts"][self.A]["name"], "Personal")
        with self.assertRaises(ValueError):
            accounts.rename(self.A, " ")

    def test_corrupt_state_starts_fresh(self):
        os.makedirs(self.state, exist_ok=True)
        open(os.path.join(self.state, "accounts.json"), "w").write("{not json")
        self.assertEqual(accounts.load(), {"accounts": {}, "timeline": [], "snapshots": {}, "live": []})
        self.answer("default", auth("a@x.com", "o1"))
        accounts.poll(now_ms=1000)
        self.assertIn(self.A, json.load(open(os.path.join(self.state, "accounts.json")))["accounts"])


class CardTests(Fake):
    A, B = "a@x.com|o1", "b@y.com|o2"
    NOW = 1_800_000_000.0  # 2027-01-15
    READ_B = int((1_800_000_000.0 - 3600) * 1000)

    def two(self, b_resets):
        w = lambda pct, r: [{"label": "Current session", "pct": pct, "resets": r}]
        return {"accounts": {self.A: {"name": "a", "email": "a@x.com", "plan_tier": "max_20x", "first_seen": 1},
                             self.B: {"name": "b", "email": "b@y.com", "plan_tier": "pro", "first_seen": 2}},
                "timeline": [{"folder": self.default, "id": self.A, "from": 1}],
                "snapshots": {self.A: {"windows": w(12, "Jan 15 at 11pm (UTC)"), "read_at": int((self.NOW - 60) * 1000)},
                              self.B: {"windows": w(40, b_resets), "read_at": self.READ_B}},
                "live": [self.A]}

    def test_cards_live_first_with_left(self):
        c = accounts.cards(self.two("Jan 16 at 1am (UTC)"), now=self.NOW)
        self.assertEqual([x["id"] for x in c], [self.A, self.B])
        self.assertTrue(c[0]["live"])
        self.assertEqual(c[0]["windows"][0]["left"], 88)

    def test_stale_card_keeps_snapshot(self):
        b = accounts.cards(self.two("Jan 16 at 1am (UTC)"), now=self.NOW)[1]
        self.assertEqual((b["live"], b["read_at"], b["windows"][0]["pct"], b["windows"][0]["reset_passed"]), (False, self.READ_B, 40, False))

    def test_stale_card_after_reset_shows_zero(self):
        w = accounts.cards(self.two("Jan 15 at 1am (UTC)"), now=self.NOW)[1]["windows"][0]
        self.assertEqual((w["pct"], w["left"], w["reset_passed"]), (0, 100, True))

    def test_unparseable_reset_keeps_snapshot(self):
        w = accounts.cards(self.two("soon"), now=self.NOW)[1]["windows"][0]
        self.assertEqual((w["pct"], w["reset_passed"]), (40, False))

    def test_reset_ts(self):
        self.assertIsNone(accounts.reset_ts("soon"))
        self.assertEqual(accounts.reset_ts("Jan 15 at 1am (UTC)", now=self.NOW), 1799974800.0)


class DaemonCardTests(Fake):
    """Card tests with daemon-format windows (kind, used_pct, reset_at as epoch)."""
    CKEY = "claude:abc123"
    NOW = 1_800_000_000.0

    def test_daemon_format_windows(self):
        st = {"accounts": {self.CKEY: {"name": "Personal", "email": "a@x.com", "plan_tier": "max_5x", "first_seen": 1}},
              "timeline": [{"folder": self.default, "id": self.CKEY, "from": 1}],
              "snapshots": {self.CKEY: {"windows": [
                  {"kind": "session", "used_pct": 12, "reset_at": self.NOW + 3600},
                  {"kind": "week", "used_pct": 34, "reset_at": self.NOW + 86400 * 3},
              ], "read_at": int(self.NOW * 1000)}},
              "live": [self.CKEY]}
        c = accounts.cards(st, now=self.NOW)[0]
        self.assertEqual(len(c["windows"]), 2)
        sess = [w for w in c["windows"] if w["kind"] == "session"][0]
        self.assertEqual(sess["pct"], 12)
        self.assertEqual(sess["left"], 88)
        self.assertEqual(sess["label"], "This session")
        wk = [w for w in c["windows"] if w["kind"] == "week"][0]
        self.assertEqual(wk["pct"], 34)
        self.assertEqual(wk["left"], 66)
        self.assertEqual(wk["label"], "This week")

    def test_week_model_window(self):
        """week_model rows show as 'This week, <label>'."""
        st = {"accounts": {self.CKEY: {"name": "Claude", "email": "a@x.com", "plan_tier": "max_20x", "first_seen": 1}},
              "timeline": [{"folder": self.default, "id": self.CKEY, "from": 1}],
              "snapshots": {self.CKEY: {"windows": [
                  {"kind": "week_model", "minutes": 10080, "used_pct": 80, "reset_at": self.NOW + 86400, "label": "Fable"},
              ], "read_at": int(self.NOW * 1000)}},
              "live": [self.CKEY]}
        c = accounts.cards(st, now=self.NOW)[0]
        w = c["windows"][0]
        self.assertEqual(w["label"], "This week, Fable")
        self.assertEqual(w["pct"], 80)

    def test_no_session_window(self):
        """Session window absent: it simply doesn't appear (not a number)."""
        st = {"accounts": {self.CKEY: {"name": "Claude", "email": "a@x.com", "plan_tier": "max_20x", "first_seen": 1}},
              "timeline": [{"folder": self.default, "id": self.CKEY, "from": 1}],
              "snapshots": {self.CKEY: {"windows": [
                  {"kind": "week", "minutes": 10080, "used_pct": 61, "reset_at": self.NOW + 86400},
              ], "read_at": int(self.NOW * 1000)}},
              "live": [self.CKEY]}
        c = accounts.cards(st, now=self.NOW)[0]
        self.assertEqual(len(c["windows"]), 1)
        self.assertEqual(c["windows"][0]["kind"], "week")


class AttributionTests(Fake):
    A, B = "a@x.com|o1", "b@y.com|o2"

    def setUp(self):
        super().setUp()
        import chats, budget
        self.chats, self.budget = chats, budget
        self.now = time.time()
        self.t0, self.t1 = self.now - 3600, self.now - 1800   # a logged in at t0, b at t1 (seconds)

    def timeline(self, entries):
        st = accounts.load()
        st["timeline"] = entries
        for aid in {e["id"] for e in entries if e["id"]}:
            st["accounts"][aid] = {"name": aid[0], "email": aid.split("|")[0], "plan_tier": None, "first_seen": 0}
        accounts.save(st)

    def line(self, folder, name, ts):
        d = os.path.join(folder, "projects", "p"); os.makedirs(d, exist_ok=True)
        stamp = datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")
        msg = {"type": "assistant", "sessionId": name, "cwd": "/w/p", "timestamp": stamp, "uuid": f"{name}-{ts}",
               "message": {"id": f"{name}-{ts}", "model": "claude-sonnet-5-5", "usage": {"input_tokens": 100, "output_tokens": 10}}}
        open(os.path.join(d, name + ".jsonl"), "a").write(json.dumps(msg, separators=(",", ":")) + "\n")

    def accounts_of(self, result):
        return sorted(r["account"] for r in result["rows"])

    def test_chat_rows_split_by_account(self):
        self.timeline([{"folder": self.default, "id": self.A, "from": int(self.t0 * 1000)},
                       {"folder": self.default, "id": self.B, "from": int(self.t1 * 1000)}])
        self.line(self.default, "s1", self.t0 + 60); self.line(self.default, "s1", self.t1 + 60)
        self.assertEqual(self.accounts_of(self.chats.chat_usage(None)), [self.A, self.B])

    def test_chat_before_tracking_is_unassigned(self):
        self.timeline([{"folder": self.default, "id": self.A, "from": int(self.t0 * 1000)}])
        self.line(self.default, "s1", self.t0 - 60)
        self.assertEqual(self.accounts_of(self.chats.chat_usage(None)), ["unassigned"])

    def test_second_folder_transcripts_counted(self):
        self.config([{"path": "~/.claude-work"}])
        self.timeline([{"folder": self.work, "id": self.B, "from": int(self.t0 * 1000)}])
        self.line(self.work, "s2", self.t0 + 60)
        self.assertEqual(self.accounts_of(self.chats.chat_usage(None)), [self.B])

    def test_result_carries_accounts_and_windows(self):
        self.timeline([{"folder": self.default, "id": self.A, "from": int(self.t0 * 1000)}])
        r = self.chats.chat_usage(None)
        self.assertEqual([c["id"] for c in r["accounts"]], [self.A])
        self.assertEqual(set(r["windows"]), {self.A, "unassigned"})

    def test_budget_tokens_only_current_account(self):
        db = os.path.join(self.home, "oc.db")
        con = sqlite3.connect(db)
        con.execute("create table session_v2 (id, model, cost, tokens_input, tokens_output, tokens_cache_read, tokens_cache_write, time_created)")
        model = json.dumps({"providerID": "claude-code", "modelID": "sonnet"})
        con.execute("insert into session_v2 values ('r1', ?, 0, 1000, 0, 0, 0, ?)", (model, int((self.t0 + 60) * 1000)))
        con.execute("insert into session_v2 values ('r2', ?, 0, 7, 0, 0, 0, ?)", (model, int((self.t1 + 60) * 1000)))
        con.commit(); con.close()
        self.timeline([{"folder": self.default, "id": self.A, "from": int(self.t0 * 1000)},
                       {"folder": self.default, "id": self.B, "from": int(self.t1 * 1000)}])
        with mock.patch.object(self.budget, "DB", db):
            self.assertEqual(self.budget.usage(plan=False)["claude"]["week_tokens"], 7)


class AddFolderTests(Fake):
    def test_add_folder_creates_and_configures(self):
        r = accounts.add_folder("Work")
        accounts.add_folder("Work")
        self.assertTrue(os.path.isdir(self.work))
        folders = json.load(open(os.path.join(self.plugin, "config.json")))["accounts"]["folders"]
        self.assertEqual(folders, [{"path": "~/.claude-work", "name": "Work"}])
        self.assertEqual(r["login"], "CLAUDE_CONFIG_DIR=~/.claude-work claude /login")
        self.assertEqual(r["alias"], "alias claude-work='CLAUDE_CONFIG_DIR=~/.claude-work claude'")

    def test_add_folder_keeps_other_config(self):
        json.dump({"ui": {"port": 1}}, open(os.path.join(self.plugin, "config.json"), "w"))
        accounts.add_folder("Work")
        self.assertEqual(json.load(open(os.path.join(self.plugin, "config.json")))["ui"], {"port": 1})

    def test_add_folder_rejects_empty(self):
        with self.assertRaises(ValueError):
            accounts.add_folder("  !!")


class ReviewFixTests(Fake):
    A = "a@x.com|o1"
    NOW = 1_800_000_000.0  # 2027-01-15 08:00 UTC

    def test_stale_card_reset_days_ago_shows_zero(self):
        # read 5 days ago; its session reset 4 days ago: must read as reset, not roll into next year
        st = {"accounts": {self.A: {"name": "a", "email": "a@x.com", "plan_tier": None, "first_seen": 0}}, "timeline": [], "live": [],
              "snapshots": {self.A: {"windows": [{"label": "Current session", "pct": 80, "resets": "Jan 11 at 1am (UTC)"}],
                                     "read_at": int((self.NOW - 5 * 86400) * 1000)}}}
        w = accounts.cards(st, now=self.NOW)[0]["windows"][0]
        self.assertEqual((w["pct"], w["reset_passed"]), (0, True))

    def test_chat_window_of_old_reading_stays_in_the_past(self):
        import chats
        wins = [{"label": "Current week (all models)", "pct": 1, "resets": "Jan 11 at 1am (UTC)"}]
        s5, sw = chats._windows(wins, self.NOW, read_at=self.NOW - 5 * 86400)
        self.assertLess(sw, self.NOW)

    def test_chat_window_daemon_format(self):
        """_windows() works with daemon-format windows."""
        import chats
        wins = [{"kind": "session", "used_pct": 10, "reset_at": self.NOW + 5 * 3600},
                {"kind": "week", "used_pct": 34, "reset_at": self.NOW + 7 * 86400}]
        s5, sw = chats._windows(wins, self.NOW)
        self.assertIsNotNone(s5)
        self.assertIsNotNone(sw)
        self.assertEqual(s5, self.NOW + 5 * 3600 - 5 * 3600)  # reset_at - span
        self.assertEqual(sw, self.NOW + 7 * 86400 - 7 * 86400)

    def test_failed_read_keeps_timeline_and_is_not_live(self):
        self.answer("default", auth("a@x.com", "o1"))
        accounts.poll(now_ms=1000)
        # Simulate daemon failing
        mock.patch.dict(os.environ, {"FAKE_DAEMON_EXIT": "1"}).start()
        self.answer("default", auth("a@x.com", "o1"))
        st = accounts.poll(now_ms=2000)
        mock.patch.dict(os.environ, {"FAKE_DAEMON_EXIT": "0"}).start()
        self.assertEqual(accounts.account_at(self.default, 2500), "claude:abc123")
        # Timeline has at least the Claude folder entry (no duplicates) and Codex entry
        self.assertGreaterEqual(len([t for t in st["timeline"] if t["folder"] == self.default]), 1)
        claude_entries = [t for t in st["timeline"] if t["folder"] == self.default]
        self.assertEqual(len(claude_entries), 1)  # no duplicate from failed read
        self.assertEqual(st["live"], [])

    def test_wrong_shape_state_starts_fresh(self):
        os.makedirs(self.state, exist_ok=True)
        for bad in ('{"timeline": {}}', '{"accounts": []}', '{"timeline": [{"id": "x"}]}', '[]'):
            open(os.path.join(self.state, "accounts.json"), "w").write(bad)
            self.assertEqual(accounts.load(), {"accounts": {}, "timeline": [], "snapshots": {}, "live": []}, bad)

    def test_rename_during_poll_survives(self):
        self.answer("default", auth("a@x.com", "o1"))
        accounts.poll(now_ms=1000)
        real = accounts.read_folder
        def slow(folder):
            accounts.rename("claude:abc123", "Personal")   # a rename lands while the poll is reading claude
            return real(folder)
        with mock.patch.object(accounts, "read_folder", slow):
            accounts.poll(now_ms=2000)
        self.assertEqual(accounts.load()["accounts"]["claude:abc123"]["name"], "Personal")

    def test_plan_usage_reads_snapshot_without_running_claude(self):
        import budget
        st = accounts.load()
        st["timeline"] = [{"folder": self.default, "id": self.A, "from": 1}]
        st["snapshots"] = {self.A: {"windows": [
            {"kind": "session", "used_pct": 33, "reset_at": 1_800_000_000.0 + 3600},
        ], "read_at": int(time.time() * 1000)}}
        accounts.save(st)
        budget._plan.update(at=0, data=None)
        items = budget.plan_usage()
        self.assertIsNotNone(items)
        self.assertEqual(items[0]["used_pct"], 33)
        self.assertEqual(self.calls(), [])

    def test_budget_counts_all_runs_when_main_folder_logged_out(self):
        import budget
        db = os.path.join(self.home, "oc.db"); con = sqlite3.connect(db)
        con.execute("create table session_v2 (id, model, cost, tokens_input, tokens_output, tokens_cache_read, tokens_cache_write, time_created)")
        model = json.dumps({"providerID": "claude-code"})
        t = time.time()
        con.execute("insert into session_v2 values ('r1', ?, 0, 5, 0, 0, 0, ?)", (model, int((t - 600) * 1000)))
        con.commit(); con.close()
        st = accounts.load()
        st["timeline"] = [{"folder": self.default, "id": self.A, "from": int((t - 3600) * 1000)},
                          {"folder": self.default, "id": None, "from": int((t - 60) * 1000)}]
        accounts.save(st)
        with mock.patch.object(budget, "DB", db):
            self.assertEqual(budget.usage(plan=False)["claude"]["week_tokens"], 5)


if __name__ == "__main__":
    unittest.main()

def test_id_change_keeps_past_chats_with_their_account(tmp_path, monkeypatch):
    """Accounts used to be keyed email|org; chats before the daemon key still belong to the same card."""
    import accounts
    monkeypatch.setenv("DELEGATE_STATE", str(tmp_path))
    state = accounts._empty()
    state["accounts"]["a@x.test|org"] = {"name": "a", "email": "a@x.test", "plan_tier": "max", "first_seen": 1}
    state["timeline"] = [{"folder": "/h/.claude", "id": "a@x.test|org", "from": 1}]
    accounts._merge(state, [{"provider": "claude", "folder": "/h/.claude", "logged_in": True, "id": "claude:abc",
                             "auth_id": "a@x.test|org", "email": "a@x.test", "plan_tier": "max",
                             "windows": None, "read_at": None, "error": False}], 5)
    assert accounts.account_at("/h/.claude", 2, accounts.load()) == "claude:abc"
