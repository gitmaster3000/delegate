"""The controller's tools: resume where a run was, restart a step, accept a loop, pause a run. Brief A of
docs/superpowers/plans/2026-11-14-controller-tools.md; decisions in docs/adr/0005-the-controller-steers-with-tools.md."""
import asyncio, glob, json, os, sys, tempfile, time, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "mcp"))
sys.path.insert(0, HERE)
import _env  # noqa: E402  (temp state folder and fake agents.sh, shared by every test file)
import engine  # noqa: E402
from test_chain import run, save  # noqa: E402


def _entry(st, sid):
    """The step/loop entry named `sid` in a run_state() dict, wherever it sits (top-level or inside a loop)."""
    def walk(items):
        for e in items:
            yield e
            yield from walk(e.get("steps", []))
    return next(e for e in walk(st.get("steps", [])) if e["id"] == sid)


def _wait_done(run_id, timeout=30):
    """Wait for a run started by a real engine subprocess (restart_run / accept_loop spawn one) to finish."""
    deadline = time.time() + timeout
    st = engine.run_state(run_id)
    while st.get("status") in ("starting", "running") and time.time() < deadline:
        time.sleep(0.1)
        st = engine.run_state(run_id)
    return st


def _calls():
    p = os.path.join(os.environ["FAKE_DIR"], "calls")
    return open(p).read().splitlines() if os.path.exists(p) else []


LOOP_WF = ("name: ctrl\nsteps:\n"
           " - id: lp\n   loop: {}\n   max: 3\n   until: {step: review, matches: 'VERDICT: PASS'}\n   steps:\n"
           "    - id: write\n      agent: {model: flash, tier: rw, session: writer}\n      prompt: write it\n      prompt_retry: fix it\n"
           "    - id: chk\n      shell: 'true'\n"
           "    - id: review\n      agent: {model: gemini, tier: sh, session: 'reviewer-{{loop.i}}'}\n      prompt: review it\n")

LOOP_WF_MAX2 = LOOP_WF.replace("max: 3", "max: 2")


class ResumeWhereItWas(unittest.TestCase):
    def tearDown(self):
        for k in ("FAKE_PASS_ON", "FAKE_FAIL_STEP", "FAKE_SLEEP"): os.environ.pop(k, None)

    def test_a_resumed_loop_goes_on_at_its_round_and_step(self):
        r, _, _ = run(LOOP_WF, env={"FAKE_FAIL_STEP": "review#2"})
        self.assertEqual(r.state["status"], "failed")
        os.environ.pop("FAKE_FAIL_STEP", None)
        r2 = engine.Run(r.id, resume=True); r2.execute()
        self.assertEqual(r2.state["status"], "passed")
        write_calls = [c for c in _calls() if "ctrl/write#" in c]
        self.assertEqual(len(write_calls), 2, write_calls)   # the writer never ran a third time
        self.assertIn(r2.index["lp"]["iteration"], (2, 3))

    def test_a_resumed_exhausted_loop_counts_on_and_uses_the_retry_prompt(self):
        r, _, _ = run(LOOP_WF_MAX2, env={"FAKE_PASS_ON": "3"})
        self.assertEqual(r.state["status"], "failed")
        self.assertEqual(r.index["lp"]["status"], "exhausted")
        r2 = engine.Run(r.id, resume=True); r2.execute()
        self.assertEqual(r2.state["status"], "passed")
        self.assertEqual(r2.index["lp"]["iteration"], 3)
        self.assertIn("fix it", r2.out["write"])   # round 3's write used prompt_retry, not prompt

    def test_pause_holds_the_run_before_the_next_step_and_resume_goes_on(self):
        d = tempfile.mkdtemp()
        text = ("steps:\n - id: s1\n   shell: 'echo one >> log.txt; touch \"$RUN_DIR/pause\"'\n"
                " - id: s2\n   shell: 'echo two >> log.txt'\n")
        r, _, _ = run(text, workdir=d)
        self.assertEqual(r.state["status"], "stopped")
        self.assertTrue(r.state.get("paused"))
        self.assertEqual(r.index["s1"]["status"], "passed")
        self.assertNotEqual(r.index["s2"]["status"], "passed")
        r2 = engine.Run(r.id, resume=True); r2.execute()
        self.assertEqual(r2.state["status"], "passed")
        self.assertFalse(r2.state.get("paused"))
        self.assertEqual(r2.index["s1"]["runs"], 1)   # step 1 was kept, not run again
        self.assertEqual(r2.index["s2"]["runs"], 1)
        self.assertEqual(open(os.path.join(d, "log.txt")).read().splitlines(), ["one", "two"])


class RestartAndAccept(unittest.TestCase):
    def tearDown(self):
        for k in ("FAKE_PASS_ON", "FAKE_FAIL_STEP", "FAKE_SLEEP"): os.environ.pop(k, None)

    def test_restart_from_a_step_redoes_it_and_what_follows_only(self):
        d = tempfile.mkdtemp()
        text = "steps:\n - id: a\n   shell: 'echo a >> log.txt'\n - id: b\n   shell: 'echo b >> log.txt'\n - id: c\n   shell: 'echo c >> log.txt'\n"
        r, _, _ = run(text, workdir=d)
        self.assertEqual(r.state["status"], "passed")
        res = engine.restart_run(r.id, "b")
        self.assertTrue(res["ok"], res)
        st = _wait_done(r.id)
        self.assertEqual(st["status"], "passed", st)
        self.assertEqual(_entry(st, "a")["runs"], 1)
        self.assertEqual(_entry(st, "b")["runs"], 2)
        self.assertEqual(_entry(st, "c")["runs"], 2)
        self.assertEqual(open(os.path.join(d, "log.txt")).read().splitlines(), ["a", "b", "c", "b", "c"])

    def test_restart_gives_the_step_another_model_and_a_note_once(self):
        d = tempfile.mkdtemp()
        r, _, _ = run(LOOP_WF_MAX2, vars_=None, workdir=d, env={"FAKE_PASS_ON": "100"})
        self.assertEqual(r.state["status"], "failed")
        self.assertEqual(r.index["lp"]["status"], "exhausted")
        os.environ["FAKE_PASS_ON"] = "4"   # needs one more round after the redone one to pass
        res = engine.restart_run(r.id, "write", model="sonnet", note="use the other file")
        self.assertTrue(res["ok"], res)
        st = _wait_done(r.id)
        self.assertEqual(st["status"], "passed", st)
        write_calls = [c for c in _calls() if "ctrl/write#" in c]
        self.assertEqual(write_calls[2].split("|")[0], "sonnet")   # the next writer call after the restart
        self.assertEqual(write_calls[3].split("|")[0], "sonnet")   # and the one after that
        prompts = sorted(glob.glob(os.path.join(r.dir, "steps", "*-write.prompt.md")))
        self.assertEqual(len(prompts), 4, prompts)
        self.assertTrue(open(prompts[2]).read().rstrip().endswith("Note from the controller of this run:\nuse the other file"))
        self.assertNotIn("Note from the controller", open(prompts[3]).read())

    def test_restart_can_grant_rounds_and_change_vars(self):
        d = tempfile.mkdtemp()
        text = ("vars: {note: hi}\nsteps:\n"
                " - id: lp\n   loop: {}\n   max: 2\n   until: {step: review, matches: 'VERDICT: PASS'}\n   steps:\n"
                "    - id: write\n      agent: {model: flash, tier: rw, session: writer}\n      prompt: '{{vars.note}}'\n"
                "    - id: review\n      agent: {model: gemini, tier: sh, session: 'reviewer-{{loop.i}}'}\n      prompt: review\n"
                " - id: after\n   shell: 'echo \"$VAR_note\" >> after.txt'\n")
        r, _, _ = run(text, workdir=d, env={"FAKE_PASS_ON": "100"})
        self.assertEqual(r.state["status"], "failed")
        self.assertEqual(r.index["lp"]["status"], "exhausted")
        self.assertNotEqual(r.index["after"]["status"], "passed")
        os.environ.pop("FAKE_PASS_ON", None)   # the granted round should now pass
        res = engine.restart_run(r.id, "write", rounds=1, vars={"note": "bye"})
        self.assertTrue(res["ok"], res)
        st = _wait_done(r.id)
        self.assertEqual(st["status"], "passed", st)
        review_calls = [c for c in _calls() if "/review#" in c]
        self.assertEqual(len(review_calls), 3)   # round 1, round 2, and exactly one granted round -- not two
        self.assertEqual(open(os.path.join(d, "after.txt")).read().strip(), "bye")

    def test_restart_of_a_finished_branching_run_redoes_the_loop_with_granted_rounds(self):
        # a passed run whose loop ran out of rounds (`on_exhausted: continue`) and whose last step has `next:`:
        # the restart must go back into the loop, not resume at the step the run ended on
        d = tempfile.mkdtemp()
        text = ("name: ctrl\nsteps:\n"
                " - id: lp\n   loop: {}\n   max: 2\n   until: {step: review, matches: 'VERDICT: PASS'}\n   on_exhausted: continue\n   steps:\n"
                "    - id: write\n      agent: {model: flash, tier: rw, session: writer}\n      prompt: write it\n      prompt_retry: fix it\n"
                "    - id: review\n      agent: {model: gemini, tier: sh, session: 'reviewer-{{loop.i}}'}\n      prompt: review\n"
                " - id: settle\n   shell: 'echo settle >> log.txt; echo \"SIGNAL: nothing\"'\n   signals: [kept, nothing]\n   next: {kept: end, nothing: end}\n")
        r, _, _ = run(text, workdir=d, env={"FAKE_PASS_ON": "100"})
        self.assertEqual(r.state["status"], "passed", r.state)
        self.assertEqual(r.index["lp"]["status"], "exhausted")
        self.assertEqual(r.state.get("branch_cursor"), "settle")
        os.environ.pop("FAKE_PASS_ON", None)
        for frm in ("write", "lp"):
            with self.subTest(restart_from=frm):
                before = len([c for c in _calls() if "ctrl/write#" in c])
                res = engine.restart_run(r.id, frm, rounds=1, note="try again")
                self.assertTrue(res["ok"], res)
                st = _wait_done(r.id)
                self.assertEqual(st["status"], "passed", st)
                write_calls = [c for c in _calls() if "ctrl/write#" in c]
                self.assertEqual(len(write_calls), before + 1, write_calls)   # exactly one granted round ran
                self.assertEqual(_entry(st, "lp")["status"], "passed")
                last_write = sorted(glob.glob(os.path.join(r.dir, "steps", "*-write.prompt.md")))[-1]
                self.assertIn("Note from the controller of this run:\ntry again", open(last_write).read())   # a loop's note reaches its writer
        self.assertEqual(open(os.path.join(d, "log.txt")).read().splitlines(), ["settle"] * 3)

    def test_accept_ends_the_loop_as_passed_and_the_run_goes_on(self):
        d = tempfile.mkdtemp()
        text = ("steps:\n"
                " - id: lp\n   loop: {}\n   max: 2\n   until: {step: review, matches: 'VERDICT: PASS'}\n   steps:\n"
                "    - id: write\n      agent: {model: flash, tier: rw, session: writer}\n      prompt: write\n"
                "    - id: review\n      agent: {model: gemini, tier: sh, session: 'reviewer-{{loop.i}}'}\n      prompt: review\n"
                " - id: after\n   shell: 'echo done >> after.txt'\n")
        r, _, _ = run(text, workdir=d, env={"FAKE_PASS_ON": "100"})
        self.assertEqual(r.state["status"], "failed")
        self.assertEqual(r.index["lp"]["status"], "exhausted")
        before = len(_calls())
        res = engine.accept_loop(r.id)
        self.assertTrue(res["ok"], res)
        st = _wait_done(r.id)
        self.assertEqual(st["status"], "passed", st)
        self.assertEqual(_entry(st, "lp")["stopped_on"], "accepted by the controller")
        self.assertEqual(_entry(st, "after")["status"], "passed")
        self.assertEqual(len(_calls()), before)   # no further writer or reviewer call

    def test_bad_requests_are_refused_in_words(self):
        bad = engine.restart_run("no-such-run", "a")
        self.assertFalse(bad["ok"]); self.assertIn("unknown run_id", bad["error"])

        d = tempfile.mkdtemp()
        r1, _, _ = run("steps:\n - id: a\n   shell: 'true'\n", workdir=d)

        bad = engine.restart_run(r1.id, "ghost")
        self.assertFalse(bad["ok"]); self.assertIn("unknown step", bad["error"])

        bad = engine.restart_run(r1.id, "a", model="sonnet")
        self.assertFalse(bad["ok"]); self.assertIn("not an agent", bad["error"])

        bad = engine.restart_run(r1.id, "a", vars={"nope": "x"})
        self.assertFalse(bad["ok"]); self.assertIn("unknown vars", bad["error"])

        save("ctrl_child", "steps:\n - id: s\n   shell: 'true'\n")
        with mock.patch.object(engine, "use_git", return_value=False):
            parent, _, _ = run("steps:\n - id: c\n   workflow: ctrl_child\n")
        child_id = parent.index["c"]["child_run"]

        bad = engine.restart_run(child_id, "s")
        self.assertFalse(bad["ok"]); self.assertIn("parent", bad["error"])

        bad = engine.accept_loop(child_id)
        self.assertFalse(bad["ok"]); self.assertIn("parent", bad["error"])


class ToolsListed(unittest.TestCase):
    def test_the_tools_are_listed(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        async def go():
            params = StdioServerParameters(command=sys.executable, args=[os.path.join(ROOT, "mcp", "server.py")], env=dict(os.environ))
            async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
                await s.initialize()
                tools = {t.name for t in (await s.list_tools()).tools}
                for name in ("workflow_pause", "workflow_restart", "workflow_accept"):
                    self.assertIn(name, tools)
        asyncio.run(go())


if __name__ == "__main__":
    unittest.main()
