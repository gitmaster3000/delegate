"""The `person` step kind: a run that reaches it saves and ends as `waiting`; `answer_run` gives the answer and starts
the run again, and the step then ends with the chosen word as its signal and the note as its output."""
import json, os, shutil, sys, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "mcp"))

sys.path.insert(0, HERE)
import _env  # noqa: E402  (temp state folder and fake agents.sh, shared by every test file)
TMP = _env.TMP
import engine  # noqa: E402


def run(yaml_text, vars_=None, workdir=None, env=None):
    for k in ("FAKE_PASS_ON", "FAKE_FAIL_STEP", "FAKE_SLEEP"): os.environ.pop(k, None)
    os.environ.update(env or {})
    shutil.rmtree(os.environ["FAKE_DIR"], ignore_errors=True); os.makedirs(os.environ["FAKE_DIR"])
    rid = engine.new_run(yaml_text, vars_ or {}, workdir or TMP)
    r = engine.Run(rid); r.execute()
    events = [json.loads(l) for l in open(os.path.join(r.dir, "events.jsonl"))]
    return r, events


def events_of(run_id):
    return [json.loads(l) for l in open(os.path.join(engine.RUNS, run_id, "events.jsonl"))]


def again(run_id):
    """The run, started again in this process (what `_spawn` does in another one)."""
    r = engine.Run(run_id, resume=True); r.execute()
    return r


class Base(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(engine, "_spawn", return_value=os.getpid()); p.start(); self.addCleanup(p.stop)

    def answer(self, r, signal, **kw):
        res = engine.answer_run(r.id, signal, **kw)
        self.assertTrue(res.get("answered"), res)
        return again(r.id)


SEND_OR_DROP = """
name: ask
vars: {who: Dana}
steps:
  - id: draft
    shell: 'echo the quote'
  - id: approve
    person: "Send this to {{vars.who}}?"
    show: "{{steps.draft.output}}"
    signals: [send, drop]
    next: {send: out, drop: end}
  - id: out
    shell: 'echo sent'
"""


class Waiting(Base):
    def test_the_run_ends_waiting_and_the_step_after_has_not_run(self):
        r, ev = run(SEND_OR_DROP, {"who": "Dana"})
        self.assertEqual(r.state["status"], "waiting", r.state)
        w = engine.run_state(r.id)["waiting"]
        self.assertEqual(w["step"], "approve")
        self.assertEqual(w["question"], "Send this to Dana?")
        self.assertEqual(w["show"], "the quote")
        self.assertEqual(w["signals"], ["send", "drop"])
        self.assertEqual(r.index["approve"]["status"], "waiting")
        self.assertEqual(r.index["out"]["status"], "pending")
        self.assertNotIn("out", r.out)
        self.assertIn("step.waiting", [x["event"] for x in ev])
        self.assertIn("run.waiting", [x["event"] for x in ev])


class Answer(Base):
    def test_send_goes_on_and_the_note_is_the_output(self):
        r, _ = run(SEND_OR_DROP, {"who": "Dana"})
        r2 = self.answer(r, "send", note="ok", by="ali")
        self.assertEqual(r2.state["status"], "passed", r2.state)
        self.assertEqual(r2.index["out"]["status"], "passed")
        self.assertEqual(r2.index["approve"]["signal"], "send")
        self.assertEqual(r2.out["approve"], "ok")
        self.assertEqual(r2.index["approve"]["runs"], 1)
        answered = [x for x in events_of(r.id) if x["event"] == "step.answered"]
        self.assertEqual(len(answered), 1)
        self.assertEqual(answered[0]["by"], "ali")
        self.assertEqual(answered[0]["signal"], "send")
        self.assertFalse(os.path.exists(os.path.join(r.dir, "answers", "approve.json")))
        self.assertTrue(os.path.exists(os.path.join(r.dir, "answers", "approve.1.used.json")))

    def test_drop_ends_the_run_without_the_next_step(self):
        r, _ = run(SEND_OR_DROP, {"who": "Dana"})
        r2 = self.answer(r, "drop")
        self.assertEqual(r2.state["status"], "passed", r2.state)
        self.assertNotEqual(r2.index["out"]["status"], "passed")
        self.assertNotIn("out", r2.out)

    def test_an_answer_outside_the_signals_is_refused_and_the_run_keeps_waiting(self):
        r, _ = run(SEND_OR_DROP, {"who": "Dana"})
        res = engine.answer_run(r.id, "maybe")
        self.assertFalse(res["answered"])
        self.assertIn("send", " ".join(res["errors"]))
        self.assertIn("drop", " ".join(res["errors"]))
        self.assertEqual(engine.run_state(r.id)["status"], "waiting")

    def test_resume_without_an_answer_is_refused(self):
        r, _ = run(SEND_OR_DROP, {"who": "Dana"})
        res = engine.resume_run(r.id)
        self.assertFalse(res["resumed"])
        self.assertIn("workflow_answer", " ".join(res["errors"]))
        self.assertEqual(engine.run_state(r.id)["status"], "waiting")

    def test_answering_a_run_that_is_not_waiting_is_refused(self):
        r, _ = run("steps:\n - id: a\n   shell: 'true'\n")
        res = engine.answer_run(r.id, "done")
        self.assertFalse(res["answered"])
        self.assertTrue(res["errors"])

    def test_without_signals_the_one_button_is_done(self):
        r, _ = run("steps:\n - id: ask\n   person: 'Ready?'\n - id: after\n   shell: 'echo go'\n")
        self.assertEqual(engine.run_state(r.id)["waiting"]["signals"], ["done"])
        r2 = self.answer(r, "done")
        self.assertEqual(r2.state["status"], "passed", r2.state)
        self.assertEqual(r2.index["after"]["status"], "passed")


class WayBack(Base):
    WF = """
steps:
  - id: draft
    shell: 'echo draft'
  - id: approve
    person: "Good?"
    signals: [redo, ok]
    next: {redo: draft, ok: end}
"""

    def test_asked_twice_takes_two_answers_in_turn(self):
        r, _ = run(self.WF)
        r2 = self.answer(r, "redo", note="again")
        self.assertEqual(r2.state["status"], "waiting", r2.state)
        self.assertEqual(r2.index["draft"]["runs"], 2)
        self.assertEqual(r2.index["approve"]["runs"], 2)
        self.assertFalse(engine.resume_run(r.id)["resumed"])   # the first answer is not used again
        r3 = self.answer(r, "ok", note="fine")
        self.assertEqual(r3.state["status"], "passed", r3.state)
        self.assertEqual(r3.out["approve"], "fine")
        self.assertEqual([x["signal"] for x in events_of(r.id) if x["event"] == "step.answered"], ["redo", "ok"])
        self.assertTrue(os.path.exists(os.path.join(r.dir, "answers", "approve.2.used.json")))


class Property(Base):
    WF = """
steps:
  - id: approve
    person: "Send it?"
    tags: [approval]
    signals: [send, drop]
    next: {send: out, drop: end}
  - id: out
    shell: 'echo sent'
    tags: [outward]
properties:
  - only_after: {what: "#outward", first: "#approval"}
    name: ask first
"""

    def test_a_run_with_an_answer_passes_and_the_checker_proves_it(self):
        r, _ = run(self.WF)
        r2 = self.answer(r, "send")
        self.assertEqual(r2.state["status"], "passed", r2.state)
        findings = engine.verify_workflow(engine.parse(self.WF))
        self.assertEqual([f["verdict"] for f in findings], ["proven"], findings)


    def test_the_trace_holds_the_person_steps_start_once(self):
        r, _ = run(self.WF)
        r2 = self.answer(r, "send")
        trace = engine.run_state(r2.id)["trace"]
        self.assertEqual(trace.count(["#approval", "approve"]), 1, trace)
        self.assertEqual(trace.count(["approve.send"]), 1, trace)


class Crash(BaseException):
    """Stands for the process dying: nothing in the engine catches it."""


class Robust(Base):
    def test_restart_and_accept_are_refused_while_waiting_and_write_nothing(self):
        wf = ("steps:\n - id: lp\n   loop: {}\n   max: 2\n   until: {step: rev, matches: 'OK'}\n   steps:\n"
              "    - id: rev\n      shell: 'echo OK'\n - id: ask\n   person: 'Go?'\n - id: after\n   shell: 'echo go'\n")
        r, _ = run(wf)
        self.assertEqual(r.state["status"], "waiting", r.state)
        for res in (engine.restart_run(r.id, "rev"), engine.accept_loop(r.id, "lp")):
            self.assertFalse(res["ok"])
            self.assertIn("waits for a person", res["error"])
            self.assertFalse(os.path.exists(os.path.join(r.dir, "resume.json")))
        self.assertEqual(engine.run_state(r.id)["status"], "waiting")

    def test_steps_before_the_waiting_one_are_not_run_again(self):
        wf = ("steps:\n - id: a\n   shell: 'exit 1'\n   on_error: continue\n - id: ask\n   person: 'Go?'\n"
              " - id: after\n   shell: 'echo go'\n")
        r, _ = run(wf)
        self.assertEqual(r.index["a"]["status"], "failed")
        r2 = self.answer(r, "done")
        self.assertEqual(r2.state["status"], "passed", r2.state)
        self.assertEqual(r2.index["a"]["runs"], 1)
        self.assertEqual(r2.index["after"]["status"], "passed")

    def test_a_second_answer_while_one_is_pending_is_refused(self):
        r, _ = run(SEND_OR_DROP)
        d = os.path.join(r.dir, "answers"); os.makedirs(d, exist_ok=True)
        open(os.path.join(d, "approve.json"), "w").write(json.dumps({"signal": "send", "note": "first", "by": "a"}))
        res = engine.answer_run(r.id, "drop")
        self.assertFalse(res["answered"])
        self.assertIn("already answered", " ".join(res["errors"]))
        self.assertEqual(json.load(open(os.path.join(d, "approve.json")))["note"], "first")

    def test_a_crash_after_taking_the_answer_loses_nothing(self):
        r, _ = run(Property.WF)
        self.assertTrue(engine.answer_run(r.id, "send")["answered"])
        real = engine.Run.event
        def event(self, level, ev, msg, step=None, **kw):
            if ev == "step.end" and step == "approve": raise Crash()
            return real(self, level, ev, msg, step, **kw)
        with mock.patch.object(engine.Run, "event", event), self.assertRaises(Crash):
            engine.Run(r.id, resume=True).execute()
        self.assertTrue(os.path.exists(os.path.join(r.dir, "answers", "approve.json")))   # still there for the next try
        r2 = again(r.id)
        self.assertEqual(r2.state["status"], "passed", r2.state)
        self.assertEqual(r2.index["approve"]["signal"], "send")
        self.assertEqual(r2.index["approve"]["runs"], 1)
        self.assertEqual(engine.run_state(r.id)["trace"].count(["#approval", "approve"]), 1)
        self.assertTrue(os.path.exists(os.path.join(r.dir, "answers", "approve.1.used.json")))

    def test_a_waiting_run_can_be_stopped_and_asks_again_on_resume(self):
        r, _ = run(SEND_OR_DROP)
        self.assertFalse(engine.pause_run(r.id)["ok"])
        self.assertTrue(engine.stop_run(r.id)["stopped"])
        st = engine.run_state(r.id)
        self.assertEqual(st["status"], "stopped")
        self.assertNotIn("waiting", st)
        self.assertIn("run.stopped", [x["event"] for x in events_of(r.id)])
        self.assertFalse(engine.answer_run(r.id, "send")["answered"])
        self.assertTrue(engine.resume_run(r.id)["resumed"])
        r2 = again(r.id)
        self.assertEqual(r2.state["status"], "waiting", r2.state)
        self.assertEqual(r2.index["approve"]["runs"], 1)
        self.assertEqual(r2.index["draft"]["runs"], 1)
        self.assertEqual(engine.run_state(r.id)["waiting"]["step"], "approve")


class Validation(unittest.TestCase):
    def check(self, text, needle):
        with self.assertRaises(engine.WorkflowError) as c: engine.validate(engine.parse(text))
        self.assertTrue(any(needle in e for e in c.exception.errors), c.exception.errors)

    def test_an_empty_person_is_refused(self):
        self.check("steps:\n - id: a\n   person: '  '\n", "person")

    def test_show_only_belongs_on_a_person_step(self):
        self.check("steps:\n - id: a\n   shell: 'true'\n   show: hi\n", "show")

    def test_a_person_step_inside_a_loop_is_refused(self):
        self.check("steps:\n - id: l\n   loop: {}\n   until: {step: p, matches: x}\n   steps:\n    - id: p\n      person: 'ok?'\n",
                   "a person step inside a loop is not supported yet")

    def test_a_person_step_is_valid(self):
        engine.validate(engine.parse(SEND_OR_DROP))

    def test_a_bad_reference_in_person_or_show_is_refused(self):
        self.check("steps:\n - id: a\n   person: 'ok {{steps.nope.output}}?'\n", "unknown step")
        self.check("steps:\n - id: a\n   person: 'ok?'\n   show: '{{vars.nope}}'\n", "undeclared var")

    def test_a_person_step_in_a_child_workflow_is_refused(self):
        path = os.path.join(engine.USER_WORKFLOWS, "person_child.yaml")
        os.makedirs(engine.USER_WORKFLOWS, exist_ok=True)
        open(path, "w").write("steps:\n - id: ask\n   person: 'ok?'\n")
        self.addCleanup(os.remove, path)
        res = engine.start_run("person_child", {}, TMP, parent={"run_id": "top", "step": "s", "depth": 0, "origin": None})
        self.assertFalse(res["started"])
        self.assertIn("a person step in a child workflow is not supported yet", " ".join(res["errors"]))


if __name__ == "__main__":
    unittest.main()


class InARealProcess(unittest.TestCase):
    """A run's own process executes engine.py as `__main__`. The tests above run it as the module `engine`, where a
    step that raised `engine.Waiting` and the engine that caught it were the same class by accident. This starts the
    engine the way `_spawn` does, so the two cannot drift apart again."""

    def test_the_waiting_signal_is_one_class_for_the_engine_and_the_step(self):
        import steps.base
        self.assertIs(engine.Waiting, steps.base.Waiting)

    def test_a_run_started_as_a_script_waits_instead_of_failing(self):
        import subprocess
        rid = engine.new_run("name: ask\nsteps:\n  - id: approve\n    person: Go on?\n    signals: [go, stop]\n", {}, TMP)
        out = subprocess.run([sys.executable, os.path.join(ROOT, "mcp", "engine.py"), "run", rid], cwd=TMP,
                             env={**os.environ, "DELEGATE_NO_UI": "1"}, capture_output=True, text=True, timeout=60)
        state = engine.run_state(rid)
        self.assertEqual(state["status"], "waiting", out.stdout + out.stderr)
        self.assertEqual(state["waiting"]["signals"], ["go", "stop"])
