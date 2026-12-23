import json, os, shutil, subprocess, sys, tempfile, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "mcp"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _env  # noqa: E402,F401  (temp state folder and fake agents.sh before engine is imported)

engine = None


def setUpModule():
    # imported here, not at module import: test_workflow sets DELEGATE_STATE before it imports engine
    global engine
    import engine as e
    engine = e


class Base(unittest.TestCase):
    def setUp(self):
        engine.app_log()   # bind the logger to the shared state before STATE is patched, so later tests find delegate.log
        self.tmp = tempfile.mkdtemp()
        self.state = os.path.join(self.tmp, "state")
        os.makedirs(self.state, exist_ok=True)
        for name, val in (("STATE", self.state), ("RUNS", os.path.join(self.state, "runs")), ("USER_WORKFLOWS", os.path.join(self.state, "workflows"))):
            p = mock.patch.object(engine, name, val); p.start(); self.addCleanup(p.stop)
        for k in ("FAKE_PASS_ON", "FAKE_FAIL_STEP", "FAKE_SLEEP"): os.environ.pop(k, None)
        shutil.rmtree(os.environ["FAKE_DIR"], ignore_errors=True); os.makedirs(os.environ["FAKE_DIR"])

    def spawn_sync(self):
        """Run the spawned engine process in this process, so a task finishes before the test goes on."""
        def f(rid, verb, workdir):
            engine.Run(rid, resume=(verb == "resume")).execute()
            return 12345
        p = mock.patch.object(engine, "_spawn", f); p.start(); self.addCleanup(p.stop)

    def agent_calls(self):
        p = os.path.join(os.environ["FAKE_DIR"], "calls")
        return open(p).read().splitlines() if os.path.exists(p) else []

    def prompt_text(self, run_id, step):
        """The prompt file(s) a step was sent: `<run dir>/steps/<seq>-<step>.prompt.md`, joined."""
        d = os.path.join(engine.RUNS, run_id, "steps")
        return "".join(open(os.path.join(d, f)).read() for f in sorted(os.listdir(d)) if f.endswith(f"-{step}.prompt.md"))

    def request(self, run_id):
        return json.load(open(os.path.join(engine.RUNS, run_id, "request.json")))


class TurnsKeepWhatTheyKnew(Base):
    def test_an_earlier_turn_keeps_its_outcome_after_a_later_turn(self):
        self.spawn_sync()
        rid = engine.start_task("first", workdir=self.tmp)["run_id"]
        engine.continue_task(rid, "second")
        steps = engine.run_state(rid)["steps"]
        self.assertEqual([(s["id"], s.get("outcome")) for s in steps], [("do", "succeeded"), ("do-2", "succeeded")])


class StartTask(Base):
    def test_start_task_runs_one_agent_step_with_fake_agent(self):
        self.spawn_sync()
        res = engine.start_task("say hi", workdir=self.tmp)
        self.assertTrue(res["started"], res)
        calls = self.agent_calls()
        self.assertEqual(len(calls), 1)
        self.assertIn("task/do", calls[0].split("|")[2])
        st = engine.run_state(res["run_id"])
        self.assertEqual(st["status"], "passed")
        self.assertEqual([s["id"] for s in st["steps"]], ["do"])
        self.assertIn("out of task/do", st["output"])

    def test_task_state_has_kind_and_text(self):
        self.spawn_sync()
        res = engine.start_task("  write a poem  ", workdir=self.tmp)
        st = engine.run_state(res["run_id"])
        self.assertEqual(st["kind"], "task")
        self.assertEqual(st["task"], "write a poem")
        req = json.load(open(os.path.join(engine.RUNS, res["run_id"], "request.json")))
        self.assertEqual(req["kind"], "task"); self.assertEqual(req["task"], "write a poem")

    def test_task_rw_uses_worktree_and_ro_does_not(self):
        d = tempfile.mkdtemp()
        subprocess.run("git init -q && git -c user.email=a@b -c user.name=a commit -q --allow-empty -m i", shell=True, cwd=d)
        self.spawn_sync()
        ro = engine.start_task("look around", tier="ro", workdir=d)
        rw = engine.start_task("edit stuff", tier="rw", workdir=d)
        self.assertIsNone(engine.run_state(ro["run_id"])["worktree"])
        st = engine.run_state(rw["run_id"])
        self.assertIsNotNone(st["worktree"]); self.assertTrue(st["branch"].startswith("delegate/"))

    def test_git_off_runs_in_the_folder_itself(self):
        d = tempfile.mkdtemp()
        subprocess.run("git init -q && git -c user.email=a@b -c user.name=a commit -q --allow-empty -m i", shell=True, cwd=d)
        json.dump({"preferences": {"use_git": False}}, open(os.path.join(self.state, "capabilities.json"), "w"))
        self.spawn_sync()
        st = engine.run_state(engine.start_task("edit stuff", tier="rw", workdir=d)["run_id"])
        self.assertIsNone(st["worktree"]); self.assertIsNone(st["branch"])
        self.assertEqual(subprocess.run(["git", "branch", "--list", "delegate/*"], cwd=d, capture_output=True, text=True).stdout.strip(), "")

    def test_task_with_capabilities_selects_variant(self):
        self.spawn_sync()
        res = engine.start_task("browse", tier="ro", capabilities={"browser_use": "enabled"}, workdir=self.tmp)
        self.assertEqual(self.agent_calls()[0].split("|")[3], "ro--on-browser_use")
        self.assertEqual(engine.run_state(res["run_id"])["capabilities"]["enabled"], ["browser_use"])

    def test_empty_task_refused(self):
        res = engine.start_task("   ", workdir=self.tmp)
        self.assertFalse(res["started"]); self.assertTrue(any("task" in e for e in res["errors"]))
        res = engine.start_task("hi", tier="root", workdir=self.tmp)
        self.assertFalse(res["started"]); self.assertTrue(any("tier" in e for e in res["errors"]))


class ContinueTask(Base):
    def test_continue_finished_task_reuses_session(self):
        self.spawn_sync()
        res = engine.start_task("first", workdir=self.tmp)
        out = engine.continue_task(res["run_id"], "second")
        self.assertTrue(out["continued"], out)
        self.assertEqual(out["step"], "do-2")
        calls = self.agent_calls()
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0].split("|")[1], calls[1].split("|")[1])   # same agent session
        st = engine.run_state(res["run_id"])
        self.assertEqual([s["id"] for s in st["steps"]], ["do", "do-2"])
        self.assertEqual(st["status"], "passed")

    def test_run_bar_of_a_task_gives_the_turn_label(self):
        self.spawn_sync()
        rid = engine.start_task("first", workdir=self.tmp)["run_id"]
        engine.continue_task(rid, "second")
        self.assertEqual(engine.run_bar(rid)["step"], "Turn 2")

    def test_continue_refused_for_workflow_run(self):
        rid = engine.new_run("steps:\n - id: a\n   shell: 'true'\n", {}, self.tmp)
        engine.Run(rid).execute()
        out = engine.continue_task(rid, "more")
        self.assertFalse(out.get("continued")); self.assertTrue(any("task" in e for e in out["errors"]))


class Turns(Base):
    def test_failed_turn_then_message_runs_only_the_new_turn(self):
        self.spawn_sync()
        os.environ["FAKE_FAIL_STEP"] = "do/"                  # the first turn fails
        res = engine.start_task("first text", workdir=self.tmp)
        rid = res["run_id"]
        self.assertEqual(engine.run_state(rid)["status"], "failed")
        os.environ.pop("FAKE_FAIL_STEP")
        out = engine.continue_task(rid, "second text")
        self.assertTrue(out["continued"], out)
        self.assertEqual(len(self.agent_calls()), 2)          # the first turn plus the new one, nothing replayed
        self.assertEqual(engine.run_state(rid)["status"], "passed")
        self.assertIn("second text", self.prompt_text(rid, "do-2"))
        self.assertNotIn("second text", self.prompt_text(rid, "do"))
        self.assertEqual(self.request(rid)["vars"]["task"], "first text")

    def test_each_turn_keeps_its_own_text(self):
        self.spawn_sync()
        rid = engine.start_task("one", workdir=self.tmp)["run_id"]
        engine.continue_task(rid, "two")
        engine.continue_task(rid, "three")
        self.assertEqual(len(self.agent_calls()), 3)
        self.assertIn("one", self.prompt_text(rid, "do"))
        self.assertIn("two", self.prompt_text(rid, "do-2"))
        self.assertIn("three", self.prompt_text(rid, "do-3"))

    def test_message_after_passed_turn_makes_one_call(self):
        self.spawn_sync()
        rid = engine.start_task("first", workdir=self.tmp)["run_id"]
        self.assertEqual(len(self.agent_calls()), 1)
        engine.continue_task(rid, "second")
        self.assertEqual(len(self.agent_calls()), 2)

    def test_resume_reruns_only_the_failed_last_turn(self):
        self.spawn_sync()
        rid = engine.start_task("first text", workdir=self.tmp)["run_id"]
        os.environ["FAKE_FAIL_STEP"] = "do-2/"                # the last turn fails
        engine.continue_task(rid, "second text")
        self.assertEqual(engine.run_state(rid)["status"], "failed")
        os.environ.pop("FAKE_FAIL_STEP")
        n = len(self.agent_calls())
        self.assertTrue(engine.resume_run(rid)["resumed"])
        self.assertEqual(len(self.agent_calls()) - n, 1)      # only the last turn runs again
        self.assertIn("second text", self.prompt_text(rid, "do-2"))


class Chrome(Base):
    """A run owns its Chrome: a task keeps it for its next turn, a workflow closes it, and the next turn adopts or
    restarts it. No real Chrome ever starts here."""

    PID = 4242

    def info(self, rid, profile, cwd, label=None):
        return {"profile": profile, "port": 9400, "dir": os.path.realpath(cwd),
                "profile_dir": os.path.join(self.state, "chrome-profiles", "run-" + rid), "persistent": False, "pid": self.PID}

    def events(self, rid):
        return [json.loads(l)["event"] for l in open(os.path.join(engine.RUNS, rid, "events.jsonl"))]

    def start_task_with_browser(self):
        return engine.start_task("browse", tier="ro", capabilities={"browser_use": "enabled"}, workdir=self.tmp)

    def test_task_keeps_its_chrome_for_the_next_turn(self):
        import browser as b
        self.spawn_sync()
        kept = []
        with mock.patch.object(b, "sweep"), mock.patch.object(b, "start_run_browser", side_effect=self.info), \
             mock.patch.object(b, "keep_alive", side_effect=lambda p: kept.append(p)), mock.patch.object(b, "stop_run_browser") as stop:
            rid = self.start_task_with_browser()["run_id"]
        self.assertFalse(engine.run_state(rid)["browser"].get("closed"))   # the next turn reads it back
        self.assertEqual(kept, [self.PID])                             # its DevTools pipe was handed to a keeper
        stop.assert_not_called()

    def test_workflow_still_closes_its_chrome(self):
        import browser as b
        self.spawn_sync()
        wf = "steps:\n - id: browse\n   agent: {model: flash, tier: ro}\n   prompt: hi\n"
        rid = engine.new_run(wf, {}, self.tmp, capabilities={"browser_use": "enabled"})
        closed = []
        with mock.patch.object(b, "sweep"), mock.patch.object(b, "start_run_browser", side_effect=self.info), \
             mock.patch.object(b, "stop_run_browser", side_effect=lambda info: closed.append(info)), mock.patch.object(b, "keep_alive") as kept:
            engine.Run(rid).execute()
        self.assertTrue(engine.run_state(rid)["browser"]["closed"])
        self.assertEqual(len(closed), 1)
        kept.assert_not_called()

    def test_second_turn_adopts_the_living_chrome(self):
        import browser as b
        self.spawn_sync()
        starts = []
        def start(*a, **k): starts.append(a); return self.info(*a, **k)
        with mock.patch.object(b, "sweep"), mock.patch.object(b, "start_run_browser", side_effect=start), \
             mock.patch.object(b, "run_browser_alive", return_value=True), mock.patch.object(b, "keep_alive"):
            rid = self.start_task_with_browser()["run_id"]
            self.assertTrue(engine.continue_task(rid, "again")["continued"])
        self.assertEqual(len(starts), 1)                # the second turn reused the first turn's Chrome
        self.assertIn("browser.adopt", self.events(rid))

    def test_second_turn_restarts_on_the_same_profile(self):
        import browser as b
        self.spawn_sync()
        profiles = []
        def start(rid, profile, cwd, label=None): profiles.append(profile); return self.info(rid, profile, cwd)
        with mock.patch.object(b, "sweep"), mock.patch.object(b, "start_run_browser", side_effect=start), \
             mock.patch.object(b, "run_browser_alive", return_value=False), mock.patch.object(b, "keep_alive"), mock.patch.object(b, "stop_run_browser"):
            rid = self.start_task_with_browser()["run_id"]
            self.assertTrue(engine.continue_task(rid, "again")["continued"])
        self.assertEqual(profiles, ["delegate", "delegate"])   # Chrome was gone: started again on the same profile folder
        self.assertIn("browser.restart", self.events(rid))


class Runs(Base):
    def test_workflow_runs_have_kind_workflow(self):
        rid = engine.new_run("steps:\n - id: a\n   shell: 'true'\n", {}, self.tmp)
        engine.Run(rid).execute()
        self.assertEqual(engine.run_state(rid)["kind"], "workflow")
        row = next(r for r in engine.list_runs() if r["run_id"] == rid)
        self.assertEqual(row["kind"], "workflow")
        self.assertNotIn("task", row)

    def test_workflow_resume_still_reruns_failed_step(self):
        self.spawn_sync()
        wf = "steps:\n - id: a\n   agent: {model: flash, tier: ro}\n   prompt: first\n - id: b\n   agent: {model: flash, tier: ro}\n   prompt: second\n"
        os.environ["FAKE_FAIL_STEP"] = "/b/"                  # a passes, b fails
        rid = engine.new_run(wf, {}, self.tmp)
        engine.Run(rid).execute()
        self.assertEqual(engine.run_state(rid)["status"], "failed")
        n = len(self.agent_calls())
        os.environ.pop("FAKE_FAIL_STEP")
        self.assertTrue(engine.resume_run(rid)["resumed"])
        self.assertEqual(len(self.agent_calls()) - n, 1)      # only the failed step runs again
        events = [json.loads(l)["event"] for l in open(os.path.join(engine.RUNS, rid, "events.jsonl"))]
        self.assertIn("step.skip", events)

    def test_task_to_proposal_listed_even_when_switch_off(self):
        self.spawn_sync()
        res = engine.start_task("book a table", workdir=self.tmp)
        p = engine.task_to_proposal(res["run_id"], "book-table")
        self.assertTrue(os.path.exists(p))
        self.assertIn("book-table", [x["name"] for x in engine.scan_proposals()])
        self.assertEqual(engine.validate(engine.parse(open(p).read()))["name"], "book-table")

    def test_mcp_server_has_no_create_or_save_tool(self):
        import server
        names = set(server.mcp._tool_manager._tools)
        for bad in ("create", "save", "propose", "write"): self.assertFalse(any(bad in n for n in names), names)
        self.assertIn("task_run", names)
        props = set(server.mcp._tool_manager._tools["task_run"].parameters.get("properties", {}))
        self.assertEqual(props, {"task", "model", "tier", "capabilities", "dir", "title", "engine", "group"})


if __name__ == "__main__":
    unittest.main()
