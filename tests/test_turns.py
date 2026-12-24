import os, subprocess, sys, tempfile, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _env  # noqa: E402,F401  (temp state folder and fake agents.sh, shared by every test file)
import engine  # noqa: E402
from test_chain import run, save  # noqa: E402


def repo():
    """A fresh git repo with one empty commit, so a run gets a worktree and a tree to compare."""
    d = os.path.realpath(tempfile.mkdtemp())
    subprocess.run("git init -q && git -c user.name=t -c user.email=t@t commit -q --allow-empty -m init", shell=True, cwd=d)
    return d


def in_git(yaml_text, workdir, env=None):
    with mock.patch.object(engine, "use_git", return_value=True):
        return run(yaml_text, workdir=workdir, env=env)


def prompt_files(run_dir, suffix):
    d = os.path.join(run_dir, "steps")
    return [os.path.join(d, f) for f in sorted(os.listdir(d)) if f.endswith(suffix)]


def titles(calls, sid):
    return [c for c in calls if c.split("|")[2].startswith("wf/" + sid)]


LOOP = ("steps:\n"
        " - id: build\n"
        "   loop: {}\n"
        "   until: {step: review, matches: 'PASS'}\n"
        "   steps:\n"
        "    - id: write\n      agent: {model: flash, tier: rw}\n      prompt: do the work\n"
        "    - id: review\n      agent: {model: flash, tier: ro}\n      prompt: review it\n")


class ATurnThatChangedNothingIsNotATurn(unittest.TestCase):
    """ADR 0003 decision 1: an `rw` step in a loop that ends with the tree unchanged is asked once more, in the same
    chat, to do the work or to say NO CHANGES NEEDED; the loop and the reviewer still decide what happens next."""

    def test_a_writer_that_changed_nothing_is_asked_once_more(self):
        r, events, calls = in_git(LOOP, repo(), env={"FAKE_PASS_ON": "1", "FAKE_WORK": "/dev/null"})
        self.assertEqual(r.state["status"], "passed")
        writers = titles(calls, "write")
        self.assertEqual(len(writers), 2)                                 # the first turn and the nudge
        self.assertEqual(writers[0].split("|")[1], writers[1].split("|")[1])   # the same session
        nudges = prompt_files(r.dir, ".nudge.md")
        self.assertEqual(len(nudges), 1)
        self.assertEqual(open(nudges[0]).read(), engine.NUDGE_NO_CHANGES)
        w = r.index["write"]
        self.assertTrue(w.get("nudged")); self.assertFalse(w.get("changed"))
        self.assertTrue(any(e["event"] == "step.nudge" and e["level"] == "warn" for e in events))

    def test_a_writer_that_changed_files_is_not_nudged(self):
        r, events, calls = in_git(LOOP, repo(), env={"FAKE_PASS_ON": "1", "FAKE_WORK": "wrote.txt"})
        self.assertEqual(r.state["status"], "passed")
        self.assertEqual(len(titles(calls, "write")), 1)
        self.assertTrue(r.index["write"].get("changed")); self.assertFalse(r.index["write"].get("nudged"))
        self.assertFalse(any(e["event"] == "step.nudge" for e in events))

    def test_no_nudge_outside_a_loop_or_for_readers(self):
        wf = ("steps:\n"
              " - id: solo\n   agent: {model: flash, tier: rw}\n   prompt: do the work\n"
              " - id: build\n"
              "   loop: {}\n"
              "   until: {step: review, matches: 'PASS'}\n"
              "   steps:\n"
              "    - id: reader\n      agent: {model: flash, tier: sh}\n      prompt: look\n"
              "    - id: review\n      agent: {model: flash, tier: ro}\n      prompt: review it\n")
        r, events, calls = in_git(wf, repo(), env={"FAKE_PASS_ON": "1", "FAKE_WORK": "/dev/null"})
        self.assertEqual(r.state["status"], "passed")
        self.assertEqual(len(titles(calls, "solo")), 1)                   # rw, but outside a loop
        self.assertEqual(len(titles(calls, "reader")), 1)                 # inside a loop, but a reader
        self.assertFalse(any(e["event"] == "step.nudge" for e in events))

    def test_workflow_agents_get_the_turn_contract_and_tasks_do_not(self):
        d = repo()
        r, _, _ = in_git("steps:\n - id: w\n   agent: {model: flash, tier: rw}\n   prompt: do the work\n", d)
        text = open(prompt_files(r.dir, "-w.prompt.md")[0]).read()
        note = engine.WORKSPACE_NOTE.format(work=r.workdir, origin=r.root_origin)
        self.assertTrue(text.startswith(note + engine.TURN_CONTRACT))      # note, then contract, then the prompt
        self.assertTrue(text.rstrip().endswith("do the work"))
        with mock.patch.object(engine, "_spawn", return_value=1):
            res = engine.start_task("say hi", workdir=_env.TMP)
            engine.Run(res["run_id"]).execute()
        task = open(prompt_files(os.path.join(engine.RUNS, res["run_id"]), "-do.prompt.md")[0]).read()
        self.assertEqual(task, "say hi\n\n" + engine.NEEDS_YOU)            # the person's words first, then how to ask them something
        self.assertNotIn(engine.TURN_CONTRACT, task)


if __name__ == "__main__":
    unittest.main()
