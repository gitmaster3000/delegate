"""Properties watched during a run (ADR 0010, decision 5): `Watch` on its own (`mcp/verify/monitor.py`), then
through the engine - a house rule stopping a tagged step before it runs, `eventually` still owed at the end,
`at_most` on a way back, a resumed run keeping what it saw, and a child run's events folded into its parent's
own `Watch`, prefixed."""
import json, os, shutil, sys, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "mcp"))

sys.path.insert(0, HERE)
import _env  # noqa: E402  (temp state folder and fake agents.sh, shared by every test file)
TMP = _env.TMP
from verify.monitor import Watch  # noqa: E402
from verify.patterns import AlwaysFollowed, AtMost, Eventually, Never, OnlyAfter  # noqa: E402
import engine  # noqa: E402


def save(name, text):
    """Write a saved workflow into the test state folder, as a user would."""
    os.makedirs(engine.USER_WORKFLOWS, exist_ok=True)
    open(os.path.join(engine.USER_WORKFLOWS, name + ".yaml"), "w").write(text)


def run(yaml_text, vars_=None, workdir=None, env=None):
    """Run a workflow in this process; returns (run, events). Same contract as test_chain.run."""
    for k in ("FAKE_PASS_ON", "FAKE_FAIL_STEP", "FAKE_SLEEP"): os.environ.pop(k, None)
    os.environ.update(env or {})
    shutil.rmtree(os.environ["FAKE_DIR"], ignore_errors=True); os.makedirs(os.environ["FAKE_DIR"])
    rid = engine.new_run(yaml_text, vars_ or {}, workdir or TMP)
    r = engine.Run(rid); r.execute()
    events = [json.loads(l) for l in open(os.path.join(r.dir, "events.jsonl"))]
    return r, events


# ---------------------------------------------------------------- Watch alone, no engine involved

class NeverThroughWatch(unittest.TestCase):
    def test_before_breaks_on_the_tag_it_forbids(self):
        w = Watch([Never(what="#pays", name="n")])
        self.assertIsNone(w.before("a", []))
        self.assertEqual(w.before("b", ["pays"]), "n")

    def test_after_breaks_on_an_end_event(self):
        w = Watch([Never(what="a.failed", name="n")])
        self.assertIsNone(w.after("a", "done"))
        self.assertEqual(w.after("a", "failed"), "n")

    def test_never_owed(self):
        w = Watch([Never(what="#pays", name="n")])
        self.assertEqual(w.owed(), [])


class OnlyAfterThroughWatch(unittest.TestCase):
    def test_before_breaks_without_the_earlier_tag(self):
        w = Watch([OnlyAfter(what="#outward", first="#approval", name="rule")])
        self.assertEqual(w.before("send", ["outward"]), "rule")

    def test_holds_once_the_earlier_tag_is_seen_first(self):
        w = Watch([OnlyAfter(what="#outward", first="#approval", name="rule")])
        self.assertIsNone(w.before("approve", ["approval"]))
        self.assertIsNone(w.before("send", ["outward"]))

    def test_not_owed_even_before_the_earlier_tag(self):
        w = Watch([OnlyAfter(what="#outward", first="#approval", name="rule")])
        self.assertEqual(w.owed(), [])


class AtMostThroughWatch(unittest.TestCase):
    def test_after_breaks_past_the_limit(self):
        w = Watch([AtMost(what="x.done", times=1, name="cap")])
        self.assertIsNone(w.after("x", "done"))
        self.assertEqual(w.after("x", "done"), "cap")

    def test_before_can_break_it_too(self):
        w = Watch([AtMost(what="#fix", times=1, name="cap")])
        self.assertIsNone(w.before("a", ["fix"]))
        self.assertEqual(w.before("b", ["fix"]), "cap")


class EventuallyThroughWatch(unittest.TestCase):
    def test_owed_until_seen_then_holds(self):
        w = Watch([Eventually(what="report", name="must")])
        self.assertEqual(w.owed(), ["must"])
        self.assertIsNone(w.before("report", []))
        self.assertEqual(w.owed(), [])

    def test_never_reported_as_broken_by_before_or_after(self):
        w = Watch([Eventually(what="report", name="must")])
        self.assertIsNone(w.before("other", []))
        self.assertIsNone(w.after("other", "failed"))


class AlwaysFollowedThroughWatch(unittest.TestCase):
    def test_owed_between_what_and_its_follower(self):
        w = Watch([AlwaysFollowed(what="lead.fit", by="reply", name="pair")])
        self.assertIsNone(w.after("lead", "fit"))
        self.assertEqual(w.owed(), ["pair"])
        self.assertIsNone(w.before("reply", []))
        self.assertEqual(w.owed(), [])

    def test_stays_owed_for_a_second_what_with_no_second_follower(self):
        w = Watch([AlwaysFollowed(what="lead.fit", by="reply", name="pair")])
        w.after("lead", "fit"); w.before("reply", [])
        w.after("lead", "fit")
        self.assertEqual(w.owed(), ["pair"])


# ---------------------------------------------------------------- before that would break changes nothing; feed

class BeforeThatWouldBreakChangesNothing(unittest.TestCase):
    def test_state_events_and_status_are_unchanged(self):
        w = Watch([OnlyAfter(what="#outward", first="#approval", name="rule")])
        before_events = [list(e) for e in w.events]
        before_status = w.status()
        name = w.before("send", ["outward"])
        self.assertEqual(name, "rule")
        self.assertEqual(w.events, before_events)
        self.assertEqual(w.status(), before_status)
        self.assertEqual(w.status(), [{"name": "rule", "text": w.patterns[0].text(), "state": "holds"}])

    def test_a_later_before_can_still_pass(self):
        w = Watch([OnlyAfter(what="#outward", first="#approval", name="rule")])
        w.before("send", ["outward"])            # would break; left unrun
        self.assertIsNone(w.before("approve", ["approval"]))
        self.assertIsNone(w.before("send2", ["outward"]))


class FeedThenGoesOn(unittest.TestCase):
    def test_feed_replays_a_trace_then_before_after_see_it(self):
        w1 = Watch([OnlyAfter(what="#outward", first="#approval", name="rule")])
        w1.before("approve", ["approval"])
        w1.before("send", ["outward"])
        w1.after("send", "done")
        trace = [list(e) for e in w1.events]
        w2 = Watch([OnlyAfter(what="#outward", first="#approval", name="rule")])
        w2.feed(trace)
        self.assertEqual(w2.events, trace)
        self.assertIsNone(w2.before("send2", ["outward"]))   # the approval feed already gave it

    def test_feed_updates_state_without_reporting_a_break(self):
        w = Watch([Never(what="#pays", name="n")])
        self.assertIsNone(w.feed([["#pays"]]))
        self.assertEqual(w.status(), [{"name": "n", "text": w.patterns[0].text(), "state": "broken"}])


class NoPropertiesWatchIsCheap(unittest.TestCase):
    def test_empty_patterns_never_breaks_or_owes(self):
        w = Watch([])
        self.assertIsNone(w.before("a", ["x"]))
        self.assertIsNone(w.after("a", "done"))
        self.assertEqual(w.owed(), [])
        self.assertEqual(w.status(), [])


# ---------------------------------------------------------------- through the engine

HOUSE_RULE = "- only_after: {what: '#outward', first: '#approval'}\n  name: rule\n"


def write_house_rule(text):
    """The machine's `properties.yaml`, as a house rule applies to every run started here (ADR 0010 decision
    6) whether or not the workflow itself is valid - unlike a workflow's own `properties:`, never checked by
    `validate`, so this is the way to put a property in front of the runtime `Watch` alone, without the proof
    search in `validate`/`start_run` ever seeing it first."""
    os.makedirs(engine.STATE, exist_ok=True)
    path = os.path.join(engine.STATE, "properties.yaml")
    open(path, "w").write(text)
    return path


class HouseRuleStopsATaggedStepBeforeItRuns(unittest.TestCase):
    def setUp(self):
        self.path = write_house_rule(HOUSE_RULE)
        self.addCleanup(lambda: os.path.exists(self.path) and os.remove(self.path))

    def test_the_step_never_runs_and_the_run_fails_with_the_name(self):
        wf = "steps:\n - id: send\n   shell: 'touch \"$FAKE_DIR/sent\"'\n   tags: [outward]\n"
        r, ev = run(wf)
        self.assertEqual(r.state["status"], "failed", r.state)
        self.assertIn("rule", r.state["error"]); self.assertIn("would be broken by step 'send'", r.state["error"])
        self.assertFalse(os.path.exists(os.path.join(os.environ["FAKE_DIR"], "sent")))
        self.assertTrue(any(e["event"] == "property.broken" for e in ev))

    def test_the_same_workflow_with_approval_first_passes(self):
        wf = ("steps:\n - id: approve\n   shell: 'true'\n   tags: [approval]\n"
              " - id: send\n   shell: 'touch \"$FAKE_DIR/sent\"'\n   tags: [outward]\n")
        r, ev = run(wf)
        self.assertEqual(r.state["status"], "passed", r.state)
        self.assertTrue(os.path.exists(os.path.join(os.environ["FAKE_DIR"], "sent")))


class EventuallyStillOwedFailsAtTheEnd(unittest.TestCase):
    """`eventually: report` as a house rule, never as the workflow's own `properties:` - a workflow with no
    `report` step at all would always be statically broken (every passed path leaves it owed), so `validate`
    would refuse it before a `Run` could even be made; a house rule is never checked there (ADR 0010 decision
    6), so this is what reaches the runtime `Watch` alone."""

    def setUp(self):
        self.path = write_house_rule("- eventually: report\n  name: must_report\n")
        self.addCleanup(lambda: os.path.exists(self.path) and os.remove(self.path))

    def test_a_run_that_never_does_it_fails_at_the_end(self):
        wf = "steps:\n - id: a\n   shell: 'true'\n"
        r, ev = run(wf)
        self.assertEqual(r.state["status"], "failed", r.state)
        self.assertEqual(r.state["error"], "property 'must_report' is still owed at the end")
        self.assertEqual(r.index["a"]["status"], "passed")   # every step it does have passed

    def test_a_run_that_does_it_passes(self):
        wf = "steps:\n - id: report\n   shell: 'true'\n"
        r, ev = run(wf)
        self.assertEqual(r.state["status"], "passed", r.state)
        self.assertEqual(next(p for p in r.state["properties"] if p["name"] == "must_report")["state"], "holds")


class AtMostOnAWayBack(unittest.TestCase):
    """`at_most` as a house rule, for the same reason as above: a `next:` cycle makes the step's visits
    unbounded in the model (ADR 0010 decision 1), so any `at_most` breakable this way is always statically
    broken too, and `validate` would refuse the workflow before this reaches the runtime `Watch`."""
    WF = """
steps:
  - id: a
    shell: |
      f="$FAKE_DIR/a_count"
      n=$(( $(cat "$f" 2>/dev/null || echo 0) + 1 ))
      echo "$n" > "$f"
      if [ "$n" -ge 3 ]; then echo "SIGNAL: stop"; else echo "SIGNAL: again"; fi
    signals: [again, stop]
    tags: [x]
    next: {again: a, stop: end}
"""

    def setUp(self):
        self.path = write_house_rule("- at_most: {what: '#x', times: 2}\n  name: cap\n")
        self.addCleanup(lambda: os.path.exists(self.path) and os.remove(self.path))

    def test_the_third_visit_is_stopped_before_it_runs(self):
        r, ev = run(self.WF)
        self.assertEqual(r.state["status"], "failed", r.state)
        self.assertIn("cap", r.state["error"]); self.assertIn("would be broken by step 'a'", r.state["error"])
        n = int(open(os.path.join(os.environ["FAKE_DIR"], "a_count")).read().strip())
        self.assertEqual(n, 2)   # the third round's command never ran


class AResumedRunKeepsWhatItSaw(unittest.TestCase):
    WF = """
steps:
  - id: report
    shell: 'true'
  - id: boom
    shell: |
      f="$FAKE_DIR/boom_ran"
      if [ -f "$f" ]; then exit 0; else touch "$f"; exit 1; fi
properties:
  - eventually: report
    name: must_report
"""

    def test_the_restored_watch_already_has_what_it_saw_before_the_crash(self):
        r, ev = run(self.WF)
        self.assertEqual(r.state["status"], "failed", r.state)
        self.assertEqual(r.index["report"]["status"], "passed")
        self.assertIn("boom", r.state["error"])
        r2 = engine.Run(r.id, resume=True); r2.execute()
        self.assertEqual(r2.state["status"], "passed", r2.state)
        self.assertEqual(r2.index["report"]["runs"], 1)   # kept, not redone
        self.assertEqual(next(p for p in r2.state["properties"] if p["name"] == "must_report")["state"], "holds")


class ChildRunAndHouseRule(unittest.TestCase):
    """A house rule applies to every workflow started from the same folder, child or not (ADR 0010 decision 6):
    the child's own `Watch` is fed what its parent had already done, so it is stopped exactly when the parent
    gave it nothing, and not stopped when the parent's own approval already happened."""

    def setUp(self):
        self.path = write_house_rule(HOUSE_RULE)
        self.addCleanup(lambda: os.path.exists(self.path) and os.remove(self.path))
        save("cm_kid", "steps:\n - id: send\n   shell: 'touch \"$FAKE_DIR/sent\"'\n   tags: [outward]\n")
        engine.CHILD_POLL = 0.05
        self.addCleanup(lambda: setattr(engine, "CHILD_POLL", 1.0))

    def test_stopped_when_the_parent_had_no_approval(self):
        wf = "steps:\n - id: c\n   workflow: cm_kid\n"
        with mock.patch.object(engine, "use_git", return_value=False):
            r, ev = run(wf)
        self.assertEqual(r.state["status"], "failed", r.state)
        child = r.index["c"]["child_run"]
        self.assertEqual(engine.run_state(child)["status"], "failed")
        self.assertIn("rule", engine.run_state(child)["error"])
        self.assertFalse(os.path.exists(os.path.join(os.environ["FAKE_DIR"], "sent")))

    def test_not_stopped_when_the_parent_had_approval_first(self):
        wf = ("steps:\n - id: approve\n   shell: 'true'\n   tags: [approval]\n"
              " - id: c\n   workflow: cm_kid\n")
        with mock.patch.object(engine, "use_git", return_value=False):
            r, ev = run(wf)
        self.assertEqual(r.state["status"], "passed", r.state)
        self.assertTrue(os.path.exists(os.path.join(os.environ["FAKE_DIR"], "sent")))

    def test_the_parent_sees_the_childs_events_with_the_prefix(self):
        wf = ("steps:\n - id: approve\n   shell: 'true'\n   tags: [approval]\n"
              " - id: c\n   workflow: cm_kid\n")
        with mock.patch.object(engine, "use_git", return_value=False):
            r, ev = run(wf)
        self.assertEqual(r.state["status"], "passed", r.state)
        self.assertIn(sorted(["#outward", "c/send"]), r.state["trace"])
        self.assertIn(["c/send.done"], r.state["trace"])


class NoPropertiesNoNewKeys(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(engine.STATE, "properties.yaml")
        self.addCleanup(lambda: os.path.exists(self.path) and os.remove(self.path))
        if os.path.exists(self.path): os.remove(self.path)

    def test_a_run_without_properties_gets_no_properties_or_trace_key(self):
        wf = "steps:\n - id: a\n   shell: 'true'\n"
        r, ev = run(wf)
        self.assertEqual(r.state["status"], "passed", r.state)
        self.assertNotIn("properties", r.state)
        self.assertNotIn("trace", r.state)


if __name__ == "__main__":
    unittest.main()
