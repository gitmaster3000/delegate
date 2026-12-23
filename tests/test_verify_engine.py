"""The engine uses `mcp/verify/` before a run (ADR 0010, decisions 3, 4 and 6): a workflow's own `properties:`
are proven at save and at start (`validate`), and house rules - the project's and the machine's
`properties.yaml` - refuse the start of any top-level run that breaks one. Watching a run while it goes on is
the next task, not this one."""
import os, subprocess, sys, tempfile, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "mcp"))

sys.path.insert(0, HERE)
import _env  # noqa: E402  (temp state folder and fake agents.sh, shared by every test file)
TMP = _env.TMP
import engine  # noqa: E402


def save(name, text):
    """Write a saved workflow into the test state folder, as a user would."""
    os.makedirs(engine.USER_WORKFLOWS, exist_ok=True)
    open(os.path.join(engine.USER_WORKFLOWS, name + ".yaml"), "w").write(text)


HOLDS = ("steps:\n - id: approve\n   shell: 'true'\n   tags: [approval]\n"
         " - id: send\n   shell: 'true'\n   tags: [outward]\n"
         "properties:\n - only_after: {what: '#outward', first: '#approval'}\n   name: rule\n")
BREAKS = ("steps:\n - id: send\n   shell: 'true'\n   tags: [outward]\n"
          "properties:\n - only_after: {what: '#outward', first: '#approval'}\n   name: rule\n")


class PropertyThatHolds(unittest.TestCase):
    def test_workflow_with_a_property_that_holds_validates(self):
        doc = engine.validate(engine.parse(HOLDS))
        self.assertIn("properties", doc)


class PropertyThatIsBroken(unittest.TestCase):
    def test_refused_with_the_name_and_the_path(self):
        with self.assertRaises(engine.WorkflowError) as c:
            engine.validate(engine.parse(BREAKS))
        msg = "; ".join(c.exception.errors)
        self.assertIn("rule", msg)
        self.assertIn("is broken", msg)
        self.assertIn("send", msg)


class BadlyWrittenProperty(unittest.TestCase):
    def test_refused_naming_the_entry(self):
        text = "steps:\n - id: a\n   shell: 'true'\nproperties:\n - never: 5\n"
        with self.assertRaises(engine.WorkflowError) as c:
            engine.validate(engine.parse(text))
        self.assertTrue(any("property 0" in e for e in c.exception.errors), c.exception.errors)


class NoPropertiesBuildsNoModel(unittest.TestCase):
    def test_a_workflow_without_properties_never_calls_build(self):
        with mock.patch.object(engine.verify, "build") as b:
            engine.validate(engine.parse("steps:\n - id: a\n   shell: 'true'\n"))
        b.assert_not_called()


class ProjectHouseRule(unittest.TestCase):
    def test_refuses_the_start_of_a_run_that_breaks_it(self):
        save("hr_proj_bad", "steps:\n - id: send\n   shell: 'true'\n   tags: [outward]\n")
        project = tempfile.mkdtemp()
        os.makedirs(os.path.join(project, ".delegate"))
        rule_path = os.path.join(project, ".delegate", "properties.yaml")
        open(rule_path, "w").write("- only_after: {what: '#outward', first: '#approval'}\n  name: rule\n")
        r = engine.start_run("hr_proj_bad", {}, project)
        self.assertFalse(r.get("started"), r)
        msg = " ".join(r["errors"])
        self.assertIn("rule", msg); self.assertIn("is broken", msg)
        self.assertIn(f"(house rule, {rule_path})", msg)

    def test_lets_a_run_that_keeps_it_start(self):
        save("hr_proj_ok", HOLDS.split("properties:")[0])   # same two steps, no properties of its own
        project = tempfile.mkdtemp()
        os.makedirs(os.path.join(project, ".delegate"))
        open(os.path.join(project, ".delegate", "properties.yaml"), "w").write(
            "- only_after: {what: '#outward', first: '#approval'}\n  name: rule\n")
        with mock.patch.object(engine, "_spawn", return_value=os.getpid()):
            r = engine.start_run("hr_proj_ok", {}, project)
        self.assertTrue(r.get("started"), r)


class MachineHouseRule(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(engine.STATE, "properties.yaml")
        self.addCleanup(lambda: os.path.exists(self.path) and os.remove(self.path))

    def test_refuses_the_start_of_a_run_that_breaks_it(self):
        save("hr_mach_bad", "steps:\n - id: send\n   shell: 'true'\n   tags: [outward]\n")
        open(self.path, "w").write("- only_after: {what: '#outward', first: '#approval'}\n  name: rule\n")
        r = engine.start_run("hr_mach_bad", {}, TMP)
        self.assertFalse(r.get("started"), r)
        msg = " ".join(r["errors"])
        self.assertIn("rule", msg); self.assertIn(f"(house rule, {self.path})", msg)

    def test_lets_a_run_that_keeps_it_start(self):
        save("hr_mach_ok", HOLDS.split("properties:")[0])
        open(self.path, "w").write("- only_after: {what: '#outward', first: '#approval'}\n  name: rule\n")
        with mock.patch.object(engine, "_spawn", return_value=os.getpid()):
            r = engine.start_run("hr_mach_ok", {}, TMP)
        self.assertTrue(r.get("started"), r)

    def test_a_broken_house_file_is_reported_by_name(self):
        open(self.path, "w").write("not: a list\n")
        with self.assertRaises(engine.WorkflowError) as c:
            engine.house_properties(None)
        self.assertTrue(any(self.path in e for e in c.exception.errors), c.exception.errors)

    def test_a_badly_written_entry_refuses_the_start_instead_of_crashing(self):
        save("hr_mach_entry_bad", "steps:\n - id: a\n   shell: 'true'\n")
        open(self.path, "w").write("- at_most: {what: x}\n")
        r = engine.start_run("hr_mach_entry_bad", {}, TMP)
        self.assertFalse(r.get("started"), r)
        self.assertTrue(any(self.path in e and "property 0" in e for e in r["errors"]), r["errors"])


class ChildRunSkipsHouseRules(unittest.TestCase):
    def test_a_child_run_is_not_refused_by_a_house_rule_on_its_own(self):
        path = os.path.join(engine.STATE, "properties.yaml")
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
        os.makedirs(engine.STATE, exist_ok=True)
        open(path, "w").write("- only_after: {what: '#outward', first: '#approval'}\n  name: rule\n")
        save("hr_child", "steps:\n - id: send\n   shell: 'true'\n   tags: [outward]\n")
        with mock.patch.object(engine, "_spawn", return_value=os.getpid()):
            r = engine.start_run("hr_child", {}, TMP,
                                  parent={"run_id": "top", "step": "s", "depth": 0, "origin": None})
        self.assertTrue(r.get("started"), r)


class VerifyWorkflowFindings(unittest.TestCase):
    def test_returns_the_findings_with_from(self):
        doc = engine.parse("steps:\n - id: a\n   shell: 'true'\nproperties:\n - never: '#pays'\n   name: own\n")
        project = tempfile.mkdtemp()
        os.makedirs(os.path.join(project, ".delegate"))
        open(os.path.join(project, ".delegate", "properties.yaml"), "w").write("- never: '#pays'\n  name: proj\n")
        path = os.path.join(engine.STATE, "properties.yaml")
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
        open(path, "w").write("- never: '#pays'\n  name: mach\n")
        findings = engine.verify_workflow(doc, project)
        by_from = {f["from"]: f for f in findings}
        self.assertEqual(set(by_from), {"workflow", "project", "machine"})
        self.assertEqual(by_from["workflow"]["name"], "own")
        self.assertEqual(by_from["project"]["name"], "proj")
        self.assertEqual(by_from["machine"]["name"], "mach")
        self.assertEqual(by_from["workflow"]["verdict"], "proven")


class CommandLine(unittest.TestCase):
    def _write(self, text):
        f = tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False)
        f.write(text); f.close()
        return f.name

    def test_proven_prints_the_name_and_exits_zero(self):
        path = self._write("steps:\n - id: a\n   shell: 'true'\nproperties:\n - never: '#nope'\n   name: rule\n")
        r = subprocess.run([sys.executable, os.path.join(engine.HERE, "engine.py"), "verify", path],
                            capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("proven", r.stdout); self.assertIn("rule", r.stdout)

    def test_broken_prints_the_path_and_exits_one(self):
        path = self._write(BREAKS)
        r = subprocess.run([sys.executable, os.path.join(engine.HERE, "engine.py"), "verify", path],
                            capture_output=True, text=True)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("broken", r.stdout); self.assertIn("send", r.stdout); self.assertIn("rule", r.stdout)

    def test_cannot_be_shown_prints_the_name(self):
        path = self._write("steps:\n - id: a\n   workflow: ghost\nproperties:\n - never: '#pays'\n   name: rule\n")
        r = subprocess.run([sys.executable, os.path.join(engine.HERE, "engine.py"), "verify", path],
                            capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("cannot be shown", r.stdout); self.assertIn("rule", r.stdout)

    def test_a_badly_written_property_prints_a_message_instead_of_a_traceback(self):
        path = self._write("steps:\n - id: a\n   shell: 'true'\nproperties:\n - at_most: {what: x}\n")
        r = subprocess.run([sys.executable, os.path.join(engine.HERE, "engine.py"), "verify", path],
                            capture_output=True, text=True)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("property 0", r.stdout)
        self.assertNotIn("Traceback", r.stdout + r.stderr)


class ShippedWorkflowsStillValidate(unittest.TestCase):
    def test_every_file_in_workflows_still_validates(self):
        for w in engine.list_named():
            engine.validate(engine.parse(engine.load_named(w["name"])))


if __name__ == "__main__":
    unittest.main()
