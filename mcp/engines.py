"""The engines a delegated agent can run on, chosen next to its model (docs/adr/0012). One entry per engine, in plain words for
the dashboard; another engine is one more entry here plus its route in native.py. No engine is ever picked for the person: a
step, an agent or a task names it, and without a name it is `opencode`."""
import json, os, shutil, subprocess, time

DEFAULT = "opencode"
CLAUDE_MODELS = ("haiku", "sonnet", "opus", "fable")
# Codex takes any OpenAI model name; only the names that clearly belong elsewhere are refused (these, and `provider/model` ids)
NOT_CODEX = CLAUDE_MODELS + ("flash", "pro", "gemini", "haiku-api", "sonnet-api", "opus-api")
ENGINES = {
    "opencode": {"label": "OpenCode: light start", "short": "OpenCode", "claude_only": False, "provider": None,
                 "note": "Starts light. Runs cheap models, and Claude without your own plugins and skills."},
    "claude-code": {"label": "Claude Code: your own Claude setup (plugins, skills, subagents), heavier per turn", "short": "Claude Code",
                    "claude_only": True, "provider": "claude",
                    "note": "Runs Claude with your own setup: your plugins, skills, subagents and CLAUDE.md. Heavier on every turn."},
    "codex": {"label": "Codex: OpenAI's coding agent, your own Codex sign-in (runs with full access)", "short": "Codex", "claude_only": False,
              "provider": "codex", "note": "Codex runs with full access: it can edit files and run commands, also in a read-only step. Its own settings and tool servers load."},
}


BUNDLED = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin", "qove-daemon")   # daemon/, part of the plugin
_found = {}   # command path -> (when asked, the engines it found: {provider: where})


def command_name():
    """The command that runs Claude Code and Codex: the plugin's own `qove-daemon`, or the one DELEGATE_ENGINE_BIN names."""
    return os.environ.get("DELEGATE_ENGINE_BIN") or BUNDLED


def command():
    """The path of that command, None when it cannot be run."""
    return shutil.which(command_name())


def _installed():
    """The engines the command finds on this computer, {provider: path} (it starts none of them), asked once a minute at most."""
    path = command()
    if not path: return {}
    at, found = _found.get(path, (0, {}))
    if not at or time.time() - at > 60:
        try: rows = json.loads(subprocess.run([path, "runtime", "list", "-o", "json", "--quick"], capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL).stdout)
        except (OSError, ValueError, subprocess.SubprocessError): rows = []
        found = {r.get("provider") or r.get("name"): r.get("binary_path") or "" for r in rows if isinstance(r, dict)} if isinstance(rows, list) else {}
        _found[path] = (time.time(), found)
    return found


def daemon():
    """What the Settings page says about the command: {"path", "version", "bundled", "engines": [(label, where or "")]}."""
    path, have = command(), _installed()
    try: version = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL).stdout.strip() if path else ""
    except (OSError, subprocess.SubprocessError): version = ""
    return {"path": path or "", "version": version, "bundled": path == BUNDLED, "engines": [(v["short"], have.get(v["provider"], "")) for v in ENGINES.values() if v["provider"]]}


def offered():
    """The engines to show as choices: Claude Code and Codex only when they are installed."""
    have = _installed()
    return [k for k, v in ENGINES.items() if not v["provider"] or v["provider"] in have]


def offered_or_default(engine):
    return engine if engine in offered() else DEFAULT


def name_of(engine):
    """The engine a value means: the name as given, or the default when there is none."""
    return str(engine or "").strip() or DEFAULT


def short(engine):
    return ENGINES.get(name_of(engine), {}).get("short") or str(engine)


def is_claude_model(model):
    m = str(model or "").strip()
    return m in CLAUDE_MODELS or (m.startswith("claude-") and "/" not in m)


def unknown(engine):
    """A plain line when `engine` is not one of the engines, else ""."""
    e = name_of(engine)
    if e in ENGINES: return ""
    *first, last = (f"{v['short']} ({k})" for k, v in ENGINES.items())
    return f'The engine "{e}" is not known. The engines are: {", ".join(first)} and {last}.'


def refusal(engine, model):
    """Why this engine cannot run this model, as one plain line, or "": the engine is unknown, or a Claude-only engine was given a model
    that is not Claude. Whether the engine is installed is another question (native.py asks it, just before the turn)."""
    why = unknown(engine)
    if why: return why
    e = name_of(engine)
    if ENGINES[e]["claude_only"] and model and not is_claude_model(model):
        return (f'{ENGINES[e]["short"]} only runs Claude models ({", ".join(CLAUDE_MODELS)}); "{model}" is not one. '
                f'Pick a Claude model, or choose the {ENGINES[DEFAULT]["short"]} engine.')
    m = str(model or "").strip()
    if e == "codex" and m and (m in NOT_CODEX or "/" in m or m.startswith("claude-")):
        return f'Codex only runs OpenAI models; "{m}" is not one. Pick a Codex model (for example gpt-6.3-astra), or choose another engine.'
    return ""


def catalog(models, codex=()):
    """The engines to offer on a dashboard: [{"id", "label", "note", "models", ...}], each engine with the models it can run. `models` is every
    model the OpenCode engine offers, `codex` Codex's own list; `needs_model` says a step's own model will not do for that engine."""
    mine = {"claude-code": list(CLAUDE_MODELS), "codex": list(codex)}
    return [{"id": k, "label": v["label"], "short": v["short"], "note": v["note"], "claude_only": v["claude_only"],
             "needs_model": k == "codex", "models": mine.get(k, list(models))} for k, v in ENGINES.items() if k in offered()]
