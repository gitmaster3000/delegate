import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _env  # noqa: E402,F401
sys.path.insert(0, os.path.join(HERE, "..", "skills", "delegating-to-cheap-models"))

import report  # noqa: E402


class BilledMoneyTest(unittest.TestCase):
    """The Costs page counts money. A run on the Claude login spends plan quota, so its list price is not money;
    the same Claude model through OpenRouter is billed and stays money."""

    def setUp(self):
        self.db = os.path.join(tempfile.mkdtemp(), "oc.db")
        con = sqlite3.connect(self.db)
        con.execute("create table project (id, worktree)")
        con.execute("create table session_v2 (id, title, model, agent, directory, cost, tokens_input, tokens_output, "
                    "tokens_cache_read, tokens_cache_write, time_created, time_updated, idle_outcome, project_id, parent_id)")
        now = int(time.time() * 1000)
        for sid, provider, model, cost in (("sub", "claude-code", "sonnet", 14.37),
                                           ("sub-sh", "claude-code-sh", "haiku", 0.20),
                                           ("api", "openrouter", "anthropic/claude-sonnet-5.5", 2.00),
                                           ("flash", "openrouter", "deepseek/deepseek-v4.1-flash", 0.50)):
            con.execute("insert into session_v2 values (?, '', ?, '', '/p', ?, 1, 1, 1, 1, ?, ?, 'succeeded', null, null)",
                        (sid, json.dumps({"providerID": provider, "id": model}), cost, now, now))
        con.commit(); con.close()

    def runs(self):
        with mock.patch.object(report, "DB", self.db):
            return {r["id"]: r for r in report.load(0)["runs"]}

    def test_a_computer_where_opencode_never_ran_has_no_costs_and_no_error(self):
        with mock.patch.object(report, "DB", self.db + ".missing"), mock.patch.object(report.native, "runs", lambda since: []):
            self.assertEqual(report.load(7)["runs"], [])

    def test_a_run_on_the_claude_login_bills_nothing(self):
        runs = self.runs()
        self.assertEqual(runs["sub"]["billed"], 0)
        self.assertEqual(runs["sub-sh"]["billed"], 0)

    def test_a_claude_model_through_openrouter_is_billed_in_full(self):
        self.assertEqual(self.runs()["api"]["billed"], 2.00)

    def test_other_openrouter_models_are_billed_in_full(self):
        self.assertEqual(self.runs()["flash"]["billed"], 0.50)

    def test_the_list_price_of_a_claude_login_run_is_kept_for_quota_estimates(self):
        self.assertEqual(self.runs()["sub"]["cost"], 14.37)

    def test_every_cost_row_says_which_engine_ran_it_in_plain_words(self):
        runs = self.runs()
        for sid in runs: self.assertEqual((runs[sid]["engine"], runs[sid]["engine_name"]), ("opencode", "OpenCode"), sid)   # opencode's own rows, Claude through its shim too

    def test_a_turn_through_the_engine_command_is_a_claude_code_row(self):
        import native
        with mock.patch.object(native, "runs", return_value=[{"id": "n", "title": "", "provider": "claude-code", "model": "opus", "agent": "", "project": "p", "cost": 1.0,
                                                           "billed": 0, "in": 1, "out": 1, "cacheRead": 0, "cacheWrite": 0, "created": 5, "updated": 5, "state": "succeeded", "engine": "claude-code"}]):
            runs = self.runs()
        self.assertEqual((runs["n"]["engine"], runs["n"]["engine_name"]), ("claude-code", "Claude Code"))


if __name__ == "__main__":
    unittest.main()
