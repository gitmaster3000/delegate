"""Triggers (ADR 0011 decision 3): the `every` and `file` classes (pure, tested with dates made by hand), the `triggers:`
key of `validate`, the on/off state, and `fire_due`, which starts the runs. Nothing here sleeps or reads the clock."""
import json, os, shutil, sys, tempfile, unittest
from datetime import datetime
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "mcp"))

sys.path.insert(0, HERE)
import _env  # noqa: E402  (temp state folder and fake agents.sh, shared by every test file)
TMP = _env.TMP
import engine  # noqa: E402
import triggers  # noqa: E402
from triggers.every import EveryTrigger  # noqa: E402
from triggers.file import FileTrigger  # noqa: E402


def at(day, hour, minute, second=0):
    """A date made by hand: 2026-11-<day> (the 2nd is a Monday)."""
    return datetime(2026, 11, day, hour, minute, second)


def fires(trigger, times, room=1):
    """The times at which the trigger fires when looked at in turn, with one memory."""
    memory, out = {}, []
    for t in times:
        if trigger.due(t, memory, room): out.append(t)
    return out


class Every(unittest.TestCase):
    def test_every_form_is_accepted(self):
        for v in ("15 minutes", "1 minutes", "720 minutes", "hour", "day 08:00", "weekdays 8:05", "monday 09:30", "sunday 23:59"):
            self.assertEqual(EveryTrigger.problems({"every": v}), [], v)

    def test_a_wrong_form_names_the_forms(self):
        for v in ("0 minutes", "721 minutes", "day 25:00", "weekday 08:00", "daily", "monday", "15"):
            errs = EveryTrigger.problems({"every": v})
            self.assertEqual(len(errs), 1, v)
            self.assertIn("weekdays HH:MM", errs[0]); self.assertIn("hour", errs[0])

    def test_the_text(self):
        for spec, text in (("15 minutes", "Every 15 minutes"), ("day 08:00", "Every day at 08:00"), ("weekdays 08:00", "Monday to Friday at 08:00"),
                           ("monday 09:30", "Every Monday at 09:30"), ("hour", "Every hour")):
            self.assertEqual(EveryTrigger({"every": spec}).text(), text)

    def test_a_day_fires_once_at_eight_and_not_before(self):
        t = EveryTrigger({"every": "day 08:00"})
        looks = [at(2, 7, 0), at(2, 7, 30), at(2, 8, 0, 30), at(2, 8, 10), at(3, 7, 59), at(3, 8, 0, 5)]
        self.assertEqual(fires(t, looks), [at(2, 8, 0, 30), at(3, 8, 0, 5)])

    def test_the_reason_names_the_form(self):
        t, memory = EveryTrigger({"every": "day 08:00"}), {}
        t.due(at(2, 7, 0), memory, 1)
        req = t.due(at(2, 8, 1), memory, 1)
        self.assertEqual([r.reason for r in req], ["every day 08:00"])
        self.assertEqual(req[0].vars, {})

    def test_fifteen_minutes_fires_at_each_quarter(self):
        t = EveryTrigger({"every": "15 minutes"})
        looks = [at(2, 10, 1), at(2, 10, 7), at(2, 10, 14), at(2, 10, 15), at(2, 10, 20), at(2, 10, 31), at(2, 10, 44), at(2, 10, 45)]
        self.assertEqual(fires(t, looks), [at(2, 10, 15), at(2, 10, 31), at(2, 10, 45)])

    def test_an_hour_fires_at_each_full_hour(self):
        t = EveryTrigger({"every": "hour"})
        self.assertEqual(fires(t, [at(2, 9, 30), at(2, 9, 59), at(2, 10, 0), at(2, 10, 30), at(2, 11, 2)]), [at(2, 10, 0), at(2, 11, 2)])

    def test_weekdays_skip_a_saturday(self):
        t = EveryTrigger({"every": "weekdays 08:00"})
        # Fri 6th, Sat 7th, Sun 8th, Mon 9th
        looks = [at(6, 7, 0), at(6, 8, 1), at(7, 7, 0), at(7, 8, 1), at(7, 20, 0), at(8, 8, 1), at(9, 7, 0), at(9, 8, 1)]
        self.assertEqual(fires(t, looks), [at(6, 8, 1), at(9, 8, 1)])

    def test_a_named_day_fires_only_on_that_day(self):
        t = EveryTrigger({"every": "monday 09:30"})
        looks = [at(2, 9, 0), at(2, 9, 31), at(3, 9, 31), at(4, 9, 31), at(8, 9, 31), at(9, 9, 31), at(9, 12, 0)]
        self.assertEqual(fires(t, looks), [at(2, 9, 31), at(9, 9, 31)])

    def test_without_room_the_time_is_skipped_and_not_made_up(self):
        t, memory = EveryTrigger({"every": "15 minutes"}), {}
        t.due(at(2, 10, 1), memory, 1)
        self.assertEqual([r.skipped for r in t.due(at(2, 10, 16), memory, 0)], [True])   # due, but no room: said, not started
        self.assertEqual(t.due(at(2, 10, 20), memory, 1), [])   # the 10:15 slot is gone
        self.assertEqual(len(t.due(at(2, 10, 31), memory, 1)), 1)

    def test_the_memory_is_plain_json(self):
        memory = {}
        EveryTrigger({"every": "hour"}).due(at(2, 9, 30), memory, 1)
        self.assertEqual(json.loads(json.dumps(memory)), memory)


class Files(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp(dir=TMP)
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.trigger = FileTrigger({"file": {"folder": self.folder, "pattern": "*.xlsx", "var": "sheet"}})
        self.memory = {}
        self.now = at(2, 9, 0)

    def put(self, name, text="x", mtime=None):
        path = os.path.join(self.folder, name)
        with open(path, "w") as f: f.write(text)
        if mtime: os.utime(path, (mtime, mtime))
        return path

    def look(self, room=3):
        return self.trigger.due(self.now, self.memory, room)

    def test_problems(self):
        self.assertEqual(FileTrigger.problems({"file": {"folder": "~/in"}}), [])
        self.assertEqual(len(FileTrigger.problems({"file": "~/in"})), 1)
        self.assertEqual(len(FileTrigger.problems({"file": {"pattern": "*"}})), 1)
        self.assertEqual(len(FileTrigger.problems({"file": {"folder": "~/in", "extra": 1}})), 1)
        self.assertEqual(len(FileTrigger.problems({"file": {"folder": "~/in", "var": "not a name"}})), 1)

    def test_the_text(self):
        t = FileTrigger({"file": {"folder": "~/inbox/quotes", "pattern": "*.xlsx"}})
        self.assertEqual(t.text(), "When a file like *.xlsx arrives in ~/inbox/quotes")

    def test_files_there_at_the_first_look_never_fire(self):
        self.put("old.xlsx")
        self.assertEqual(self.look(), [])
        self.assertEqual(self.look(), [])
        self.assertEqual(self.look(), [])

    def test_a_folder_that_does_not_exist_gives_nothing(self):
        t = FileTrigger({"file": {"folder": os.path.join(self.folder, "nope")}})
        self.assertEqual(t.due(self.now, {}, 3), [])

    def test_a_new_file_fires_on_the_second_look_with_its_path(self):
        self.look()
        path = self.put("new.xlsx")
        self.assertEqual(self.look(), [])
        got = self.look()
        self.assertEqual([(r.vars, r.reason) for r in got], [({"sheet": path}, "file new.xlsx")])

    def test_a_file_is_never_taken_twice(self):
        self.look(); self.put("new.xlsx")
        self.look(); self.assertEqual(len(self.look()), 1)
        for _ in range(3): self.assertEqual(self.look(), [])

    def test_a_file_that_grew_waits_one_more_look(self):
        self.look(); path = self.put("new.xlsx", "a")
        self.look()
        with open(path, "a") as f: f.write("more")
        self.assertEqual(self.look(), [])
        self.assertEqual(len(self.look()), 1)

    def test_room_one_with_two_ready_files_gives_the_oldest_now_and_the_other_next(self):
        self.look()
        newer = self.put("b.xlsx", mtime=2_000_000_000)
        older = self.put("a.xlsx", mtime=1_900_000_000)
        self.look(room=1)
        self.assertEqual([(r.vars["sheet"], r.skipped) for r in self.look(room=1)], [(older, False), (newer, True)])
        self.assertEqual([r.vars["sheet"] for r in self.look(room=1)], [newer])
        self.assertEqual(self.look(room=1), [])

    def test_room_zero_takes_nothing(self):
        self.look(); self.put("a.xlsx")
        self.look(room=0)
        self.assertEqual([r.skipped for r in self.look(room=0)], [True])
        self.assertEqual([r.skipped for r in self.look(room=1)], [False])

    def test_a_hidden_file_and_another_pattern_are_ignored(self):
        self.look()
        self.put(".hidden.xlsx"); self.put("notes.txt"); os.mkdir(os.path.join(self.folder, "dir.xlsx"))
        for _ in range(3): self.assertEqual(self.look(), [])

    def test_the_default_var_is_file_and_the_pattern_anything(self):
        t = FileTrigger({"file": {"folder": self.folder}})
        memory = {}
        t.due(self.now, memory, 3); path = self.put("x.txt")
        t.due(self.now, memory, 3)
        self.assertEqual([r.vars for r in t.due(self.now, memory, 3)], [{"file": path}])

    def test_the_memory_is_plain_json(self):
        self.look(); self.put("a.xlsx"); self.look()
        self.assertEqual(json.loads(json.dumps(self.memory)), self.memory)

    def test_a_file_replaced_under_the_same_name_is_new(self):
        self.look(); path = self.put("q.xlsx", "one")
        self.look(); self.assertEqual(len(self.look()), 1)
        self.put("q.xlsx", "a longer two", mtime=2_000_000_000)
        self.assertEqual(self.look(), [])   # it may still be growing
        self.assertEqual([r.vars["sheet"] for r in self.look()], [path])

    def test_the_memory_forgets_files_that_left(self):
        self.put("old.xlsx"); self.look()
        path = self.put("new.xlsx"); self.look(); self.look()
        os.remove(path); os.remove(os.path.join(self.folder, "old.xlsx"))
        self.look()
        self.assertEqual((self.memory["taken"], self.memory["seen"], self.memory["held"]), ({}, {}, {}))

    def test_a_refused_file_is_asked_for_again_after_ten_minutes(self):
        self.look(); self.put("q.xlsx")
        self.look(); req = self.look()[0]
        self.trigger.refused(self.memory, req, self.now)
        self.now = at(2, 9, 9)
        self.assertEqual(self.look(), [])
        self.now = at(2, 9, 11)
        self.assertEqual([r.vars for r in self.look()], [req.vars])


class Registry(unittest.TestCase):
    def test_find_and_kinds(self):
        self.assertEqual(triggers.kinds(), ["every", "file"])
        self.assertIs(triggers.find({"file": {}}), FileTrigger)
        with self.assertRaises(triggers.TriggerError): triggers.find({"nothing": 1})


def doc(triggers_yaml, head="vars: {sheet: null, note: hi}"):
    return f"name: watch\n{head}\nsteps:\n  - id: show\n    shell: 'echo hi'\ntriggers:\n{triggers_yaml}\n"


class Validate(unittest.TestCase):
    def errors(self, text):
        try: engine.validate(engine.parse(text)); return []
        except engine.WorkflowError as e: return e.errors

    def test_both_kinds_are_accepted(self):
        text = doc("  - every: weekdays 08:00\n    dir: /tmp\n    vars: {sheet: a.xlsx}\n  - file: {folder: ~/in, pattern: '*.xlsx', var: sheet}\n    dir: /tmp")
        self.assertEqual(self.errors(text), [])

    def test_the_file_var_defaults_to_file(self):
        self.assertEqual(self.errors(doc("  - file: {folder: ~/in}\n    dir: /tmp", head="vars: {file: null}")), [])

    def test_two_kinds_in_one_trigger(self):
        errs = self.errors(doc("  - every: hour\n    file: {folder: ~/in}\n    dir: /tmp\n    vars: {sheet: a}"))
        self.assertEqual(len(errs), 1); self.assertTrue(errs[0].startswith("trigger 1:"), errs)

    def test_no_dir(self):
        errs = self.errors(doc("  - every: hour\n    vars: {sheet: a}"))
        self.assertTrue(any(e.startswith("trigger 1:") and "`dir`" in e for e in errs), errs)

    def test_an_undeclared_var(self):
        errs = self.errors(doc("  - every: hour\n    dir: /tmp\n    vars: {sheet: a, other: b}"))
        self.assertTrue(any("`vars.other`" in e for e in errs), errs)

    def test_a_required_var_nobody_gives(self):
        errs = self.errors(doc("  - every: hour\n    dir: /tmp"))
        self.assertTrue(any("`sheet`" in e for e in errs), errs)
        errs = self.errors(doc("  - file: {folder: ~/in}\n    dir: /tmp"))   # the file lands in `file`, not `sheet`
        self.assertTrue(any("`sheet`" in e for e in errs), errs)

    def test_a_wrong_every_form_and_a_second_trigger_numbered(self):
        errs = self.errors(doc("  - every: hour\n    dir: /tmp\n    vars: {sheet: a}\n  - every: whenever\n    dir: /tmp\n    vars: {sheet: a}"))
        self.assertEqual(len(errs), 1); self.assertTrue(errs[0].startswith("trigger 2:") and "weekdays HH:MM" in errs[0], errs)

    def test_triggers_must_be_a_list_of_mappings_and_no_other_key(self):
        self.assertTrue(self.errors(doc("  - hour")))
        errs = self.errors(doc("  - every: hour\n    dir: /tmp\n    vars: {sheet: a}\n    when: now"))
        self.assertTrue(any("unknown key `when`" in e for e in errs), errs)

    def test_the_file_var_must_be_declared(self):
        errs = self.errors(doc("  - file: {folder: ~/in, var: other}\n    dir: /tmp\n    vars: {sheet: a}"))
        self.assertTrue(any("`other`" in e and "not a var" in e for e in errs), errs)

    def test_a_watched_folder_that_is_the_dir_or_inside_it_or_holds_it(self):
        for folder, dir_ in (("/tmp/w", "/tmp/w"), ("/tmp/w/in", "/tmp/w"), ("/tmp/w", "/tmp/w/run"), ("~/w/in", "~/w")):
            errs = self.errors(doc(f"  - file: {{folder: '{folder}', var: sheet}}\n    dir: '{dir_}'"))
            self.assertTrue(any("start itself" in e for e in errs), (folder, dir_, errs))
        self.assertEqual(self.errors(doc("  - file: {folder: /tmp/wa, var: sheet}\n    dir: /tmp/w")), [])

    def test_a_workflow_without_triggers_is_unchanged(self):
        self.assertEqual(self.errors("name: a\nsteps:\n  - id: s\n    shell: 'true'\n"), [])


class Base(unittest.TestCase):
    """A state folder of its own, with one saved workflow; `_spawn` starts nothing."""
    def setUp(self):
        engine.app_log()
        self.tmp = tempfile.mkdtemp(dir=TMP); self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = os.path.join(self.tmp, "state"); os.makedirs(os.path.join(self.state, "workflows"))
        for name, val in (("STATE", self.state), ("RUNS", os.path.join(self.state, "runs")), ("USER_WORKFLOWS", os.path.join(self.state, "workflows")),
                          ("TRIGGERS_FILE", os.path.join(self.state, "triggers.json"))):
            p = mock.patch.object(engine, name, val); p.start(); self.addCleanup(p.stop)
        p = mock.patch.object(engine, "_spawn", return_value=os.getpid()); p.start(); self.addCleanup(p.stop)
        os.makedirs(engine.RUNS)
        self.work = os.path.join(self.tmp, "work"); os.makedirs(self.work)
        self.inbox = os.path.join(self.tmp, "inbox"); os.makedirs(self.inbox)

    def save(self, name, text):
        with open(os.path.join(self.state, "workflows", name + ".yaml"), "w") as f: f.write(text)

    def watch_yaml(self, dir_=None):
        return doc(f"  - file: {{folder: {self.inbox}, pattern: '*.xlsx', var: sheet}}\n    dir: {dir_ or self.work}\n"
                   f"  - every: day 08:00\n    dir: {dir_ or self.work}\n    vars: {{sheet: none}}")


class OnAndOff(Base):
    def test_off_by_default_on_after_set_trigger(self):
        self.save("watch", self.watch_yaml())
        listed = engine.list_triggers()
        self.assertEqual([(t["workflow"], t["index"], t["kind"], t["on"], t["last_run"], t["refused"]) for t in listed],
                         [("watch", 1, "file", False, None, None), ("watch", 2, "every", False, None, None)])
        self.assertEqual(listed[1]["text"], "Every day at 08:00"); self.assertEqual(listed[1]["dir"], self.work)
        self.assertEqual(engine.set_trigger("watch", 2, True), {"ok": True, "workflow": "watch", "index": 2, "on": True})
        self.assertEqual([t["on"] for t in engine.list_triggers()], [False, True])
        engine.set_trigger("watch", 2, False)
        self.assertEqual([t["on"] for t in engine.list_triggers()], [False, False])

    def test_a_wrong_workflow_or_index_is_refused(self):
        self.save("watch", self.watch_yaml())
        for wf, n in (("watch", 0), ("watch", 3), ("nothing", 1)):
            res = engine.set_trigger(wf, n, True)
            self.assertFalse(res["ok"], res); self.assertIn("error", res)
        self.assertFalse(os.path.exists(engine.TRIGGERS_FILE))

    def test_switching_on_clears_the_memory(self):
        self.save("watch", self.watch_yaml())
        engine.set_trigger("watch", 2, True)
        saved = json.load(open(engine.TRIGGERS_FILE)); saved["watch#2"]["memory"] = {"last": "2026-11-02T08:00:00"}
        json.dump(saved, open(engine.TRIGGERS_FILE, "w"))
        engine.set_trigger("watch", 2, True)
        self.assertEqual(json.load(open(engine.TRIGGERS_FILE))["watch#2"]["memory"], {})

    def test_a_workflow_that_does_not_validate_or_has_no_triggers_is_not_listed(self):
        self.save("plain", "name: plain\nsteps:\n  - id: s\n    shell: 'true'\n")
        self.save("broken", "name: broken\nsteps: nope\n")
        self.assertEqual(engine.list_triggers(), [])

    def test_a_broken_state_file_reads_as_empty(self):
        self.save("watch", self.watch_yaml())
        with open(engine.TRIGGERS_FILE, "w") as f: f.write("{not json")
        self.assertEqual([t["on"] for t in engine.list_triggers()], [False, False])


class Fire(Base):
    def setUp(self):
        super().setUp()
        self.save("watch", self.watch_yaml())

    def put(self, name):
        path = os.path.join(self.inbox, name)
        with open(path, "w") as f: f.write("x")
        return path

    def test_a_ready_file_starts_one_run_with_the_trigger_and_the_path(self):
        engine.set_trigger("watch", 1, True)
        self.assertEqual(engine.fire_due(at(2, 9, 0)), [])   # the first look
        path = self.put("q1.xlsx")
        self.assertEqual(engine.fire_due(at(2, 9, 1)), [])   # the file may still be growing
        res = engine.fire_due(at(2, 9, 2))
        self.assertEqual(len(res), 1, res)
        self.assertTrue(res[0]["started"], res); self.assertEqual((res[0]["workflow"], res[0]["index"], res[0]["reason"]), ("watch", 1, "file q1.xlsx"))
        req = json.load(open(os.path.join(engine.RUNS, res[0]["run_id"], "request.json")))
        self.assertEqual(req["vars"], {"sheet": path, "note": "hi"} if "note" in req["vars"] else {"sheet": path})
        self.assertEqual(req["trigger"], {"workflow": "watch", "index": 1, "kind": "file", "reason": "file q1.xlsx"})
        self.assertEqual(req["title"], "watch (file q1.xlsx)"); self.assertEqual(req["dir"], self.work)
        self.assertEqual(engine.list_triggers()[0]["last_run"], res[0]["run_id"])
        self.assertEqual(engine.fire_due(at(2, 9, 3)), [])   # never taken twice

    def test_the_run_state_carries_the_trigger(self):
        engine.set_trigger("watch", 1, True); engine.fire_due(at(2, 9, 0)); self.put("q1.xlsx")
        engine.fire_due(at(2, 9, 1))
        rid = engine.fire_due(at(2, 9, 2))[0]["run_id"]
        r = engine.Run(rid)
        self.assertEqual(r.state["trigger"]["reason"], "file q1.xlsx")

    def test_a_trigger_that_is_off_starts_nothing(self):
        self.put("q0.xlsx"); engine.fire_due(at(2, 9, 0)); self.put("q1.xlsx")
        for m in (1, 2, 3): self.assertEqual(engine.fire_due(at(2, 9, m)), [])
        self.assertEqual(os.listdir(engine.RUNS), [])

    def test_an_every_trigger_fires_once_at_its_time(self):
        engine.set_trigger("watch", 2, True)
        self.assertEqual(engine.fire_due(at(2, 7, 0)), [])
        res = engine.fire_due(at(2, 8, 0, 30))
        self.assertEqual([(r["index"], r["reason"], r["started"]) for r in res], [(2, "every day 08:00", True)])
        self.assertEqual(engine.fire_due(at(2, 8, 10)), [])

    def test_a_refused_start_is_stored_and_fire_due_still_returns(self):
        self.save("watch", self.watch_yaml(dir_=os.path.join(self.tmp, "missing")))
        engine.set_trigger("watch", 1, True); engine.set_trigger("watch", 2, True)
        engine.fire_due(at(2, 7, 0)); self.put("q1.xlsx"); engine.fire_due(at(2, 7, 1))
        res = engine.fire_due(at(2, 8, 5))   # the file is ready and 08:00 passed: both are refused, neither raises
        self.assertEqual(sorted(r["index"] for r in res), [1, 2], res)
        self.assertTrue(all(not r["started"] and r["errors"] for r in res), res)
        listed = engine.list_triggers()
        self.assertIn("does not exist", " ".join(listed[0]["refused"]["errors"]))
        self.assertEqual(listed[0]["refused"]["at"], at(2, 8, 5).timestamp())
        self.assertIsNone(listed[0]["last_run"])

    def test_a_trigger_that_raises_does_not_stop_the_others(self):
        engine.set_trigger("watch", 1, True); engine.set_trigger("watch", 2, True)
        engine.fire_due(at(2, 7, 0))
        with mock.patch("triggers.file.FileTrigger.due", side_effect=OSError("folder unreadable")):
            res = engine.fire_due(at(2, 8, 5))
        self.assertEqual([r["index"] for r in res], [2])
        self.assertIn("folder unreadable", engine.list_triggers()[0]["refused"]["errors"][0])

    def test_no_more_runs_than_at_once_while_they_go(self):
        engine.set_trigger("watch", 1, True); engine.fire_due(at(2, 9, 0))
        for i in range(5): self.put(f"f{i}.xlsx")
        engine.fire_due(at(2, 9, 1))
        res = engine.fire_due(at(2, 9, 2))
        self.assertEqual(len(res), 3)
        with mock.patch.object(engine, "run_state", return_value={"status": "running"}):   # the three are going: no room is left
            self.assertEqual(engine.fire_due(at(2, 9, 3)), [])
        with mock.patch.object(engine, "run_state", return_value={"status": "waiting"}):   # a waiting run counts as going too
            self.assertEqual(engine.fire_due(at(2, 9, 4)), [])
        with mock.patch.object(engine, "run_state", return_value={"status": "passed"}):
            self.assertEqual(len(engine.fire_due(at(2, 9, 5))), 2)   # they are over: the other two go

    def ready(self, name="q1.xlsx"):
        """Switch the file trigger on and put a file that is ready at the next look (09:02)."""
        engine.set_trigger("watch", 1, True); engine.fire_due(at(2, 9, 0))
        path = self.put(name); engine.fire_due(at(2, 9, 1))
        return path

    def test_a_second_fire_due_returns_at_once_while_one_holds_the_lock(self):
        self.ready()
        with engine._triggers_lock(wait=True):
            self.assertEqual(engine.fire_due(at(2, 9, 2)), [])
        self.assertEqual(len(engine.fire_due(at(2, 9, 3))), 1)

    def test_a_run_started_just_before_a_crash_is_not_started_again(self):
        self.ready()
        real = engine.start_run
        def start_then_die(*a, **k):
            real(*a, **k); raise KeyboardInterrupt
        with mock.patch.object(engine, "start_run", side_effect=start_then_die):
            with self.assertRaises(KeyboardInterrupt): engine.fire_due(at(2, 9, 2))
        self.assertEqual(len(os.listdir(engine.RUNS)), 1)
        for m in (3, 4, 5): self.assertEqual(engine.fire_due(at(2, 9, m)), [])
        self.assertEqual(len(os.listdir(engine.RUNS)), 1)

    def test_any_exception_is_stored_and_the_others_still_fire(self):
        engine.set_trigger("watch", 1, True); engine.set_trigger("watch", 2, True)
        engine.fire_due(at(2, 7, 0)); self.put("q1.xlsx"); engine.fire_due(at(2, 7, 1))
        real = engine.start_run
        def file_fails(wf, vars_, *a, **k):
            if "q1" in str(vars_.get("sheet")): raise RuntimeError("boom")
            return real(wf, vars_, *a, **k)
        with mock.patch.object(engine, "start_run", side_effect=file_fails):
            res = engine.fire_due(at(2, 8, 5))
        self.assertEqual([r["index"] for r in res], [2])
        self.assertIn("RuntimeError: boom", engine.list_triggers()[0]["refused"]["errors"][0])

    def test_reordered_triggers_are_switched_off_not_moved(self):
        engine.set_trigger("watch", 2, True)
        self.save("watch", doc(f"  - every: day 08:00\n    dir: {self.work}\n    vars: {{sheet: none}}\n"
                               f"  - file: {{folder: {self.inbox}, pattern: '*.xlsx', var: sheet}}\n    dir: {self.work}"))
        listed = engine.list_triggers()
        self.assertEqual([t["on"] for t in listed], [False, False])
        self.assertEqual(listed[1]["refused"]["errors"], [engine.TRIGGER_CHANGED])
        engine.fire_due(at(2, 9, 0)); self.put("q1.xlsx")
        for m in (1, 2, 3): self.assertEqual(engine.fire_due(at(2, 9, m)), [])
        self.assertFalse(json.load(open(engine.TRIGGERS_FILE))["watch#2"]["on"])

    def test_a_watched_folder_that_was_edited_switches_the_trigger_off(self):
        self.ready()
        other = os.path.join(self.tmp, "other"); os.makedirs(other)
        for i in range(3): open(os.path.join(other, f"old{i}.xlsx"), "w").close()
        self.save("watch", self.watch_yaml().replace(self.inbox, other))
        for m in (2, 3, 4): self.assertEqual(engine.fire_due(at(2, 9, m)), [])
        self.assertEqual(os.listdir(engine.RUNS), [])

    def test_a_refused_file_is_tried_again_after_ten_minutes_not_every_look(self):
        self.save("watch", self.watch_yaml(dir_=os.path.join(self.tmp, "missing")))
        self.ready()
        self.assertEqual(len(engine.fire_due(at(2, 9, 2))), 1)   # refused
        for m in (3, 5, 11): self.assertEqual(engine.fire_due(at(2, 9, m)), [])
        res = engine.fire_due(at(2, 9, 13))
        self.assertEqual([r["started"] for r in res], [False])
        self.assertIn("does not exist", " ".join(engine.list_triggers()[0]["refused"]["errors"]))

    def test_a_skip_is_said_and_a_starting_run_counts_as_going(self):
        self.ready()
        rid = engine.fire_due(at(2, 9, 2))[0]["run_id"]
        self.put("q2.xlsx"); engine.fire_due(at(2, 9, 3))
        with mock.patch.object(engine, "run_state", return_value={"status": "starting"}), \
             mock.patch("triggers.file.FileTrigger.at_once", 1):
            self.assertEqual(engine.fire_due(at(2, 9, 4)), [])
        self.assertEqual(engine.list_triggers()[0]["refused"]["errors"], [f"skipped: an earlier run is still going ({rid})"])


if __name__ == "__main__":
    unittest.main()
