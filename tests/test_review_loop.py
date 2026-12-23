"""The shipped review loops: the PASS rule accepts the forms models write, every round gets a fresh reviewer chat that is
shown the previous verdict, and in the code workflows the engine runs the verify commands before the reviewer."""
import glob, json, os, re, shutil, subprocess, sys, tempfile, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import _env  # noqa: E402  (temp state folder and fake agents.sh, shared by every test file)
import engine, yaml  # noqa: E402

LOOPS = [f for f in glob.glob(os.path.join(ROOT, "workflows", "*.yaml")) if "loop:" in open(f).read()]


def loop_of(path):
    return next(s for s in yaml.safe_load(open(path))["steps"] if "loop" in s)


def run(path, vars_, env=None):
    """Run a shipped workflow with the fake agents. Renamed, so the fake does not take the writer for a reviewer."""
    for k in ("FAKE_PASS_ON", "FAKE_FAIL_STEP", "FAKE_SLEEP"): os.environ.pop(k, None)
    os.environ.update(env or {})
    shutil.rmtree(os.environ["FAKE_DIR"], ignore_errors=True); os.makedirs(os.environ["FAKE_DIR"])
    text = re.sub(r"^name: .*$", "name: wf", open(path).read(), count=1, flags=re.M)
    repo = tempfile.mkdtemp()   # the diff step needs a git repo; git "off" makes the run work in it directly, with no worktree
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "init"], cwd=repo, check=True)
    with mock.patch.object(engine, "use_git", return_value=False):
        r = engine.Run(engine.new_run(text, vars_, repo)); r.execute()
    calls = open(os.path.join(os.environ["FAKE_DIR"], "calls")).read().splitlines()
    return r, calls


def prompts(r, step):
    d = os.path.join(r.dir, "steps")
    return [open(os.path.join(d, f)).read() for f in sorted(os.listdir(d)) if f.endswith(f"-{step}.prompt.md")]


class PassRule(unittest.TestCase):
    def test_every_loop_accepts_the_forms_models_write(self):
        for f in LOOPS:
            rx = re.compile(loop_of(f)["until"]["matches"], re.M)
            for ok in ("VERDICT: PASS", "## VERDICT: PASS", "**VERDICT: PASS**", "> VERDICT: PASS", "_VERDICT:_ PASS", "I checked it.\n## VERDICT: PASS"):
                self.assertTrue(rx.search(ok), (f, ok))
            for bad in ("VERDICT: FAIL", "## VERDICT: FAIL", "The last review said VERDICT: PASS"):
                self.assertFalse(rx.search(bad), (f, bad))

    def test_every_reviewer_gets_a_fresh_chat_each_round(self):
        for f in LOOPS:
            judge = next(s for s in loop_of(f)["steps"] if s["id"] == loop_of(f)["until"]["step"])
            self.assertIn("{{loop.i}}", judge["agent"]["session"], f)
            self.assertIn("{{steps.%s.output}}" % judge["id"], judge["prompt"], f)   # it sees its previous verdict


class CodeLoop(unittest.TestCase):
    WR = os.path.join(ROOT, "workflows", "write-review.yaml")

    def test_checks_run_before_review_and_reach_both_models(self):
        r, calls = run(self.WR, {"brief": "X", "verify": "echo boom; exit 3"})
        self.assertIn("CHECKS: FAIL (exit 3)", r.out["checks"]); self.assertIn("boom", r.out["checks"])
        self.assertIn("CHECKS: FAIL (exit 3)", prompts(r, "review")[0])
        self.assertIn("CHECKS: FAIL (exit 3)", prompts(r, "write")[1])          # the writer's second round sees them too
        self.assertEqual(r.index["checks"]["status"], "passed")                 # failing checks never stop the loop

    def test_each_round_has_its_own_reviewer_chat_and_sees_the_last_verdict(self):
        r, calls = run(self.WR, {"brief": "X", "verify": "true"}, env={"FAKE_PASS_ON": "2"})
        self.assertEqual(r.state["status"], "passed"); self.assertEqual(r.index["build"]["iteration"], 2)
        sessions = [c.split("|")[1] for c in calls if "/review" in c.split("|")[2]]
        self.assertEqual(len(sessions), 2); self.assertNotEqual(sessions[0], sessions[1])
        writer = {c.split("|")[1] for c in calls if "/write" in c.split("|")[2]}
        self.assertEqual(len(writer), 1)                                        # the writer keeps one chat
        self.assertIn("VERDICT: FAIL", prompts(r, "review")[1])

    def test_no_verify_commands_tells_the_reviewer_to_run_the_named_ones(self):
        r, _ = run(self.WR, {"brief": "X"})
        self.assertEqual(r.out["checks"], "No verify commands were given.")
        self.assertIn("run the ones the task names", prompts(r, "review")[0])

    def test_docs_workflow_runs_checks_too(self):
        r, _ = run(os.path.join(ROOT, "workflows", "write-review-docs.yaml"), {"brief": "X", "verify": "echo fine"})
        self.assertIn("CHECKS: PASS", r.out["checks"]); self.assertEqual(r.state["status"], "passed")


if __name__ == "__main__":
    unittest.main()
