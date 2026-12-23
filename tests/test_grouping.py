"""Groups for runs and for saved workflows, and renaming a person's own workflow. Nothing starts a real agent."""
import json, os, shutil, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "mcp"))
sys.path.insert(0, os.path.join(ROOT, "skills", "delegating-to-cheap-models"))
sys.path.insert(0, HERE)
import _env  # noqa: E402  (temp state folder and fake agents.sh, shared by every test file)
import capabilities as caps  # noqa: E402
import cards  # noqa: E402
import engine  # noqa: E402
import report  # noqa: E402
import server  # noqa: E402
from test_chain import save  # noqa: E402


def request(rid): return json.load(open(os.path.join(engine.RUNS, rid, "request.json")))


class RunGroups(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(engine, "_spawn", lambda *a: 12345); p.start(); self.addCleanup(p.stop)
        self.tmp = tempfile.mkdtemp()

    def task(self, **kw): return engine.start_task("do it", "flash", workdir=self.tmp, **kw)["run_id"]

    def test_a_run_may_be_given_a_group_when_it_starts(self):
        self.assertEqual(request(self.task(group="Billing"))["group"], "Billing")
        res = engine.start_run("quick-task", {"task": "x"}, self.tmp, group="  Docs   work ")
        self.assertEqual(request(res["run_id"])["group"], "Docs work")
        self.assertIsNone(request(self.task()).get("group"))

    def test_set_group_stores_it_like_the_title_and_an_empty_one_takes_it_off(self):
        rid = self.task(title="Fix it")
        self.assertEqual(engine.set_group(rid, " Billing  fixes "), {"run_id": rid, "group": "Billing fixes"})
        self.assertEqual((request(rid)["group"], request(rid)["title"]), ("Billing fixes", "Fix it"))
        self.assertEqual(engine.set_group(rid, "x" * 100)["group"], "x" * 60)
        self.assertEqual(engine.set_group(rid, ""), {"run_id": rid, "group": ""})
        self.assertIsNone(request(rid)["group"])
        self.assertEqual(engine.set_group("20200101-000000-0000", "x"), {"errors": ["no run 20200101-000000-0000"]})

    def test_the_runs_list_and_the_cards_carry_the_group(self):
        rid = self.task(group="Billing"); other = self.task()
        rows = {r["run_id"]: r for r in engine.list_runs(50)}
        self.assertEqual((rows[rid]["group"], rows[other]["group"]), ("Billing", ""))
        for i in (rid, other): json.dump({"status": "passed", "steps": []}, open(os.path.join(engine.RUNS, i, "state.json"), "w"))
        self.assertEqual(cards.card(rid, "http://x")["group"], "Billing")
        self.assertEqual(cards.card(other, "http://x")["group"], "")

    def test_the_dashboard_the_pane_and_the_tools_set_it(self):
        rid = self.task()
        self.assertEqual(report.api("POST", "/wf/group", {}, json.dumps({"id": rid, "group": "Ops"}).encode())[0], 200)
        self.assertEqual(request(rid)["group"], "Ops")
        self.assertEqual(report.api("POST", "/wf/group", {}, json.dumps({"id": "nope", "group": "Ops"}).encode())[0], 400)
        self.assertEqual(cards.group(rid, "Pane")["group"], "Pane")
        self.assertEqual(server.workflow_group(rid, "Tool")["group"], "Tool")
        self.assertEqual(request(rid)["group"], "Tool")

    def test_the_start_tools_take_a_group(self):
        with mock.patch.object(engine, "start_task", return_value={"started": True}) as m:
            server.task_run("t", group="G")
        self.assertEqual(m.call_args.kwargs["group"], "G")
        with mock.patch.object(engine, "start_run", return_value={"started": True}) as m:
            server.workflow_run("quick-task", {"task": "x"}, group="G")
        self.assertEqual(m.call_args.kwargs["group"], "G")
        with mock.patch.object(engine, "start_run", return_value={"started": True}) as m:
            report._start({"workflow": "quick-task", "group": "G"})
        self.assertEqual(m.call_args.kwargs["group"], "G")
        with mock.patch.object(engine, "start_task", return_value={"started": True}) as m:
            report.api("POST", "/wf/task", {}, json.dumps({"task": "t", "group": "G"}).encode())
        self.assertEqual(m.call_args.kwargs["group"], "G")


WF = "name: {n}\ndescription: test\n{g}vars:\n  brief: null   # what to do\nsteps:\n  - id: a\n    shell: 'true'\n"


class WorkflowGroups(unittest.TestCase):
    def setUp(self):
        self.made = []
        self.addCleanup(lambda: [os.path.exists(p) and os.remove(p) for p in self.made])
        self.addCleanup(lambda: caps.set_workflow_group("quick-task", ""))

    def own(self, name, group=""):
        save(name, WF.format(n=name, g=f"group: {group}\n" if group else ""))
        self.made.append(os.path.join(engine.USER_WORKFLOWS, name + ".yaml"))

    def row(self, name): return next(w for w in engine.list_named() if w["name"] == name)

    def test_a_workflow_file_may_name_its_group_and_the_list_returns_it(self):
        self.own("grp_a", "Docs"); self.own("grp_b")
        self.assertEqual((self.row("grp_a")["group"], self.row("grp_b")["group"]), ("Docs", ""))
        engine.validate(engine.parse(open(self.made[0]).read()))   # the key is allowed

    def test_a_bad_group_in_a_file_is_refused_when_saved(self):
        with self.assertRaises(engine.WorkflowError):
            engine.save_named("grp_bad", {"name": "grp_bad", "group": 5, "steps": [{"id": "a", "shell": "true"}]})

    def test_setting_the_group_of_an_own_workflow_edits_its_file_and_keeps_the_var_help(self):
        self.own("grp_c")
        self.assertEqual(engine.set_workflow_group("grp_c", " Docs  and notes "), {"name": "grp_c", "group": "Docs and notes"})
        text = open(self.made[0]).read()
        self.assertIn("group: Docs and notes", text); self.assertIn("# what to do", text)
        self.assertEqual(self.row("grp_c")["group"], "Docs and notes")
        engine.set_workflow_group("grp_c", "")
        self.assertNotIn("group:", open(self.made[0]).read()); self.assertEqual(self.row("grp_c")["group"], "")

    def test_the_group_of_a_shipped_workflow_is_kept_in_the_preferences_not_in_its_file(self):
        before = open(engine.named_path("quick-task")).read()
        self.assertEqual(engine.set_workflow_group("quick-task", "Small jobs"), {"name": "quick-task", "group": "Small jobs"})
        self.assertEqual(open(engine.named_path("quick-task")).read(), before)
        self.assertEqual(self.row("quick-task")["group"], "Small jobs")
        self.assertEqual(caps.workflow_groups(), {"quick-task": "Small jobs"})

    def test_an_unknown_workflow_is_refused_in_words(self):
        self.assertEqual(engine.set_workflow_group("grp_none", "x"), {"errors": ['There is no saved workflow named "grp_none".']})

    def test_the_page_route_sets_it(self):
        self.own("grp_d")
        status, body = report.api("POST", "/wf/def/group", {}, json.dumps({"name": "grp_d", "group": "Docs"}).encode())
        self.assertEqual((status, body["group"]), (200, "Docs"))
        self.assertEqual(report.api("POST", "/wf/def/group", {}, json.dumps({"name": "zzz", "group": "Docs"}).encode())[0], 400)


class Rename(unittest.TestCase):
    def setUp(self):
        self.addCleanup(lambda: [os.remove(os.path.join(engine.USER_WORKFLOWS, f)) for f in os.listdir(engine.USER_WORKFLOWS) if f.startswith("ren_")])
        self.addCleanup(lambda: [caps.set_step_model(w, "*", "", "") for w in ("ren_old", "ren_new")])
        os.makedirs(engine.USER_WORKFLOWS, exist_ok=True)

    def file(self, n): return os.path.join(engine.USER_WORKFLOWS, n + ".yaml")

    def test_it_moves_the_file_and_the_name_inside_it(self):
        save("ren_old", WF.format(n="ren_old", g=""))
        self.assertEqual(engine.rename_workflow("ren_old", "ren_new"), {"name": "ren_new"})
        self.assertFalse(os.path.exists(self.file("ren_old")))
        self.assertIn("name: ren_new", open(self.file("ren_new")).read()); self.assertIn("# what to do", open(self.file("ren_new")).read())
        self.assertEqual(engine.named_path("ren_new"), self.file("ren_new"))

    def test_it_takes_the_saved_picks_the_group_and_the_triggers_along(self):
        save("ren_old", WF.format(n="ren_old", g=""))
        caps.set_step_model("ren_old", "*", "opus", "claude-code")
        saved = {"ren_old#1": {"on": True, "memory": {}, "runs": ["r1"], "refused": None}, "other#1": {"on": False}}
        with mock.patch.object(engine, "_read_triggers", return_value=saved), mock.patch.object(engine, "_write_triggers") as w:
            engine.rename_workflow("ren_old", "ren_new")
        self.assertEqual(set(w.call_args.args[0]), {"ren_new#1", "other#1"})
        self.assertEqual((caps.step_models("ren_new"), caps.step_engines("ren_new"), caps.step_models("ren_old")), ({"*": "opus"}, {"*": "claude-code"}, {}))

    def test_other_saved_workflows_that_call_it_follow_the_new_name(self):
        save("ren_old", WF.format(n="ren_old", g=""))
        save("ren_caller", "name: ren_caller\nsteps:\n  - id: c\n    workflow: ren_old   # the child\n    vars: {brief: x}\n  - id: d\n    workflow: 'ren_old_other'\n")
        engine.rename_workflow("ren_old", "ren_new")
        text = open(self.file("ren_caller")).read()
        self.assertIn("workflow: ren_new   # the child", text); self.assertIn("ren_old_other", text)   # a longer name is not touched

    def test_refusals_are_one_plain_line_and_change_nothing(self):
        save("ren_old", WF.format(n="ren_old", g="")); save("ren_new", WF.format(n="ren_new", g=""))
        for old, new, line in (("ren_old", "ren_new", 'A workflow named "ren_new" already exists. Pick another name.'),
                               ("ren_old", "quick-task", 'A workflow named "quick-task" already exists. Pick another name.'),
                               ("ren_old", "a b", '"a b" is not a name that can be used. Use letters, numbers, - and _.'),
                               ("ren_old", "", '"" is not a name that can be used. Use letters, numbers, - and _.'),
                               ("quick-task", "ren_quick", '"quick-task" ships with the plugin, so it cannot be renamed. Only workflows you made yourself can.'),
                               ("ren_gone", "ren_x", 'There is no saved workflow named "ren_gone".')):
            self.assertEqual(engine.rename_workflow(old, new), {"errors": [line]}, (old, new))
        self.assertTrue(os.path.exists(self.file("ren_old")))

    def test_your_own_copy_of_a_shipped_workflow_cannot_be_renamed_either(self):
        save("quick-task", WF.format(n="quick-task", g=""))
        self.addCleanup(lambda: os.remove(self.file("quick-task")))
        self.assertIn("ships with the plugin", engine.rename_workflow("quick-task", "ren_mine")["errors"][0])

    def test_the_page_route(self):
        save("ren_old", WF.format(n="ren_old", g=""))
        status, body = report.api("POST", "/wf/def/rename", {}, json.dumps({"name": "ren_old", "to": "ren_new"}).encode())
        self.assertEqual((status, body), (200, {"name": "ren_new"}))
        self.assertEqual(report.api("POST", "/wf/def/rename", {}, json.dumps({"name": "ren_old", "to": "ren_new"}).encode())[0], 400)


if __name__ == "__main__":
    unittest.main()
