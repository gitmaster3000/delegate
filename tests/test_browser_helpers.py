import importlib.util, os, sys, types, unittest
HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "mcp", "browser_helpers.py")


class Base(unittest.TestCase):
    """browser_helpers.py is loaded by browser-use as its agent_helpers.py; here a stand-in for browser-use's own
    helpers module records what would be sent to Chrome."""

    def setUp(self):
        self.sent, self.evaluated = [], []
        fake = types.ModuleType("browser_harness.helpers")
        fake.cdp = lambda method, **params: self.sent.append((method, params))
        fake.js = lambda expression, target_id=None: self.evaluated.append(expression) or "value"
        fake.new_tab = lambda url="about:blank": "T9"
        fake.switch_tab = lambda target, activate=False: self.sent.append(("switch_tab", {"target": target, "activate": activate})) or "S1"
        pkg = types.ModuleType("browser_harness"); pkg.helpers = fake
        saved = {k: sys.modules.get(k) for k in ("browser_harness", "browser_harness.helpers")}
        sys.modules.update({"browser_harness": pkg, "browser_harness.helpers": fake})
        self.addCleanup(lambda: [sys.modules.pop(k) if v is None else sys.modules.__setitem__(k, v) for k, v in saved.items()])
        spec = importlib.util.spec_from_file_location("delegate_browser_helpers", SRC)
        self.h = importlib.util.module_from_spec(spec); spec.loader.exec_module(self.h)
        self.h._sleep = lambda s: None
        self.fake = fake

    def mouse(self):
        return [(p["type"], p["x"], p["y"]) for m, p in self.sent if m == "Input.dispatchMouseEvent"]


class Guard(Base):
    def test_synthetic_input_is_refused_with_the_right_tool_named(self):
        for code, tool in (("document.querySelector('.seek').click()", "click_at_xy"),
                           ("el.dispatchEvent(new MouseEvent('click', {bubbles: true}))", "click_at_xy"),
                           ("document.forms[0].submit()", "press_key"),
                           ("document.querySelector('video').play()", "click_at_xy")):
            with self.assertRaises(RuntimeError, msg=code) as c:
                self.h.js(code)
            self.assertIn(tool, str(c.exception), code)
            self.assertIn("real input", str(c.exception))
        self.assertEqual(self.evaluated, [])   # nothing reached the page

    def test_reading_the_page_is_allowed(self):
        for code in ("document.title", "JSON.stringify(document.querySelector('.seek').getBoundingClientRect())",
                     "document.querySelectorAll('.clickable').length", "document.querySelector('a').getAttribute('onclick')",
                     "document.querySelector('video').paused", "[...document.querySelectorAll('button')].map(b => b.innerText)"):
            self.assertEqual(self.h.js(code), "value", code)
        self.assertEqual(len(self.evaluated), 6)

    def test_browser_uses_own_helpers_are_not_blocked(self):
        # fill_input fires input/change events through js() itself; only the agent's own calls are checked
        ns = {"__name__": "browser_harness.helpers", "js": self.h.js}
        exec("def fill():\n    return js(\"e.dispatchEvent(new Event('input'))\")", ns)
        self.assertEqual(ns["fill"](), "value")


class Pointer(Base):
    def test_click_moves_the_pointer_to_the_target_before_pressing(self):
        self.h.click_at_xy(200, 100)
        m = self.mouse()
        types_ = [t for t, _, _ in m]
        self.assertEqual(types_[-2:], ["mousePressed", "mouseReleased"])
        self.assertIn("mouseMoved", types_[:-2])
        self.assertTrue(all(t == "mouseMoved" for t in types_[:-2]))
        self.assertEqual(m[-3], ("mouseMoved", 200, 100))            # the last move is on the target
        self.assertEqual((m[-2][1:], m[-1][1:]), ((200, 100), (200, 100)))

    def test_next_click_glides_from_where_the_pointer_was(self):
        self.h.click_at_xy(0, 0); self.sent.clear()
        self.h.click_at_xy(80, 40)
        moves = [(x, y) for t, x, y in self.mouse() if t == "mouseMoved"]
        self.assertGreater(len(moves), 2)
        self.assertEqual(moves[-1], (80, 40))
        self.assertEqual(sorted(moves), moves)                         # a straight path, no jumps back

    def test_double_click_counts_one_then_two(self):
        self.h.click_at_xy(10, 10, clicks=2)
        counts = [p["clickCount"] for m, p in self.sent if p.get("type") == "mousePressed"]
        self.assertEqual(counts, [1, 2])

    def test_hover_only_moves(self):
        self.h.hover_at_xy(50, 60)
        self.assertEqual({t for t, _, _ in self.mouse()}, {"mouseMoved"})
        self.assertEqual(self.mouse()[-1], ("mouseMoved", 50, 60))

    def test_drag_presses_moves_with_the_button_held_and_releases(self):
        self.h.drag(10, 20, 110, 20)
        ev = [p for m, p in self.sent if m == "Input.dispatchMouseEvent"]
        down = next(i for i, p in enumerate(ev) if p["type"] == "mousePressed")
        self.assertEqual((ev[down]["x"], ev[down]["y"]), (10, 20))
        self.assertEqual(ev[-1]["type"], "mouseReleased"); self.assertEqual((ev[-1]["x"], ev[-1]["y"]), (110, 20))
        held = ev[down + 1:-1]
        self.assertGreater(len(held), 2)
        self.assertTrue(all(p["type"] == "mouseMoved" and p["buttons"] == 1 and p["button"] == "left" for p in held))
        self.assertEqual((held[-1]["x"], held[-1]["y"]), (110, 20))


class Tabs(Base):
    """browser-use opens the agent's page as a background tab (right for a person's own Chrome). In a Chrome the plugin
    started for the run the page must be the visible tab: Chrome draws no frames for a hidden one, pointer moves hang
    there, and the person watching would see an empty tab."""

    def test_in_the_runs_own_chrome_the_agents_tab_is_shown(self):
        from unittest import mock
        with mock.patch.dict(os.environ, {"BU_CDP_URL": "http://localhost:9334"}):
            self.assertEqual(self.h.new_tab("https://example.test"), "T9")
            self.h.switch_tab("T3")
        self.assertIn(("Target.activateTarget", {"targetId": "T9"}), self.sent)
        self.assertIn(("switch_tab", {"target": "T3", "activate": True}), self.sent)

    def test_in_the_users_own_chrome_the_visible_tab_is_left_alone(self):
        from unittest import mock
        env = {k: v for k, v in os.environ.items() if k != "BU_CDP_URL"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.h.new_tab("https://example.test")
            self.h.switch_tab("T3")
        self.assertFalse(any(m == "Target.activateTarget" for m, _ in self.sent))
        self.assertIn(("switch_tab", {"target": "T3", "activate": False}), self.sent)


class Monitor(Base):
    def setUp(self):
        super().setUp()
        self.clock = [0.0]
        self.h._now = lambda: self.clock[0]
        self.h._sleep = lambda s: self.clock.__setitem__(0, self.clock[0] + s)
        self.page = {"installed": False, "queue": []}   # what the page would answer
        def js(expression, target_id=None):
            self.evaluated.append(expression)
            if "__delegateMon.drain" in expression:
                if not self.page["installed"]: return None
                return __import__("json").dumps(self.page["queue"].pop(0) if self.page["queue"] else [])
            if "__delegateMonConfig" in expression: self.page["installed"] = True; return "started"
            return "https://example.test/"
        self.fake.js = js
        self.h._js = js

    def test_quiet_when_nothing_happens_and_it_waits_the_whole_time(self):
        r = self.h.wait_for_event(30)
        self.assertEqual((r["quiet"], r["events"]), (True, []))
        self.assertGreaterEqual(self.clock[0], 30)
        self.assertLess(len(self.evaluated), 45)             # about one cheap look a second, no model call

    def test_returns_early_with_the_events(self):
        ev = [{"time": "10:00:00", "kind": "console_error", "detail": "boom", "repeats": 0}]
        self.page["installed"] = True
        self.page["queue"] = [[], [], ev]
        r = self.h.wait_for_event(60)
        self.assertEqual((r["quiet"], r["events"]), (False, ev))
        self.assertLess(self.clock[0], 5)
        self.assertEqual(self.h.monitor_events(), ev)        # everything seen so far, for the report

    def test_monitor_is_installed_for_this_page_and_later_ones(self):
        self.h.wait_for_event(2)
        added = [p for m, p in self.sent if m == "Page.addScriptToEvaluateOnNewDocument"]
        self.assertEqual(len(added), 1)
        self.assertIn("__delegateMon", added[0]["source"])
        self.h.wait_for_event(2)
        self.assertEqual(len([m for m, _ in self.sent if m == "Page.addScriptToEvaluateOnNewDocument"]), 1)

    def test_media_checks_can_be_switched_off(self):
        self.h.wait_for_event(1, media=False)
        self.assertTrue(any('"media": false' in e for e in self.evaluated))

    def test_the_wait_is_capped(self):
        self.h.wait_for_event(100000)
        self.assertLessEqual(self.clock[0], self.h.MAX_WAIT_S + 2)


if __name__ == "__main__":
    unittest.main()
