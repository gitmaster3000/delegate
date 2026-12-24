#!/usr/bin/env python3
"""MCP server (stdio) for delegate workflows. The user writes workflows as YAML files; a model picks one by name, passes vars,
and polls status and logs. The model cannot create or change workflows through this server. Nothing here prints to stdout except the MCP protocol."""
import json, os, sys, time, traceback
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine
import engines
import questions
_engine = engine   # a tool with an `engine` argument reaches the module by this name
from mcp.server.fastmcp import FastMCP

log = engine.app_log()
engine.write_info()
try:   # the generated opencode config exists before any agent asks for it (a fresh install has none yet)
    import capabilities; capabilities.write_generated()
except Exception as _e:
    engine.app_log().error(f"could not write the generated opencode config: {_e}")

mcp = FastMCP("delegate", log_level="WARNING")  # its per-request INFO lines are noise on stderr
LEVELS = engine.LEVELS


_state = engine.run_state


def _brief(st):
    """State without the bulky parts, for the model."""
    def step(e):
        keep = {k: e[k] for k in ("id", "type", "status", "runs", "model", "tier", "agent", "iteration", "max", "cost_usd", "tokens", "duration_s", "error", "session", "stopped_on", "capabilities", "workflow", "child_run") if k in e}
        if e.get("steps"): keep["steps"] = [step(x) for x in e["steps"]]
        return keep
    out = {k: st.get(k) for k in ("run_id", "name", "kind", "task", "status", "current", "cost_usd", "tokens", "error", "dir", "capabilities", "parent")}
    if st.get("paused"): out["paused"] = True
    out["elapsed_s"] = round((st.get("ended") or time.time()) - st["started"], 1) if st.get("started") else None
    out["ui"] = engine.ui_url("workflows", st["run_id"])
    asked = questions.open_questions(st["run_id"], st) if st.get("run_id") else []
    if asked: out["questions"] = asked
    out["steps"] = [step(e) for e in st.get("steps", [])]
    if st.get("status") in ("passed", "failed", "stopped", "crashed"): out["output"] = st.get("output")
    return out


@mcp.tool()
def workflow_run(workflow: str, vars: dict | None = None, dir: str | None = None, capabilities: dict | None = None, title: str | None = None,
                 engine: str | None = None, model: str | None = None, group: str | None = None, callback: str | None = None) -> dict:
    """Start one of the user's saved workflows in the background and return its run_id at once. Poll workflow_status, read
    workflow_logs. `workflow` is a name from workflow_list; you cannot pass or change workflow YAML here (the user writes
    workflows; edit a file only when the user explicitly asks). `vars` fills the workflow's declared vars (see workflow_list,
    null default = required). `dir` is the folder agents work in: a git repo inside the project you are in. `capabilities`
    turns extras on for this run only, e.g. {"browser_use": "enabled"}; everything is off unless enabled, and enabling
    something that is not set up refuses the run. A browser run gets a Chrome window of its own with a fresh profile that
    is removed when the run ends; add "profile": "delegate:<name>" to use a kept profile that stays signed in between
    runs (one run at a time per name). `title` is a short name for the run, 3 to 6 words ("Fix the login form"), shown
    in the runs pane; give one. `engine` ("opencode", "claude-code" or "codex") and `model` are the default of the workflow's agent steps
    for this run only (they win over saved picks and filled-in models); a pair the engine cannot run refuses the run.
    `group` files the run under a heading in the Runs list. The run can ask you: a question of an agent, or a choice for the
    person, comes back from workflow_wait and workflow_status as `questions`, each with the call that answers it (`do`), and
    in Claude Code it is also posted into this chat. `callback` is for a program, not for you: an http address on this
    computer that gets every question as a POST."""
    return _engine.start_run(workflow, vars, dir, capabilities, title, engine=engine, model=model, group=group, callback=callback)


@mcp.tool()
def task_run(task: str, model: str | None = None, tier: str = "ro", capabilities: dict | None = None, dir: str | None = None, title: str | None = None, engine: str | None = None, group: str | None = None) -> dict:
    """Start a task: one agent doing one job given in plain words (no YAML, no workflow name). Pass the task text, the model, the `engine` ("opencode" by default: a light start, every model; "claude-code": Claude only (haiku, sonnet,
    opus, fable), loads the person's own Claude setup, heavier per turn; "codex": OpenAI models on the person's Codex sign-in, always
    with full access; a pair it cannot run is refused, never switched), the access level (`ro` read and search, `sh` also shell, `rw` also edit files in its own checkout) and `capabilities`,
    e.g. {"browser_use": "enabled"}; everything is off unless enabled (a browser task gets its own Chrome window and a
    fresh profile, and the window stays open as each turn left it until the task is dismissed, so one browser task at a
    time per folder; "profile": "delegate:<name>" keeps a signed-in profile between runs). `dir` is the folder the agent works in. Poll
    workflow_status, read the reply with workflow_transcript, and continue it later with workflow_message. `title` is a
    short name for the task, 3 to 6 words ("Audit local project state"), shown in the runs pane; give one. `group` files the task under a heading in the Runs list."""
    return _engine.start_task(task, model, tier, capabilities, dir, title, engine, group=group)


@mcp.tool()
def workflow_resume(run_id: str) -> dict:
    """Rerun a failed, stopped or crashed run from where it broke: steps that passed are kept, the rest run again."""
    return engine.resume_run(run_id)


@mcp.tool()
def workflow_status(run_id: str) -> dict:
    """Where a run is: status (running|passed|failed|stopped|crashed), the current step, every step's status with iteration
    counts, cost so far, and the final output once finished. Cheap: poll this, not the logs."""
    return _brief(_state(run_id))


@mcp.tool()
def workflow_logs(run_id: str, since: int = 0, level: str = "info", limit: int = 60) -> dict:
    """Events of a run in order. `since` is the last seq you saw (0 = from the start); pass the returned `next_since` next time.
    `level` is debug|info|warn|error and shows that level and above. Errors carry the message, step and exit code; shell and
    agent commands appear at debug."""
    r = engine.read_events(run_id, since, level, limit); r["status"] = _state(run_id).get("status"); return r


@mcp.tool()
def workflow_output(run_id: str, step: str | None = None, max_chars: int = 8000) -> dict:
    """Full output of a step's latest execution (default: the last step that ran), including stderr. Use when status shows a
    step failed or you need a reviewer's complete findings."""
    st = _state(run_id)
    flat = []
    def walk(items):
        for e in items:
            flat.append(e); walk(e.get("steps", []))
    walk(st.get("steps", []))
    ran = [e for e in flat if e.get("last_output_file")]
    e = next((x for x in flat if x["id"] == step), None) if step else (ran[-1] if ran else None)
    if not e or not e.get("last_output_file"): return {"error": f"no output for step '{step}'" if step else "no step has produced output yet"}
    text = open(e["last_output_file"]).read()
    return {"step": e["id"], "status": e["status"], "file": e["last_output_file"], "chars": len(text), "output": text[-max_chars:], "truncated": len(text) > max_chars}


@mcp.tool()
def workflow_message(run_id: str, text: str, step: str | None = None) -> dict:
    """Talk to the agent of the step that is running now (or of `step`): your text goes into that step's session, like the user
    typing in the chat. Use it to steer, correct or answer a running agent. Then read the reply with workflow_transcript.
    When an agent waits on a question (`questions`), your text is its answer: give it only what you know from the person or
    the project; when it is theirs to decide, ask them first.
    Refused for a finished run or a shell/diff step."""
    return engine.message_run(run_id, text, step)


@mcp.tool()
def workflow_transcript(run_id: str, step: str | None = None, last: int = 6) -> dict:
    """The latest messages of a step's agent (default: the running step, else the last agent step that ran): what it said and
    which tools it called. Read this to see what a running agent is doing or how it answered workflow_message."""
    return engine.transcript(run_id, step, last)


@mcp.tool()
def workflow_title(run_id: str, title: str) -> dict:
    """Give a run (a task or a workflow run) a title, or change it: 3 to 6 words that say what this run is about
    ("Fix the login form"). It names the run in the pane and the dashboard; the workflow keeps its own name.
    An empty title takes it off again."""
    return engine.set_title(run_id, title)


@mcp.tool()
def workflow_group(run_id: str, group: str) -> dict:
    """Put a run (a task or a workflow run) in a group, so the Runs list and the runs pane show it under that heading; a few
    plain words ("Billing"). An empty group takes it out. Only when the person asks for grouping."""
    return engine.set_group(run_id, group)


@mcp.tool()
def workflow_stop(run_id: str, step_only: bool = False) -> dict:
    """Stop a running workflow: ends the current step and interrupts its agent sessions. With `step_only` only the step
    running now is stopped and the run goes on with its next step (a loop with its next round)."""
    return engine.stop_step(run_id) if step_only else engine.stop_run(run_id)


@mcp.tool()
def workflow_pause(run_id: str, now: bool = False) -> dict:
    """Hold a running run: it ends after the step running now (status `stopped`, `paused: true` in workflow_status);
    workflow_resume goes on from there. `now=True` also ends the step running now at once; that step is redone."""
    return engine.pause_run(run_id, now)


@mcp.tool()
def workflow_answer(run_id: str, signal: str, note: str | None = None, by: str | None = None) -> dict:
    """Answer a run whose status is `waiting` for a person (see `waiting` in workflow_status: the question, what to show
    and the allowed `signals`). Call it only with the person's own words in the conversation, never on your own
    judgement: ask them, then give their choice as `signal` (one of `waiting.signals`), an optional `note` and who
    answered as `by`. The run goes on from that step."""
    return engine.answer_run(run_id, signal, note, by)


@mcp.tool()
def trigger_list() -> list:
    """Every trigger of every saved workflow, on or off: workflow, index (from 1), kind, text (when it fires), dir, on,
    last_run and refused (why the last start was refused, or null)."""
    return engine.list_triggers()


@mcp.tool()
def trigger_set(workflow: str, index: int, on: bool) -> dict:
    """Switch one trigger of a saved workflow on or off (`index` counts from 1, see trigger_list). A trigger that is on
    starts runs by itself and spends budget: switch one on only when the person asked for it."""
    return engine.set_trigger(workflow, index, on)


@mcp.tool()
def workflow_restart(run_id: str, step: str, model: str | None = None, note: str | None = None, rounds: int | None = None, vars: dict | None = None, agent: str | None = None, engine: str | None = None) -> dict:
    """Redo one step and everything after it; what ran before it is kept and the files stay as they are (stops the run
    first if it is still running, then resumes). Works on a running, failed, stopped or passed run. `model` gives that
    step another model from now on, `agent` switches it to another named agent (see agent_list; its own model and
    tier and engine, unless `model` is also given), `engine` ("opencode", "claude-code" or "codex") gives it another engine (refused when
    it cannot run the step's model), `note` is added to its next prompt only, `rounds` lets its loop run that many
    rounds from here, `vars` changes declared vars. Use it when a step's work was wrong, the wrong agent did it, or a
    loop ran out of rounds: say what should change, do not start a new run."""
    return _engine.restart_run(run_id, step, model, note, rounds, vars, agent, engine)


@mcp.tool()
def workflow_accept(run_id: str, loop: str | None = None) -> dict:
    """Accept a loop's work as good enough, whatever its reviewer said: the loop ends `passed` and the run goes on with
    the step after it. `loop` names it; omit it when the run has exactly one top-level loop that has not passed."""
    return engine.accept_loop(run_id, loop)


@mcp.tool()
def workflow_wait(run_id: str, timeout_s: int = 120) -> dict:
    """Wait for the next thing to happen in a run: returns as soon as a step ends, a loop starts a round, the run ends
    or pauses, an agent or a step asks something (`questions`, each with the call that answers it), or `timeout_s` passed. Gives `changed`, `status`, `current`, the new events and `in_step_s`. Use this
    instead of polling workflow_status."""
    import stats
    return stats.wait(run_id, timeout_s)


@mcp.tool()
def workflow_scorecard(run_id: str) -> dict:
    """One run in numbers: outcome (approved, accepted, not_approved, failed, stopped), time per step and per kind,
    tokens, dollars and plan share per model, rounds per loop, errors by kind, files and lines changed."""
    import stats
    return stats.scorecard(run_id)


@mcp.tool()
def workflow_stats(workflow: str | None = None, days: int | None = None, dir: str | None = None) -> dict:
    """How the workflows perform, from every recorded run (filter by workflow name, last `days`, or project folder
    `dir`): per workflow runs, share passed, share passed in round 1, median and 90th percentile minutes, share of
    time in runs that did not pass, minutes and dollars per passed run; per step and model turns, seconds per turn
    and pass share; the most frequent failures. Use it to judge a workflow or a model in a role, not single runs."""
    import stats
    return stats.stats(workflow, days, dir)


@mcp.tool()
def workflow_attention(hours: int = 24) -> list:
    """The runs that need you now, newest first, each with `why` and the call that resolves it (`do`): quiet running
    runs, loops that used all their rounds, time limits, provider limits, paused runs. Look here before starting new
    runs."""
    import stats
    return stats.attention(hours)


@mcp.tool()
def workflow_runs(limit: int = 10) -> list:
    """Recent runs, newest first: id, name, status, cost, current step."""
    return [{**{k: r[k] for k in ("run_id", "name", "status", "cost_usd", "current", "error", "dir")}, "ui": engine.ui_url("workflows", r["run_id"])} for r in engine.list_runs(limit)]


@mcp.tool()
def workflow_list() -> list:
    """The user's saved workflows: name, one-line description and the vars each takes (null = required)."""
    return engine.list_named()


@mcp.tool()
def workflow_get(name: str) -> str:
    """The YAML of a saved workflow, read-only: to see its steps, models and vars before running it."""
    return engine.load_named(name)


@mcp.tool()
def agent_list() -> dict:
    """The agents a workflow step can name (`agent: <name>`, or `agent: {name: ..., model: ...}` to override its
    model): name, description, model, engine (opencode, claude-code or codex), tier, source (shipped or yours), skills (names), tools and memory setting of
    each, plus its folder when it is a folder agent. `problems` lists any agent file or skill that could not be
    loaded and why, only when there are any."""
    agents = engine.load_agents()
    out = {"agents": [{"name": a["name"], "description": a["description"], "model": a["model"], "engine": a.get("engine") or engines.DEFAULT, "tier": a["tier"], "source": a["source"],
                        "skills": [s["name"] for s in a.get("skills") or []], "tools": a.get("tools") or [], "memory": a.get("memory", "none"),
                        "folder": a.get("folder")}
                       for a in sorted(agents.values(), key=lambda a: a["name"])]}
    problems = engine.agent_problems()
    if problems: out["problems"] = problems
    return out


@mcp.tool()
def agent_get(name: str, dir: str | None = None) -> dict:
    """One agent in full: description, model, tier, instructions, its skills (name, description), tools, memory
    setting and its memory texts (`memory_text`: {"agent", "project"}; project memory under `dir` when given).
    Refused in words for an unknown name."""
    return engine.agent_get(name, dir)


@mcp.tool()
def agent_remember(name: str, text: str, dir: str | None = None) -> dict:
    """Add one line to `name`'s memory yourself, as if it had ended a turn with a REMEMBER line: project memory
    under `dir` when given, else agent-wide. Skips a line that is already there. Refused in words for an unknown
    agent or empty text."""
    return engine.agent_remember(name, text, dir)


if __name__ == "__main__":
    try: mcp.run()
    except BaseException:
        log.error("mcp server crashed: " + traceback.format_exc()); raise
