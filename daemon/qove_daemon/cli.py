"""The command line. One JSON line on standard output is the answer; a plain sentence on standard error says why there is none.
Exit codes: 0 it worked, 1 it ran and failed, 2 it could not start."""
import argparse, asyncio, json, os, sys, time

from . import __version__
from .engines import ENGINES
from .turn import Runner, Turn
from .usage import FAILURES, read_usage

VALUES = ("--engine-arg", "--deny-tool")       # their values may start with a dash


class CannotStart(Exception): pass


def _text(path, what):
    try:
        with open(path, encoding="utf-8") as f: return f.read()
    except (OSError, UnicodeDecodeError) as e: raise CannotStart(f"Could not read the {what} file {path}: {getattr(e, 'strerror', None) or e}.")


def _engine(name):
    if name not in ENGINES: raise CannotStart(f"Unknown engine '{name}'. Supported: {', '.join(ENGINES)}.")
    path = ENGINES[name].find()
    if not path: raise CannotStart(f"The {name} engine is not installed on this computer.")
    return ENGINES[name], path


def _print(obj):
    try: print(json.dumps(obj), flush=True)
    except OSError: pass        # nobody is left to read it


def listing(a):
    rows = []
    for e in ENGINES.values():
        path = e.find()
        if not path: continue
        row = {"provider": e.name, "binary_path": path, "access_levels": list(e.access_levels)}
        rows.append(row if a.quick else {**row, "version": e.version(path), "models": e.models()})
    if a.output == "json" or a.quick: print(json.dumps(rows, indent=2))
    else: print("\n".join(f"{r['provider']:<8} {r['version'] or '?':<28} {r['binary_path']}" for r in rows) or "No engine found. Install Claude Code or Codex first.")
    return 0


def _turn(a):
    """The engine, its path and the turn the command line asks for; CannotStart says what is wrong with it."""
    engine, path = _engine(a.provider)
    if a.access not in ("ro", "sh", "rw"): raise CannotStart(f"Unknown access level '{a.access}'. Use ro, sh or rw.")
    if a.access not in engine.access_levels: raise CannotStart(f"The {engine.name} engine cannot enforce access level '{a.access}' (it supports: {', '.join(engine.access_levels)}), so it was not started.")
    if a.deny_tool and not engine.can_deny_tools: raise CannotStart(f"The {engine.name} engine cannot deny single tools, so it was not started.")
    folder = os.path.abspath(a.dir or os.getcwd())
    if not os.path.isdir(folder): raise CannotStart(f"The folder {folder} does not exist.")
    prompt = _text(a.prompt_file, "prompt") if a.prompt_file != "-" else sys.stdin.read()
    if not prompt.strip(): raise CannotStart("The prompt is empty, so there is nothing to run.")
    if a.mcp_config:
        try: valid = isinstance(json.loads(_text(a.mcp_config, "tool server")), dict)
        except ValueError: valid = False
        if not valid: raise CannotStart(f"The tool server file {a.mcp_config} is not valid JSON.")
    return engine, path, Turn(prompt=prompt, folder=folder, model=a.model, resume=a.resume, access=a.access, system=_text(a.system_file, "system prompt") if a.system_file else "",
                              mcp_config=os.path.abspath(a.mcp_config) if a.mcp_config else "", mcp_strict=a.mcp_strict, engine_args=tuple(a.engine_arg), deny_tools=tuple(a.deny_tool))


def run(a):
    started = time.monotonic()

    def event(e):
        if not a.events: return
        with open(a.events, "a", encoding="utf-8") as f: f.write(json.dumps({"ts": time.time(), **e}) + "\n")

    try:
        engine, path, turn = _turn(a)
        try: out, lost = Runner(engine, path, event, a.raw_log).run(turn)
        except OSError as e: raise CannotStart(f"The {engine.name} engine could not be started: {e.strerror or e}.")
    except CannotStart as e:
        try: event({"type": "error", "message": str(e)})       # a chat that follows the events shows the reason too
        except OSError: pass
        raise
    event({"type": "result", "ok": out.ok, "text": out.text if out.ok else "", "error": out.error})
    _print({"ok": out.ok, "provider": engine.name, "model": a.model if out.model in ("", "<synthetic>") else out.model, "session_id": out.session,
            "text": out.text if out.ok else "", "error": out.error, "input_tokens": out.input, "output_tokens": out.output,
            "cache_read_tokens": out.cache_read, "cache_write_tokens": out.cache_write, "cost_usd": out.cost, "session_lost": lost,
            "access": a.access, "duration_ms": int((time.monotonic() - started) * 1000)})
    return 0 if out.ok else 1


def usage(a):
    _, path = _engine(a.provider)
    if a.home and not os.path.isdir(os.path.expanduser(a.home)): raise CannotStart(f"The --home path '{a.home}' is not a folder.")
    got = asyncio.run(read_usage(a.provider, path, a.home))
    _print(got.to_json())
    return 1 if got.error and (got.login == "unknown" or got.error in FAILURES) else 0


def parser():
    top = argparse.ArgumentParser(prog="qove-daemon", description="Run one turn on Claude Code or Codex under your own sign-in, and read what is left of your plan.", allow_abbrev=False)
    top.add_argument("-V", "--version", action="version", version=f"qove-daemon {__version__}")
    verbs = top.add_subparsers(dest="group", required=True).add_parser("runtime", help="the engines on this computer").add_subparsers(dest="verb", required=True)
    p = verbs.add_parser("list", help="the engines found on this computer", allow_abbrev=False)
    p.add_argument("-o", "--output", choices=("table", "json"), default="table")
    p.add_argument("--quick", action="store_true", help="JSON, and only look for the programs; starts no engine")
    p.set_defaults(do=listing)
    p = verbs.add_parser("run", help="run one turn and print one JSON line", allow_abbrev=False)
    p.add_argument("provider", help="claude or codex")
    p.add_argument("prompt_file", nargs="?", default="-", help="file with the prompt; standard input when missing or '-'")
    p.add_argument("--model", default="", help="passed to the engine as given; empty is its own default")
    p.add_argument("--dir", default="", help="folder the engine works in (default: this one)")
    p.add_argument("--resume", default="", help="engine session id to continue")
    p.add_argument("--access", default="rw", help="ro = reads only, sh = also the shell, rw = also file edits (default)")
    p.add_argument("--system-file", default="", help="extra instructions for the engine")
    p.add_argument("--mcp-config", default="", help='JSON file {"mcpServers": {...}} of tool servers for this turn')
    p.add_argument("--mcp-strict", action="store_true", help="use only the servers in --mcp-config")
    p.add_argument("--engine-arg", action="append", default=[], help="repeatable; added to the engine's own command line")
    p.add_argument("--deny-tool", action="append", default=[], help="repeatable; a tool the engine may not use")
    p.add_argument("--events", default="", help="file that gets one JSON line for each event")
    p.add_argument("--raw-log", default="", help="file that gets everything the engine prints")
    p.set_defaults(do=run)
    p = verbs.add_parser("usage", help="what is left of a subscription, as one JSON line", allow_abbrev=False)
    p.add_argument("provider", help="claude or codex")
    p.add_argument("--home", default=None, help="the engine's settings folder (default: its own)")
    p.set_defaults(do=usage)
    return top


def main(argv=None):
    given, args = list(sys.argv[1:] if argv is None else argv), []
    while given:
        word = given.pop(0)
        args.append(f"{word}={given.pop(0)}" if word in VALUES and given else word)
    a = parser().parse_args(args)
    try: return a.do(a)
    except CannotStart as e:
        print(e, file=sys.stderr); return 2
