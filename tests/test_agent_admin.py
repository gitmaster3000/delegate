"""The Agents page: see, add, edit and delete agents, their skills and their memory without editing files. Engine
helpers (save_agent, delete_agent, save_skill, delete_skill, agent_memories, write_memory) and the dashboard routes
behind them."""
import json, os, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "mcp"))
sys.path.insert(0, os.path.join(ROOT, "skills", "delegating-to-cheap-models"))
sys.path.insert(0, HERE)
import _env  # noqa: E402  (temp state folder and fake agents.sh, shared by every test file)
import engine, capabilities  # noqa: E402
from test_agent_kit import _write_file_agent, _write_folder_agent  # noqa: E402

FIELDS = {"description": "Writes the thing", "model": "flash", "tier": "rw", "tools": [], "memory": "agent", "instructions": "Write it well."}


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.mkdtemp()
        self.yours, self.shipped, self.mem = os.path.join(t, "yours"), os.path.join(t, "shipped"), os.path.join(t, "mem")
        os.makedirs(self.yours); os.makedirs(self.shipped)
        for p in (mock.patch.object(engine, "AGENT_DIRS", (("yours", self.yours), ("shipped", self.shipped))),
                  mock.patch.object(engine, "AGENT_MEMORY_DIR", self.mem),
                  mock.patch.object(capabilities, "servers", lambda caps: ["browser_use", "github"])):
            p.start(); self.addCleanup(p.stop)

    def listing(self):
        return {a["name"]: a for a in engine.load_agents().values()}


class SaveAgent(Base):
    def test_a_new_agent_is_written_as_a_folder_and_loads(self):
        engine.save_agent("helper", FIELDS, new=True)
        path = os.path.join(self.yours, "helper", "AGENT.md")
        self.assertTrue(os.path.isfile(path))
        a = self.listing()["helper"]
        self.assertEqual((a["source"], a["model"], a["tier"], a["memory"]), ("yours", "flash", "rw", "agent"))
        self.assertEqual(a["instructions"], "Write it well.")

    def test_new_refuses_a_name_that_exists(self):
        _write_file_agent(self.shipped, "planner")
        with self.assertRaisesRegex(ValueError, "already"): engine.save_agent("planner", FIELDS, new=True)

    def test_a_bad_name_is_refused_and_nothing_is_written(self):
        for bad in ("Bad", "../x", "a/b", "ro", "", "1x"):
            with self.assertRaises(ValueError): engine.save_agent(bad, FIELDS, new=True)
        self.assertEqual(os.listdir(self.yours), [])

    def test_what_the_loader_rejects_is_not_saved_and_the_reason_is_given(self):
        engine.save_agent("helper", FIELDS, new=True)
        before = open(os.path.join(self.yours, "helper", "AGENT.md")).read()
        for change, why in (({"tier": "xx"}, "tier"), ({"model": ""}, "model"), ({"instructions": "  "}, "empty"), ({"memory": "whenever"}, "memory")):
            with self.assertRaisesRegex(ValueError, why): engine.save_agent("helper", {**FIELDS, **change})
        self.assertEqual(open(os.path.join(self.yours, "helper", "AGENT.md")).read(), before)

    def test_a_tool_that_is_not_set_up_is_refused(self):
        with self.assertRaisesRegex(ValueError, "not set up"): engine.save_agent("helper", {**FIELDS, "tools": ["slack"]}, new=True)
        engine.save_agent("helper", {**FIELDS, "tools": ["github"]}, new=True)
        self.assertEqual(self.listing()["helper"]["tools"], ["github"])

    def test_a_description_with_a_line_break_becomes_one_line(self):
        engine.save_agent("helper", {**FIELDS, "description": "one\ntwo: three"}, new=True)
        self.assertEqual(self.listing()["helper"]["description"], "one two: three")

    def test_editing_a_shipped_agent_makes_your_copy_and_never_writes_the_plugin_folder(self):
        _write_folder_agent(self.shipped, "planner", model="sonnet", skills=[{"name": "plan", "description": "Plan it"}])
        before = sorted(os.walk(self.shipped))
        engine.save_agent("planner", {**FIELDS, "model": "haiku"})
        self.assertEqual(sorted(os.walk(self.shipped)), before)
        a = self.listing()["planner"]
        self.assertEqual((a["source"], a["model"]), ("yours", "haiku"))
        self.assertEqual([s["name"] for s in a["skills"]], ["plan"])   # the shipped skills come along with the copy

    def test_your_file_form_agent_becomes_a_folder_on_save(self):
        _write_file_agent(self.yours, "old")
        engine.save_agent("old", FIELDS)
        self.assertFalse(os.path.exists(os.path.join(self.yours, "old.md")))
        self.assertTrue(os.path.isfile(os.path.join(self.yours, "old", "AGENT.md")))
        self.assertEqual(engine.agent_problems(), [])

    def test_saving_an_unknown_agent_without_new_is_refused(self):
        with self.assertRaisesRegex(ValueError, "unknown"): engine.save_agent("ghost", FIELDS)


class DeleteAgent(Base):
    def test_delete_removes_your_agent_and_its_memory(self):
        engine.save_agent("helper", FIELDS, new=True)
        engine.agent_remember("helper", "a fact")
        r = engine.delete_agent("helper")
        self.assertEqual(r, {"removed": "helper", "shipped": False})
        self.assertNotIn("helper", self.listing())
        self.assertFalse(os.path.exists(os.path.join(self.mem, "helper")))

    def test_reset_removes_the_override_and_keeps_memory(self):
        _write_file_agent(self.shipped, "planner", model="sonnet")
        engine.save_agent("planner", {**FIELDS, "model": "haiku"})
        engine.agent_remember("planner", "a fact")
        r = engine.delete_agent("planner")
        self.assertEqual(r, {"removed": "planner", "shipped": True})
        self.assertEqual(self.listing()["planner"]["source"], "shipped")
        self.assertIn("a fact", engine.agent_memory("planner")["agent"])

    def test_a_shipped_agent_without_your_copy_cannot_be_deleted(self):
        _write_file_agent(self.shipped, "planner")
        with self.assertRaisesRegex(ValueError, "shipped"): engine.delete_agent("planner")
        self.assertIn("planner", self.listing())


class Skills(Base):
    def test_add_edit_and_delete_a_skill(self):
        engine.save_agent("helper", FIELDS, new=True)
        engine.save_skill("helper", "tidy", "Keep it tidy", "Step 1.")
        sk = self.listing()["helper"]["skills"]
        self.assertEqual([(s["name"], s["description"], s["text"]) for s in sk], [("tidy", "Keep it tidy", "Step 1.")])
        engine.save_skill("helper", "tidy", "Keep it very tidy", "Step 2.")
        self.assertEqual(self.listing()["helper"]["skills"][0]["text"], "Step 2.")
        engine.delete_skill("helper", "tidy")
        self.assertEqual(self.listing()["helper"]["skills"], [])

    def test_a_skill_on_a_shipped_agent_makes_your_copy(self):
        _write_file_agent(self.shipped, "planner")
        engine.save_skill("planner", "tidy", "Keep it tidy", "Step 1.")
        self.assertEqual(self.listing()["planner"]["source"], "yours")
        self.assertFalse(os.path.exists(os.path.join(self.shipped, "planner")))

    def test_a_bad_skill_is_refused(self):
        engine.save_agent("helper", FIELDS, new=True)
        with self.assertRaisesRegex(ValueError, "description"): engine.save_skill("helper", "tidy", " ", "x")
        for bad in ("../x", "A", ""):
            with self.assertRaises(ValueError): engine.save_skill("helper", bad, "d", "x")
        with self.assertRaisesRegex(ValueError, "unknown"): engine.delete_skill("helper", "nope")
        self.assertFalse(os.path.exists(os.path.join(self.yours, "helper", "skills")))


class Memory(Base):
    def test_memories_list_the_agent_text_and_each_project_with_its_folder(self):
        engine.save_agent("helper", {**FIELDS, "memory": "both"}, new=True)
        proj = tempfile.mkdtemp()
        engine.agent_remember("helper", "everywhere")
        engine.agent_remember("helper", "here only", proj)
        m = engine.agent_memories("helper")
        self.assertIn("everywhere", m["agent"])
        self.assertEqual(len(m["projects"]), 1)
        p = m["projects"][0]
        self.assertEqual(p["dir"], os.path.realpath(proj))
        self.assertIn("here only", p["text"])

    def test_a_step_remembering_for_a_project_records_its_folder(self):
        proj = tempfile.mkdtemp()
        path = engine._memory_path("helper", "project", proj)
        engine._append_memory_line(path, "a fact", proj)
        self.assertEqual(open(path[:-3] + ".dir").read().strip(), os.path.realpath(proj))

    def test_write_and_clear_memory(self):
        engine.save_agent("helper", {**FIELDS, "memory": "both"}, new=True)
        proj = tempfile.mkdtemp()
        engine.agent_remember("helper", "here only", proj)
        slug = engine.agent_memories("helper")["projects"][0]["slug"]
        engine.write_memory("helper", "agent", "- new text")
        self.assertEqual(engine.agent_memory("helper")["agent"].strip(), "- new text")
        engine.write_memory("helper", "project", "- changed", slug)
        self.assertIn("- changed", engine.agent_memory("helper", proj)["project"])
        engine.write_memory("helper", "project", "", slug)   # empty text clears it
        self.assertEqual(engine.agent_memories("helper")["projects"], [])
        engine.write_memory("helper", "agent", "")
        self.assertEqual(engine.agent_memory("helper")["agent"], "")

    def test_memory_paths_never_come_from_the_client(self):
        engine.save_agent("helper", FIELDS, new=True)
        with self.assertRaises(ValueError): engine.write_memory("helper", "project", "x", "../../etc")
        with self.assertRaises(ValueError): engine.write_memory("helper", "project", "x", "unknown-12345678")
        with self.assertRaises(ValueError): engine.write_memory("helper", "elsewhere", "x")
        with self.assertRaises(ValueError): engine.write_memory("ghost", "agent", "x")


class Routes(Base):
    def setUp(self):
        super().setUp()
        import report
        self.report = report

    def api(self, method, path, body=None, query=None):
        return self.report.api(method, path, query or {}, json.dumps(body).encode() if body is not None else None)

    def test_list_shows_every_agent_with_source_problems_and_tools(self):
        _write_file_agent(self.shipped, "planner")
        _write_file_agent(self.yours, "broken", tier="xx")
        engine.save_agent("helper", FIELDS, new=True)
        st, r = self.api("GET", "/wf/agents")
        self.assertEqual(st, 200)
        rows = {a["name"]: a for a in r["agents"]}
        self.assertEqual((rows["planner"]["source"], rows["helper"]["source"]), ("shipped", "yours"))
        self.assertEqual(rows["helper"]["skills"], 0)
        self.assertTrue(any("broken" in p for p in r["problems"]))
        self.assertEqual(r["tools"], ["browser_use", "github"])

    def test_get_one_says_whether_it_overrides_a_shipped_one(self):
        _write_file_agent(self.shipped, "planner")
        st, r = self.api("GET", "/wf/agent", query={"name": "planner"})
        self.assertEqual((st, r["source"], r["overrides_shipped"], r["has_shipped"]), (200, "shipped", False, True))
        self.api("POST", "/wf/agents/save", {"name": "planner", **FIELDS})
        st, r = self.api("GET", "/wf/agent", query={"name": "planner"})
        self.assertEqual((r["source"], r["overrides_shipped"]), ("yours", True))
        self.assertEqual(r["instructions"], "Write it well.")
        self.assertIn("projects", r["memory_text"])
        self.assertEqual(self.api("GET", "/wf/agent", query={"name": "ghost"})[0], 400)

    def test_save_new_reset_delete_skills_and_memory(self):
        _write_file_agent(self.shipped, "planner")
        st, r = self.api("POST", "/wf/agents/save", {"name": "helper", "new": True, **FIELDS})
        self.assertEqual(st, 200, r)
        st, r = self.api("POST", "/wf/agents/save", {"name": "helper", **FIELDS, "tier": "zz"})
        self.assertEqual(st, 400); self.assertIn("tier", r["error"])
        self.assertEqual(self.api("POST", "/wf/agents/skill/save", {"agent": "helper", "skill": "tidy", "description": "d", "text": "t"})[0], 200)
        self.assertEqual(self.api("POST", "/wf/agents/skill/delete", {"agent": "helper", "skill": "tidy"})[0], 200)
        self.assertEqual(self.api("POST", "/wf/agents/memory", {"agent": "helper", "scope": "agent", "text": "- x"})[0], 200)
        self.assertIn("- x", engine.agent_memory("helper")["agent"])
        st, r = self.api("POST", "/wf/agents/reset", {"name": "helper"})
        self.assertEqual(st, 400); self.assertIn("no shipped", r["error"])
        self.assertEqual(self.api("POST", "/wf/agents/delete", {"name": "planner"})[0], 400)
        self.api("POST", "/wf/agents/save", {"name": "planner", **FIELDS})
        st, r = self.api("POST", "/wf/agents/delete", {"name": "planner"})
        self.assertEqual(st, 400); self.assertIn("reset", r["error"])
        self.assertEqual(self.api("POST", "/wf/agents/reset", {"name": "planner"})[0], 200)
        self.assertEqual(self.listing()["planner"]["source"], "shipped")
        self.assertEqual(self.api("POST", "/wf/agents/delete", {"name": "helper"})[0], 200)
        self.assertNotIn("helper", self.listing())


if __name__ == "__main__":
    unittest.main()
