"""A turn that failed for a technical reason is tried again inside its step, a run whose process died is started again by
the dashboard's tick, and `stats.changes` says in one line each what happened to the runs."""
import json, os, sys, threading, time, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _env  # noqa: E402
import engine  # noqa: E402
import stats  # noqa: E402
from test_chain import run  # noqa: E402

ONE = "name: retry\nsteps:\n - id: talk\n   agent: {model: flash, tier: ro}\n   prompt: hi\n"
DECIDE = "name: retry\nsteps:\n - id: talk\n   decide: ok?\n   signals: [good, bad]\n"


def flaky(error, times):
    """`Run.sh` that fails `times` times with `error` on stderr, then answers."""
    left = [times]
    def sh(self, cmd, cwd, timeout):
        if left[0] and "run" in cmd[:2]:   # the config check before the first step also goes through `sh`
            left[0] -= 1
            return 1, "", error
        return 0, "good", ""
    return sh


class Retry(unittest.TestCase):
    def go(self, error, times, wf=ONE):
        with mock.patch.object(engine, "RETRY_WAITS", (0, 0, 0)), mock.patch.object(engine.Run, "sh", flaky(error, times)):
            r, events, _ = run(wf)
        return r.state["status"], [e for e in events if e["event"] == "step.retry"], r

    def test_a_technical_failure_is_tried_again(self):
        for error in ("Error: Model unavailable: claude-code/haiku", engine.CAPS_NOT_APPLIED, "json.decoder.JSONDecodeError: Unterminated string", "API Error: 529 overloaded_error", "connect ECONNREFUSED 127.0.0.1:4096"):
            status, retries, r = self.go(error, 2)
            self.assertEqual((status, len(retries)), ("passed", 2), error)
            self.assertEqual(r.index["talk"]["retries"], 2)

    def test_a_decision_too(self):
        self.assertEqual(self.go("Error: Model unavailable: x", 1, DECIDE)[0], "passed")

    def test_it_gives_up_after_the_last_wait(self):
        status, retries, r = self.go("Error: Model unavailable: x", 9)
        self.assertEqual((status, len(retries)), ("failed", 3)); self.assertIn("Model unavailable", r.state["error"])

    def test_other_failures_are_not_tried_again(self):
        for error in ("[budget] not started: today's spend is used up", "Error: Key limit exceeded (total limit)", "Error: User not found.", "Error: Step interrupted",
                      "Error: Model unavailable: x\n[timeout after 5s]\n[budget] not started: limit"):
            status, retries, _ = self.go(error, 1)
            self.assertEqual((status, len(retries)), ("failed", 0), error)

    def test_a_stop_ends_the_wait(self):
        with mock.patch.object(engine, "RETRY_WAITS", (60,)), mock.patch.object(engine.Run, "sh", flaky("Error: Model unavailable: x", 9)):
            r = self.fresh(); r.stopping = True
            t0 = time.time(); r.turn(["x", "run"], _env.TMP, 500, "talk")
        self.assertLess(time.time() - t0, 5)

    def fresh(self):
        r = engine.Run(engine.new_run(ONE, {}, _env.TMP)); r.index["talk"] = {"id": "talk"}
        return r

    def test_stop_step_during_the_wait_starts_no_new_try(self):
        with mock.patch.object(engine, "RETRY_WAITS", (30,)), mock.patch.object(engine.Run, "sh", flaky("Error: Model unavailable: x", 1)):
            r = self.fresh(); threading.Timer(.3, r.stop_step).start()
            t0 = time.time(); code, _, _ = r.turn(["x", "run"], _env.TMP, 500, "talk")
        self.assertLess(time.time() - t0, 5); self.assertEqual((code, r.skipping), (1, True))

    def test_all_tries_share_the_steps_time_limit(self):
        given = []
        def sh(self, cmd, cwd, timeout): given.append(timeout); time.sleep(.2); return 1, "", "Error: Model unavailable: x"
        with mock.patch.object(engine, "RETRY_WAITS", (0, 0, 60)), mock.patch.object(engine.Run, "sh", sh):
            r = self.fresh(); pf = os.path.join(r.dir, "steps", "p.md"); open(pf, "w").write("the brief")
            r.turn(["x", pf], _env.TMP, 50, "talk")
        self.assertEqual(len(given), 3); self.assertLess(given[2], given[0] - .3)   # and no fourth: its wait is longer than what is left

    def test_the_next_try_goes_on_and_no_cost_is_lost(self):
        prompts = []
        answers = [(1, "", "[agents] session=s cost_usd=0.5000\noverloaded"), (1, "", "[budget] not started: limit")]
        def sh(self, cmd, cwd, timeout): prompts.append(open(cmd[-1]).read()); return answers[len(prompts) - 1]
        with mock.patch.object(engine, "RETRY_WAITS", (0, 0)), mock.patch.object(engine.Run, "sh", sh):
            r = self.fresh(); pf = os.path.join(r.dir, "steps", "p.md"); open(pf, "w").write("the brief")
            _, _, err = r.turn(["x", pf], _env.TMP, 50, "talk")
        self.assertEqual(prompts[0], "the brief"); self.assertIn("go on where you stopped", prompts[1]); self.assertIn("the brief", prompts[1])
        self.assertIn("cost_usd=0.5000", err); self.assertTrue(err.strip().endswith("not started: limit"))


class Crashed(unittest.TestCase):
    def crash(self, **more):
        r, _, _ = run(ONE)
        path = os.path.join(r.dir, "state.json")
        st = {**json.load(open(path)), "status": "running", "pid": 2 ** 22 + 1, "ended": None, **more}
        json.dump(st, open(path, "w"))
        return r.id

    def test_a_crashed_run_is_started_again_twice_at_most(self):
        rid = self.crash()
        with mock.patch.object(engine, "_spawn", return_value=2 ** 22 + 1) as spawn:
            self.assertIn(rid, engine.recover_crashed()); self.assertIn(rid, engine.recover_crashed())
            self.assertNotIn(rid, engine.recover_crashed())
        self.assertEqual(spawn.call_count, 2)

    def test_the_count_survives_the_real_restart(self):
        rid = self.crash()
        with mock.patch.object(engine, "_spawn", return_value=os.getpid()): engine.recover_crashed()
        engine.Run(rid, resume=True).execute()
        st = engine.run_state(rid); self.assertEqual((st["status"], engine.auto_resumed(rid)), ("passed", 1))

    def test_old_ones_and_children_are_left_alone(self):
        old, child = self.crash(), self.crash(parent="someone")
        past = time.time() - 2 * 3600; os.utime(os.path.join(engine.run_dir(old), "state.json"), (past, past))
        with mock.patch.object(engine, "_spawn", return_value=2 ** 22 + 1):
            back = engine.recover_crashed()
        self.assertNotIn(old, back); self.assertNotIn(child, back)

    def test_a_paused_run_stays_held(self):
        rid = self.crash(); open(os.path.join(engine.run_dir(rid), "pause"), "w").close()
        with mock.patch.object(engine, "_spawn", return_value=2 ** 22 + 1): self.assertNotIn(rid, engine.recover_crashed())


class Report(unittest.TestCase):
    def test_one_line_per_thing_that_happened(self):
        r, _, _ = run(ONE); path = os.path.join(r.dir, "state.json"); done = json.load(open(path))
        def now(**kw): json.dump({**done, **kw}, open(path, "w"))
        def said(): return [l for l in stats.changes(seen) if r.id in l]
        seen = {}
        now(status="running", pid=os.getpid()); self.assertEqual(said(), [])
        steps = [{**done["steps"][0], "retries": 1}]
        now(status="running", pid=os.getpid(), steps=steps); self.assertIn("tried again", said()[0]); self.assertEqual(said(), [])
        now(status="failed", error="step 'talk': no"); lines = said()
        self.assertEqual(len(lines), 1); self.assertIn("failed", lines[0]); self.assertIn("step 'talk': no", lines[0]); self.assertEqual(said(), [])

    def test_what_ended_before_the_first_look_is_not_told(self):
        run(ONE); self.assertEqual(stats.changes({}), [])


if __name__ == "__main__": unittest.main()
