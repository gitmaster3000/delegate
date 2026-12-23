#!/usr/bin/env python3
"""Stand-in for `qove-daemon`, following the contract in docs/adr/0012: `runtime list -o json` and
`runtime run <provider> [options] [PROMPT_FILE]`. It prints exactly one JSON object as the last stdout line, exits 0/1/2,
ends on SIGTERM and appends contract events to --events. Every call is logged as one JSON line to $FAKE_ENGINE_LOG,
with the contents of the prompt, system and mcp files as they were at call time.
Knobs (environment): FAKE_TEXT (answer), FAKE_EXIT (1: the turn failed, 2: it could not start), FAKE_SLEEP (seconds the
turn takes; a SIGTERM during it is logged as `terminated`), FAKE_TOOLS (emit a tool_use and a tool_result), FAKE_OLD (`runtime list` without access_levels, as a daemon that cannot `run`), FAKE_NO_CLAUDE (no claude entry),
FAKE_LOST (the result says session_lost), FAKE_TOUCH (make a file and a folder in --dir), FAKE_ERROR (the error text of a failed turn),
FAKE_NO_CODEX (no codex entry). `codex` behaves as the real one does: the result's `text` is empty (the answer is only in the events)
and on --resume the token counts are the thread's running totals."""
import json, os, signal, sys, time

log = os.environ.get("FAKE_ENGINE_LOG") or os.devnull
args = sys.argv[1:]


def note(rec):
    with open(log, "a") as f: f.write(json.dumps(rec) + "\n")


if args[:2] == ["runtime", "list"]:
    note({"call": "list", "quick": "--quick" in args})
    levels = {"claude": ["ro", "sh", "rw"], "codex": ["rw"]}
    absent = [n for n, knob in (("claude", "FAKE_NO_CLAUDE"), ("codex", "FAKE_NO_CODEX")) if os.environ.get(knob)]
    more = lambda n: {} if "--quick" in args or n != "codex" else {"models": ["gpt-6.3-astra", "gpt-6-sol"]}
    print(json.dumps([{"name": n, **({} if os.environ.get("FAKE_OLD") else {"access_levels": lv}), **more(n)} for n, lv in levels.items() if n not in absent]))
    sys.exit(0)

assert args[:2] == ["runtime", "run"], args
provider, rest = args[2], args[3:]
opts, engine_args, prompt_file, i = {}, [], None, 0
flags, denied = {"--mcp-strict"}, []
while i < len(rest):
    a = rest[i]
    if a in flags: opts[a] = True; i += 1
    elif a == "--engine-arg": engine_args.append(rest[i + 1]); i += 2
    elif a == "--deny-tool": denied.append(rest[i + 1]); i += 2
    elif a.startswith("--"): opts[a] = rest[i + 1]; i += 2
    else: prompt_file = a; i += 1
read = lambda p: open(p).read() if p and os.path.exists(p) else None
prompt = read(prompt_file) if prompt_file and prompt_file != "-" else sys.stdin.read()
note({"call": "run", "argv": args, "provider": provider, "opts": opts, "engine_args": engine_args, "deny": denied, "prompt": prompt,
      "system": read(opts.get("--system-file")), "mcp": read(opts.get("--mcp-config")), "cwd": os.getcwd()})
if os.environ.get("FAKE_EXIT") == "2":
    print("claude is not installed.", file=sys.stderr); sys.exit(2)
events = opts.get("--events")
emit = lambda **e: open(events, "a").write(json.dumps({"ts": time.time(), **e}) + "\n") if events else None


def stop(*_):   # a stopped turn still prints its result: ok false, exit 1
    note({"call": "terminated"})
    print(json.dumps({"ok": False, "provider": provider, "model": opts.get("--model", ""), "session_id": opts.get("--resume", ""), "text": "",
                      "error": "The turn was stopped.", "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0,
                      "cost_usd": 0.0, "access": opts.get("--access", "rw"), "duration_ms": 1}))
    sys.exit(1)


signal.signal(signal.SIGTERM, stop); signal.signal(signal.SIGINT, stop)
sid = opts.get("--resume") or f"eng-{os.getpid()}"
emit(type="session", session_id=sid)
if os.environ.get("FAKE_TOOLS"):
    emit(type="tool_use", id="t1", tool="Bash", input={"command": "ls"}); emit(type="tool_result", id="t1", output="a.txt")
if os.environ.get("FAKE_TOUCH"):   # what a delegated agent does in the project: make a file and a folder
    open(os.path.join(opts.get("--dir", "."), "made.txt"), "w").close(); os.mkdir(os.path.join(opts.get("--dir", "."), "madedir"))
time.sleep(float(os.environ.get("FAKE_SLEEP", "0")))
fail = os.environ.get("FAKE_EXIT") == "1"
text = os.environ.get("FAKE_TEXT") or f"answer to: {prompt.strip()[:40]}"
model = "resolved-" + opts["--model"] if opts.get("--model") else "claude-default"   # the engine's own name for what was asked
if not fail: emit(type="text", text=text, model=model)
error = os.environ.get("FAKE_ERROR") or "boom"
codex, resumed = provider == "codex", bool(opts.get("--resume"))
emit(type="result", ok=not fail, text="" if fail or codex else text, error=error if fail else "")
usage = ({"input_tokens": 25 if resumed else 10, "output_tokens": 9 if resumed else 5, "cache_read_tokens": 0, "cache_write_tokens": 0, "cost_usd": 0.0} if codex
         else {"input_tokens": 10, "output_tokens": 5, "cache_read_tokens": 100, "cache_write_tokens": 20, "cost_usd": 0.5})
print(json.dumps({"ok": not fail, "provider": provider, "model": model, "session_id": sid, "text": "" if fail or codex else text,
                  "error": error if fail else "", "session_lost": bool(os.environ.get("FAKE_LOST")), **usage, "access": opts.get("--access", "rw"), "duration_ms": 7}))
sys.exit(1 if fail else 0)
