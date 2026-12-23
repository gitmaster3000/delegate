import json, os, sys, tempfile, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "mcp"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _env  # noqa: E402,F401  (temp state folder and fake agents.sh before engine is imported)

setup = engine = caps = None


def setUpModule():
    global setup, engine, caps
    import engine as e, capabilities as c, setup as s
    engine, caps, setup = e, c, s


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.home = tempfile.mkdtemp()
        for name, val in (("STATE", self.tmp), ("USER_WORKFLOWS", os.path.join(self.tmp, "workflows"))):
            p = mock.patch.object(engine, name, val); p.start(); self.addCleanup(p.stop)

    def stored(self):
        return caps.load().get("preferences") or {}

    def chat(self, project, cid, lines):
        d = os.path.join(self.home, ".claude", "projects", project)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, cid + ".jsonl"), "w") as f:
            for ln in lines: f.write(json.dumps(ln) + "\n")


class Status(Base):
    def test_status_fresh_install_next_is_claude_or_about(self):
        with mock.patch.object(setup, "_have_claude", return_value=True), \
             mock.patch.object(engine, "_openrouter_key", return_value=("not set", "")):
            st = setup.status()
        self.assertIn(st["next"], ("claude", "about"))
        self.assertFalse(st["done"])
        self.assertFalse(st["key"])
        self.assertEqual(st["workflows"], 0)

    def test_status_never_contains_key(self):
        key = "sk-or-v1-abcdefghijklmnopqrstuvwx"
        with mock.patch.object(engine, "_openrouter_key", return_value=("environment", key)):
            st = setup.status()
        self.assertNotIn(key, json.dumps(st))
        self.assertTrue(st["key"])


class Guide(Base):
    def calls(self):
        p = os.path.join(os.environ["FAKE_DIR"], "calls")
        return open(p).read() if os.path.exists(p) else ""

    def test_start_guide_without_claude_cli_reports_fix(self):
        with mock.patch.object(setup, "_have_claude", return_value=False):
            out = setup.start_guide()
        self.assertFalse(out["ok"])
        self.assertIn("Claude Code", out["fix"])
        self.assertEqual(out["session"], "ses_delegatesetup")

    def test_start_guide_calls_agents_sh_with_sonnet(self):
        p = os.path.join(os.environ["FAKE_DIR"], "calls")
        if os.path.exists(p): os.remove(p)
        with mock.patch.object(setup, "_have_claude", return_value=True):
            out = setup.start_guide()
        self.assertTrue(out["ok"], out)
        self.assertIn("sonnet|ses_delegatesetup|Delegate setup|", self.calls())


class Profile(Base):
    def test_save_profile_stores_and_recommends(self):
        rec = setup.save_profile({"name": "Ada", "role": "writer", "work": ["code"],
                                  "priority": "cheap", "daily_budget_usd": 2, "private": False})
        self.assertIn("code", rec)
        self.assertEqual(rec["code"]["model"], "flash")
        self.assertEqual(self.stored()["name"], "Ada")
        self.assertEqual(self.stored()["work"], ["code"])

    def test_save_profile_rejects_unknown_priority(self):
        with self.assertRaises(setup.SetupError):
            setup.save_profile({"name": "Ada", "work": ["code"], "priority": "cheapest"})

    def test_save_profile_stores_use_git_and_keeps_it_when_left_out(self):
        setup.save_profile({"name": "Ada", "work": ["writing"], "use_git": False})
        self.assertIs(self.stored()["use_git"], False)
        setup.save_profile({"name": "Ada", "work": ["writing"]})
        self.assertIs(self.stored()["use_git"], False)

    def test_save_profile_rejects_non_bool_use_git(self):
        with self.assertRaises(setup.SetupError):
            setup.save_profile({"name": "Ada", "use_git": "no"})

    def test_use_git_cli(self):
        self.assertEqual(setup.main(["use-git", "no"]), 0)
        self.assertIs(self.stored()["use_git"], False)
        self.assertEqual(setup.main(["use-git", "maybe"]), 1)

    def test_choose_models_sets_defaults(self):
        setup.choose_models("sonnet", "opus")
        self.assertEqual(self.stored()["defaults"], {"task_model": "sonnet", "reviewer": "opus"})


class Chats(Base):
    def test_recent_chats_refuses_without_consent(self):
        self.chat("proj-a", "1", [{"type": "summary", "summary": "Plan"}])
        self.assertEqual(setup.recent_chats(home=self.home), [])

    def test_recent_chats_only_titles_and_first_message(self):
        self.chat("proj-a", "1", [
            {"type": "summary", "summary": "Plan my week"},
            {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "Please plan my week"}]}},
            {"type": "assistant", "message": {"role": "assistant", "content": "ok"}},
        ])
        out = setup.recent_chats(home=self.home, consent=True)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["project"], "proj-a")
        self.assertEqual(out[0]["title"], "Plan my week")
        self.assertEqual(out[0]["first_message"], "Please plan my week")

    def test_recent_chats_drops_secret_looking_lines(self):
        self.chat("proj-secret", "1", [
            {"type": "summary", "summary": "my api_key notes"},
            {"type": "user", "message": {"role": "user", "content": "here is my api_key sk-abcdefgh12345678"}},
        ])
        self.chat("proj-ok", "2", [
            {"type": "summary", "summary": "Trip"},
            {"type": "user", "message": {"role": "user", "content": "plan a trip"}},
        ])
        text = json.dumps(setup.recent_chats(home=self.home, consent=True))
        self.assertNotIn("sk-abcdefgh12345678", text)
        self.assertNotIn("api_key", text)
        self.assertIn("plan a trip", text)


class Suggestions(Base):
    def test_suggestions_validate_and_use_chosen_models(self):
        setup.choose_models("sonnet", "opus")
        prefs = dict(self.stored()); prefs["work"] = ["code"]
        out = setup.suggest_workflows(prefs)
        self.assertTrue(out)
        for s in out:
            engine.validate(engine.parse(s["yaml"]))   # must not raise
        self.assertIn("sonnet", out[0]["yaml"])
        self.assertIn("opus", out[0]["yaml"])

    def test_browsing_suggestion_enables_browser_use(self):
        out = setup.suggest_workflows({"work": ["browsing"], "defaults": {"task_model": "flash", "reviewer": "gemini"}})
        self.assertEqual([s["name"] for s in out], ["research-browse"])
        self.assertEqual(engine.parse(out[0]["yaml"])["capabilities"]["browser_use"], "enabled")

    def test_create_refuses_to_overwrite(self):
        setup.choose_models("flash", "gemini")
        prefs = self.stored(); prefs["work"] = ["code"]; prefs["jobs"] = ["code"]
        c = caps.load(); c["preferences"] = prefs; caps.save(c)
        self.assertEqual(setup.create_workflows(["write-review"]), ["write-review"])
        self.assertEqual(setup.create_workflows(["write-review"]), [])
        self.assertTrue(os.path.isfile(os.path.join(engine.USER_WORKFLOWS, "write-review.yaml")))


class Files(Base):
    def test_list_named_skips_templates(self):
        listed = engine.list_named()
        self.assertTrue(all(os.sep + "templates" + os.sep not in w["file"] for w in listed))
        self.assertNotIn("research-browse", [w["name"] for w in listed])

    def read_skill(self):
        return open(os.path.join(engine.PLUGIN, "skills", "delegate-setup", "SKILL.md")).read()

    def test_skill_text_forbids_handling_the_key(self):
        self.assertRegex(self.read_skill(), r"(?i)never[^.]{0,80}key")

    def test_skill_text_explains_code_tab_runs_locally(self):
        text = self.read_skill()
        for phrase in ("Code tab", "</>", "your own computer", "cloud"):
            self.assertIn(phrase, text)


if __name__ == "__main__":
    unittest.main()
