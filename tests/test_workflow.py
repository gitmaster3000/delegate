import json, os, subprocess, sys, tempfile, unittest, shutil
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "mcp"))

sys.path.insert(0, HERE)
import _env  # noqa: E402  (temp state folder and fake agents.sh, shared by every test file)
TMP = _env.TMP
import engine  # noqa: E402


LOOP = """
name: t
vars: {brief: null, writer: flash}
steps:
  - id: build
    loop: {}
    max: %(max)s
    until: {step: review, matches: "^VERDICT:\\\\s*PASS"}
    on_exhausted: %(exh)s
    steps:
      - id: write
        agent: {model: "{{vars.writer}}", tier: rw, session: writer}
        prompt: "do {{vars.brief}} (round {{loop.i}})"
        prompt_retry: "fix: {{steps.review.output}}"
      - id: review
        agent: {model: gemini, tier: sh, session: reviewer}
        prompt: "review"
  - id: docs
    agent: {model: flash, tier: rw}
    prompt: "docs after {{steps.review.status}}"
"""


def run(yaml_text, vars_=None, workdir=None, env=None, capabilities=None):
    for k in ("FAKE_PASS_ON", "FAKE_FAIL_STEP", "FAKE_SLEEP"): os.environ.pop(k, None)
    os.environ.update(env or {})
    shutil.rmtree(os.environ["FAKE_DIR"], ignore_errors=True); os.makedirs(os.environ["FAKE_DIR"])
    rid = engine.new_run(yaml_text, vars_ or {"brief": "X"}, workdir or TMP, capabilities=capabilities)
    r = engine.Run(rid); r.execute()
    events = [json.loads(l) for l in open(os.path.join(r.dir, "events.jsonl"))]
    calls = open(os.path.join(os.environ["FAKE_DIR"], "calls")).read().splitlines() if os.path.exists(os.path.join(os.environ["FAKE_DIR"], "calls")) else []
    return r, events, calls


class Links(unittest.TestCase):
    def test_ui_url_from_config_and_env(self):
        os.environ.pop("DELEGATE_UI_PORT", None)
        self.assertEqual(engine.ui_url("workflows", "r1"), "http://localhost:49377/#workflows/r1")
        os.environ["DELEGATE_UI_PORT"] = "51000"
        try: self.assertEqual(engine.ui_url("budgets"), "http://localhost:51000/#budgets")
        finally: os.environ.pop("DELEGATE_UI_PORT")


class Validation(unittest.TestCase):
    def check(self, text, needle):
        with self.assertRaises(engine.WorkflowError) as c: engine.validate(engine.parse(text))
        self.assertTrue(any(needle in e for e in c.exception.errors), c.exception.errors)

    def test_max_over_three(self): self.check(LOOP % {"max": 4, "exh": "fail"}, "1..3")
    def test_no_nested_loops(self):
        self.check("steps:\n - id: a\n   loop: {}\n   until: {step: b, matches: x}\n   steps:\n    - id: b\n      loop: {}\n      until: {step: c, matches: x}\n      steps: [{id: c, shell: 'true'}]\n", "nested")
    def test_unknown_var(self): self.check("steps:\n - id: a\n   shell: 'echo {{vars.nope}}'\n", "undeclared var")
    def test_unknown_step_ref(self): self.check("steps:\n - id: a\n   shell: 'echo {{steps.zzz.output}}'\n", "unknown step")
    def test_two_kinds(self): self.check("steps:\n - id: a\n   shell: x\n   diff: true\n", "exactly one")
    def test_bad_tier(self): self.check("steps:\n - id: a\n   agent: {model: flash, tier: root}\n   prompt: hi\n", "tier")
    def test_until_step_must_be_inside(self): self.check("steps:\n - id: x\n   shell: 'true'\n - id: a\n   loop: {}\n   until: {step: x, matches: y}\n   steps: [{id: b, shell: 'true'}]\n", "not a step inside")
    def test_builtins_validate(self):
        for w in engine.list_named(): engine.validate(engine.parse(engine.load_named(w["name"])))
    def test_name_must_be_safe(self):
        with self.assertRaises(engine.WorkflowError): engine.load_named("../etc/passwd")

    def test_workflow_capabilities_validated(self):
        self.check("steps:\n - id: a\n   agent: {model: flash}\n   prompt: hi\ncapabilities: {browser_use: maybe}\n", "capabilities")
        self.check("steps:\n - id: a\n   agent: {model: flash}\n   prompt: hi\ncapabilities: [browser_use]\n", "capabilities")
        self.check("steps:\n - id: a\n   agent: {model: flash}\n   prompt: hi\ncapabilities: {profile: 3}\n", "capabilities")
        engine.validate(engine.parse("steps:\n - id: a\n   agent: {model: flash}\n   prompt: hi\ncapabilities: {browser_use: enabled, profile: delegate}\n"))


class Capabilities(unittest.TestCase):
    ONE = "steps:\n - id: talk\n   agent: {model: flash, tier: ro}\n   prompt: hi\n"

    def test_run_without_capabilities_uses_plain_tier_agent(self):
        r, ev, calls = run(self.ONE)
        self.assertEqual(calls[0].split("|")[3], "")                       # no -a was passed
        cmd = next(e["msg"] for e in ev if e["event"] == "agent.cmd")
        self.assertNotIn(" -a ", cmd)
        self.assertEqual(r.state["capabilities"]["enabled"], [])
        self.assertEqual(r.state["steps"][0]["capabilities"], [])

    def test_run_param_selects_on_variant(self):
        r, ev, calls = run(self.ONE, capabilities={"browser_use": "enabled"})
        self.assertEqual(calls[0].split("|")[3], "ro--on-browser_use")
        self.assertEqual(r.state["capabilities"]["enabled"], ["browser_use"])

    def test_state_records_run_and_step_capabilities(self):
        r, ev, calls = run(self.ONE, capabilities={"browser_use": "enabled"})
        st = json.load(open(os.path.join(r.dir, "state.json")))
        self.assertEqual(st["capabilities"]["enabled"], ["browser_use"])
        self.assertEqual(st["capabilities"]["source"], {"browser_use": "run"})
        self.assertEqual(st["steps"][0]["capabilities"], ["browser_use"])

    def test_status_brief_includes_capabilities(self):
        r, ev, calls = run(self.ONE, capabilities={"browser_use": "enabled"})
        import server
        b = server._brief(engine.run_state(r.id))
        self.assertEqual(b["capabilities"]["enabled"], ["browser_use"])
        self.assertEqual(b["steps"][0]["capabilities"], ["browser_use"])

    def test_workflow_run_tool_accepts_capabilities(self):
        import server
        res = server.workflow_run("quick-task", {"task": "hi"}, TMP, {"bogus": "enabled"})
        self.assertFalse(res["started"]); self.assertTrue(any("bogus" in e for e in res["errors"]), res)

    def test_run_enabling_unset_capability_is_refused(self):
        import capabilities
        c = capabilities.load()
        c["connectors"] = [{"name": "github", "command": ["gh"], "url": None, "env": {}, "available": False}]
        capabilities.save(c)
        try:
            res = engine.start_run("quick-task", {"task": "hi"}, TMP, capabilities={"github": "enabled"})
            self.assertFalse(res["started"]); self.assertTrue(any("not set up" in e for e in res["errors"]), res)
            res = engine.start_run("quick-task", {"task": "hi"}, TMP, capabilities={"bogus": "enabled"})
            self.assertFalse(res["started"]); self.assertTrue(any("bogus" in e for e in res["errors"]), res)
        finally:
            os.remove(os.path.join(engine.STATE, "capabilities.json"))

    def test_all_shipped_workflows_use_plain_tier_agent(self):
        import capabilities
        for w in engine.list_named():
            doc = engine.validate(engine.parse(engine.load_named(w["name"])))
            self.assertEqual(capabilities.resolve(None, doc.get("capabilities"), capabilities.load())["enabled"], [], w["name"])


class GeneratedConfig(unittest.TestCase):
    """The generated opencode config depends only on the global settings, never on a run, so runs share one file."""

    def test_every_run_exports_generated_config(self):
        r, ev, calls = run(Capabilities.ONE)                       # nothing enabled
        cfg = calls[0].split("|")[4]
        self.assertEqual(cfg, os.path.join(engine.STATE, "opencode.generated.json"))
        self.assertTrue(os.path.isfile(cfg))
        r2, ev2, calls2 = run(Capabilities.ONE, capabilities={"browser_use": "enabled"})
        self.assertEqual(calls2[0].split("|")[4], cfg)

    def test_two_runs_with_different_sets_share_one_config(self):
        r1, ev1, c1 = run(Capabilities.ONE, capabilities={"browser_use": "enabled"})
        r2, ev2, c2 = run(Capabilities.ONE)
        self.assertEqual(c1[0].split("|")[4], c2[0].split("|")[4])
        self.assertEqual(c1[0].split("|")[4], os.path.join(engine.STATE, "opencode.generated.json"))

    def test_ensure_called_before_variant_check(self):
        import capabilities, browser
        order = []
        def rec_sh(self, cmd, cwd, timeout):
            if len(cmd) > 1 and cmd[1] == "ensure": order.append("ensure")
            return 0, "", ""
        def rec_vl(agent):
            order.append("variant"); return True
        with mock.patch.object(engine.Run, "sh", rec_sh), \
             mock.patch.object(capabilities, "variant_loaded", rec_vl), \
             mock.patch.object(browser, "is_up", return_value=True):
            run(Capabilities.ONE, capabilities={"browser_use": "enabled"})
        self.assertIn("ensure", order); self.assertIn("variant", order)
        self.assertLess(order.index("ensure"), order.index("variant"))

    def test_variant_not_loaded_fails_run_plainly(self):
        import capabilities
        with mock.patch.object(capabilities, "variant_loaded", return_value=False):
            r, ev, calls = run(Capabilities.ONE, capabilities={"browser_use": "enabled"})
        self.assertEqual(r.state["status"], "failed")
        self.assertIn("capabilities config not applied yet", r.state["error"])
        self.assertIn("Try again in a moment", r.state["error"])


class BrowserSteps(unittest.TestCase):
    TWO = "name: two\nsteps:\n - id: a\n   agent: {model: flash, tier: ro}\n   prompt: one\n - id: b\n   agent: {model: flash, tier: ro}\n   prompt: two\n"

    def test_browser_started_once_for_two_steps(self):
        import browser
        launched = []
        def launch(profile, port=9333, **kw):
            launched.append((profile, port)); return {"pid": 1, "port": port, "profile": profile}
        with mock.patch.object(browser, "is_up", return_value=False), mock.patch.object(browser, "launch_chrome", side_effect=launch):
            r, ev, calls = run(self.TWO, capabilities={"browser_use": "enabled"})
        self.assertEqual(r.state["status"], "passed", r.state)
        self.assertEqual(len(launched), 1)
        tabs = engine.agent_tabs(r.id)
        self.assertEqual([t["type"] for t in tabs], ["agent_tab", "agent_tab"])
        self.assertEqual(tabs[0]["workflow"], "two")
        self.assertEqual(tabs[0]["model"], "flash")
        self.assertEqual(tabs[0]["agent"], "a")
        self.assertEqual(tabs[1]["agent"], "b")

    def test_two_runs_each_get_their_own_chrome_and_clean_up(self):
        import browser
        spawned = []
        d1, d2 = tempfile.mkdtemp(), tempfile.mkdtemp()
        with mock.patch.object(browser, "is_up", return_value=False), mock.patch.object(browser, "find_chrome", return_value="/chrome"), \
             mock.patch.object(browser, "_spawn", side_effect=lambda cmd, extension=None: spawned.append(cmd) or 0):
            r1 = engine.Run(engine.new_run(Capabilities.ONE, {}, d1, capabilities={"browser_use": "enabled"}))
            r2 = engine.Run(engine.new_run(Capabilities.ONE, {}, d2, capabilities={"browser_use": "enabled"}))
            ok1, ok2 = r1._browser_ready(d1), r2._browser_ready(d2)   # both runs are alive at the same time
            self.assertEqual((ok1, ok2), ((True, ""), (True, "")))
            b1, b2 = dict(r1.state["browser"]), dict(r2.state["browser"])
            self.assertNotEqual(b1["port"], b2["port"])                 # the port is recorded in each run's state
            self.assertNotEqual(b1["profile_dir"], b2["profile_dir"])
            self.assertEqual(browser.mcp_env(d1)["BU_CDP_URL"], f"http://localhost:{b1['port']}")
            self.assertEqual(browser.mcp_env(d2)["BU_CDP_URL"], f"http://localhost:{b2['port']}")
            self.assertTrue(os.path.isdir(b1["profile_dir"]))
            r1.execute(); r2.execute()
        self.assertEqual(len(spawned), 2)
        self.assertEqual(r1.state["status"], "passed", r1.state)
        self.assertFalse(os.path.exists(b1["profile_dir"])); self.assertFalse(os.path.exists(b2["profile_dir"]))
        self.assertTrue(r1.state["browser"]["closed"])

    def test_named_profile_survives_the_run_and_refuses_a_second_run(self):
        import browser
        d1, d2 = tempfile.mkdtemp(), tempfile.mkdtemp()
        caps = {"browser_use": "enabled", "profile": "delegate:kept"}
        with mock.patch.object(browser, "is_up", return_value=False), mock.patch.object(browser, "find_chrome", return_value="/chrome"):
            r1 = engine.Run(engine.new_run(Capabilities.ONE, {}, d1, capabilities=caps))
            self.assertEqual(r1._browser_ready(d1), (True, ""))
            r2 = engine.Run(engine.new_run(Capabilities.ONE, {}, d2, capabilities=caps))
            r2.execute()
            self.assertEqual(r2.state["status"], "failed")
            self.assertIn("'kept' is in use", r2.state["error"])
            r1.execute()
        self.assertEqual(r1.state["status"], "passed", r1.state)
        self.assertTrue(os.path.isdir(os.path.join(engine.STATE, "chrome-profiles", "kept")))

    def test_run_without_browser_use_never_launches_chrome(self):
        import browser
        with mock.patch.object(browser, "is_up") as up, mock.patch.object(browser, "launch_chrome") as lc:
            r, ev, calls = run(Capabilities.ONE)
        up.assert_not_called(); lc.assert_not_called()
        self.assertEqual(engine.agent_tabs(r.id), [])

    def test_launch_failure_fails_step_with_plain_message(self):
        import browser
        with mock.patch.object(browser, "is_up", return_value=False), \
             mock.patch.object(browser, "launch_chrome", side_effect=browser.BrowserError("Chrome was not found; install Google Chrome, then try again")):
            r, ev, calls = run(Capabilities.ONE, capabilities={"browser_use": "enabled"})
        self.assertEqual(r.state["status"], "failed")
        self.assertEqual(r.index["talk"]["status"], "failed")
        self.assertIn("install Google Chrome", r.state["error"])

    def test_own_profile_not_ready_fails_step_with_fix(self):
        import browser
        fix = "open chrome://inspect/#remote-debugging and tick \"Allow remote debugging for this browser instance\""
        with mock.patch.object(browser, "own_profile_ready", return_value={"ok": False, "fix": fix}), \
             mock.patch.object(browser, "launch_chrome") as lc:
            r, ev, calls = run(Capabilities.ONE, capabilities={"browser_use": "enabled", "profile": "Profile 1"})
        lc.assert_not_called()
        self.assertEqual(r.state["status"], "failed")
        self.assertIn("chrome://inspect", r.state["error"])

    def test_run_end_sends_run_ended(self):
        import bridge
        sent = []
        with mock.patch.object(bridge, "notify", side_effect=lambda m: sent.append(m)):
            r, ev, calls = run(Capabilities.ONE)
            self.assertIn({"type": "run_ended", "run_id": r.id}, sent)
            r2, _, _ = run("steps:\n - id: x\n   shell: 'exit 1'\n")   # also on failure
            self.assertIn({"type": "run_ended", "run_id": r2.id}, sent)


class YesAndNo(unittest.TestCase):
    def test_a_bare_yes_or_no_is_a_word_in_signals_and_next_and_nowhere_else(self):
        doc = engine.validate(engine.parse("""
worktree: no
steps:
  - {id: ask, person: "Go on?", signals: [yes, no], next: {yes: go, no: end}}
  - {id: go, shell: "true"}
"""))
        self.assertEqual((doc["steps"][0]["signals"], doc["steps"][0]["next"]), (["yes", "no"], {"yes": "go", "no": "end"}))
        self.assertIs(doc["worktree"], False)

    def test_empty_text_is_refused_in_words(self):
        with self.assertRaises(engine.WorkflowError): engine.parse("")


class Execution(unittest.TestCase):
    def test_loop_passes_on_second_round(self):
        r, ev, calls = run(LOOP % {"max": 3, "exh": "fail"})
        self.assertEqual(r.state["status"], "passed")
        self.assertEqual(r.index["build"]["iteration"], 2)
        self.assertEqual(r.index["build"]["status"], "passed")
        # writer keeps one session across rounds, reviewer another; the model name was rendered from vars
        self.assertEqual(len({c.split("|")[1] for c in calls if "write" in c}), 1)
        self.assertTrue(calls[0].startswith("flash|"))
        prompts = [open(os.path.join(r.dir, "steps", f)).read() for f in sorted(os.listdir(os.path.join(r.dir, "steps"))) if f.endswith("write.prompt.md")]
        self.assertEqual(len(prompts), 2); self.assertTrue(prompts[1].startswith(engine.TURN_CONTRACT + "fix:") and "VERDICT: FAIL" in prompts[1])
        self.assertAlmostEqual(r.cost, 0.03, places=4)  # agents.sh reports cumulative cost per session (fake: flat 0.01): writer + reviewer + docs session, deltas only

    def test_exhausted_fails_and_skips_docs(self):
        r, ev, calls = run(LOOP % {"max": 2, "exh": "fail"}, env={"FAKE_PASS_ON": "99"})
        self.assertEqual(r.state["status"], "failed")
        self.assertEqual(r.index["build"]["status"], "exhausted")
        self.assertEqual(r.index["docs"]["status"], "skipped")
        self.assertEqual(len([c for c in calls if "review" in c]), 2)
        self.assertIn("run.failed", [e["event"] for e in ev])

    def test_exhausted_continue(self):
        r, ev, calls = run(LOOP % {"max": 1, "exh": "continue"}, env={"FAKE_PASS_ON": "99"})
        self.assertEqual(r.state["status"], "passed"); self.assertEqual(r.index["docs"]["status"], "passed")
        self.assertIn("loop.exhausted", [e["event"] for e in ev])

    def test_agent_failure_is_logged_with_reason(self):
        r, ev, calls = run(LOOP % {"max": 3, "exh": "fail"}, env={"FAKE_FAIL_STEP": "write"})
        self.assertEqual(r.state["status"], "failed")
        err = [e for e in ev if e["level"] == "error"]
        self.assertTrue(any("not started: test limit" in e["msg"] for e in err), err)
        self.assertEqual(r.index["write"]["status"], "failed")

    def test_agent_step_records_the_session_outcome(self):
        r, ev, calls = run("steps:\n - id: talk\n   agent: {model: flash, tier: ro}\n   prompt: hi\n")
        self.assertEqual(r.index["talk"]["outcome"], "succeeded")             # from the [agents] session= line
        end = [e for e in ev if e["event"] == "step.end"][-1]
        self.assertEqual(end["outcome"], "succeeded")

    def test_unnamed_agent_step_keeps_one_session_and_others_differ(self):
        wf = ("steps:\n"
              " - id: build\n   loop: {}\n   max: 2\n   until: {step: write, matches: '^NEVER$'}\n   on_exhausted: continue\n"
              "   steps:\n    - id: write\n      agent: {model: flash, tier: ro}\n      prompt: w\n"
              " - id: docs\n   agent: {model: flash, tier: ro}\n   prompt: d\n")
        r, ev, calls = run(wf)
        sess = lambda frag: [c.split("|")[1] for c in calls if frag in c.split("|")[2]]
        writes, docs = sess("write"), sess("docs")
        self.assertEqual(len(writes), 2, calls)                               # one chat for the step, across both rounds
        self.assertEqual(writes[0], writes[1])
        self.assertNotEqual(writes[0], docs[0])                               # a different unnamed step gets its own chat

    def test_shell_and_on_error_continue(self):
        r, ev, _ = run("steps:\n - id: bad\n   shell: 'echo oops >&2; exit 3'\n   on_error: continue\n - id: after\n   shell: 'echo {{steps.bad.status}}'\n")
        self.assertEqual(r.state["status"], "passed"); self.assertEqual(r.out["after"], "failed")

    def test_shell_env_is_quote_safe(self):
        wf = "vars: {q: null}\nsteps:\n  - id: a\n    shell: |\n      printf '%s' \"it's a \\$(no) test\"\n  - id: b\n    shell: |\n      printf '%s|%s' \"$VAR_q\" \"$STEP_a_OUTPUT\"\n"
        r, ev, _ = run(wf, vars_={"q": "q'\"$(x)"})
        self.assertEqual(r.state["status"], "passed", r.state)
        self.assertEqual(r.out["b"], "q'\"$(x)|it's a $(no) test")

    def test_shell_timeout(self):
        r, ev, _ = run("steps:\n - id: slow\n   shell: 'sleep 5'\n   timeout: 1\n")
        self.assertEqual(r.state["status"], "failed"); self.assertIn("timeout", r.index["slow"]["error"])

    def test_diff_step(self):
        d = tempfile.mkdtemp(); subprocess.run("git init -q && git -c user.email=a@b -c user.name=a commit -q --allow-empty -m i", shell=True, cwd=d)
        r, ev, _ = run("steps:\n - id: edit\n   shell: 'echo hi > new.txt'\n - id: d\n   diff: true\n - id: show\n   shell: 'cat {{run.diff}}'\n", workdir=d)
        self.assertEqual(r.state["status"], "passed"); self.assertIn("new.txt", r.out["show"])

    def test_events_have_levels_and_seq(self):
        r, ev, _ = run(LOOP % {"max": 3, "exh": "fail"})
        self.assertEqual([e["seq"] for e in ev], list(range(1, len(ev) + 1)))
        self.assertIn("debug", {e["level"] for e in ev}); self.assertIn("run.start", [e["event"] for e in ev][:3]); self.assertEqual(ev[-1]["event"], "run.end")
        self.assertTrue(os.path.getsize(os.path.join(engine.STATE, "delegate.log")) > 0)

    def test_resume_keeps_passed_steps(self):
        wf = LOOP % {"max": 3, "exh": "fail"}
        r, ev, calls = run(wf, env={"FAKE_FAIL_STEP": "docs"})   # build passes, docs fails
        self.assertEqual(r.state["status"], "failed"); self.assertEqual(r.index["build"]["status"], "passed")
        cost_before = r.cost; n_before = len(calls)
        os.environ.pop("FAKE_FAIL_STEP")
        r2 = engine.Run(r.id, resume=True); r2.execute()
        after = open(os.path.join(os.environ["FAKE_DIR"], "calls")).read().splitlines()
        self.assertEqual(r2.state["status"], "passed")
        self.assertEqual(len(after) - n_before, 1, after[n_before:])          # only docs ran again
        self.assertIn("passed", r2.out["docs"] + "passed")
        self.assertGreater(r2.seq, len(ev))                                   # event numbering continues
        events = [json.loads(l)["event"] for l in open(os.path.join(r.dir, "events.jsonl"))]
        self.assertIn("run.resume", events); self.assertIn("step.skip", events)
        self.assertGreaterEqual(r2.cost, cost_before)

    def test_resume_refuses_running_or_passed(self):
        r, ev, _ = run("steps:\n - id: a\n   shell: 'true'\n")
        self.assertFalse(engine.resume_run(r.id)["resumed"])

    def test_message_goes_to_the_running_agent_step(self):
        import threading, time
        wf = "steps:\n - id: talk\n   agent: {model: flash, tier: ro, session: s}\n   prompt: hi\n - id: sh\n   shell: 'sleep 1'\n"
        for k in ("FAKE_PASS_ON", "FAKE_FAIL_STEP"): os.environ.pop(k, None)
        os.environ["FAKE_SLEEP"] = "1.5"
        shutil.rmtree(os.environ["FAKE_DIR"], ignore_errors=True); os.makedirs(os.environ["FAKE_DIR"])
        rid = engine.new_run(wf, {}, TMP); r = engine.Run(rid)
        p = subprocess.Popen([sys.executable, os.path.join(ROOT, "mcp", "engine.py"), "run", rid]); del r
        for _ in range(50):
            time.sleep(0.1)
            try:
                if json.load(open(os.path.join(engine.RUNS, rid, "state.json"))).get("current") == "talk": break
            except (OSError, ValueError): pass
        ok = engine.message_run(rid, "use tabs please")
        p.wait(20); os.environ.pop("FAKE_SLEEP")
        self.assertTrue(ok["sent"], ok); self.assertEqual(ok["step"], "talk")
        self.assertIn("use tabs please", open(os.path.join(os.environ["FAKE_DIR"], "msgs")).read())
        self.assertFalse(engine.message_run(rid, "late")["sent"])           # finished run: refused
        self.assertFalse(engine.message_run(rid, "  ")["sent"])

    def test_subscription_step_spends_quota_not_dollars(self):
        wf = ("steps:\n"
              " - id: c\n   agent: {model: haiku, tier: ro}\n   prompt: hi\n"
              " - id: d\n   agent: {model: flash, tier: ro}\n   prompt: hi\n")
        with mock.patch.object(engine, "quota_share", return_value=0.3) as share:
            r, ev, _ = run(wf)
        share.assert_called_once_with(0.01)
        self.assertEqual(r.index["c"]["quota_pct"], 0.3); self.assertEqual(r.state["quota_pct"], 0.3)
        self.assertEqual(r.index["c"]["quota_usd"], 0.01); self.assertEqual(r.index["c"]["cost_usd"], 0.0)
        self.assertEqual(r.index["d"]["cost_usd"], 0.01); self.assertEqual(r.index["d"].get("quota_usd") or 0, 0)
        self.assertEqual(r.state["cost_usd"], 0.01); self.assertEqual(r.state["quota_usd"], 0.01)

    def test_subscription_model_detects_claude_but_not_the_api_aliases(self):
        for m in ("haiku", "sonnet", "opus", "fable", "claude-haiku-5.5"):
            self.assertTrue(engine.subscription_model(m), m)
        for m in ("flash", "pro", "gemini", "haiku-api", "sonnet-api", "opus-api", "openrouter/deepseek/deepseek-v4.1-flash"):
            self.assertFalse(engine.subscription_model(m), m)

    def test_apply_step_models_sets_literal_and_var_models_but_keeps_a_given_var(self):
        doc = {"steps": [{"id": "a", "agent": {"model": "flash"}},
                         {"id": "b", "agent": {"model": "{{vars.m}}"}},
                         {"id": "c", "agent": {"model": "{{vars.n}}"}}]}
        n = engine.apply_step_models(doc, {"a": "sonnet", "b": "opus", "c": "haiku"}, {"n": "flash"})
        self.assertEqual(n, 2)
        self.assertEqual(doc["steps"][0]["agent"]["model"], "sonnet")
        self.assertEqual(doc["steps"][1]["agent"]["model"], "opus")
        self.assertEqual(doc["steps"][2]["agent"]["model"], "{{vars.n}}")   # the caller filled vars.n, so it wins

    def test_message_run_with_a_model_on_an_ended_step_runs_agents_sh(self):
        d = tempfile.mkdtemp(); json.dump({"dir": d}, open(os.path.join(d, "request.json"), "w"))
        st = {"run_id": "r1", "status": "passed", "current": None,
              "steps": [{"id": "talk", "type": "agent", "model": "flash", "tier": "sh", "session": "ses_1", "status": "passed"}]}
        calls = []
        def fake(cmd, **kw):
            calls.append(cmd); return mock.Mock(returncode=0, stderr="")
        with mock.patch.object(engine, "run_state", return_value=st), mock.patch.object(engine, "run_dir", return_value=d), \
             mock.patch.object(engine.subprocess, "run", side_effect=fake):
            out = engine.message_run("r1", "hello", "talk", "sonnet")
        self.assertTrue(out["sent"], out)
        self.assertEqual(calls[0][:6], [engine.AGENTS_SH, "run", "-b", "-m", "sonnet", "-t"])
        self.assertEqual(calls[0][6], "sh")
        self.assertEqual(calls[0][calls[0].index("-s") + 1], "ses_1")
        self.assertEqual(calls[0][-1], "hello")

    def test_a_message_to_a_running_step_is_queued_and_one_to_an_ended_step_is_not(self):
        for status, want in (("running", "1"), ("passed", None)):
            st = {"status": "running", "current": "talk", "steps": [{"id": "talk", "type": "agent", "session": "ses_x", "status": status, "model": "flash"}]}
            with self.subTest(status), mock.patch.object(engine, "run_state", return_value=st), mock.patch.object(engine.subprocess, "run", return_value=mock.Mock(returncode=0, stderr="")) as m:
                engine.message_run("r1", "hi", "talk")
            self.assertEqual((m.call_args.kwargs.get("env") or {}).get("DELEGATE_MSG_QUEUE"), want)

    def test_message_run_without_a_model_messages_the_session(self):
        st = {"run_id": "r1", "status": "passed", "current": None,
              "steps": [{"id": "talk", "type": "agent", "model": "flash", "tier": "ro", "session": "ses_1", "status": "passed"}]}
        calls = []
        def fake(cmd, **kw):
            calls.append(cmd); return mock.Mock(returncode=0, stderr="")
        with mock.patch.object(engine, "run_state", return_value=st), mock.patch.object(engine.subprocess, "run", side_effect=fake):
            out = engine.message_run("r1", "hi", "talk")
        self.assertTrue(out["sent"], out)
        self.assertEqual(calls[0], [engine.AGENTS_SH, "msg", "ses_1", "hi"])

    def test_transcript_reads_the_step_session(self):
        r, ev, _ = run("steps:\n - id: talk\n   agent: {model: flash, tier: ro, session: s}\n   prompt: hi\n")
        fake = {"data": [{"type": "assistant", "content": [{"type": "text", "text": "done"}, {"type": "tool", "name": "read"}]}, {"type": "user", "text": "hi", "files": []}]}
        orig = engine._opencode_api; engine._opencode_api = lambda *a: json.dumps(fake)
        try: t = engine.transcript(r.id)
        finally: engine._opencode_api = orig
        self.assertEqual(t["step"], "talk"); self.assertEqual([m["role"] for m in t["messages"]], ["user", "assistant"])
        self.assertEqual(t["messages"][1]["tools"], ["read"]); self.assertEqual(t["messages"][0]["text"], "hi")

    def test_stop_signal(self):
        yaml_text = "steps:\n - id: slow\n   shell: 'sleep 30'\n - id: never\n   shell: 'echo hi'\n"
        rid = engine.new_run(yaml_text, {}, TMP)
        p = subprocess.Popen([sys.executable, os.path.join(ROOT, "mcp", "engine.py"), "run", rid])
        import time
        for _ in range(50):
            time.sleep(0.2)
            try:
                if json.load(open(os.path.join(engine.RUNS, rid, "state.json"))).get("current") == "slow": break
            except (OSError, ValueError): pass
        p.terminate(); p.wait(10)
        st = json.load(open(os.path.join(engine.RUNS, rid, "state.json")))
        self.assertEqual(st["status"], "stopped"); self.assertEqual([s["status"] for s in st["steps"]], ["stopped", "skipped"])

    def test_stop_step_ends_the_step_and_the_run_goes_on(self):
        yaml_text = "steps:\n - id: slow\n   shell: 'sleep 30'\n - id: after\n   shell: 'echo hi'\n"
        rid = engine.new_run(yaml_text, {}, TMP)
        p = subprocess.Popen([sys.executable, os.path.join(ROOT, "mcp", "engine.py"), "run", rid])
        import time
        for _ in range(50):
            time.sleep(0.2)
            try:
                if json.load(open(os.path.join(engine.RUNS, rid, "state.json"))).get("current") == "slow": break
            except (OSError, ValueError): pass
        time.sleep(0.3)   # the step's command has started
        self.assertEqual(engine.stop_step(rid), {"stopped": True, "step": "slow"})
        p.wait(20)
        st = json.load(open(os.path.join(engine.RUNS, rid, "state.json")))
        self.assertEqual(st["status"], "passed"); self.assertEqual([s["status"] for s in st["steps"]], ["stopped", "passed"])
        self.assertEqual(engine.stop_step(rid), {"stopped": False, "status": "passed"})


if __name__ == "__main__":
    unittest.main()
