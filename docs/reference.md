# Delegate: reference

The details behind the [user guide](guide.md).

## Settings (dashboard > Settings)

Everything you can change lives on the dashboard's **Settings** page, saved in `~/.local/state/delegate/capabilities.json` so an update never resets it:

- **Preferences:** use git (off: runs work right in your folder, with no separate copy or branch, for people who do not write code), default task model and reviewer, offering saved workflows, the dashboard's port and address.
- **Secrets:** API tokens for connectors, kept in the macOS keychain (a private 0600 file on Linux). Values are write-only: the page never shows them, and they reach a connector's process as environment variables through `mcp/vault.py exec`, never through a config file, a prompt or a log.
- **Connectors:** MCP servers the agents may use, written into opencode's own `mcp` config. Each can be on for every run, and any run or workflow can turn one off.
- **Website logins:** the Chrome profiles agents use, where your hand-made logins are kept, with their size and a "Clear logins" button.

## Command line

In a Claude session:

- `/delegate-budget`: today's and this month's spend on delegated models.
- `/delegate-tests "npm test" -d ~/Projects/my-app -r 3`: the writer model runs the tests, reads failures, fixes; the reviewer model checks the diff.

Direct shell use:

```bash
bin/delegate-tests -d ~/Projects/my-app -b "pytest -q" "skip the e2e folder"
python3 bin/budget_gate.py --json
```

## Workflows (MCP server `delegate`)

You write workflows as YAML files; a model picks one by name, passes vars, and watches the run. The MCP server gives the model **no way to create, change or pass workflow YAML**: it can list and read them, run one, and follow it. (If you tell the model to edit a workflow, it does so as a normal file edit.)

Tools: `workflow_list`, `workflow_get` (read only), `workflow_run(workflow, vars, dir)` (returns a run id at once), `workflow_status`, `workflow_logs(since, level)`, `workflow_output(step)`, `workflow_stop`, `workflow_resume` (goes on where the run was: a loop keeps its round), `workflow_runs`, plus `workflow_message` (talk to the running step's agent), `workflow_transcript` (read that agent's live conversation, e.g. its reply), `workflow_pause` (hold a run before its next step), `workflow_restart(run_id, step, model, note, rounds, vars)` (redo a step and what follows) and `workflow_accept(run_id, loop)` (end a loop as passed, whatever its reviewer said).

Workflows live in `workflows/` (shipped) and `~/.local/state/delegate/workflows/` (yours; same name wins). Shipped: `write-review-docs`, `write-review`, `document-review`, `draft-feedback`, `image-generate`, `game-asset`, `quick-task` (one agent, one job; vars `task`, `model`, `tier`) and `quick-image`. `write-review` and `write-review-docs` take `verify`: shell commands the engine runs before every review, so the reviewer reads their output instead of running them. In every review loop the reviewer gets a fresh chat each round and is shown its previous verdict. Check one with `python3 mcp/engine.py validate workflows/x.yaml`.

A step's `agent:` can name an agent instead of a model (`agent: reviewer`, or `agent: {name: writer, model: sonnet}` to override its model): its own instructions, access level and default model, from `delegate-agents/*.md` (shipped: `planner`, `writer`, `reviewer`, `scout`) and `~/.local/state/delegate/agents/*.md` (yours; same name wins). The old form with just a model and tier still works. `agent_list` lists them; `workflow_restart(..., agent=...)` switches a step to another one.

An agent can also be a folder (`<name>/AGENT.md`, plus `skills/<skill>/SKILL.md`), and may declare `tools:` (capabilities its steps get on top of the run's own) and `memory: none|agent|project|both` in its front matter; its skills and what it remembers are put in front of the step's prompt, and a REMEMBER: / REMEMBER(project): line in its reply is saved for next time. `agent_get` and `agent_remember` read and add to an agent's memory by hand.

The dashboard's **Agents** tab does all of this without files: list, add, edit and delete agents, their skills and their memory. Changing a shipped agent saves your own copy under `~/.local/state/delegate/agents/` (never the plugin's), and **Reset to shipped** removes it.

3D assets: `game-asset` (vars `asset`: the asset's folder in your project, `look`: what it looks like, `rules`: what it must measure, and optional `model`, `image_model`, `up`) makes three pictures and asks you to pick one, has the planner turn it into `PLAN.md`, builds it in three.js and checks it from six sides (`<asset>/out/sheet.png`, `report.json`, `asset.glb`) for up to three rounds, then asks you whether it looks right: approve, or say what to change and it is changed and shown again. After your approval Blender writes `<asset>/unreal/<name>.blend` and an FBX for Unreal. Its rule "nothing goes to Blender or Unreal before you approve the look" is proven before every run. Everything is written straight into the asset's folder. Render a model by hand with `python3 tools/threejs/shots.py <asset folder>`; it needs npm (once, to fetch three.js) and Chrome, Chromium, Edge or Brave; the export needs `blender` on the PATH.

```yaml
name: write-review
description: one line
vars: {brief: null, writer: flash}      # null = required
steps:
  - id: build
    loop: {}                            # runs `steps` up to `max` times (1..3, hard limit, no nesting)
    max: 3
    until: {step: review, matches: "^[#*_ >]*VERDICT:[*_ ]*\\s*PASS"}
    on_exhausted: fail                  # or continue
    steps:
      - id: write
        agent: {model: "{{vars.writer}}", tier: rw, session: writer}   # same session name = same agent memory
        prompt: "{{vars.brief}}"
        prompt_retry: "Fix:\n{{steps.review.output}}"                  # used from iteration 2
      - id: diff
        diff: true                      # changes since the run started -> {{run.diff}}
      - id: review
        agent: {model: gemini, tier: sh, session: "reviewer-{{loop.i}}"}   # a fresh chat each round
        prompt: "Review {{run.diff}}. Reply VERDICT: PASS or VERDICT: FAIL, then findings."
  - id: tests
    shell: 'npm test'                   # engine runs it, no model. Env: $VAR_x, $STEP_id_OUTPUT, $RUN_DIFF, $AGENTS_SH
  - id: panel
    min_ok: 2                           # optional: the step passes when 2 of its 3 children passed (default: all)
    parallel:                           # 2 to 8 agent steps that run at the same time
      - {id: ux, agent: {model: flash, tier: ro}, prompt: "Review the UX of {{run.diff}}"}
      - {id: code, agent: {model: pro, tier: ro}, prompt: "Review the code of {{run.diff}}"}
      - {id: tests, agent: {model: flash, tier: ro}, prompt: "Review the tests of {{run.diff}}"}
  - id: judge
    agent: {model: sonnet, tier: ro}
    prompt: "UX: {{steps.panel.ux.output}}\nAll three: {{steps.panel.output}}"
  - id: docs
    workflow: document-review           # run another saved workflow as a child run and wait for it
    vars: {task: "{{steps.review.output}}"}   # that workflow's vars; values may use this run's vars and steps
output: "{{steps.review.output}}"
```

Step kinds: `agent` (model flash|pro|gemini|haiku|sonnet|opus|provider/model, tier ro|sh|rw), `shell`, `diff`, `loop`, `parallel`, `workflow` (`workflow:` the name of a saved workflow to run as a child run and wait for, `vars:` that workflow's vars). Options: `dir`, `timeout` (s, default 1800), `on_error: stop|continue`. Top-level `branch:` (vars only): the run works on that branch; an existing branch is continued, and the run fails if it cannot get it. References: `vars.X`, `steps.ID.output|status`, `steps.PARALLEL.CHILD.output|status`, `loop.i`, `loop.max`, `run.id`, `run.diff`, `run.origin` (the folder the top run was started from; `$RUN_ORIGIN` in `shell`). Prefer the `$VAR_x` / `$STEP_id_OUTPUT` environment variables inside `shell`, since model output can hold quotes.

When a turn fails for a technical reason (the model service is restarting, a dropped connection, an overloaded model, a broken tool call), the step tries it again by itself, in the same chat, after 15, 60 and 180 seconds, all inside the step's own time limit, told to go on where it stopped; the step's entry counts `retries` and each try is a `step.retry` event. A spent budget, a wrong key, a time limit or a failed review is not tried again. A run whose own process died in the last hour is started again by the dashboard, at most twice. `python3 mcp/engine.py watch` prints one line for each run that ends, waits for a person, or was tried or started again, for a person's terminal or for the session that started the runs.

Every agent step of a workflow run starts with a short turn contract (finish in this turn, nothing left running, how to ask a question; see [Questions](#questions)). An `rw` step in a loop that ends without changing any file is asked once more in the same chat: the step entry gets `nudged` (a nudge ran) and `changed` (the tree differs after the step and its nudge), and a `step.nudge` (warn) event marks the nudge.

A `parallel` step runs 2 to 8 agent steps at the same time. Rules, one per line:
- a child has the fields of an agent step (`id`, `agent`, `prompt`, `dir`, `timeout`) and nothing that routes (`next`, `signals`);
- each child is its own entry named `<step>.<child>` (`panel.ux`): its own status, cost, tokens, chat, output file and log lines, so it can be talked to, restarted and resumed on its own;
- one child failing never stops the others; the step fails when fewer than `min_ok` passed (default all), and it names the failed children in its error, in `failed_children` and in the first line of its output;
- later steps read `{{steps.panel.ux.output}}` (also `.status`, `.signal`) and the combined `{{steps.panel.output}}`, every child in written order; a child may not read its own parallel step or a sibling, nothing exists there yet;
- children share the run's folder: give a child `rw` only when the children write different files or each has its own `dir`;
- a resume keeps the children that passed and redoes the others in their old chats; restarting from one child (`workflow_restart(run, "panel.ux")`) redoes that child, from `panel` or an earlier step redoes them all;
- not supported inside a `loop` yet.

A `workflow` step starts a child run and waits for it. Rules, one per line:
- the child works in the parent's folder, with no worktree of its own;
- nesting is at most 3 deep;
- a workflow may not include itself;
- the child's cost and tokens add to the parent;
- stopping the parent stops the child;
- a resumed parent resumes a failed child;
- a child inside a loop starts over on resume.


## Questions

A run can ask in two ways, and both reach you in the same places.

- **A person step** (`person:`) stops the run until somebody picks one of its `signals`. It waits as long as it takes.
- **An agent** of any workflow step or task may end its turn with a last paragraph that starts with `QUESTION FOR THE CALLER:`. The step waits, and the answer becomes the next message in the same chat. After 30 minutes without an answer the agent is told to decide by itself and to say what it assumed. It may ask 3 times in one step. How it asks is in `skills/needs-you/SKILL.md`, which every agent of a workflow or task gets; swarm testers and wave coordinators do not ask.

Where a question shows, and where it can be answered (the first answer counts):

- **Dashboard:** "Needs you" at the top of every page, and the run's own page.
- **The chat that started the run:** the question arrives as a message in Claude Code. Claude answers an agent's question itself only when it already knows the answer; a person step is always yours to choose.
- **Runs pane:** the run is under Blocked.
- **MCP tools:** `workflow_wait`, `workflow_status` and `workflow_attention` list open `questions`, each with `do`, the call that answers it: `workflow_message(run_id, text, step=)` for an agent, `workflow_answer(run_id, signal)` for a person step.
- **A callback:** `workflow_run(..., callback="http://127.0.0.1:8000/questions")` for a run started by your own program. Delegate posts `{event: "question", kind, run_id, workflow, step, question, answer_with}` there. Reply `{"answer": "..."}` to answer an agent at once, or answer later through `answer_with`. Only an address on this computer is accepted. Runs started by that run use it too.

## Dashboard

`agents.sh report -o` has a **Workflows** tab: pick a workflow, fill its vars and the repo folder, press Run. The start form also
picks the engine and then the model for the agent steps of that one run; left as they are, each step uses its own. Select a run to see each step (status, round, model, cost, time) and its log (Info or Debug). While a run is going you can **Stop** it, and **talk to the agent of the step that is running**: the message goes into that step's opencode session (read the reply in Chats). A failed, stopped or crashed run has **Resume**, which keeps the steps that passed. `python3 mcp/engine.py doctor` checks the setup.

Both the Workflows page and a run draw the workflow as a **map**: a box per step in run order, a frame around a repeating group with a "goes again" arrow, boxes for the inputs and the result, and lines for what a step reads (pick a box to see its own lines; **Show all links** draws them all). On the run the same map is live: every box carries its state, time, cost and round, and the picked box's panel under the map offers **Restart from here** (a group that gave up also has **Accept as good enough**, an agent step **Chat of this step**). While a run is going, **Pause** holds it before its next step.

On the Workflows page the map can be changed in small ways in the side panel: the agent, what the step is told, a command, a group's rounds. **Save as my copy** writes them to `~/.local/state/delegate/workflows/` (your copy wins over the shipped one); **Back to the shipped version** removes it. Adding, removing or reordering steps stays a file edit.

## Groups and names

- **Runs.** A run can sit in a group of your own naming ("Billing"). Open a run and press **Move to group…** (on the dashboard or in
  the pane): pick a group already in use, type a new one, or choose No group. The Runs list and the pane then show runs under their
  group, the ones in none under "No group"; the status filters work as before. A group can also be given at the start: the Group field
  of the start form, `group` of `workflow_run` and `task_run`, or later the `workflow_group` tool. With no groups, no headings.
- **Saved workflows.** The Workflows page lists them under their groups. **Move to group…** there writes a `group:` line into your
  own workflow's file; a shipped workflow's file is not edited, the choice is kept in your preferences.
- **Renaming a workflow** (yours only; shipped ones cannot be renamed): **Rename** on the Workflows page. It moves the file and takes
  along the saved engine and model picks, its triggers, and your other workflows that call it. A name that is taken or has other
  characters than letters, numbers, - and _ is refused. A run already going that has yet to start it as a child looks for the old name.

## Claude accounts

The **Claude usage** tab shows one card per Claude account: how much of this session and this week is used and left, and when each resets. The account logged in right now says **Live**. Another account shows its last reading with **As of** and the time; once its reset time passes it shows as reset.

To use a second account side by side, press **Add an account** (or run `python3 mcp/engine.py account-add Work`). It makes a folder `~/.claude-work`, and prints two lines: one to log in there (`CLAUDE_CONFIG_DIR=~/.claude-work claude /login`) and a `claude-work` shortcut. Each folder keeps its own login, so both accounts can run at once and the dashboard reads both.

The dashboard checks every account folder once a minute and when you open `/delegate-runs`, so each chat counts toward the account that was logged in when it ran. Chats from before it started tracking count toward no account. Delegated Claude runs always use the account logged in to `~/.claude`, and budget limits judge only that account. State lives in `~/.local/state/delegate/accounts.json`; the folder list in `config.json` under `accounts.folders`.

## Dashboard address and the skill

The dashboard address is in `config.json` (`ui.host` (`localhost` or `127.0.0.1`), `ui.port`; env `DELEGATE_UI_PORT` / `DELEGATE_UI_HOST` override). `workflow_run`, `workflow_status` and `workflow_runs` return a `ui` link straight to the run (`http://127.0.0.1:49377/#workflows/<run_id>`), and starting a run starts the dashboard if it is down. The plugin skill `delegate-workflows` tells the model to show that link as soon as a run starts and when it ends, how to follow and steer a run, and how to report results.

The dashboard only answers on this computer. It refuses requests made under any other host name, and every change (POST) needs the token in `~/.local/state/delegate/dashboard.token`, sent as the `X-Delegate-Token` header; the page and the Chrome extension take care of that themselves.

## Logs

Per run, in `~/.local/state/delegate/runs/<run_id>/`: `state.json` (live status of every step), `events.jsonl` (one JSON event per line: seq, ts, level, event, step, msg, cost, exit code; this is what `workflow_logs` returns), `steps/` (full prompt and output of every step), `diff.patch`, `engine.out`. Application diagnostics for every run and tool call, with tracebacks, go to `~/.local/state/delegate/delegate.log` (rotating 5 MB x 3; `DELEGATE_LOG_LEVEL=INFO` quiets it). A run whose engine process died shows as `crashed`, not `running`. Each agent step is an opencode session; its chat shows on the run, in the dashboard's Runs tab.

## Swarm test: agents try your site side by side

Several agents use one website at the same time, each in its own Chrome window. The windows are tiled so none hides another, each shows a bar with its run and a drawn pointer, and the result is one table of what broke.

Try it (ask Claude, the `delegate-swarm-test` skill does the rest):

> Have 3 agents test http://localhost:3000 for 3 minutes. One signs up with a made-up address, one searches and opens a result.

or start the saved workflow yourself with `workflow_run`: `workflow: swarm-test`, vars `url` (required), `agents` (5, at most 8), `scenarios` (one line per tester; testers without a line get exploratory roles such as first-time visitor, form breaker, keyboard-only user), `minutes` (5), `model` (`flash`), `login` (`none`).

What you see:
- one Chrome window per tester, in a grid sized from your screen (three side by side, then two rows);
- on top of each page a bar: status, workflow, run, step, model, time, cost, and links to the run and its chat;
- a pointer in the accent colour that glides to each target and ripples when it presses: the testers use real mouse and keyboard input, not script;
- in the dashboard, one run per tester plus the `swarm-test` run that merges their reports into a table: finding, severity, tester, steps to reproduce, evidence.

Testers do not watch the page frame by frame. After each action they call `wait_for_event`, which returns early only on something a visitor would notice: an error in the page, a failed or 4xx/5xx request, an error page, a frozen page, jumping content, and stalled, failed or ended audio or video. Otherwise it says `quiet`, and no model call is spent.

Sites that need a login: sign in once by hand in kept profiles, `python3 mcp/engine.py swarm-login <name> <count> <url>`, close the windows, then run with `login: <name>`. No password goes into a brief or a model.

Cost: each tester is its own run and counts toward the budget; the merged result ends with the testers' total. A tester still running 3 minutes after its time is stopped.

Limits: testers cannot hear sound and do not look at the picture, only the page's text, structure and events. A page header fixed to the very top sits under the bar. More than about 5 windows get small on a laptop screen. Testers stay on the given site, use made-up data only and do not submit orders, deletions or messages.

## Waves

A wave carries out several related tasks from one plan, with no model watching, starting or merging the runs by
hand (ADR 0007). The **architect** (the model you talk to) writes the plan and the wave file; the **coordinator**
(Sonnet by default) is asked only when a task did not end merged; the **workers** (the roles' own workflows, e.g.
`write-review`) do the tasks.

Start one with `workflow_run("wave", {"wave": "<name>"}, dir)`, where `dir` holds `.delegate/waves/<name>.yaml`:

```yaml
goal: Ship the thing                                # required
done_when:                                           # required, may be empty: checks of the whole wave
  - python3 -m pytest tests -q
budget: {minutes: 120, tokens: 4000000, usd: 3}      # minutes default 120, at most 480; the rest optional
parallel: 2                                          # default 3, 1..8
roles:
  builder: {workflow: write-review}
  drawer:  {workflow: write-review, vars: {writer: sonnet}}
tasks:
  - id: A
    title: The map's logic
    role: builder
    brief: Read the plan, "Rules for every brief" and "Brief A". Do brief A only.
    files: [skills/delegating-to-cheap-models/wfgraph.js, tests/wfgraph.test.js]
    verify: [node --test tests/wfgraph.test.js]
    depends_on: []                                   # default []
```

The engine refuses a wave whose tasks name no files or no checks, share a file without depending on each other, or
depend in a circle; every error names the task. Optional `.delegate/project.yaml` (`goal`, `roles`, shared by
every wave) and `.delegate/memory.md` (what earlier waves learned) are read into every brief and every coordinator
message, so two loads of the same files give the same prompt.

Tasks run in their own worktree (branch `delegate/<run id>`); passed work is merged with `git merge --no-ff` into
the wave worktree, branch `wave/<name>`, and its checks run there before it counts as merged. A task that did not
end merged (failed, never approved, a merge conflict, its checks failing after the merge, or nothing to merge) goes
to the coordinator, which answers one of `restart` (a step, with a note, another agent or model), `redo` (a fresh
run from the wave branch as it is now), `accept` (work the reviewer never approved), `drop`, or `architect` (the
plan itself is wrong or unclear) — at most two decisions per task.

The first line of the output is the verdict: `WAVE: DONE` (every task merged, every check passed), `WAVE: PARTLY
DONE`, `WAVE: STOPPED (budget)` or `(time)` (a hard limit was passed; the second line names it), `WAVE: FAILED
(<reason>)`, or `WAVE: NEEDS ARCHITECT` (the question is the second line — the plan must change before the wave
runs again). The runner writes `.delegate/waves/<name>.md` (the report: goal, verdict, a line per task, the
checks, the decisions taken, the numbers against the budget) and `.delegate/waves/<name>.ledger.json` (task
states, run ids, spend); running the wave again picks up from that ledger — merged tasks are not run again.
Merging `wave/<name>` into the project's own branch is a person's decision, not the engine's. See the
`delegate-workflows` skill, "Several tasks: you plan, the wave runs them".

## Engine and model: both are chosen

Next to every model there is an engine. Three exist today:

- **OpenCode: light start** (`opencode`, the default). Today's route: every model, Claude too, with a light start and none of your
  own plugins or skills.
- **Claude Code: your own Claude setup (plugins, skills, subagents), heavier per turn** (`claude-code`). Claude only (haiku,
  sonnet, opus, fable), run through the `qove-daemon runtime run claude` command. That Claude is the one you use in a terminal:
  your skills, plugins, CLAUDE.md and subagents load, and the step's access level (`ro`, `sh`, `rw`) is the only limit. It costs
  more quota per turn because all of that loads. `ro` and `sh` agents get only the tool servers enabled in Delegate, not your own;
  Delegate itself is switched off for the turn unless the agent lists `delegate` in its `tools`.

- **Codex: OpenAI's coding agent, your own Codex sign-in** (`codex`), run through `qove-daemon runtime run codex`. OpenAI model
  names only (for example `gpt-6.3-astra`; any name is passed on and Codex says if your account cannot use it). **Codex runs with
  full access**: there is no read-only or shell-only mode, so a `ro` or `sh` step can edit files and run commands too, and the chat
  says so once. Your own `~/.codex` settings and tool servers load, and Delegate's tool servers for the step are added. No price is
  reported (cost shows as plan use); cached tokens are counted with input. Its budget limits are separate from Claude's.

Nothing runs on Claude Code or Codex unless the engine says so. A bare `opus` or `sonnet` goes through OpenCode, as before. On every route `opus` means Opus 5.6; for an older one write its full name on the
Claude Code engine (`claude-opus-5-5`). You choose the
engine in the same places you choose a model:

| Where | How |
| --- | --- |
| Agent file (`agents/<name>.md`) | `engine: claude-code` in the front matter; the Agents page has an Engine field |
| A workflow step | `agent: {model: opus, engine: claude-code}`; a decision step has `engine:` next to `model:`; a var works too |
| `task_run`, `workflow_run`, `workflow_restart` | the `engine` argument, next to `model` |
| Starting a run on the dashboard, a new task in the pane | engine first, then model; for that start only |
| Restart, follow-up message, chat on the dashboard | an engine picker next to the model picker |
| Workflows page | per step and per workflow default: engine first, then the models that engine can run |
| Settings | Task engine, next to Task model |
| Wave file | `coordinator: {model: opus, engine: claude-code}` |
| `agents.sh run` | `-E claude-code` |

No engine named means OpenCode. Built-in agents and saved workflows are not changed; they use the default.

A choice that cannot run is refused before the turn starts, in one plain line that also shows in the chat; nothing switches
silently. The lines:

- `The engine "<name>" is not known. The engines are: OpenCode (opencode), Claude Code (claude-code) and Codex (codex).`
- `Claude Code only runs Claude models (haiku, sonnet, opus, fable); "<model>" is not one. Pick a Claude model, or choose the OpenCode engine.`
- `Claude Code needs the <command> command, and it was not found. Install it or set DELEGATE_ENGINE_BIN, or choose the OpenCode engine.`
- `Claude Code is not available: <command> is installed but does not offer Claude. Install or update Claude Code, or choose the OpenCode engine.`
- `This chat already runs on Claude Code, and its memory stays there. Start a new chat to use OpenCode.` (the two names are
  whichever engines are involved)
- `Codex only runs OpenAI models; "<model>" is not one. Pick a Codex model (for example gpt-6.3-astra), or choose another engine.`
- `Codex needs the <command> command, and it was not found. Install it or set DELEGATE_ENGINE_BIN, or choose the OpenCode engine.`
- `Codex is not available: <command> is installed but does not offer Codex. Install or update Codex, or choose the OpenCode engine.`

The Costs page and the run's chat header say which engine ran a turn.

- The command is the `bin/qove-daemon` that comes with Delegate ([daemon](../daemon/README.md)); `DELEGATE_ENGINE_BIN` names another. Whether it offers Claude (`runtime list --quick`) is checked
  once and remembered in `~/.local/state/delegate/native/engine.ok`: a yes until the command's file changes, a no for ten minutes at most.
- The chat, the cost and the Stop button work as for any agent. A message sent while the agent works is answered right after its
  current turn, in the same chat.
- Native sessions live in `~/.local/state/delegate/native/<session>/`, one line per turn in `native/turns.jsonl`.

## Budget

Limits come from `budget.json` in the skill folder (Budgets tab). `budget_gate.py` exits 2 when the day or month cap is used up; `delegate-tests` then refuses to start. Warn at 80%.

## Tests

```bash
python3 -m unittest discover -s tests -v     # engine, MCP server over stdio and budget gate; uses a fake agents.sh, no model cost
```
