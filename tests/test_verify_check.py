"""Proof before a run (mcp/verify/check.py, ADR 0010 decision 4): `check` walks a workflow's model and a
property's monitor together, over every path, on small hand-written workflows built with `verify.build`."""
import os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "mcp"))

sys.path.insert(0, HERE)
import _env  # noqa: E402  (temp state folder, shared by every test file)
from verify import build, check  # noqa: E402
from verify.patterns import AlwaysFollowed, AtMost, Eventually, Never, OnlyAfter  # noqa: E402


class OnlyAfterProvenOnEveryPath(unittest.TestCase):
    def test_proven_when_approval_is_on_every_path(self):
        doc = {"steps": [
            {"id": "approve", "shell": "s", "tags": ["approval"]},
            {"id": "send", "shell": "s2", "tags": ["outward"]},
        ]}
        m = build(doc)
        p = OnlyAfter(what="#outward", first="#approval", name="rule")
        [finding] = check(m, [p])
        self.assertEqual(finding.verdict, "proven")
        self.assertEqual(finding.path, ())

    def test_broken_with_the_shortest_path_when_a_branch_goes_around_it(self):
        doc = {"steps": [
            {"id": "a", "shell": "s", "signals": ["x", "y"], "next": {"x": "b", "y": "c", "done": "end"}},
            {"id": "b", "shell": "s2", "tags": ["approval"]},
            {"id": "c", "shell": "s3", "tags": ["outward"]},
        ]}
        m = build(doc)
        p = OnlyAfter(what="#outward", first="#approval", name="rule")
        [finding] = check(m, [p])
        self.assertEqual(finding.verdict, "broken")
        self.assertEqual(finding.path, ("a", "a.y", "c"))


class EventuallyEndsOrFails(unittest.TestCase):
    DOC = {"steps": [
        {"id": "a", "shell": "s", "signals": ["x", "y"], "next": {"x": "report", "y": "end"}},
        {"id": "report", "shell": "s2"},
    ]}

    def test_broken_by_a_branch_that_ends_early(self):
        m = build(self.DOC)
        p = Eventually(what="report", name="rule")
        [finding] = check(m, [p])
        self.assertEqual(finding.verdict, "broken")
        self.assertEqual(finding.path, ("a", "a.y", "end"))

    def test_not_broken_by_a_path_that_fails(self):
        # `a`'s own `failed` edge (always open - the environment is free) reaches FAILED without ever doing
        # `report`; FAILED is never judged for `owed`, so that path must not make this property broken.
        doc = {"steps": [{"id": "a", "shell": "s"}, {"id": "report", "shell": "s2"}]}
        m = build(doc)
        p = Eventually(what="report", name="rule")
        [finding] = check(m, [p])
        self.assertEqual(finding.verdict, "proven")


class AtMostBrokenByAWayBack(unittest.TestCase):
    def test_broken_by_a_way_back(self):
        doc = {"steps": [
            {"id": "start", "shell": "s"},
            {"id": "fix", "shell": "s2", "next": {"done": "fix"}},
        ]}
        m = build(doc)
        p = AtMost(what="fix", times=2, name="rule")
        [finding] = check(m, [p])
        self.assertEqual(finding.verdict, "broken")
        self.assertEqual(finding.path,
                         ("start", "start.done", "fix", "fix.done", "fix", "fix.done", "fix"))


class AlwaysFollowedAcrossALoop(unittest.TestCase):
    def test_proven_when_the_loop_is_followed_by_the_answer_outside_it(self):
        doc = {"steps": [
            {"id": "L", "loop": {}, "max": 1, "until": {"step": "ask", "matches": "ask"},
             "steps": [{"id": "ask", "shell": "s"}]},
            {"id": "reply", "shell": "s2"},
        ]}
        m = build(doc)
        p = AlwaysFollowed(what="ask", by="reply", name="rule")
        [finding] = check(m, [p])
        self.assertEqual(finding.verdict, "proven")


class ClosedChildCannotBeShown(unittest.TestCase):
    def test_a_property_that_would_need_to_see_inside_a_closed_child(self):
        doc = {"steps": [{"id": "call", "workflow": "child"}]}
        m = build(doc)   # no `load`: the child stays closed
        p = Never(what="#pays", name="rule")
        [finding] = check(m, [p])
        self.assertEqual(finding.verdict, "cannot be shown")


class UnusedTagIsProven(unittest.TestCase):
    def test_a_tag_no_step_has_holds_trivially(self):
        doc = {"steps": [{"id": "a", "shell": "s"}]}
        m = build(doc)
        p = Never(what="#nope", name="rule")
        [finding] = check(m, [p])
        self.assertEqual(finding.verdict, "proven")


class FindingCarriesTheNameAndText(unittest.TestCase):
    def test_name_and_text_come_from_the_pattern(self):
        doc = {"steps": [{"id": "a", "shell": "s"}]}
        m = build(doc)
        p = Never(what="#nope", name="my rule")
        [finding] = check(m, [p])
        self.assertEqual(finding.name, "my rule")
        self.assertEqual(finding.text, p.text())


if __name__ == "__main__":
    unittest.main()
