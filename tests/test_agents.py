"""A step names an agent, not a model. Brief C of docs/superpowers/plans/2026-11-14-controller-tools.md; decisions
in docs/adr/0005-the-controller-steers-with-tools.md (7 and 8)."""
import os, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "mcp"))
sys.path.insert(0, HERE)
import _env  # noqa: E402  (temp state folder and fake agents.sh, shared by every test file)
import engine  # noqa: E402
from test_chain import run  # noqa: E402
from test_control import _wait_done, _calls  # noqa: E402


def _write_agent(d, name, model, tier, desc="a test agent", body="Do the work exactly."):
    os.makedirs(d, exist_ok=True)
    open(os.path.join(d, name + ".md"), "w").write(f"---\ndescription: {desc}\nmodel: {model}\ntier: {tier}\n---\n{body}\n")


class AgentFiles(unittest.TestCase):
    def test_shipped_agents_load_with_model_tier_and_instructions(self):
        agents = engine.load_agents()
        for name, model, tier in (("planner", "sonnet", "rw"), ("writer", "flash", "rw"), ("reviewer", "sonnet", "sh"), ("scout", "haiku", "ro")):
            self.assertIn(name, agents, agents.keys())
            a = agents[name]
            self.assertEqual(a["model"], model, name)
            self.assertEqual(a["tier"], tier, name)
            self.assertEqual(a["source"], "shipped", name)
            self.assertTrue(a["instructions"].strip(), name)
            self.assertTrue(a["description"], name)
        self.assertEqual(engine.agent_problems(), [])

    def test_your_agent_of_the_same_name_wins(self):
        shipped, yours = tempfile.mkdtemp(), tempfile.mkdtemp()
        _write_agent(shipped, "builder", "flash", "ro", desc="shipped one")
        _write_agent(yours, "builder", "sonnet", "rw", desc="yours")
        with mock.patch.object(engine, "AGENT_DIRS", (("yours", yours), ("shipped", shipped))):
            agents = engine.load_agents()
        self.assertEqual(agents["builder"]["source"], "yours")
        self.assertEqual(agents["builder"]["model"], "sonnet")
        self.assertEqual(agents["builder"]["tier"], "rw")

    def test_a_broken_agent_file_is_left_out_and_named(self):
        d = tempfile.mkdtemp()
        open(os.path.join(d, "broken.md"), "w").write("---\ndescription: no model here\ntier: rw\n---\nDo it.\n")
        with mock.patch.object(engine, "AGENT_DIRS", (("fixture", d),)):
            agents, problems = engine.load_agents(), engine.agent_problems()
        self.assertNotIn("broken", agents)
        self.assertTrue(any("broken.md" in p for p in problems), problems)


class StepForms(unittest.TestCase):
    def setUp(self):
        self.agents_dir = tempfile.mkdtemp()
        _write_agent(self.agents_dir, "builder", "glm", "rw")
        p = mock.patch.object(engine, "AGENT_DIRS", (("fixture", self.agents_dir),))
        p.start(); self.addCleanup(p.stop)

    def test_a_step_can_name_an_agent_by_string_or_mapping(self):
        for agent_yaml in ("agent: builder", "agent: {name: builder, session: b}"):
            text = f"steps:\n - id: a\n   {agent_yaml}\n   prompt: hi\n"
            r, _, calls = run(text)
            self.assertEqual(r.state["status"], "passed", r.state)
            self.assertEqual(r.index["a"]["agent"], "builder")
            self.assertEqual(r.index["a"]["model"], "glm")
            self.assertEqual(r.index["a"]["tier"], "rw")
            last = calls[-1].split("|")   # model|session|title|agent|config
            self.assertEqual(last[0], "glm", agent_yaml)
            self.assertEqual(last[3], "builder", agent_yaml)

    def test_an_empty_model_override_means_the_agents_own_model(self):
        text = "vars: {writer: ''}\nsteps:\n - id: a\n   agent: {name: builder, model: '{{vars.writer}}'}\n   prompt: hi\n"
        r, _, calls = run(text)
        self.assertEqual(r.state["status"], "passed", r.state)
        self.assertEqual(calls[-1].split("|")[0], "glm")
        self.assertEqual(r.index["a"]["model"], "glm")
        r, _, calls = run(text, {"writer": "sonnet"})
        self.assertEqual(calls[-1].split("|")[0], "sonnet")

    def test_a_step_may_override_the_agents_model(self):
        text = "steps:\n - id: a\n   agent: {name: builder, model: sonnet}\n   prompt: hi\n"
        r, _, calls = run(text)
        self.assertEqual(r.state["status"], "passed", r.state)
        self.assertEqual(r.index["a"]["model"], "sonnet")
        self.assertEqual(r.index["a"]["tier"], "rw")   # tier still comes from the agent
        self.assertEqual(calls[-1].split("|")[0], "sonnet")
        self.assertEqual(calls[-1].split("|")[3], "builder")

    def test_an_unknown_agent_is_refused_with_the_names_that_exist(self):
        with self.assertRaises(engine.WorkflowError) as c:
            engine.validate(engine.parse("steps:\n - id: a\n   agent: ghost\n   prompt: hi\n"))
        msg = "; ".join(c.exception.errors)
        self.assertIn("unknown agent 'ghost'", msg)
        self.assertIn("builder", msg)

    def test_the_old_form_still_works_unchanged(self):
        text = "steps:\n - id: a\n   agent: {model: flash, tier: ro}\n   prompt: hi\n"
        r, _, calls = run(text)
        self.assertEqual(r.state["status"], "passed", r.state)
        self.assertEqual(r.index["a"].get("agent"), "")
        self.assertEqual(calls[-1].split("|")[3], "")   # no -a role, same call as before this brief


class GeneratedConfig(unittest.TestCase):
    AGENT = {"name": "writer", "description": "Types fast", "model": "flash", "tier": "rw", "instructions": "Do the work exactly.", "source": "shipped"}

    def test_the_generated_config_has_an_agent_per_role_with_prompt_and_tier_permissions(self):
        import capabilities as caps
        cfg = caps.render_opencode({}, caps.load(), [], {"writer": self.AGENT})
        e = cfg["agent"]["writer"]
        self.assertEqual(e["prompt"], "Do the work exactly.")
        self.assertEqual(e["description"], "Types fast")
        self.assertEqual(e["permission"]["browser_use_*"], "deny")   # the tier's (rw) deny-all, kept

    def test_a_role_gets_capability_variants_like_a_tier(self):
        import capabilities as caps
        cfg = caps.render_opencode({}, caps.load(), [["browser_use"]], {"writer": self.AGENT})
        self.assertIn("writer--on-browser_use", cfg["agent"])
        perm = cfg["agent"]["writer--on-browser_use"]["permission"]
        self.assertNotIn("browser_use_*", perm)                                   # allowed in this variant
        self.assertEqual(cfg["agent"]["writer--on-browser_use"]["prompt"], "Do the work exactly.")
        self.assertEqual(cfg["agent"]["writer"]["permission"]["browser_use_*"], "deny")   # the plain role untouched


class RestartAgent(unittest.TestCase):
    def setUp(self):
        self.dir = os.path.join(engine.STATE, "agents")   # restart_run resumes in a new process: it must see this on disk
        os.makedirs(self.dir, exist_ok=True)
        _write_agent(self.dir, "qa-reviewer", "sonnet", "sh")
        self.addCleanup(lambda: os.remove(os.path.join(self.dir, "qa-reviewer.md")))

    def test_restart_can_switch_the_step_to_another_agent(self):
        d = tempfile.mkdtemp()
        r, _, _ = run("steps:\n - id: a\n   agent: {model: flash, tier: ro}\n   prompt: hi\n", workdir=d)
        self.assertEqual(r.state["status"], "passed", r.state)
        res = engine.restart_run(r.id, "a", agent="qa-reviewer")
        self.assertTrue(res["ok"], res)
        st = _wait_done(r.id)
        self.assertEqual(st["status"], "passed", st)
        last = _calls()[-1].split("|")
        self.assertEqual(last[0], "sonnet")
        self.assertEqual(last[3], "qa-reviewer")


class Tools(unittest.TestCase):
    def test_agent_list_tool_lists_agents(self):
        import server
        out = server.agent_list()
        names = {a["name"] for a in out["agents"]}
        self.assertTrue({"planner", "writer", "reviewer", "scout"} <= names)
        a = next(x for x in out["agents"] if x["name"] == "writer")
        self.assertEqual(a["model"], "flash"); self.assertEqual(a["tier"], "rw"); self.assertEqual(a["source"], "shipped")
        self.assertTrue(a["description"])
        self.assertNotIn("problems", out)

        broken = tempfile.mkdtemp()
        open(os.path.join(broken, "broken.md"), "w").write("---\ndescription: x\ntier: rw\n---\nbody\n")
        with mock.patch.object(engine, "AGENT_DIRS", (("yours", broken),) + engine.AGENT_DIRS):
            out2 = server.agent_list()
        self.assertTrue(any("broken.md" in p for p in out2.get("problems", [])), out2)


class StatsStepRows(unittest.TestCase):
    def test_stats_step_rows_carry_the_agent(self):
        import stats
        from test_stats import make_run
        events = [{"seq": 1, "event": "run.start"}, {"seq": 2, "event": "run.end"}]
        make_run("agent-run-1", "passed", [{"id": "review", "type": "agent", "status": "passed", "runs": 3, "model": "sonnet", "agent": "reviewer"}],
                 events, dir_name="/agent-test-dir", workflow_name="agent-test-wf")
        make_run("agent-run-2", "passed", [{"id": "review", "type": "agent", "status": "passed", "runs": 3, "model": "sonnet"}],
                 events, dir_name="/agent-test-dir", workflow_name="agent-test-wf")
        result = stats.stats(dir="/agent-test-dir")
        rows = {(r["step"], r["agent"], r["model"]): r for r in result["steps"]}
        self.assertIn(("review", "reviewer", "sonnet"), rows, rows)
        self.assertIn(("review", "", "sonnet"), rows, rows)
        self.assertEqual(rows[("review", "reviewer", "sonnet")]["turns"], 3)
        self.assertEqual(rows[("review", "", "sonnet")]["turns"], 3)


if __name__ == "__main__":
    unittest.main()
