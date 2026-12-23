"""What the person step and the triggers show to the outside: the answer and trigger routes of `api()`, the `waiting` entry
of `attention`, the trigger loop of the dashboard, and the three MCP tools. Nothing here sleeps or starts a server."""
import asyncio, json, os, shutil, sys, tempfile, threading, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "mcp"))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "skills", "delegating-to-cheap-models"))
sys.path.insert(0, HERE)
import _env  # noqa: E402,F401  (temp state folder and fake agents.sh before engine is imported)
TMP = _env.TMP

report = engine = stats = None

ASK = """
name: ask
steps:
  - id: approve
    person: "Send this?"
    signals: [send, drop]
"""

TRIGGERED = "name: watch\nsteps:\n  - id: show\n    shell: 'echo hi'\ntriggers:\n  - every: day 08:00\n    dir: {dir}\n"


def setUpModule():
    global report, engine, stats
    import engine as e, report as r, stats as s
    engine, report, stats = e, r, s


class Base(unittest.TestCase):
    """A state folder of its own; `_spawn` starts nothing."""
    def setUp(self):
        engine.app_log()   # bind the logger to the shared state before STATE is patched
        self.tmp = tempfile.mkdtemp(dir=TMP); self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, "state"); os.makedirs(os.path.join(self.state, "workflows"))
        for name, val in (("STATE", self.state), ("RUNS", os.path.join(self.state, "runs")), ("USER_WORKFLOWS", os.path.join(self.state, "workflows")),
                          ("TRIGGERS_FILE", os.path.join(self.state, "triggers.json"))):
            p = mock.patch.object(engine, name, val); p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(engine, "_spawn", return_value=os.getpid()); p.start(); self.addCleanup(p.stop)
        os.makedirs(engine.RUNS)

    def api(self, method, path, body=None):
        return report.api(method, path, {}, json.dumps(body).encode() if body is not None else None)

    def waiting_run(self):
        for k in ("FAKE_PASS_ON", "FAKE_FAIL_STEP", "FAKE_SLEEP"): os.environ.pop(k, None)
        rid = engine.new_run(ASK, {}, self.tmp)
        r = engine.Run(rid); r.execute()
        self.assertEqual(r.state["status"], "waiting", r.state)
        return rid

    def save(self, name, text):
        with open(os.path.join(self.state, "workflows", name + ".yaml"), "w") as f: f.write(text)


class Answer(Base):
    def test_a_wrong_signal_is_400_and_names_the_signals(self):
        rid = self.waiting_run()
        status, obj = self.api("POST", "/wf/answer", {"id": rid, "signal": "maybe"})
        self.assertEqual(status, 400)
        self.assertFalse(obj["answered"])
        self.assertIn("send", obj["errors"][0]); self.assertIn("drop", obj["errors"][0])
        self.assertEqual(engine.run_state(rid)["status"], "waiting")

    def test_a_right_signal_is_200(self):
        rid = self.waiting_run()
        status, obj = self.api("POST", "/wf/answer", {"id": rid, "signal": "send", "note": "ok", "by": "ali"})
        self.assertEqual(status, 200, obj)
        self.assertEqual((obj["answered"], obj["step"], obj["signal"]), (True, "approve", "send"))

    def test_attention_lists_the_waiting_run_with_its_question_and_the_call(self):
        rid = self.waiting_run()
        entry = next(e for e in stats.attention() if e["run_id"] == rid)
        self.assertEqual(entry["why"], "waits for a person: Send this?")
        self.assertEqual(entry["do"], f"workflow_answer({rid}, <one of: send, drop>)")


class Triggers(Base):
    def test_a_saved_trigger_is_listed_off_and_set_turns_it_on(self):
        self.save("watch", TRIGGERED.format(dir=self.tmp))
        status, obj = self.api("GET", "/wf/triggers")
        self.assertEqual(status, 200)
        self.assertEqual([(t["workflow"], t["index"], t["on"]) for t in obj["triggers"]], [("watch", 1, False)])
        status, obj = self.api("POST", "/wf/trigger/set", {"workflow": "watch", "index": 1, "on": True})
        self.assertEqual((status, obj["on"]), (200, True), obj)
        self.assertTrue(self.api("GET", "/wf/triggers")[1]["triggers"][0]["on"])

    def test_a_wrong_index_is_400(self):
        self.save("watch", TRIGGERED.format(dir=self.tmp))
        status, obj = self.api("POST", "/wf/trigger/set", {"workflow": "watch", "index": 5, "on": True})
        self.assertEqual(status, 400)
        self.assertFalse(obj["ok"])


class Tick(unittest.TestCase):
    def setUp(self):
        engine.app_log()

    def test_a_stop_already_set_returns_without_firing(self):
        stop = threading.Event(); stop.set()
        with mock.patch.object(engine, "fire_due") as fire:
            report.tick_triggers(stop, every=0)
        fire.assert_not_called()

    def test_an_exception_does_not_end_the_loop(self):
        stop, calls = threading.Event(), []
        def fire():
            calls.append(1)
            if len(calls) == 1: raise RuntimeError("boom")
            stop.set()
            return []
        with mock.patch.object(engine, "fire_due", side_effect=fire):
            report.tick_triggers(stop, every=0)
        self.assertEqual(len(calls), 2)


class Image(Base):
    """GET /wf/image: a picture of a person step is served from the run's start folder or the run's own folder, nothing else."""
    PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 16

    def setUp(self):
        super().setUp()
        self.rid = "20261115-120000-aaaa"; self.start = os.path.join(self.tmp, "start"); os.makedirs(self.start)
        self.rdir = os.path.join(engine.RUNS, self.rid); os.makedirs(self.rdir)
        with open(os.path.join(self.rdir, "request.json"), "w") as f: json.dump({"dir": self.start}, f)
        with open(os.path.join(self.rdir, "state.json"), "w") as f: json.dump({"run_id": self.rid, "status": "waiting", "steps": []}, f)
        self.outside = os.path.join(self.tmp, "outside"); os.makedirs(self.outside)

    def put(self, folder, name, data=None):
        p = os.path.join(folder, name); os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f: f.write(self.PNG if data is None else data)
        return p

    def get(self, path, run=None):
        from urllib.parse import urlencode
        return report.image_response(urlencode({"run": self.rid if run is None else run, "path": path}))

    def test_a_picture_in_the_start_folder_is_served_by_relative_or_absolute_path(self):
        full = self.put(self.start, "Vehicles/X/pictures/1.PNG")
        for path in ("Vehicles/X/pictures/1.PNG", full):
            self.assertEqual(self.get(path), (200, "image/png", self.PNG))

    def test_a_picture_in_the_runs_own_folder_is_served(self):
        full = self.put(self.rdir, "out/a.jpg")
        self.assertEqual(self.get(full)[:2], (200, "image/jpeg"))

    def test_a_path_that_climbs_out_of_both_folders_is_404(self):
        self.put(self.outside, "secret.png")
        self.assertEqual(self.get("../outside/secret.png")[0], 404)
        self.assertEqual(self.get(os.path.join(self.outside, "secret.png"))[0], 404)

    def test_a_link_inside_the_folder_that_points_outside_is_404(self):
        target = self.put(self.outside, "secret.png")
        os.symlink(target, os.path.join(self.start, "link.png"))
        os.symlink(self.outside, os.path.join(self.start, "dir"))
        self.assertEqual(self.get("link.png")[0], 404)
        self.assertEqual(self.get("dir/secret.png")[0], 404)

    def test_a_file_that_is_not_a_picture_is_404(self):
        self.put(self.start, "notes.txt", b"hi")
        self.assertEqual(self.get("notes.txt")[0], 404)

    def test_an_unknown_or_malformed_run_id_is_404(self):
        self.put(self.start, "a.png")
        self.assertEqual(self.get("a.png", run="20261115-120000-bbbb")[0], 404)
        for bad in ("../x", "20261115-120000-AAAA", "abc", ""):
            self.assertEqual(self.get("a.png", run=bad)[0], 404, bad)


class Tools(unittest.TestCase):
    def test_the_three_tools_exist_with_their_parameters(self):
        import server
        tools = {t.name: t for t in asyncio.run(server.mcp.list_tools())}
        want = {"workflow_answer": ({"run_id", "signal", "note", "by"}, {"run_id", "signal"}),
                "trigger_list": (set(), set()),
                "trigger_set": ({"workflow", "index", "on"}, {"workflow", "index", "on"})}
        for name, (params, required) in want.items():
            self.assertIn(name, tools)
            schema = tools[name].inputSchema
            self.assertEqual(set(schema.get("properties", {})), params, name)
            self.assertEqual(set(schema.get("required", [])), required, name)


if __name__ == "__main__":
    unittest.main()
