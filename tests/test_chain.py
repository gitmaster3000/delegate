import json, os, subprocess, sys, tempfile, time, unittest, shutil
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "mcp"))

sys.path.insert(0, HERE)
import _env  # noqa: E402  (temp state folder and fake agents.sh, shared by every test file)
TMP = _env.TMP
import engine  # noqa: E402


def save(name, text):
    """Write a saved workflow into the test state folder, as a user would."""
    os.makedirs(engine.USER_WORKFLOWS, exist_ok=True)
    open(os.path.join(engine.USER_WORKFLOWS, name + ".yaml"), "w").write(text)


def run(yaml_text, vars_=None, workdir=None, env=None):
    """Run a workflow in this process; returns (run, events, calls). Same contract as test_workflow.run."""
    for k in ("FAKE_PASS_ON", "FAKE_FAIL_STEP", "FAKE_SLEEP"): os.environ.pop(k, None)
    os.environ.update(env or {})
    shutil.rmtree(os.environ["FAKE_DIR"], ignore_errors=True); os.makedirs(os.environ["FAKE_DIR"])
    rid = engine.new_run(yaml_text, vars_ or {}, workdir or TMP)
    r = engine.Run(rid); r.execute()
    events = [json.loads(l) for l in open(os.path.join(r.dir, "events.jsonl"))]
    calls = open(os.path.join(os.environ["FAKE_DIR"], "calls")).read().splitlines() if os.path.exists(os.path.join(os.environ["FAKE_DIR"], "calls")) else []
    return r, events, calls


class Tokens(unittest.TestCase):
    TWO = ("steps:\n - id: a\n   agent: {model: flash, tier: ro}\n   prompt: hi\n"
           " - id: b\n   agent: {model: flash, tier: ro}\n   prompt: hi\n")

    def test_each_session_counts_fresh_tokens_once(self):
        r, _, _ = run(self.TWO)
        self.assertEqual(r.index["a"]["tokens"], 2); self.assertEqual(r.index["b"]["tokens"], 2)
        self.assertEqual(r.state["tokens"], 4)

    def test_same_session_adds_only_the_difference(self):
        wf = self.TWO.replace("tier: ro}", "tier: ro, session: s}")
        r, _, _ = run(wf)
        self.assertEqual(r.state["tokens"], 2)          # the fake reports the same session total twice

    def test_no_report_line_leaves_tokens_alone(self):
        r, _, _ = run(self.TWO, env={"FAKE_FAIL_STEP": "/a/"})   # step a exits 1 before the report line
        self.assertEqual(r.index["a"].get("tokens", 0), 0); self.assertEqual(r.state["status"], "failed")

    def test_resume_keeps_tokens(self):
        r, _, _ = run(self.TWO, env={"FAKE_FAIL_STEP": "/b/"})
        os.environ.pop("FAKE_FAIL_STEP")
        r2 = engine.Run(r.id, resume=True); r2.execute()
        self.assertEqual(r2.state["tokens"], 4)

    def test_status_brief_and_run_list_show_tokens(self):
        import server
        r, _, _ = run(self.TWO)
        self.assertEqual(server._brief(engine.run_state(r.id))["tokens"], 4)
        self.assertEqual(next(x for x in engine.list_runs() if x["run_id"] == r.id)["tokens"], 4)


class BranchAndOrigin(unittest.TestCase):
    WF = "vars: {w: null}\nbranch: 'wave/{{vars.w}}'\nsteps:\n - id: a\n   shell: '%s'\n"

    def repo(self):
        """A fresh git repo with one commit, so worktrees can be made in it."""
        d = tempfile.mkdtemp()
        subprocess.run("git init -q && git -c user.name=t -c user.email=t@t commit -q --allow-empty -m init", shell=True, cwd=d)
        return d

    def test_named_branch_is_created_and_keeps_the_work(self):
        d = self.repo()
        with mock.patch.object(engine, "use_git", return_value=True):
            r, _, _ = run(self.WF % "echo hi > made.txt", vars_={"w": "one"}, workdir=d)
        self.assertEqual(r.state["status"], "passed")
        self.assertEqual(r.state["branch"], "wave/one")
        self.assertEqual(subprocess.run(["git", "show", "wave/one:made.txt"], cwd=d, capture_output=True, text=True).stdout.strip(), "hi")
        self.assertFalse(os.path.isdir(os.path.join(engine.WORKTREES, r.id)))

    def test_second_run_continues_the_same_branch(self):
        d = self.repo()
        with mock.patch.object(engine, "use_git", return_value=True):
            run(self.WF % "echo a > a.txt", vars_={"w": "one"}, workdir=d)
            run(self.WF % "echo b > b.txt", vars_={"w": "one"}, workdir=d)
        for f in ("a.txt", "b.txt"):
            self.assertEqual(subprocess.run(["git", "show", f"wave/one:{f}"], cwd=d, capture_output=True, text=True).stdout.strip(), f[0])

    def test_branch_in_use_fails_the_run_and_never_touches_the_folder(self):
        d = self.repo()
        subprocess.run(["git", "branch", "wave/one"], cwd=d, check=True, capture_output=True)
        subprocess.run(["git", "worktree", "add", os.path.join(tempfile.mkdtemp(), "wt"), "wave/one"], cwd=d, check=True, capture_output=True)
        with mock.patch.object(engine, "use_git", return_value=True):
            r, _, _ = run(self.WF % "echo x > leak.txt", vars_={"w": "one"}, workdir=d)
        self.assertEqual(r.state["status"], "failed")
        self.assertIn("could not be used", r.state["error"])
        self.assertEqual(r.index["a"]["status"], "skipped")
        self.assertFalse(os.path.exists(os.path.join(d, "leak.txt")))

    def test_branch_without_git_fails_the_run(self):
        d = tempfile.mkdtemp()   # a plain folder: no repo to hold the branch
        r, _, _ = run(self.WF % "echo x > leak.txt", vars_={"w": "one"}, workdir=d)
        self.assertEqual(r.state["status"], "failed")
        self.assertIn("could not be used", r.state["error"])

    def test_unsafe_branch_name_is_refused_at_start(self):
        save("br", 'vars: {w: null}\nbranch: "wave/{{vars.w}}"\nsteps:\n - id: a\n   shell: "true"\n')
        r = engine.start_run("br", {"w": "a b"}, TMP)          # a space is not allowed in the name
        self.assertFalse(r["started"]); self.assertIn("branch", r["errors"][0])

    def test_branch_may_only_use_vars(self):
        with self.assertRaises(engine.WorkflowError) as c:
            engine.validate(engine.parse("branch: 'x/{{steps.a.output}}'\nsteps:\n - id: a\n   shell: 'true'\n"))
        self.assertTrue(any("branch" in e for e in c.exception.errors), c.exception.errors)

    def test_origin_is_the_start_folder_in_templates_and_shell(self):
        d = self.repo()
        # a `diff` step first, so the run has its own workspace (a shell step alone would not need one)
        wf = "steps:\n - id: pre\n   diff: true\n - id: t\n   shell: 'echo {{run.origin}}'\n - id: e\n   shell: 'echo \"$RUN_ORIGIN\"'\n"
        with mock.patch.object(engine, "use_git", return_value=True):
            r, _, _ = run(wf, workdir=d)
        self.assertEqual(r.state["status"], "passed")
        self.assertEqual(os.path.realpath(r.out["t"]), os.path.realpath(d))
        self.assertEqual(os.path.realpath(r.out["e"]), os.path.realpath(d))
        self.assertNotEqual(os.path.realpath(r.workdir), os.path.realpath(d))   # the run worked in a worktree, not the folder it was started from


CHILD = "vars: {msg: null, tone: plain}\nsteps:\n - id: say\n   shell: 'echo \"$VAR_msg\"'\noutput: '{{steps.say.output}}'\n"


class ChainChecks(unittest.TestCase):
    """A workflow step's format and the child checks run at start: names, vars, self-inclusion, depth. Task 3."""

    def parent(self, step_yaml):
        """A workflow whose only step is the given text."""
        return "vars: {x: hi}\nsteps:\n" + step_yaml

    def test_valid_step(self):
        save("cc_kid", CHILD)
        doc = engine.validate(engine.parse(self.parent(" - id: c\n   workflow: cc_kid\n   vars: {msg: '{{vars.x}}'}\n")))
        engine.check_children(doc, "top")                       # no error

    def test_name_must_be_a_literal_name(self):
        with self.assertRaises(engine.WorkflowError) as c:
            engine.validate(engine.parse(self.parent(" - id: c\n   workflow: '{{vars.x}}'\n")))
        self.assertTrue(any("name of a saved workflow" in e for e in c.exception.errors), c.exception.errors)

    def test_vars_only_on_a_workflow_step(self):
        with self.assertRaises(engine.WorkflowError) as c:
            engine.validate(engine.parse("steps:\n - id: a\n   shell: 'true'\n   vars: {x: 1}\n"))
        self.assertTrue(any("`vars` only" in e for e in c.exception.errors), c.exception.errors)

    def test_vars_templates_are_checked(self):
        save("cc_kid", CHILD)
        with self.assertRaises(engine.WorkflowError) as c:
            engine.validate(engine.parse(self.parent(" - id: c\n   workflow: cc_kid\n   vars: {msg: '{{vars.nope}}'}\n")))
        self.assertTrue(any("undeclared var" in e for e in c.exception.errors), c.exception.errors)

    def test_allowed_inside_a_loop(self):
        save("cc_kid", CHILD)
        engine.validate(engine.parse(self.parent(
            " - id: lp\n   loop: {}\n   until: {step: c, matches: 'x'}\n   steps:\n"
            "    - id: c\n      workflow: cc_kid\n      vars: {msg: '{{vars.x}}'}\n"
            "    - id: d\n      shell: 'true'\n")))

    def test_unknown_child(self):
        doc = engine.validate(engine.parse(self.parent(" - id: c\n   workflow: ghost\n")))
        with self.assertRaises(engine.WorkflowError) as c:
            engine.check_children(doc, "top")
        self.assertTrue(any("no workflow named 'ghost'" in e for e in c.exception.errors), c.exception.errors)

    def test_unknown_and_missing_vars(self):
        save("cc_kid", CHILD)
        doc = engine.validate(engine.parse(self.parent(" - id: c\n   workflow: cc_kid\n   vars: {nope: 1}\n")))
        with self.assertRaises(engine.WorkflowError) as c:
            engine.check_children(doc, "top")
        self.assertTrue(any("unknown vars: nope" in e for e in c.exception.errors), c.exception.errors)
        self.assertTrue(any("missing required vars: msg" in e for e in c.exception.errors), c.exception.errors)

    def test_self_inclusion(self):
        save("cc_a", "steps:\n - id: s\n   workflow: cc_b\n"); save("cc_b", "steps:\n - id: s\n   workflow: cc_a\n")
        doc = engine.validate(engine.parse(engine.load_named("cc_a")))
        with self.assertRaises(engine.WorkflowError) as c:
            engine.check_children(doc, "cc_a")
        self.assertTrue(any("includes itself: cc_a > cc_b > cc_a" in e for e in c.exception.errors), c.exception.errors)

    def test_depth_cap(self):
        save("cc_w0", "steps:\n - id: s\n   workflow: cc_w1\n")
        save("cc_w1", "steps:\n - id: s\n   workflow: cc_w2\n")
        save("cc_w2", "steps:\n - id: s\n   workflow: cc_w3\n")
        save("cc_w3", "steps:\n - id: s\n   shell: 'true'\n")
        engine.check_children(engine.validate(engine.parse(engine.load_named("cc_w0"))), "cc_w0")   # w3 is 3 levels below w0
        save("cc_top", "steps:\n - id: s\n   workflow: cc_w0\n")
        doc = engine.validate(engine.parse(engine.load_named("cc_top")))
        with self.assertRaises(engine.WorkflowError) as c:
            engine.check_children(doc, "cc_top")
        self.assertTrue(any("nested more than 3 deep: cc_top > cc_w0 > cc_w1 > cc_w2 > cc_w3" in e for e in c.exception.errors), c.exception.errors)
        with self.assertRaises(engine.WorkflowError) as c:
            engine.check_children(engine.validate(engine.parse(engine.load_named("cc_w1"))), "cc_w1", depth=2)
        self.assertTrue(any("nested more than 3 deep" in e for e in c.exception.errors), c.exception.errors)

    def test_start_run_reports_child_problems(self):
        save("cc_p", self.parent(" - id: c\n   workflow: ghost\n"))
        r = engine.start_run("cc_p", {}, TMP)
        self.assertFalse(r["started"]); self.assertIn("no workflow named 'ghost'", " ".join(r["errors"]))

    def test_plan_and_outline_name_the_child(self):
        save("cc_kid", CHILD)
        text = self.parent(" - id: c\n   workflow: cc_kid\n   vars: {msg: '{{vars.x}}'}\n")
        save("cc_plan", text)
        r = engine.Run(engine.new_run(text, {}, TMP))
        e = next(s for s in r.state["steps"] if s["id"] == "c")
        self.assertEqual(e["type"], "workflow"); self.assertEqual(e["workflow"], "cc_kid")
        o = next(w for w in engine.list_named() if w["name"] == "cc_plan")["outline"][0]
        self.assertEqual(o["kind"], "workflow"); self.assertEqual(o["workflow"], "cc_kid")

    def test_shipped_workflows_still_validate(self):
        for w in engine.list_named():
            if w["source"] != "builtin": continue
            engine.check_children(engine.validate(engine.parse(engine.load_named(w["name"]))), w["name"])


class ChainRuns(unittest.TestCase):
    """Running a workflow step: the child is a real engine process with the fake agents, and its result rolls back. Task 4."""

    def setUp(self):
        engine.CHILD_POLL = 0.05

    def tearDown(self):
        engine.CHILD_POLL = 1.0

    def repo(self):
        """A fresh git repo with one empty commit, so the parent can work in a worktree."""
        d = tempfile.mkdtemp()
        subprocess.run("git init -q && git -c user.name=t -c user.email=t@t commit -q --allow-empty -m init", shell=True, cwd=d, check=True)
        return d

    def test_child_output_status_and_folder_are_shared(self):
        save("cr_kid", "vars: {msg: null}\nsteps:\n - id: say\n   shell: 'echo from-kid > made.txt; echo \"$VAR_msg\"'\noutput: '{{steps.say.output}}'\n")
        text = ("vars: {x: hi}\nsteps:\n - id: c\n   workflow: cr_kid\n   vars: {msg: '{{vars.x}}'}\n"
                " - id: t\n   shell: 'cat made.txt; echo {{steps.c.output}}'\n")
        with mock.patch.object(engine, "use_git", return_value=False):
            r, _, _ = run(text)
        self.assertEqual(r.state["status"], "passed")
        self.assertEqual(r.out["t"], "from-kid\nhi")
        self.assertEqual(r.index["c"]["status"], "passed")
        child = r.index["c"]["child_run"]
        self.assertRegex(child, r"^\d{8}-\d{6}-")
        req = json.load(open(os.path.join(engine.RUNS, child, "request.json")))
        self.assertEqual(req["parent"], r.id); self.assertEqual(req["parent_step"], "c")
        self.assertEqual(req["depth"], 1); self.assertIs(req["worktree"], False)

    def test_chain_of_two_children_sees_each_others_files(self):
        save("cr_write", "steps:\n - id: w\n   shell: 'echo hello > a.txt'\n")
        save("cr_read", "steps:\n - id: r\n   shell: 'cat a.txt'\n")
        text = "steps:\n - id: one\n   workflow: cr_write\n - id: two\n   workflow: cr_read\n"
        with mock.patch.object(engine, "use_git", return_value=False):
            r, _, _ = run(text)
        self.assertEqual(r.state["status"], "passed")
        self.assertEqual(r.out["two"], "hello")

    def test_child_gets_no_worktree_in_a_git_repo(self):
        d = self.repo()
        save("cr_repo", "steps:\n - id: s\n   shell: 'true'\n")
        with mock.patch.object(engine, "use_git", return_value=True):
            r, _, _ = run("steps:\n - id: c\n   workflow: cr_repo\n", workdir=d)
        self.assertEqual(r.state["status"], "passed")
        child = engine.run_state(r.index["c"]["child_run"])
        self.assertIsNone(child["worktree"])   # a pure-shell child never makes a workspace: the key is None
        self.assertEqual(os.path.realpath(child["dir"]), os.path.realpath(r.workdir))

    def test_cost_and_tokens_roll_up(self):
        save("cr_cost_kid", "steps:\n - id: k\n   agent: {model: flash, tier: ro}\n   prompt: hi\n")
        text = ("steps:\n - id: p\n   agent: {model: flash, tier: ro}\n   prompt: hi\n"
                " - id: c\n   workflow: cr_cost_kid\n")
        with mock.patch.object(engine, "use_git", return_value=False):
            r, _, _ = run(text)
        self.assertEqual(r.state["status"], "passed")
        self.assertAlmostEqual(r.state["cost_usd"], 0.02)
        self.assertEqual(r.state["tokens"], 4)
        self.assertAlmostEqual(r.index["c"]["cost_usd"], 0.01)
        self.assertEqual(r.index["c"]["tokens"], 2)

    def test_failed_child_fails_the_step_with_its_error(self):
        save("cr_bad", "steps:\n - id: x\n   shell: 'exit 3'\n")
        with mock.patch.object(engine, "use_git", return_value=False):
            r, _, _ = run("steps:\n - id: c\n   workflow: cr_bad\n")
            ok, _, _ = run("steps:\n - id: c\n   workflow: cr_bad\n   on_error: continue\n")
        self.assertEqual(r.state["status"], "failed")
        self.assertIn("child run", r.index["c"]["error"])
        self.assertEqual(ok.state["status"], "passed")

    def test_origin_reaches_the_child(self):
        d = self.repo()
        save("cr_origin", "steps:\n - id: o\n   shell: 'echo \"$RUN_ORIGIN\"'\n")
        with mock.patch.object(engine, "use_git", return_value=True):
            r, _, _ = run("steps:\n - id: c\n   workflow: cr_origin\n", workdir=d)
        self.assertEqual(r.state["status"], "passed")
        self.assertEqual(os.path.realpath(r.out["c"]), os.path.realpath(d))

    def test_grandchild_runs(self):
        save("cr_leaf", "steps:\n - id: s\n   shell: 'echo deep'\noutput: '{{steps.s.output}}'\n")
        save("cr_mid", "steps:\n - id: b\n   workflow: cr_leaf\n")
        with mock.patch.object(engine, "use_git", return_value=False):
            r, _, _ = run("steps:\n - id: a\n   workflow: cr_mid\n")
        self.assertEqual(r.state["status"], "passed")
        self.assertEqual(r.out["a"], "deep")

    def test_empty_required_var_fails_the_step_and_starts_nothing(self):
        save("cr_msg", "vars: {msg: null}\nsteps:\n - id: s\n   shell: 'echo \"$VAR_msg\"'\noutput: '{{steps.s.output}}'\n")
        text = ("vars: {x: hi}\nsteps:\n - id: a\n   shell: 'true'\n"
                " - id: c\n   workflow: cr_msg\n   vars: {msg: '{{steps.a.output}}'}\n")
        with mock.patch.object(engine, "use_git", return_value=False):
            r, _, _ = run(text)
        self.assertEqual(r.state["status"], "failed")
        self.assertEqual(r.index["c"]["status"], "failed")
        self.assertIn("missing required vars: msg", r.index["c"]["error"])
        self.assertIsNone(r.index["c"].get("child_run"))

    def test_child_file_removed_after_the_parent_started(self):
        save("cr_gone", "steps:\n - id: s\n   shell: 'true'\n")
        r = engine.Run(engine.new_run("steps:\n - id: c\n   workflow: cr_gone\n", {}, TMP))
        os.remove(os.path.join(engine.USER_WORKFLOWS, "cr_gone.yaml"))
        with mock.patch.object(engine, "use_git", return_value=False):
            r.execute()
        self.assertEqual(r.index["c"]["status"], "failed")
        self.assertIn("no workflow named 'cr_gone'", r.index["c"]["error"])

    def test_child_that_dies_at_start_fails_the_step(self):
        save("cr_dead", "steps:\n - id: s\n   shell: 'true'\n")

        def dead(run_id, verb, workdir):
            p = subprocess.Popen(["true"]); p.wait()   # a process that is gone before the parent ever looks
            open(os.path.join(engine.RUNS, run_id, "engine.pid"), "w").write(str(p.pid))
            return p.pid

        with mock.patch.object(engine, "use_git", return_value=False), mock.patch.object(engine, "_spawn", side_effect=dead):
            r, _, _ = run("steps:\n - id: c\n   workflow: cr_dead\n")
        self.assertEqual(r.index["c"]["status"], "failed")
        self.assertIn("engine died", r.index["c"]["error"])

    def test_timeout_stops_the_child(self):
        save("cr_slow", "steps:\n - id: s\n   shell: 'sleep 30'\n")
        child = None
        try:
            with mock.patch.object(engine, "use_git", return_value=False):
                r, _, _ = run("steps:\n - id: c\n   workflow: cr_slow\n   timeout: 1\n")
            child = r.index["c"]["child_run"]
            self.assertEqual(r.index["c"]["status"], "failed")
            self.assertIn("timeout", r.index["c"]["error"])
            self.assertEqual(engine.run_state(child)["status"], "stopped")
        finally:
            if child:
                try: engine.stop_run(child)
                except Exception: pass

    def test_stop_reaches_the_child(self):
        save("cr_sleep", "steps:\n - id: s\n   shell: 'sleep 30'\n")
        for k in ("FAKE_PASS_ON", "FAKE_FAIL_STEP", "FAKE_SLEEP"): os.environ.pop(k, None)
        rid = engine.new_run("steps:\n - id: c\n   workflow: cr_sleep\n", {}, TMP)
        p = subprocess.Popen([sys.executable, os.path.join(ROOT, "mcp", "engine.py"), "run", rid])
        child = None
        try:
            for _ in range(100):
                time.sleep(0.1)
                try: st = json.load(open(os.path.join(engine.RUNS, rid, "state.json")))
                except (OSError, ValueError): continue
                e = next((x for x in st.get("steps", []) if x["id"] == "c"), None)
                if e and e.get("child_run") and engine.run_state(e["child_run"]).get("status") == "running":
                    child = e["child_run"]; break
            self.assertIsNotNone(child, "the parent never started its child")
            p.terminate(); p.wait(20)
            self.assertEqual(json.load(open(os.path.join(engine.RUNS, rid, "state.json")))["status"], "stopped")
            self.assertEqual(engine.run_state(child)["status"], "stopped")
        finally:
            if p.poll() is None: p.kill()
            if child:
                try: engine.stop_run(child)
                except Exception: pass

    def test_stop_keeps_asking_while_the_child_is_starting(self):
        r = engine.Run(engine.new_run("steps:\n - id: c\n   workflow: cr_any\n", {}, TMP))
        looked, n = ["starting", "starting", "running", "stopped"], {"i": 0}

        def fake_state(cid):
            i = n["i"]; n["i"] += 1
            if i == 0: r.stopping = True   # the stop request arrives during the first look
            return {"run_id": cid, "status": looked[min(i, len(looked) - 1)], "steps": []}

        stop = mock.Mock(return_value={"stopped": False, "status": "running"})
        with mock.patch.object(engine, "start_run", return_value={"started": True, "run_id": "crfake"}), \
             mock.patch.object(engine, "run_state", side_effect=fake_state), \
             mock.patch.object(engine, "stop_run", stop), \
             mock.patch.object(engine, "use_git", return_value=False):
            r.execute()
        self.assertEqual(stop.call_count, 3)   # every look while the child was still starting or running
        self.assertEqual(r.state["status"], "stopped")
        self.assertEqual(r.index["c"]["status"], "stopped")


class ChainResume(unittest.TestCase):
    """Resuming a run with a workflow step: its recorded child is picked up and counted once; stop this step stops the child. Task 5."""

    def setUp(self):
        engine.CHILD_POLL = 0.05
        self._git = mock.patch.object(engine, "use_git", return_value=False); self._git.start()
        self.addCleanup(self._git.stop)
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        engine.CHILD_POLL = 1.0

    def test_resume_continues_the_failed_child_instead_of_starting_over(self):
        save("rs_kid1", "steps:\n - id: one\n   shell: 'echo 1 >> log.txt'\n - id: two\n   shell: 'test -f go'\n")
        r, _, _ = run("steps:\n - id: c\n   workflow: rs_kid1\n", workdir=self.dir)
        self.assertEqual(r.state["status"], "failed")
        first = r.index["c"]["child_run"]
        open(os.path.join(self.dir, "go"), "w").close()
        r2 = engine.Run(r.id, resume=True); r2.execute()
        self.assertEqual(r2.state["status"], "passed")
        self.assertEqual(r2.index["c"]["child_run"], first)   # the same child ran on, not a new one
        self.assertEqual(len(open(os.path.join(self.dir, "log.txt")).read().splitlines()), 1)   # step one was kept

    def test_resume_keeps_a_child_that_passed(self):
        save("rs_kid2", "steps:\n - id: s\n   shell: 'true'\n")
        text = "steps:\n - id: c\n   workflow: rs_kid2\n - id: g\n   shell: 'test -f go'\n"
        r, _, _ = run(text, workdir=self.dir)
        self.assertEqual(r.state["status"], "failed")
        self.assertEqual(r.index["c"]["status"], "passed")
        before = set(os.listdir(engine.RUNS))
        open(os.path.join(self.dir, "go"), "w").close()
        r2 = engine.Run(r.id, resume=True); r2.execute()
        self.assertEqual(r2.state["status"], "passed")
        self.assertEqual(set(os.listdir(engine.RUNS)), before)   # the passed step was skipped: no new child run was created

    def test_resumed_child_cost_is_counted_once(self):
        save("rs_kid3", "steps:\n - id: a\n   agent: {model: flash, tier: ro}\n   prompt: hi\n - id: g\n   shell: 'test -f go'\n")
        r, _, _ = run("steps:\n - id: c\n   workflow: rs_kid3\n", workdir=self.dir)
        self.assertEqual(r.state["status"], "failed")
        self.assertAlmostEqual(r.state["cost_usd"], 0.01)
        open(os.path.join(self.dir, "go"), "w").close()
        r2 = engine.Run(r.id, resume=True); r2.execute()
        self.assertEqual(r2.state["status"], "passed")
        self.assertAlmostEqual(r2.state["cost_usd"], 0.01)   # the child's cost was not added twice
        self.assertEqual(r2.state["tokens"], 2)

    def test_child_inside_a_loop_starts_over_on_resume(self):
        save("rs_kid4", "steps:\n - id: s\n   shell: 'test -f go'\n")
        text = ("steps:\n - id: lp\n   loop: {}\n   max: 1\n   until: {step: c, matches: '^NEVER$'}\n   on_exhausted: continue\n"
                "   steps:\n    - id: c\n      workflow: rs_kid4\n")
        r, _, _ = run(text, workdir=self.dir)
        self.assertEqual(r.state["status"], "failed")
        first = r.index["c"]["child_run"]
        open(os.path.join(self.dir, "go"), "w").close()
        r2 = engine.Run(r.id, resume=True); r2.execute()
        self.assertNotEqual(r2.index["c"]["child_run"], first)   # a loop round starts a new child

    def test_stop_step_stops_the_child_and_the_parent_goes_on(self):
        save("rs_sleep", "steps:\n - id: s\n   shell: 'sleep 30'\n")
        rid = engine.new_run("steps:\n - id: c\n   workflow: rs_sleep\n - id: after\n   shell: 'echo hi'\n", {}, self.dir)
        p = subprocess.Popen([sys.executable, os.path.join(ROOT, "mcp", "engine.py"), "run", rid])
        child = None
        try:
            for _ in range(100):
                time.sleep(0.1)
                try: st = json.load(open(os.path.join(engine.RUNS, rid, "state.json")))
                except (OSError, ValueError): continue
                e = next((x for x in st.get("steps", []) if x["id"] == "c"), None)
                if e and e.get("child_run") and engine.run_state(e["child_run"]).get("status") == "running":
                    child = e["child_run"]; break
            self.assertIsNotNone(child, "the parent never started its child")
            self.assertEqual(engine.stop_step(rid), {"stopped": True, "step": "c"})
            p.wait(20)
            st = json.load(open(os.path.join(engine.RUNS, rid, "state.json")))
            self.assertEqual(st["status"], "passed"); self.assertEqual([s["status"] for s in st["steps"]], ["stopped", "passed"])
            self.assertEqual(engine.run_state(child)["status"], "stopped")
        finally:
            if p.poll() is None: p.kill()
            if child:
                try: engine.stop_run(child)
                except Exception: pass


class ChainShow(unittest.TestCase):
    """The status brief and the dashboard name and link a workflow step's child run. Task 6."""

    def setUp(self):
        engine.CHILD_POLL = 0.05
        self.dir = tempfile.mkdtemp()
        self._git = mock.patch.object(engine, "use_git", return_value=False); self._git.start()
        self.addCleanup(self._git.stop)

    def tearDown(self):
        engine.CHILD_POLL = 1.0

    def test_status_brief_shows_the_child_and_the_parent(self):
        import server
        save("sh_kid", "steps:\n - id: s\n   shell: 'true'\n")
        r, _, _ = run("steps:\n - id: c\n   workflow: sh_kid\n", workdir=self.dir)
        b = server._brief(engine.run_state(r.id))
        self.assertEqual(b["steps"][0]["workflow"], "sh_kid")
        self.assertEqual(b["steps"][0]["child_run"], r.index["c"]["child_run"])
        self.assertEqual(server._brief(engine.run_state(r.index["c"]["child_run"]))["parent"], r.id)

    def test_dashboard_names_and_links_the_child(self):
        src = open(os.path.join(ROOT, "skills", "delegating-to-cheap-models", "report.html")).read()
        self.assertIn("runs workflow", src)
        self.assertIn("runs the workflow", src)
        j = src.index("child_run")
        self.assertIn("#workflows/", src[j - 200:j + 200])   # the step's row links to the child run


class ResumeDeadChild(unittest.TestCase):
    def test_resumed_child_whose_engine_dies_fails_the_step_instead_of_hanging(self):
        """A child resumed by its parent whose new engine process dies before writing any state must read as crashed."""
        import time
        engine.CHILD_POLL = 0.05
        d = tempfile.mkdtemp()
        save("rd_kid", "steps:\n - id: a\n   shell: 'test -f go'\n")
        save("rd_top", "steps:\n - id: c\n   workflow: rd_kid\n")
        with mock.patch.object(engine, "use_git", return_value=False):
            r = engine.start_run("rd_top", {}, d)
            for _ in range(200):
                if engine.run_state(r["run_id"]).get("status") not in ("starting", "running"): break
                time.sleep(0.05)
            self.assertEqual(engine.run_state(r["run_id"])["status"], "failed")
            real = engine._spawn
            def dead_resume(run_id, verb, workdir):
                if verb != "resume": return real(run_id, verb, workdir)
                p = subprocess.Popen(["true"]); p.wait()
                open(os.path.join(engine.RUNS, run_id, "engine.pid"), "w").write(str(p.pid))
                return p.pid
            t0 = time.time()
            with mock.patch.object(engine, "_spawn", dead_resume):
                r2 = engine.Run(r["run_id"], resume=True); r2.execute()
            self.assertLess(time.time() - t0, 5)
            self.assertEqual(r2.state["status"], "failed"); self.assertIn("crashed", r2.index["c"]["error"])


if __name__ == "__main__":
    unittest.main()
