"""Brief A: the map's logic (`skills/delegating-to-cheap-models/wfgraph.js`) through `node --test`."""
import os, shutil, subprocess, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import _env  # noqa: E402,F401  (never touch the real state folder)


@unittest.skipUnless(shutil.which("node"), "node is not on the PATH")
class TestWfGraph(unittest.TestCase):
    def test_node_test_passes(self):
        p = subprocess.run(["node", "--test", "tests/wfgraph.test.js"],
                           cwd=ROOT, capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
