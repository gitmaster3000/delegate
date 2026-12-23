"""The `decision` step kind: one model call that answers a question with exactly one of the step's `signals`;
`next:` routes on the word, and a reply that is none of them fails the step."""
import json, os, shutil, sys, unittest
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "mcp"))

sys.path.insert(0, HERE)
import _env  # noqa: E402  (temp state folder and fake agents.sh, shared by every test file)
TMP = _env.TMP
import engine  # noqa: E402


def run(yaml_text, reply):
    for k in ("FAKE_PASS_ON", "FAKE_FAIL_STEP", "FAKE_SLEEP", "FAKE_REPLY_DIR"): os.environ.pop(k, None)
    os.environ["FAKE_REPLY"] = reply
    shutil.rmtree(os.environ["FAKE_DIR"], ignore_errors=True); os.makedirs(os.environ["FAKE_DIR"])
    rid = engine.new_run(yaml_text, {}, TMP)
    r = engine.Run(rid)
    try: r.execute()
    except Exception: pass
    return r


WF = """
name: lead
steps:
  - id: read
    shell: 'echo a lead from Dana'
  - id: triage
    decide: "Is this lead worth a quote?"
    given: "{{steps.read.output}}"
    signals: [yes please, not now]
    next: {yes please: quote, not now: other}%s
  - id: quote
    shell: 'echo quoted'
    next: {done: end}
  - id: other
    shell: 'echo handled'
"""


class Validation(unittest.TestCase):
    def check(self, text): return engine.validate(engine.yaml.safe_load(text))

    def test_the_contract_is_accepted(self):
        self.check(WF % "")
        self.check(WF.replace("given:", "model: haiku\n    given:") % "")

    def test_refused(self):
        for bad, word in ((WF.replace('"Is this lead worth a quote?"', '""'), "decide"),
                          (WF.replace("[yes please, not now]", "[only]").replace("next: {yes please: quote, not now: other}", ""), "at least 2"),
                          (WF.replace("shell: 'echo handled'", "shell: 'echo handled'\n    given: x"), "given"),
                          (WF.replace("shell: 'echo handled'", "shell: 'echo handled'\n    model: haiku"), "model")):
            with self.assertRaises(engine.WorkflowError) as cm: self.check(bad % "")
            self.assertIn(word, str(cm.exception.args[0]))

    def test_a_reference_in_given_is_checked(self):
        with self.assertRaises(engine.WorkflowError): self.check(WF.replace("steps.read.output", "steps.nope.output") % "")

    def test_outline_names_the_kind(self):
        self.assertEqual([s["kind"] for s in engine._outline(engine.yaml.safe_load(WF % "")["steps"], {})], ["shell", "decision", "shell", "shell"])


class Running(unittest.TestCase):
    def test_the_chosen_word_routes(self):
        r = run(WF % "", "Yes please.")
        self.assertEqual(r.state["status"], "passed", r.state)
        self.assertEqual(r.signal["triage"], "yes please")
        self.assertEqual(r.index["quote"]["status"], "passed")
        self.assertEqual(r.index["other"]["status"], "skipped")
        self.assertEqual(r.index["triage"]["model"], engine.default_task_model())
        prompt = open(next(os.path.join(r.dir, "steps", f) for f in os.listdir(os.path.join(r.dir, "steps")) if f.endswith("triage.prompt.md"))).read()
        self.assertIn("a lead from Dana", prompt); self.assertIn("yes please\nnot now", prompt)

    def test_the_other_word_ends_the_run(self):
        r = run(WF % "", '**"Not now"**')
        self.assertEqual(r.signal["triage"], "not now")
        self.assertEqual(r.index["quote"]["status"], "skipped"); self.assertEqual(r.index["other"]["status"], "passed")

    def test_a_reply_that_is_not_a_word_fails_the_step(self):
        r = run(WF % "", "Maybe, hard to say")
        self.assertEqual(r.index["triage"]["status"], "failed")
        self.assertTrue(r.index["triage"]["error"].startswith("the reply was not one of: yes please, not now"), r.index["triage"]["error"])
        self.assertIn("Maybe, hard to say", r.index["triage"]["error"])
        self.assertEqual(r.state["status"], "failed")

    def test_a_bad_reply_can_be_routed_on_failed(self):
        wf = WF.replace("next: {yes please: quote, not now: other}", "on_error: continue\n    next: {yes please: quote, not now: end, failed: other}") % ""
        r = run(wf, "no idea")
        self.assertEqual(r.index["triage"]["status"], "failed")
        self.assertEqual(r.index["other"]["status"], "passed")
        self.assertEqual(r.index["quote"]["status"], "skipped")


if __name__ == "__main__":
    unittest.main()
