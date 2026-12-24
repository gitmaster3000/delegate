"""Claude turns through the engine command (docs/adr/0012): mcp/native.py, the routing in agents.sh, and the small hooks in
engine.py, budget.py and report.py. The command is tests/fake_engine.py, which follows the contract; the real
`qove-daemon`, `claude` and opencode are never started."""
import json, os, signal, sqlite3, subprocess, sys, tempfile, time, unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import _env  # noqa: E402  (shared temp state for in-process tests, never the real one)
sys.path.insert(0, os.path.join(ROOT, "mcp"))
sys.path.insert(0, os.path.join(ROOT, "skills", "delegating-to-cheap-models"))
import native  # noqa: E402
import test_agents_sh as T  # noqa: E402

FAKE = os.path.join(HERE, "fake_engine.py")
NATIVE = os.path.join(ROOT, "mcp", "native.py")
AGENTS = os.path.join(ROOT, "skills", "delegating-to-cheap-models", "agents.sh")


def wait_for(cond, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        if cond(): return True
        time.sleep(0.05)
    return False


class Fixture(unittest.TestCase):
    """A state folder, a work folder and the fake command of their own for each test."""
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.state, self.work = os.path.join(self.tmp, "state"), os.path.join(self.tmp, "work")
        os.makedirs(self.state); os.makedirs(self.work)
        self.log = os.path.join(self.tmp, "engine.log")
        self.env = dict(os.environ, DELEGATE_STATE=self.state, DELEGATE_ENGINE_BIN=FAKE, FAKE_ENGINE_LOG=self.log,
                        DELEGATE_NO_UI="1", HOME=self.tmp,   # a home of its own: no real opencode database, accounts or budget file
                        CLAUDE_CONFIG_DIR=os.path.join(self.tmp, "claude-config"))   # and no real Claude plugins
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None: p.kill()

    def native(self, *args, env=None, check_input=None):
        return subprocess.run([sys.executable, NATIVE, *args], capture_output=True, text=True, timeout=60,
                              env={**self.env, **(env or {})}, input=check_input)

    def run_turn(self, prompt="hello there", model="opus", tier="rw", session="ses_a", agent=None, env=None):
        pf = os.path.join(self.tmp, "prompt.md"); open(pf, "w").write(prompt)
        a = ["run", "-E", "claude-code", "-m", model, "-t", tier, "-d", self.work, "-s", session, "-T", "a title"]
        return self.native(*a, *(["-a", agent] if agent else []), pf, env=env)

    def start_turn(self, prompt="slow", session="ses_a", env=None, tier="rw"):
        pf = os.path.join(self.tmp, "prompt.slow.md"); open(pf, "w").write(prompt)
        p = subprocess.Popen([sys.executable, NATIVE, "run", "-E", "claude-code", "-m", "opus", "-t", tier, "-d", self.work, "-s", session,
                              "-T", "t", pf], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env={**self.env, **(env or {})})
        self.procs.append(p)
        return p

    def calls(self, kind="run"):
        try: return [c for c in map(json.loads, open(self.log)) if c["call"] == kind]
        except OSError: return []

    def agents_line(self, r):
        return [l for l in r.stderr.splitlines() if l.startswith("[agents] session=")][-1]

    def add_agent(self, name, body, tier="ro", tools=""):
        d = os.path.join(self.state, "agents"); os.makedirs(d, exist_ok=True)
        open(os.path.join(d, name + ".md"), "w").write(f"---\ndescription: d\nmodel: sonnet\ntier: {tier}\n{'tools: ' + tools if tools else ''}\n---\n{body}\n")

    def add_connector(self, name="notes"):
        open(os.path.join(self.state, "capabilities.json"), "w").write(json.dumps({"connectors": [
            {"name": name, "command": ["node", "notes.js"], "env": {"K": "v"}, "available": True}]}))


class OneTurn(Fixture):
    def test_the_first_turn_command_line_and_answer(self):
        r = self.run_turn(model="opus", tier="rw")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "answer to: hello there")
        c = self.calls()[0]
        d = os.path.join(self.state, "native", "ses_a")
        self.assertEqual(c["argv"], ["runtime", "run", "claude", "--model", "opus", "--dir", self.work, "--access", "rw",
                                     "--deny-tool", "mcp__plugin_delegate_delegate", "--deny-tool", "mcp__delegate", "--events", os.path.join(d, "events.jsonl"), "--raw-log", os.path.join(d, "raw.log"),
                                     os.path.join(d, "prompt.md")])
        self.assertEqual(c["prompt"], "hello there")

    def test_the_second_turn_resumes_the_engine_session_and_the_line_carries_session_totals(self):
        r1 = self.run_turn("one")
        self.assertIn("cost_usd=0.5000 cache_hit=76% input=10 cache_read=100 cache_write=20 output=5 outcome=succeeded", self.agents_line(r1))
        r2 = self.run_turn("two", tier="ro", agent="reviewer")
        first, second = self.calls()
        self.assertNotIn("--resume", first["opts"])
        sid = json.load(open(os.path.join(self.state, "native", "ses_a", "state.json")))["session_id"]
        self.assertTrue(sid)
        self.assertEqual(second["opts"]["--resume"], sid)
        line = self.agents_line(r2)
        self.assertIn("session=ses_a model=claude/", line)
        for part in ("cost_usd=1.0000", "input=20", "cache_read=200", "cache_write=40", "output=10", "outcome=succeeded"):
            self.assertIn(part, line)

    def test_the_second_turn_of_a_read_only_agent_command_line(self):
        self.run_turn("one"); self.run_turn("two", tier="ro", agent="reviewer")
        sid = self.calls()[1]["opts"]["--resume"]
        d = os.path.join(self.state, "native", "ses_a")
        self.assertEqual(self.calls()[1]["argv"], [
            "runtime", "run", "claude", "--model", "opus", "--dir", self.work, "--access", "ro", "--resume", sid,
            "--system-file", os.path.join(d, "system.md"), "--mcp-strict",
            "--deny-tool", "mcp__plugin_delegate_delegate", "--deny-tool", "mcp__delegate",
            "--events", os.path.join(d, "events.jsonl"), "--raw-log", os.path.join(d, "raw.log"), os.path.join(d, "prompt.md")])

    def test_a_failed_turn_exits_1_with_the_reason_and_still_counts(self):
        r = self.run_turn(env={"FAKE_EXIT": "1"})
        self.assertEqual(r.returncode, 1)
        self.assertIn("boom", r.stderr)
        self.assertIn("outcome=failed", self.agents_line(r))
        self.assertIn("cost_usd=0.5000", self.agents_line(r))

    def test_a_turn_that_could_not_start_exits_1_with_the_sentence(self):
        r = self.run_turn(env={"FAKE_EXIT": "2"})
        self.assertEqual(r.returncode, 1)
        self.assertIn("claude is not installed.", r.stderr)
        self.assertIn("outcome=failed", self.agents_line(r))

    def test_a_missing_command_says_so_plainly(self):
        r = self.run_turn(env={"DELEGATE_ENGINE_BIN": os.path.join(self.tmp, "nope")})
        self.assertEqual(r.returncode, 1)
        self.assertIn("not found", r.stderr)

    def test_the_prompt_can_come_from_standard_input(self):
        r = self.native("run", "-E", "claude-code", "-m", "haiku", "-t", "ro", "-d", self.work, "-s", "ses_i", "-T", "t", "-", check_input="from stdin")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls()[0]["prompt"].strip(), "from stdin")

    def test_one_line_per_turn_in_turns_jsonl(self):
        self.run_turn("one"); self.run_turn("two")
        rows = [json.loads(l) for l in open(os.path.join(self.state, "native", "turns.jsonl"))]
        self.assertEqual(len(rows), 2)
        r = rows[0]
        self.assertEqual((r["session"], r["engine"], r["title"], r["dir"]), ("ses_a", "claude-code", "a title", self.work))
        self.assertEqual((r["input"], r["output"], r["cache_read"], r["cache_write"], r["cost_usd"]), (10, 5, 100, 20, 0.5))
        self.assertIsInstance(r["time"], int)


class AccessAndTools(Fixture):
    def test_each_tier_asks_for_its_access_and_only_rw_loads_the_owners_servers(self):
        for tier in ("ro", "sh", "rw"):
            self.run_turn(tier=tier, session="ses_" + tier)
        by = {c["opts"]["--access"]: c for c in self.calls()}
        self.assertEqual(set(by), {"ro", "sh", "rw"})
        self.assertTrue(by["ro"]["opts"].get("--mcp-strict")); self.assertTrue(by["sh"]["opts"].get("--mcp-strict"))
        self.assertNotIn("--mcp-strict", by["rw"]["opts"])

    def test_an_agents_instructions_reach_the_system_file(self):
        self.add_agent("tester", "You are the tester. Say VERDICT.")
        self.run_turn(agent="tester")
        self.assertEqual(self.calls()[0]["system"].strip(), "You are the tester. Say VERDICT.")

    def test_a_plain_tier_agent_has_no_system_file(self):
        self.run_turn(agent="ro")
        self.assertNotIn("--system-file", self.calls()[0]["opts"])

    def test_the_servers_the_variant_enables_go_in_claude_codes_form(self):
        self.add_agent("tester", "x"); self.add_connector("notes")
        self.run_turn(agent="tester--on-notes", tier="sh")
        c = self.calls()[0]
        self.assertEqual(json.loads(c["mcp"]), {"mcpServers": {"notes": {"type": "stdio", "command": "node", "args": ["notes.js"], "env": {"K": "v"}}}})
        self.assertTrue(c["opts"].get("--mcp-strict"))
        self.assertEqual(c["system"].strip(), "x")

    def test_no_enabled_servers_means_no_mcp_config(self):
        self.run_turn(agent="ro")
        self.assertNotIn("--mcp-config", self.calls()[0]["opts"])

    def test_delegates_own_server_is_denied_unless_the_agent_lists_it(self):
        self.add_agent("plain", "x"); self.add_agent("boss", "x", tools="delegate")
        self.run_turn(agent="plain", session="s1"); self.run_turn(agent="boss", session="s2"); self.run_turn(session="s3")
        plain, boss, none = self.calls()
        deny = ["mcp__plugin_delegate_delegate", "mcp__delegate"]
        self.assertEqual((plain["deny"], none["deny"], boss["deny"]), (deny, deny, []))
        for c in (plain, none, boss): self.assertEqual(c["engine_args"], [])   # no engine switch is passed through any more


class StopAndMessages(Fixture):
    def running(self, session="ses_a"):
        p = os.path.join(self.state, "native", session, "state.json")
        try: return json.load(open(p))["pid"] > 0 and bool(self.calls())
        except (OSError, ValueError): return False

    def test_stop_ends_the_running_turn_and_stopping_nothing_is_fine(self):
        p = self.start_turn(env={"FAKE_SLEEP": "30"})
        self.assertTrue(wait_for(self.running))
        r = self.native("stop", "ses_a")
        self.assertEqual(r.returncode, 0)
        out, err = p.communicate(timeout=20)
        self.assertEqual(p.returncode, 1)
        self.assertTrue(self.calls("terminated"))
        self.assertIn("The turn was stopped.", err)
        self.assertIn("outcome=failed", err)
        self.assertEqual(self.native("stop", "ses_a").returncode, 0)      # nothing runs now
        self.assertEqual(self.native("stop", "ses_never").returncode, 0)  # no such session

    def test_a_message_to_an_idle_session_runs_a_turn_with_resume(self):
        self.run_turn("first")
        r = self.native("msg", "ses_a", "and then?")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(wait_for(lambda: len(self.calls()) == 2))
        second = self.calls()[1]
        self.assertEqual(second["prompt"].strip(), "and then?")
        self.assertEqual(second["opts"]["--resume"], json.load(open(os.path.join(self.state, "native", "ses_a", "state.json")))["session_id"])
        self.assertEqual((second["opts"]["--model"], second["opts"]["--access"]), ("opus", "rw"))

    def test_a_message_while_a_turn_runs_is_answered_right_after_in_the_same_session(self):
        p = self.start_turn("first", env={"FAKE_SLEEP": "1.5"})
        self.assertTrue(wait_for(self.running))
        self.assertEqual(self.native("msg", "ses_a", "also this").returncode, 0)
        out, err = p.communicate(timeout=30)
        self.assertEqual(p.returncode, 0, err)
        first, second = self.calls()
        self.assertEqual(second["prompt"].strip(), "also this")
        self.assertEqual(second["opts"]["--resume"], json.load(open(os.path.join(self.state, "native", "ses_a", "state.json")))["session_id"])
        self.assertEqual(out.strip(), "answer to: also this")                 # the last turn's text is the answer
        self.assertIn("cost_usd=1.0000", self.agents_line(subprocess.CompletedProcess([], 0, out, err)))   # totals of both turns

    def test_messages_have_the_shape_the_engine_reads_from_opencode_newest_first(self):
        self.run_turn("list files", env={"FAKE_TOOLS": "1", "FAKE_TEXT": "done"})
        data = json.loads(self.native("messages", "ses_a").stdout)["data"]
        self.assertEqual([m["type"] for m in data], ["assistant", "user"])
        self.assertTrue(all(abs(p.pop("time")["created"] / 1000 - time.time()) < 60 for m in data for p in m["content"]))   # each part says when, as opencode does
        self.assertEqual(data[1]["content"], [{"type": "text", "text": "list files"}])
        tool, text = data[0]["content"]
        self.assertEqual(text, {"type": "text", "text": "done"})
        self.assertEqual((tool["type"], tool["id"], tool["name"]), ("tool", "t1", "Bash"))
        self.assertEqual(tool["state"], {"status": "completed", "input": {"command": "ls"}, "content": [{"type": "text", "text": "a.txt"}]})

    def test_a_user_event_is_in_the_events_file_before_the_turn_ends(self):
        self.run_turn("hi")
        types = [json.loads(l)["type"] for l in open(os.path.join(self.state, "native", "ses_a", "events.jsonl"))]
        self.assertEqual(types[0], "user")
        self.assertIn("result", types)


class Hooks(Fixture):
    def setUp(self):
        super().setUp()
        import engine
        self.engine = engine
        patch = mock.patch.dict(os.environ, {"DELEGATE_STATE": self.state}); patch.start(); self.addCleanup(patch.stop)
        self.turns = os.path.join(self.state, "native"); os.makedirs(self.turns)

    def add_turn(self, session="ses_a", ms=None, ok=True, **kw):
        row = {"time": ms or int(time.time() * 1000), "session": session, "engine": "claude-code", "model": "opus", "resolved": "claude-opus-5-5",
               "agent": "reviewer", "title": "t", "dir": "/p",
               "ok": ok, "input": 10, "output": 5, "cache_read": 100, "cache_write": 20, "cost_usd": 0.5, **kw}
        open(os.path.join(self.turns, "turns.jsonl"), "a").write(json.dumps(row) + "\n")

    def test_subscription_model_follows_the_engine(self):
        for m in ("claude-opus-5-5", "sonnet"): self.assertTrue(self.engine.subscription_model(m), m)
        for m in ("flash", "opus-api", "openrouter/x"): self.assertFalse(self.engine.subscription_model(m), m)
        self.assertTrue(self.engine.subscription_model("opus", "claude-code"))      # the engine decides, not the spelling of the model
        self.assertTrue(self.engine.subscription_model("flash", "claude-code"))     # (a refused turn costs nothing anyway)
        self.assertFalse(self.engine.subscription_model("flash", "opencode"))

    def test_transcript_and_conversation_read_a_native_session_from_native(self):
        self.run_turn("list files", env={"FAKE_TOOLS": "1", "FAKE_TEXT": "done"})
        entry = ({"status": "running"}, {"id": "write", "session": "ses_a"})
        with mock.patch.object(self.engine, "_step_entry", return_value=entry), \
             mock.patch.object(self.engine, "_opencode_api", side_effect=AssertionError("opencode asked")):
            t = self.engine.transcript("r")
            c = self.engine.conversation("r")
        self.assertEqual([(m["role"], m["text"]) for m in t["messages"]], [("user", "list files"), ("assistant", "done")])
        self.assertEqual(t["messages"][1]["tools"], ["Bash"])
        self.assertEqual([m["role"] for m in c["messages"]], ["user", "assistant"])
        tool = c["messages"][1]["parts"][0]
        self.assertEqual((tool["type"], tool["name"], tool["status"], tool["what"], tool["output"]), ("tool", "Bash", "completed", "ls", "a.txt"))

    def test_an_opencode_session_is_still_read_from_opencode(self):
        entry = ({"status": "running"}, {"id": "write", "session": "ses_oc"})
        with mock.patch.object(self.engine, "_step_entry", return_value=entry), \
             mock.patch.object(self.engine, "_opencode_api", return_value=json.dumps({"data": [{"type": "user", "content": [{"type": "text", "text": "hi"}]}]})):
            self.assertEqual(self.engine.transcript("r")["messages"], [{"role": "user", "text": "hi"}])

    def test_budget_rows_count_native_turns_as_claude_use(self):
        import budget
        db = os.path.join(self.tmp, "oc.db")
        con = sqlite3.connect(db)
        con.execute("create table session_v2 (id, model, cost, tokens_input, tokens_output, tokens_cache_read, tokens_cache_write, time_created)")
        con.commit(); con.close()
        now = int(time.time() * 1000)
        self.add_turn(ms=now); self.add_turn(ms=now - 10_000_000_000)
        with mock.patch.object(budget, "DB", db):
            rows = budget._rows(now - 1000)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["bucket"], rows[0]["cost"], rows[0]["fresh"], rows[0]["cacheRead"]), ("claude", 0.5, 35, 100))

    def test_the_per_run_cap_stops_a_running_native_session(self):
        import budget
        d = os.path.join(self.turns, "ses_big"); os.makedirs(d)
        json.dump({"pid": os.getpid(), "pid_start": native._stamp(os.getpid()), "title": "big", "totals": {"input": 900, "output": 200, "cache_read": 5, "cache_write": 0, "cost_usd": 1}},
                  open(os.path.join(d, "state.json"), "w"))
        lim = {"openrouter": {"day_usd": None, "month_usd": None, "run_usd": None},
               "claude": {"window_tokens": None, "week_tokens": None, "run_tokens": 1000, "plan_session_pct": None, "plan_week_pct": None}}
        use = {"openrouter": {}, "claude": {}}
        with mock.patch.object(budget, "_cli", return_value='{"data":{}}'), mock.patch.object(budget, "limits", return_value=lim), \
             mock.patch.object(budget, "usage", return_value=use), mock.patch.object(budget, "_log") as log, \
             mock.patch.object(native, "stop") as stop:
            stopped = budget.enforce()
        stop.assert_called_once_with("ses_big")
        self.assertEqual(stopped, ["ses_big"]); self.assertIn("per-run cap", log.call_args[0][0])

    def test_report_lists_a_native_session_as_one_claude_login_run_billing_nothing(self):
        import report
        db = os.path.join(self.tmp, "oc.db")
        con = sqlite3.connect(db)
        con.execute("create table project (id, worktree)")
        con.execute("create table session_v2 (id, title, model, agent, directory, cost, tokens_input, tokens_output, "
                    "tokens_cache_read, tokens_cache_write, time_created, time_updated, idle_outcome, project_id, parent_id)")
        con.commit(); con.close()
        now = int(time.time() * 1000)
        self.add_turn(ms=now - 5000); self.add_turn(ms=now)
        with mock.patch.object(report, "DB", db):
            runs = report.load(0)["runs"]
        (r,) = runs
        self.assertEqual((r["id"], r["provider"], r["model"], r["agent"], r["billed"], r["cost"]), ("ses_a", "claude-code", "opus", "reviewer", 0, 1.0))
        self.assertEqual((r["in"], r["out"], r["cacheRead"], r["cacheWrite"], r["state"]), (20, 10, 200, 40, "succeeded"))
        self.assertEqual((r["created"], r["updated"], r["project"]), (now - 5000, now, "p"))
        self.assertEqual((r["engine"], r["engine_name"]), ("claude-code", "Claude Code"))

    def test_budget_rows_still_return_native_rows_without_a_database(self):
        import budget
        now = int(time.time() * 1000); self.add_turn(ms=now)
        with mock.patch.object(budget, "DB", os.path.join(self.tmp, "nowhere.db")):
            self.assertEqual([r["bucket"] for r in budget._rows(now - 1000)], ["claude"])

    def test_enforce_still_stops_a_native_session_when_the_opencode_command_is_missing(self):
        import budget
        d = os.path.join(self.turns, "ses_big"); os.makedirs(d)
        json.dump({"pid": os.getpid(), "pid_start": native._stamp(os.getpid()), "title": "big", "totals": {"input": 900, "output": 200, "cache_read": 5, "cache_write": 0, "cost_usd": 1}},
                  open(os.path.join(d, "state.json"), "w"))
        lim = {"openrouter": {"day_usd": None, "month_usd": None, "run_usd": None},
               "claude": {"window_tokens": None, "week_tokens": None, "run_tokens": 1000, "plan_session_pct": None, "plan_week_pct": None}}
        with mock.patch.object(budget, "_cli", side_effect=FileNotFoundError("opencode")), mock.patch.object(budget, "limits", return_value=lim), \
             mock.patch.object(budget, "usage", return_value={"openrouter": {}, "claude": {}}), mock.patch.object(budget, "_log"), \
             mock.patch.object(native, "stop") as stop:
            budget.enforce()
        stop.assert_called_once_with("ses_big")


class Fixes(Fixture):
    """The round after the joint check: process proof, the model asked for, budgets on every turn, private files, the stop race,
    and what a chat shows when a turn cannot start or loses its session."""
    BUDGET_FILE = os.path.join(ROOT, "skills", "delegating-to-cheap-models", "budget.json")

    def state_of(self, session="ses_a"):
        return json.load(open(os.path.join(self.state, "native", session, "state.json")))

    def limit_claude_window(self):
        json.dump({"claude": {"window_tokens": 1}}, open(self.BUDGET_FILE, "w"))
        self.addCleanup(lambda: os.path.exists(self.BUDGET_FILE) and os.remove(self.BUDGET_FILE))

    def stale_state(self, victim_pid, session="ses_a"):
        d = os.path.join(self.state, "native", session); os.makedirs(d)
        json.dump({"engine": "claude-code", "session_id": "", "totals": dict(input=0, output=0, cache_read=0, cache_write=0, cost_usd=0.0), "turns": 0,
                   "dir": self.work, "model": "opus", "tier": "rw", "agent": "", "title": "t", "resolved": "",
                   "pid": victim_pid, "pid_start": "Mon Jan  1 00:00:00 2001"}, open(os.path.join(d, "state.json"), "w"))

    def unrelated_process(self):
        p = subprocess.Popen(["sleep", "60"]); self.procs.append(p)
        return p

    def test_stop_never_signals_a_process_it_cannot_prove_is_its_own_turn(self):
        victim = self.unrelated_process(); self.stale_state(victim.pid)
        self.assertEqual(self.native("stop", "ses_a").returncode, 0)
        time.sleep(0.3)
        self.assertIsNone(victim.poll())                    # still alive
        self.assertFalse(self.state_of()["pid"])            # the stale id is cleared

    def test_a_stale_process_id_does_not_block_the_next_turn(self):
        victim = self.unrelated_process(); self.stale_state(victim.pid)
        r = self.run_turn()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("is running a turn", r.stderr)
        self.assertIsNone(victim.poll())
        self.assertFalse(self.state_of()["pid"])            # and the finished turn leaves no process id behind

    def test_the_model_asked_for_is_kept_for_every_later_turn_and_the_resolved_name_only_shows(self):
        r = self.run_turn(model="opus")
        self.assertIn("model=claude/opus", self.agents_line(r))
        st = self.state_of()
        self.assertEqual((st["model"], st["resolved"]), ("opus", "resolved-opus"))
        self.native("msg", "ses_a", "again")
        self.assertTrue(wait_for(lambda: len(self.calls()) == 2))
        self.assertEqual(self.calls()[1]["opts"]["--model"], "opus")
        rows = [json.loads(l) for l in open(os.path.join(self.state, "native", "turns.jsonl"))]
        self.assertEqual((rows[0]["model"], rows[0]["resolved"]), ("opus", "resolved-opus"))

    def test_a_message_to_an_idle_session_passes_the_budget_check(self):
        self.run_turn()
        self.limit_claude_window()
        r = self.native("msg", "ses_a", "more")
        self.assertEqual(r.returncode, 1)
        self.assertIn("[budget] not started", r.stderr)
        time.sleep(0.5)
        self.assertEqual(len(self.calls()), 1)
        first = json.loads(self.native("messages", "ses_a").stdout)["data"][0]
        self.assertIn("Could not start: [budget] not started", first["content"][0]["text"])

    def test_a_queued_follow_up_passes_the_budget_check_too(self):
        self.limit_claude_window()
        p = self.start_turn("first", env={"FAKE_SLEEP": "1"})
        def started():
            try: return self.state_of()["pid"] > 0 and bool(self.calls())
            except (OSError, ValueError): return False
        self.assertTrue(wait_for(started))
        self.native("msg", "ses_a", "queued one")
        out, err = p.communicate(timeout=30)
        self.assertEqual(p.returncode, 0, err)
        self.assertEqual(len(self.calls()), 1)
        self.assertIn("[budget] not started", err)
        self.assertEqual(out.strip(), "answer to: first")

    def test_native_folders_are_private_and_the_tool_server_file_goes_after_the_turn(self):
        self.add_agent("tester", "x"); self.add_connector("notes")
        self.run_turn(agent="tester--on-notes", tier="sh")
        mode = lambda *p: os.stat(os.path.join(self.state, "native", *p)).st_mode & 0o777
        self.assertEqual((mode(), mode("ses_a")), (0o700, 0o700))
        for name in ("state.json", "events.jsonl", "prompt.md", "system.md", "turns.jsonl", "lock"):
            self.assertEqual(mode(*(("ses_a", name) if name != "turns.jsonl" else (name,))), 0o600, name)
        self.assertFalse(os.path.exists(os.path.join(self.state, "native", "ses_a", "mcp.json")))
        self.native("msg", "ses_a", "x"); wait_for(lambda: len(self.calls()) == 2)
        self.assertEqual(mode("ses_a", "events.jsonl"), 0o600)

    def test_a_stop_that_arrives_while_the_child_is_being_started_still_ends_it(self):
        child = mock.Mock(); child.communicate.return_value = (json.dumps({"ok": False, "error": "The turn was stopped."}), ""); child.returncode = 1
        def popen(*a, **k):
            native.STOP["asked"] = True   # the signal handler ran before the child could be recorded
            return child
        st = {"engine": "claude-code", "session_id": "", "model": "opus", "dir": self.work, "title": "t", "resolved": "", "turns": 0,
              "totals": dict(input=0, output=0, cache_read=0, cache_write=0, cost_usd=0.0)}
        with mock.patch.dict(os.environ, {"DELEGATE_STATE": self.state}), mock.patch.object(native.subprocess, "Popen", popen), \
             mock.patch.object(native, "_command", return_value=["x"]):
            os.makedirs(os.path.join(self.state, "native", "ses_a"))
            native.STOP["asked"] = False
            try: native._turn(st, "ses_a", "rw", None, "p")
            finally: native.STOP.update(asked=False, child=None)
        child.terminate.assert_called_once()

    def test_a_turn_that_cannot_start_says_why_in_the_chat(self):
        self.run_turn(env={"DELEGATE_ENGINE_BIN": os.path.join(self.tmp, "nope")})
        text = json.loads(self.native("messages", "ses_a").stdout)["data"][0]["content"][0]["text"]
        self.assertTrue(text.startswith("Could not start: Claude Code needs the nope command"), text)

    def test_an_error_line_the_command_wrote_shows_as_an_assistant_line(self):
        self.run_turn()
        with open(os.path.join(self.state, "native", "ses_a", "events.jsonl"), "a") as f:
            f.write(json.dumps({"ts": 1, "type": "error", "error": "claude is not installed."}) + "\n")
        first = json.loads(self.native("messages", "ses_a").stdout)["data"][0]
        self.assertEqual((first["type"], first["content"]), ("assistant", [{"type": "text", "text": "Could not start: claude is not installed."}]))

    def test_a_lost_session_keeps_the_new_id_and_leaves_a_note_in_the_chat(self):
        self.run_turn("one", env={"FAKE_LOST": "1"})
        data = json.loads(self.native("messages", "ses_a").stdout)["data"]
        self.assertIn("could not be continued", data[0]["content"][0]["text"])
        self.run_turn("two")
        self.assertEqual(self.calls()[1]["opts"]["--resume"], self.state_of()["session_id"])


class Round3(Fixture):
    """The re-check: the caller's umask reaches the engine, the budget check never holds the lock, an unproven process id is
    not a free session, and Delegate's own error lines use the daemon's key."""
    def ns(self, session="ses_q"):
        import types
        pf = os.path.join(self.tmp, "p3.md"); open(pf, "w").write("go")
        return types.SimpleNamespace(engine="claude-code", model="opus", tier="rw", dir=self.work, session=session, title="t", agent="", prompt=pf)

    def lock_is_free(self, session):
        import fcntl
        with open(os.path.join(self.state, "native", session, "lock"), "w") as f:
            try: fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError: return False
            return True

    def idle_session(self, session="ses_q"):
        self.run_turn(session=session)
        return mock.patch.dict(os.environ, {"DELEGATE_STATE": self.state})

    def test_the_engine_keeps_the_callers_umask_while_the_state_stays_private(self):
        self.run_turn(env={"FAKE_TOUCH": "1"})
        old = os.umask(0); os.umask(old)
        mode = lambda *p: os.stat(os.path.join(*p)).st_mode & 0o777
        self.assertEqual(mode(self.work, "made.txt"), 0o666 & ~old)
        self.assertEqual(mode(self.work, "madedir"), 0o777 & ~old)
        n = os.path.join(self.state, "native")
        self.assertEqual((mode(n), mode(n, "ses_a")), (0o700, 0o700))
        for f in ("state.json", "events.jsonl", "raw.log", "prompt.md", "lock"):
            self.assertEqual(mode(n, "ses_a", f), 0o600, f)
        self.assertEqual(mode(n, "turns.jsonl"), 0o600)

    def test_the_budget_check_of_a_message_holds_no_lock_and_the_refused_text_is_shown(self):
        with self.idle_session():
            seen = []
            def check(engine):
                seen.append(self.lock_is_free("ses_q")); return "[budget] not started: test"
            with mock.patch.object(native, "_over_budget", check), self.assertRaises(SystemExit):
                native.msg("ses_q", "what I wrote")
        self.assertEqual(seen, [True])
        texts = [m["content"][0]["text"] for m in json.loads(self.native("messages", "ses_q").stdout)["data"]]
        self.assertEqual(texts[:2], ["Could not start: [budget] not started: test", "what I wrote"])

    def test_a_queued_text_refused_by_the_budget_stays_queued_and_shows_in_the_chat(self):
        with self.idle_session():
            os.makedirs(os.path.join(self.state, "native", "ses_q"), exist_ok=True)
            open(os.path.join(self.state, "native", "ses_q", "queue.jsonl"), "w").write(json.dumps("queued words") + "\n")
            seen = []
            def check(engine):
                if not seen: seen.append(None); return ""   # the first turn passes; the queued text is what is refused
                seen.append(self.lock_is_free("ses_q")); return "[budget] not started: test"
            ok = ({"ok": True, "text": "done", "session_id": "e1"}, "")
            old = [signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)]
            try:
                with mock.patch.object(native, "_turn", return_value=ok), mock.patch.object(native, "_over_budget", check), mock.patch.object(native, "unavailable", return_value=""):
                    rc = native.run(self.ns())
            finally: signal.signal(signal.SIGTERM, old[0]); signal.signal(signal.SIGINT, old[1]); native.STOP.update(asked=False, child=None)
        self.assertEqual((rc, seen), (0, [None, True]))
        self.assertEqual(open(os.path.join(self.state, "native", "ses_q", "queue.jsonl")).read().strip(), json.dumps("queued words"))
        texts = [m["content"][0]["text"] for m in json.loads(self.native("messages", "ses_q").stdout)["data"]]
        self.assertEqual(texts[:2], ["Could not start: [budget] not started: test", "queued words"])

    def busy_unproven(self, session="ses_q"):
        """A session whose recorded process is alive but whose start time cannot be proved (ps failed)."""
        victim = subprocess.Popen(["sleep", "60"]); self.procs.append(victim)
        d = os.path.join(self.state, "native", session); os.makedirs(d, exist_ok=True)
        json.dump({"engine": "claude-code", "session_id": "", "totals": dict(input=0, output=0, cache_read=0, cache_write=0, cost_usd=0.0), "turns": 0,
                   "dir": self.work, "model": "opus", "tier": "rw", "agent": "", "title": "t", "resolved": "", "pid": victim.pid, "pid_start": ""},
                  open(os.path.join(d, "state.json"), "w"))
        return victim

    def test_a_live_process_with_unknown_proof_counts_as_running_for_run_and_msg_but_stop_leaves_it_alone(self):
        victim = self.busy_unproven()
        with mock.patch.dict(os.environ, {"DELEGATE_STATE": self.state}), mock.patch.object(native, "_stamp", return_value=""):
            self.assertEqual(native.run(self.ns()), 1)               # refused, not started a second time
            native.msg("ses_q", "later")                              # queued, not run in the background
            native.stop("ses_q")
        self.assertEqual(open(os.path.join(self.state, "native", "ses_q", "queue.jsonl")).read().strip(), json.dumps("later"))
        self.assertIsNone(victim.poll())                              # never signalled without proof
        self.assertEqual(self.calls(), [])
        self.assertTrue(json.load(open(os.path.join(self.state, "native", "ses_q", "state.json")))["pid"])   # and not cleared

    def test_a_message_to_a_step_whose_turn_has_not_begun_waits_for_that_turn(self):
        self.run_turn()                                               # the session exists and is idle: the step's next turn is starting
        before = len(self.calls())
        with mock.patch.dict(os.environ, {"DELEGATE_STATE": self.state, "DELEGATE_MSG_QUEUE": "1"}): native.msg("ses_a", "one more thing")
        self.assertEqual(len(self.calls()), before)                   # no turn of its own, which would lock the step out
        self.assertEqual(open(os.path.join(self.state, "native", "ses_a", "queue.jsonl")).read().strip(), json.dumps("one more thing"))
        self.run_turn()                                               # the step's turn runs, and the message right after it
        self.assertEqual(len(self.calls()), before + 2)

    def test_delegates_own_error_lines_use_the_key_message(self):
        self.run_turn(env={"DELEGATE_ENGINE_BIN": os.path.join(self.tmp, "nope")})
        last = [json.loads(l) for l in open(os.path.join(self.state, "native", "ses_a", "events.jsonl"))][-1]
        self.assertEqual(last["type"], "error"); self.assertIn("nope command", last["message"]); self.assertNotIn("error", last)
        with open(os.path.join(self.state, "native", "ses_a", "events.jsonl"), "a") as f:   # the older key is still read
            f.write(json.dumps({"type": "error", "error": "old style"}) + "\n")
        first = json.loads(self.native("messages", "ses_a").stdout)["data"][0]
        self.assertEqual(first["content"][0]["text"], "Could not start: old style")


class PluginOff(Fixture):
    """A delegated agent does not see Delegate itself: the plugin is switched off for that one run (Claude's `--settings` with
    `enabledPlugins`, passed through `--engine-arg`), under whatever id it is installed with. Found on a real Claude 2.1.348:
    that removes the plugin's tool server and skills from the init frame and nothing else."""
    def install(self, *ids):
        d = os.path.join(self.tmp, "claude-config", "plugins"); os.makedirs(d, exist_ok=True)
        json.dump({"version": 2, "plugins": {i: [{"scope": "user"}] for i in ids}}, open(os.path.join(d, "installed_plugins.json"), "w"))

    def test_the_installed_plugin_is_switched_off_for_every_tier_and_nothing_else_is(self):
        self.install("delegate@some-market", "other@market", "delegate-extras@market")
        for tier in ("ro", "sh", "rw"): self.run_turn(tier=tier, session="s_" + tier)
        for c in self.calls():
            self.assertEqual(c["engine_args"], ["--settings", json.dumps({"enabledPlugins": {"delegate@some-market": False}})])

    def test_the_plugin_name_comes_from_its_own_manifest(self):
        manifest = os.path.join(ROOT, ".claude-plugin", "plugin.json")
        name = json.load(open(manifest))["name"]
        self.install(name + "@wherever")
        self.run_turn()
        self.assertIn(name + "@wherever", json.loads(self.calls()[0]["engine_args"][1])["enabledPlugins"])

    def test_it_stays_loaded_when_the_agent_lists_delegate_among_its_tools(self):
        self.install("delegate@some-market"); self.add_agent("boss", "x", tools="delegate")
        self.run_turn(agent="boss")
        self.assertEqual(self.calls()[0]["engine_args"], [])

    def test_nothing_is_passed_when_the_plugin_is_not_installed(self):
        self.install("other@market")
        self.run_turn()
        self.assertEqual(self.calls()[0]["engine_args"], [])
        self.assertEqual(self.calls()[0]["deny"], ["mcp__plugin_delegate_delegate", "mcp__delegate"])   # the deny pairs stay either way


class Effort(Fixture):
    def test_the_effort_reaches_the_engine_only_when_it_is_set(self):
        self.run_turn(env={"DELEGATE_EFFORT": "xhigh"}, session="s_x"); self.run_turn(session="s_plain")
        self.assertEqual([c["engine_args"][:2] for c in self.calls()], [["--effort", "xhigh"], []])


class Routing(T.Base):
    """The real agents.sh with a stand-in opencode (tests/test_agents_sh.py) and the fake command. The engine is chosen with -E; a
    model name alone never picks the native route."""
    def setUp(self):
        super().setUp()
        self.state = os.path.join(self.tmp, "state"); self.elog = os.path.join(self.tmp, "engine.log")

    def go(self, model, engine=None, bin_=FAKE, extra=None, tier="rw", session="ses_r", agent=None):
        for f in (self.runargs, self.runcount, self.count):
            if os.path.exists(f): os.remove(f)
        env = dict(os.environ, PATH=self.bin + os.pathsep + os.environ.get("PATH", ""), DELEGATE_STATE=self.state, DELEGATE_PROJECT_DIR=self.tmp,
                   FAKE_SESSION_COUNT=self.count, FAKE_RUN_COUNT=self.runcount, FAKE_RUN_ARGS=self.runargs, FAKE_ENGINE_LOG=self.elog,
                   FAKE_SESSION_BEFORE=self.session(1000, "running"), FAKE_SESSION_AFTER=self.session(2000, "succeeded"),
                   FAKE_RUN_EXITS="0", DELEGATE_ENGINE_BIN=bin_, HOME=self.tmp, **(extra or {}))
        return subprocess.run(["bash", AGENTS, "run", "-m", model, *(["-E", engine] if engine is not None else []), "-t", tier, "-s", session, "-T", "t", "do it"],
                              capture_output=True, text=True, env=env, cwd=self.tmp, timeout=60)

    def native_calls(self):
        try: return [c for c in map(json.loads, open(self.elog)) if c["call"] == "run"]
        except OSError: return []

    def oc_model(self):
        try: return open(self.runargs).read().split(" -m ")[1].split()[0]
        except OSError: return None

    def chat(self, session="ses_r"):
        env = dict(os.environ, DELEGATE_STATE=self.state)
        return json.loads(subprocess.run([sys.executable, NATIVE, "messages", session], capture_output=True, text=True, env=env).stdout)["data"]

    def test_the_claude_code_engine_runs_through_the_command(self):
        r = self.go("opus", "claude-code")
        self.assertEqual(r.returncode, 0, r.stderr)
        (c,) = self.native_calls()
        self.assertEqual((c["opts"]["--model"], c["opts"]["--access"], c["prompt"].strip()), ("opus", "rw", "do it"))
        self.assertIsNone(self.oc_model())
        self.assertIn("model=claude/opus", r.stderr)

    def test_a_model_name_alone_never_goes_native_even_with_the_command_installed(self):
        for m in ("haiku", "sonnet", "opus", "fable"):
            r = self.go(m, session="ses_" + m)
            self.assertEqual((r.returncode, self.oc_model()), (0, "claude-code/" + m))
        self.assertEqual(self.native_calls(), [])

    def test_the_opencode_engine_and_other_models_stay_on_the_old_route(self):
        for m, eng, want in (("sonnet", "opencode", "claude-code/sonnet"), ("claude-code/opus", "", "claude-code/opus"), ("flash", "opencode", "openrouter/deepseek/deepseek-v4.1-flash")):
            r = self.go(m, eng)
            self.assertEqual((r.returncode, self.oc_model()), (0, want), m)
        self.assertEqual(self.native_calls(), [])

    def test_the_old_switch_variable_no_longer_exists(self):
        r = self.go("opus", "claude-code", extra={"DELEGATE_CLAUDE_VIA": "opencode"})
        self.assertEqual((r.returncode, len(self.native_calls())), (0, 1))

    def refused(self, r, line, session="ses_r"):
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("[agents] " + line, r.stderr.splitlines())
        self.assertEqual(self.native_calls(), []); self.assertIsNone(self.oc_model())   # nothing started anywhere
        data = self.chat(session)
        self.assertEqual(data[0]["content"][0]["text"], "Could not start: " + line)      # and the chat says the same
        self.assertEqual(data[1]["type"], "user")

    def test_refusal_unknown_engine(self):
        self.refused(self.go("opus", "turbo"), 'The engine "turbo" is not known. The engines are: OpenCode (opencode), Claude Code (claude-code) and Codex (codex).')

    def test_refusal_a_model_that_is_not_claude(self):
        self.refused(self.go("flash", "claude-code"), 'Claude Code only runs Claude models (haiku, sonnet, opus, fable); "flash" is not one. Pick a Claude model, or choose the OpenCode engine.')

    def test_refusal_the_command_is_missing_and_there_is_no_fallback(self):
        self.refused(self.go("opus", "claude-code", bin_=os.path.join(self.tmp, "absent")),
                     "Claude Code needs the absent command, and it was not found. Install it or set DELEGATE_ENGINE_BIN, or choose the OpenCode engine.")

    def test_refusal_the_command_does_not_offer_claude(self):
        line = "Claude Code is not available: qove-daemon is installed but does not offer Claude. Install or update Claude Code, or choose the OpenCode engine."
        line = line.replace("qove-daemon", "fake_engine.py")
        self.refused(self.go("opus", "claude-code", extra={"FAKE_NO_CLAUDE": "1"}), line)
        self.refused(self.go("opus", "claude-code", extra={"FAKE_OLD": "1"}, session="ses_old"), line, session="ses_old")

    def test_installed_is_decided_once_quickly_and_a_no_for_ten_minutes_at_most(self):
        self.go("sonnet", "claude-code", session="s1"); self.go("opus", "claude-code", session="s2"); self.go("haiku", "claude-code", session="s3")
        listed = [c for c in map(json.loads, open(self.elog)) if c["call"] == "list"]
        self.assertEqual(len(listed), 1); self.assertTrue(listed[0]["quick"])   # the quick list: it starts no engine
        os.remove(self.elog); os.remove(os.path.join(self.state, "native", "engine.ok"))   # a yes is kept until the command changes
        self.go("sonnet", "claude-code", extra={"FAKE_OLD": "1"}, session="s4"); self.go("sonnet", "claude-code", extra={"FAKE_OLD": "1"}, session="s5")
        old = time.time() - 700
        os.utime(os.path.join(self.state, "native", "engine.ok"), (old, old))   # the cached answer is older than ten minutes
        self.go("sonnet", "claude-code", extra={"FAKE_OLD": "1"}, session="s6")
        self.assertEqual(len([c for c in map(json.loads, open(self.elog)) if c["call"] == "list"]), 2)

    def test_a_refused_session_is_not_a_native_session_once_it_runs_on_opencode(self):
        self.refused(self.go("flash", "claude-code"), 'Claude Code only runs Claude models (haiku, sonnet, opus, fable); "flash" is not one. Pick a Claude model, or choose the OpenCode engine.')
        r = self.go("flash", "opencode")
        self.assertEqual((r.returncode, self.oc_model()), (0, "openrouter/deepseek/deepseek-v4.1-flash"))
        self.assertEqual(self.chat(), [])   # the refusal is not kept once a turn ran on opencode: its chat is opencode's again

    def test_an_engine_refusal_is_reported_before_a_used_up_budget(self):
        self.assertEqual(self.go("opus", "claude-code", session="ses_spent").returncode, 0)   # some use, so the limit below is reached
        budget = os.path.join(ROOT, "skills", "delegating-to-cheap-models", "budget.json")
        json.dump({"claude": {"window_tokens": 1}}, open(budget, "w")); self.addCleanup(lambda: os.path.exists(budget) and os.remove(budget))
        for r, line in ((self.go("opus", "turbo", session="s1"), 'The engine "turbo" is not known.'),
                        (self.go("flash", "claude-code", session="s2"), 'Claude Code only runs Claude models'),
                        (self.go("opus", "claude-code", bin_=os.path.join(self.tmp, "absent"), session="s3"), "Claude Code needs the absent command")):
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertIn("[agents] " + line, r.stderr); self.assertNotIn("[budget]", r.stderr)
        r = self.go("opus", "claude-code", session="s4")   # a pair that can run still meets the budget, as before
        self.assertEqual(r.returncode, 1); self.assertIn("[budget] not started", r.stderr)
        r = self.go("opus", "opencode", session="ses_spent")   # and so does a chat that stays on Claude Code
        self.assertIn("already runs on Claude Code", r.stderr); self.assertNotIn("[budget]", r.stderr)

    def test_a_refused_turn_leaves_an_opencode_chat_an_opencode_chat(self):
        import engine
        api, hist = os.path.join(self.tmp, "api-log"), {"data": [{"type": "assistant", "content": [{"type": "text", "text": "an opencode reply"}]}]}
        self.assertEqual((self.go("flash", "opencode", session="ses_h").returncode, self.oc_model()), (0, "openrouter/deepseek/deepseek-v4.1-flash"))
        line = 'Claude Code only runs Claude models (haiku, sonnet, opus, fable); "flash" is not one. Pick a Claude model, or choose the OpenCode engine.'
        r = self.go("flash", "claude-code", session="ses_h")
        self.assertEqual(r.returncode, 1); self.assertIn("[agents] " + line, r.stderr.splitlines())
        env = dict(os.environ, PATH=self.bin + os.pathsep + os.environ.get("PATH", ""), DELEGATE_STATE=self.state, FAKE_API_LOG=api,
                   DELEGATE_ENGINE_BIN=FAKE, FAKE_ENGINE_LOG=self.elog, FAKE_RUN_ARGS=self.runargs, FAKE_RUN_COUNT=self.runcount)
        for verb, extra in (("msg", ["more"]), ("stop", [])):
            self.assertEqual(subprocess.run(["bash", AGENTS, verb, "ses_h", *extra], capture_output=True, text=True, env=env, timeout=30).returncode, 0)
        calls = open(api).read()
        self.assertIn("POST /api/session/ses_h/prompt", calls); self.assertIn("POST /api/session/ses_h/interrupt", calls)   # still opencode's
        self.assertEqual(self.native_calls(), [])
        with mock.patch.dict(os.environ, {"DELEGATE_STATE": self.state}), mock.patch.object(engine, "_opencode_api", return_value=json.dumps(hist)):
            self.assertFalse(native.is_native("ses_h"))
            texts = [m["content"][0]["text"] for m in engine._messages("ses_h")]
        self.assertEqual(texts, ["Could not start: " + line, "do it", "an opencode reply"])   # the refusal shows, above the history

    def test_a_refusal_alone_shows_in_the_transcript_of_a_session_opencode_never_saw(self):
        import engine
        self.go("opus", "turbo", session="ses_new")
        with mock.patch.dict(os.environ, {"DELEGATE_STATE": self.state}), mock.patch.object(engine, "_opencode_api", return_value=""):
            texts = [m["content"][0]["text"] for m in engine._messages("ses_new")]
        self.assertEqual(texts[1], "do it"); self.assertTrue(texts[0].startswith("Could not start: The engine \"turbo\""))

    def test_a_chat_that_runs_on_claude_code_is_not_moved_to_opencode_in_silence(self):
        self.go("opus", "claude-code", session="ses_k")
        line = "This chat already runs on Claude Code, and its memory stays there. Start a new chat to use OpenCode."
        r = self.go("flash", "opencode", session="ses_k")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("[agents] " + line, r.stderr.splitlines())
        self.assertIsNone(self.oc_model())                       # opencode was not asked
        self.assertEqual(len(self.native_calls()), 1)            # and no second native turn
        self.assertEqual(self.chat("ses_k")[0]["content"][0]["text"], "Could not start: " + line)
        r = self.go("flash", None, session="ses_k")              # no engine named is the same as opencode
        self.assertEqual((r.returncode, self.oc_model()), (1, None))

    def test_stop_and_msg_go_to_native_for_a_native_session_and_to_opencode_otherwise(self):
        self.go("opus", "claude-code", session="ses_n")
        env = dict(os.environ, PATH=self.bin + os.pathsep + os.environ.get("PATH", ""), DELEGATE_STATE=self.state, FAKE_ENGINE_LOG=self.elog,
                   DELEGATE_ENGINE_BIN=FAKE, FAKE_RUN_ARGS=self.runargs)
        r = subprocess.run(["bash", AGENTS, "msg", "ses_n", "more please"], capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(wait_for(lambda: len(self.native_calls()) == 2))
        self.assertEqual(self.native_calls()[1]["prompt"].strip(), "more please")
        r = subprocess.run(["bash", AGENTS, "stop", "ses_n"], capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(self.runargs))   # opencode was not asked for either


if __name__ == "__main__":
    unittest.main()
