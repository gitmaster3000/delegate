"""bin/qove-daemon: one turn on Claude Code or Codex, and the quota reader, against stand-in programs. No sign-in, no network."""
import json, os, signal, subprocess, sys, tempfile, time, unittest

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import _env  # noqa: E402,F401
import fake_usage  # noqa: E402

DAEMON = os.path.join(os.path.dirname(HERE), "bin", "qove-daemon")
CLAUDE = r'''#!%s
import json, os, subprocess, sys, time
args, prompt, mode = sys.argv[1:], sys.stdin.read(), os.environ.get("FAKE_MODE", "ok")
with open(os.environ["FAKE_LOG"], "a") as f: f.write(json.dumps({"args": args, "prompt": prompt, "cwd": os.getcwd(), "env": dict(os.environ)}) + "\n")
def say(**o): print(json.dumps(o), flush=True)
resume = args[args.index("--resume") + 1] if "--resume" in args else ""
sid = resume or "new-session"
say(type="system", subtype="init", session_id=sid)
if mode in ("hang", "stubborn"):
    if mode == "stubborn":
        import signal; signal.signal(signal.SIGTERM, signal.SIG_IGN)
    child = subprocess.Popen(["sleep", "300"])
    with open(os.environ["FAKE_PIDS"] + ".tmp", "w") as f: f.write(f"{os.getpid()} {child.pid}")
    os.rename(os.environ["FAKE_PIDS"] + ".tmp", os.environ["FAKE_PIDS"])
    time.sleep(300)
if mode == "silent": sys.stderr.write("cannot reach the server"); sys.exit(3)
if mode == "lost" and resume:
    say(type="result", subtype="error_during_execution", is_error=True, result="No conversation found with session ID: " + resume, session_id=sid); sys.exit(1)
if mode == "fail":
    say(type="assistant", message={"model": "<synthetic>", "content": [{"type": "text", "text": "it broke"}]})
    say(type="result", subtype="success", is_error=True, result="it broke", session_id=sid); sys.exit(1)
if mode == "leftover": subprocess.Popen(["sleep", "30"])
print("not json", flush=True)
say(type="assistant", message={"model": "m-1", "content": [{"type": "text", "text": "looking"}, {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}]})
say(type="user", message={"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "a.txt"}]})
say(type="result", subtype="success", is_error=False, result="all done", session_id=sid, total_cost_usd=0.5,
    usage={"input_tokens": 10, "output_tokens": 20, "cache_read_input_tokens": 300, "cache_creation_input_tokens": 40},
    model_usage_since_last_result={"m-1": {"outputTokens": 20, "costUSD": 0.25}})
''' % sys.executable
CODEX = r'''#!%s
import json, os, sys
with open(os.environ["FAKE_LOG"], "a") as f: f.write(json.dumps({"args": sys.argv[1:], "prompt": sys.stdin.read(), "env": dict(os.environ)}) + "\n")
def say(**o): print(json.dumps(o), flush=True)
say(type="thread.started", thread_id="th-1")
say(type="item.started", item={"id": "i1", "type": "command_execution", "command": "ls"})
say(type="item.completed", item={"id": "i1", "type": "command_execution", "aggregated_output": "a.txt", "exit_code": 0})
say(type="error", message="reconnecting")
if os.environ.get("FAKE_MODE") == "fail": say(type="turn.failed", error={"message": "no credit"}); sys.exit(1)
say(type="item.completed", item={"id": "i2", "type": "agent_message", "text": "codex done"})
say(type="turn.completed", usage={"input_tokens": 7, "output_tokens": 3, "cached_input_tokens": 5})
''' % sys.executable


def alive(pid):
    try: os.kill(pid, 0); return True
    except ProcessLookupError: return False


def until(check, seconds=20):
    end = time.time() + seconds
    while time.time() < end:
        if check(): return True
        time.sleep(0.1)
    return False


class Case(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup); self.tmp = os.path.realpath(t.name)
        self.env = {**os.environ, "HOME": self.tmp, "DELEGATE_STATE": self.path("state"), "FAKE_LOG": self.path("log"), "FAKE_PIDS": self.path("pids"),
                    "QOVE_CLAUDE_PATH": self.program("claude", CLAUDE), "QOVE_CODEX_PATH": self.program("codex", CODEX)}
        for k in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"): self.env.pop(k, None)

    def path(self, *p): return os.path.join(self.tmp, *p)

    def write(self, name, text):
        with open(self.path(name), "w") as f: f.write(text)
        return self.path(name)

    def program(self, name, text):
        p = self.write(name, text); os.chmod(p, 0o755); return p

    def do(self, *args, stdin="go", **env):
        return subprocess.run([DAEMON, "runtime", *args], input=stdin, capture_output=True, text=True, env={**self.env, **env}, cwd=self.tmp, timeout=60)

    def answer(self, *args, code=0, **more):
        p = self.do(*args, **more)
        self.assertEqual(p.returncode, code, p.stderr); self.assertEqual(len(p.stdout.splitlines()), 1)
        return json.loads(p.stdout)

    def calls(self):
        with open(self.path("log")) as f: return [json.loads(x) for x in f]

    def value(self, args, flag): self.assertEqual(args.count(flag), 1); return args[args.index(flag) + 1]


class ClaudeTurn(Case):
    def test_one_json_line_with_this_turns_own_figures(self):
        r = self.answer("run", "claude", "--model", "haiku", self.write("p.md", "say hi"))
        self.assertGreaterEqual(r.pop("duration_ms"), 0)
        self.assertEqual(r, {"ok": True, "provider": "claude", "model": "m-1", "session_id": "new-session", "text": "all done", "error": "", "input_tokens": 10, "output_tokens": 20,
                             "cache_read_tokens": 300, "cache_write_tokens": 40, "cost_usd": 0.25, "session_lost": False, "access": "rw"})
        self.assertEqual(self.calls()[0]["prompt"], "say hi")

    def test_the_short_name_opus_is_the_newest_opus_and_a_full_name_stays(self):
        for m in ("opus", "claude-opus-5-5", "sonnet"): self.answer("run", "claude", "--model", m, self.write("p.md", "hi"))
        self.assertEqual([self.value(c["args"], "--model") for c in self.calls()], ["claude-opus-5-6", "claude-opus-5-5", "sonnet"])

    def test_the_prompt_is_not_on_the_command_line_and_may_be_long(self):
        long = "secret words " * 200_000
        self.answer("run", "claude", "-", stdin=long)
        call = self.calls()[0]
        self.assertEqual(call["prompt"], long); self.assertNotIn("secret", " ".join(call["args"]))

    def test_everything_asked_for_reaches_claude(self):
        os.mkdir(self.path("work"))
        self.answer("run", "claude", "--resume", "old", "--dir", self.path("work"), "--system-file", self.write("s", "Be brief."), "--mcp-config", self.write("m", '{"mcpServers": {}}'), "--mcp-strict",
                    "--engine-arg", "--effort", "--engine-arg", "low")
        c = self.calls()[0]; a = c["args"]
        self.assertEqual((self.value(a, "--resume"), self.value(a, "--append-system-prompt"), self.value(a, "--mcp-config")), ("old", "Be brief.", self.path("m")))
        self.assertIn("--strict-mcp-config", a); self.assertEqual(a[-2:], ["--effort", "low"]); self.assertEqual(c["cwd"], self.path("work"))
        self.assertEqual(c["env"]["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"], "1"); self.assertNotIn("PYTHONPATH", set(c["env"]) - set(os.environ))

    def test_access_limits_the_tools_and_denials_share_one_flag(self):
        for level in ("ro", "sh", "rw"): self.answer("run", "claude", "--access", level, "--deny-tool", "mcp__x")
        ro, sh, rw = (c["args"] for c in self.calls())
        self.assertEqual(self.value(ro, "--disallowedTools"), "Edit Write NotebookEdit Bash mcp__x")
        self.assertEqual(self.value(sh, "--disallowedTools"), "Edit Write NotebookEdit mcp__x")
        self.assertEqual(self.value(rw, "--disallowedTools"), "mcp__x"); self.assertNotIn("--tools", rw)
        self.assertNotIn("Bash", self.value(ro, "--tools").split(",")); self.assertIn("Bash", self.value(sh, "--tools").split(","))
        for a in (ro, sh): self.assertFalse({"Edit", "Write", "NotebookEdit", "Task", "Agent"} & set(self.value(a, "--tools").split(",")))

    def test_events_and_the_raw_log(self):
        for _ in range(2): self.answer("run", "claude", "--events", "ev", "--raw-log", "raw")
        with open(self.path("ev")) as f: rows = [json.loads(x) for x in f]
        self.assertEqual([r["type"] for r in rows], ["session", "text", "tool_use", "tool_result", "result"] * 2)
        self.assertEqual((rows[2]["tool"], rows[2]["input"], rows[2]["id"]), ("Bash", {"command": "ls"}, "t1"))
        self.assertEqual((rows[3]["output"], rows[3]["id"], rows[4]["text"]), ("a.txt", "t1", "all done"))
        with open(self.path("raw")) as f: self.assertEqual(f.read().count("not json"), 2)

    def test_a_failed_turn_says_why(self):
        r = self.answer("run", "claude", "--model", "haiku", code=1, FAKE_MODE="fail")
        self.assertEqual((r["ok"], r["error"], r["text"], r["model"]), (False, "it broke", "", "haiku"))
        self.assertIn("cannot reach the server", self.answer("run", "claude", code=1, FAKE_MODE="silent")["error"])

    def test_a_lost_session_starts_a_new_one_and_says_so(self):
        r = self.answer("run", "claude", "--resume", "gone", FAKE_MODE="lost")
        self.assertEqual((r["ok"], r["session_lost"], r["session_id"]), (True, True, "new-session"))

    def test_something_left_running_does_not_hold_the_turn(self):
        t = time.time(); self.assertTrue(self.answer("run", "claude", FAKE_MODE="leftover")["ok"]); self.assertLess(time.time() - t, 15)


class Refusals(Case):
    def refused(self, *args, says, **more):
        p = self.do(*args, **more)
        self.assertEqual((p.returncode, p.stdout), (2, "")); self.assertIn(says, p.stderr)

    def test_each_reason(self):
        self.refused("run", "nope", says="nope"); self.refused("run", "claude", "--access", "wide", says="wide")
        self.refused("run", "codex", "--access", "ro", says="ro"); self.refused("run", "codex", "--deny-tool", "X", says="deny")
        self.refused("run", "claude", stdin=" \n", says="empty"); self.refused("run", "claude", "missing.md", says="prompt")
        self.refused("run", "claude", "--dir", "nowhere", says="nowhere"); self.refused("run", "claude", "--mcp-config", self.write("bad", "{"), says="not valid JSON")
        self.refused("run", "claude", says="not installed", QOVE_CLAUDE_PATH=self.path("gone")); self.refused("usage", "claude", "--home", self.path("gone"), says="not a folder")
        self.assertFalse(os.path.exists(self.path("log")))

    def test_the_reason_is_in_the_events_too(self):
        self.refused("run", "nope", "--events", "ev", says="nope")
        with open(self.path("ev")) as f: row = json.loads(f.read())
        self.assertEqual(row["type"], "error"); self.assertIn("nope", row["message"])


class Stopping(Case):
    def start(self, mode, via=()):
        p = subprocess.Popen([*via, DAEMON, "runtime", "run", "claude"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env={**self.env, "FAKE_MODE": mode}, cwd=self.tmp)
        p.stdin.write("go"); p.stdin.close(); p.stdin = None
        self.assertTrue(until(lambda: os.path.exists(self.path("pids"))))
        with open(self.path("pids")) as f: pids = [int(x) for x in f.read().split()]
        self.addCleanup(lambda: [os.kill(x, signal.SIGKILL) for x in pids if alive(x)])
        return p, pids

    def test_a_stop_ends_everything_the_engine_started(self):
        for mode, sig in (("hang", signal.SIGTERM), ("hang", signal.SIGINT), ("stubborn", signal.SIGTERM)):
            with self.subTest(mode=mode, sig=sig):
                p, pids = self.start(mode); p.send_signal(sig); out, _ = p.communicate(timeout=20); os.remove(self.path("pids"))
                self.assertEqual((p.returncode, json.loads(out)["error"]), (1, "The turn was stopped."))
                self.assertTrue(until(lambda: not any(map(alive, pids)), 5))

    def test_the_engine_ends_when_the_caller_is_gone(self):
        caller = "import subprocess, sys, time; subprocess.Popen(sys.argv[1:], start_new_session=True); time.sleep(300)"
        p, pids = self.start("hang", (sys.executable, "-c", caller))
        p.kill(); p.communicate()
        self.assertTrue(until(lambda: not any(map(alive, pids))))


class CodexTurn(Case):
    def test_a_turn(self):
        r = self.answer("run", "codex", "--model", "m", "--resume", "th-0", "--system-file", self.write("s", "Be brief."), "--events", "ev")
        self.assertEqual((r["ok"], r["text"], r["error"], r["session_id"], r["input_tokens"], r["output_tokens"], r["model"]), (True, "codex done", "", "th-1", 7, 3, "m"))
        c = self.calls()[0]
        self.assertEqual((c["args"][:3], c["args"][-1], c["prompt"]), (["exec", "resume", "th-0"], "-", "Be brief.\n\n---\n\ngo"))
        with open(self.path("ev")) as f: rows = [json.loads(x) for x in f]
        self.assertEqual([x["type"] for x in rows], ["session", "tool_use", "tool_result", "text", "result"]); self.assertEqual(rows[2]["output"], "a.txt\n[exit 0]")

    def test_tool_servers_and_their_keys(self):
        m = self.write("m", json.dumps({"mcpServers": {"web": {"url": "https://x.test/mcp", "headers": {"Authorization": "Bearer hush"}}, "local": {"command": "run", "args": ["a b"], "env": {"K": "v"}}}}))
        self.answer("run", "codex", "--mcp-config", m)
        c = self.calls()[0]; line = " ".join(c["args"])
        self.assertIn('mcp_servers.local.args=["a b"]', line); self.assertIn('mcp_servers.web.env_http_headers={"Authorization" = "QOVE_MCP_WEB_AUTHORIZATION"}', line)
        self.assertNotIn("hush", line); self.assertEqual(c["env"]["QOVE_MCP_WEB_AUTHORIZATION"], "Bearer hush")

    def test_a_failure(self): self.assertEqual(self.answer("run", "codex", code=1, FAKE_MODE="fail")["error"], "no credit")


class Listing(Case):
    def test_quick_starts_nothing(self):
        rows = json.loads(self.do("list", "-o", "json", "--quick").stdout)
        self.assertEqual({r["provider"]: r["access_levels"] for r in rows}, {"claude": ["ro", "sh", "rw"], "codex": ["rw"]}); self.assertFalse(os.path.exists(self.path("log")))

    def test_codex_models_come_from_its_own_list(self):
        os.mkdir(self.path(".codex"))
        self.write(".codex/models_cache.json", json.dumps({"models": [{"slug": "b", "visibility": "list", "priority": 2}, {"slug": "a", "visibility": "list", "priority": 1}, {"slug": "h", "visibility": "hide"}]}))
        rows = {r["provider"]: r for r in json.loads(self.do("list", "-o", "json").stdout)}
        self.assertEqual(rows["codex"]["models"], ["a", "b"]); self.assertIn("haiku", rows["claude"]["models"])


class Quota(Case):
    def setUp(self):
        super().setUp()
        self.env.update(QOVE_CLAUDE_PATH=fake_usage.write_fake_claude(self.path("claude")), QOVE_CODEX_PATH=fake_usage.write_fake_codex(self.path("codex")))
        os.mkdir(self.path("h"))

    def read(self, who, mode="ok", code=0, **env): return self.answer("usage", who, "--home", self.path("h"), code=code, FAKE_MODE=mode, **env)

    def test_what_is_left(self):
        codex, claude = self.read("codex"), self.read("claude")
        self.assertEqual([(w["kind"], w["used_pct"]) for w in codex["windows"]], [("session", 32), ("week", 61)])
        self.assertEqual([(w["kind"], w["used_pct"]) for w in claude["windows"]], [("session", 35), ("week", 68), ("week_model", 80)])
        self.assertEqual((codex["login"], codex["plan"], codex["error"], claude["login"]), ("in", "plus", None, "in")); self.assertEqual(claude["windows"][2]["label"], "Fable")
        self.assertNotIn("test@example.com", json.dumps(claude)); self.assertEqual([w["used_pct"] for w in self.read("claude", "totals_only")["windows"]], [68])

    def test_plain_answers_that_are_not_failures(self):
        self.assertEqual([self.read(w, "out")["login"] for w in ("codex", "claude")], ["out", "out"]); self.assertEqual(self.read("codex", "api_key")["login"], "unsupported")
        self.assertEqual(self.read("claude", "unsupported_version")["error"], "claude_version_unsupported_for_usage_read"); self.assertEqual(self.read("codex", "no_windows")["windows"], [])

    def test_failures(self):
        for who, mode, error in (("codex", "bad_account", "identity_changed_mid_read"), ("codex", "workspace_mismatch", "workspace_account_mismatch"), ("codex", "fail", "initialize_failed"),
                                 ("claude", "fail", "auth_status_unparseable"), ("claude", "missing_account_key", "no_account_identifier"), ("claude", "config_mismatch", "config_directory_mismatch")):
            with self.subTest(who=who, mode=mode): self.assertEqual(self.read(who, mode, code=1)["error"], error)

    def test_the_default_folder(self): os.mkdir(self.path(".claude")); self.assertEqual(self.answer("usage", "claude")["home"], "~/.claude")


if __name__ == "__main__": unittest.main()
