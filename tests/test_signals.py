"""Signals and arrows: a top-level step gives a signal (a shell step's `SIGNAL: <word>` line, `done`/`failed`
otherwise), and `next:` sends the run to the step that signal names, or ends it. See the "Branches" part of
skills/delegate-workflows/SKILL.md for the YAML."""
import json, os, shutil, sys, unittest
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


class ThreeWayBranch(unittest.TestCase):
    WF = """
steps:
  - id: route
    shell: |
      echo deciding
      echo "SIGNAL: b"
    signals: [a, b, c]
    next: {a: step_a, b: step_b, c: step_c}
  - id: step_a
    shell: 'echo A'
    next: {done: end}
  - id: step_b
    agent: {model: flash, tier: ro}
    prompt: hi
    next: {done: end}
  - id: step_c
    shell: 'echo C'
    next: {done: end}
"""

    def test_only_the_signalled_branch_runs(self):
        r, ev = run(self.WF)
        self.assertEqual(r.state["status"], "passed", r.state)
        self.assertEqual(r.out["route"], "deciding")
        self.assertEqual(r.index["step_b"]["status"], "passed")
        self.assertEqual(r.index["step_a"]["status"], "skipped")
        self.assertEqual(r.index["step_c"]["status"], "skipped")
        self.assertNotIn("step_a", r.out)
        self.assertNotIn("step_c", r.out)


class WayBack(unittest.TestCase):
    WF = """
steps:
  - id: a
    shell: |
      f="$FAKE_DIR/a_count"
      n=$(( $(cat "$f" 2>/dev/null || echo 0) + 1 ))
      echo "$n" > "$f"
      if [ "$n" -ge 2 ]; then echo "SIGNAL: stop"; else echo "SIGNAL: again"; fi
    signals: [again, stop]
    next: {again: a, stop: end}
  - id: never
    shell: 'echo should_not_run; exit 1'
"""

    def test_ends_on_the_second_visit(self):
        r, ev = run(self.WF)
        self.assertEqual(r.state["status"], "passed", r.state)
        self.assertEqual(r.index["a"]["runs"], 2)
        self.assertEqual(r.index["never"]["status"], "skipped")


class EndsTheRun(unittest.TestCase):
    WF = """
steps:
  - id: a
    shell: 'echo "SIGNAL: x"'
    signals: [x]
    next: {x: end}
  - id: b
    shell: 'echo should_not_run; exit 1'
"""

    def test_end_target_passes_and_skips_the_rest(self):
        r, ev = run(self.WF)
        self.assertEqual(r.state["status"], "passed", r.state)
        self.assertEqual(r.index["b"]["status"], "skipped")
        self.assertNotIn("b", r.out)


class BadSignal(unittest.TestCase):
    WF = """
steps:
  - id: a
    shell: 'echo "SIGNAL: nope"'
    signals: [ok]
"""

    def test_word_outside_signals_fails_the_step(self):
        r, ev = run(self.WF)
        self.assertEqual(r.state["status"], "failed", r.state)
        self.assertEqual(r.index["a"]["status"], "failed")
        self.assertIn("nope", r.index["a"]["error"])
        self.assertIn("ok", r.index["a"]["error"])


class RunawayLimit(unittest.TestCase):
    WF = """
steps:
  - id: spin
    shell: |
      f="$FAKE_DIR/spin_count"
      n=$(( $(cat "$f" 2>/dev/null || echo 0) + 1 ))
      echo "$n" > "$f"
      echo "SIGNAL: again"
    signals: [again]
    next: {again: spin}
"""

    def test_a_step_reached_more_than_20_times_fails_the_run(self):
        r, ev = run(self.WF)
        self.assertEqual(r.state["status"], "failed", r.state)
        self.assertIn("step 'spin' ran 20 times", r.state["error"])
        n = int(open(os.path.join(os.environ["FAKE_DIR"], "spin_count")).read().strip())
        self.assertEqual(n, 20)


class ResumeAfterJump(unittest.TestCase):
    WF = """
steps:
  - id: a
    shell: 'echo "SIGNAL: go"'
    signals: [go]
    next: {go: c}
  - id: b
    shell: |
      touch "$FAKE_DIR/b_ran"
      echo B
  - id: c
    shell: |
      f="$FAKE_DIR/c_ran"
      if [ -f "$f" ]; then
        echo C2
      else
        touch "$f"
        exit 1
      fi
"""

    def test_resume_continues_from_the_step_it_stopped_at(self):
        r, ev = run(self.WF)
        self.assertEqual(r.state["status"], "failed", r.state)
        self.assertEqual(r.index["a"]["status"], "passed")
        self.assertEqual(r.index["c"]["status"], "failed")
        self.assertFalse(os.path.exists(os.path.join(os.environ["FAKE_DIR"], "b_ran")))
        r2 = engine.Run(r.id, resume=True); r2.execute()
        self.assertEqual(r2.state["status"], "passed", r2.state)
        self.assertEqual(r2.index["c"]["status"], "passed")
        self.assertEqual(r2.index["a"]["runs"], 1)                     # not redone
        self.assertEqual(r2.index["b"]["status"], "skipped")           # never on the path, before or after resume
        self.assertFalse(os.path.exists(os.path.join(os.environ["FAKE_DIR"], "b_ran")))


class NoNewKeys(unittest.TestCase):
    WF = """
steps:
  - id: a
    shell: 'echo A'
  - id: b
    shell: 'echo B'
  - id: c
    shell: 'echo {{steps.a.output}}-{{steps.b.output}}'
"""

    def test_runs_as_before_without_signals_or_next(self):
        r, ev = run(self.WF)
        self.assertEqual(r.state["status"], "passed", r.state)
        self.assertEqual(r.out["c"], "A-B")
        self.assertNotIn("branch_cursor", r.state)


if __name__ == "__main__":
    unittest.main()
