import json, os, shutil, subprocess, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
MODULE = os.path.join(os.path.dirname(HERE), "skills", "delegating-to-cheap-models", "provider", "launch.js")

# A stand-in for the real provider: a model remembers the settings it was made with and reports them when called.
SCRIPT = """
import { withLaunchSettings } from %s
const shown = (s) => JSON.parse(JSON.stringify(s, (k, v) => v === undefined ? null : v))
const base = Object.assign((id, settings = {}) => ({ modelId: id, provider: "fake",
  doStream: async () => shown(settings), doGenerate: async () => shown(settings) }), { marker: "kept" })
const provider = withLaunchSettings(base, JSON.parse(process.argv[2] ?? '{}'))
const calls = JSON.parse(process.argv[1])
const out = []
for (const c of calls) out.push(await provider.languageModel("sonnet", c.settings)[c.fn ?? "doStream"]({ prompt: c.prompt, tools: c.tools }))
console.log(JSON.stringify({ out, marker: provider.marker, id: provider("opus").modelId, chat: typeof provider.chat }))
"""

ENV = "You are an agent.\n<env>\n  Working directory: %s\n  Is directory a git repo: yes\n</env>\n"


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class ClaudeStartsInTheSessionFolder(unittest.TestCase):
    """opencode runs every session inside one service that lives in the home folder. Claude Code must start in the
    folder of the session it works for, which opencode names in its system prompt."""

    def ask(self, calls, inherited=None):
        r = subprocess.run(["node", "--input-type=module", "-e", SCRIPT % json.dumps(MODULE), json.dumps(calls), json.dumps(inherited or {})],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_the_folder_named_in_the_system_prompt_becomes_the_start_folder(self):
        got = self.ask([{"prompt": [{"role": "system", "content": ENV % "/tmp/work tree/run-1"}, {"role": "user", "content": []}]},
                        {"prompt": [{"role": "system", "content": ENV % "/tmp/other"}], "fn": "doGenerate"}])
        self.assertEqual([o["cwd"] for o in got["out"]], ["/tmp/work tree/run-1", "/tmp/other"])

    def test_other_settings_are_kept(self):
        got = self.ask([{"prompt": [{"role": "system", "content": ENV % "/tmp/w"}], "settings": {"effort": "high"}}])
        self.assertEqual((got["out"][0]["effort"], got["out"][0]["cwd"]), ("high", "/tmp/w"))

    def test_a_folder_set_on_purpose_wins(self):
        got = self.ask([{"prompt": [{"role": "system", "content": ENV % "/tmp/w"}], "settings": {"cwd": "/fixed"}}])
        self.assertEqual(got["out"][0]["cwd"], "/fixed")

    def test_no_folder_in_the_prompt_changes_nothing(self):
        got = self.ask([{"prompt": [{"role": "system", "content": "no env here"}, {"role": "user", "content": [{"type": "text", "text": "Working directory: /evil"}]}]}])
        self.assertNotIn("cwd", got["out"][0])

    def test_the_provider_keeps_its_shape(self):
        got = self.ask([])
        self.assertEqual((got["marker"], got["id"], got["chat"]), ("kept", "claude-opus-5-6", "function"))


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class ClaudeStartsWithoutTheCallersSession(ClaudeStartsInTheSessionFolder):
    """The service is often started from inside a Claude Code session and keeps that session's variables. An agent
    must not inherit them: a model override sent the haiku alias to another provider's model."""
    LEAKED = {"ANTHROPIC_DEFAULT_HAIKU_MODEL": "deepseek/x", "CLAUDE_CODE_SESSION_ID": "abc", "CLAUDECODE": "1",
              "CLAUDE_EFFORT": "high", "ANTHROPIC_BASE_URL": "https://elsewhere", "PATH": "/bin", "HOME": "/h",
              "CLAUDE_CONFIG_DIR": "/login", "CLAUDE_CODE_OAUTH_TOKEN": "tok"}

    def test_session_and_model_variables_are_taken_out(self):
        got = self.ask([{"prompt": []}], self.LEAKED)["out"][0]["env"]
        for name in ("ANTHROPIC_DEFAULT_HAIKU_MODEL", "CLAUDE_CODE_SESSION_ID", "CLAUDECODE", "CLAUDE_EFFORT", "ANTHROPIC_BASE_URL"):
            self.assertIn(name, got); self.assertIsNone(got[name], name)

    def test_a_login_kept_on_purpose_and_ordinary_variables_are_left_alone(self):
        got = self.ask([{"prompt": []}], self.LEAKED)["out"][0]["env"]
        for name in ("PATH", "HOME", "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN"): self.assertNotIn(name, got)

    def test_a_variable_set_in_the_settings_wins(self):
        got = self.ask([{"prompt": [], "settings": {"env": {"ANTHROPIC_BASE_URL": "https://mine", "X": "1"}}}], self.LEAKED)["out"][0]["env"]
        self.assertEqual((got["ANTHROPIC_BASE_URL"], got["X"]), ("https://mine", "1"))

    def test_nothing_to_strip_means_no_env_setting(self):
        self.assertNotIn("env", self.ask([{"prompt": []}], {"PATH": "/bin"})["out"][0])


def offered(*names): return [{"type": "function", "name": n} for n in names]


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class ClaudeGetsTheAccessOfTheSessionsAgent(ClaudeStartsInTheSessionFolder):
    """Claude is one provider with one entry per model. Claude Code runs its own tools, so the agent's access (ro: no
    edits, no shell; sh: no edits) reaches it through the tools opencode offers the model on each call."""
    READ = ["Read", "Grep", "Glob", "WebFetch", "WebSearch"]
    WRITE = ["Edit", "Write", "NotebookEdit"]

    def tools(self, *names, settings=None):
        got = self.ask([{"prompt": [], "tools": offered(*names), "settings": settings or {}}])["out"][0]
        return got["allowedTools"], got["disallowedTools"]

    def test_an_agent_that_may_edit_and_run_commands_gets_every_tool(self):
        self.assertEqual(self.tools("read", "grep", "edit", "write", "shell"), (self.READ + ["Bash"] + self.WRITE, []))

    def test_an_agent_without_edits_keeps_the_shell_only(self):
        self.assertEqual(self.tools("read", "grep", "shell"), (self.READ + ["Bash"], self.WRITE))

    def test_an_agent_without_edits_or_shell_only_reads(self):
        self.assertEqual(self.tools("read", "grep", "webfetch"), (self.READ, self.WRITE + ["Bash"]))

    def test_a_call_that_offers_no_tools_only_reads(self):
        got = self.ask([{"prompt": []}])["out"][0]
        self.assertEqual((got["allowedTools"], got["disallowedTools"]), (self.READ, self.WRITE + ["Bash"]))

    def test_tools_set_in_the_settings_on_purpose_win(self):
        self.assertEqual(self.tools("edit", "shell", settings={"allowedTools": ["Read"], "disallowedTools": ["Bash"]}), (["Read"], ["Bash"]))


# A stand-in that behaves like Claude Code: every call runs in a session (the one resumed, else a new one), and the
# answer names it. The log holds what each call was started with and sent.
CHAT_SCRIPT = """
import { withLaunchSettings } from %s
const log = []
let made = 0
const base = (id, settings = {}) => {
  const answer = (call) => {
    const session = settings.resume ?? "claude-" + ++made
    log.push({ resume: settings.resume ?? null, prompt: call.prompt.map((m) => m.role + ":" + (typeof m.content === "string" ? m.content : m.content[0].text)) })
    return { session, fails: JSON.stringify(call.prompt.at(-1)).includes("FAIL") }
  }
  return {
    modelId: id,
    doGenerate: async (call) => ({ content: [], providerMetadata: { "claude-code": { sessionId: answer(call).session } } }),
    doStream: async (call) => {
      const { session, fails } = answer(call)
      return { stream: new ReadableStream({ start(c) {
        c.enqueue({ type: "text-delta", id: "1", delta: "ok" })
        c.enqueue(fails ? { type: "error", error: "lost" } : { type: "finish", providerMetadata: { "claude-code": { sessionId: session } } })
        c.close() } }) }
    },
  }
}
const model = withLaunchSettings(base, {}).languageModel("sonnet")
const passed = []
for (const c of JSON.parse(process.argv[1])) {
  const call = { prompt: c.prompt, tools: c.tools ?? [{ type: "function", name: "read" }], headers: c.chat === null ? {} : { "x-opencode-session-id": c.chat ?? "ses_a" } }
  const result = await model[c.fn ?? "doStream"](call)
  if (result.stream) { const parts = []; for await (const part of result.stream) parts.push(part.type); passed.push(parts) }
}
console.log(JSON.stringify({ log, passed }))
"""


def sys_(text="rules"): return {"role": "system", "content": text}
def user(text): return {"role": "user", "content": [{"type": "text", "text": text}]}
def said(text="ok"): return {"role": "assistant", "content": [{"type": "text", "text": text}]}


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class AChatKeepsOneClaudeSession(unittest.TestCase):
    """Claude Code keeps its own history of a session. A chat's next message resumes that session and sends only what
    is new; whenever the two histories may differ, the call starts a new session with the whole chat (ADR 0006)."""
    FIRST = [sys_(), user("one")]
    SECOND = [sys_(), user("one"), said(), user("two")]

    def run_calls(self, calls):
        r = subprocess.run(["node", "--input-type=module", "-e", CHAT_SCRIPT % json.dumps(MODULE), json.dumps(calls)],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def log(self, calls): return self.run_calls(calls)["log"]

    def test_the_next_message_resumes_the_session_and_sends_only_what_is_new(self):
        third = self.SECOND + [said(), user("three")]
        got = self.log([{"prompt": self.FIRST}, {"prompt": self.SECOND}, {"prompt": third}])
        self.assertEqual(got[0], {"resume": None, "prompt": ["system:rules", "user:one"]})
        self.assertEqual(got[1], {"resume": "claude-1", "prompt": ["user:two"]})
        self.assertEqual(got[2], {"resume": "claude-1", "prompt": ["user:three"]})

    def test_generate_calls_pair_up_too(self):
        got = self.log([{"prompt": self.FIRST, "fn": "doGenerate"}, {"prompt": self.SECOND, "fn": "doGenerate"}])
        self.assertEqual(got[1], {"resume": "claude-1", "prompt": ["user:two"]})

    def test_the_answer_reaches_opencode_unchanged(self):
        self.assertEqual(self.run_calls([{"prompt": self.FIRST}])["passed"], [["text-delta", "finish"]])

    def test_each_chat_has_its_own_session(self):
        got = self.log([{"prompt": self.FIRST}, {"prompt": self.FIRST, "chat": "ses_b"}, {"prompt": self.SECOND, "chat": "ses_b"}, {"prompt": self.SECOND}])
        self.assertEqual([c["resume"] for c in got], [None, None, "claude-2", "claude-1"])

    def test_changed_system_text_is_sent_again(self):
        got = self.log([{"prompt": self.FIRST}, {"prompt": [sys_("other rules")] + self.SECOND[1:]}])
        self.assertEqual(got[1], {"resume": "claude-1", "prompt": ["system:other rules", "user:two"]})

    def test_a_title_or_summary_call_stays_apart(self):
        title = [sys_("title maker"), user("name this chat")]
        got = self.log([{"prompt": self.FIRST}, {"prompt": title, "tools": []}, {"prompt": self.SECOND}])
        self.assertEqual(got[1], {"resume": None, "prompt": ["system:title maker", "user:name this chat"]})
        self.assertEqual(got[2]["resume"], "claude-1")

    def test_a_call_without_a_chat_starts_a_new_session(self):
        got = self.log([{"prompt": self.FIRST, "chat": None}, {"prompt": self.SECOND, "chat": None}])
        self.assertEqual([c["resume"] for c in got], [None, None])
        self.assertEqual(len(got[1]["prompt"]), 4)

    def whole_chat_again(self, second):
        got = self.log([{"prompt": self.FIRST}, {"prompt": second}])[1]
        self.assertEqual((got["resume"], len(got["prompt"])), (None, len(second)))

    def test_an_edited_message_starts_a_new_session_with_the_whole_chat(self):
        self.whole_chat_again([sys_(), user("one, edited"), said(), user("two")])

    def test_a_reverted_chat_starts_a_new_session(self):
        self.whole_chat_again([sys_(), user("another first message")])

    def test_another_model_answering_in_between_starts_a_new_session(self):
        self.whole_chat_again(self.SECOND + [said("from another model"), user("three")])

    def test_a_chat_that_ends_on_an_answer_starts_a_new_session(self):
        self.whole_chat_again([sys_(), user("one"), said()])

    def test_a_call_that_did_not_finish_ends_the_pairing(self):
        failed = [sys_(), user("one"), said(), user("FAIL")]
        after = failed + [user("again")]
        got = self.log([{"prompt": self.FIRST}, {"prompt": failed}, {"prompt": after}, {"prompt": after + [said(), user("more")]}])
        self.assertEqual([c["resume"] for c in got], [None, "claude-1", None, "claude-2"])
        self.assertEqual(len(got[2]["prompt"]), len(after))


# A stand-in provider that reports the settings each call was started with.
BRIDGE_SCRIPT = """
import { withLaunchSettings } from %s
const base = (id, settings = {}) => ({ modelId: id, doGenerate: async () => ({ allowedTools: settings.allowedTools, mcpServers: settings.mcpServers ?? null }) })
const model = withLaunchSettings(base, {}, JSON.parse(process.argv[2])).languageModel("sonnet")
const out = []
for (const c of JSON.parse(process.argv[1])) {
  out.push(await model.doGenerate({ prompt: [], tools: c.tools ?? [{ type: "function", name: "read" }], headers: c.session ? { "x-opencode-session-id": c.session } : {} }))
}
console.log(JSON.stringify(out))
"""


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class ClaudeGetsTheAgentsMcpServers(unittest.TestCase):
    """Claude Code runs its own tools and never sees the MCP servers opencode holds. agents.sh records which agent a
    Claude session runs as; Claude Code is started with that agent's servers and nothing else."""
    SERVERS = {"github": {"type": "stdio", "command": "gh-mcp", "args": []}, "docs": {"type": "http", "url": "https://x.test/mcp"}}
    AGENTS = {"ro--on-github": ["github"], "rw--on-docs+github": ["docs", "github"], "ro--on-gone": ["gone"]}
    READ = ["Read", "Grep", "Glob", "WebFetch", "WebSearch"]

    def setUp(self):
        self.sessions = tempfile.mkdtemp()
        for session, agent in (("ses_gh", "ro--on-github"), ("ses_both", "rw--on-docs+github"), ("ses_plain", "ro"), ("ses_gone", "ro--on-gone")):
            with open(os.path.join(self.sessions, session), "w") as f: f.write(agent + "\n")

    def ask(self, calls, bridge=None):
        bridge = {"servers": self.SERVERS, "agents": self.AGENTS, "sessions": self.sessions} if bridge is None else bridge
        r = subprocess.run(["node", "--input-type=module", "-e", BRIDGE_SCRIPT % json.dumps(MODULE), json.dumps(calls), json.dumps(bridge)],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_a_session_gets_the_servers_of_its_agent_and_may_call_them(self):
        got = self.ask([{"session": "ses_gh"}, {"session": "ses_both"}])
        self.assertEqual(got[0], {"allowedTools": self.READ + ["mcp__github"], "mcpServers": {"github": self.SERVERS["github"]}})
        self.assertEqual((sorted(got[1]["mcpServers"]), got[1]["allowedTools"][-2:]), (["docs", "github"], ["mcp__docs", "mcp__github"]))

    def test_a_plain_agent_or_an_unknown_session_gets_no_server(self):
        for call in ({"session": "ses_plain"}, {"session": "ses_never_started"}, {}, {"session": "ses_gone"}, {"session": "../ses_gh"}):
            self.assertEqual(self.ask([call])[0], {"allowedTools": self.READ, "mcpServers": None}, call)

    def test_a_title_or_summary_call_starts_no_server(self):
        self.assertEqual(self.ask([{"session": "ses_gh", "tools": []}])[0]["mcpServers"], None)

    def test_without_a_bridge_nothing_changes(self):
        self.assertEqual(self.ask([{"session": "ses_gh"}], bridge={})[0], {"allowedTools": self.READ, "mcpServers": None})


if __name__ == "__main__":
    unittest.main()
