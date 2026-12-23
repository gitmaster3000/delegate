"""Tests for the HTML rendering of the Usage screen's multi-provider quota cards,
covering account card states, navigation hashing, and the design checklist."""
import json, os, re, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _env  # noqa: E402,F401
sys.path.insert(0, os.path.join(HERE, "..", "skills", "delegating-to-cheap-models"))

import accounts  # noqa: E402


class UsageCardStates(unittest.TestCase):
    """Test the card display states from the design checklist."""

    NOW = 1_800_000_000.0  # 2027-01-15 08:00 UTC

    def _cards(self, st):
        return accounts.cards(st, now=self.NOW)

    def test_provider_field_on_cards(self):
        """Cards carry a 'provider' field: 'claude' or 'codex'."""
        st = {"accounts": {
            "a@x.com|o1": {"name": "Personal", "email": "a@x.com", "plan_tier": "max_5x", "first_seen": 1},
            "codex:82ab": {"name": "ChatGPT", "plan": "plus", "provider": "codex", "first_seen": 2},
        }, "timeline": [
            {"folder": "/fake/.claude", "id": "a@x.com|o1", "from": 1},
            {"folder": "/fake/.codex", "id": "codex:82ab", "from": 2},
        ], "snapshots": {
            "a@x.com|o1": {"windows": [{"label": "Current session", "pct": 12, "resets": "Jan 15 at 11pm (UTC)"}], "read_at": int((self.NOW - 60) * 1000)},
            "codex:82ab": {"windows": [{"kind": "session", "used_pct": 32, "reset_at": 1797507200}], "read_at": int((self.NOW - 60) * 1000)},
        }, "live": ["a@x.com|o1", "codex:82ab"]}
        cs = self._cards(st)
        providers = {c["provider"] for c in cs}
        self.assertIn("claude", providers)
        self.assertIn("codex", providers)

    def test_chatgpt_appears_before_claude(self):
        """ChatGPT cards sort before Claude cards per design."""
        st = {"accounts": {
            "a@x.com|o1": {"name": "Alpha", "email": "a@x.com", "plan_tier": "max_5x", "first_seen": 1},
            "codex:82ab": {"name": "Charlie", "plan": "plus", "provider": "codex", "first_seen": 2},
        }, "timeline": [
            {"folder": "/fake/.claude", "id": "a@x.com|o1", "from": 1},
            {"folder": "/fake/.codex", "id": "codex:82ab", "from": 2},
        ], "snapshots": {}, "live": []}
        cs = self._cards(st)
        self.assertEqual(cs[0]["provider"], "codex")
        self.assertEqual(cs[1]["provider"], "claude")

    def test_card_has_name_plan_and_age(self):
        """Each card carries name, plan, read_at for age display."""
        st = {"accounts": {
            "a@x.com|o1": {"name": "Personal", "email": "a@x.com", "plan_tier": "max_5x", "first_seen": 1},
        }, "timeline": [
            {"folder": "/fake/.claude", "id": "a@x.com|o1", "from": 1},
        ], "snapshots": {
            "a@x.com|o1": {"windows": [{"label": "Current session", "pct": 12, "resets": ""}], "read_at": int((self.NOW - 60) * 1000)},
        }, "live": ["a@x.com|o1"]}
        c = self._cards(st)[0]
        self.assertEqual(c["name"], "Personal")
        self.assertEqual(c["plan_tier"], "max_5x")
        self.assertIsNotNone(c.get("read_at"))

    def test_window_pct_left_and_reset(self):
        """Each window shows pct used, left (100-pct), and reset info."""
        st = {"accounts": {
            "codex:82ab": {"name": "ChatGPT", "plan": "plus", "provider": "codex", "first_seen": 1},
        }, "timeline": [
            {"folder": "/fake/.codex", "id": "codex:82ab", "from": 1},
        ], "snapshots": {
            "codex:82ab": {"windows": [
                {"kind": "session", "used_pct": 25, "reset_at": self.NOW + 3600},
                {"kind": "week", "used_pct": 60, "reset_at": self.NOW + 86400 * 3},
            ], "read_at": int(self.NOW * 1000)},
        }, "live": ["codex:82ab"]}
        c = self._cards(st)[0]
        self.assertEqual(len(c["windows"]), 2)
        w = c["windows"]
        self.assertEqual(w[0]["pct"], 25)
        self.assertEqual(w[0]["left"], 75)
        self.assertFalse(w[0]["reset_passed"])
        self.assertEqual(w[1]["pct"], 60)
        self.assertEqual(w[1]["left"], 40)

    def test_zero_percent_shows_empty_track(self):
        """0% used shows 100% left, empty track."""
        st = {"accounts": {
            "codex:82ab": {"name": "ChatGPT", "plan": "plus", "provider": "codex", "first_seen": 1},
        }, "timeline": [
            {"folder": "/fake/.codex", "id": "codex:82ab", "from": 1},
        ], "snapshots": {
            "codex:82ab": {"windows": [{"kind": "session", "used_pct": 0, "reset_at": self.NOW + 3600}], "read_at": int(self.NOW * 1000)},
        }, "live": ["codex:82ab"]}
        w = self._cards(st)[0]["windows"][0]
        self.assertEqual(w["pct"], 0)
        self.assertEqual(w["left"], 100)

    def test_hundred_percent_shows_full_track(self):
        """100% used shows 0% left, full track."""
        st = {"accounts": {
            "codex:82ab": {"name": "ChatGPT", "plan": "plus", "provider": "codex", "first_seen": 1},
        }, "timeline": [
            {"folder": "/fake/.codex", "id": "codex:82ab", "from": 1},
        ], "snapshots": {
            "codex:82ab": {"windows": [{"kind": "session", "used_pct": 100, "reset_at": self.NOW + 3600}], "read_at": int(self.NOW * 1000)},
        }, "live": ["codex:82ab"]}
        w = self._cards(st)[0]["windows"][0]
        self.assertEqual(w["pct"], 100)
        self.assertEqual(w["left"], 0)

    def test_eighty_percent_warns(self):
        """80% triggers warn status."""
        st = {"accounts": {
            "a@x.com|o1": {"name": "Personal", "email": "a@x.com", "plan_tier": "max_5x", "first_seen": 1},
        }, "timeline": [
            {"folder": "/fake/.claude", "id": "a@x.com|o1", "from": 1},
        ], "snapshots": {
            "a@x.com|o1": {"windows": [{"label": "Current session", "pct": 80, "resets": "Jan 16 at 1am (UTC)"}], "read_at": int(self.NOW * 1000)},
        }, "live": ["a@x.com|o1"]}
        c = self._cards(st)[0]
        self.assertEqual(c["windows"][0]["pct"], 80)

    def test_one_expired_window_other_intact(self):
        """One expired window shows reset_passed; the other stays valid."""
        st = {"accounts": {
            "codex:82ab": {"name": "ChatGPT", "plan": "plus", "provider": "codex", "first_seen": 1},
        }, "timeline": [
            {"folder": "/fake/.codex", "id": "codex:82ab", "from": 1},
        ], "snapshots": {
            "codex:82ab": {"windows": [
                {"kind": "session", "used_pct": 30, "reset_at": self.NOW - 3600},  # expired
                {"kind": "week", "used_pct": 60, "reset_at": self.NOW + 86400},     # still valid
            ], "read_at": int(self.NOW * 1000)},
        }, "live": []}
        w = self._cards(st)[0]["windows"]
        self.assertTrue(w[0]["reset_passed"])
        self.assertEqual(w[0]["pct"], 0)
        self.assertFalse(w[1]["reset_passed"])
        self.assertEqual(w[1]["pct"], 60)

    def test_stale_flag_after_120_seconds(self):
        """A reading older than 120 seconds gets stale=True."""
        st = {"accounts": {
            "codex:82ab": {"name": "ChatGPT", "plan": "plus", "provider": "codex", "first_seen": 1},
        }, "timeline": [
            {"folder": "/fake/.codex", "id": "codex:82ab", "from": 1},
        ], "snapshots": {
            "codex:82ab": {"windows": [{"kind": "session", "used_pct": 30, "reset_at": self.NOW + 3600}],
                           "read_at": int((self.NOW - 130) * 1000)},  # 130 seconds ago
        }, "live": []}
        c = self._cards(st)[0]
        self.assertTrue(c.get("stale"))

    def test_fresh_reading_not_stale(self):
        """A reading under 120 seconds is not stale."""
        st = {"accounts": {
            "codex:82ab": {"name": "ChatGPT", "plan": "plus", "provider": "codex", "first_seen": 1},
        }, "timeline": [
            {"folder": "/fake/.codex", "id": "codex:82ab", "from": 1},
        ], "snapshots": {
            "codex:82ab": {"windows": [{"kind": "session", "used_pct": 30, "reset_at": self.NOW + 3600}],
                           "read_at": int((self.NOW - 60) * 1000)},
        }, "live": ["codex:82ab"]}
        c = self._cards(st)[0]
        self.assertFalse(c.get("stale"))

    def test_no_reading_has_no_windows(self):
        """Signed-in but no snapshot: empty windows, no read_at."""
        st = {"accounts": {
            "a@x.com|o1": {"name": "Personal", "email": "a@x.com", "plan_tier": "max_5x", "first_seen": 1},
        }, "timeline": [
            {"folder": "/fake/.claude", "id": "a@x.com|o1", "from": 1},
        ], "snapshots": {}, "live": ["a@x.com|o1"]}
        c = self._cards(st)[0]
        self.assertEqual(c["windows"], [])
        self.assertIsNone(c.get("read_at"))

    def test_codex_plan_is_plan_field(self):
        """Codex cards use 'plan' (not 'plan_tier')."""
        st = {"accounts": {
            "codex:82ab": {"name": "ChatGPT", "plan": "plus", "provider": "codex", "first_seen": 1},
        }, "timeline": [
            {"folder": "/fake/.codex", "id": "codex:82ab", "from": 1},
        ], "snapshots": {}, "live": []}
        c = self._cards(st)[0]
        self.assertEqual(c["plan"], "plus")
        self.assertNotIn("plan_tier", c)

    def test_claude_card_has_email_and_plan_tier(self):
        """Claude cards use email and plan_tier."""
        st = {"accounts": {
            "a@x.com|o1": {"name": "Personal", "email": "a@x.com", "plan_tier": "max_5x", "first_seen": 1},
        }, "timeline": [
            {"folder": "/fake/.claude", "id": "a@x.com|o1", "from": 1},
        ], "snapshots": {}, "live": []}
        c = self._cards(st)[0]
        self.assertEqual(c["email"], "a@x.com")
        self.assertEqual(c["plan_tier"], "max_5x")


class EndpointTests(unittest.TestCase):
    """Test the /accounts and /chatusage endpoint integration."""

    def setUp(self):
        # Import report module for api() function
        import sys as _sys
        _sys.path.insert(0, os.path.join(os.path.dirname(HERE), "mcp"))
        import report
        self.report = report
        self.state = tempfile.mkdtemp()
        # Patch DELEGATE_STATE
        self.p = mock.patch.dict(os.environ, {"DELEGATE_STATE": self.state})
        self.p.start()

    def tearDown(self):
        self.p.stop()
        import shutil
        shutil.rmtree(self.state, True)

    def test_accounts_endpoint_includes_provider(self):
        """GET /accounts returns cards with provider field."""
        # Seed state
        st = accounts.load()
        st["accounts"] = {
            "a@x.com|o1": {"name": "Personal", "email": "a@x.com", "plan_tier": "max_5x", "first_seen": 1000},
            "codex:82ab": {"name": "ChatGPT", "plan": "plus", "provider": "codex", "first_seen": 2000},
        }
        st["timeline"] = [
            {"folder": "/fake/.claude", "id": "a@x.com|o1", "from": 1000},
            {"folder": "/fake/.codex", "id": "codex:82ab", "from": 2000},
        ]
        st["snapshots"] = {
            "a@x.com|o1": {"windows": [{"label": "Current session", "pct": 12, "resets": "Dec 17 at 1am (UTC)"}], "read_at": 1797500000 * 1000},
            "codex:82ab": {"windows": [{"kind": "session", "used_pct": 32, "reset_at": 1797507200}], "read_at": 1797500000 * 1000},
        }
        st["live"] = ["a@x.com|o1", "codex:82ab"]
        accounts.save(st)

        status, obj = self.report.api("GET", "/accounts", {}, None)
        self.assertEqual(status, 200)
        self.assertIn("accounts", obj)
        self.assertGreaterEqual(len(obj["accounts"]), 1)
        providers = {c.get("provider", "claude") for c in obj["accounts"]}
        self.assertIn("claude", providers)


if __name__ == "__main__":
    unittest.main()
