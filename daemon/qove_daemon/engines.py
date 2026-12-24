"""The engines this command can start. An engine knows three things: where its program is, the command line for a turn, and how
to read the JSON lines the program prints. Another engine is one more class here and one more entry in ENGINES."""
import glob, json, os, re, shutil, subprocess


class Outcome:
    """What a turn came to, filled in while its lines are read."""
    def __init__(self):
        self.finished = self.ok = False
        self.text = self.error = self.model = self.session = ""
        self.cost = 0.0
        self.input = self.output = self.cache_read = self.cache_write = 0


class Engine:
    name = ""
    places = ()                  # where the program is often installed when it is not on the PATH
    access_levels = ("rw",)      # ro = read only, sh = also the shell, rw = also file edits
    can_deny_tools = False

    def find(self):
        """The program's path or None. Starts nothing."""
        named = os.environ.get(f"QOVE_{self.name.upper()}_PATH")
        if named: return shutil.which(os.path.expanduser(named))
        return shutil.which(self.name) or next(
            (p for place in self.places for p in sorted(glob.glob(os.path.expanduser(place)), reverse=True) if os.access(p, os.X_OK) and os.path.isfile(p)), None)

    def version(self, path):
        try: out = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError): return None
        return next(iter(out.stdout.strip().splitlines()), None) if out.returncode == 0 else None

    def models(self): return []
    def arguments(self, turn): raise NotImplementedError
    def prompt(self, turn): return turn.prompt      # sent on standard input: an argument has a length limit and shows in `ps`
    def environment(self, turn): return {}
    def read(self, line, out): raise NotImplementedError      # one JSON line: fill in `out`, return the events to show


class Claude(Engine):
    name = "claude"
    places = ("~/.local/bin/claude", "~/.claude/local/claude", "/opt/homebrew/bin/claude", "/usr/local/bin/claude", "~/.npm-global/bin/claude", "~/.volta/bin/claude")
    access_levels = ("ro", "sh", "rw")
    can_deny_tools = True
    READ = ("Read", "Grep", "Glob", "WebFetch", "WebSearch", "Skill", "ToolSearch", "TodoWrite", "TaskCreate", "TaskGet", "TaskList", "TaskUpdate")
    EDIT = ("Edit", "Write", "NotebookEdit")
    TOOLS = {"ro": READ, "sh": READ + ("Bash",)}            # the only built-in tools at that level; rw has them all
    DENIED = {"ro": EDIT + ("Bash",), "sh": EDIT, "rw": ()}
    NEWEST = {"opus": "claude-opus-5-6"}                     # Claude Code's own short name still means the Opus before it
    MAX_STEPS = "300"                                       # stops a turn that goes round in circles

    def models(self): return ["haiku", "sonnet", "opus", "fable"]

    def arguments(self, turn):
        a = ["-p", "--output-format", "stream-json", "--verbose", "--permission-mode", "bypassPermissions", "--max-turns", self.MAX_STEPS]
        if turn.model: a += ["--model", self.NEWEST.get(turn.model, turn.model)]
        if turn.resume: a += ["--resume", turn.resume]
        if turn.system: a += ["--append-system-prompt", turn.system]
        if turn.mcp_config: a += ["--mcp-config", turn.mcp_config]
        if turn.mcp_strict: a += ["--strict-mcp-config"]
        if turn.access in self.TOOLS: a += ["--tools", ",".join(self.TOOLS[turn.access])]
        denied = (*self.DENIED[turn.access], *turn.deny_tools)
        if denied: a += ["--disallowedTools", " ".join(denied)]
        return a + list(turn.engine_args)

    def environment(self, turn):
        # `claude -p` ends with its answer, and anything it left in the background dies with it: such work waits instead
        return {"CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": os.environ.get("CLAUDE_CODE_DISABLE_BACKGROUND_TASKS", "1")}

    def read(self, line, out):
        kind = line.get("type")
        out.session = line.get("session_id") or out.session
        if kind == "result": self._result(line, out)
        if kind not in ("assistant", "user"): return []
        message, events = line.get("message") or {}, []
        blocks = message.get("content")
        for b in blocks if isinstance(blocks, list) else []:
            if b.get("type") == "text" and kind == "assistant":
                out.model = message.get("model") or out.model
                events.append({"type": "text", "text": b.get("text", ""), "model": message.get("model", "")})
            elif b.get("type") == "tool_use":
                events.append({"type": "tool_use", "tool": b.get("name", ""), "input": b.get("input"), "id": b.get("id", "")})
            elif b.get("type") == "tool_result":
                said = b.get("content", "")
                events.append({"type": "tool_result", "tool": b.get("tool_use_id", ""), "output": said if isinstance(said, str) else json.dumps(said), "id": b.get("tool_use_id", "")})
        return events

    def _result(self, line, out):
        out.finished = True
        out.ok = line.get("subtype") == "success" and not line.get("is_error")
        said = line.get("result") or ""
        out.text = said if out.ok else ""
        out.error = "" if out.ok else str(line.get("error") or said or f"Claude ended early: {line.get('subtype') or 'no reason given'}")
        used = line.get("usage") or {}
        out.input, out.output = used.get("input_tokens") or 0, used.get("output_tokens") or 0
        out.cache_read, out.cache_write = used.get("cache_read_input_tokens") or 0, used.get("cache_creation_input_tokens") or 0
        # a resumed session reports its running total as the cost; the figures since the last result are this turn's own
        own = line.get("model_usage_since_last_result") or {}
        out.cost = sum((m or {}).get("costUSD") or 0 for m in own.values()) if own else line.get("total_cost_usd") or 0.0
        by_model = own or line.get("modelUsage") or {}
        if by_model: out.model = max(by_model, key=lambda m: (by_model[m] or {}).get("outputTokens") or 0)


class Codex(Engine):
    name = "codex"
    places = ("~/.local/bin/codex", "~/.codex/bin/codex", "/opt/homebrew/bin/codex", "/usr/local/bin/codex", "~/.npm-global/bin/codex", "~/.volta/bin/codex")

    def models(self):
        """The models of the signed-in account, from the list Codex keeps for its own picker."""
        try: listed = json.load(open(os.path.join(os.path.expanduser(os.environ.get("CODEX_HOME") or "~/.codex"), "models_cache.json")))["models"]
        except (OSError, ValueError, KeyError, TypeError): return []
        shown = [m for m in listed if isinstance(m, dict) and m.get("slug") and m.get("visibility") == "list"]
        return list(dict.fromkeys(m["slug"] for m in sorted(shown, key=lambda m: m.get("priority", 1_000_000))))

    def arguments(self, turn):
        a = ["exec"] + (["resume", turn.resume] if turn.resume else [])
        a += ["--json", "--skip-git-repo-check", "--dangerously-bypass-approvals-and-sandbox"]
        if turn.model: a += ["-m", turn.model]
        for name, server in sorted(self._servers(turn).items()):
            for key, value in self._settings(name, server).items(): a += ["-c", f"mcp_servers.{name}.{key}={value}"]
        return a + list(turn.engine_args) + ["-"]

    def prompt(self, turn):     # Codex has no switch for extra instructions
        return f"{turn.system}\n\n---\n\n{turn.prompt}" if turn.system else turn.prompt

    def environment(self, turn):
        return {self._header(name, h): str(v) for name, s in self._servers(turn).items() if s.get("url") for h, v in (s.get("headers") or {}).items()}

    @staticmethod
    def _servers(turn):
        if not turn.mcp_config: return {}
        with open(turn.mcp_config, encoding="utf-8") as f: servers = json.load(f).get("mcpServers") or {}
        return {k: v for k, v in servers.items() if isinstance(v, dict)}

    @staticmethod
    def _header(server, header): return "QOVE_MCP_" + re.sub(r"\W+", "_", f"{server}_{header}").upper()

    def _settings(self, name, server):
        """One tool server as Codex settings (TOML values). Header values, often keys, go by variable name, never on the command line."""
        table = lambda d: "{" + ", ".join(f"{json.dumps(str(k))} = {json.dumps(str(v))}" for k, v in d.items()) + "}"  # noqa: E731
        if server.get("url"):
            headers = {h: self._header(name, h) for h in server.get("headers") or {}}
            return {"url": json.dumps(server["url"]), **({"env_http_headers": table(headers)} if headers else {})}
        got = {"command": json.dumps(server.get("command", ""))}
        if server.get("args"): got["args"] = json.dumps([str(a) for a in server["args"]])
        if server.get("env"): got["env"] = table(server["env"])
        return got

    def read(self, line, out):
        kind, item = line.get("type"), line.get("item") or {}
        if kind == "thread.started": out.session = line.get("thread_id") or out.session
        elif kind == "turn.completed":
            used = line.get("usage") or {}
            out.finished = out.ok = True
            out.error, out.input, out.output = "", used.get("input_tokens") or 0, used.get("output_tokens") or 0
        elif kind == "turn.failed":
            out.finished, out.ok = True, False
            out.error = (line.get("error") or {}).get("message") or out.error or "Codex could not finish the turn."
        elif kind == "error": out.error = line.get("message") or "Codex reported an error."      # it may still recover and finish
        elif kind in ("item.started", "item.completed"): return self._item(item, kind == "item.completed", out)
        return []

    @staticmethod
    def _item(item, done, out):
        kind = item.get("type")
        if kind == "agent_message" and done:
            out.text = item.get("text", "")
            return [{"type": "text", "text": out.text, "model": ""}]
        if kind != "command_execution": return []
        if not done: return [{"type": "tool_use", "tool": kind, "input": item.get("command", ""), "id": item.get("id", "")}]
        said = item.get("aggregated_output") or ""
        if item.get("exit_code") is not None: said = f"{said}\n[exit {item['exit_code']}]".lstrip("\n")
        return [{"type": "tool_result", "tool": kind, "output": said, "id": item.get("id", "")}]


ENGINES = {e.name: e for e in (Claude(), Codex())}
