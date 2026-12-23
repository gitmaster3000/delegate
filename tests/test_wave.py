"""Tests for the wave runner. Task 1: the engine's side of it — a child that makes its own worktree, a task turn that
reads as running the moment it starts, and the fake agents' reply folder. Task 2: the wave files (load, prefix) and
the coordinator's answers (parse_decision, check_decision), all pure functions. Task 3: the runner itself — start
ready tasks, merge passed work, check it on the wave branch, the ledger, the report and the verdict."""
import json, os, shutil, subprocess, sys, tempfile, time, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "mcp"))
sys.path.insert(0, HERE)
import _env  # noqa: E402,F401  (temp state folder and fake agents.sh before engine is imported)
import engine  # noqa: E402
import browser  # noqa: E402
import wave  # noqa: E402


def save(name, text):
    """Write a saved workflow into the test state folder, as a user would."""
    os.makedirs(engine.USER_WORKFLOWS, exist_ok=True)
    open(os.path.join(engine.USER_WORKFLOWS, name + ".yaml"), "w").write(text)


def wait_for_run(run_id, timeout=60):
    """The child engine is a process of its own: wait until it leaves starting/running, then give its state."""
    end = time.time() + timeout
    while time.time() < end:
        st = engine.run_state(run_id)
        if st.get("status") not in ("starting", "running"): return st
        time.sleep(0.05)
    raise AssertionError(f"run {run_id} is still running after {timeout}s")


class Base(unittest.TestCase):
    """A state folder and a worktrees folder of its own, the same ones for this process and for every engine process a
    test spawns (passed on through the environment)."""

    def setUp(self):
        engine.app_log()   # bind the log to the shared state before STATE is patched, as the other test files do
        self.tmp = tempfile.mkdtemp()
        self.state = os.path.join(self.tmp, "state"); os.makedirs(self.state, exist_ok=True)
        self.wts = os.path.join(self.tmp, "worktrees"); os.makedirs(self.wts, exist_ok=True)
        for name, val in (("STATE", self.state), ("RUNS", os.path.join(self.state, "runs")),
                          ("USER_WORKFLOWS", os.path.join(self.state, "workflows")), ("WORKTREES", self.wts)):
            p = mock.patch.object(engine, name, val); p.start(); self.addCleanup(p.stop)
        e = mock.patch.dict(os.environ, {"DELEGATE_STATE": self.state, "DELEGATE_WORKTREES": self.wts})
        e.start(); self.addCleanup(e.stop)
        shutil.rmtree(os.environ["FAKE_DIR"], ignore_errors=True); os.makedirs(os.environ["FAKE_DIR"])

    def repo(self, name="repo"):
        """A fresh git repo with one commit, so worktrees can be made in it."""
        d = os.path.join(self.tmp, name); os.makedirs(d)
        subprocess.run("git init -q && git -c user.name=t -c user.email=t@t commit -q --allow-empty -m init", shell=True, cwd=d, check=True)
        return d


class EngineSupport(Base):
    def test_child_with_own_worktree_branches_from_the_folder_it_starts_in(self):
        save("ws_child", "steps:\n - id: s\n   shell: 'true'\n")
        d = self.repo()
        wt = os.path.join(self.tmp, "wavewt")   # the wave's worktree: branch w, holding a.txt
        subprocess.run(["git", "worktree", "add", "-b", "w", wt], cwd=d, check=True, capture_output=True)
        open(os.path.join(wt, "a.txt"), "w").write("from the wave branch")
        subprocess.run(["git", "add", "a.txt"], cwd=wt, check=True, capture_output=True)
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "a"], cwd=wt, check=True, capture_output=True)
        r = engine.start_run("ws_child", {}, wt, title="wave w: task A",
                             parent={"run_id": "wave-parent", "step": "A", "depth": 1, "origin": d, "own_worktree": True})
        self.assertTrue(r.get("started"), r)
        st = wait_for_run(r["run_id"])
        self.assertEqual(st["status"], "passed", st.get("error"))
        self.assertEqual(st["parent"], "wave-parent"); self.assertEqual(st["parent_step"], "A")
        self.assertIsNotNone(st["worktree"]); self.assertTrue(st["branch"].startswith("delegate/"), st["branch"])
        self.assertEqual(os.path.realpath(st["dir"]), os.path.realpath(wt))   # it started in the wave's worktree, not the repo
        self.assertEqual(subprocess.run(["git", "show", f"{st['branch']}:a.txt"], cwd=d, capture_output=True, text=True).stdout.strip(),
                         "from the wave branch")

    def test_continue_task_reads_running_at_once(self):
        with mock.patch.object(engine, "_spawn", return_value=os.getpid()):   # no process runs: only what continue_task writes is read
            r = engine.start_task("do a thing", workdir=self.tmp)
            self.assertTrue(r.get("started"), r)
            rid = r["run_id"]
            engine._atomic(os.path.join(engine.RUNS, rid, "state.json"),
                           json.dumps({"run_id": rid, "status": "passed", "steps": [], "output": "the first turn"}))
            out = engine.continue_task(rid, "keep going")
            self.assertTrue(out.get("continued"), out)
            st = engine.run_state(rid)
        self.assertEqual(st["status"], "running", st)   # never the turn before: the previous turn's end was `passed`
        self.assertEqual(st["pid"], os.getpid())
        self.assertIsNone(st["ended"])

    def fake_reply(self, title, replies, fake):
        """One call to the fake agents.sh with that title, as an agent step makes it. Returns (stdout, stderr)."""
        prompt = os.path.join(self.tmp, "prompt.md"); open(prompt, "w").write("the prompt")
        env = {**os.environ, "FAKE_REPLY_DIR": replies, "FAKE_DIR": fake}
        r = subprocess.run([os.environ["AGENTS_SH"], "run", "-m", "flash", "-t", "ro", "-d", self.tmp, "-s", "ses", "-T", title, prompt],
                           capture_output=True, text=True, env=env)
        return r.stdout.strip(), r.stderr

    def test_fake_reply_dir(self):
        replies = os.path.join(self.tmp, "replies"); os.makedirs(replies)
        fake = os.path.join(self.tmp, "fake"); os.makedirs(fake)
        open(os.path.join(replies, "coordinator"), "w").write("first: restart the step")
        open(os.path.join(replies, "coordinator.2"), "w").write("second: drop the task")
        open(os.path.join(replies, "wave"), "w").write("the wave file's own reply")
        out, err = self.fake_reply("wave w: coordinator", replies, fake)
        self.assertEqual(out, "first: restart the step")            # first match in alphabetical order, not `wave`
        self.assertIn("cost_usd", err)                              # the cost line is still printed after the reply
        self.assertEqual(self.fake_reply("wave w: coordinator", replies, fake)[0], "second: drop the task")
        self.assertEqual(self.fake_reply("wave w: coordinator", replies, fake)[0], "first: restart the step")   # no .3 file: the plain one again
        self.assertEqual(self.fake_reply("plain title", replies, fake)[0], "out of plain title")   # no word matches: the usual answer


COORDINATOR_MD = """---
description: the test coordinator
model: sonnet
tier: sh
---
You choose what to do about a task that did not end merged. You never edit a file.
"""

TASK_A = """  - id: A
    title: Build A
    role: builder
    brief: Do A.
    files: [a.py]
    verify: [pytest -q]
"""


def wave_yaml(tasks=TASK_A, goal="Ship the thing", done_when="  - pytest -q\n", head=""):
    """A wave file's text: the fixed head, whatever the test adds, then the tasks."""
    return f"goal: {goal}\ndone_when:\n{done_when}{head}tasks:\n{tasks}"


class Plan(Base):
    """Origin folder with `.delegate/`, two saved test workflows (w1 with vars brief+verify, w2 with var task) and a
    test agents folder holding the coordinator, so `wave.load` has something real to check against."""

    PROJECT = "goal: The project\nroles:\n  builder: {workflow: w1}\n  tester: {workflow: w2, brief_var: task}\n"

    def setUp(self):
        super().setUp()
        self.origin = os.path.join(self.tmp, "proj")
        os.makedirs(os.path.join(self.origin, ".delegate", "waves"), exist_ok=True)
        self.agents = os.path.join(self.tmp, "agents"); os.makedirs(self.agents, exist_ok=True)
        a = mock.patch.object(engine, "AGENT_DIRS", (("test", self.agents),)); a.start(); self.addCleanup(a.stop)
        open(os.path.join(self.agents, "coordinator.md"), "w").write(COORDINATOR_MD)
        save("w1", "vars:\n  brief: null\n  verify: null\nsteps:\n  - id: s\n    shell: 'true'\n")
        save("w2", "vars:\n  task: null\nsteps:\n  - id: s\n    shell: 'true'\n")
        self.project(self.PROJECT)

    def project(self, text):
        open(os.path.join(self.origin, ".delegate", "project.yaml"), "w").write(text)

    def memory(self, text):
        open(os.path.join(self.origin, ".delegate", "memory.md"), "w").write(text)

    def skill(self, path, text):
        p = os.path.join(self.origin, path); os.makedirs(os.path.dirname(p), exist_ok=True); open(p, "w").write(text)

    def wavefile(self, text, name="w"):
        open(os.path.join(self.origin, ".delegate", "waves", name + ".yaml"), "w").write(text)

    def load(self, name="w"):
        return wave.load(self.origin, name)

    def refuse(self, *fragments):
        """`load` must raise one WaveError, and its joined message must hold each fragment."""
        with self.assertRaises(wave.WaveError) as cm:
            self.load()
        message = "\n".join(cm.exception.errors)
        for f in fragments:
            self.assertIn(f, message)
        return cm.exception


class Files(Plan):
    def test_defaults_applied(self):
        self.wavefile(wave_yaml())
        w = self.load()
        self.assertEqual(w["budget"], {"minutes": 120})
        self.assertEqual(w["parallel"], 3)
        self.assertEqual(w["coordinator"], {"agent": "coordinator", "model": "sonnet"})
        self.assertEqual(w["done_when"], ["pytest -q"])
        self.assertEqual(w["plan"], "")
        self.assertEqual(w["setup"], "")
        self.assertEqual(w["memory"], "")
        self.assertEqual(w["project_goal"], "The project")
        self.assertEqual(w["roles"]["builder"]["vars"], {})
        self.assertEqual(w["roles"]["builder"]["brief_var"], "brief")
        self.assertEqual(w["roles"]["tester"]["brief_var"], "task")
        self.assertEqual(w["tasks"][0]["title"], "Build A")
        self.assertEqual(w["tasks"][0]["depends_on"], [])
        self.assertEqual(w["tasks"][0]["role"], "builder")

    def test_roles_are_merged_over_the_project(self):
        self.wavefile(wave_yaml(head="roles:\n  builder: {vars: {brief: Be terse}}\n"))
        b = self.load()["roles"]["builder"]
        self.assertEqual(b["workflow"], "w1")                 # kept from project.yaml
        self.assertEqual(b["vars"], {"brief": "Be terse"})    # given by the wave
        self.assertEqual(b["brief_var"], "brief")

    def test_a_bad_wave_name(self):
        with self.assertRaises(wave.WaveError) as cm:
            wave.load(self.origin, "../w")
        self.assertIn("not a wave name", "\n".join(cm.exception.errors))

    def test_a_missing_wave_file(self):
        with self.assertRaises(wave.WaveError) as cm:
            self.load("99-nope")
        self.assertIn("99-nope.yaml", "\n".join(cm.exception.errors))

    def test_missing_goal(self):
        self.wavefile("done_when:\n  - pytest -q\ntasks:\n" + TASK_A)
        self.refuse("needs a `goal`")

    def test_missing_done_when(self):
        self.wavefile("goal: Ship it\ntasks:\n" + TASK_A)
        self.refuse("needs a `done_when`")

    def test_missing_tasks(self):
        self.wavefile("goal: Ship it\ndone_when: []\n")
        self.refuse("needs `tasks`")

    def test_unknown_key(self):
        self.wavefile(wave_yaml(head="colour: blue\n"))
        self.refuse("unknown key `colour`")
        self.wavefile(wave_yaml(head="budget: {money: 3}\n"))
        self.refuse("unknown key `money`")
        self.project("goal: P\nroles:\n  builder: {workflow: w1}\nname: hello\n")
        self.refuse("unknown key `name`")

    def test_a_number_out_of_range(self):
        self.wavefile(wave_yaml(head="parallel: 9\n"))
        self.refuse("`parallel` must be a number from 1 to 8")
        self.wavefile(wave_yaml(head="budget: {minutes: 481}\n"))
        self.refuse("budget `minutes`")

    def test_a_role_whose_workflow_is_not_saved(self):
        self.wavefile(wave_yaml(head="roles:\n  builder: {workflow: nobody}\n"))
        self.refuse("no workflow named 'nobody'")

    def test_a_role_var_the_workflow_does_not_declare(self):
        self.wavefile(wave_yaml(head="roles:\n  builder: {vars: {model: flash}}\n"))
        self.refuse("does not declare var 'model'")

    def test_a_role_brief_var_the_workflow_does_not_declare(self):
        self.wavefile(wave_yaml(head="roles:\n  builder: {brief_var: task}\n"))
        self.refuse("does not declare brief_var 'task'")

    def test_an_unknown_coordinator_agent(self):
        self.wavefile(wave_yaml(head="coordinator: {agent: nobody}\n"))
        self.refuse("unknown coordinator agent 'nobody'")

    def test_files_are_read_from_disk_when_not_committed(self):
        self.skill(".delegate/skills/e2e.md", "Walk the checkout as a person would.")
        self.wavefile(wave_yaml(head="roles:\n  builder: {skills: [.delegate/skills/e2e.md]}\n"))
        self.memory("Run pytest with -q; the flaky test is tests/test_slow.py.")
        w = self.load()          # nothing here was committed, and the origin is not even a git repo
        self.assertEqual(w["tasks"][0]["brief"], "Do A.")
        self.assertIn("flaky", w["memory"])
        self.assertIn("as a person would", w["roles"]["builder"]["skills_text"])

    def test_prefix_is_fixed_and_holds_goal_checks_and_memory(self):
        self.wavefile(wave_yaml())
        self.memory("Mistake: do not run the whole suite first.")
        first = wave.prefix(self.load())
        self.assertEqual(first, wave.prefix(self.load()))        # identical for two loads of the same files
        for frag in ("Project goal: The project", "Wave goal: Ship the thing", "pytest -q",
                     "do not run the whole suite", "Do not commit", "builder"):
            self.assertIn(frag, first)
        self.memory("Mistake: do not run the whole suite first.\nAnd: use -q.")
        self.assertNotEqual(first, wave.prefix(self.load()))


class Tasks(Plan):
    def test_a_task_needs_a_brief(self):
        self.wavefile(wave_yaml("  - id: A\n    role: builder\n    files: [a.py]\n    verify: [pytest -q]\n"))
        self.refuse("task 'A': needs a `brief`")

    def test_a_task_needs_files(self):
        self.wavefile(wave_yaml("  - id: A\n    role: builder\n    brief: Do A.\n    verify: [pytest -q]\n"))
        self.refuse("task 'A': needs `files`")

    def test_a_task_needs_verify(self):
        self.wavefile(wave_yaml("  - id: A\n    role: builder\n    brief: Do A.\n    files: [a.py]\n"))
        self.refuse("task 'A': needs `verify`")

    def test_an_unknown_task_key(self):
        self.wavefile(wave_yaml(TASK_A + "    colour: blue\n"))
        self.refuse("task 'A': unknown key `colour`")

    def test_a_task_id_used_twice(self):
        self.wavefile(wave_yaml(TASK_A + TASK_A))
        self.refuse("task 'A': id used twice")

    def test_a_task_id_badly_formed(self):
        self.wavefile(wave_yaml("  - id: 'A B'\n    role: builder\n    brief: Do A.\n    files: [a.py]\n    verify: [pytest]\n"))
        self.refuse("`id` is required")

    def test_an_unknown_role(self):
        self.wavefile(wave_yaml(TASK_A.replace("role: builder", "role: nobody")))
        self.refuse("task 'A': unknown role 'nobody'")

    def test_depends_on_names_no_task(self):
        self.wavefile(wave_yaml(TASK_A + "    depends_on: [Z]\n"))
        self.refuse("task 'A': depends_on 'Z' is not a task")

    def test_depends_on_makes_a_circle(self):
        other = "  - id: B\n    title: B\n    role: builder\n    brief: Do B.\n    files: [b.py]\n    verify: [pytest -q]\n"
        self.wavefile(wave_yaml(TASK_A + "    depends_on: [B]\n" + other + "    depends_on: [A]\n"))
        self.refuse("task 'A': depends_on makes a circle", "task 'B': depends_on makes a circle")

    def test_two_tasks_may_not_share_a_file(self):
        other = "  - id: B\n    title: B\n    role: builder\n    brief: Do B.\n    files: [a.py]\n    verify: [pytest -q]\n"
        self.wavefile(wave_yaml(TASK_A + other))
        err = self.refuse("both list 'a.py'")
        self.assertIn("task 'A'", "\n".join(err.errors)); self.assertIn("task 'B'", "\n".join(err.errors))

    def test_a_line_range_is_the_same_file(self):
        other = "  - id: B\n    title: B\n    role: builder\n    brief: Do B.\n    files: [a.py:10-20]\n    verify: [pytest -q]\n"
        self.wavefile(wave_yaml(TASK_A + other))
        self.refuse("both list 'a.py'")

    def test_sharing_a_file_through_a_third_task_is_fine(self):
        b = "  - id: B\n    title: B\n    role: builder\n    brief: Do B.\n    files: [b.py]\n    verify: [pytest -q]\n    depends_on: [A]\n"
        c = "  - id: C\n    title: C\n    role: builder\n    brief: Do C.\n    files: [a.py]\n    verify: [pytest -q]\n    depends_on: [B]\n"
        self.wavefile(wave_yaml(TASK_A + b + c))     # C depends on A through B, so the shared a.py is allowed
        self.assertEqual([t["id"] for t in self.load()["tasks"]], ["A", "B", "C"])

    def test_ready_and_blocked(self):
        tasks = [{"id": "A", "depends_on": []}, {"id": "B", "depends_on": ["A"]}, {"id": "C", "depends_on": ["B"]}]
        self.assertEqual(wave.ready(tasks, {}), ["A"])                       # a task with no entry has not started
        self.assertEqual(wave.blocked(tasks, {}), [])
        self.assertEqual(wave.ready(tasks, {"A": {"state": "merged"}}), ["B"])
        self.assertEqual(wave.ready(tasks, {"A": {"state": "failed"}}), [])
        self.assertEqual(wave.blocked(tasks, {"A": {"state": "failed"}}), ["B"])
        self.assertEqual(wave.blocked(tasks, {"A": {"state": "merged"}, "B": {"state": "dropped"}}), ["C"])
        self.assertEqual(wave.ready(tasks, {"A": {"state": "merged"}, "B": {"state": "running"}, "C": {"state": "waiting"}}), [])
        self.assertEqual(wave.ready(tasks, {"A": {"state": "merged"}, "B": {"state": "merged"},
                                            "C": {"state": "not started (budget)"}}), [])


class Decisions(Plan):
    def test_parse_decision_with_prose_around_the_block(self):
        d = wave.parse_decision('The checks failed on the import.\n\n```json\n'
                                '{"action": "restart", "step": "write", "note": "import the module", '
                                '"why": "the checks failed on the import"}\n```\nThat is all.\n')
        self.assertEqual(d, {"action": "restart", "step": "write", "note": "import the module",
                             "why": "the checks failed on the import"})

    def test_parse_decision_takes_the_last_block(self):
        reply = ('```json\n{"action": "drop", "why": "first"}\n```\nand on second thought\n'
                 '```json\n{"action": "redo", "why": "second"}\n```')
        self.assertEqual(wave.parse_decision(reply)["action"], "redo")

    def test_parse_decision_without_a_block(self):
        with self.assertRaises(wave.WaveError) as cm:
            wave.parse_decision("Restart step write, I think.")
        self.assertIn("no json block", "\n".join(cm.exception.errors))

    def test_parse_decision_with_an_unknown_action(self):
        with self.assertRaises(wave.WaveError) as cm:
            wave.parse_decision('```json\n{"action": "skip", "why": "because"}\n```')
        self.assertIn("`action` must be one of", "\n".join(cm.exception.errors))

    def test_parse_decision_needs_a_why(self):
        with self.assertRaises(wave.WaveError) as cm:
            wave.parse_decision('```json\n{"action": "drop"}\n```')
        self.assertIn("`why` is required", "\n".join(cm.exception.errors))

    def test_parse_decision_restart_needs_a_step_and_architect_needs_a_question(self):
        with self.assertRaises(wave.WaveError) as cm:
            wave.parse_decision('```json\n{"action": "restart", "why": "because"}\n```')
        self.assertIn("`step`", "\n".join(cm.exception.errors))
        with self.assertRaises(wave.WaveError) as cm:
            wave.parse_decision('```json\n{"action": "architect", "why": "because"}\n```')
        self.assertIn("`question`", "\n".join(cm.exception.errors))

    def test_check_decision_rules(self):
        steps = ["write", "checks", "review"]
        restart = {"action": "restart", "step": "write", "why": "the writer stopped early"}
        self.assertIsNone(wave.check_decision(restart, "failed", steps))
        self.assertIsNone(wave.check_decision(restart, "not approved", steps))
        self.assertIn("restart", wave.check_decision(restart, "conflict", steps))
        self.assertIn("restart", wave.check_decision(restart, "verify", steps))
        self.assertIn("not a step", wave.check_decision({**restart, "step": "build"}, "failed", steps))
        accept = {"action": "accept", "why": "the reviewer was wrong"}
        self.assertIsNone(wave.check_decision(accept, "not approved", steps))
        self.assertIn("accept", wave.check_decision(accept, "failed", steps))
        for what in ("failed", "not approved", "conflict", "verify", "no changes"):
            self.assertIsNone(wave.check_decision({"action": "redo", "why": "w"}, what, steps))
            self.assertIsNone(wave.check_decision({"action": "drop", "why": "w"}, what, steps))
            self.assertIsNone(wave.check_decision({"action": "architect", "question": "which one?", "why": "w"}, what, steps))


def shell_role(lines):
    """A saved workflow whose one shell step runs `lines`, so a task writes the files its brief names; it declares the
    `brief` and `verify` vars the runner fills."""
    text = "vars:\n  brief: null\n  verify: null\nsteps:\n  - id: w\n    shell: |\n"
    return text + "".join("      " + l + "\n" for l in lines)


def task_yaml(tid, role, files, verify, title=None, brief="Do it.", depends=None):
    out = [f"  - id: {tid}", f"    title: {title or tid}", f"    role: {role}",
           f"    brief: {brief}", f"    files: [{', '.join(files)}]", f"    verify: [{', '.join(verify)}]"]
    if depends:
        out.append(f"    depends_on: [{', '.join(depends)}]")
    return "\n".join(out) + "\n"


class Runs(Base):
    """The runner itself: a temp repo whose wave worktree is on branch `wave/w`, roles that are saved shell workflows
    writing the files their briefs name, and a wave file under `.delegate/` in the repo."""

    def setUp(self):
        super().setUp()
        self.origin = self.repo()
        os.makedirs(os.path.join(self.origin, ".delegate", "waves"), exist_ok=True)
        self.agents = os.path.join(self.tmp, "agents"); os.makedirs(self.agents, exist_ok=True)
        a = mock.patch.object(engine, "AGENT_DIRS", (("test", self.agents),)); a.start(); self.addCleanup(a.stop)
        open(os.path.join(self.agents, "coordinator.md"), "w").write(COORDINATOR_MD)
        p = mock.patch.object(engine, "CHILD_POLL", 0.02); p.start(); self.addCleanup(p.stop)
        browser.install_helpers()   # once here: two runs in a fresh state would race on the shared browser workspace file
        open(os.path.join(self.origin, ".gitignore"), "w").write("setup.log\n")
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(git + ["add", ".gitignore"], cwd=self.origin, check=True, capture_output=True)
        subprocess.run(git + ["commit", "-q", "-m", "gitignore"], cwd=self.origin, check=True, capture_output=True)
        self.wt = os.path.join(self.tmp, "wavewt")
        subprocess.run(["git", "worktree", "add", "-b", "wave/w", self.wt], cwd=self.origin, check=True, capture_output=True)
        open(os.path.join(self.origin, ".delegate", "project.yaml"), "w").write("goal: The project\n")

    def role(self, name, *lines):
        save(name, shell_role(lines))

    def wavefile(self, text):
        open(os.path.join(self.origin, ".delegate", "waves", "w.yaml"), "w").write(text)

    def wave_with(self, tasks, roles, done_when="[]", parallel=2, setup=None, budget=None):
        head = f"goal: Ship it\ndone_when: {done_when}\nparallel: {parallel}\n"
        if budget is not None:
            head += f"budget: {budget}\n"
        if setup is not None:
            head += f"setup: '{setup}'\n"
        head += "roles:\n" + "".join(f"  {n}: {{workflow: {wf}}}\n" for n, wf in roles.items())
        self.wavefile(head + "tasks:\n" + tasks)

    def run_wave(self, **kw):
        return wave.Runner(self.origin, "w", self.wt, "wave-run", **kw).run()

    def ledger(self):
        return json.load(open(os.path.join(self.origin, ".delegate", "waves", "w.ledger.json")))["tasks"]

    def runstate(self, tid):
        return engine.run_state(self.ledger()[tid]["run_id"])

    def rev(self):
        return subprocess.run(["git", "rev-parse", "wave/w"], cwd=self.origin, capture_output=True, text=True).stdout.strip()

    def branch(self, path):
        return subprocess.run(["git", "show", "wave/w:" + path], cwd=self.origin, capture_output=True, text=True).stdout

    def show(self, ref, path):
        return subprocess.run(["git", "show", f"{ref}:{path}"], cwd=self.origin, capture_output=True, text=True).stdout

    def test_two_independent_tasks_overlap_and_both_merge(self):
        self.role("wa", "sleep 0.5", "echo a > a.txt")
        self.role("wb", "sleep 0.5", "echo b > b.txt")
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f a.txt"]) +
                       task_yaml("B", "drawer", ["b.txt"], ["test -f b.txt"]),
                       {"builder": "wa", "drawer": "wb"}, parallel=2)
        out = self.run_wave()
        self.assertTrue(out.startswith("WAVE: DONE"), out)
        led = self.ledger()
        self.assertEqual(led["A"]["state"], "merged"); self.assertEqual(led["B"]["state"], "merged")
        a, b = self.runstate("A"), self.runstate("B")
        self.assertLess(a["started"], b["ended"]); self.assertLess(b["started"], a["ended"])   # they overlapped
        self.assertEqual(self.branch("a.txt").strip(), "a"); self.assertEqual(self.branch("b.txt").strip(), "b")
        self.assertTrue(os.path.isfile(os.path.join(self.origin, ".delegate", "waves", "w.md")))

    def test_a_dependency_waits_for_its_task_to_merge(self):
        self.role("wa", "echo a > a.txt")
        self.role("wb", "test -f a.txt && echo b > b.txt")   # only works if it branched after A merged
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f a.txt"]) +
                       task_yaml("B", "drawer", ["b.txt"], ["test -f b.txt"], depends=["A"]),
                       {"builder": "wa", "drawer": "wb"}, parallel=2)
        out = self.run_wave()
        self.assertTrue(out.startswith("WAVE: DONE"), out)
        self.assertLessEqual(self.runstate("A")["ended"], self.runstate("B")["started"])

    def test_parallel_one_never_overlaps(self):
        self.role("wa", "sleep 0.3", "echo a > a.txt")
        self.role("wb", "sleep 0.3", "echo b > b.txt")
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f a.txt"]) +
                       task_yaml("B", "drawer", ["b.txt"], ["test -f b.txt"]),
                       {"builder": "wa", "drawer": "wb"}, parallel=1)
        out = self.run_wave()
        self.assertTrue(out.startswith("WAVE: DONE"), out)
        a, b = self.runstate("A"), self.runstate("B")
        self.assertTrue(a["ended"] <= b["started"] or b["ended"] <= a["started"], (a, b))

    def test_a_failed_run_fails_its_dependent(self):
        self.role("wa", "exit 1")
        self.role("wb", "echo b > b.txt")
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f a.txt"]) +
                       task_yaml("B", "drawer", ["b.txt"], ["test -f b.txt"], depends=["A"]),
                       {"builder": "wa", "drawer": "wb"})
        out = self.run_wave()
        self.assertTrue(out.startswith("WAVE: PARTLY DONE"), out)
        led = self.ledger()
        self.assertEqual(led["A"]["state"], "failed")
        self.assertEqual(led["B"]["state"], "dropped")
        self.assertIn("A", led["B"]["why"])

    def test_a_conflict_is_undone_and_leaves_the_wave_branch_alone(self):
        self.role("wa", "sleep 0.3", "echo A > c.txt")
        self.role("wb", "sleep 0.1", "echo B > c.txt")     # both add the same file: the second merge conflicts
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f c.txt"]) +
                       task_yaml("B", "drawer", ["b.txt"], ["test -f c.txt"]),
                       {"builder": "wa", "drawer": "wb"}, parallel=2)
        out = self.run_wave()
        self.assertTrue(out.startswith("WAVE: PARTLY DONE"), out)
        led = self.ledger()
        states = {led["A"]["state"], led["B"]["state"]}
        self.assertEqual(states, {"merged", "failed"})
        loser = "A" if led["A"]["state"] == "failed" else "B"
        self.assertEqual(led[loser]["why"], "conflict")
        winner = "A" if led["A"]["state"] == "merged" else "B"
        self.assertEqual(self.branch("c.txt").strip(), winner)   # the conflict left the winner's file, not both

    def test_checks_failing_after_the_merge_undo_it(self):
        self.role("wa", "echo a > a.txt")
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f nope.txt"]), {"builder": "wa"})
        before = self.rev()
        out = self.run_wave()
        self.assertTrue(out.startswith("WAVE: PARTLY DONE"), out)
        self.assertEqual(self.ledger()["A"]["state"], "failed")
        self.assertEqual(self.ledger()["A"]["why"], "verify")
        self.assertEqual(self.rev(), before)                 # the merge was undone
        self.assertEqual(self.branch("a.txt"), "")

    def test_no_changes(self):
        self.role("wa", "true")
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f a.txt"]), {"builder": "wa"})
        before = self.rev()
        out = self.run_wave()
        self.assertTrue(out.startswith("WAVE: PARTLY DONE"), out)
        self.assertEqual(self.ledger()["A"]["state"], "failed")
        self.assertEqual(self.ledger()["A"]["why"], "no changes")
        self.assertEqual(self.rev(), before)

    def test_a_check_that_times_out_fails(self):
        self.role("wa", "echo a > a.txt")
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["sleep 999"]), {"builder": "wa"})
        with mock.patch.object(wave.Runner, "check_timeout", 1):
            out = self.run_wave()
        self.assertTrue(out.startswith("WAVE: PARTLY DONE"), out)
        self.assertEqual(self.ledger()["A"]["state"], "failed")
        self.assertEqual(self.ledger()["A"]["why"], "verify")

    def test_done_when_failing_gives_partly_done(self):
        self.role("wa", "echo a > a.txt")
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f a.txt"]), {"builder": "wa"},
                       done_when='["test -f missing.txt"]')
        out = self.run_wave()
        self.assertTrue(out.startswith("WAVE: PARTLY DONE"), out)
        self.assertEqual(self.ledger()["A"]["state"], "merged")
        self.assertIn("failed", out)

    def test_every_brief_starts_with_the_prefix_and_gets_the_checks(self):
        self.role("wa", "echo a > a.txt")
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f a.txt"]), {"builder": "wa"})
        self.run_wave()
        plan = wave.load(self.origin, "w")
        rid = self.ledger()["A"]["run_id"]
        req = json.load(open(os.path.join(engine.RUNS, rid, "request.json")))
        self.assertTrue(req["vars"]["brief"].startswith(wave.prefix(plan)), req["vars"]["brief"])
        self.assertEqual(req["vars"]["verify"], "test -f a.txt")

    def test_setup_runs_once_before_the_first_task(self):
        self.role("wa", "echo a > a.txt")
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f a.txt"]), {"builder": "wa"},
                       setup="echo setup >> setup.log")
        out = self.run_wave()
        self.assertTrue(out.startswith("WAVE: DONE"), out)
        self.assertEqual(open(os.path.join(self.wt, "setup.log")).read(), "setup\n")

    def test_a_failing_setup_fails_the_wave(self):
        self.role("wa", "echo a > a.txt")
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f a.txt"]), {"builder": "wa"}, setup="exit 1")
        out = self.run_wave()
        self.assertTrue(out.startswith("WAVE: FAILED (setup)"), out)


def decision(action, **kw):
    """A coordinator reply: one or two sentences and one json block, as the real one would write it (task 4)."""
    d = {"action": action, "why": kw.pop("why", "it is the cheapest answer that can work")}
    d.update(kw)
    return "Here is what I would do.\n\n```json\n" + json.dumps(d) + "\n```\n"


class Replies:
    """An `ask`: gives its replies in order (the last one again after that) and keeps every message it was given."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.messages = []

    def __call__(self, text):
        self.messages.append(text)
        return self.replies[min(len(self.messages) - 1, len(self.replies) - 1)]


def restart_request(runs, run_id):
    """The resume request the engine read for a run: the event it logs when it applies `resume.json`."""
    for line in open(os.path.join(runs, run_id, "events.jsonl")):
        rec = json.loads(line)
        if rec.get("event") == "run.restart" and rec.get("request"):
            return rec["request"]
    raise AssertionError(f"no restart request in run {run_id}")


# A workflow whose reviewer never approves: a shell step writes the file, then a loop of one round whose `until`
# never matches, so the run ends `no match …` — the case the coordinator answers with `accept`.
NEVER_APPROVED = """vars:
  brief: null
  verify: null
steps:
  - id: w
    shell: |
      echo a > a.txt
  - id: l
    loop: {}
    max: 1
    until: {step: c, matches: 'APPROVED'}
    steps:
      - id: r
        shell: |
          echo not yet
      - id: c
        shell: |
          echo reviewed
"""


class Decides(Runs):
    """Task 4: the coordinator. Tests hand `Runner` an `ask` that returns canned replies, so no agent is started; the
    task runs themselves are the saved shell workflows of the `Runs` tests."""

    def test_a_wave_where_everything_passes_never_asks(self):
        self.role("wa", "echo a > a.txt")
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f a.txt"]), {"builder": "wa"})
        ask = Replies(decision("drop"))
        out = self.run_wave(ask=ask)
        self.assertTrue(out.startswith("WAVE: DONE"), out)
        self.assertEqual(ask.messages, [])                 # nothing went wrong: no coordinator token was spent

    def test_a_run_that_fails_once_is_restarted_with_a_note_and_then_passes(self):
        self.role("wa", "n=$(cat n 2>/dev/null || echo 0)", "n=$((n+1))", "echo $n > n",
                  '[ "$n" -gt 1 ] && echo a > a.txt', '[ "$n" -gt 1 ]')
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f a.txt"]), {"builder": "wa"})
        ask = Replies(decision("restart", step="w", note="the file was never written"))
        out = self.run_wave(ask=ask)
        self.assertTrue(out.startswith("WAVE: DONE"), out)
        led = self.ledger()["A"]
        self.assertEqual(led["state"], "merged")
        self.assertEqual(len(led["decisions"]), 1)
        self.assertEqual(led["decisions"][0]["action"], "restart")
        req = restart_request(engine.RUNS, led["run_id"])
        self.assertEqual(req["rounds"], 1)                 # the coordinator's restart granted one round
        self.assertIn("never written", req["notes"]["w"])

    def test_redo_starts_a_second_run_from_the_wave_branch_with_the_note(self):
        self.role("wa", "sleep 0.3", "echo A > c.txt")
        self.role("wb", "sleep 0.1", "echo B > c.txt")     # both add c.txt: whoever merges second conflicts
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f c.txt"]) +
                       task_yaml("B", "drawer", ["b.txt"], ["test -f c.txt"]),
                       {"builder": "wa", "drawer": "wb"}, parallel=2)
        ask = Replies(decision("redo", note="the other task owns c.txt now"))
        out = self.run_wave(ask=ask)
        self.assertTrue(out.startswith("WAVE: DONE"), out)
        led = self.ledger()
        loser = "A" if led["A"]["decisions"] else "B"
        self.assertEqual(led[loser]["decisions"][0]["what"], "conflict")
        self.assertEqual(led[loser]["runs"], 2)            # a second run, from the wave branch as it is now
        self.assertEqual(led[loser]["state"], "merged")
        rid = led[loser]["run_id"]
        brief = json.load(open(os.path.join(engine.RUNS, rid, "request.json")))["vars"]["brief"]
        self.assertTrue(brief.rstrip().endswith("the other task owns c.txt now"), brief[-200:])
        winner = "A" if loser == "B" else "B"
        branch = engine.run_state(rid)["branch"]
        # the branch was created from the wave branch as it was after the redo (one run commit sits on top of it)
        self.assertEqual(self.show(branch + "^", "c.txt").strip(), winner)

    def test_accept_merges_when_the_checks_pass(self):
        save("wloop", NEVER_APPROVED)
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f a.txt"]), {"builder": "wloop"})
        ask = Replies(decision("accept", why="the reviewer was too strict"))
        out = self.run_wave(ask=ask)
        self.assertTrue(out.startswith("WAVE: DONE"), out)
        led = self.ledger()["A"]
        self.assertEqual(led["state"], "merged")
        self.assertEqual(led["decisions"][0]["action"], "accept")
        self.assertEqual(self.branch("a.txt").strip(), "a")   # the accepted work is merged and checked like any passed run

    def test_accept_of_work_whose_checks_then_fail_undoes_the_merge(self):
        save("wloop", NEVER_APPROVED)
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f nope.txt"]), {"builder": "wloop"})
        before = self.rev()
        ask = Replies(decision("accept", why="the reviewer was too strict"), decision("drop", why="give it up"))
        out = self.run_wave(ask=ask)
        self.assertEqual(self.rev(), before)               # the merge was undone, the wave branch is unchanged
        self.assertEqual(self.branch("a.txt"), "")
        self.assertNotEqual(self.ledger()["A"]["state"], "merged")

    def test_drop_drops_the_dependents(self):
        self.role("wa", "exit 1")
        self.role("wb", "echo b > b.txt")
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f a.txt"]) +
                       task_yaml("B", "drawer", ["b.txt"], ["test -f b.txt"], depends=["A"]),
                       {"builder": "wa", "drawer": "wb"})
        ask = Replies(decision("drop", why="the thing it builds is gone"))
        out = self.run_wave(ask=ask)
        self.assertTrue(out.startswith("WAVE: PARTLY DONE"), out)
        led = self.ledger()
        self.assertEqual(led["A"]["state"], "dropped")
        self.assertEqual(led["B"]["state"], "dropped")
        self.assertIn("A", led["B"]["why"])

    def test_architect_gives_the_verdict_and_leaves_a_running_task_to_finish(self):
        self.role("wa", "sleep 0.4", "echo a > a.txt")
        self.role("wb", "exit 1")
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f a.txt"]) +
                       task_yaml("B", "drawer", ["b.txt"], ["test -f b.txt"]) +
                       task_yaml("C", "tester", ["c.txt"], ["test -f c.txt"]),
                       {"builder": "wa", "drawer": "wb", "tester": "wa"}, parallel=2)
        ask = Replies(decision("architect", question="Which of the two should own b.txt?"))
        out = self.run_wave(ask=ask)
        self.assertTrue(out.startswith("WAVE: NEEDS ARCHITECT"), out)
        self.assertIn("Which of the two should own b.txt?", out.splitlines()[1])   # the question is the second line
        self.assertEqual(len(ask.messages), 1)             # nothing else was asked
        led = self.ledger()
        self.assertEqual(led["A"]["state"], "merged")      # a running task was left to end and merged
        self.assertEqual(led["B"]["state"], "failed")
        self.assertEqual(led["C"]["state"], "not started (architect)")

    def test_the_third_case_fails_without_asking(self):
        self.role("wa", "exit 1")
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f a.txt"]), {"builder": "wa"})
        ask = Replies(decision("restart", step="w", note="try again"))
        out = self.run_wave(ask=ask)
        self.assertTrue(out.startswith("WAVE: PARTLY DONE"), out)
        self.assertEqual(len(ask.messages), 2)
        led = self.ledger()["A"]
        self.assertEqual(len(led["decisions"]), 2)
        self.assertEqual(led["state"], "failed")

    def test_a_refused_reply_is_asked_again_and_a_second_refusal_becomes_architect(self):
        self.role("wa", "exit 1")
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f a.txt"]), {"builder": "wa"})
        ask = Replies("Restart step w, I think.", "I would restart it.")
        out = self.run_wave(ask=ask)
        self.assertTrue(out.startswith("WAVE: NEEDS ARCHITECT"), out)
        self.assertEqual(len(ask.messages), 2)
        self.assertIn("Your reply was refused", ask.messages[1])     # the reason was sent back
        self.assertIn("no usable decision for task A", out)
        self.assertEqual(len(self.ledger()["A"]["decisions"]), 1)    # one decision, recorded

    def test_a_task_whose_run_never_starts_still_gives_a_verdict(self):
        self.role("wa", "echo a > a.txt")
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f a.txt"]), {"builder": "wa"})
        ask = Replies(decision("drop", why="the run cannot be started at all"))
        with mock.patch.object(engine, "start_run", return_value={"started": False, "errors": ["no branch 'x'"]}):
            out = self.run_wave(ask=ask)                 # the run id is still None when the coordinator is asked
        self.assertTrue(out.startswith("WAVE: PARTLY DONE"), out)   # a verdict line first, not a traceback
        led = self.ledger()["A"]
        self.assertIsNone(led["run_id"])
        self.assertEqual(led["state"], "dropped")
        self.assertIn("What happened: the task's run failed", ask.messages[0])

    def test_the_message_starts_with_the_prefix_and_names_the_decisions_left(self):
        self.role("wa", "exit 1")
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f a.txt"]), {"builder": "wa"},
                       done_when='["test -f a.txt"]')
        ask = Replies(decision("drop", why="nothing to do"))
        self.run_wave(ask=ask)
        plan = wave.load(self.origin, "w")
        msg = ask.messages[0]
        self.assertTrue(msg.startswith(wave.prefix(plan)), msg[:200])
        self.assertIn("What happened:", msg)
        self.assertIn("Decisions left for this task: 2 of 2", msg)
        self.assertIn("Budget left:", msg)
        for frag in ('"action": "restart"', '"action": "redo"', '"action": "accept"',
                     '"action": "drop"', '"action": "architect"'):
            self.assertIn(frag, msg)


class Budget(Runs):
    """Task 5: the budget and time limits, and a wave that goes on from its own ledger. Exact numbers come from a
    patched `Runner.spent`, so no test here waits on a real agent's spend."""

    def spent_at(self, **kw):
        """Patch `Runner.spent`: the numbers a wave would see (0 for everything the test does not name)."""
        s = {"minutes": 0.0, "tokens": 0, "usd": 0.0, "quota_pct": 0.0}
        s.update(kw)
        p = mock.patch.object(wave.Runner, "spent", lambda self: dict(s))
        p.start(); self.addCleanup(p.stop)

    def test_spent_sums_the_run_states(self):
        r = wave.Runner(self.origin, "w", self.wt, "wave-run")
        r.started = time.time() - 120          # this wave run started two minutes ago
        r.task_runs = ["r1", "r2"]
        r.coordinator_run_id = "r3"
        states = {"r1": {"tokens": 100, "cost_usd": 0.5, "quota_pct": 1.5},
                  "r2": {"tokens": 50, "cost_usd": 0.25, "quota_pct": 2.0},
                  "r3": {"tokens": 10, "cost_usd": 0.1, "quota_pct": 0.5}}
        with mock.patch.object(engine, "run_state", lambda rid: states[rid]):
            s = r.spent()
        self.assertEqual(s["tokens"], 160)     # every task run of this run, and the coordinator's run
        self.assertAlmostEqual(s["usd"], 0.85, places=4)
        self.assertAlmostEqual(s["quota_pct"], 4.0, places=3)
        self.assertGreaterEqual(s["minutes"], 1.9)

    def test_crossing_80_percent_warns_once_and_the_next_message_says_so(self):
        self.role("wa", "exit 1")
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f a.txt"]), {"builder": "wa"},
                       budget="{tokens: 100}")
        self.spent_at(tokens=90)
        ask = Replies(decision("drop", why="nothing else can work"))
        out = self.run_wave(ask=ask)
        self.assertEqual(out.count("Budget warning"), 1)      # one warn line, not one for every look
        self.assertIn("90%", out)
        self.assertIn("Budget warning", ask.messages[0])      # and the next coordinator message carries it

    def test_crossing_100_percent_of_tokens_stops_the_running_task(self):
        self.role("wa", "sleep 5", "echo a > a.txt")
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f a.txt"]) +
                       task_yaml("B", "drawer", ["b.txt"], ["test -f b.txt"]),
                       {"builder": "wa", "drawer": "wa"}, parallel=1, budget="{tokens: 1000}")
        calls = {"n": 0}

        def spent(_self):
            calls["n"] += 1
            return {"minutes": 0.0, "tokens": 5000 if calls["n"] > 1 else 0, "usd": 0.0, "quota_pct": 0.0}

        p = mock.patch.object(wave.Runner, "spent", spent); p.start(); self.addCleanup(p.stop)
        t0 = time.time()
        out = self.run_wave()
        self.assertLess(time.time() - t0, 15)                 # the sleeping task was stopped, not waited out
        self.assertTrue(out.startswith("WAVE: STOPPED (budget)"), out)
        self.assertIn("tokens", out.splitlines()[1])          # the second line names the limit that was passed
        led = self.ledger()
        self.assertEqual(led["B"]["state"], "not started (budget)")
        self.assertIn("stopped", led["A"]["why"])
        self.assertNotEqual(led["A"]["state"], "merged")
        self.assertTrue(os.path.isfile(os.path.join(self.origin, ".delegate", "waves", "w.md")))   # report still written

    def test_minutes_over_the_limit_stops_for_time(self):
        self.role("wa", "echo a > a.txt")
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f a.txt"]), {"builder": "wa"})
        self.spent_at(minutes=999)
        out = self.run_wave()
        self.assertTrue(out.startswith("WAVE: STOPPED (time)"), out)
        self.assertIn("minutes", out.splitlines()[1])
        self.assertEqual(self.ledger()["A"]["state"], "not started (time)")

    def test_a_limit_the_file_does_not_give_is_never_checked(self):
        self.role("wa", "echo a > a.txt")
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f a.txt"]), {"builder": "wa"},
                       budget="{tokens: 1000}")
        self.spent_at(tokens=10, usd=999.0, quota_pct=999.0)
        out = self.run_wave()
        self.assertTrue(out.startswith("WAVE: DONE"), out)     # usd and quota_pct are not limits of this wave

    def test_a_second_run_goes_on_with_what_was_not_merged(self):
        self.role("wa", "echo a > a.txt")
        self.role("wb", "echo b > b.txt")
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f a.txt"]), {"builder": "wa"})
        self.assertTrue(self.run_wave().startswith("WAVE: DONE"))
        first = self.ledger()["A"]
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f a.txt"]) +
                       task_yaml("B", "drawer", ["b.txt"], ["test -f b.txt"]),
                       {"builder": "wa", "drawer": "wb"})
        out = self.run_wave()
        self.assertTrue(out.startswith("WAVE: DONE"), out)
        led = self.ledger()
        self.assertEqual(led["A"]["run_id"], first["run_id"])  # A stayed merged and was not run again
        self.assertEqual(led["A"]["runs"], first["runs"])
        self.assertEqual(led["B"]["state"], "merged")          # a task added to the file is picked up
        self.assertEqual(self.branch("a.txt").strip(), "a")    # the same branch, still holding A's work
        self.assertEqual(self.branch("b.txt").strip(), "b")
        self.assertIn("earlier runs", out)                     # the report shows both runs' numbers

    def test_a_second_run_gives_a_task_its_decisions_back(self):
        self.role("wa", "exit 1")
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f a.txt"]), {"builder": "wa"})
        ask = Replies(decision("drop", why="nothing else can work"))
        self.assertTrue(self.run_wave(ask=ask).startswith("WAVE: PARTLY DONE"))
        self.assertEqual(len(self.ledger()["A"]["decisions"]), 1)
        ask2 = Replies(decision("drop", why="still nothing else can work"))
        self.run_wave(ask=ask2)
        self.assertEqual(len(ask2.messages), 1)                # asked again: this run's decisions counted from zero
        self.assertEqual(self.ledger()["A"]["state"], "dropped")


class Wave(Runs):
    """Task 6: `wave.main()` — the `work` step of the `wave` workflow, for real: the task runs are real child runs
    (as in `Runs`), and the coordinator is a real task run too, through `fake_agents.sh`. `FAKE_REPLY_DIR` holds
    `coordinator` reply files (see `fake_agents.sh`), `FAKE_FAIL_STEP` can make its agent call itself fail."""

    def main_wave(self, **extra_env):
        """Run `wave.main()` from the wave worktree, with `RUN_ORIGIN`, `RUN_ID` and `VAR_wave` set as the `wave`
        workflow's `work` step would set them. Returns what it printed."""
        before = os.getcwd()
        os.chdir(self.wt)
        self.addCleanup(os.chdir, before)
        env = {"VAR_wave": "w", "RUN_ID": "wave-run", "RUN_ORIGIN": self.origin, **extra_env}
        with mock.patch.dict(os.environ, env):
            with mock.patch("wave.print") as p:
                code = wave.main()
        self.assertEqual(code, 0)
        return p.call_args[0][0]

    def test_two_tasks_pass_with_no_coordinator_run_at_all(self):
        self.role("wa", "echo a > a.txt")
        self.role("wb", "echo b > b.txt")
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f a.txt"]) +
                       task_yaml("B", "drawer", ["b.txt"], ["test -f b.txt"]),
                       {"builder": "wa", "drawer": "wb"}, parallel=2)
        out = self.main_wave()
        self.assertTrue(out.startswith("WAVE: DONE"), out)
        led = self.ledger()
        self.assertEqual(led["A"]["state"], "merged"); self.assertEqual(led["B"]["state"], "merged")
        self.assertFalse(os.path.exists(os.path.join(os.environ["FAKE_DIR"], "calls")))   # no agent was ever called

    def test_a_failed_first_run_is_restarted_by_a_real_coordinator_run_and_passes(self):
        self.role("wa", "n=$(cat n 2>/dev/null || echo 0)", "n=$((n+1))", "echo $n > n",
                  '[ "$n" -gt 1 ] && echo a > a.txt', '[ "$n" -gt 1 ]')
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f a.txt"]), {"builder": "wa"})
        # the coordinator's agent call is the only one in this test (the task role is a plain shell step), so one
        # fixed reply for every call is enough; the real `-T` title is `task/do[-2]/<run id>`, not a human title
        out = self.main_wave(FAKE_REPLY=decision("restart", step="w", note="the file was never written"))
        self.assertTrue(out.startswith("WAVE: DONE"), out)
        led = self.ledger()["A"]
        self.assertEqual(led["state"], "merged")
        self.assertEqual(len(led["decisions"]), 1)
        self.assertEqual(led["decisions"][0]["action"], "restart")
        calls = open(os.path.join(os.environ["FAKE_DIR"], "calls")).read().splitlines()
        self.assertEqual(len(calls), 1)   # one coordinator task run, not one per try

    def test_a_coordinator_run_that_fails_twice_gives_wave_failed_coordinator(self):
        self.role("wa", "exit 1")
        self.wave_with(task_yaml("A", "builder", ["a.txt"], ["test -f a.txt"]), {"builder": "wa"})
        out = self.main_wave(FAKE_FAIL_STEP="task/do")   # fails the coordinator's own agent call, both turns
        self.assertTrue(out.startswith("WAVE: FAILED (coordinator)"), out)

    def test_start_run_wave_validates_and_works_on_branch(self):
        repo = self.repo("repo2")   # a second repo: `self.origin` already has `wave/w` checked out at `self.wt`
        os.makedirs(os.path.join(repo, ".delegate", "waves"), exist_ok=True)
        open(os.path.join(repo, ".delegate", "project.yaml"), "w").write("goal: The project\n")
        self.role("wc", "echo a > a.txt")
        open(os.path.join(repo, ".delegate", "waves", "w.yaml"), "w").write(
            "goal: Ship it\ndone_when: []\nparallel: 1\nroles:\n  builder: {workflow: wc}\ntasks:\n"
            + task_yaml("A", "builder", ["a.txt"], ["test -f a.txt"]))
        r = engine.start_run("wave", {"wave": "w"}, repo)
        self.assertTrue(r.get("started"), r)
        st = wait_for_run(r["run_id"])
        self.assertEqual(st["status"], "passed", st.get("error"))
        self.assertEqual(st["branch"], "wave/w")
        self.assertTrue((st.get("output") or "").startswith("WAVE: DONE"), st.get("output"))
        out = subprocess.run(["git", "show", "wave/w:a.txt"], cwd=repo, capture_output=True, text=True).stdout
        self.assertEqual(out.strip(), "a")

    def test_agent_list_has_the_shipped_coordinator(self):
        with mock.patch.object(engine, "AGENT_DIRS", (("shipped", os.path.join(engine.PLUGIN, "delegate-agents")),)):
            agents = engine.load_agents()
        self.assertIn("coordinator", agents)
        self.assertEqual(agents["coordinator"]["model"], "sonnet")
        self.assertEqual(agents["coordinator"]["tier"], "sh")

    def test_validate_wave_workflow(self):
        path = os.path.join(engine.PLUGIN, "workflows", "wave.yaml")
        r = subprocess.run([sys.executable, os.path.join(engine.HERE, "engine.py"), "validate", path],
                           capture_output=True, text=True)
        self.assertEqual(r.stdout.strip(), "ok", r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
