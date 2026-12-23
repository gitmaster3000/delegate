import json
import os
import stat
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "skills", "delegating-to-cheap-models"))

import accounts  # noqa: E402
import budget  # noqa: E402


class PlanUsageTests(unittest.TestCase):
    def test_plan_usage_reads_snapshot(self):
        """plan_usage reads from accounts.json snapshots (populated by daemon)."""
        with tempfile.TemporaryDirectory() as state_dir:
            env = mock.patch.dict(os.environ, {"DELEGATE_STATE": state_dir})
            env.start()
            try:
                st = accounts.load()
                st["accounts"]["claude:abc123"] = {"name": "Personal", "email": "a@x.com", "plan_tier": "max_5x", "first_seen": 1000}
                st["timeline"] = [{"folder": os.path.expanduser("~/.claude"), "id": "claude:abc123", "from": 1000}]
                st["snapshots"]["claude:abc123"] = {
                    "windows": [
                        {"kind": "session", "used_pct": 12, "reset_at": 1_800_000_000.0 + 3600},
                        {"kind": "week", "used_pct": 34, "reset_at": 1_800_000_000.0 + 86400 * 3},
                    ],
                    "read_at": int(time.time() * 1000),
                }
                st["live"] = ["claude:abc123"]
                accounts.save(st)
                budget._plan.update(at=0, data=None)
                items = budget.plan_usage()
                self.assertIsNotNone(items)
                kinds = {(i["kind"], i["used_pct"]) for i in items}
                self.assertIn(("session", 12), kinds)
                self.assertIn(("week", 34), kinds)
            finally:
                env.stop()

    def test_plan_usage_returns_none_when_no_snapshot(self):
        """plan_usage returns None (not a fallback claude -p /usage call)."""
        with tempfile.TemporaryDirectory() as state_dir:
            env = mock.patch.dict(os.environ, {"DELEGATE_STATE": state_dir})
            env.start()
            try:
                budget._plan.update(at=0, data=None)
                items = budget.plan_usage()
                self.assertIsNone(items)
            finally:
                env.stop()

    def test_usage_includes_plan_pcts(self):
        """budget.usage() maps daemon-format plan windows to plan_session_pct/plan_week_pct."""
        with tempfile.TemporaryDirectory() as state_dir:
            env = mock.patch.dict(os.environ, {"DELEGATE_STATE": state_dir})
            env.start()
            try:
                st = accounts.load()
                st["accounts"]["claude:abc123"] = {"name": "Personal", "email": "a@x.com", "plan_tier": "max_5x", "first_seen": 1000}
                st["timeline"] = [{"folder": os.path.expanduser("~/.claude"), "id": "claude:abc123", "from": 1000}]
                st["snapshots"]["claude:abc123"] = {
                    "windows": [
                        {"kind": "session", "used_pct": 12, "reset_at": 1_800_000_000.0 + 3600},
                        {"kind": "week", "used_pct": 34, "reset_at": 1_800_000_000.0 + 86400 * 3},
                    ],
                    "read_at": int(time.time() * 1000),
                }
                st["live"] = ["claude:abc123"]
                accounts.save(st)
                budget._plan.update(at=0, data=None)
                # Check that daemon samples flow into budget.usage()
                u = budget.usage(plan=True)
                self.assertIn("claude", u)
                self.assertEqual(u["claude"]["plan_session_pct"], 12)
                self.assertEqual(u["claude"]["plan_week_pct"], 34)
                self.assertIsNotNone(u["plan"])
            finally:
                env.stop()


if __name__ == "__main__":
    unittest.main()