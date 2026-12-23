import json, os, sys, tempfile, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "mcp"))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "skills", "delegating-to-cheap-models"))
sys.path.insert(0, HERE)
import _env  # noqa: E402,F401  (temp state folder and fake agents.sh before engine is imported)

report = engine = yaml = None


def setUpModule():
    # imported here, not at module import: other files set DELEGATE_STATE before they import engine
    global report, engine, yaml
    import engine as e, report as rep, yaml as y
    engine, report, yaml = e, rep, y


class Base(unittest.TestCase):
    def setUp(self):
        engine.app_log()   # bind the logger to the shared state before STATE is patched, so later tests find delegate.log
        self.tmp = tempfile.mkdtemp()
        self.state = os.path.join(self.tmp, "state"); os.makedirs(self.state, exist_ok=True)
        for name, val in (("STATE", self.state), ("RUNS", os.path.join(self.state, "runs")),
                          ("USER_WORKFLOWS", os.path.join(self.state, "workflows"))):
            p = mock.patch.object(engine, name, val); p.start(); self.addCleanup(p.stop)

    def api(self, method, path, body=None, query=None):
        raw = json.dumps(body).encode() if body is not None else None
        return report.api(method, path, query or {}, raw)

    def shipped(self, name):
        return open(os.path.join(engine.BUILTIN_WORKFLOWS, name + ".yaml")).read()

    def mine(self, name):
        return os.path.join(engine.USER_WORKFLOWS, name + ".yaml")


class Dump(Base):
    def test_dump_round_trips_every_shipped_workflow(self):
        files = sorted(f for f in os.listdir(engine.BUILTIN_WORKFLOWS) if f.endswith(".yaml"))
        self.assertTrue(files)
        for f in files:
            text = self.shipped(f[:-5])
            doc, help_ = yaml.safe_load(text), engine.var_help(text)
            dump = engine.dump_workflow(doc, help_)
            self.assertEqual(yaml.safe_load(dump), doc, f)
            self.assertEqual(engine.var_help(dump), help_, f)

    def test_dump_writes_prompts_as_blocks(self):
        doc = {"name": "x", "vars": {}, "steps": [{"id": "one", "agent": "writer", "prompt": "first line\nsecond line"}]}
        text = engine.dump_workflow(doc)
        self.assertIn("prompt: |", text)
        self.assertEqual(yaml.safe_load(text), doc)


class Save(Base):
    def test_save_writes_the_persons_copy_and_it_wins(self):
        doc = yaml.safe_load(self.shipped("write-review"))
        doc["steps"][0]["max"] = 2
        status, obj = self.api("POST", "/wf/def/save", {"name": "write-review", "doc": doc})
        self.assertEqual(status, 200)
        self.assertTrue(obj["saved"])
        self.assertEqual(obj["file"], self.mine("write-review"))
        self.assertTrue(os.path.isfile(self.mine("write-review")))
        self.assertEqual(yaml.safe_load(engine.load_named("write-review"))["steps"][0]["max"], 2)
        self.assertEqual(yaml.safe_load(self.shipped("write-review"))["steps"][0]["max"], 3)

    def test_save_refuses_a_broken_workflow(self):
        status, obj = self.api("POST", "/wf/def/save", {"name": "broken", "doc": {"steps": [{"id": "one"}]}})
        self.assertEqual(status, 400)
        self.assertIn("error", obj)
        self.assertFalse(os.path.exists(self.mine("broken")))
        status, obj = self.api("POST", "/wf/def/save", {"name": "../etc/passwd", "doc": {"steps": [{"id": "one", "shell": "true"}]}})
        self.assertEqual(status, 400)
        self.assertIn("error", obj)

    def test_save_does_not_write_what_validate_filled_in(self):
        doc = {"description": "d", "vars": {}, "steps": [{"id": "one", "agent": "writer", "prompt": "do it"}]}
        status, obj = self.api("POST", "/wf/def/save", {"name": "mine", "doc": doc})
        self.assertEqual(status, 200)
        text = open(self.mine("mine")).read()
        self.assertIn("agent: writer", text)
        self.assertEqual(yaml.safe_load(text)["steps"][0]["agent"], "writer")

    def test_reset_removes_only_the_copy(self):
        doc = yaml.safe_load(self.shipped("write-review"))
        self.assertEqual(self.api("POST", "/wf/def/save", {"name": "write-review", "doc": doc})[0], 200)
        self.assertTrue(os.path.isfile(self.mine("write-review")))
        status, obj = self.api("POST", "/wf/def/reset", {"name": "write-review"})
        self.assertEqual((status, obj), (200, {"reset": True}))
        self.assertFalse(os.path.exists(self.mine("write-review")))
        self.assertEqual(self.api("POST", "/wf/def/reset", {"name": "write-review"})[1], {"reset": False})
        status, obj = self.api("POST", "/wf/def/reset", {"name": "quick-nothing"})
        self.assertEqual(status, 400)
        self.assertIn("error", obj)


class WfDefProperties(Base):
    """ADR 0010 decision 7: what `/wf/def` gets for one workflow also carries its properties - its own
    `properties:` plus any house rule - each proven, broken or cannot be shown."""
    def test_carries_a_proven_property_and_a_broken_house_rule(self):
        doc = {"steps": [{"id": "send", "shell": "true", "tags": ["outward"]}],
               "properties": [{"never": "#nope", "name": "own"}]}
        status, obj = self.api("POST", "/wf/def/save", {"name": "with-props", "doc": doc})
        self.assertEqual(status, 200, obj)
        path = os.path.join(engine.STATE, "properties.yaml")
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
        open(path, "w").write("- only_after: {what: '#outward', first: '#approval'}\n  name: house\n")
        status, obj = self.api("GET", "/wf/def", query={"name": "with-props"})
        self.assertEqual(status, 200, obj)
        by_name = {p["name"]: p for p in obj["properties"]}
        self.assertEqual(by_name["own"]["verdict"], "proven")
        self.assertEqual(by_name["house"]["verdict"], "broken")

    def test_a_workflow_with_no_properties_carries_an_empty_list(self):
        doc = {"steps": [{"id": "a", "shell": "true"}]}
        status, obj = self.api("POST", "/wf/def/save", {"name": "no-props", "doc": doc})
        self.assertEqual(status, 200, obj)
        status, obj = self.api("GET", "/wf/def", query={"name": "no-props"})
        self.assertEqual(status, 200, obj)
        self.assertEqual(obj["properties"], [])

    def test_a_workflow_that_cannot_be_checked_carries_no_properties_instead_of_breaking(self):
        # written by hand, bypassing /wf/def/save's own validate(): a malformed property entry
        os.makedirs(engine.USER_WORKFLOWS, exist_ok=True)
        open(self.mine("bad-props"), "w").write("steps:\n - id: a\n   shell: 'true'\nproperties:\n - at_most: {what: x}\n")
        status, obj = self.api("GET", "/wf/def", query={"name": "bad-props"})
        self.assertEqual(status, 200, obj)
        self.assertEqual(obj["properties"], [])


class Agents(Base):
    def test_agents_lists_the_shipped_agents(self):
        status, obj = self.api("GET", "/wf/agents")
        self.assertEqual(status, 200)
        by = {a["name"]: a for a in obj["agents"]}
        for name in ("planner", "reviewer", "scout", "writer"):
            self.assertIn(name, by)
            self.assertTrue(by[name]["model"], name)
            self.assertTrue(by[name]["tier"], name)
            self.assertIn("description", by[name])


class RunControl(Base):
    def test_restart_accept_pause_report_an_unknown_run_as_400(self):
        for path, body in (("/wf/restart", {"id": "nope", "step": "write", "note": ""}),
                           ("/wf/accept", {"id": "nope", "loop": None}),
                           ("/wf/pause", {"id": "nope"})):
            status, obj = self.api("POST", path, body)
            self.assertEqual(status, 400, path)
            self.assertIn("error", obj, path)


if __name__ == "__main__":
    unittest.main()
