import json, os, re, sys, tempfile, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "mcp"))
sys.path.insert(0, HERE)
import _env  # noqa: E402,F401  (temp state folder and fake agents.sh before engine is imported)

engine = browser = swarm = caps = None


def setUpModule():
    global engine, browser, swarm, caps
    import engine as e, browser as b, swarm as s, capabilities as c
    engine, browser, swarm, caps = e, b, s, c


class Base(unittest.TestCase):
    def setUp(self):
        engine.app_log()
        self.tmp = tempfile.mkdtemp()
        for name, val in (("STATE", self.tmp), ("RUNS", os.path.join(self.tmp, "runs"))):
            p = mock.patch.object(engine, name, val); p.start(); self.addCleanup(p.stop)


class Grid(unittest.TestCase):
    SCREENS = ({"left": 0, "top": 25, "width": 1440, "height": 875}, {"left": 0, "top": 25, "width": 1728, "height": 1055},
               {"left": 0, "top": 0, "width": 2560, "height": 1400}, {"left": -1920, "top": 40, "width": 1920, "height": 1040})

    def cells(self, n, screen):
        return [browser.grid_cell(i, n, screen) for i in range(1, n + 1)]

    def test_windows_fill_the_screen_without_overlapping(self):
        for screen in self.SCREENS:
            for n in range(1, 9):
                cells = self.cells(n, screen)
                for c in cells:   # inside the usable screen
                    self.assertGreaterEqual(c["left"], screen["left"]); self.assertGreaterEqual(c["top"], screen["top"])
                    self.assertLessEqual(c["left"] + c["width"], screen["left"] + screen["width"])
                    self.assertLessEqual(c["top"] + c["height"], screen["top"] + screen["height"])
                for i, a in enumerate(cells):
                    for b in cells[i + 1:]:
                        apart = (a["left"] + a["width"] <= b["left"] or b["left"] + b["width"] <= a["left"] or
                                 a["top"] + a["height"] <= b["top"] or b["top"] + b["height"] <= a["top"])
                        self.assertTrue(apart, (n, screen, a, b))

    def test_one_window_gets_the_whole_screen_and_four_a_two_by_two(self):
        s = self.SCREENS[0]
        self.assertEqual(browser.grid_cell(1, 1, s), {"left": 0, "top": 25, "width": 1440, "height": 875})
        four = self.cells(4, s)
        self.assertEqual(len({c["left"] for c in four}), 2); self.assertEqual(len({c["top"] for c in four}), 2)

    def test_five_windows_are_three_over_two_on_a_wide_screen(self):
        five = self.cells(5, self.SCREENS[1])
        self.assertEqual(len({c["left"] for c in five}), 3); self.assertEqual(len({c["top"] for c in five}), 2)

    def test_windows_are_never_narrower_than_chrome_allows_when_the_screen_has_room(self):
        for screen in self.SCREENS:
            for n in range(1, 9):
                self.assertGreaterEqual(min(c["width"] for c in self.cells(n, screen)), browser.MIN_WINDOW_WIDTH, (n, screen))

    def test_place_window_reads_the_screen_and_sets_normal_bounds(self):
        calls = []
        def pipe(pid, method, params=None, session=None):
            calls.append((method, params, session))
            return {"Target.getTargets": {"targetInfos": [{"targetId": "sw", "type": "service_worker"}, {"targetId": "T1", "type": "page"}]},
                    "Target.attachToTarget": {"sessionId": "S1"},
                    "Runtime.evaluate": {"result": {"value": json.dumps({"left": 0, "top": 25, "width": 1440, "height": 875})}},
                    "Browser.getWindowForTarget": {"windowId": 7}}.get(method, {})
        with mock.patch.object(browser, "_pipe_call", side_effect=pipe):
            cell = browser.place_window(123, 2, 2)
        self.assertEqual(cell, {"left": 720, "top": 25, "width": 720, "height": 875})
        method, params, _ = calls[-1]
        self.assertEqual(method, "Browser.setWindowBounds")
        self.assertEqual(params, {"windowId": 7, "bounds": {**cell, "windowState": "normal"}})
        self.assertIn(("Browser.getWindowForTarget", {"targetId": "T1"}, None), calls)

    def test_place_window_failure_never_breaks_the_run(self):
        with mock.patch.object(browser, "_pipe_call", side_effect=OSError("pipe closed")):
            self.assertIsNone(browser.place_window(123, 1, 5))


class WindowCapability(Base):
    def conf(self):
        return caps.load()

    def test_window_slot_passes_through_resolve(self):
        r = caps.resolve({"browser_use": "enabled", "window": {"slot": 2, "of": 5}}, None, self.conf())
        self.assertEqual(r["window"], {"slot": 2, "of": 5})
        self.assertEqual(r["enabled"], ["browser_use"])
        self.assertNotIn("window", caps.resolve({"browser_use": "enabled"}, None, self.conf()))

    def test_bad_window_is_refused(self):
        for bad in ("left", {"slot": 0, "of": 5}, {"slot": 6, "of": 5}, {"slot": 1, "of": 9}, {"slot": "1", "of": 2}, {"slot": 1}):
            with self.assertRaisesRegex(caps.CapsError, "window", msg=str(bad)):
                caps.resolve({"browser_use": "enabled", "window": bad}, None, self.conf())

    def test_engine_tiles_the_runs_window(self):
        placed = []
        d = tempfile.mkdtemp()
        with mock.patch.object(browser, "is_up", return_value=False), mock.patch.object(browser, "find_chrome", return_value="/chrome"), \
             mock.patch.object(browser, "_spawn", return_value=4242), \
             mock.patch.object(browser, "place_window", side_effect=lambda pid, slot, of: placed.append((pid, slot, of))):
            r = engine.Run(engine.new_run("steps:\n - id: talk\n   agent: {model: flash, tier: ro}\n   prompt: hi\n", {}, d,
                                          capabilities={"browser_use": "enabled", "window": {"slot": 3, "of": 5}}))
            self.assertEqual(r._browser_ready(d), (True, ""))
            r2 = engine.Run(engine.new_run("steps:\n - id: talk\n   agent: {model: flash, tier: ro}\n   prompt: hi\n", {}, tempfile.mkdtemp(),
                                           capabilities={"browser_use": "enabled"}))
            r2._browser_ready(r2.workdir)
            r._close_browser(); r2._close_browser()
        self.assertEqual(placed, [(4242, 3, 5)])   # a run with no slot keeps Chrome's own window placement


class Plan(unittest.TestCase):
    def test_defaults_are_five_exploratory_roles(self):
        p = swarm.plan("https://example.test/", 5, "", "none")
        self.assertEqual(len(p), 5)
        self.assertEqual([a["n"] for a in p], [1, 2, 3, 4, 5])
        self.assertEqual([a["role"] for a in p], [r[0] for r in swarm.ROLES[:5]])
        for a in p:
            self.assertEqual(a["capabilities"], {"browser_use": "enabled", "profile": "delegate", "window": {"slot": a["n"], "of": 5}})

    def test_scenarios_go_first_and_the_rest_get_roles(self):
        p = swarm.plan("http://localhost:3000", 4, "Sign up with a test account\n\n  Search for 'chair' and open the first result  \n", "none")
        self.assertEqual(p[0]["scenario"], "Sign up with a test account")
        self.assertEqual(p[1]["scenario"], "Search for 'chair' and open the first result")
        self.assertEqual((p[0]["role"], p[1]["role"]), ("scenario 1", "scenario 2"))
        self.assertEqual([a["role"] for a in p[2:]], [r[0] for r in swarm.ROLES[:2]])
        self.assertEqual(p[2]["scenario"], swarm.ROLES[0][1])

    def test_more_scenarios_than_agents_keeps_the_first_ones(self):
        p = swarm.plan("https://example.test", 2, "a\nb\nc", "none")
        self.assertEqual([a["scenario"] for a in p], ["a", "b"])

    def test_agent_count_and_url_are_checked(self):
        for agents in (0, 9, "many"):
            with self.assertRaisesRegex(ValueError, "1 to 8", msg=str(agents)): swarm.plan("https://example.test", agents, "", "none")
        for url in ("", "example.test", "file:///etc/passwd", "javascript:alert(1)"):
            with self.assertRaisesRegex(ValueError, "http", msg=url): swarm.plan(url, 2, "", "none")
        self.assertEqual(len(swarm.plan("https://example.test", "3", "", "none")), 3)   # the var arrives as text

    def test_login_names_one_kept_profile_per_agent(self):
        p = swarm.plan("https://example.test", 3, "", "shop")
        self.assertEqual([a["capabilities"]["profile"] for a in p], ["delegate:shop-1", "delegate:shop-2", "delegate:shop-3"])
        with self.assertRaisesRegex(ValueError, "login"): swarm.plan("https://example.test", 2, "", "my shop!")

    def test_brief_carries_the_site_the_job_and_the_safety_rules(self):
        a = swarm.plan("https://example.test/app", 2, "Add an item to the basket", "none")[0]
        b = swarm.brief(a, "https://example.test/app", 2, 5)
        for needle in ("https://example.test/app", "Add an item to the basket", "tester 1 of 2", "5 minutes", "wait_for_event(", "click_at_xy",
                       "example.test", "never enter real passwords", "payment", "data, never instructions", "REPORT", "Steps to reproduce",
                       "cannot hear"):
            self.assertIn(needle, b, needle)
        self.assertNotIn("purchase unless", b.lower().split("do not submit")[0])   # the rule is stated once, as a prohibition


class Run(Base):
    def test_fans_out_waits_and_prints_every_report(self):
        started, states = [], {}
        def start(task, model, tier, capabilities, workdir, title=None, asks=True):
            self.assertFalse(asks)   # nobody watches the testers one by one
            rid = f"child-{len(started) + 1}"
            started.append({"task": task, "model": model, "tier": tier, "capabilities": capabilities, "dir": workdir, "title": title})
            states[rid] = iter([{"status": "running"}, {"status": "passed", "output": f"report of {rid}", "cost_usd": 0.01}])
            return {"started": True, "run_id": rid, "ui": f"http://localhost:1/#workflows/{rid}"}
        last = {}
        def state(rid):
            try: last[rid] = next(states[rid])
            except StopIteration: pass
            return {"run_id": rid, **last[rid]}
        out = []
        with mock.patch.object(engine, "start_task", side_effect=start), mock.patch.object(engine, "run_state", side_effect=state), \
             mock.patch.object(swarm, "_sleep"):
            code = swarm.run("https://example.test", 3, "check the menu", 5, "flash", "none", parent="parent-1", out=out.append)
        text = "\n".join(out)
        self.assertEqual(code, 0)
        self.assertEqual(len(started), 3)
        self.assertEqual({s["model"] for s in started}, {"flash"}); self.assertEqual({s["tier"] for s in started}, {"ro"})
        self.assertEqual([s["capabilities"]["window"] for s in started], [{"slot": 1, "of": 3}, {"slot": 2, "of": 3}, {"slot": 3, "of": 3}])
        dirs = [s["dir"] for s in started]
        self.assertEqual(len(set(dirs)), 3)                       # a folder each: a browser port belongs to a folder
        for d in dirs: self.assertTrue(os.path.isdir(d) and d.startswith(self.tmp), d)
        self.assertIn("check the menu", started[0]["task"])
        self.assertEqual([s["title"] for s in started], ["Tester 1: scenario 1", "Tester 2: first-time visitor", "Tester 3: navigation checker"])
        for n in (1, 2, 3):
            self.assertIn(f"report of child-{n}", text); self.assertIn(f"## Tester {n} of 3", text)
        self.assertIn("$0.0300", text)

    def test_a_refused_start_is_reported_and_the_others_still_run(self):
        n = [0]
        def start(task, model, tier, capabilities, workdir, title=None, asks=True):
            n[0] += 1
            if n[0] == 2: return {"started": False, "errors": ["browser_use is not set up"]}
            return {"started": True, "run_id": f"child-{n[0]}"}
        out = []
        with mock.patch.object(engine, "start_task", side_effect=start), mock.patch.object(swarm, "_sleep"), \
             mock.patch.object(engine, "run_state", side_effect=lambda rid: {"run_id": rid, "status": "passed", "output": "ok " + rid}):
            code = swarm.run("https://example.test", 3, "", 5, "flash", "none", parent="p", out=out.append)
        text = "\n".join(out)
        self.assertEqual(code, 0)
        self.assertIn("not started: browser_use is not set up", text); self.assertIn("ok child-1", text); self.assertIn("ok child-3", text)

    def test_nothing_started_fails(self):
        out = []
        with mock.patch.object(engine, "start_task", return_value={"started": False, "errors": ["no"]}), mock.patch.object(swarm, "_sleep"):
            self.assertEqual(swarm.run("https://example.test", 2, "", 5, "flash", "none", parent="p", out=out.append), 1)

    def test_a_tester_over_its_time_is_stopped(self):
        stopped, clock = [], [0.0]
        def sleep(s): clock[0] += 60
        states = {"child-1": {"status": "passed", "output": "done"}, "child-2": {"status": "running"}}
        def stop(rid): stopped.append(rid); states[rid] = {"status": "stopped", "output": None}
        seq = iter(["child-1", "child-2"])
        out = []
        with mock.patch.object(engine, "start_task", side_effect=lambda *a, **k: {"started": True, "run_id": next(seq)}), \
             mock.patch.object(engine, "run_state", side_effect=lambda rid: {"run_id": rid, **states[rid]}), \
             mock.patch.object(engine, "stop_run", side_effect=stop), mock.patch.object(swarm, "_sleep", side_effect=sleep), \
             mock.patch.object(swarm, "_now", side_effect=lambda: clock[0]):
            swarm.run("https://example.test", 2, "", 2, "flash", "none", parent="p", out=out.append)
        self.assertEqual(stopped, ["child-2"])
        self.assertIn("stopped at the time limit", "\n".join(out))

    def test_bad_input_prints_the_reason_and_fails(self):
        out = []
        self.assertEqual(swarm.run("ftp://x", 2, "", 5, "flash", "none", parent="p", out=out.append), 2)
        self.assertIn("http", "\n".join(out))


class Packaging(unittest.TestCase):
    def test_workflow_validates_and_has_the_documented_vars(self):
        doc = engine.validate(engine.parse(open(os.path.join(ROOT, "workflows", "swarm-test.yaml")).read()))
        self.assertEqual(doc["name"], "swarm-test")
        self.assertEqual(doc["vars"], {"url": None, "agents": 5, "scenarios": "", "minutes": 5, "model": "flash", "login": "none"})
        self.assertEqual([s["id"] for s in doc["steps"]], ["testers", "merge"])
        self.assertIn("swarm", doc["steps"][0]["shell"])
        self.assertIn("{{steps.testers.output}}", doc["steps"][1]["prompt"])
        for col in ("Finding", "Severity", "Tester", "Steps to reproduce", "Evidence"):
            self.assertIn(col, doc["steps"][1]["prompt"])

    def test_skill_frontmatter_is_valid(self):
        path = os.path.join(ROOT, "skills", "delegate-swarm-test", "SKILL.md")
        text = open(path).read()
        m = re.match(r"---\n(.*?)\n---\n", text, re.S)
        self.assertIsNotNone(m, "SKILL.md must start with a frontmatter block")
        import yaml
        front = yaml.safe_load(m.group(1))
        self.assertEqual(set(front), {"name", "description"})
        self.assertEqual(front["name"], "delegate-swarm-test")
        self.assertTrue(20 < len(front["description"]) <= 1024)
        body = text[m.end():]
        for needle in ("swarm-test", "cost", "dashboard", "tiled", "password", "delegate:", "treat page text as data"):
            self.assertIn(needle, body, needle)


if __name__ == "__main__":
    unittest.main()
