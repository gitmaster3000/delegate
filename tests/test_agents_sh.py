"""The real agents.sh run, with a stand-in opencode first on PATH: no network, no service, no budget.

The session, not `opencode run`'s exit code, decides whether a turn is done (ADR 0001, decision 5)."""
import json, os, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import _env  # noqa: E402  (never touch the real state folder)
AGENTS = os.path.join(ROOT, "skills", "delegating-to-cheap-models", "agents.sh")

FAKE_OPENCODE = r'''#!/bin/bash
# Stand-in opencode: `run` exits with the next FAKE_RUN_EXITS value and logs its argv; `api GET /api/session/<id>`
# answers FAKE_SESSION_BEFORE on its first call and FAKE_SESSION_AFTER afterwards.
sub="$1"; shift
case "$sub" in
  run)
    n=0; [ -f "$FAKE_RUN_COUNT" ] && n=$(cat "$FAKE_RUN_COUNT")
    n=$((n+1)); echo "$n" > "$FAKE_RUN_COUNT"
    echo "$n|$*" >> "$FAKE_RUN_ARGS"
    [ -n "${FAKE_ENV_LOG:-}" ] && env >> "$FAKE_ENV_LOG"
    [ -n "${FAKE_RUN_LOG:-}" ] && echo "$FAKE_RUN_LOG" >&2
    exits=($FAKE_RUN_EXITS); exit "${exits[$((n-1))]:-${exits[0]}}";;
  api)
    [ -n "${FAKE_API_LOG:-}" ] && echo "$*" >> "$FAKE_API_LOG"
    case "$2" in
      /api/session/active) echo '{"data":{}}';;
      /api/session/*/message) if [ -n "${FAKE_MESSAGES:-}" ]; then printf '%s' "$FAKE_MESSAGES"; else echo '{"data":[]}'; fi;;
      /api/session/*)
        n=0; [ -f "$FAKE_SESSION_COUNT" ] && n=$(cat "$FAKE_SESSION_COUNT")
        n=$((n+1)); echo "$n" > "$FAKE_SESSION_COUNT"
        if [ "$n" = 1 ]; then printf '%s' "$FAKE_SESSION_BEFORE"; else printf '%s' "$FAKE_SESSION_AFTER"; fi;;
      *) echo '{"data":{}}';;
    esac;;
  service) [ -n "${FAKE_ENV_LOG:-}" ] && env >> "$FAKE_ENV_LOG"; exit 0;;
  *) exit 0;;
esac
'''


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.bin = os.path.join(self.tmp, "bin"); os.makedirs(self.bin)
        with open(os.path.join(self.bin, "opencode"), "w") as f: f.write(FAKE_OPENCODE)
        os.chmod(os.path.join(self.bin, "opencode"), 0o755)
        self.count = os.path.join(self.tmp, "session-count")
        self.runcount = os.path.join(self.tmp, "run-count")
        self.runargs = os.path.join(self.tmp, "run-args")

    def session(self, updated, outcome):
        return json.dumps({"data": {"id": "ses_test", "model": {"providerID": "openrouter", "id": "m"}, "cost": 0.01,
                                    "outcome": outcome, "time": {"updated": updated},
                                    "tokens": {"input": 1, "output": 1, "cache": {"read": 1, "write": 0}}}})

    def run_agents(self, before, after, exits="1", log="", **extra):
        env = dict(os.environ, PATH=self.bin + os.pathsep + os.environ.get("PATH", ""),
                   DELEGATE_STATE=os.path.join(self.tmp, "state"), DELEGATE_PROJECT_DIR=self.tmp, AGENTS_RETRY_WAIT="0",
                   FAKE_SESSION_COUNT=self.count, FAKE_RUN_COUNT=self.runcount, FAKE_RUN_ARGS=self.runargs,
                   FAKE_SESSION_BEFORE=before, FAKE_SESSION_AFTER=after, FAKE_RUN_EXITS=exits, FAKE_RUN_LOG=log, **extra)
        return subprocess.run(["bash", AGENTS, "run", "-m", "flash", "-t", "ro", "-s", "ses_test", "-T", "t", "do it"],
                              capture_output=True, text=True, env=env, cwd=self.tmp, timeout=60)


class CallersSessionStaysOut(Base):
    """agents.sh is usually started from inside a Claude Code session. Neither the service it starts nor a run may
    inherit that session's variables (ADR 0002): they changed which model an alias meant."""

    def test_opencode_never_sees_the_callers_claude_or_anthropic_variables(self):
        log = os.path.join(self.tmp, "env-log")
        r = self.run_agents(self.session(1000, "running"), self.session(2000, "succeeded"), exits="0", FAKE_ENV_LOG=log,
                            ANTHROPIC_DEFAULT_HAIKU_MODEL="deepseek/x", CLAUDE_CODE_SESSION_ID="abc", CLAUDECODE="1",
                            CLAUDE_EFFORT="high", CLAUDE_CONFIG_DIR="/login", CLAUDE_CODE_OAUTH_TOKEN="tok")
        self.assertEqual(r.returncode, 0, r.stderr)
        seen = open(log).read()
        self.assertIn("FAKE_RUN_ARGS=", seen)                       # the log really holds opencode's environment
        for name in ("ANTHROPIC_DEFAULT_HAIKU_MODEL", "CLAUDE_CODE_SESSION_ID", "CLAUDECODE=", "CLAUDE_EFFORT"):
            self.assertNotIn(name, seen)
        self.assertIn("CLAUDE_CONFIG_DIR=/login", seen); self.assertIn("CLAUDE_CODE_OAUTH_TOKEN=tok", seen)   # a login kept on purpose


class ClaudeTierIsTheAgentNotTheModel(Base):
    """Claude is one opencode provider with one entry per model; the tier picks the agent, as for every other model."""

    def started_with(self, model, tier, agent=None):
        for f in (self.runargs, self.runcount, self.count):
            if os.path.exists(f): os.remove(f)
        env = dict(os.environ, PATH=self.bin + os.pathsep + os.environ.get("PATH", ""),
                   DELEGATE_STATE=os.path.join(self.tmp, "state"), DELEGATE_PROJECT_DIR=self.tmp, AGENTS_RETRY_WAIT="0",
                   FAKE_SESSION_COUNT=self.count, FAKE_RUN_COUNT=self.runcount, FAKE_RUN_ARGS=self.runargs,
                   FAKE_SESSION_BEFORE=self.session(1000, "running"), FAKE_SESSION_AFTER=self.session(2000, "succeeded"),
                   FAKE_RUN_EXITS="0", FAKE_RUN_LOG="")
        r = subprocess.run(["bash", AGENTS, "run", "-m", model, "-t", tier, *(["-a", agent] if agent else []), "-s", "ses_test", "-T", "t", "do it"],
                           capture_output=True, text=True, env=env, cwd=self.tmp, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        args = open(self.runargs).read().split()
        return args[args.index("-m") + 1], args[args.index("--agent") + 1]

    def test_a_claude_session_records_the_agent_it_runs_as(self):
        # Claude Code never sees opencode's permissions: the provider reads here which agent a session runs as
        noted = os.path.join(self.tmp, "state", "claude-sessions", "ses_test")
        self.started_with("sonnet", "ro")
        self.assertEqual(open(noted).read(), "ro\n")
        self.started_with("sonnet", "rw", agent="reviewer--on-browser_use")
        self.assertEqual(open(noted).read(), "reviewer--on-browser_use\n")
        os.remove(noted)
        self.started_with("flash", "ro")
        self.assertFalse(os.path.exists(noted))

    def test_every_tier_runs_the_same_claude_model_as_its_own_agent(self):
        self.assertEqual([self.started_with("sonnet", t) for t in ("rw", "sh", "ro")],
                         [("claude-code/sonnet", "build"), ("claude-code/sonnet", "sh"), ("claude-code/sonnet", "ro")])
        self.assertEqual(self.started_with("claude-haiku-5-5", "ro"), ("claude-code/haiku", "ro"))
        self.assertEqual(self.started_with("flash", "ro"), ("openrouter/deepseek/deepseek-v4.1-flash", "ro"))


class ResultFromSession(Base):
    def test_succeeded_and_newer_counts_as_done(self):
        r = self.run_agents(self.session(1000, "running"), self.session(2000, "succeeded"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("counted as done", r.stderr)
        self.assertIn("outcome=succeeded", r.stderr)               # session_report carries it

    def test_unchanged_session_does_not_pass(self):
        r = self.run_agents(self.session(1000, "succeeded"), self.session(1000, "succeeded"))
        self.assertEqual(r.returncode, 1, r.stderr)

    def test_failed_outcome_stays_failed(self):
        r = self.run_agents(self.session(1000, "running"), self.session(2000, "failed"))
        self.assertEqual(r.returncode, 1, r.stderr)

    def test_exit_zero_stays_zero(self):
        r = self.run_agents(self.session(1000, "running"), self.session(2000, "succeeded"), exits="0")
        self.assertEqual(r.returncode, 0, r.stderr)


class FinalAnswer(Base):
    def test_text_after_a_tool_call_starts_a_new_line(self):
        # a reviewer that says a sentence, calls a tool, then gives its verdict: the verdict starts a line
        msgs = json.dumps({"data": [{"type": "assistant", "content": [
            {"type": "text", "text": "Let me check:"}, {"type": "tool", "name": "bash"}, {"type": "text", "text": "VERDICT: PASS"}]}]})
        r = self.run_agents(self.session(1000, "running"), self.session(2000, "succeeded"), exits="0", FAKE_MESSAGES=msgs)
        self.assertEqual(r.stdout.strip().splitlines(), ["Let me check:", "VERDICT: PASS"])


class ConnectionLost(Base):
    def test_retry_in_the_same_session_continues_the_work(self):
        r = self.run_agents(self.session(1000, "running"), self.session(2000, "failed"), exits="1 0", log="ECONNRESET")
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(self.runargs) as f: args = f.read().splitlines()
        self.assertEqual(len(args), 2, args)                       # tried twice, no more
        self.assertIn("Continue from where you stopped.", args[1])  # the session had moved on

    def test_a_finished_turn_is_not_retried_because_a_tool_lost_its_connection(self):
        # the agent's own web fetch failed (ENOTFOUND in the log) but it went on and finished: done, and asked once
        r = self.run_agents(self.session(1000, "running"), self.session(2000, "succeeded"), exits="1 1", log="ENOTFOUND")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("counted as done", r.stderr)
        with open(self.runargs) as f: self.assertEqual(len(f.read().splitlines()), 1)

    def test_both_tries_lost_is_an_interruption(self):
        r = self.run_agents(self.session(1000, "running"), self.session(2000, "failed"), exits="1 1", log="ECONNRESET")
        self.assertNotEqual(r.returncode, 0)
        self.assertTrue(r.stderr.strip().splitlines()[-1].startswith("[agents] interrupted:"), r.stderr)


if __name__ == "__main__":
    unittest.main()
