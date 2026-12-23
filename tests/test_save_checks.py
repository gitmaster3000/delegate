"""Save-time checks for `signals:` and `next:` (mcp/steps/checks.py), wired into `validate` (mcp/engine.py).
See the "Branches" part of skills/delegate-workflows/SKILL.md for the YAML these checks are about."""
import glob, os, sys, unittest
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "mcp"))

sys.path.insert(0, HERE)
import _env  # noqa: E402  (temp state folder and fake agents.sh, shared by every test file)
import yaml  # noqa: E402
import engine  # noqa: E402
from steps.checks import find_problems  # noqa: E402


class BadSignalList(unittest.TestCase):
    def test_repeated_word_is_reported(self):
        problems = find_problems([{"id": "a", "shell": "true", "signals": ["x", "x"], "next": {"x": "end"}}])
        self.assertTrue(any("a" in p and "signals" in p for p in problems), problems)

    def test_empty_word_is_reported(self):
        problems = find_problems([{"id": "a", "shell": "true", "signals": ["x", ""]}])
        self.assertTrue(any("a" in p and "signals" in p for p in problems), problems)


class BadNextKey(unittest.TestCase):
    def test_key_outside_signals_is_reported(self):
        problems = find_problems([{"id": "a", "shell": "true", "next": {"nope": "end"}}])
        self.assertTrue(any("a" in p and "nope" in p for p in problems), problems)

    def test_done_and_failed_are_always_allowed(self):
        problems = find_problems([{"id": "a", "shell": "true", "next": {"done": "end", "failed": "end"}}])
        self.assertEqual(problems, [])


class BadNextTarget(unittest.TestCase):
    def test_target_with_no_such_step_is_reported(self):
        problems = find_problems([{"id": "a", "shell": "true", "next": {"done": "ghost"}}])
        self.assertTrue(any("a" in p and "ghost" in p for p in problems), problems)

    def test_end_is_a_valid_target(self):
        problems = find_problems([{"id": "a", "shell": "true", "next": {"done": "end", "failed": "end"}}])
        self.assertEqual(problems, [])


class NextInsideLoop(unittest.TestCase):
    def test_inner_step_with_next_is_reported(self):
        problems = find_problems([{"id": "lp", "loop": {}, "until": {}, "max": 3,
                                    "steps": [{"id": "inner", "shell": "true", "next": {"done": "end"}}]}])
        self.assertTrue(any("inner" in p and "loop" in p for p in problems), problems)

    def test_loop_itself_may_use_next(self):
        problems = find_problems([{"id": "lp", "loop": {}, "until": {}, "max": 3,
                                    "steps": [{"id": "inner", "shell": "true"}],
                                    "next": {"done": "b", "failed": "end"}},
                                   {"id": "b", "shell": "true"}])
        self.assertEqual(problems, [])


class MissingNextEntry(unittest.TestCase):
    def test_uncovered_signal_is_reported(self):
        problems = find_problems([{"id": "a", "shell": "true", "signals": ["x", "y"], "next": {"x": "end"}}])
        self.assertTrue(any("a" in p and "y" in p for p in problems), problems)

    def test_signals_with_no_next_at_all_is_not_reported(self):
        # no `next` means this step routes none of its signals; it just falls through as it always did
        problems = find_problems([{"id": "a", "shell": "true", "signals": ["ok"]}])
        self.assertEqual(problems, [])


class Unreachable(unittest.TestCase):
    def test_step_with_no_way_in_is_reported(self):
        problems = find_problems([
            {"id": "a", "shell": "true", "next": {"done": "end", "failed": "end"}},
            {"id": "b", "shell": "true"},
        ])
        self.assertTrue(any("b" in p and "reached" in p for p in problems), problems)

    def test_plain_list_is_reachable(self):
        problems = find_problems([{"id": "a", "shell": "true"}, {"id": "b", "shell": "true"}])
        self.assertEqual(problems, [])


class DeadEnd(unittest.TestCase):
    def test_step_that_can_only_loop_forever_is_reported(self):
        problems = find_problems([{"id": "a", "shell": "true", "next": {"done": "a", "failed": "a"}}])
        self.assertTrue(any("a" in p and "end" in p for p in problems), problems)

    def test_a_retry_loop_that_can_still_end_is_fine(self):
        problems = find_problems([
            {"id": "a", "shell": "true", "signals": ["again", "stop"], "next": {"again": "a", "stop": "end"}},
        ])
        self.assertEqual(problems, [])


class FailedFailsTheRun(unittest.TestCase):
    """`failed` with `on_error` at its default `stop` fails the run (`Run.run_step` raises `StepFailed`) before
    `next` is read: it neither falls through nor follows a `next` entry."""
    def test_step_reached_only_through_an_unrouted_failed_is_unreachable(self):
        problems = find_problems([
            {"id": "a", "shell": "true", "signals": ["ok"], "next": {"ok": "end", "done": "end"}},
            {"id": "b", "shell": "true"},
        ])
        self.assertTrue(any("'b'" in p and "reached" in p for p in problems), problems)

    def test_only_way_on_through_an_unrouted_failed_does_not_reach_the_end(self):
        problems = find_problems([
            {"id": "a", "shell": "true", "next": {"done": "a"}},
            {"id": "b", "shell": "true"},
        ])
        self.assertTrue(any("'a'" in p and "end" in p for p in problems), problems)

    def test_next_entry_for_failed_is_ignored_without_on_error_continue(self):
        problems = find_problems([
            {"id": "a", "shell": "true", "next": {"done": "end", "failed": "recover"}},
            {"id": "recover", "shell": "true"},
        ])
        self.assertTrue(any("'recover'" in p and "reached" in p for p in problems), problems)

    def test_next_entry_for_failed_keeps_recover_reachable_with_on_error_continue(self):
        problems = find_problems([
            {"id": "a", "shell": "true", "on_error": "continue", "next": {"done": "end", "failed": "recover"}},
            {"id": "recover", "shell": "true"},
        ])
        self.assertEqual(problems, [])

    def test_on_error_continue_with_no_entry_falls_through(self):
        problems = find_problems([
            {"id": "a", "shell": "true", "on_error": "continue", "signals": ["ok"], "next": {"ok": "end", "done": "end"}},
            {"id": "b", "shell": "true"},
        ])
        self.assertEqual(problems, [])


class TwoRulesAtOnce(unittest.TestCase):
    def test_both_messages_come_back(self):
        problems = find_problems([{"id": "a", "shell": "true", "signals": ["x", "x"], "next": {"x": "ghost"}}])
        self.assertTrue(any("a" in p and "signals" in p for p in problems), problems)
        self.assertTrue(any("a" in p and "ghost" in p for p in problems), problems)


class NoNewKeys(unittest.TestCase):
    def test_a_workflow_using_neither_key_has_no_problem(self):
        problems = find_problems([{"id": "a", "shell": "true"}, {"id": "b", "shell": "true"},
                                   {"id": "c", "agent": {"model": "flash"}, "prompt": "hi"}])
        self.assertEqual(problems, [])


class WiredIntoValidate(unittest.TestCase):
    def test_validate_refuses_a_workflow_with_a_bad_next_target(self):
        text = "steps:\n - id: a\n   shell: 'true'\n   next: {done: ghost}\n"
        with self.assertRaises(engine.WorkflowError) as c:
            engine.validate(engine.parse(text))
        self.assertTrue(any("ghost" in e for e in c.exception.errors), c.exception.errors)

    def test_validate_accepts_a_well_formed_branch(self):
        text = ("steps:\n - id: a\n   shell: 'true'\n   signals: [fit, nope]\n"
                "   next: {fit: b, nope: end}\n - id: b\n   shell: 'true'\n")
        engine.validate(engine.parse(text))   # raises on a problem; nothing to assert otherwise


class ShippedWorkflows(unittest.TestCase):
    def test_every_shipped_workflow_has_no_problem(self):
        for path in sorted(glob.glob(os.path.join(ROOT, "workflows", "*.yaml"))):
            doc = yaml.safe_load(open(path)) or {}
            problems = find_problems(doc.get("steps") or [])
            self.assertEqual(problems, [], f"{path}: {problems}")


if __name__ == "__main__":
    unittest.main()
