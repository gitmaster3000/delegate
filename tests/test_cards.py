import json, os, sys, tempfile, unittest
from unittest import mock
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "mcp"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _env  # noqa: E402,F401  (one temp state folder and the fake agents.sh, before engine is imported)

engine = cards = None


def setUpModule():
    # imported here, not at module import: test_workflow sets DELEGATE_STATE before it imports engine
    global engine, cards
    import engine as e, cards as c
    engine, cards = e, c


class Base(unittest.TestCase):
    def setUp(self):
        engine.app_log()   # bind the logger to the shared state before STATE is patched, so later tests find delegate.log
        self.tmp = tempfile.mkdtemp()
        p = mock.patch.object(engine, "STATE", self.tmp); p.start(); self.addCleanup(p.stop)

    def run_dir(self, rid, state, request):
        d = os.path.join(self.tmp, "runs", rid); os.makedirs(d)
        with open(os.path.join(d, "state.json"), "w") as f: json.dump({"run_id": rid, **state}, f)
        with open(os.path.join(d, "request.json"), "w") as f: json.dump(request, f)
        return d


class Json(Base):
    def test_cards_json_has_kind_and_can_use(self):
        self.run_dir("20261110-100000-aaaa",
                     {"name": "task", "status": "passed", "cost_usd": 0.01,
                      "capabilities": {"enabled": ["browser_use"], "profile": "delegate", "source": {}},
                      "steps": [{"id": "do", "type": "agent", "status": "passed", "model": "flash", "tier": "ro", "capabilities": ["browser_use"], "cost_usd": 0.01}]},
                     {"kind": "task", "task": "Say hello"})
        cs = cards.cards()
        self.assertEqual(len(cs), 1)
        c = cs[0]
        self.assertEqual(c["kind"], "task")
        self.assertEqual(c["task"], "Say hello")
        self.assertEqual(c["can_use"], ["Browser: on (Delegate profile)"])
        self.assertEqual(c["steps"][0]["access"], "read only")
        self.assertEqual(c["steps"][0]["can_use"], ["Browser: on (Delegate profile)"])

    def test_cards_nothing_extra_label(self):
        self.run_dir("20261110-100000-bbbb",
                     {"name": "write-review", "status": "passed", "capabilities": {"enabled": [], "profile": "delegate", "source": {}},
                      "steps": [{"id": "build", "type": "agent", "status": "passed", "model": "pro", "tier": "rw", "capabilities": []}]},
                     {"kind": "workflow"})
        c = cards.cards()[0]
        self.assertEqual(c["kind"], "workflow")
        self.assertEqual(c["can_use"], ["Nothing extra"])
        self.assertEqual(c["steps"][0]["can_use"], ["Nothing extra"])
        self.assertEqual(c["steps"][0]["access"], "edit")
        self.assertNotIn("task", c)


class WhichRuns(Base):
    def many(self, n):
        for i in range(n): self.run_dir("20261110-1000%02d-aaaa" % i, {"name": "w", "status": "passed", "steps": []}, {"kind": "workflow"})

    def test_a_busy_day_shows_more_than_a_handful(self):
        self.many(20)
        self.assertEqual(len(cards.cards()), 20)

    def test_an_old_run_that_is_live_or_waits_for_an_answer_never_drops_off(self):
        self.many(50)
        self.run_dir("20261101-100000-bbbb", {"name": "w", "status": "waiting", "steps": []}, {"kind": "workflow"})
        self.run_dir("20261101-100001-cccc", {"name": "w", "status": "running", "pid": os.getpid(), "steps": []}, {"kind": "workflow"})
        ids = [c["id"] for c in cards.cards()]
        self.assertEqual(len(ids), cards.MAX_CARDS + 2)
        self.assertEqual(ids[-2:], ["20261101-100001-cccc", "20261101-100000-bbbb"])

    def test_dismissed_runs_do_not_push_the_others_out(self):
        self.run_dir("20261101-100000-bbbb", {"name": "w", "status": "passed", "steps": []}, {"kind": "workflow"})
        self.many(60)
        for r in os.listdir(os.path.join(self.tmp, "runs")):
            if r.startswith("20261110"): open(os.path.join(self.tmp, "runs", r, "archived"), "w").close()
        self.assertEqual([c["id"] for c in cards.cards()], ["20261101-100000-bbbb"])


class Rows(Base):
    """What one row of the runs pane says: a short name and how long it ran, like Claude's Background tasks."""

    def test_a_title_given_at_start_names_the_run(self):
        self.run_dir("20261110-100000-ffff", {"name": "task", "status": "passed", "started": 100.0, "ended": 1136.0, "steps": []},
                     {"kind": "task", "task": "You are tester 1 of 3 trying a website the way a person would.", "title": "Tester 1: first-time visitor"})
        c = cards.cards()[0]
        self.assertEqual(c["name"], "Tester 1: first-time visitor")
        self.assertEqual(c["elapsed"], "17m 16s")

    def test_a_task_without_title_is_named_by_its_first_words(self):
        self.run_dir("20261110-100000-gggg", {"name": "task", "status": "passed", "steps": []},
                     {"kind": "task", "task": "\n  Audit the local project state and list every branch that is ahead of main, with its last commit.\nMore lines."})
        self.assertEqual(cards.cards()[0]["name"], "Audit the local project state and list every…")

    def test_a_workflow_without_title_is_named_by_what_it_was_asked(self):
        self.run_dir("20261110-100000-jjjj", {"name": "quick-task", "status": "passed", "steps": []},
                     {"kind": "workflow", "yaml": "name: quick-task\nvars:\n  task: null\n  model: flash\nsteps: []\n",
                      "vars": {"model": "pro", "task": "Check the media page for broken posters and report each one"}})
        self.assertEqual(cards.cards()[0]["name"], "Check the media page for broken posters and…")

    def test_a_workflow_without_title_is_named_by_the_workflow(self):
        self.run_dir("20261110-100000-hhhh", {"name": "write-review", "status": "passed", "steps": []},
                     {"kind": "workflow", "yaml": "name: write-review\ndescription: DeepSeek writes, Gemini reviews, up to 3 rounds.\n"})
        c = cards.cards()[0]
        self.assertEqual(c["name"], "write-review")
        self.assertNotIn("description", c)          # the workflow's description is not repeated on every run

    def test_elapsed_reads_like_a_clock(self):
        self.assertEqual([cards.elapsed(s) for s in (0, 4, 59, 60, 125, 1036, 3600, 3725)], ["0s", "4s", "59s", "1m 00s", "2m 05s", "17m 16s", "1h 00m", "1h 02m"])

    def test_a_live_run_counts_up_to_now(self):
        self.run_dir("20261110-100000-iiii", {"name": "task", "status": "running", "started": 1000.0, "pid": os.getpid(), "steps": []}, {"kind": "task", "task": "t"})
        with mock.patch.object(cards.time, "time", return_value=1004.4):
            self.assertEqual(cards.cards()[0]["elapsed"], "4s")


class TaskTurns(Base):
    """A task's steps are turns to a person: "Turn 1", "Turn 2", … never the internal do, do-2, do-3."""

    def test_turn_label_reads_a_tasks_step_as_a_turn(self):
        self.assertEqual([engine.turn_label(x) for x in ("do", "do-7", "review")], ["Turn 1", "Turn 7", "review"])

    def test_a_task_card_names_its_steps_as_turns(self):
        self.run_dir("20261110-100000-tttt",
                     {"name": "task", "status": "running", "current": "do-3",
                      "steps": [{"id": "do", "type": "agent", "status": "passed", "model": "flash", "tier": "ro"},
                                {"id": "do-2", "type": "agent", "status": "passed", "model": "flash", "tier": "ro"},
                                {"id": "do-3", "type": "agent", "status": "running", "model": "flash", "tier": "ro"}]},
                     {"kind": "task", "task": "three turns"})
        c = cards.cards()[0]
        self.assertEqual([s["name"] for s in c["steps"]], ["Turn 1", "Turn 2", "Turn 3"])
        self.assertEqual(c["now"], "Turn 3")
        self.assertEqual(c["pipeline"]["caption"], "Turn 3")
        self.assertNotIn("do", c["now"])
        self.assertNotIn("do", c["pipeline"]["caption"])

    def test_a_workflow_card_keeps_its_step_ids(self):
        self.run_dir("20261110-100000-wwww",
                     {"name": "write-review", "status": "running", "current": "review",
                      "steps": [{"id": "build", "type": "agent", "status": "passed", "model": "pro", "tier": "rw"},
                                {"id": "review", "type": "agent", "status": "running", "model": "gemini", "tier": "ro"}]},
                     {"kind": "workflow"})
        c = cards.cards()[0]
        self.assertEqual([s["name"] for s in c["steps"]], ["build", "review"])
        self.assertEqual(c["pipeline"]["caption"], "Step 2 of 2 · review")


class Quota(Base):
    """A Claude-subscription step spends quota, not money: cards show `≈ X% of session quota`, never `$`."""

    def run_with(self, rid, state):
        self.run_dir(rid, state, {"kind": "workflow"})
        return cards.cards()[0]

    def test_a_subscription_step_shows_quota_not_dollars(self):
        c = self.run_with("20261110-100000-q1", {
            "name": "write-review", "status": "passed", "cost_usd": 0.0, "quota_usd": 0.04, "quota_pct": 0.4,
            "steps": [{"id": "build", "type": "agent", "status": "passed", "model": "haiku", "tier": "ro", "cost_usd": 0.0, "quota_usd": 0.04, "quota_pct": 0.4}]})
        self.assertEqual(c["steps"][0]["cost"], "≈ 0.4% of session quota")
        self.assertEqual(c["cost"], "≈ 0.4% of session quota")
        self.assertNotIn("$", c["steps"][0]["cost"])

    def test_a_flash_step_still_shows_dollars(self):
        c = self.run_with("20261110-100000-q2", {
            "name": "write-review", "status": "passed", "cost_usd": 0.02,
            "steps": [{"id": "build", "type": "agent", "status": "passed", "model": "flash", "tier": "ro", "cost_usd": 0.02}]})
        self.assertEqual(c["steps"][0]["cost"], "$0.02")
        self.assertEqual(c["cost"], "$0.02")

    def test_a_run_of_both_kinds_shows_both(self):
        c = self.run_with("20261110-100000-q3", {
            "name": "write-review", "status": "passed", "cost_usd": 0.02, "quota_usd": 0.04, "quota_pct": 0.4,
            "steps": [{"id": "a", "type": "agent", "status": "passed", "model": "flash", "tier": "ro", "cost_usd": 0.02},
                      {"id": "b", "type": "agent", "status": "passed", "model": "sonnet", "tier": "ro", "quota_usd": 0.04, "quota_pct": 0.4}]})
        self.assertEqual(c["cost"], "$0.02 · ≈ 0.4% of session quota")
        self.assertEqual(c["steps"][0]["cost"], "$0.02")
        self.assertEqual(c["steps"][1]["cost"], "≈ 0.4% of session quota")

    def test_without_the_plan_percentage_it_reads_subscription(self):
        c = self.run_with("20261110-100000-q4", {
            "name": "write-review", "status": "passed", "quota_usd": 0.04,
            "steps": [{"id": "b", "type": "agent", "status": "passed", "model": "opus", "tier": "ro", "quota_usd": 0.04}]})
        self.assertEqual(c["cost"], "subscription")
        self.assertNotIn("$", c["cost"])


class Commands(Base):
    def test_cards_stop_stops_the_run(self):
        with mock.patch.object(engine, "stop_run", return_value={"stopped": True}) as m:
            self.assertEqual(cards.stop("20261110-100000-aaaa"), {"stopped": True})
        m.assert_called_once_with("20261110-100000-aaaa")

    def test_start_task_keeps_the_title(self):
        with mock.patch.object(engine, "RUNS", os.path.join(self.tmp, "runs")), mock.patch.object(engine, "_spawn", return_value=1):
            r = engine.start_task("do the thing", "flash", "ro", None, self.tmp, title="Short name")
        self.assertTrue(r["started"], r)
        req = json.load(open(os.path.join(self.tmp, "runs", r["run_id"], "request.json")))
        self.assertEqual(req["title"], "Short name")


    def test_cards_task_starts_a_task(self):
        with mock.patch.object(engine, "start_task", return_value={"started": True, "run_id": "r1"}) as m:
            out = cards.task({"task": "summarise", "model": "flash", "tier": "ro",
                              "capabilities": {"browser_use": "enabled"}, "dir": "/tmp/x"})
        self.assertTrue(out["started"])
        m.assert_called_once_with("summarise", "flash", "ro", {"browser_use": "enabled"}, "/tmp/x", title=None, engine=None)

    def test_cards_pass_the_engine_next_to_the_model(self):
        with mock.patch.object(engine, "start_task", return_value={"started": True}) as m:
            cards.task({"task": "t", "model": "opus", "engine": "claude-code"})
        self.assertEqual(m.call_args.kwargs["engine"], "claude-code")
        self.run_dir("20261110-100000-eeee", {"status": "passed", "steps": []}, {"kind": "task", "task": "t"})
        with mock.patch.object(engine, "continue_task", return_value={"continued": True}) as ct:
            cards.send("20261110-100000-eeee", "more", None, "opus", "claude-code")
        ct.assert_called_once_with("20261110-100000-eeee", "more", "opus", "claude-code")

    def test_a_step_card_and_a_task_card_name_the_engine_that_ran(self):
        self.run_dir("20261110-100000-ffff", {"name": "task", "status": "passed", "steps": [
            {"id": "do", "type": "agent", "status": "passed", "model": "opus", "tier": "ro", "engine": "claude-code"},
            {"id": "do-2", "type": "agent", "status": "passed", "model": "flash", "tier": "ro", "engine": "opencode"}]}, {"kind": "task", "task": "t"})
        c = cards.cards()[0]
        self.assertEqual([(s["engine"], s["engine_id"]) for s in c["steps"]], [("Claude Code", "claude-code"), ("OpenCode", "opencode")])
        self.assertIn("Claude Code", c["steps"][0]["detail"])
        self.assertEqual(c["engine"], "OpenCode")   # the last turn's

    def test_cards_say_continues_task(self):
        self.run_dir("20261110-100000-cccc", {"status": "passed", "steps": []}, {"kind": "task", "task": "t"})
        with mock.patch.object(engine, "continue_task", return_value={"continued": True}) as ct, \
             mock.patch.object(engine, "message_run", return_value={"sent": True}) as mr:
            self.assertEqual(cards.send("20261110-100000-cccc", "more"), {"continued": True})
            ct.assert_called_once_with("20261110-100000-cccc", "more", None, None); mr.assert_not_called()
            # a model given with the message switches the task's model from that turn on
            cards.send("20261110-100000-cccc", "more", None, "pro")
            ct.assert_called_with("20261110-100000-cccc", "more", "pro", None)
        self.run_dir("20261110-100000-dddd", {"status": "running", "steps": []}, {"kind": "workflow"})
        with mock.patch.object(engine, "continue_task") as ct, \
             mock.patch.object(engine, "message_run", return_value={"sent": True}) as mr:
            self.assertEqual(cards.send("20261110-100000-dddd", "hi"), {"sent": True})
            mr.assert_called_once_with("20261110-100000-dddd", "hi", None, None, None); ct.assert_not_called()
            # a message to the chat of a named step goes to that step
            cards.send("20261110-100000-dddd", "hi", "review", None)
            mr.assert_called_with("20261110-100000-dddd", "hi", "review", None, None)

    def test_cards_title_renames_any_run(self):
        # a workflow run takes a title of its own; the workflow keeps its name; an empty title takes it off again
        self.run_dir("20261110-100000-ffff", {"name": "write-review", "status": "passed", "steps": []}, {"kind": "workflow", "yaml": "vars:\n  brief:\n", "vars": {"brief": "Build the thing"}})
        with mock.patch.object(engine, "RUNS", os.path.join(self.tmp, "runs")):
            self.assertEqual(cards.title("20261110-100000-ffff", "  Fix the   login form "), {"run_id": "20261110-100000-ffff", "title": "Fix the login form"})
            c = next(x for x in cards.cards(True) if x["id"] == "20261110-100000-ffff")
            self.assertEqual((c["name"], c["workflow"]), ("Fix the login form", "write-review"))
            self.assertEqual(next(r for r in engine.list_runs() if r["run_id"] == "20261110-100000-ffff")["title"], "Fix the login form")
            cards.title("20261110-100000-ffff", "")
            self.assertEqual(next(x for x in cards.cards(True) if x["id"] == "20261110-100000-ffff")["name"], "Build the thing")
            self.assertIn("errors", cards.title("20261110-100000-0000", "x"))

    def test_transcript_drops_quotes_opencode_wraps_a_prompt_in(self):
        self.run_dir("20261110-100000-gggg", {"status": "passed", "steps": [{"id": "do", "status": "passed", "session": "s1"}]}, {"kind": "task"})
        msgs = {"data": [{"type": "assistant", "content": [{"type": "text", "text": '"quoted answer"'}]}, {"type": "user", "content": [{"type": "text", "text": '"test again"'}]}]}
        with mock.patch.object(engine, "RUNS", os.path.join(self.tmp, "runs")), mock.patch.object(engine, "_opencode_api", return_value=json.dumps(msgs)):
            t = engine.transcript("20261110-100000-gggg")
        self.assertEqual([m["text"] for m in t["messages"]], ["test again", '"quoted answer"'])

    def test_conversation_is_the_whole_chat_oldest_first_with_what_each_tool_did(self):
        self.run_dir("20261110-100000-hhhh", {"status": "passed", "steps": [{"id": "do", "status": "passed", "session": "s1"}]}, {"kind": "task"})
        tool = lambda name, given, **state: {"type": "tool", "id": "call_" + name, "name": name, "state": {"status": "completed", "input": given, **state}}
        msgs = {"data": [  # opencode answers newest first
            {"type": "idle"},
            {"type": "assistant", "content": [{"type": "text", "text": "Done."}]},
            {"type": "assistant", "content": [
                {"type": "reasoning", "text": "Look first."},
                tool("shell", {"command": "ls"}, content=[{"type": "text", "text": "\x1b[91ma.py\x1b[0m\n" + "x" * 5000}]),
                tool("edit", {"path": "a.py", "newString": "y"}, content=[{"type": "text", "text": "Edited a.py"}], metadata={"files": [{"file": "a.py", "patch": "-x\n+y"}]})]},
            {"type": "user", "text": '"fix the bug"'}]}
        with mock.patch.object(engine, "RUNS", os.path.join(self.tmp, "runs")), mock.patch.object(engine, "_opencode_api", return_value=json.dumps(msgs)):
            c = engine.conversation("20261110-100000-hhhh")
        self.assertEqual((c["step"], c["session"]), ("do", "s1"))
        self.assertEqual([m["role"] for m in c["messages"]], ["user", "assistant", "assistant"])
        self.assertEqual(c["messages"][0]["parts"], [{"type": "text", "text": "fix the bug"}])
        think, shell, edit = c["messages"][1]["parts"]
        self.assertEqual(think, {"type": "thinking", "text": "Look first."})
        self.assertEqual((shell["name"], shell["what"], shell["status"], len(shell["output"])), ("shell", "ls", "completed", 4002))
        self.assertTrue(shell["output"].startswith("a.py\nx"))                                # no colour codes: plain text only
        self.assertEqual((edit["what"], edit["output"]), ("a.py", "-x\n+y"))                  # an edit shows the change it made

    def test_conversation_of_a_step_with_no_session_says_so(self):
        self.run_dir("20261110-100000-iiii", {"status": "running", "current": "do", "steps": [{"id": "do", "status": "running"}]}, {"kind": "task"})
        with mock.patch.object(engine, "RUNS", os.path.join(self.tmp, "runs")):
            self.assertIn("errors", engine.conversation("20261110-100000-iiii"))

    def test_models_offer_the_settings_default_and_every_known_model(self):
        with mock.patch.object(engine, "default_task_model", return_value="pro"), \
             mock.patch.object(engine, "model_catalog", return_value=["flash", "openrouter/x-ai/grok"]), mock.patch.dict(os.environ, {"DELEGATE_ENGINE_BIN": os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_engine.py")}):
            got = cards.models()
            self.assertEqual((got["default"], got["models"]), ("pro", [{"value": "flash", "label": "DeepSeek Flash"}, {"value": "openrouter/x-ai/grok", "label": "x-ai/grok"}]))
            # the engine is picked first; each engine lists the models it can run
            self.assertEqual(got["default_engine"], "opencode")
            self.assertEqual([(e["value"], e["models"]) for e in got["engines"]], [("opencode", ["flash", "openrouter/x-ai/grok"]), ("claude-code", ["haiku", "sonnet", "opus", "fable"]), ("codex", ["gpt-6.3-astra", "gpt-6-sol"])])
            self.assertEqual(got["engines"][0]["label"], "OpenCode: light start")
        # the catalog is the short names, then what `opencode models` lists; kept in a file, so opencode is asked once
        out = mock.Mock(stdout="openrouter/a/b\nclaude-code/haiku\nopenrouter/c/d\n")
        with mock.patch.object(engine.subprocess, "run", return_value=out) as run:
            self.assertEqual(engine.model_catalog(), list(engine.SHORT_MODELS) + ["openrouter/a/b", "openrouter/c/d"])
            engine.model_catalog()
        self.assertEqual(run.call_count, 1)

    def test_cards_chat_returns_messages(self):
        msgs = [{"role": "user", "text": "hi"}, {"role": "assistant", "text": "done", "tools": ["read", "bash"]}]
        with mock.patch.object(engine, "transcript", return_value={"step": "do", "session": "s", "messages": msgs}) as t:
            out = cards.chat("20261110-100000-eeee")
        self.assertEqual(out, [{"role": "user", "text": "hi", "tools": []},
                               {"role": "assistant", "text": "done", "tools": ["read", "bash"]}])
        # the prompt the step was sent comes first and whole, then the last 12 messages, each cut to 1500 characters
        long = [{"role": "user", "text": "p" * 5000}] + [{"role": "assistant", "text": "a" * 2000 + str(i)} for i in range(20)]
        with mock.patch.object(engine, "transcript", return_value={"messages": long}):
            out = cards.chat("20261110-100000-eeee")
        self.assertEqual(len(out), 13)
        self.assertEqual(out[0]["text"], "p" * 5000)
        self.assertEqual(len(out[1]["text"]), 1500)


class Closing(Base):
    """A run is closed when it is dismissed: `engine.close_run` releases its resources from state.json alone."""

    def setUp(self):
        super().setUp()
        p = mock.patch.object(engine, "RUNS", os.path.join(self.tmp, "runs")); p.start(); self.addCleanup(p.stop)

    def test_dismiss_closes_the_run_before_archiving(self):
        d = self.run_dir("20261110-100000-dd01", {"status": "passed", "steps": []}, {"kind": "task", "task": "t"})
        with mock.patch.object(engine, "close_run", return_value={"closed": True}) as cr:
            cards.dismiss(["20261110-100000-dd01"])
        cr.assert_called_once_with("20261110-100000-dd01")
        self.assertTrue(os.path.exists(os.path.join(d, "archived")))

    def test_close_run_closes_the_browser_and_appends_the_event(self):
        import browser as b
        d = self.run_dir("20261110-100000-dd02", {"status": "passed", "steps": [],
                         "browser": {"port": 9400, "profile_dir": os.path.join(self.tmp, "chrome-profiles", "run-dd02"), "persistent": False}},
                         {"kind": "task", "task": "t"})
        with mock.patch.object(b, "stop_run_browser") as stop:
            self.assertEqual(engine.close_run("20261110-100000-dd02"), {"closed": True})
        stop.assert_called_once()
        self.assertTrue(json.load(open(os.path.join(d, "state.json")))["browser"]["closed"])
        self.assertEqual([json.loads(l)["event"] for l in open(os.path.join(d, "events.jsonl"))], ["browser.closed"])

    def test_close_run_refuses_a_running_run(self):
        self.run_dir("20261110-100000-dd03", {"status": "running", "pid": os.getpid(), "steps": [],
                     "browser": {"port": 9400, "persistent": False}}, {"kind": "task", "task": "t"})
        out = engine.close_run("20261110-100000-dd03")
        self.assertEqual(out["closed"], False)
        self.assertTrue(out["errors"])


class ControlCharacters(Base):
    """A pane will not draw text holding a control character, and refuses the whole pane over one: an agent's
    coloured error ("\\x1b[91mError: ...") left the runs pane blank. Cards and chats carry plain text only."""
    RED = "\x1b[91m\x1b[1mError: \x1b[0mStep interrupted"

    def test_plain_drops_escape_sequences_and_control_characters(self):
        self.assertEqual(engine.plain(self.RED), "Error: Step interrupted")
        self.assertEqual(engine.plain("a\x07b\x00c\r\nd\te"), "abc\nd\te")

    def test_cards_carry_no_escape_sequences(self):
        self.run_dir("20261114-003401-9b60",
                     {"name": "write-review", "status": "failed", "error": "step 'write': " + self.RED,
                      "steps": [{"id": "write", "type": "agent", "status": "failed", "model": "flash", "error": self.RED}]},
                     {"kind": "workflow", "workflow": "write-review"})
        out = json.dumps(cards.cards())
        self.assertNotIn("\\u001b", out)
        self.assertIn("Error: Step interrupted", out)

    def test_chat_carries_no_escape_sequences(self):
        msgs = [{"role": "user", "text": "hi"}, {"role": "assistant", "text": self.RED, "tools": ["\x1b[1mbash\x1b[0m"]}]
        with mock.patch.object(engine, "transcript", return_value={"messages": msgs}):
            out = cards.chat("20261114-003401-9b60")
        self.assertEqual(out[1], {"role": "assistant", "text": "Error: Step interrupted", "tools": ["bash"]})


if __name__ == "__main__":
    unittest.main()
