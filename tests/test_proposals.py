import os, sys, tempfile, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "mcp"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _env  # noqa: E402,F401  (temp state folder and fake agents.sh before engine is imported)

caps = engine = None


def setUpModule():
    # imported here, not at module import: test_workflow sets DELEGATE_STATE before it imports engine
    global caps, engine
    import engine as e, capabilities as c
    engine, caps = e, c


class Base(unittest.TestCase):
    def setUp(self):
        engine.app_log()   # bind the logger to the shared state before STATE is patched, so later tests find delegate.log
        self.tmp = tempfile.mkdtemp()
        self.state = os.path.join(self.tmp, "state")
        os.makedirs(self.state, exist_ok=True)
        for name, val in (("STATE", self.state), ("RUNS", os.path.join(self.state, "runs")), ("USER_WORKFLOWS", os.path.join(self.state, "workflows"))):
            p = mock.patch.object(engine, name, val); p.start(); self.addCleanup(p.stop)

    def prop(self, name, text):
        d = os.path.join(self.state, "proposals"); os.makedirs(d, exist_ok=True)
        p = os.path.join(d, name + ".yaml"); open(p, "w").write(text); return p


GOOD = "name: good\nsteps:\n - id: a\n   shell: 'true'\n"


class Scan(Base):
    def test_proposals_off_refuses_and_moves_file(self):
        p = self.prop("ghost", GOOD.replace("good", "ghost"))
        with mock.patch.object(engine, "app_log") as lg:
            self.assertEqual(engine.scan_proposals(), [])
            warned = [str(c) for c in lg.return_value.warning.call_args_list]
        self.assertFalse(os.path.exists(p))
        self.assertTrue(os.path.exists(os.path.join(self.state, "proposals", "refused", "ghost.yaml")))
        self.assertTrue(any("proposal refused: proposals are switched off" in w for w in warned), warned)

    def test_proposals_on_lists_with_errors_for_bad_yaml(self):
        c = caps.load(); c["proposals_enabled"] = True; caps.save(c)
        self.prop("good", GOOD)
        self.prop("bad", "name: bad\nsteps: nope\n")
        out = {p["name"]: p for p in engine.scan_proposals()}
        self.assertEqual(sorted(out), ["bad", "good"])
        self.assertEqual(out["good"]["errors"], [])
        self.assertTrue(out["bad"]["errors"])


class Save(Base):
    def test_save_rejects_path_like_name(self):
        with self.assertRaises(ValueError): engine.save_proposal("../x")

    def test_save_rejects_shipped_name(self):
        self.prop("quick-task", "name: quick-task\nsteps:\n - id: a\n   shell: 'true'\n")
        with self.assertRaises(ValueError): engine.save_proposal("quick-task")

    def test_save_valid_proposal_creates_user_workflow(self):
        self.prop("my-flow", "name: my-flow\nsteps:\n - id: a\n   shell: 'true'\n")
        dest = engine.save_proposal("my-flow")
        self.assertEqual(dest, os.path.join(self.state, "workflows", "my-flow.yaml"))
        self.assertTrue(os.path.exists(dest))
        self.assertFalse(os.path.exists(os.path.join(self.state, "proposals", "my-flow.yaml")))
        self.assertEqual(engine.validate(engine.parse(engine.load_named("my-flow")))["name"], "my-flow")

    def test_reject_removes_the_file(self):
        p = self.prop("drop-me", GOOD.replace("good", "drop-me"))
        engine.reject_proposal("drop-me")
        self.assertFalse(os.path.exists(p))

    def test_reject_refuses_path_like_name(self):
        victim = os.path.join(self.state, "victim.yaml"); open(victim, "w").write("keep me")
        with self.assertRaises(ValueError): engine.reject_proposal("../victim")
        with self.assertRaises(ValueError): engine.reject_proposal("nested/name")
        self.assertTrue(os.path.exists(victim))


if __name__ == "__main__":
    unittest.main()
