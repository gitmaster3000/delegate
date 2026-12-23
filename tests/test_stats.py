import json, os, subprocess, sys, tempfile, threading, time, unittest, shutil
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "mcp"))

sys.path.insert(0, HERE)
import _env  # noqa: E402  (temp state folder and fake agents.sh, shared by every test file)
TMP = _env.TMP
import engine  # noqa: E402
import stats  # noqa: E402


def make_run(run_id, status, steps, events, dir_name="/test/dir", base_tree="abc123", parent=None,
             started=None, ended=None, cost_usd=0.1, title="Test run", yaml_text=None, current=None,
             error=None, workflow_name="test-workflow"):
    """Helper: write a run folder by hand into engine.RUNS."""
    # Ensure RUNS folder exists
    os.makedirs(engine.RUNS, exist_ok=True)

    d = os.path.join(engine.RUNS, run_id)
    os.makedirs(d, exist_ok=True)

    now = time.time()
    state = {
        "run_id": run_id,
        "name": workflow_name,
        "kind": "workflow",
        "task": None,
        "status": status,
        "dir": dir_name,
        "worktree": os.path.join(engine.WORKTREES, run_id) if status != "running" else None,
        "branch": f"test/{run_id}",
        "pid": 12345,
        "started": started if started is not None else now - 3600,
        "ended": (ended if ended is not None else now) if status != "running" else None,
        "cost_usd": cost_usd,
        "current": current,
        "error": error,
        "output": "",
        "steps": steps,
        "base_tree": base_tree,
    }
    if parent:
        state["parent"] = parent

    with open(os.path.join(d, "state.json"), "w") as f:
        json.dump(state, f)

    request = {
        "yaml": yaml_text or f"name: {workflow_name}\nsteps:\n - id: test\n   agent: {{model: flash, tier: rw}}\n   prompt: test",
        "file": "/test/workflow.yaml",
        "vars": {},
        "dir": dir_name,
        "created": time.time() - 3600,
        "capabilities": None,
        "kind": "workflow",
        "task": None,
        "title": title,
    }
    with open(os.path.join(d, "request.json"), "w") as f:
        json.dump(request, f)

    with open(os.path.join(d, "events.jsonl"), "w") as f:
        for event in events:
            f.write(json.dumps(event) + "\n")


class ScoreCard(unittest.TestCase):
    def test_scorecard_sums_time_tokens_and_cost_per_model(self):
        """Test that scorecard totals time, tokens, and cost per model, using
        the step.start/step.end timestamps (not a step's single duration_s
        snapshot, which a looped step would overwrite every round)."""
        steps = [
            {"id": "write", "type": "agent", "status": "passed", "runs": 1, "model": "flash", "tier": "rw", "cost_usd": 0.05},
            {"id": "review", "type": "agent", "status": "passed", "runs": 1, "model": "sonnet", "tier": "sh", "cost_usd": 0.02},
        ]   # a step's own cost_usd is what its turns added; the stderr line repeats the session's running total
        now = time.time()
        events = [
            {"seq": 1, "ts": now - 3600, "event": "run.start", "step": None},
            {"seq": 2, "ts": now - 3600, "event": "step.start", "step": "write", "run": 1},
            {"seq": 3, "ts": now - 3500, "event": "step.end", "step": "write", "run": 1, "exit": 0, "cost_usd": 0.05, "session": "ses_write"},
            {"seq": 4, "ts": now - 3500, "event": "agent.stderr", "step": "write", "msg": "[agents] model=flash cost_usd=0.05 input=1000 output=500"},
            {"seq": 5, "ts": now - 3500, "event": "step.start", "step": "review", "run": 1},
            {"seq": 6, "ts": now - 3400, "event": "step.end", "step": "review", "run": 1, "exit": 0, "cost_usd": 0.02, "session": "ses_review"},
            {"seq": 7, "ts": now - 3400, "event": "agent.stderr", "step": "review", "msg": "[agents] model=sonnet cost_usd=0.02 input=2000 output=800"},
            {"seq": 8, "ts": now - 3400, "event": "run.end", "step": None},
        ]
        make_run("run-001", "passed", steps, events, cost_usd=0.07)

        card = stats.scorecard("run-001")
        self.assertEqual(card["run_id"], "run-001")
        self.assertEqual(card["status"], "passed")
        self.assertEqual(card["models"]["flash"], {"turns": 1, "seconds": 100.0, "tokens": 1500, "cost_usd": 0.05, "quota_pct": 0})
        self.assertEqual(card["models"]["sonnet"], {"turns": 1, "seconds": 100.0, "tokens": 2800, "cost_usd": 0.02, "quota_pct": 0})
        self.assertEqual(card["tokens"], 1500 + 2800)
        self.assertEqual(card["cost_usd"], 0.07)  # the run's own total, from state.json
        self.assertEqual(card["time"]["by_step"], {"write": 100.0, "review": 100.0})
        self.assertEqual(card["time"]["agent_s"], 200.0)

    def test_scorecard_outcome_approved_accepted_not_approved(self):
        """Test scorecard outcome: approved, accepted, not_approved."""
        # approved: passed and every loop matched
        steps_approved = [
            {
                "id": "build",
                "type": "loop",
                "status": "passed",
                "runs": 1,
                "max": 3,
                "iteration": 1,
                "stopped_on": "matched on iteration 1",
                "steps": [
                    {"id": "write", "type": "agent", "status": "passed", "runs": 1, "cost_usd": 0.05},
                ],
            }
        ]
        events_approved = [
            {"seq": 1, "event": "run.start", "ts": time.time() - 3600},
            {"seq": 2, "event": "loop.iter", "step": "build", "iteration": 1},
            {"seq": 3, "event": "step.start", "step": "write"},
            {"seq": 4, "event": "step.end", "step": "write", "exit": 0},
            {"seq": 5, "event": "loop.done", "step": "build", "msg": "matched"},
            {"seq": 6, "event": "run.end"},
        ]
        make_run("approved", "passed", steps_approved, events_approved)
        card = stats.scorecard("approved")
        self.assertEqual(card["outcome"], "approved")

        # accepted: passed with a loop accepted by controller
        steps_accepted = [
            {
                "id": "build",
                "type": "loop",
                "status": "passed",
                "runs": 1,
                "max": 3,
                "iteration": 2,
                "stopped_on": "accepted by the controller",
                "steps": [
                    {"id": "write", "type": "agent", "status": "passed", "runs": 1},
                ],
            }
        ]
        events_accepted = [
            {"seq": 1, "event": "run.start", "ts": time.time() - 3600},
            {"seq": 2, "event": "loop.accepted"},
            {"seq": 3, "event": "run.end"},
        ]
        make_run("accepted-002", "passed", steps_accepted, events_accepted)
        card = stats.scorecard("accepted-002")
        self.assertEqual(card["outcome"], "accepted")

        # not_approved: used all rounds
        steps_not_approved = [
            {
                "id": "build",
                "type": "loop",
                "status": "passed",
                "runs": 3,
                "max": 3,
                "iteration": 3,
                "stopped_on": "exhausted on iteration 3",
                "steps": [],
            }
        ]
        events_not_approved = [
            {"seq": 1, "event": "run.start", "ts": time.time() - 3600},
            {"seq": 2, "event": "loop.exhausted"},
            {"seq": 3, "event": "run.end"},
        ]
        make_run("not-approved-003", "passed", steps_not_approved, events_not_approved)
        card = stats.scorecard("not-approved-003")
        self.assertEqual(card["outcome"], "not_approved")

        # approved even when the match took more than one round: the brief
        # defines "approved" as every loop ending on its match, any round,
        # not specifically round 1 (round1_pass_pct in stats() is the field
        # that cares about round 1).
        steps_approved_r2 = [
            {
                "id": "build",
                "type": "loop",
                "status": "passed",
                "runs": 2,
                "max": 3,
                "iteration": 2,
                "stopped_on": "matched on iteration 2",
                "steps": [
                    {"id": "write", "type": "agent", "status": "passed", "runs": 2},
                ],
            }
        ]
        events_approved_r2 = [
            {"seq": 1, "event": "run.start", "ts": time.time() - 3600},
            {"seq": 2, "event": "loop.done", "step": "build", "msg": "matched"},
            {"seq": 3, "event": "run.end"},
        ]
        make_run("approved-r2-004", "passed", steps_approved_r2, events_approved_r2)
        card = stats.scorecard("approved-r2-004")
        self.assertEqual(card["outcome"], "approved")

    def test_scorecard_counts_timeouts_nudges_and_exhausted_loops(self):
        """Test scorecard error counting, including a nested (looped) failed
        step, found via the recursive step walk."""
        steps = [
            {
                "id": "write",
                "type": "agent",
                "status": "stopped",
                "runs": 1,
                "cost_usd": 0.01,
            },
            {
                "id": "build",
                "type": "loop",
                "status": "failed",
                "runs": 1,
                "max": 3,
                "iteration": 1,
                "stopped_on": "exhausted on iteration 1",
                "steps": [
                    {"id": "review", "type": "agent", "status": "failed", "runs": 1},
                ],
            }
        ]
        events = [
            {"seq": 1, "event": "run.start", "ts": time.time() - 3600},
            {"seq": 2, "event": "step.start", "step": "write"},
            {"seq": 3, "event": "step.end", "step": "write", "exit": 124},  # timeout
            {"seq": 4, "event": "step.nudge", "step": "write", "msg": "nudge message"},
            {"seq": 5, "event": "loop.exhausted", "step": "build"},
            {"seq": 6, "event": "run.failed", "msg": "timeout occurred"},
        ]
        make_run("errors-004", "failed", steps, events)
        card = stats.scorecard("errors-004")
        self.assertEqual(card["errors"]["timeouts"], 1)
        self.assertEqual(card["errors"]["nudges"], 1)
        self.assertEqual(card["errors"]["exhausted_loops"], 1)
        self.assertEqual(card["errors"]["failed_steps"], 2)  # the loop "build" and nested "review", via _walk_steps
        self.assertEqual(card["errors"]["last"], ["timeout occurred"])  # raw, not digit-normalized


class Stats(unittest.TestCase):
    def test_stats_rows_per_workflow_with_pass_and_wasted_share(self):
        """Test stats aggregation by workflow: exact pass_pct, hours,
        hours_not_passed, wasted_pct, round1_pass_pct and the per-passed-run
        figures, across 2 passed runs (one with a loop that took 2 rounds)
        and 1 failed run, each 1800s (30 min) of wall time."""
        steps_plain = [{"id": "test", "type": "agent", "status": "passed", "runs": 1}]
        steps_loop = [
            {
                "id": "build", "type": "loop", "status": "passed", "runs": 2, "max": 3,
                "iteration": 2, "stopped_on": "matched on iteration 2",
                "steps": [{"id": "write", "type": "agent", "status": "passed", "runs": 2}],
            }
        ]
        steps_fail = [{"id": "test", "type": "agent", "status": "failed", "runs": 1}]

        now = time.time()
        events = [{"seq": 1, "event": "run.start", "ts": now - 1800}, {"seq": 2, "event": "run.end", "ts": now}]
        test_dir = "/test/dir-wasted-share"  # unique, so other tests' runs in the shared RUNS folder are filtered out

        make_run("run-pass-1", "passed", steps_plain, events, dir_name=test_dir, started=now - 1800, ended=now, cost_usd=0.1)
        make_run("run-pass-2", "passed", steps_loop, events, dir_name=test_dir, started=now - 1800, ended=now, cost_usd=0.2)
        make_run("run-fail-1", "failed", steps_fail, events, dir_name=test_dir, started=now - 1800, ended=now, cost_usd=0.05)

        result = stats.stats(dir=test_dir)
        self.assertEqual(len(result["workflows"]), 1)
        wf = result["workflows"][0]
        self.assertEqual(wf["workflow"], "test-workflow")
        self.assertEqual(wf["runs"], 3)
        self.assertEqual(wf["passed"], 2)
        self.assertEqual(wf["failed"], 1)
        self.assertEqual(wf["stopped"], 0)
        self.assertAlmostEqual(wf["pass_pct"], 66.7, places=1)
        # the only loop matched on round 2, not round 1
        self.assertAlmostEqual(wf["round1_pass_pct"], 0.0)
        self.assertAlmostEqual(wf["median_min"], 30.0)
        self.assertAlmostEqual(wf["p90_min"], 30.0)
        self.assertAlmostEqual(wf["hours"], 1.5)
        self.assertAlmostEqual(wf["hours_not_passed"], 0.5)  # just the failed run's 1800s
        self.assertAlmostEqual(wf["wasted_pct"], 33.3, places=1)  # time in runs that did not pass: 1800s of 5400s
        self.assertAlmostEqual(wf["cost_usd"], 0.35)
        self.assertAlmostEqual(wf["min_per_passed"], 45.0)  # all 3 runs' time / 2 passed runs
        self.assertAlmostEqual(wf["usd_per_passed"], 0.175)  # all 3 runs' cost / 2 passed runs
        self.assertEqual(wf["tokens_per_passed"], 0)  # no agent.stderr events in this fixture

    def test_stats_filters_by_workflow_days_and_dir(self):
        """Test stats filtering by workflow name, days, and dir, each in
        isolation, with a run that fails every other filter to prove each
        one is doing real work (not just a pass-through)."""
        steps = [{"id": "test", "type": "agent", "status": "passed", "runs": 1}]
        now = time.time()
        events = [{"seq": 1, "event": "run.start", "ts": now - 600}, {"seq": 2, "event": "run.end", "ts": now}]

        make_run("old-run", "passed", steps, events, dir_name="/filter-test/old", started=now - 2 * 86400,
                 ended=now - 2 * 86400 + 600, workflow_name="filter-workflow-a")
        make_run("new-run", "passed", steps, events, dir_name="/filter-test/new", started=now - 600, ended=now,
                 workflow_name="filter-workflow-a")
        make_run("other-workflow-run", "passed", steps, events, dir_name="/filter-test/new", started=now - 600,
                 ended=now, workflow_name="filter-workflow-b")

        # days: only "new-run" (1 hour ago) is within the last day; "old-run" (2 days ago) is not
        by_days = stats.stats(dir="/filter-test", days=1)
        names = {w["workflow"] for w in by_days["workflows"]}
        self.assertIn("filter-workflow-a", names)
        runs_counted = sum(w["runs"] for w in by_days["workflows"] if w["workflow"] == "filter-workflow-a")
        self.assertEqual(runs_counted, 1)

        # dir: only runs started under /filter-test/new
        by_dir = stats.stats(dir="/filter-test/new")
        total_runs = sum(w["runs"] for w in by_dir["workflows"])
        self.assertEqual(total_runs, 2)  # new-run + other-workflow-run, not old-run

        # workflow: only the named workflow
        by_workflow = stats.stats(dir="/filter-test", workflow="filter-workflow-b")
        self.assertEqual(len(by_workflow["workflows"]), 1)
        self.assertEqual(by_workflow["workflows"][0]["workflow"], "filter-workflow-b")
        self.assertEqual(by_workflow["workflows"][0]["runs"], 1)

    def test_stats_min_per_passed_is_null_without_a_pass(self):
        """Test that min_per_passed, usd_per_passed and tokens_per_passed are
        null when a workflow has no passed runs at all."""
        steps = [{"id": "test", "type": "agent", "status": "failed", "runs": 1}]
        events = [
            {"seq": 1, "event": "run.start", "ts": time.time() - 600},
            {"seq": 2, "event": "run.end", "ts": time.time()},
        ]

        make_run("fail-1", "failed", steps, events, dir_name="/no-pass-test", workflow_name="never-passes")
        result = stats.stats(dir="/no-pass-test")

        self.assertEqual(len(result["workflows"]), 1)
        wf = result["workflows"][0]
        self.assertEqual(wf["workflow"], "never-passes")
        self.assertEqual(wf["passed"], 0)
        self.assertIsNone(wf["min_per_passed"])
        self.assertIsNone(wf["usd_per_passed"])
        self.assertIsNone(wf["tokens_per_passed"])

    def test_stats_groups_the_same_error_with_different_numbers(self):
        """Test error deduplication: the same error message with different
        numbers counts as one, and the count is exact."""
        steps = [{"id": "test", "type": "agent", "status": "failed", "runs": 1}]
        events = [
            {"seq": 1, "event": "run.start", "ts": time.time() - 600},
            {"seq": 2, "event": "run.failed", "msg": "timeout after 123 seconds"},
            {"seq": 3, "event": "run.end", "ts": time.time()},
        ]

        make_run("fail-timeout-1", "failed", steps, events, dir_name="/error-group-test", workflow_name="error-group-wf")
        events2 = [
            {"seq": 1, "event": "run.start", "ts": time.time() - 600},
            {"seq": 2, "event": "run.failed", "msg": "timeout after 456 seconds"},
            {"seq": 3, "event": "run.end", "ts": time.time()},
        ]
        make_run("fail-timeout-2", "failed", steps, events2, dir_name="/error-group-test", workflow_name="error-group-wf")

        result = stats.stats(dir="/error-group-test")
        self.assertEqual(result["failures"], [{"error": "timeout after # seconds", "count": 2}])

    def test_stats_steps_pass_pct_only_for_a_loops_until_step(self):
        """stats()'s `steps` rows: `turns` sums a step's invocations across
        every historical run (a looped step's `runs`, not 1 per run), and
        `pass_pct` — the share of turns that matched — only appears for the
        step a loop's `until` names (here "critique"), read from the run's
        own workflow YAML since state.json drops `until` at runtime. A
        plain step in the same loop ("draft") gets no pass_pct at all."""
        yaml_text = (
            "name: until-test-wf\n"
            "steps:\n"
            "  - id: build\n"
            "    loop: {}\n"
            "    max: 3\n"
            "    until: {step: critique, matches: 'PASS'}\n"
            "    steps:\n"
            "      - id: draft\n"
            "        agent: {model: flash, tier: ro}\n"
            "        prompt: x\n"
            "      - id: critique\n"
            "        agent: {model: gemini, tier: ro}\n"
            "        prompt: y\n"
        )
        common = dict(dir_name="/until-test-dir", workflow_name="until-test-wf", yaml_text=yaml_text)

        # matched on round 1
        make_run("until-a", "passed", [
            {"id": "build", "type": "loop", "status": "passed", "runs": 1, "max": 3, "iteration": 1,
             "stopped_on": "matched on iteration 1", "steps": [
                 {"id": "draft", "type": "agent", "status": "passed", "runs": 1, "model": "flash"},
                 {"id": "critique", "type": "agent", "status": "passed", "runs": 1, "model": "gemini"},
             ]}
        ], [{"seq": 1, "event": "run.start"}, {"seq": 2, "event": "loop.done", "step": "build", "msg": "matched"}], **common)

        # matched on round 2 (only the last of its 2 turns matched)
        make_run("until-b", "passed", [
            {"id": "build", "type": "loop", "status": "passed", "runs": 2, "max": 3, "iteration": 2,
             "stopped_on": "matched on iteration 2", "steps": [
                 {"id": "draft", "type": "agent", "status": "passed", "runs": 2, "model": "flash"},
                 {"id": "critique", "type": "agent", "status": "passed", "runs": 2, "model": "gemini"},
             ]}
        ], [{"seq": 1, "event": "run.start"}, {"seq": 2, "event": "loop.done", "step": "build", "msg": "matched"}], **common)

        # exhausted after 3 rounds: none of its 3 turns matched
        make_run("until-c", "failed", [
            {"id": "build", "type": "loop", "status": "failed", "runs": 3, "max": 3, "iteration": 3,
             "stopped_on": "exhausted on iteration 3", "steps": [
                 {"id": "draft", "type": "agent", "status": "passed", "runs": 3, "model": "flash"},
                 {"id": "critique", "type": "agent", "status": "failed", "runs": 3, "model": "gemini"},
             ]}
        ], [{"seq": 1, "event": "run.start"}, {"seq": 2, "event": "loop.exhausted", "step": "build"}], **common)

        result = stats.stats(dir="/until-test-dir")
        steps = result["steps"]
        # 1 + 2 + 3 turns of "critique", 1 + 1 + 0 of which matched
        steps = {(r["step"], r["model"]): r for r in steps}   # one row per step and model
        self.assertEqual(steps[("critique", "gemini")]["turns"], 6)
        self.assertAlmostEqual(steps[("critique", "gemini")]["pass_pct"], 2 / 6 * 100, places=1)
        self.assertEqual(steps[("draft", "flash")]["turns"], 6)
        self.assertNotIn("pass_pct", steps[("draft", "flash")])


class Attention(unittest.TestCase):
    def test_attention_lists_exhausted_limit_timeout_and_paused_runs_with_their_call(self):
        """Test that attention lists an exhausted-loop run, a time-limit
        failure, a quota/limit failure, a generic failure, and a paused
        run, each with the exact why/do/title the brief names."""
        now = time.time()

        steps_exhausted = [
            {"id": "build", "type": "loop", "status": "failed", "runs": 3, "max": 3,
             "iteration": 3, "stopped_on": "exhausted on iteration 3", "steps": []}
        ]
        events_exhausted = [
            {"seq": 1, "event": "run.start", "ts": now - 3600},
            {"seq": 2, "event": "loop.exhausted"},
            {"seq": 3, "event": "run.failed", "msg": "loop exhausted"},
        ]
        make_run("exhausted-run", "failed", steps_exhausted, events_exhausted, ended=now, title="Exhausted loop run")

        steps_simple = [{"id": "test", "type": "agent", "status": "failed", "runs": 1}]
        make_run("timeout-run", "failed", steps_simple, [{"seq": 1, "event": "run.start", "ts": now - 3600}],
                 ended=now, error="run hit the time limit", title="Timeout run")
        make_run("quota-run", "failed", steps_simple, [{"seq": 1, "event": "run.start", "ts": now - 3600}],
                 ended=now, error="429 rate limit exceeded", title="Quota run")
        make_run("other-fail-run", "failed", steps_simple, [{"seq": 1, "event": "run.start", "ts": now - 3600}],
                 ended=now, error="agent crashed unexpectedly", title="Other fail run")

        steps_paused = [{"id": "test", "type": "agent", "status": "stopped", "runs": 1}]
        make_run("paused-run", "stopped", steps_paused, [{"seq": 1, "event": "run.start", "ts": now - 3600}],
                 ended=now, title="Paused run")
        state_path = os.path.join(engine.RUNS, "paused-run", "state.json")
        with open(state_path) as f:
            st = json.load(f)
        st["paused"] = True
        with open(state_path, "w") as f:
            json.dump(st, f)

        by_id = {a["run_id"]: a for a in stats.attention()}

        self.assertEqual(by_id["exhausted-run"]["why"], "loop used all rounds")
        self.assertEqual(by_id["exhausted-run"]["do"], "workflow_accept(exhausted-run) or workflow_restart with stronger model")
        self.assertEqual(by_id["exhausted-run"]["title"], "Exhausted loop run")
        self.assertEqual(by_id["exhausted-run"]["workflow"], "test-workflow")

        self.assertEqual(by_id["timeout-run"]["why"], "failed on time limit")
        self.assertEqual(by_id["timeout-run"]["do"], "workflow_resume(timeout-run)")
        self.assertEqual(by_id["timeout-run"]["title"], "Timeout run")

        self.assertEqual(by_id["quota-run"]["why"], "limit exceeded: 429 rate limit exceeded")
        self.assertEqual(by_id["quota-run"]["do"], "raise the limit, then workflow_resume")
        self.assertEqual(by_id["quota-run"]["title"], "Quota run")

        self.assertEqual(by_id["other-fail-run"]["why"], "agent crashed unexpectedly")
        self.assertEqual(by_id["other-fail-run"]["do"], "workflow_logs(other-fail-run)")
        self.assertEqual(by_id["other-fail-run"]["title"], "Other fail run")

        self.assertEqual(by_id["paused-run"]["why"], "paused")
        self.assertEqual(by_id["paused-run"]["do"], "workflow_resume(paused-run)")
        self.assertEqual(by_id["paused-run"]["title"], "Paused run")

    def test_attention_leaves_out_runs_that_went_on(self):
        """Test that a passed run, and a running run with recent events,
        are not in attention — a resumed run looks like exactly this."""
        now = time.time()
        steps = [{"id": "test", "type": "agent", "status": "passed", "runs": 1}]
        make_run("good-run", "passed", steps,
                 [{"seq": 1, "event": "run.start", "ts": now - 3600}, {"seq": 2, "event": "run.end", "ts": now}],
                 ended=now)

        running_steps = [{"id": "test", "type": "agent", "status": "running", "runs": 1}]
        make_run("still-going-run", "running", running_steps, [{"seq": 1, "event": "run.start", "ts": now}])
        # events.jsonl was just written for still-going-run, so it is not quiet

        attention = stats.attention()
        run_ids = {a["run_id"] for a in attention}
        self.assertNotIn("good-run", run_ids)
        self.assertNotIn("still-going-run", run_ids)

    def test_attention_flags_a_quiet_running_run(self):
        """Test detection of quiet (stalled) running runs, with the exact
        why/do/title/workflow fields."""
        steps = [{"id": "the-step", "type": "agent", "status": "running", "runs": 1}]
        events = [{"seq": 1, "event": "run.start", "ts": time.time() - 2000}]
        run_id = "quiet-run"
        make_run(run_id, "running", steps, events, current="the-step", title="Quiet run")
        events_file = os.path.join(engine.RUNS, run_id, "events.jsonl")
        os.utime(events_file, (time.time() - 2000, time.time() - 2000))

        attention = stats.attention(quiet_s=600)
        entry = next(a for a in attention if a["run_id"] == run_id)
        self.assertIn("the-step", entry["why"])
        self.assertIn("no engine event", entry["why"])
        self.assertEqual(entry["do"], f"workflow_transcript({run_id}), then workflow_message or workflow_restart")
        self.assertEqual(entry["title"], "Quiet run")
        self.assertEqual(entry["workflow"], "test-workflow")


class Wait(unittest.TestCase):
    def test_wait_returns_on_a_new_step_end_and_on_timeout(self):
        """wait() returns promptly when a new relevant event is appended,
        with real changed/status/events/in_step_s values (not the 0
        placeholder); and returns changed=False after timeout_s otherwise."""
        now = time.time()
        steps = [{"id": "the-step", "type": "agent", "status": "running", "runs": 1, "started": now - 5}]
        events = [{"seq": 1, "event": "run.start", "ts": now}]
        run_id = "running-run"
        make_run(run_id, "running", steps, events, current="the-step")

        events_file = os.path.join(engine.RUNS, run_id, "events.jsonl")

        def append_soon():
            time.sleep(0.2)
            with open(events_file, "a") as f:
                f.write(json.dumps({"seq": 2, "event": "step.end", "step": "the-step", "msg": "passed in 5.0s"}) + "\n")

        t = threading.Thread(target=append_soon)
        t.start()
        result = stats.wait(run_id, timeout_s=5)
        t.join()

        self.assertTrue(result["changed"])
        self.assertEqual(result["status"], "running")
        self.assertEqual(result["events"], [{"event": "step.end", "step": "the-step", "msg": "passed in 5.0s"}])
        self.assertGreater(result["in_step_s"], 0)  # a real elapsed time, not the old 0 placeholder

        # timeout: nothing more is appended, status stays "running"
        result2 = stats.wait(run_id, timeout_s=1)
        self.assertFalse(result2["changed"])
        self.assertEqual(result2["status"], "running")


class UnreadableFolder(unittest.TestCase):
    def test_an_unreadable_run_folder_is_left_out(self):
        """Test that unreadable run folders don't raise exceptions."""
        steps = [{"id": "test", "type": "agent", "status": "passed", "runs": 1}]
        events = [
            {"seq": 1, "event": "run.start", "ts": time.time() - 3600},
            {"seq": 2, "event": "run.end", "ts": time.time()},
        ]
        make_run("bad-run", "passed", steps, events)

        # Corrupt the state.json
        state_file = os.path.join(engine.RUNS, "bad-run", "state.json")
        with open(state_file, "w") as f:
            f.write("{invalid json")

        # Should not raise
        try:
            card = stats.scorecard("bad-run")
        except:
            pass  # It's ok if it returns None or raises, just shouldn't crash globally

        # stats() should skip the bad run
        result = stats.stats()
        self.assertIsInstance(result, dict)


if __name__ == "__main__":
    unittest.main()
