"""The five kinds of property (mcp/verify/patterns.py, ADR 0010 decision 3): each monitor read as a pure
function over a hand-written event sequence, and the parsing that turns `properties:` entries into `Pattern`s."""
import os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "mcp"))

sys.path.insert(0, HERE)
import _env  # noqa: E402  (temp state folder, shared by every test file)
from verify.patterns import (  # noqa: E402
    BROKEN, AlwaysFollowed, AtMost, Eventually, Never, OnlyAfter, PropertyError, kinds, parse, problems,
)


def run_monitor(pattern, events):
    """Feeds `events` (a list of frozensets) to `pattern`'s monitor from its own `start()`. Stops early and
    returns "broken" the moment `step` says BROKEN; otherwise returns "owed" or "fine" after the last event."""
    state = pattern.start()
    for event in events:
        state = pattern.step(state, event)
        if state is BROKEN:
            return "broken"
    return "owed" if pattern.owed(state) else "fine"


class NeverTests(unittest.TestCase):
    def test_kept_when_x_never_happens(self):
        p = Never(what="pays", name="n")
        self.assertEqual(run_monitor(p, [frozenset({"a"}), frozenset({"b"})]), "fine")

    def test_broken_by_the_first_event_with_x(self):
        p = Never(what="pays", name="n")
        self.assertEqual(run_monitor(p, [frozenset({"a"}), frozenset({"pays"})]), "broken")

    def test_never_is_not_owed_at_the_end(self):
        p = Never(what="pays", name="n")
        self.assertEqual(run_monitor(p, []), "fine")


class OnlyAfterTests(unittest.TestCase):
    def test_kept_when_first_comes_before_what(self):
        p = OnlyAfter(what="outward", first="approval", name="n")
        self.assertEqual(run_monitor(p, [frozenset({"approval"}), frozenset({"outward"})]), "fine")

    def test_broken_when_what_comes_with_no_earlier_first(self):
        p = OnlyAfter(what="outward", first="approval", name="n")
        self.assertEqual(run_monitor(p, [frozenset({"outward"})]), "broken")

    def test_event_with_both_does_not_count_as_first_first(self):
        p = OnlyAfter(what="outward", first="approval", name="n")
        # both in the same event: what fires before first is ever "seen" on its own -> broken
        self.assertEqual(run_monitor(p, [frozenset({"outward", "approval"})]), "broken")
        # ... and a later, lone `what` after that combined event still has no earlier *first* of its own,
        # but the monitor already moved past "before" is irrelevant here since it broke already; check a
        # second independent run where the combined event is NOT what, so first is not considered seen:
        p2 = OnlyAfter(what="outward", first="approval", name="n")
        state = p2.start()
        state = p2.step(state, frozenset({"approval", "unrelated"}))
        self.assertNotEqual(state, BROKEN)
        state = p2.step(state, frozenset({"outward"}))
        self.assertNotEqual(state, BROKEN)

    def test_not_owed_at_the_end(self):
        p = OnlyAfter(what="outward", first="approval", name="n")
        self.assertEqual(run_monitor(p, []), "fine")


class AtMostTests(unittest.TestCase):
    def test_kept_at_the_limit(self):
        p = AtMost(what="fix", times=2, name="n")
        self.assertEqual(run_monitor(p, [frozenset({"fix"}), frozenset({"fix"})]), "fine")

    def test_broken_one_past_the_limit(self):
        p = AtMost(what="fix", times=2, name="n")
        events = [frozenset({"fix"}), frozenset({"fix"}), frozenset({"fix"})]
        self.assertEqual(run_monitor(p, events), "broken")

    def test_zero_times_breaks_on_the_first_occurrence(self):
        p = AtMost(what="fix", times=0, name="n")
        self.assertEqual(run_monitor(p, [frozenset({"fix"})]), "broken")

    def test_zero_times_kept_when_it_never_happens(self):
        p = AtMost(what="fix", times=0, name="n")
        self.assertEqual(run_monitor(p, [frozenset({"other"})]), "fine")


class EventuallyTests(unittest.TestCase):
    def test_owed_until_it_happens(self):
        p = Eventually(what="report", name="n")
        self.assertEqual(run_monitor(p, [frozenset({"other"})]), "owed")

    def test_fine_once_it_happens(self):
        p = Eventually(what="report", name="n")
        self.assertEqual(run_monitor(p, [frozenset({"other"}), frozenset({"report"})]), "fine")

    def test_never_broken_mid_run(self):
        p = Eventually(what="report", name="n")
        state = p.start()
        for event in [frozenset({"x"}), frozenset({"y"})]:
            state = p.step(state, event)
            self.assertNotEqual(state, BROKEN)


class AlwaysFollowedTests(unittest.TestCase):
    def test_fine_when_by_comes_after_what(self):
        p = AlwaysFollowed(what="lead.fit", by="reply", name="n")
        self.assertEqual(run_monitor(p, [frozenset({"lead.fit"}), frozenset({"reply"})]), "fine")

    def test_owed_when_by_never_comes(self):
        p = AlwaysFollowed(what="lead.fit", by="reply", name="n")
        self.assertEqual(run_monitor(p, [frozenset({"lead.fit"})]), "owed")

    def test_a_by_in_the_same_event_does_not_resolve_its_own_what(self):
        p = AlwaysFollowed(what="lead.fit", by="reply", name="n")
        self.assertEqual(run_monitor(p, [frozenset({"lead.fit", "reply"})]), "owed")

    def test_never_broken_mid_run(self):
        p = AlwaysFollowed(what="lead.fit", by="reply", name="n")
        state = p.start()
        for event in [frozenset({"lead.fit"}), frozenset({"lead.fit"}), frozenset({"reply"})]:
            state = p.step(state, event)
            self.assertNotEqual(state, BROKEN)


class ParseGoodEntries(unittest.TestCase):
    def test_parses_every_kind_with_a_name(self):
        props = [
            {"never": "#pays", "name": "no paying"},
            {"only_after": {"what": "#outward", "first": "#approval"}, "name": "ask first"},
            {"at_most": {"what": "fix", "times": 3}, "name": "few fixes"},
            {"eventually": "report", "name": "reports"},
            {"always_followed": {"what": "lead.fit", "by": "reply"}, "name": "replies"},
        ]
        patterns = parse(props)
        self.assertEqual([p.name for p in patterns],
                         ["no paying", "ask first", "few fixes", "reports", "replies"])
        self.assertEqual(problems(props), [])

    def test_name_defaults_to_text_when_absent(self):
        patterns = parse([{"never": "#pays"}])
        self.assertEqual(patterns[0].name, patterns[0].text())


class ParseBadEntries(unittest.TestCase):
    def test_two_kinds_is_an_error_naming_the_entry(self):
        msgs = problems([{"never": "x", "eventually": "y"}])
        self.assertEqual(len(msgs), 1)
        self.assertIn("property 0", msgs[0])
        with self.assertRaises(PropertyError):
            parse([{"never": "x", "eventually": "y"}])

    def test_no_kind_is_an_error_naming_the_entry(self):
        msgs = problems([{"name": "nothing here"}])
        self.assertEqual(len(msgs), 1)
        self.assertIn("property 0", msgs[0])

    def test_wrong_shape_is_an_error(self):
        for entry in [{"never": ""}, {"only_after": "not a mapping"}, {"only_after": {"what": "x"}},
                      {"at_most": {"what": "x", "times": -1}}, {"at_most": {"what": "x", "times": "many"}}]:
            msgs = problems([entry])
            self.assertEqual(len(msgs), 1, entry)
            self.assertIn("property 0", msgs[0])

    def test_empty_name_is_an_error(self):
        msgs = problems([{"never": "x", "name": "  "}])
        self.assertEqual(len(msgs), 1)
        self.assertIn("property 0", msgs[0])

    def test_problems_never_raises(self):
        self.assertEqual(problems(None), [])
        self.assertEqual(problems("not a list"), ["`properties` must be a list"])
        self.assertEqual(len(problems([1, {"never": "x"}])), 1)


class RegistryContract(unittest.TestCase):
    SAMPLES = {
        "never": "x",
        "only_after": {"what": "x", "first": "y"},
        "at_most": {"what": "x", "times": 1},
        "eventually": "x",
        "always_followed": {"what": "x", "by": "y"},
    }

    def test_every_registered_kind_has_a_unique_non_empty_name(self):
        all_kinds = kinds()
        self.assertEqual(set(all_kinds), set(self.SAMPLES))
        self.assertEqual(len(all_kinds), len(set(all_kinds)))
        for k in all_kinds:
            self.assertTrue(k)

    def test_every_registered_kind_has_a_hashable_start(self):
        for kind, sample in self.SAMPLES.items():
            pattern = parse([{kind: sample}])[0]
            hash(pattern.start())   # raises TypeError if not hashable


if __name__ == "__main__":
    unittest.main()
