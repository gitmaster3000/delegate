import os
import subprocess
import sys
import tempfile
import textwrap
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "bin"))
sys.path.insert(0, os.path.join(HERE, "..", "skills", "delegating-to-cheap-models"))   # budget.py

import _env  # noqa: E402,F401  (never touch the real state folder)
import budget_gate as bg  # noqa: E402


class EvaluateTests(unittest.TestCase):
    def test_under_warn_is_ok(self):
        rows, blocked = bg.evaluate({"day_usd": 5.0, "month_usd": 50.0}, {"day_usd": 1.0, "month_usd": 10.0})
        self.assertFalse(blocked)
        self.assertEqual([r["state"] for r in rows], ["ok", "ok"])

    def test_at_eighty_percent_warns(self):
        rows, blocked = bg.evaluate({"day_usd": 5.0, "month_usd": None}, {"day_usd": 4.0})
        self.assertFalse(blocked)
        self.assertEqual(rows[0]["state"], "warn")
        self.assertEqual(rows[1]["state"], "no limit")

    def test_exactly_at_cap_blocks(self):
        rows, blocked = bg.evaluate({"day_usd": 5.0, "month_usd": 50.0}, {"day_usd": 5.0, "month_usd": 1.0})
        self.assertTrue(blocked)
        self.assertEqual(rows[0]["state"], "blocked")

    def test_month_cap_blocks_even_when_day_fine(self):
        _, blocked = bg.evaluate({"day_usd": 5.0, "month_usd": 50.0}, {"day_usd": 0.0, "month_usd": 51.0})
        self.assertTrue(blocked)

    def test_no_limits_never_blocks(self):
        rows, blocked = bg.evaluate({"day_usd": None, "month_usd": None}, {"day_usd": 999, "month_usd": 999})
        self.assertFalse(blocked)
        self.assertTrue(all(r["state"] == "no limit" for r in rows))

    def test_missing_spend_counts_as_zero(self):
        rows, blocked = bg.evaluate({"day_usd": 5.0, "month_usd": 50.0}, {})
        self.assertFalse(blocked)
        self.assertEqual(rows[0]["spent"], 0.0)


class LineTests(unittest.TestCase):
    def test_line_names_verdict(self):
        rows, blocked = bg.evaluate({"day_usd": 5.0, "month_usd": 50.0}, {"day_usd": 5.5, "month_usd": 1.0})
        text = bg.line(rows, blocked)
        self.assertIn("today $5.50 / $5.00 (110%, blocked)", text)
        self.assertTrue(text.endswith("→ BLOCKED"))

    def test_line_ok(self):
        rows, blocked = bg.evaluate({"day_usd": 5.0, "month_usd": 50.0}, {"day_usd": 1.0, "month_usd": 2.0})
        self.assertTrue(bg.line(rows, blocked).endswith("→ OK"))


class CliTests(unittest.TestCase):
    """Runs the real entry point against a fake skill folder whose budget.py returns fixed numbers."""

    def run_with(self, limits, spend):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "budget.py"), "w") as f:
                f.write(textwrap.dedent(f"""
                    def limits():
                        return {{"openrouter": {limits!r}, "claude": {{}}}}
                    def usage(plan=True):
                        return {{"openrouter": {spend!r}, "claude": {{}}}}
                """))
            env = dict(os.environ, DELEGATE_SKILL_DIR=d)
            return subprocess.run([sys.executable, os.path.join(HERE, "..", "bin", "budget_gate.py")],
                                  capture_output=True, text=True, env=env)

    def test_ok_exit_zero(self):
        r = self.run_with({"day_usd": 5.0, "month_usd": 50.0}, {"day_usd": 1.0, "month_usd": 1.0})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("→ OK", r.stdout)

    def test_blocked_exit_two(self):
        r = self.run_with({"day_usd": 5.0, "month_usd": 50.0}, {"day_usd": 6.0, "month_usd": 1.0})
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("→ BLOCKED", r.stdout)


if __name__ == "__main__":
    unittest.main()


def test_budget_page_rows_from_daemon_windows():
    import budget
    row = budget._plan_row({"kind": "week_model", "label": "Fable", "used_pct": 80, "reset_at": 1797778800})
    assert row["label"] == "This week, Fable" and row["pct"] == 80 and row["resets"]
