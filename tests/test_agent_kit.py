"""An agent has skills, tools and memory. Brief D of docs/superpowers/plans/2026-11-14-controller-tools.md."""
import glob, os, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "mcp"))
sys.path.insert(0, HERE)
import _env  # noqa: E402  (temp state folder and fake agents.sh, shared by every test file)
import engine  # noqa: E402
from test_chain import run, save  # noqa: E402


def _write_file_agent(d, name, model="flash", tier="ro", desc="a test agent", body="Do the work.", memory=None, tools=None):
    os.makedirs(d, exist_ok=True)
    front = f"description: {desc}\nmodel: {model}\ntier: {tier}\n"
    if memory is not None: front += f"memory: {memory}\n"
    if tools: front += f"tools: {', '.join(tools)}\n"
    open(os.path.join(d, name + ".md"), "w").write(f"---\n{front}---\n{body}\n")


def _write_folder_agent(d, name, model="flash", tier="ro", desc="a test agent", body="Do the work.", memory=None, tools=None, skills=None):
    folder = os.path.join(d, name)
    os.makedirs(folder, exist_ok=True)
    front = f"description: {desc}\nmodel: {model}\ntier: {tier}\n"
    if memory is not None: front += f"memory: {memory}\n"
    if tools: front += f"tools: {', '.join(tools)}\n"
    open(os.path.join(folder, "AGENT.md"), "w").write(f"---\n{front}---\n{body}\n")
    for sk in skills or []:
        sd = os.path.join(folder, "skills", sk["name"])
        os.makedirs(sd, exist_ok=True)
        sfront = f"name: {sk['name']}\n" + (f"description: {sk['description']}\n" if sk.get("description") is not None else "")
        open(os.path.join(sd, "SKILL.md"), "w").write(f"---\n{sfront}---\n{sk.get('text', 'Do this.')}\n")
    return folder


def _prompt_file(r, sid):
    return sorted(glob.glob(os.path.join(r.dir, "steps", f"*-{sid}.prompt.md")))[-1]


def _clear_fake_reply():
    os.environ.pop("FAKE_REPLY", None)


class FolderAgents(unittest.TestCase):
    def test_a_folder_agent_loads_with_its_skills(self):
        d = tempfile.mkdtemp()
        _write_folder_agent(d, "myagent", skills=[{"name": "useit", "description": "Use it well", "text": "Step 1. Step 2."}])
        with mock.patch.object(engine, "AGENT_DIRS", (("fixture", d),)):
            agents = engine.load_agents()
            self.assertEqual(engine.agent_problems(), [])
        a = agents["myagent"]
        self.assertEqual(a["folder"], os.path.join(d, "myagent"))
        self.assertEqual(len(a["skills"]), 1)
        sk = a["skills"][0]
        self.assertEqual(sk["name"], "useit"); self.assertEqual(sk["description"], "Use it well")
        self.assertTrue(sk["path"].endswith("SKILL.md"))
        self.assertIn("Step 1. Step 2.", sk["text"])

    def test_a_folder_wins_over_a_file_of_the_same_name_and_it_is_said(self):
        d = tempfile.mkdtemp()
        _write_file_agent(d, "dup", model="fromfile", tier="ro")
        _write_folder_agent(d, "dup", model="fromfolder", tier="rw")
        with mock.patch.object(engine, "AGENT_DIRS", (("fixture", d),)):
            agents, problems = engine.load_agents(), engine.agent_problems()
        self.assertEqual(agents["dup"]["model"], "fromfolder")
        self.assertIsNotNone(agents["dup"]["folder"])
        self.assertTrue(any("dup" in p and "folder wins" in p for p in problems), problems)

    def test_a_wrong_memory_or_a_skill_without_description_is_named(self):
        d = tempfile.mkdtemp()
        _write_file_agent(d, "badmem", memory="whenever")
        _write_folder_agent(d, "badskill", skills=[{"name": "nodesc", "description": None, "text": "x"}])
        with mock.patch.object(engine, "AGENT_DIRS", (("fixture", d),)):
            agents, problems = engine.load_agents(), engine.agent_problems()
        self.assertNotIn("badmem", agents)
        self.assertTrue(any("badmem.md" in p for p in problems), problems)
        self.assertIn("badskill", agents)   # the agent itself still loads; only its bad skill is dropped
        self.assertEqual(agents["badskill"]["skills"], [])
        self.assertTrue(any("nodesc" in p and "SKILL.md" in p for p in problems), problems)


class PromptKit(unittest.TestCase):
    def test_the_prompt_carries_skills_and_memory_before_the_workflows_prompt(self):
        d = tempfile.mkdtemp()
        agents_dir = tempfile.mkdtemp()
        _write_folder_agent(agents_dir, "kitagent", memory="both",
                             skills=[{"name": "s1", "description": "Does a thing", "text": "Follow these steps exactly."}])
        with mock.patch.object(engine, "AGENT_DIRS", (("fixture", agents_dir),)):
            self.assertTrue(engine.agent_remember("kitagent", "remembered fact A")["ok"])
            self.assertTrue(engine.agent_remember("kitagent", "remembered fact B", dir=d)["ok"])
            text = "steps:\n - id: a\n   agent: kitagent\n   prompt: DO THE THING NOW\n"
            r, _, _ = run(text, workdir=d)
        self.assertEqual(r.state["status"], "passed", r.state)
        content = open(_prompt_file(r, "a")).read()
        self.assertIn("Follow these steps exactly.", content)
        self.assertIn("remembered fact A", content); self.assertIn("remembered fact B", content)
        i1, i2, i3, i4 = (content.index(s) for s in ("Your skills", "What you remember", "REMEMBER:", "DO THE THING NOW"))
        self.assertTrue(i1 < i2 < i3 < i4, content)

    def test_skills_over_the_limit_are_listed_with_their_path(self):
        agent_def = {"name": "x", "memory": "none", "skills": [
            {"name": "s1", "description": "d1", "path": "/p/s1/SKILL.md", "text": "A" * 50},
            {"name": "s2", "description": "d2", "path": "/p/s2/SKILL.md", "text": "B" * 13000},
        ]}
        block = engine.agent_kit(agent_def, "/proj")
        self.assertIn("A" * 50, block)
        self.assertNotIn("B" * 13000, block)
        self.assertIn("/p/s2/SKILL.md", block)
        self.assertIn("Read it at", block)

    def test_an_agent_without_skills_or_memory_gets_its_prompt_unchanged(self):
        agents_dir = tempfile.mkdtemp()
        _write_file_agent(agents_dir, "plainagent")
        with mock.patch.object(engine, "AGENT_DIRS", (("fixture", agents_dir),)):
            text = "steps:\n - id: a\n   agent: plainagent\n   prompt: Hello world\n"
            r, _, _ = run(text)
        self.assertEqual(r.state["status"], "passed", r.state)
        content = open(_prompt_file(r, "a")).read()
        self.assertEqual(content, engine.TURN_CONTRACT + "Hello world")


class Remembering(unittest.TestCase):
    def test_remember_lines_are_added_once_to_the_right_file(self):
        agents_dir = tempfile.mkdtemp()
        _write_file_agent(agents_dir, "rememberer", memory="both")
        d = tempfile.mkdtemp()
        text = "steps:\n - id: a\n   agent: rememberer\n   prompt: do it\n"
        reply = "All done.\nREMEMBER: keep tests isolated\nREMEMBER(project): uses pytest markers\n"
        with mock.patch.object(engine, "AGENT_DIRS", (("fixture", agents_dir),)):
            try:
                r, ev, _ = run(text, workdir=d, env={"FAKE_REPLY": reply})
            finally: _clear_fake_reply()
            self.assertEqual(r.state["status"], "passed", r.state)
            self.assertTrue(any(e["event"] == "agent.remembered" for e in ev), ev)
            mem = engine.agent_memory("rememberer", d)
            self.assertIn("keep tests isolated", mem["agent"])
            self.assertIn("uses pytest markers", mem["project"])
            try:
                r2, _, _ = run(text, workdir=d, env={"FAKE_REPLY": reply})
            finally: _clear_fake_reply()
            self.assertEqual(r2.state["status"], "passed", r2.state)
        mem2 = engine.agent_memory("rememberer", d)
        self.assertEqual(mem2["agent"].count("keep tests isolated"), 1)
        self.assertEqual(mem2["project"].count("uses pytest markers"), 1)

    def test_a_kind_of_memory_the_agent_may_not_keep_is_dropped(self):
        agents_dir = tempfile.mkdtemp()
        _write_file_agent(agents_dir, "agentonly", memory="agent")
        d = tempfile.mkdtemp()
        text = "steps:\n - id: a\n   agent: agentonly\n   prompt: do it\n"
        reply = "Done.\nREMEMBER: fact1\nREMEMBER(project): fact2\n"
        with mock.patch.object(engine, "AGENT_DIRS", (("fixture", agents_dir),)):
            try:
                r, ev, _ = run(text, workdir=d, env={"FAKE_REPLY": reply})
            finally: _clear_fake_reply()
            self.assertEqual(r.state["status"], "passed", r.state)
            mem = engine.agent_memory("agentonly", d)
        self.assertIn("fact1", mem["agent"])
        self.assertEqual(mem["project"], "")
        self.assertTrue(any(e["event"] == "agent.memory.refused" for e in ev), ev)

    def test_project_memory_is_per_start_folder(self):
        agents_dir = tempfile.mkdtemp()
        _write_file_agent(agents_dir, "projo", memory="project")
        d1, d2 = tempfile.mkdtemp(), tempfile.mkdtemp()
        text = "steps:\n - id: a\n   agent: projo\n   prompt: do it\n"
        with mock.patch.object(engine, "AGENT_DIRS", (("fixture", agents_dir),)):
            try:
                r1, _, _ = run(text, workdir=d1, env={"FAKE_REPLY": "ok.\nREMEMBER(project): uses npm in d1\n"})
            finally: _clear_fake_reply()
            self.assertEqual(r1.state["status"], "passed", r1.state)
            try:
                r2, _, _ = run(text, workdir=d2, env={"FAKE_REPLY": "ok.\nREMEMBER(project): uses poetry in d2\n"})
            finally: _clear_fake_reply()
            self.assertEqual(r2.state["status"], "passed", r2.state)
            r3, _, _ = run(text, workdir=d1)   # a third run in d1: its prompt must show only d1's project memory
        self.assertEqual(r3.state["status"], "passed", r3.state)
        content = open(_prompt_file(r3, "a")).read()
        self.assertIn("uses npm in d1", content)
        self.assertNotIn("uses poetry in d2", content)


class Tools(unittest.TestCase):
    def test_an_agents_tool_is_enabled_for_its_step_and_missing_is_refused(self):
        agents_dir = tempfile.mkdtemp()
        _write_file_agent(agents_dir, "webber", tools=["browser_use"])
        _write_file_agent(agents_dir, "ghosttooluser", tools=["ghost-tool"])
        with mock.patch.object(engine, "AGENT_DIRS", (("fixture", agents_dir),)):
            text = "steps:\n - id: a\n   agent: webber\n   prompt: hi\n"
            r, _, calls = run(text)
            self.assertEqual(r.state["status"], "passed", r.state)
            self.assertEqual(calls[-1].split("|")[3], "webber--on-browser_use")

            save("agent-kit-tools-missing", "steps:\n - id: a\n   agent: ghosttooluser\n   prompt: hi\n")
            self.addCleanup(lambda: os.remove(os.path.join(engine.USER_WORKFLOWS, "agent-kit-tools-missing.yaml")))
            res = engine.start_run("agent-kit-tools-missing", {}, _env.TMP)
        self.assertFalse(res["started"], res)
        self.assertTrue(any("ghosttooluser" in e and "ghost-tool" in e and "not set up" in e for e in res["errors"]), res)


class ControllerCalls(unittest.TestCase):
    def test_agent_get_and_agent_remember_tools(self):
        agents_dir = tempfile.mkdtemp()
        _write_folder_agent(agents_dir, "gettable", memory="both",
                             skills=[{"name": "s1", "description": "d1", "text": "the whole skill text"}])
        d = tempfile.mkdtemp()
        with mock.patch.object(engine, "AGENT_DIRS", (("fixture", agents_dir),)):
            got = engine.agent_get("gettable")
            self.assertTrue(got["ok"], got)
            self.assertEqual(got["model"], "flash"); self.assertEqual(got["tier"], "ro")
            self.assertEqual(got["skills"], [{"name": "s1", "description": "d1"}])
            self.assertEqual(got["memory"], "both")
            self.assertEqual(got["memory_text"], {"agent": "", "project": ""})

            r1 = engine.agent_remember("gettable", "fact one")
            self.assertTrue(r1["ok"]); self.assertTrue(r1["added"])
            r2 = engine.agent_remember("gettable", "fact one")   # same text again: no duplicate
            self.assertTrue(r2["ok"]); self.assertFalse(r2["added"])
            r3 = engine.agent_remember("gettable", "project fact", dir=d)
            self.assertTrue(r3["ok"]); self.assertTrue(r3["added"])

            again = engine.agent_get("gettable", d)
            self.assertEqual(again["memory_text"]["agent"].count("fact one"), 1)
            self.assertIn("project fact", again["memory_text"]["project"])

            bad = engine.agent_remember("ghost", "x")
            self.assertFalse(bad["ok"]); self.assertIn("unknown agent", bad["error"])


if __name__ == "__main__":
    unittest.main()
