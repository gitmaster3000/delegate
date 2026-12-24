---
name: delegate-workflows
description: Use when the user asks to run, start, watch, steer or check a delegate workflow (write-review-docs, write-review, document-review, draft-feedback, image-generate, game-asset, quick-task, quick-image or any saved workflow), or asks to hand code, review, docs or image work to the cheaper models through the delegate MCP. Covers starting runs, following them, talking to the running agent, and always giving the user the link to the local dashboard.
---

# Delegate workflows

Workflows are YAML files the user wrote. You run them through the `delegate` MCP tools. You never create, edit or pass workflow YAML through the MCP; edit a workflow file only if the user explicitly asks, as a normal file edit.

## Always give the user the link
The dashboard runs locally and shows every step, its log, cost, and a box to talk to the running agent. Its address is in `config.json` at the plugin root (`ui.host`, `ui.port`; below, `<ui>` is that base address, taken from the `ui` field of a tool result), and every `workflow_run`, `workflow_status` and `workflow_runs` result carries it in `ui` (a link straight to that run). Never invent or hard-code the port: use the `ui` field, or `python3 ${CLAUDE_PLUGIN_ROOT}/mcp/engine.py ui-url workflows <run_id>`.

Write links as markdown, one line, right after the run starts and again when it ends:

> Started **write-review-docs** (run `20261109-170027-deb8`). Watch it live: [open run](<ui>/#workflows/20261109-170027-deb8)

The dashboard also has: [Runs](<ui>/#workflows) (start, stop, resume; each run has a Chat tab with its agent's chat, where a message is sent and its reply appears), [Workflows](<ui>/#definitions) (the saved recipes), [Costs](<ui>/#runs), [Budgets](<ui>/#budgets). Use the host and port from the tool result, not these examples.

If `ui` is null the dashboard could not start: say so, and give the fix `agents.sh report`.

## Flow
1. `workflow_list`: pick the workflow whose description fits. Do not guess a name. If none fits, tell the user which one you would need; do not write one.
2. `workflow_run(workflow, vars, dir, title)`. `title` is the run's name in the runs pane: 3 to 6 plain words saying what it does ("Fix the login form", "Audit local project state"); always give one, and the same for `task_run`. `dir` is a git repo inside the project you are in; the run works in its own copy of that folder as it is now, uncommitted files included, so name files by their path inside the repo, never by an absolute path. Required vars (null default) must be filled; write the brief like a work order: files, behaviour, what not to touch, verify commands, "do not commit". For `write-review` and `write-review-docs` also put the verify commands in the `verify` var: the engine runs them before every review, which is cheaper than the reviewer running them. If it returns `started: false`, read `errors`, fix the vars, retry once.
3. Show the link at once (see above). Then keep doing your own work. To be told by itself, run `python3 <plugin>/mcp/engine.py watch` as a background monitor: one line for every run that ends, waits for a person, tries a step again or was started again after a crash. Do not poll: `workflow_wait(run_id)` returns when the next step ends or the run ends; `workflow_status` when the user asks.
4. When you need detail: `workflow_logs(run_id, since=<last seq>)` for events (levels: info, debug, error), `workflow_output(run_id, step)` for a step's full output, `workflow_transcript(run_id)` for what the running agent is saying.
5. To steer a running agent: `workflow_message(run_id, text)`, then read the reply with `workflow_transcript`. It goes to the step running now. Shell and diff steps have no agent.
6. `failed`, `stopped` or `crashed`: read `error` and the last error log lines, tell the user in one line, and offer `workflow_resume(run_id)` (passed steps are kept). Do not resume without saying why it broke.
   Resolve a run instead of starting a new one: `workflow_attention` lists the runs that need you with the call for each. A loop that used all its rounds: `workflow_restart(run_id, step=<writer step>, model=<a stronger model>, rounds=1, note=<what must change>)`, or `workflow_accept(run_id)` when the work is good enough. Wrong inputs: `workflow_restart(..., vars={...})`. To hold a run: `workflow_pause`. Resume goes on at the same round and step.
   A run that is `waiting` asks a person: show the person the question and the choices, and call `workflow_answer(run_id, signal)` only with their answer.
   An agent can ask too: `workflow_wait` returns `questions`, and the runs this chat started also post theirs here. Answer an agent from what the person already said or the project states, else ask the person; send it with `workflow_message(run_id, text, step=)`. It waits 30 minutes. Never pick a person step's choice yourself.
   After a batch of runs, read `workflow_stats`: a step whose model needs many rounds is on the wrong model.
7. `passed`: report the verdict or output in a few lines, the cost, and the link. For code workflows trust a PASS; open `diff.patch` only for risky areas (auth, deletes, money, data migrations).

## Rules
- Loops are capped at 3 rounds. If a loop gave up, say the reviewer was never satisfied and show the last findings.
- Heavy tests (Docker, real torrents, long suites) belong to the user: the brief says to skip them.
- A `parallel` step runs 2 to 8 agents at the same time; each is its own step named `<step>.<agent>` (`panel.ux`), so `workflow_message`, `workflow_output` and `workflow_restart` take that name.
- Triggers start runs by themselves (`trigger_list` shows them, `trigger_set(workflow, index, on)` switches one). They are off until switched on, and only on when the person asked; they fire only while the dashboard runs.
- A budget refusal shows in the log as `[budget] not started: ...`. Report it and point to the [Budgets](<ui>/#budgets) tab; do not work around it.
- Agents: a workflow step runs as a named agent (`agent_list`: planner, writer, reviewer, scout, and the person's own in `~/.local/state/delegate/agents/`), each with its instructions, model and permissions. A workflow is planned: do not swap models inside a run by hand. When a step's agent cannot do the job, `workflow_restart(run_id, step, agent=<a fitting agent>)`. An agent can be a folder `~/.local/state/delegate/agents/<name>/AGENT.md` with `skills/<skill>/SKILL.md`, `tools: [...]` and `memory: none|agent|project|both`; `agent_get` shows it with its memory, `agent_remember` adds a fact.
- Small or mechanical jobs (log tails, surveys, one-file edits): run `quick-task` with `task` (a full work order), `model` (default `flash`; `haiku` for trivial) and `tier` (`ro` default, `sh`, `rw`). No loop, one agent. `engine` (empty: OpenCode, a light start, every model; `claude-code`: Claude models only, loads the person's own Claude setup, heavier per turn; never pick it unless asked. `task_run`, a step's `agent:` and `workflow_restart` take it too). A pair the engine cannot run is refused with one plain line, never switched.
- Images cost money per generation: run `quick-image` (or `image-generate` when a critic should check them) once with one precise prompt.
- 3D assets: run `game-asset` with `asset` (its folder in the project), `look` (what it looks like) and `rules` (units, axes, sizes, mesh names, triangle budget). The run waits twice for the person: to pick one of three pictures, and to approve the model or say what to change; show them the question and the choices and answer with `workflow_answer` only with their words. After approval it writes a .blend and an FBX for Unreal into `<asset>/unreal/`.
- Need something the saved workflows cannot do: tell the user what is missing and suggest a workflow they can save; do not write one into the MCP.
- A workflow step starts a child run of its own: `workflow_status` gives you its `child_run`. Follow the child with that run id, and send `workflow_message` to the child run (not the parent) to talk to its agent.

## Branches

A top-level step normally runs, then the next one in the file does. A step can instead give a signal and let
`next:` send the run to a different step, by id, or end it. All of this is optional; a workflow that uses none
of it runs exactly as before.

```yaml
steps:
  - id: triage
    shell: |
      # ... decide ...
      echo "SIGNAL: fit"
    signals: [fit, "not a fit"]
    next: {fit: draft, "not a fit": decline}
  - id: decline
    shell: "echo 'not a fit, nothing to draft'"
  - id: draft
    agent: {model: flash, tier: rw}
    prompt: "draft it"
```

`signals` names the words a step may end with (default `done` and `failed`). A `shell` step chooses its word by
printing `SIGNAL: <word>` as the last line of its output; without that line it is `done` on exit code 0 and
`failed` otherwise. `next` maps a signal to the id of the step that runs next, or to `end` to stop the run there
as passed. A signal with no entry in `next` goes on to the following step in the file; `failed` with no entry
still fails the run, as it always did. A workflow step is free to jump backward too, for a retry or a short
loop of its own.

When the condition needs judgement instead of a shell test, use a decision step: one model call, no tools, whose
answer is exactly one of its `signals`. `given` is the text to judge and `model` is optional (the default task model).
A reply that is none of the words fails the step.

```yaml
  - id: triage
    decide: "Is this lead worth a quote?"
    given: "{{steps.read.output}}"
    signals: [yes please, not now]
    next: {yes please: quote, not now: end}
```

## Properties

A step can carry `tags: [outward, approval]` (any words). A top-level `properties:` list states what must
hold of every run, in words a property's text names: a step id, `id.signal` (what it ended with), or a tag as
`#tag`. Five kinds, each with an optional `name:`:

- `never: "#pays"` - it never happens, in any run.
- `only_after: {what: "#outward", first: "#approval"}` - `what` never happens unless `first` happened earlier.
- `at_most: {what: fix, times: 3}` - it happens at most this many times in a run.
- `eventually: report` - every run that ends passed has done it.
- `always_followed: {what: lead.fit, by: reply}` - every time `what` happens, `by` happens later, in every run
  that ends passed.

Example - nothing tagged `outward` goes out without something tagged `approval` happening first:

```yaml
steps:
  - id: approve
    shell: "..."
    tags: [approval]
  - id: send
    shell: "..."
    tags: [outward]
properties:
  - only_after: {what: "#outward", first: "#approval"}
    name: "nothing goes out without approval"
```

The engine proves every property over every path before the run starts; a workflow with a broken one is
refused both when it is saved and when it is started, with the run that breaks it. A project can also keep
house rules that apply to every workflow it starts there, whoever wrote it - the project's own
`.delegate/properties.yaml` and the machine's `~/.local/state/delegate/properties.yaml`, each the same shape as
a workflow's `properties:`. A run that breaks a house rule is refused at start even when its own properties all
hold.

Each property ends up one of three ways: **proven** (holds on every path), **broken** (with the run that
breaks it), or **cannot be shown** (a child workflow whose name is not fixed stood in the way - not an error,
just not proven).

## Several tasks: you plan, the wave runs them

For several related tasks (several files, a dependency between them, more than you want to watch one at a time),
you are the **architect**: you write the plan and the wave file, but you do not start, restart or merge the task
runs yourself — the **coordinator** (a Sonnet agent) does that, through the `wave` workflow.

1. Write the plan (what each task builds, its files, its checks, the order) and the wave file,
   `.delegate/waves/<name>.yaml`: `goal`, `done_when`, `tasks` (id, title, role, brief, files, verify,
   depends_on), `roles` (a saved workflow per role, e.g. `write-review`), and optionally `budget`, `parallel`,
   `setup`, `plan` (the document a brief points into). See `mcp/wave.py`'s `load` for every rule it is checked
   against, and the README's "Waves" section for a worked example.
2. `workflow_run("wave", {"wave": "<name>"}, dir)`. Show the link, then `workflow_wait(run_id)` until it ends —
   this one run carries out the whole wave: it starts the ready tasks in their own worktrees, merges and checks
   passed work on branch `wave/<name>`, and asks the coordinator only when a task did not end merged. You never
   call `workflow_run`, `workflow_restart` or git merge for a task yourself; the wave does.
3. Read the verdict, the first line of the output: `WAVE: DONE`, `WAVE: PARTLY DONE`, `WAVE: STOPPED (budget)` or
   `(time)`, `WAVE: FAILED (<reason>)`, or `WAVE: NEEDS ARCHITECT` with the question on the second line. Then read
   the report, `.delegate/waves/<name>.md` (goal, a line per task, the checks, the decisions taken, the numbers
   against the budget), and check the result yourself as you would any other run.
4. `WAVE: NEEDS ARCHITECT` is the coordinator telling you the plan itself is wrong, unclear, or two tasks
   contradict each other — not something it can decide. Answer the question by changing the plan document or the
   wave file, then start `wave` again with the same name: tasks already merged stay merged, and only what was not
   merged runs again.
5. Merging `wave/<name>` into the project's own branch is the person's decision, not yours: report the branch and
   let them say when.
