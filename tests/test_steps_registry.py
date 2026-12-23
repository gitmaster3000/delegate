import os, sys, unittest
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "mcp"))

sys.path.insert(0, HERE)
import _env  # noqa: E402  (temp state folder and fake agents.sh, shared by every test file)
TMP = _env.TMP
import engine  # noqa: E402
import steps  # noqa: E402
from steps import registry as steps_registry  # noqa: E402


class Find(unittest.TestCase):
    def test_finds_each_builtin_kind(self):
        self.assertEqual(steps.find({"id": "a", "agent": {}}).kind, "agent")
        self.assertEqual(steps.find({"id": "a", "shell": "true"}).kind, "shell")
        self.assertEqual(steps.find({"id": "a", "diff": True}).kind, "diff")
        self.assertEqual(steps.find({"id": "a", "workflow": "x"}).kind, "workflow")
        self.assertEqual(steps.find({"id": "a", "person": "ok?"}).kind, "person")

    def test_unknown_kind_raises_step_error_with_the_step_id(self):
        with self.assertRaises(steps.StepError) as c:
            steps.find({"id": "mystery-step"})
        self.assertIn("mystery-step", str(c.exception))


@steps_registry.register
class EchoStep:
    """A kind registered by a test, not by the engine, to prove a workflow can add a kind without touching it."""
    kind = "echo"

    @classmethod
    def matches(cls, st):
        return "echo" in st

    def run(self, run, st, loop):
        return steps.StepResult("done", text=st["echo"])


class CustomKind(unittest.TestCase):
    def test_a_kind_registered_outside_the_engine_runs_through_run_step(self):
        rid = engine.new_run("steps:\n - id: s\n   shell: 'true'\n", {}, TMP)
        r = engine.Run(rid)
        e = {"id": "echo1", "type": "echo", "status": "pending", "runs": 0, "cost_usd": 0.0}
        r.index["echo1"] = e
        r.run_step({"id": "echo1", "echo": "hi there"})
        self.assertEqual(e["status"], "passed")
        self.assertEqual(r.out["echo1"], "hi there")


class Contract(unittest.TestCase):
    def test_every_registered_class_matches_no_empty_step_and_has_a_unique_kind(self):
        seen = set()
        for cls in steps_registry._registry:
            self.assertFalse(cls.matches({}), f"{cls.kind} matches an empty step")
            self.assertIsInstance(cls.kind, str)
            self.assertTrue(cls.kind)
            self.assertNotIn(cls.kind, seen, f"duplicate kind '{cls.kind}'")
            seen.add(cls.kind)
