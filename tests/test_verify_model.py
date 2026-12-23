"""The workflow model (mcp/verify/model.py, ADR 0010 decisions 1 and 2): a workflow turned into a transition
system, one state per step and one edge per signal. Every workflow here is written by hand, small, and never
runs - `build` only turns the document into a `Model`, it does not execute anything."""
import glob, os, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "mcp"))

sys.path.insert(0, HERE)
import _env  # noqa: E402  (temp state folder, shared by every test file)
import yaml  # noqa: E402
from verify import END, FAILED, Edge, Model, build  # noqa: E402

WORKFLOWS_DIR = os.path.join(ROOT, "workflows")


class ThreePlainSteps(unittest.TestCase):
    def test_falls_through_in_order_then_ends(self):
        doc = {"steps": [{"id": "a", "shell": "s1"}, {"id": "b", "shell": "s2"}, {"id": "c", "shell": "s3"}]}
        m = build(doc)
        self.assertEqual(m.initial, "a")
        self.assertEqual(set(m.states), {"a", "b", "c"})
        self.assertEqual(m.states["a"].atoms, frozenset({"a"}))
        self.assertEqual(m.states["b"].atoms, frozenset({"b"}))
        a_done = next(e for e in m.states["a"].edges if e.events == (frozenset({"a.done"}),))
        self.assertEqual(a_done.target, "b")
        a_failed = next(e for e in m.states["a"].edges if e.events == (frozenset({"a.failed"}),))
        self.assertEqual(a_failed.target, FAILED)
        c = m.states["c"]
        c_done = next(e for e in c.edges if e.events == (frozenset({"c.done"}),))
        self.assertEqual(c_done.target, END)
        c_failed = next(e for e in c.edges if e.events == (frozenset({"c.failed"}),))
        self.assertEqual(c_failed.target, FAILED)


class ThreeWayBranch(unittest.TestCase):
    def test_next_picks_a_target_per_signal(self):
        doc = {"steps": [
            {"id": "a", "shell": "s", "signals": ["x", "y"], "next": {"x": "b", "y": "c", "done": "end"}},
            {"id": "b", "shell": "s2"},
            {"id": "c", "shell": "s3"},
        ]}
        m = build(doc)
        a = m.states["a"]
        targets = {next(iter(e.events[0])): e.target for e in a.edges}
        self.assertEqual(targets, {"a.x": "b", "a.y": "c", "a.done": END, "a.failed": FAILED})


class WayBack(unittest.TestCase):
    def test_next_can_point_at_an_earlier_step(self):
        doc = {"steps": [{"id": "a", "shell": "s"}, {"id": "b", "shell": "s2", "next": {"done": "a"}}]}
        m = build(doc)
        b_done = next(e for e in m.states["b"].edges if e.events == (frozenset({"b.done"}),))
        self.assertEqual(b_done.target, "a")


class NextToEnd(unittest.TestCase):
    def test_next_end_reaches_the_final_state(self):
        doc = {"steps": [{"id": "a", "shell": "s", "signals": ["x"], "next": {"x": "end"}}]}
        m = build(doc)
        a_x = next(e for e in m.states["a"].edges if e.events == (frozenset({"a.x"}),))
        self.assertEqual(a_x.target, END)


class FailedRouting(unittest.TestCase):
    def test_on_error_stop_ignores_a_next_entry_for_failed(self):
        doc = {"steps": [{"id": "a", "shell": "s", "next": {"failed": "b"}}, {"id": "b", "shell": "s2"}]}
        m = build(doc)
        a_failed = next(e for e in m.states["a"].edges if e.events == (frozenset({"a.failed"}),))
        self.assertEqual(a_failed.target, FAILED)

    def test_unrouted_failed_on_a_branching_step_goes_to_failed(self):
        doc = {"steps": [{"id": "a", "shell": "s", "signals": ["ok"], "next": {"ok": "end", "done": "end"}},
                          {"id": "b", "shell": "s2"}]}
        m = build(doc)
        a_failed = next(e for e in m.states["a"].edges if e.events == (frozenset({"a.failed"}),))
        self.assertEqual(a_failed.target, FAILED)

    def test_on_error_continue_follows_its_next_entry(self):
        doc = {"steps": [{"id": "a", "shell": "s", "on_error": "continue", "next": {"failed": "b"}},
                          {"id": "b", "shell": "s2"}]}
        m = build(doc)
        a_failed = next(e for e in m.states["a"].edges if e.events == (frozenset({"a.failed"}),))
        self.assertEqual(a_failed.target, "b")

    def test_on_error_continue_with_no_next_entry_falls_through(self):
        doc = {"steps": [{"id": "a", "shell": "s", "on_error": "continue"}]}
        m = build(doc)
        a_failed = next(e for e in m.states["a"].edges if e.events == (frozenset({"a.failed"}),))
        self.assertEqual(a_failed.target, END)


class LoopOpenedUp(unittest.TestCase):
    def _loop_doc(self, on_exhausted=None):
        st = {"id": "L", "loop": {}, "max": 2, "until": {"step": "x", "matches": "x"},
              "steps": [{"id": "x", "shell": "s"}]}
        if on_exhausted: st["on_exhausted"] = on_exhausted
        return {"steps": [st]}

    def test_rounds_are_states_with_plain_event_names(self):
        m = build(self._loop_doc())
        self.assertEqual(m.initial, "L")
        self.assertEqual(set(m.states), {"L", "L/x@1", "L@1/after", "L/x@2", "L@2/after"})
        l_state = m.states["L"]
        self.assertEqual(l_state.atoms, frozenset({"L"}))
        self.assertEqual(l_state.edges, (Edge(target="L/x@1", events=()),))
        round1 = m.states["L/x@1"]
        self.assertEqual(round1.atoms, frozenset({"x"}))
        r1_done = next(e for e in round1.edges if e.events == (frozenset({"x.done"}),))
        self.assertEqual(r1_done.target, "L@1/after")
        r1_failed = next(e for e in round1.edges if e.events == (frozenset({"x.failed"}),))
        self.assertEqual(r1_failed.target, FAILED)

    def test_round_end_may_leave_or_go_on_when_rounds_remain(self):
        m = build(self._loop_doc())
        after1 = m.states["L@1/after"]
        targets = {e.target for e in after1.edges}
        self.assertEqual(targets, {END, "L/x@2"})
        leave = next(e for e in after1.edges if e.target == END)
        self.assertEqual(leave.events, (frozenset({"L.done"}),))

    def test_exhausted_without_continue_goes_to_failed(self):
        m = build(self._loop_doc())
        after2 = m.states["L@2/after"]
        targets = {e.target for e in after2.edges}
        self.assertEqual(targets, {END, FAILED})

    def test_exhausted_with_continue_leaves_as_done(self):
        m = build(self._loop_doc(on_exhausted="continue"))
        after2 = m.states["L@2/after"]
        for e in after2.edges:
            self.assertEqual(e.target, END)


class TagsInAtoms(unittest.TestCase):
    def test_tags_become_hash_atoms(self):
        doc = {"steps": [{"id": "a", "shell": "s", "tags": ["outward", "approval"]}]}
        m = build(doc)
        self.assertEqual(m.states["a"].atoms, frozenset({"a", "#outward", "#approval"}))


class ChildOpenedUp(unittest.TestCase):
    CHILD = {"steps": [{"id": "inner1", "shell": "s"}, {"id": "inner2", "shell": "s2"}]}

    def test_states_and_events_get_the_steps_prefix(self):
        doc = {"steps": [{"id": "call", "workflow": "child"}]}
        m = build(doc, load=lambda name: self.CHILD if name == "child" else None)
        self.assertEqual(m.initial, "call")
        self.assertEqual(set(m.states), {"call", "call/inner1", "call/inner2"})
        call = m.states["call"]
        self.assertEqual(call.atoms, frozenset({"call"}))
        self.assertEqual(call.edges, (Edge(target="call/inner1", events=()),))
        inner1 = m.states["call/inner1"]
        self.assertEqual(inner1.atoms, frozenset({"call/inner1"}))
        i1_done = next(e for e in inner1.edges if e.events == (frozenset({"call/inner1.done"}),))
        self.assertEqual(i1_done.target, "call/inner2")
        i1_failed = next(e for e in inner1.edges if frozenset({"call/inner1.failed"}) in e.events)
        self.assertEqual(i1_failed.target, FAILED)
        self.assertEqual(i1_failed.events, (frozenset({"call/inner1.failed"}), frozenset({"call.failed"})))
        inner2 = m.states["call/inner2"]
        i2_done = next(e for e in inner2.edges if frozenset({"call/inner2.done"}) in e.events)
        self.assertEqual(i2_done.target, END)
        self.assertEqual(i2_done.events, (frozenset({"call/inner2.done"}), frozenset({"call.done"})))
        i2_failed = next(e for e in inner2.edges if frozenset({"call/inner2.failed"}) in e.events)
        self.assertEqual(i2_failed.target, FAILED)
        self.assertEqual(i2_failed.events, (frozenset({"call/inner2.failed"}), frozenset({"call.failed"})))


class ClosedChild(unittest.TestCase):
    def test_templated_name_stays_closed_and_is_never_loaded(self):
        doc = {"steps": [{"id": "call", "workflow": "{{vars.x}}"}]}
        calls = []
        m = build(doc, load=lambda name: calls.append(name))
        self.assertEqual(calls, [])
        call = m.states["call"]
        self.assertTrue(call.closed)
        self.assertEqual(call.atoms, frozenset({"call"}))
        done = next(e for e in call.edges if e.events == (frozenset({"call.done"}),))
        self.assertEqual(done.target, END)

    def test_no_load_function_stays_closed(self):
        doc = {"steps": [{"id": "call", "workflow": "child"}]}
        m = build(doc)
        self.assertTrue(m.states["call"].closed)

    def test_unknown_name_stays_closed(self):
        doc = {"steps": [{"id": "call", "workflow": "child"}]}
        m = build(doc, load=lambda name: None)
        self.assertTrue(m.states["call"].closed)


class SelfNamedWorkflow(unittest.TestCase):
    def test_a_workflow_that_opens_itself_terminates_and_closes(self):
        self_doc = {"steps": [{"id": "s1", "workflow": "self"}]}
        m = build(self_doc, load=lambda name: self_doc if name == "self" else None)
        self.assertEqual(set(m.states), {"s1", "s1/s1"})
        self.assertFalse(m.states["s1"].closed)
        self.assertTrue(m.states["s1/s1"].closed)


class EmptyWorkflow(unittest.TestCase):
    def test_no_steps_is_just_end(self):
        m = build({"steps": []})
        self.assertEqual(m.initial, END)
        self.assertEqual(m.states, {})

    def test_missing_steps_key_is_also_just_end(self):
        m = build({})
        self.assertEqual(m.initial, END)
        self.assertEqual(m.states, {})


class BuildsOnEveryBuiltinWorkflow(unittest.TestCase):
    def _load(self, name):
        path = os.path.join(WORKFLOWS_DIR, f"{name}.yaml")
        if not os.path.isfile(path): return None
        with open(path) as f: return yaml.safe_load(f)

    def test_every_shipped_workflow_builds(self):
        files = sorted(glob.glob(os.path.join(WORKFLOWS_DIR, "*.yaml")))
        self.assertTrue(files)
        for path in files:
            with open(path) as f: doc = yaml.safe_load(f)
            m = build(doc, load=self._load)
            self.assertIsInstance(m, Model, path)


if __name__ == "__main__":
    unittest.main()
