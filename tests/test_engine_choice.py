"""The engine is chosen next to the model, wherever a model can be chosen (docs/adr/0012): agent files, workflow steps, tasks,
restart, follow-ups, the tools and the dashboard's routes. Nothing starts a real engine: the fake agents.sh records `-E`."""
import json, os, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "mcp"))
sys.path.insert(0, os.path.join(ROOT, "skills", "delegating-to-cheap-models"))
sys.path.insert(0, HERE)
import _env  # noqa: E402  (temp state folder and fake agents.sh, shared by every test file)
import engine  # noqa: E402
import engines  # noqa: E402
from test_chain import run  # noqa: E402
from test_control import _wait_done, _calls  # noqa: E402

CLAUDE = "Claude Code only runs Claude models (haiku, sonnet, opus, fable); \"flash\" is not one. Pick a Claude model, or choose the OpenCode engine."
UNKNOWN = 'The engine "turbo" is not known. The engines are: OpenCode (opencode), Claude Code (claude-code) and Codex (codex).'


def agent_file(d, name, model, engine_=None, tier="ro"):
    os.makedirs(d, exist_ok=True)
    extra = f"engine: {engine_}\n" if engine_ is not None else ""
    open(os.path.join(d, name + ".md"), "w").write(f"---\ndescription: a test agent\nmodel: {model}\ntier: {tier}\n{extra}---\nDo the work exactly.\n")


def engine_of(call): return call.split("|")[5]


class Registry(unittest.TestCase):
    def test_the_engines_in_one_place_with_plain_labels(self):
        self.assertEqual(list(engines.ENGINES), ["opencode", "claude-code", "codex"])
        self.assertEqual(engines.DEFAULT, "opencode")
        self.assertEqual(engines.ENGINES["opencode"]["label"], "OpenCode: light start")
        self.assertTrue(engines.ENGINES["claude-code"]["label"].startswith("Claude Code: your own Claude setup (plugins, skills, subagents)"))
        self.assertIn("heavier per turn", engines.ENGINES["claude-code"]["label"])

    def test_the_catalog_filters_models_by_engine(self):
        with mock.patch.dict(os.environ, {"DELEGATE_ENGINE_BIN": os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_engine.py")}):
            cat = {e["id"]: e for e in engines.catalog(["flash", "pro", "sonnet"])}
        self.assertEqual(cat["opencode"]["models"], ["flash", "pro", "sonnet"])
        self.assertEqual(cat["claude-code"]["models"], ["haiku", "sonnet", "opus", "fable"])
        self.assertEqual((cat["opencode"]["claude_only"], cat["claude-code"]["claude_only"]), (False, True))

    def test_without_the_engine_command_only_opencode_is_offered(self):
        self.assertEqual([e["id"] for e in engines.catalog(["flash"])], ["opencode"])   # _env: there is no such command
        self.assertEqual((engines.offered_or_default("claude-code"), engines.offered_or_default("")), ("opencode", "opencode"))
        with mock.patch.dict(os.environ, {"DELEGATE_ENGINE_BIN": os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_engine.py")}):
            self.assertEqual(engines.offered(), ["opencode", "claude-code", "codex"])
            self.assertEqual(engines.offered_or_default("claude-code"), "claude-code")

    def test_the_settings_page_names_the_daemon_and_what_it_can_run(self):
        with mock.patch.dict(os.environ, {"DELEGATE_ENGINE_BIN": engines.BUNDLED, "QOVE_CLAUDE_PATH": sys.executable, "QOVE_CODEX_PATH": "/absent"}), mock.patch.dict(engines._found, clear=True):
            d = engines.daemon()
        self.assertEqual((d["path"], d["bundled"], d["engines"]), (engines.BUNDLED, True, [("Claude Code", sys.executable), ("Codex", "")]))
        self.assertRegex(d["version"], r"^qove-daemon \d")

    def test_refusal_lines(self):
        self.assertEqual(engines.refusal("turbo", "opus"), UNKNOWN)
        self.assertEqual(engines.refusal("claude-code", "flash"), CLAUDE)
        for ok in (("", "flash"), ("opencode", "flash"), ("opencode", "opus"), ("claude-code", "opus"), ("claude-code", "claude-opus-5-5"), ("claude-code", "")):
            self.assertEqual(engines.refusal(*ok), "", ok)


class AgentFiles(unittest.TestCase):
    def load(self, d):
        with mock.patch.object(engine, "AGENT_DIRS", (("fixture", d),)):
            return engine.load_agents(), engine.agent_problems()

    def test_an_agent_file_may_name_its_engine(self):
        d = tempfile.mkdtemp(); agent_file(d, "deep", "opus", "claude-code"); agent_file(d, "plain", "flash")
        agents, problems = self.load(d)
        self.assertEqual((agents["deep"]["engine"], agents["plain"]["engine"]), ("claude-code", ""))
        self.assertEqual(problems, [])

    def test_a_bad_engine_in_an_agent_file_leaves_it_out_and_says_why(self):
        d = tempfile.mkdtemp(); agent_file(d, "odd", "opus", "turbo"); agent_file(d, "mixed", "flash", "claude-code")
        agents, problems = self.load(d)
        self.assertNotIn("odd", agents); self.assertNotIn("mixed", agents)
        self.assertTrue(any("odd.md" in p and UNKNOWN in p for p in problems), problems)
        self.assertTrue(any("mixed.md" in p and CLAUDE in p for p in problems), problems)

    def test_the_agent_form_text_carries_the_engine(self):
        text = engine._agent_text({"description": "d", "model": "opus", "engine": "claude-code", "tier": "ro", "memory": "none", "instructions": "x"})
        self.assertIn("engine: claude-code\n", text)
        self.assertNotIn("engine:", engine._agent_text({"description": "d", "model": "flash", "tier": "ro", "memory": "none", "instructions": "x"}))

    def test_the_tools_list_the_engine(self):
        import server
        d = tempfile.mkdtemp(); agent_file(d, "deep", "opus", "claude-code")
        with mock.patch.object(engine, "AGENT_DIRS", (("yours", d),)):
            a = next(x for x in server.agent_list()["agents"] if x["name"] == "deep")
            self.assertEqual(a["engine"], "claude-code")
            self.assertEqual(server.agent_get("deep")["engine"], "claude-code")


class Steps(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(); agent_file(self.dir, "deep", "opus", "claude-code")
        p = mock.patch.object(engine, "AGENT_DIRS", (("fixture", self.dir),)); p.start(); self.addCleanup(p.stop)

    def test_a_step_without_an_engine_runs_on_the_default_and_says_so(self):
        r, _, calls = run("steps:\n - id: a\n   agent: {model: flash, tier: ro}\n   prompt: hi\n")
        self.assertEqual(engine_of(calls[-1]), "")
        self.assertEqual(r.index["a"]["engine"], "opencode")

    def test_a_step_names_its_engine_and_the_launcher_gets_it(self):
        r, _, calls = run("steps:\n - id: a\n   agent: {model: opus, engine: claude-code, tier: ro}\n   prompt: hi\n")
        self.assertEqual(r.state["status"], "passed", r.state)
        self.assertEqual((engine_of(calls[-1]), calls[-1].split("|")[0], r.index["a"]["engine"]), ("claude-code", "opus", "claude-code"))

    def test_a_step_takes_its_agents_engine_and_may_override_it(self):
        r, _, calls = run("steps:\n - id: a\n   agent: deep\n   prompt: hi\n")
        self.assertEqual((engine_of(calls[-1]), r.index["a"]["engine"]), ("claude-code", "claude-code"))
        r, _, calls = run("steps:\n - id: a\n   agent: {name: deep, engine: opencode}\n   prompt: hi\n")
        self.assertEqual((engine_of(calls[-1]), r.index["a"]["engine"]), ("opencode", "opencode"))

    def test_the_engine_may_come_from_a_var(self):
        text = "vars: {eng: ''}\nsteps:\n - id: a\n   agent: {model: opus, engine: '{{vars.eng}}', tier: ro}\n   prompt: hi\n"
        _, _, calls = run(text); self.assertEqual(engine_of(calls[-1]), "")
        _, _, calls = run(text, {"eng": "claude-code"}); self.assertEqual(engine_of(calls[-1]), "claude-code")

    def test_quick_task_takes_an_engine_input_and_without_one_runs_on_the_default(self):
        text = engine.load_named("quick-task")
        _, _, calls = run(text, {"task": "x", "model": "opus", "engine": "claude-code"})
        self.assertEqual((calls[-1].split("|")[0], engine_of(calls[-1])), ("opus", "claude-code"))
        _, _, calls = run(text, {"task": "x", "model": "flash"})
        self.assertEqual((calls[-1].split("|")[0], engine_of(calls[-1])), ("flash", ""))

    def test_a_decision_step_names_its_engine_too(self):
        from test_decision import WF
        self.addCleanup(os.environ.pop, "FAKE_REPLY", None)   # the fake launcher's canned reply must not leak into other files
        r, _, calls = run(WF % "\n    model: opus\n    engine: claude-code", env={"FAKE_REPLY": "yes please"})
        triage = next(c for c in calls if c.split("|")[0] == "opus")
        self.assertEqual((engine_of(triage), r.index["triage"]["engine"]), ("claude-code", "claude-code"))

    def refused(self, text):
        with self.assertRaises(engine.WorkflowError) as c: engine.validate(engine.parse(text))
        return "; ".join(c.exception.errors)

    def test_a_workflow_with_a_wrong_engine_is_refused_when_it_is_saved(self):
        self.assertIn(UNKNOWN, self.refused("steps:\n - id: a\n   agent: {model: opus, engine: turbo}\n   prompt: hi\n"))
        self.assertIn(CLAUDE, self.refused("steps:\n - id: a\n   agent: {model: flash, engine: claude-code}\n   prompt: hi\n"))
        self.assertIn(CLAUDE, self.refused("steps:\n - id: a\n   agent: {name: deep, model: flash}\n   prompt: hi\n"))   # the agent's engine counts
        engine.validate(engine.parse("vars: {m: opus}\nsteps:\n - id: a\n   agent: {model: '{{vars.m}}', engine: claude-code}\n   prompt: hi\n"))   # a model from a var is checked when it runs

    def test_the_subscription_step_cost_follows_the_engine(self):
        r, _, _ = run("steps:\n - id: a\n   agent: {model: opus, engine: claude-code, tier: ro}\n   prompt: hi\n")
        self.assertTrue(r.index["a"].get("quota_usd"), r.index["a"])
        self.assertFalse(r.index["a"].get("cost_usd"))


class Restart(unittest.TestCase):
    def setUp(self):
        self.dir = os.path.join(engine.STATE, "agents"); os.makedirs(self.dir, exist_ok=True)
        agent_file(self.dir, "qa-deep", "opus", "claude-code")
        self.addCleanup(lambda: os.remove(os.path.join(self.dir, "qa-deep.md")))

    def first(self):
        r, _, _ = run("steps:\n - id: a\n   agent: {model: flash, tier: ro}\n   prompt: hi\n", workdir=tempfile.mkdtemp())
        self.assertEqual(r.state["status"], "passed", r.state)
        return r.id

    def test_restart_with_another_engine_and_model(self):
        rid = self.first()
        res = engine.restart_run(rid, "a", model="opus", engine="claude-code")
        self.assertTrue(res["ok"], res)
        self.assertEqual(_wait_done(rid)["status"], "passed")
        last = _calls()[-1]
        self.assertEqual((last.split("|")[0], engine_of(last)), ("opus", "claude-code"))
        again = engine.restart_run(rid, "a")   # kept across later resumes, like a model
        self.assertTrue(again["ok"], again); _wait_done(rid)
        self.assertEqual(engine_of(_calls()[-1]), "claude-code")

    def test_restart_with_an_agent_takes_the_agents_engine(self):
        rid = self.first()
        self.assertTrue(engine.restart_run(rid, "a", agent="qa-deep")["ok"]); _wait_done(rid)
        self.assertEqual(engine_of(_calls()[-1]), "claude-code")

    def test_restart_refuses_a_mismatch_before_anything_starts(self):
        rid = self.first(); before = len(_calls())
        self.assertEqual(engine.restart_run(rid, "a", model="flash", engine="claude-code"), {"ok": False, "error": CLAUDE})
        self.assertEqual(engine.restart_run(rid, "a", engine="claude-code"), {"ok": False, "error": CLAUDE})   # the step's own model is flash
        self.assertEqual(engine.restart_run(rid, "a", engine="turbo"), {"ok": False, "error": UNKNOWN})
        self.assertEqual(len(_calls()), before)
        self.assertEqual(engine.run_state(rid)["status"], "passed")

    def test_the_restart_tool_takes_an_engine(self):
        import server
        rid = self.first()
        with mock.patch.object(engine, "restart_run", return_value={"ok": True}) as m:
            server.workflow_restart(rid, "a", model="opus", engine="claude-code")
        self.assertEqual(m.call_args.args[-1], "claude-code")


class Tasks(unittest.TestCase):
    def setUp(self):
        for k in ("FAKE_PASS_ON", "FAKE_FAIL_STEP", "FAKE_SLEEP"): os.environ.pop(k, None)
        shutil.rmtree(os.environ["FAKE_DIR"], ignore_errors=True); os.makedirs(os.environ["FAKE_DIR"])
        def f(rid, verb, workdir):
            engine.Run(rid, resume=(verb == "resume")).execute(); return 12345
        p = mock.patch.object(engine, "_spawn", f); p.start(); self.addCleanup(p.stop)
        self.tmp = tempfile.mkdtemp()

    def test_a_task_names_its_engine_and_a_task_without_one_runs_on_opencode(self):
        res = engine.start_task("do it", "opus", workdir=self.tmp, engine="claude-code")
        self.assertTrue(res["started"], res)
        self.assertEqual(engine_of(_calls()[-1]), "claude-code")
        self.assertIn("engine: claude-code", json.load(open(os.path.join(engine.RUNS, res["run_id"], "request.json")))["yaml"])
        engine.start_task("again", "sonnet", workdir=self.tmp)
        self.assertEqual(engine_of(_calls()[-1]), "")

    def test_a_task_with_a_wrong_pair_does_not_start(self):
        before = len(_calls())
        self.assertEqual(engine.start_task("x", "flash", workdir=self.tmp, engine="claude-code"), {"started": False, "errors": [CLAUDE]})
        self.assertEqual(engine.start_task("x", "opus", workdir=self.tmp, engine="turbo"), {"started": False, "errors": [UNKNOWN]})
        self.assertEqual(len(_calls()), before)

    def test_the_settings_pair_is_used_only_when_no_model_is_given(self):
        import capabilities as caps
        caps.set_preferences({"task_model": "sonnet", "task_engine": "claude-code"})
        self.addCleanup(lambda: caps.set_preferences({"task_model": "flash", "task_engine": ""}))
        engine.start_task("by default", workdir=self.tmp)
        self.assertEqual((_calls()[-1].split("|")[0], engine_of(_calls()[-1])), ("sonnet", "claude-code"))
        engine.start_task("own model", "flash", workdir=self.tmp)
        self.assertEqual((_calls()[-1].split("|")[0], engine_of(_calls()[-1])), ("flash", ""))

    def test_a_follow_up_can_switch_engine_with_model_and_keeps_it_after(self):
        res = engine.start_task("do it", "sonnet", workdir=self.tmp, engine="claude-code")
        r = engine.continue_task(res["run_id"], "and more", "opus", engine="claude-code")
        self.assertTrue(r["continued"], r)
        self.assertEqual((_calls()[-1].split("|")[0], engine_of(_calls()[-1])), ("opus", "claude-code"))
        engine.continue_task(res["run_id"], "once more")
        self.assertEqual(engine_of(_calls()[-1]), "claude-code")     # the last turn's engine stays, like its model
        before = len(_calls())
        self.assertEqual(engine.continue_task(res["run_id"], "x", "flash"), {"continued": False, "errors": [CLAUDE]})   # no silent switch back
        self.assertEqual(engine.continue_task(res["run_id"], "x", "flash", engine="opencode")["continued"], True)
        self.assertEqual((_calls()[-1].split("|")[0], engine_of(_calls()[-1])), ("flash", "opencode"))
        self.assertEqual(len(_calls()), before + 1)

    def test_a_message_with_another_model_carries_the_engine(self):
        res = engine.start_task("do it", "sonnet", workdir=self.tmp, engine="claude-code")
        st = engine.run_state(res["run_id"])
        done = mock.Mock(returncode=0, stderr="", stdout="")
        with mock.patch.object(engine, "run_state", return_value={**st, "status": "running", "current": "do"}), \
             mock.patch.object(engine.subprocess, "run", return_value=done) as m:
            engine.message_run(res["run_id"], "switch", None, "opus", "claude-code")
        argv = m.call_args.args[0]
        self.assertEqual((argv[argv.index("-m") + 1], argv[argv.index("-E") + 1]), ("opus", "claude-code"))
        with mock.patch.object(engine, "run_state", return_value={**st, "status": "running", "current": "do"}), mock.patch.object(engine.subprocess, "run", return_value=done) as m:
            r = engine.message_run(res["run_id"], "switch", None, "flash")   # the step runs on Claude Code: flash is refused, not switched
        self.assertEqual(r, {"sent": False, "errors": [CLAUDE]}); m.assert_not_called()

    def test_the_task_tool_takes_an_engine(self):
        import server
        with mock.patch.object(engine, "start_task", return_value={"started": True}) as m:
            server.task_run("t", model="opus", engine="claude-code")
        self.assertEqual(m.call_args.args[-1], "claude-code")


class Picks(unittest.TestCase):
    """The dashboard's per-step and per-workflow picks."""
    def test_picks_apply_engine_and_model_to_the_steps(self):
        doc = {"steps": [{"id": "a", "agent": {"model": "flash", "tier": "ro"}}, {"id": "b", "agent": {"model": "pro"}}]}
        self.assertEqual(engine.apply_step_models(doc, {"*": "opus"}, engine_picks={"*": "claude-code", "b": "opencode"}), 2)
        self.assertEqual((doc["steps"][0]["agent"]["model"], doc["steps"][0]["agent"]["engine"]), ("opus", "claude-code"))
        self.assertEqual((doc["steps"][1]["agent"]["model"], doc["steps"][1]["agent"]["engine"]), ("opus", "opencode"))

    def test_an_engine_pick_alone_leaves_the_models(self):
        doc = {"steps": [{"id": "a", "agent": {"model": "opus"}}]}
        self.assertEqual(engine.apply_step_models(doc, {}, engine_picks={"a": "claude-code"}), 1)
        self.assertEqual(doc["steps"][0]["agent"], {"model": "opus", "engine": "claude-code"})

    def test_the_engine_pick_applies_even_when_the_model_comes_from_a_filled_var(self):
        doc = {"steps": [{"id": "a", "agent": {"model": "{{vars.writer}}"}}]}
        self.assertEqual(engine.apply_step_models(doc, {"*": "opus"}, {"writer": "sonnet"}, {"*": "claude-code"}), 1)
        self.assertEqual(doc["steps"][0]["agent"], {"model": "{{vars.writer}}", "engine": "claude-code"})   # the filled model wins, the pick is kept

    def test_storing_a_pick(self):
        import capabilities as caps
        self.addCleanup(lambda: caps.set_step_model("wf-x", "a", "", ""))
        caps.set_step_model("wf-x", "a", "opus", "claude-code")
        self.assertEqual((caps.step_models("wf-x"), caps.step_engines("wf-x")), ({"a": "opus"}, {"a": "claude-code"}))
        caps.set_step_model("wf-x", "a", "", "")
        self.assertEqual((caps.step_models("wf-x"), caps.step_engines("wf-x")), ({}, {}))


class RunBase(unittest.TestCase):
    """start_run on write-review with the fake launcher, in a throwaway git folder."""
    def setUp(self):
        import capabilities as caps
        for k in ("FAKE_PASS_ON", "FAKE_FAIL_STEP", "FAKE_SLEEP"): os.environ.pop(k, None)
        shutil.rmtree(os.environ["FAKE_DIR"], ignore_errors=True); os.makedirs(os.environ["FAKE_DIR"])
        def f(rid, verb, workdir):
            engine.Run(rid, resume=(verb == "resume")).execute(); return 12345
        p = mock.patch.object(engine, "_spawn", f); p.start(); self.addCleanup(p.stop)
        self.addCleanup(lambda: caps.set_step_model("write-review", "*", "", ""))
        self.caps, self.tmp = caps, tempfile.mkdtemp()
        for cmd in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "start"]):
            subprocess.run(["git", "-C", self.tmp] + cmd, check=True)

    def start(self, **vars_):
        return engine.start_run("write-review", {"brief": "do it", **vars_}, workdir=self.tmp)


class FilledModels(RunBase):
    """A model the caller filled in for this run wins over a model pick, never over an engine pick."""

    def test_a_default_engine_pick_reaches_steps_whose_models_were_filled_in(self):
        self.caps.set_step_model("write-review", "*", "", "claude-code")
        n = len(_calls())
        res = self.start(writer="sonnet", reviewer="haiku")
        self.assertTrue(res["started"], res); _wait_done(res["run_id"])
        agent_calls = _calls()[n:]
        self.assertTrue(agent_calls)
        self.assertEqual({(c.split("|")[0], engine_of(c)) for c in agent_calls}, {("sonnet", "claude-code"), ("haiku", "claude-code")})

    def test_an_engine_that_cannot_run_the_filled_model_refuses_and_nothing_starts(self):
        self.caps.set_step_model("write-review", "*", "", "claude-code")
        n = len(_calls())
        res = self.start(writer="flash", reviewer="haiku")
        self.assertEqual(res, {"started": False, "errors": [CLAUDE]})
        self.assertEqual(len(_calls()), n)


class StartPicks(RunBase):
    """The engine and model picked where a run is started: the default of its agent steps for that run only."""
    def start_with(self, engine_=None, model=None, **vars_):
        return engine.start_run("write-review", {"brief": "do it", **vars_}, workdir=self.tmp, engine=engine_, model=model)

    def pairs(self, n):
        return {(c.split("|")[0], engine_of(c)) for c in _calls()[n:]}

    def test_an_engine_picked_at_the_start_reaches_every_agent_step_and_keeps_filled_models(self):
        n = len(_calls())
        res = self.start_with("claude-code", writer="sonnet", reviewer="haiku")
        self.assertTrue(res["started"], res); _wait_done(res["run_id"])
        self.assertEqual(self.pairs(n), {("sonnet", "claude-code"), ("haiku", "claude-code")})

    def test_a_model_picked_at_the_start_wins_over_filled_models_and_saved_step_picks(self):
        self.caps.set_step_model("write-review", "review", "haiku", ""); self.addCleanup(lambda: self.caps.set_step_model("write-review", "review", "", ""))
        n = len(_calls())
        res = self.start_with("claude-code", "opus", writer="sonnet")
        self.assertTrue(res["started"], res); _wait_done(res["run_id"])
        self.assertEqual(self.pairs(n), {("opus", "claude-code")})

    def test_a_pick_applies_to_that_start_only(self):
        self.start_with("claude-code", "opus")
        self.assertEqual((self.caps.step_models("write-review"), self.caps.step_engines("write-review")), ({}, {}))

    def test_a_wrong_pair_at_the_start_is_refused_and_nothing_starts(self):
        n = len(_calls())
        self.assertEqual(self.start_with("claude-code", "flash"), {"started": False, "errors": [CLAUDE]})
        self.assertEqual(self.start_with("turbo"), {"started": False, "errors": [UNKNOWN]})
        self.assertEqual(len(_calls()), n)

    def test_the_start_route_passes_the_pick_on(self):
        import report
        with mock.patch.object(engine, "start_run", return_value={"started": True}) as m:
            report._start({"workflow": "write-review", "vars": {"brief": "x"}, "dir": "/d", "engine": "claude-code", "model": "opus"})
        self.assertEqual((m.call_args.kwargs["engine"], m.call_args.kwargs["model"]), ("claude-code", "opus"))
        with mock.patch.object(engine, "start_run", return_value={"started": True}) as m:
            report._start({"workflow": "write-review", "engine": "", "model": ""})
        self.assertEqual((m.call_args.kwargs["engine"], m.call_args.kwargs["model"]), (None, None))


class Routes(unittest.TestCase):
    def setUp(self):
        import report
        self.report = report
        self.addCleanup(lambda: self.api("POST", "/wf/stepmodel", {"workflow": "wf-y", "step": "a", "model": "", "engine": ""}))

    def api(self, method, path, body=None, query=None):
        raw = json.dumps(body).encode() if body is not None else None
        return self.report.api(method, path, query or {}, raw)

    def test_models_come_with_the_engines_and_their_models(self):
        with mock.patch.object(engine, "model_catalog", return_value=["flash", "pro", "sonnet"]), mock.patch.dict(os.environ, {"DELEGATE_ENGINE_BIN": os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_engine.py")}):
            obj = self.report._models()
        cat = {e["id"]: e for e in obj["engines"]}
        self.assertEqual(cat["claude-code"]["models"], ["haiku", "sonnet", "opus", "fable"])
        self.assertEqual(cat["opencode"]["label"], "OpenCode: light start")
        self.assertEqual(obj["default_engine"], "opencode")

    def test_stepmodel_stores_engine_and_model_and_refuses_a_wrong_pair(self):
        status, obj = self.api("POST", "/wf/stepmodel", {"workflow": "wf-y", "step": "a", "model": "opus", "engine": "claude-code"})
        self.assertEqual((status, obj["step_models"], obj["step_engines"]), (200, {"a": "opus"}, {"a": "claude-code"}))
        status, obj = self.api("POST", "/wf/stepmodel", {"workflow": "wf-y", "step": "a", "model": "flash", "engine": "claude-code"})
        self.assertEqual((status, obj["error"]), (400, CLAUDE))
        status, obj = self.api("POST", "/wf/stepmodel", {"workflow": "wf-y", "step": "a", "model": "flash"})   # the stored engine counts
        self.assertEqual((status, obj["error"]), (400, CLAUDE))
        status, obj = self.api("POST", "/wf/stepmodel", {"workflow": "wf-y", "step": "a", "engine": "turbo"})
        self.assertEqual((status, obj["error"]), (400, UNKNOWN))

    def test_a_pick_is_checked_against_the_models_the_workflow_file_names(self):
        text = "steps:\n - id: a\n   agent: {model: flash, tier: ro}\n   prompt: hi\n - id: b\n   agent: {model: '{{vars.m}}', tier: ro}\n   prompt: hi\nvars: {m: ''}\n"
        with mock.patch.object(engine, "load_named", return_value=text):
            status, obj = self.api("POST", "/wf/stepmodel", {"workflow": "wf-y", "step": "a", "engine": "claude-code"})   # step a's own model is flash
            self.assertEqual((status, obj["error"]), (400, CLAUDE))
            status, obj = self.api("POST", "/wf/stepmodel", {"workflow": "wf-y", "step": "*", "engine": "claude-code"})   # the default reaches step a too
            self.assertEqual((status, obj["error"]), (400, CLAUDE))
            status, obj = self.api("POST", "/wf/stepmodel", {"workflow": "wf-y", "step": "a", "model": "opus", "engine": "claude-code"})
            self.assertEqual(status, 200, obj)
            status, obj = self.api("POST", "/wf/stepmodel", {"workflow": "wf-y", "step": "b", "engine": "claude-code"})   # a model from a var is checked when it runs
            self.assertEqual(status, 200, obj)
            self.api("POST", "/wf/stepmodel", {"workflow": "wf-y", "step": "b", "engine": ""})

    def test_task_continue_msg_and_restart_pass_the_engine_on(self):
        with mock.patch.object(engine, "start_task", return_value={"started": True}) as m:
            self.api("POST", "/wf/task", {"task": "t", "model": "opus", "engine": "claude-code"})
        self.assertEqual(m.call_args.kwargs["engine"], "claude-code")
        with mock.patch.object(engine, "continue_task", return_value={"continued": True}) as m:
            self.api("POST", "/wf/task/continue", {"run_id": "r", "text": "x", "model": "opus", "engine": "claude-code"})
        self.assertEqual(m.call_args.kwargs["engine"], "claude-code")
        with mock.patch.object(engine, "restart_run", return_value={"ok": True}) as m:
            self.api("POST", "/wf/restart", {"id": "r", "step": "a", "model": "opus", "engine": "claude-code", "agent": "writer"})
        self.assertEqual((m.call_args.kwargs["engine"], m.call_args.kwargs["model"], m.call_args.kwargs["agent"]), ("claude-code", "opus", "writer"))

    def test_the_agent_form_saves_the_engine(self):
        d = tempfile.mkdtemp()
        with mock.patch.object(engine, "_yours_dir", return_value=d), mock.patch.object(engine, "AGENT_DIRS", (("yours", d),)):
            status, obj = self.api("POST", "/wf/agents/save", {"name": "deep-one", "new": True, "description": "d", "model": "opus", "engine": "claude-code", "tier": "ro", "memory": "none", "instructions": "Go."})
        self.assertEqual(status, 200, obj)
        self.assertIn("engine: claude-code\n", open(os.path.join(d, "deep-one", "AGENT.md")).read())
        with mock.patch.object(engine, "_yours_dir", return_value=d), mock.patch.object(engine, "AGENT_DIRS", (("yours", d),)):
            status, obj = self.api("POST", "/wf/agents/save", {"name": "bad-one", "new": True, "description": "d", "model": "flash", "engine": "claude-code", "tier": "ro", "memory": "none", "instructions": "Go."})
        self.assertEqual(status, 400); self.assertIn(CLAUDE, str(obj))


class Wave(unittest.TestCase):
    """The wave coordinator is a model too: its engine is named next to it."""
    def plan(self):
        import test_wave
        class P(test_wave.Plan):
            def runTest(self): pass
        t = P(); t.setUp(); self.addCleanup(t.doCleanups)   # its own patches (the agents folder) end with this test
        return t

    def test_the_coordinator_may_name_an_engine(self):
        import test_wave
        t = self.plan()
        t.wavefile(test_wave.wave_yaml(head="coordinator: {model: opus, engine: claude-code}\n"))
        self.assertEqual(t.load()["coordinator"], {"agent": "coordinator", "model": "opus", "engine": "claude-code"})
        t.wavefile(test_wave.wave_yaml())
        self.assertEqual(t.load()["coordinator"], {"agent": "coordinator", "model": "sonnet"})   # no engine named: the default, nothing added

    def test_a_coordinator_pair_the_engine_cannot_run_is_refused(self):
        import test_wave
        t = self.plan()
        t.wavefile(test_wave.wave_yaml(head="coordinator: {model: flash, engine: claude-code}\n")); t.refuse(CLAUDE)
        t.wavefile(test_wave.wave_yaml(head="coordinator: {model: opus, engine: turbo}\n")); t.refuse(UNKNOWN)

    def test_the_coordinator_run_and_a_restart_carry_the_engine(self):
        import wave
        runner = mock.Mock(); runner.plan = {"coordinator": {"agent": "coordinator", "model": "opus", "engine": "claude-code"}}
        with mock.patch.object(engine, "start_task", return_value={"started": False}) as m:
            wave._coordinator_ask(runner, tempfile.mkdtemp(), "w")("question")
        self.assertEqual(m.call_args.kwargs["engine"], "claude-code")
        with mock.patch.object(engine, "restart_run", return_value={"ok": True}) as m:
            wave.Runner._restart(None, "r", {"step": "s", "model": "opus", "engine": "claude-code"})
        self.assertEqual(m.call_args.kwargs["engine"], "claude-code")


if __name__ == "__main__":
    unittest.main()
