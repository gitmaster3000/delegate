"""The `parallel` step kind (ADR 0013): 2 to 8 agent sub-steps that run at the same time, each its own child entry
(`<parent>.<child>`) with its own status, cost, tokens, output and session; the parent finishes when they all do (or
`min_ok` passed) and later steps read `{{steps.<parent>.<child>.output}}` and the combined `{{steps.<parent>.output}}`."""
import json, os, shutil, subprocess, sys, tempfile, time, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _env  # noqa: E402,F401
import engine  # noqa: E402

WF = """name: wf
steps:
  - id: rev
    parallel:
      - {id: alpha, agent: {model: flash, tier: ro}, prompt: "look at A"}
      - {id: beta, agent: {model: flash, tier: ro}, prompt: "look at B"}
      - {id: gamma, agent: {model: pro, tier: ro}, prompt: "look at C"}
  - id: judge
    agent: {model: flash, tier: ro}
    prompt: "A said {{steps.rev.alpha.output}} B said {{steps.rev.beta.output}} all: {{steps.rev.output}} status {{steps.rev.gamma.status}}"
"""


def tearDownModule():
    for k in ("FAKE_PASS_ON", "FAKE_FAIL_STEP", "FAKE_SLEEP", "FAKE_REPLY", "FAKE_REPLY_DIR"): os.environ.pop(k, None)   # nothing leaks into the files that run after this one


def doc_with(parallel_extra="", children=None, extra_step=""):
    kids = children if children is not None else ["alpha", "beta"]
    body = "".join(f'      - {{id: {k}, agent: {{model: flash}}, prompt: "p {k}"}}\n' for k in kids)
    return f"name: wf\nsteps:\n  - id: rev\n{parallel_extra}    parallel:\n{body}{extra_step}"


def problems(text):
    try: engine.validate(engine.parse(text)); return []
    except engine.WorkflowError as e: return e.errors


def run_wf(text, env=None, resume_of=None):
    for k in ("FAKE_PASS_ON", "FAKE_FAIL_STEP", "FAKE_SLEEP", "FAKE_REPLY", "FAKE_REPLY_DIR"): os.environ.pop(k, None)
    os.environ.update(env or {})
    shutil.rmtree(os.environ["FAKE_DIR"], ignore_errors=True); os.makedirs(os.environ["FAKE_DIR"])
    repo = tempfile.mkdtemp()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "init"], cwd=repo, check=True)
    with mock.patch.object(engine, "use_git", return_value=False):
        r = engine.Run(engine.new_run(text, {}, repo)); r.execute()
    return r


def resume(r, env=None):
    for k in ("FAKE_FAIL_STEP", "FAKE_SLEEP"): os.environ.pop(k, None)
    os.environ.update(env or {})
    with mock.patch.object(engine, "use_git", return_value=False):
        r2 = engine.Run(r.id, resume=True); r2.execute()
    return r2


def calls():
    return open(os.path.join(os.environ["FAKE_DIR"], "calls")).read().splitlines()


class Validation(unittest.TestCase):
    def test_a_good_parallel_step_is_valid(self):
        self.assertEqual(problems(doc_with()), [])

    def test_needs_two_to_eight_children(self):
        self.assertTrue(any("2 to 8" in p for p in problems(doc_with(children=["alpha"]))))
        self.assertTrue(any("2 to 8" in p for p in problems(doc_with(children=[f"c{i}" for i in range(9)]))))
        self.assertEqual(problems(doc_with(children=[f"c{i}" for i in range(8)])), [])

    def test_child_ids_are_needed_and_unique_within_the_parent(self):
        self.assertTrue(any("duplicate" in p for p in problems(doc_with(children=["alpha", "alpha"]))))
        self.assertTrue(any("`id` is required" in p for p in problems(doc_with().replace("id: beta, ", ""))))

    def test_a_child_is_an_agent_step_with_a_prompt(self):
        bad = doc_with().replace('agent: {model: flash}, prompt: "p beta"', 'shell: "ls"')
        self.assertTrue(any("beta" in p and "agent" in p for p in problems(bad)))
        self.assertTrue(any("beta" in p and "prompt" in p for p in problems(doc_with().replace('prompt: "p beta"', 'prompt: ""'))))
        self.assertTrue(any("beta" in p and "model" in p for p in problems(doc_with().replace("agent: {model: flash}, prompt: \"p beta\"", "agent: {tier: ro}, prompt: \"p beta\""))))

    def test_a_child_takes_only_agent_step_keys(self):
        self.assertTrue(any("unknown key `next`" in p for p in problems(doc_with().replace('prompt: "p beta"', 'prompt: "p beta", next: {done: end}'))))

    def test_parallel_is_one_kind_not_two(self):
        bad = "name: wf\nsteps:\n  - id: rev\n    shell: ls\n    parallel:\n      - {id: a, agent: {model: flash}, prompt: x}\n      - {id: b, agent: {model: flash}, prompt: x}\n"
        self.assertTrue(any("exactly one of" in p for p in problems(bad)))

    def test_min_ok_is_a_count_within_the_children(self):
        self.assertEqual(problems(doc_with("    min_ok: 1\n")), [])
        for v in (0, 3, "all", True):
            self.assertTrue(any("min_ok" in p for p in problems(doc_with(f"    min_ok: {v}\n"))), v)
        self.assertTrue(any("min_ok" in p for p in problems("name: wf\nsteps:\n  - {id: s, shell: ls, min_ok: 1}\n")))

    def test_not_inside_a_loop(self):
        text = ("name: wf\nsteps:\n  - id: lp\n    loop: true\n    max: 2\n    until: {step: j, matches: PASS}\n    steps:\n"
                "      - id: rev\n        parallel:\n          - {id: a, agent: {model: flash}, prompt: x}\n          - {id: b, agent: {model: flash}, prompt: x}\n"
                "      - {id: j, agent: {model: flash}, prompt: y}\n")
        self.assertTrue(any("loop" in p and "parallel" in p for p in problems(text)))

    def test_references(self):
        later = doc_with(extra_step='  - id: j\n    agent: {model: flash}\n    prompt: "{{steps.rev.alpha.output}} {{steps.rev.alpha.status}} {{steps.rev.output}} {{steps.rev.beta.signal}}"\n')
        self.assertEqual(problems(later), [])
        nokid = doc_with(extra_step='  - id: j\n    agent: {model: flash}\n    prompt: "{{steps.rev.nobody.output}}"\n')
        self.assertTrue(any("nobody" in p for p in problems(nokid)))

    def test_a_child_cannot_read_a_sibling_it_runs_beside(self):
        bad = doc_with().replace('prompt: "p beta"', 'prompt: "{{steps.rev.alpha.output}}"')
        self.assertTrue(any("beta" in p and "alpha" in p for p in problems(bad)))
        bad2 = doc_with().replace('prompt: "p beta"', 'prompt: "{{steps.rev.output}}"')
        self.assertTrue(problems(bad2))

    def test_a_child_may_read_an_earlier_step(self):
        text = "name: wf\nsteps:\n  - id: first\n    shell: echo hi\n" + doc_with().split("steps:\n", 1)[1].replace('prompt: "p beta"', 'prompt: "{{steps.first.output}}"')
        self.assertEqual(problems(text), [])

    def test_outline_lists_the_children(self):
        o = engine._outline(engine.parse(doc_with())["steps"], {})
        self.assertEqual(o[0]["kind"], "parallel")
        self.assertEqual([(c["id"], c["kind"], c["model"]) for c in o[0]["steps"]], [("alpha", "agent", "flash"), ("beta", "agent", "flash")])


class Execution(unittest.TestCase):
    def test_children_run_at_the_same_time(self):
        t0 = time.time(); r = run_wf(WF, {"FAKE_SLEEP": "1"}); took = time.time() - t0
        self.assertEqual(r.state["status"], "passed", r.state.get("error"))
        self.assertLess(took, 3.6, "3 children and the judge one after another would take 4s; parallel takes about 2s")
        self.assertEqual(len([c for c in calls() if "/rev." in c]), 3)

    def test_each_child_is_its_own_entry_with_its_own_cost_session_and_log(self):
        r = run_wf(WF)
        parent = r.index["rev"]
        self.assertEqual(parent["type"], "parallel")
        self.assertEqual([c["id"] for c in parent["steps"]], ["rev.alpha", "rev.beta", "rev.gamma"])
        for c in parent["steps"]:
            self.assertEqual((c["type"], c["status"], c["runs"]), ("agent", "passed", 1), c["id"])
            self.assertAlmostEqual(c["cost_usd"], 0.01, 5)
            self.assertTrue(c["session"].startswith("ses_wf"))
            self.assertTrue(os.path.exists(c["last_output_file"]))
        self.assertEqual(len({c["session"] for c in parent["steps"]}), 3)
        self.assertEqual([c["model"] for c in parent["steps"]], ["flash", "flash", "pro"])
        self.assertAlmostEqual(r.cost, 0.04, 5)                  # 3 children + the judge, each counted once
        self.assertAlmostEqual(parent["cost_usd"], 0.03, 5)      # the parent shows what its children cost
        self.assertEqual(parent["status"], "passed")
        saved = json.load(open(os.path.join(r.dir, "state.json")))
        self.assertEqual(saved["steps"][0]["steps"][1]["id"], "rev.beta")
        self.assertGreater(parent["tokens"], 0)

    def test_later_steps_read_each_output_and_the_combined_one(self):
        reply = tempfile.mkdtemp()
        for k in ("alpha", "beta", "gamma"): open(os.path.join(reply, k), "w").write(f"report of {k}")
        r = run_wf(WF, {"FAKE_REPLY_DIR": reply})
        self.assertEqual((r.out["rev.alpha"], r.out["rev.beta"]), ("report of alpha", "report of beta"))
        d = os.path.join(r.dir, "steps")
        judge = open(os.path.join(d, next(f for f in sorted(os.listdir(d)) if f.endswith("-judge.prompt.md")))).read()
        self.assertIn("A said report of alpha B said report of beta", judge)
        self.assertIn("status passed", judge)
        for k in ("alpha", "beta", "gamma"): self.assertIn(f"report of {k}", r.out["rev"])
        self.assertLess(r.out["rev"].index("report of alpha"), r.out["rev"].index("report of gamma"))   # document order, whoever finished first

    def test_one_child_failing_does_not_kill_its_siblings(self):
        r = run_wf(WF, {"FAKE_FAIL_STEP": "rev.beta", "FAKE_SLEEP": "0.3"})
        p = r.index["rev"]
        self.assertEqual({c["id"]: c["status"] for c in p["steps"]}, {"rev.alpha": "passed", "rev.beta": "failed", "rev.gamma": "passed"})
        self.assertEqual(p["status"], "failed")
        self.assertEqual(r.state["status"], "failed")
        self.assertIn("rev.beta", r.state["error"])                    # surfaced in the parent's result
        self.assertIn("beta", p["error"])
        self.assertIn("out of", r.out["rev"].split("FAIL")[0] + r.out["rev.alpha"])
        self.assertTrue(r.out["rev.alpha"])                            # the siblings finished and kept their output
        self.assertIn("beta", r.out["rev"]); self.assertIn("failed", r.out["rev"])
        self.assertEqual(r.index["judge"]["status"], "skipped")

    def test_min_ok_lets_the_parent_pass_and_still_names_the_failure(self):
        text = WF.replace("    parallel:", "    min_ok: 2\n    parallel:")
        r = run_wf(text, {"FAKE_FAIL_STEP": "rev.beta"})
        self.assertEqual(r.index["rev"]["status"], "passed")
        self.assertEqual(r.state["status"], "passed")
        self.assertEqual(r.index["rev.beta"]["status"], "failed")
        self.assertIn("beta", r.out["rev"]); self.assertIn("failed", r.out["rev"])
        self.assertEqual(r.index["rev"]["failed_children"], ["beta"])
        self.assertEqual(r.signal["rev.beta"], "failed")

    def test_min_ok_not_reached_fails(self):
        r = run_wf(WF.replace("    parallel:", "    min_ok: 3\n    parallel:"), {"FAKE_FAIL_STEP": "rev.beta"})
        self.assertEqual(r.state["status"], "failed")

    def test_a_child_crash_is_a_failed_child_not_a_dead_run(self):
        import steps.agent as agent_mod
        real = agent_mod.AgentStep.run
        def boom(self, run, st, loop):
            if st["id"] == "rev.beta": raise RuntimeError("kaput")
            return real(self, run, st, loop)
        with mock.patch.object(agent_mod.AgentStep, "run", boom):
            r = run_wf(WF.replace("    parallel:", "    min_ok: 2\n    parallel:"))
        self.assertEqual(r.index["rev.beta"]["status"], "failed"); self.assertIn("kaput", r.index["rev.beta"]["error"])
        self.assertEqual(r.state["status"], "passed")

    def test_parent_on_error_continue(self):
        r = run_wf(WF.replace("    parallel:", "    on_error: continue\n    parallel:"), {"FAKE_FAIL_STEP": "rev.beta"})
        self.assertEqual(r.index["judge"]["status"], "passed")
        self.assertIn("failed", r.signal["rev"])

    def test_a_child_can_set_its_own_session_dir_and_timeout(self):
        text = doc_with().replace('prompt: "p beta"', 'prompt: "p beta", timeout: 5')
        r = run_wf(text)
        self.assertEqual(r.state["status"], "passed")


class Resume(unittest.TestCase):
    def test_resume_redoes_only_the_failed_child(self):
        r = run_wf(WF, {"FAKE_FAIL_STEP": "rev.beta"})
        self.assertEqual(r.state["status"], "failed")
        sess = {c["id"]: c["session"] for c in r.index["rev"]["steps"]}
        n = len(calls())
        r2 = resume(r, {"FAKE_FAIL_STEP": "nothing-matches"})
        self.assertEqual(r2.state["status"], "passed", r2.state.get("error"))
        new = calls()[n:]
        self.assertEqual(len([c for c in new if "/rev.beta" in c]), 1)
        self.assertEqual(len([c for c in new if "/rev.alpha" in c or "/rev.gamma" in c]), 0)   # passed children are kept
        self.assertEqual(r2.index["rev.beta"]["session"], sess["rev.beta"])                   # the same chat goes on
        self.assertEqual((r2.index["rev.beta"]["runs"], r2.index["rev.alpha"]["runs"]), (2, 1))
        self.assertTrue(r2.out["rev.alpha"])                                                    # kept outputs are still readable
        self.assertAlmostEqual(r2.cost, 0.04, 5)   # the failed child cost nothing; every other turn once

    def test_restart_from_one_child_redoes_that_child_only(self):
        r = run_wf(WF)
        n = len(calls())
        json.dump({"from": "rev.alpha"}, open(os.path.join(r.dir, "resume.json"), "w"))
        r2 = resume(r)
        new = calls()[n:]
        self.assertEqual(len([c for c in new if "/rev.alpha" in c]), 1)
        self.assertEqual(len([c for c in new if "/rev.beta" in c or "/rev.gamma" in c]), 0)
        self.assertEqual(len([c for c in new if "/judge" in c]), 1)

    def test_restart_from_the_parent_redoes_every_child(self):
        r = run_wf(WF)
        n = len(calls())
        json.dump({"from": "rev"}, open(os.path.join(r.dir, "resume.json"), "w"))
        resume(r)
        self.assertEqual(len([c for c in calls()[n:] if "/rev." in c]), 3)

    def test_restart_run_accepts_a_child_id_and_its_model(self):
        r = run_wf(WF)
        with mock.patch.object(engine, "resume_run", return_value={"resumed": True}), mock.patch.object(engine, "stop_run"):
            out = engine.restart_run(r.id, "rev.beta", model="pro")
        self.assertEqual(out, {"ok": True, "run_id": r.id, "from": "rev.beta"})
        self.assertEqual(json.load(open(os.path.join(r.dir, "resume.json")))["models"], {"rev.beta": "pro"})


class Picks(unittest.TestCase):
    def test_a_model_and_engine_picked_on_the_dashboard_reach_one_agent_only(self):
        import capabilities
        self.assertEqual(capabilities.set_step_model("wf-picks", "rev.beta", "sonnet", "claude-code"), {"rev.beta": "sonnet"})
        self.addCleanup(capabilities.set_step_model, "wf-picks", "rev.beta", "", "")
        doc = engine.validate(engine.parse(WF))
        engine.apply_step_models(doc, {"rev.beta": "sonnet"}, None, {"rev.beta": "claude-code"})
        kids = doc["steps"][0]["parallel"]
        self.assertEqual([(k["agent"]["model"], k["agent"].get("engine")) for k in kids], [("flash", None), ("sonnet", "claude-code"), ("pro", None)])

    def test_an_engine_that_cannot_run_the_model_is_refused(self):
        bad = WF.replace("{model: pro, tier: ro}", "{model: pro, tier: ro, engine: claude-code}")
        self.assertTrue(any("gamma" in p for p in problems(bad)), problems(bad))


class Stopping(unittest.TestCase):
    def test_stop_ends_every_running_child(self):
        os.environ.update(FAKE_SLEEP="3"); os.environ.pop("FAKE_FAIL_STEP", None)
        shutil.rmtree(os.environ["FAKE_DIR"], ignore_errors=True); os.makedirs(os.environ["FAKE_DIR"])
        repo = tempfile.mkdtemp()
        with mock.patch.object(engine, "use_git", return_value=False), mock.patch.object(engine.signal, "signal"):   # signal handlers only install in the main thread
            r = engine.Run(engine.new_run(WF, {}, repo))
            import threading
            th = threading.Thread(target=r.execute); th.start()
            time.sleep(1.0); r.stop(); th.join(15)
        os.environ.pop("FAKE_SLEEP")
        self.assertFalse(th.is_alive())
        self.assertEqual(r.state["status"], "stopped")
        self.assertTrue(all(c["status"] == "stopped" for c in r.index["rev"]["steps"]), [c["status"] for c in r.index["rev"]["steps"]])


if __name__ == "__main__":
    unittest.main()
