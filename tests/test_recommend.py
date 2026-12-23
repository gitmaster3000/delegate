import os, sys, tempfile, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "mcp"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _env  # noqa: E402,F401  (temp state folder and fake agents.sh before engine is imported)

recommend = engine = None


def setUpModule():
    # imported here, not at module import: test_workflow sets DELEGATE_STATE before it imports engine
    global recommend, engine
    import engine as e, recommend as r
    engine, recommend = e, r


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        p = mock.patch.object(engine, "STATE", self.tmp); p.start(); self.addCleanup(p.stop)


class Shape(Base):
    def test_empty_prefs_gives_defaults(self):
        out = recommend.recommend({})
        self.assertEqual(set(out), {"code", "writing", "browsing", "images"})
        for job, entry in out.items():
            self.assertEqual(set(entry), {"model", "why", "tested"})
            self.assertTrue(entry["model"] and entry["why"])

    def test_never_raises_on_junk(self):
        for junk in (None, [], "x", {"jobs": "code", "priority": 7, "private": "yes"}):
            self.assertIsInstance(recommend.recommend(junk), dict)


class Browsing(Base):
    def test_cheap_browsing_is_flash_and_tested(self):
        e = recommend.recommend({"jobs": ["browsing"], "priority": "cheap"})["browsing"]
        self.assertEqual(e["model"], "flash")
        self.assertTrue(e["tested"])

    def test_best_browsing_flags_untested(self):
        e = recommend.recommend({"jobs": ["browsing"], "priority": "best"})["browsing"]
        self.assertNotEqual(e["model"], "flash")
        self.assertFalse(e["tested"])
        self.assertTrue(e["why"].endswith("not tested for browsing yet"), e["why"])


class Private(Base):
    def test_private_avoids_openrouter_only(self):
        out = recommend.recommend({"jobs": ["code", "images"], "priority": "balanced", "private": True})
        self.assertEqual(out["code"]["model"], "sonnet")          # Claude subscription, not the OpenRouter pick
        self.assertEqual(out["images"]["model"], "google/gemini-nano-banana-2.1")   # Claude cannot make images


class Overrides(Base):
    def test_override_wins(self):
        out = recommend.recommend({"jobs": ["code"], "priority": "cheap"}, overrides={"code": "gemini"})
        self.assertEqual(out["code"]["model"], "gemini")

    def test_override_of_browsing_is_still_flagged_untested(self):
        out = recommend.recommend({"jobs": ["browsing"]}, overrides={"browsing": "pro"})
        self.assertEqual(out["browsing"]["model"], "pro")
        self.assertFalse(out["browsing"]["tested"])
        self.assertTrue(out["browsing"]["why"].endswith("not tested for browsing yet"))


if __name__ == "__main__":
    unittest.main()
