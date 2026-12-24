# Changelog

All notable changes to this plugin. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versioning: [SemVer](https://semver.org/). The version lives in `.claude-plugin/plugin.json`.

Until 1.0.0 a minor bump (0.x.0) may change the workflow YAML format or the tool set; a patch bump (0.x.y) only fixes bugs.

## [Unreleased]

## [0.8.0] - 2026-12-24

### Added
- Day, night and system themes: the switch is at the top right of the dashboard.
- "Needs you" at the top of every dashboard page: everything a run asks, answered right there.
- Agents of workflows and tasks can ask a question, or show a plan for your yes, and go on with the answer in the same chat (ADR 0014).
- The `needs-you` skill, given to every run's agents: one message, with the background, the choices and a recommendation, and at most 3 in a step.
- Variables: the Library shows which steps use each one, and a run shows its values, as a whole and per step.
- Pictures in the README and the guide, a contributor guide, and `AGENTS.md`.
- Questions reach the Claude Code chat that started the run, for agents and for person steps. Questions that arrive together come as one message.
- `workflow_run(callback=...)` posts questions to your own program on this computer.
- A step's Log lists what its agent was told, did and said, with times.

### Fixed
- A message sent just as a step begins waits for that step's turn. It used to start a turn of its own, and the step failed with "is running a turn".
- The Runs list says "Waiting for you" while an agent waits for an answer.
- A step's details show the prompt with its values filled in, not the workflow's template.

### Changed
- A turn that fails for a technical reason is tried again by itself, and a run whose process died is started again, at most twice. `engine.py watch` prints what happens to your runs.
- `opus` means Claude Opus 5.6 on every route, and `opus-api` and `sonnet-api` are the 5.6 models. A full name on the Claude Code engine (`claude-opus-5-5`) still runs that model.

## [0.7.0] - 2026-12-23

The first public version, under the MIT license.

### Removed
- The workflows `asset-concept`, `asset-build` and `asset-pipeline`, replaced by `game-asset`.

### Security
- The dashboard refuses any request made under a host name that is not this computer's own, any POST from another website or another extension, and any POST without the install's token. No other page can show it in a frame.
- The dashboard no longer offers or uses `0.0.0.0` as its address: it has no login.
- The Chrome extension no longer asks for `debugger` and `storage`, which it did not use.

### Fixed
- The runs pane stopped at 8 runs. It shows 30, and a run that is live or waits for an answer never drops off.
- `yes` and `no` work as answers in `signals:` and `next:` without quotes.
- Steps still ahead of a run that waits for you say "Not started", not "Skipped".
- Restarting a finished run that branches starts at the step you name, not at the last one.
- Claude Code and Codex are offered only when they are installed.
- Review loops accept `## VERDICT: PASS` as well as bold `**VERDICT: PASS**`.
- Every reviewer gets a fresh chat each round and is shown its previous verdict.

### Added
- `qove-daemon` comes with Delegate (`daemon/`), so agents can run on your own Claude or ChatGPT plan with nothing extra to install. Settings has a Daemon card that shows what it found.
- The `parallel` step: 2 to 8 agents at the same time, each with its own model, engine, chat and cost. The Library can add and change one, and the run map shows each agent's state (ADR 0013).
- The `decision` step (`decide:`): one model call with no tools that answers a question with exactly one of its `signals`, so `next:` can route on a judgement; a reply that is none of the words fails the step.
- `game-asset`: three pictures you pick from, a three.js model checked from six sides, your approval or your changes, then a .blend and an FBX for Unreal (`tools/blender/glb_to_unreal.py`). It is proven that nothing is exported before you approve.
- The "Waits for you" card shows pictures named in a person step's `show:`.
- Waves: `workflow_run("wave", {"wave": "<name>"}, dir)` carries out a plan the architect wrote (`.delegate/waves/<name>.yaml`) with no model starting, restarting or merging the task runs by hand. Tasks run in their own worktrees; passed work is merged with checks onto branch `wave/<name>`; a `coordinator` agent (Sonnet by default, shipped as `delegate-agents/coordinator.md`) is asked only when a task did not end merged, and answers `restart`, `redo`, `accept`, `drop` or `architect`. The wave is bounded by a budget (minutes, tokens, usd, quota_pct) and writes a report (`.delegate/waves/<name>.md`) and a ledger (`.delegate/waves/<name>.ledger.json`) that a later run of the same wave picks up from. See the README's "Waves" section and the `delegate-workflows` skill, "Several tasks: you plan, the wave runs them".
- The dashboard draws a workflow as a map: a box per step in run order, a frame around a repeating group, boxes for the inputs and the result, and lines for what a step reads. On the Workflows page the map can be edited in small ways (agent, prompt, command, rounds) and saved as your copy; on a run the same map is live, each box carrying its state, time, cost and round, and the run can be restarted from a box, a loop accepted as good enough, or paused.
- Capabilities reach Claude models: a step on Haiku, Sonnet, Opus or Fable with a capability enabled (the browser, a connector) now gets that MCP server inside Claude Code, and only the servers its agent allows. Before, Claude steps silently had none.
- Agents tab on the dashboard: see, add, edit and delete agents, their skills and memory (agent-wide and per project, with its folder); a change to a shipped agent saves your own copy, Reset to shipped removes it; what the agent loader rejects is not saved.
- A workflow step can name an agent instead of a model (`agent: reviewer`, or a mapping with `name` to override its model or tier): its own instructions, access level and default model, from shipped `delegate-agents/*.md` (`planner`, `writer`, `reviewer`, `scout`) and the person's own; `agent_list` lists them and `workflow_restart(..., agent=...)` switches a step to another one; `workflow_stats` step rows carry the agent.
- An agent can be a folder (`<name>/AGENT.md`) with `skills/<skill>/SKILL.md`, and either form may declare `tools:` (capabilities enabled for its steps) and `memory: none|agent|project|both`: its skills and what it remembers go in front of the step's prompt, and a `REMEMBER:` / `REMEMBER(project):` line in its reply is saved to `<state>/agent-memory/<agent>/` for next time; `agent_get` and `agent_remember` read and add to an agent's memory directly.
- Numbers for the controller: `workflow_scorecard` (one run: outcome, time, tokens, dollars and plan share per model, rounds, errors, lines changed), `workflow_stats` (per workflow, per step and model, per project folder), `workflow_attention` (the runs that need you, each with the call that resolves it) and `workflow_wait` (returns on the next step end instead of polling). `mcp/stats.py` reads the run folders and never changes a run; `python3 mcp/stats.py stats` prints the table.
- The controller can steer a run with tools, not just prompts: `workflow_pause`, `workflow_restart(step, model, note, rounds, vars)` and `workflow_accept(loop)`; a plain `workflow_resume` now goes on where the run was (a loop keeps its round) instead of redoing it from round 1.
- A `workflow` step runs another saved workflow as a child run and waits for it (`workflow:` its name, `vars:` its inputs): the child works in the parent's folder with no worktree of its own, nesting is at most 3 deep, and its cost and tokens add to the parent's.
- Top-level `branch:` (vars only): the run works on that branch; an existing branch is continued, and the run fails if it cannot get it.
- `run.origin` / `$RUN_ORIGIN`: the folder the top run was started from, shared with its child runs.
- Token counts per step and per run (fresh tokens: input + cache write + output), shown by `workflow_status` and the run list.
- `verify` var of `write-review` / `write-review-docs`: shell commands the engine runs before every review, so the reviewer reads their output instead of running them.
- A workflow agent step starts with a turn contract (finish in this turn, nothing left running, nobody answers questions); an `rw` step in a loop that changes nothing is asked once more in the same chat (`step.nudge` event, step keys `changed` and `nudged`).
- Swarm test: the `swarm-test` workflow and the `delegate-swarm-test` skill. Up to 8 agents try one website side by side, each in its own Chrome window, tiled in a grid sized from the screen, with the run bar and the drawn pointer; a last agent merges their reports into one table (finding, severity, tester, steps to reproduce, evidence). Vars: `url`, `agents`, `scenarios`, `minutes`, `model`, `login`.
- `capabilities.window: {slot, of}` places a browser run's window in a grid cell beside the other runs' windows.
- `wait_for_event(seconds)` for browser agents: waits and returns early only on a page error, a failed or 4xx/5xx request, an error page, a frozen page, jumping content or stalled, failed or ended audio or video; `quiet` otherwise.
- `engine.py swarm-login <name> <count> <url>` opens kept profiles for signing in by hand, so no password reaches a model.
- Run bar: every Chrome window a run launches shows a slim bar on top of each page with the workflow, run, current step, model, elapsed time, cost and status, refreshed every 3 seconds, plus **Open run** and **Chat** links that open the dashboard in your own browser. New endpoints `GET /bridge/bar` and `POST /bridge/open`. The bar never shows in your own Chrome profile.
- A run's Chrome now closes by itself if its engine process dies.
- Browser agents use the real mouse pointer. `click_at_xy` now moves the pointer to the target before pressing, and `hover_at_xy`, `drag` and `drag_path` are new, so pages get the full pointer event sequence (sliders and seek bars work). `js()` is for reading only: script clicks, `dispatchEvent`, `.submit()`, `.play()` and `.pause()` are refused with the right tool named. The agent rules say the same.
- Agent pointer: a drawn cursor in the run's Chrome window shows where the agent's pointer is and ripples on each press.

### Changed
- A chat on a Claude model keeps one Claude Code session: the next message resumes it and sends only what is new, instead of starting a new session with the whole chat pasted in as text. Claude keeps its real tool calls and file contents between messages (ADR 0006).
- Claude is one provider in the opencode UI ("Claude") with one entry per model, named by version: Claude Fable 5.2, Claude Opus 5.5, Claude Sonnet 5.5, Claude Haiku 5.5. The `claude-code-sh` and `claude-code-ro` providers are gone: a Claude session gets the access of its agent (`build`, `sh`, `ro`), as every other model does.
- Shipped workflows name agents: `write-review`, `write-review-docs`, `document-review` and `game-asset` run their steps as `planner`, `writer` and `reviewer`; the critic of `draft-feedback` and `image-generate` is the `reviewer` agent. Their model vars (`writer`, `reviewer`, `critic`, `planner`) are empty by default, which means the agent's own model; a model name still overrides it for one run. The default reviewer is therefore the reviewer agent's model (Sonnet), no longer Gemini.
- Agent files live in `delegate-agents/`, not `agents/`: Claude Code reads a plugin's `agents/` folder as its own subagents.
- The runs pane in Claude reads like Claude's own Background tasks: groups "Needs you", "Running" and "Finished" (which folds away), one quiet row per run with a short name and how long it ran, and a stop button on a running row. Steps, cost, branch and actions appear only when a row is opened; the workflow description and the full task text are no longer repeated on every run.
- `workflow_run` and `task_run` take a `title`: the run's short name in the pane. Without one, a run is named by the first words of what it was asked.
- New `cards.py stop <run_id>`; card JSON gains `name` and `elapsed` and drops `description`.
- Every run with `browser_use` on the Delegate profile now drives a Chrome of its own: its own profile folder (`chrome-profiles/run-<run id>`), its own port (recorded in the run's state) and its own window named after the workflow and run. Parallel runs no longer share tabs, cookies or a login. The Chrome is closed and its profile folder removed when the run ends.
- `capabilities.profile: "delegate:<name>"` uses a kept profile (`chrome-profiles/<name>`) that stays signed in between runs and is never deleted. One run at a time may use a name; a second run is refused with a plain message.
- The browser-use MCP entry in the generated opencode config is now `browser.py mcp`, which picks the port of the folder it is started in. The opencode service must be restarted once (when no run is active) to load it.

## [0.6.0] - 2026-11-13

### Added
- Web install that needs no GitHub access.
- Linux, and Windows through WSL: the installer runs there, finds Chrome on PATH, and ends with "run claude in this terminal". Windows without WSL stops with the `wsl --install` steps.
- Configure page is editable: use git, default task model and reviewer, offering saved workflows, dashboard port and address. Saved in `capabilities.json`, so updates keep them.
- Git can be turned off (Configure, or the setup's new "Do you use git?" question): runs then work right in their folder, with no worktree and no branch.
- Secrets (`mcp/vault.py`): tokens kept in the macOS keychain (a 0600 file on Linux), write-only on the Configure page. A connector that needs one runs through `vault.py exec`, so the value reaches it as an environment variable and never a config file, prompt or log.
- Connectors on the Configure page: add, edit, delete, turn on for every run, with the secrets each needs. They are written into opencode's own `mcp` config.
- Website logins on the Configure page: the Chrome profiles agents use, their size, and "Clear logins".

### Fixed
- The dashboard refuses POSTs from other websites open in the same browser.
- A reviewer's bold `**VERDICT: PASS**` now ends a review loop instead of running to 3 rounds and failing.

## [0.5.0] - 2026-11-12

### Added
- One-line install for macOS: `curl -fsSL https://raw.githubusercontent.com/gitmaster3000/delegate-plugin/main/install.sh | bash`. It installs Claude Code, `uv`, opencode 2 and `browser-use` when missing (no admin rights), installs the plugin, prepares its Python and asks once for the OpenRouter key.
- `/plugin install delegate --marketplace gitmaster3000/delegate-plugin` alone also works: on its first start the plugin fetches uv and opencode 2 into the home folder when they are missing.
- The OpenRouter key is a plugin setting (`userConfig.openrouter_api_key`, kept in the keychain): `/plugin`, delegate, Configure options.

### Changed
- The MCP server starts through `bin/delegate-mcp`, which runs it on a private Python (`<state>/python`, built with uv from `mcp/requirements.txt`) and puts `~/.opencode/bin`, `~/.local/bin` and Homebrew on PATH, so it works when Claude was opened from the Dock.
- A key saved on the dashboard goes to `<state>/.env` instead of the plugin folder, which an update replaces. Key order: plugin setting, `<state>/.env`, `<plugin>/.env`, the old location.
- `opencode.json` no longer holds paths of one machine; the Claude-subscription providers are left out of the generated config until their node package is installed, so OpenRouter models need no Node.
- `budget_gate.py` finds the skill inside the plugin instead of `~/.claude/skills`.

## [0.4.0] - 2026-11-11

### Added
- Claude usage per account: one card per Claude account with session and week used / left and reset times, live for every account folder at once. Chats and delegated runs count toward the account that made them. **Add an account** (or `engine.py account-add <name>`) sets up a second account in its own folder. New endpoints `GET /accounts`, `POST /accounts/rename`, `POST /accounts/add`.

### Fixed
- `/delegate-runs` now starts the dashboard when it is down.
- Plan usage was empty when the dashboard started without `~/.local/bin` on PATH (as from the desktop app): `claude` is now found there too.
- Plan reset times written as a whole hour (`Nov 15 at 4pm`) were not read.

## [0.3.0] - 2026-11-09

### Added
- The Claude Code desktop run view ships inside the plugin (`hooks/`, `types/`): a pane with a card per run, foldable sections, dismiss, a status line and a toast when a run finishes. Before, it lived in one session's dev folder, so other chats did not have it. Open it with `/delegate:delegate-runs`.

## [0.2.0] - 2026-11-09

### Fixed
- Dashboard Chats tab opened opencode unpaired when the dashboard was reached as `localhost` (the pairing link pointed at `127.0.0.1`, so the browser dropped the cookie). The link now uses the dashboard's own host name.

### Added
- Dashboard **Configure** page: plugin, opencode (service, config in use, database), secrets (masked), state folders, worktrees, log and environment overrides, each with a copy-the-path button.
- `mcp/cards.py`: the run cards as data (`json`), as a terminal view (`text --watch`) and `dismiss`. The Claude Code desktop mod now only draws this model, so another host (opencode, Codex) can draw the same cards.
- Runs hidden from the cards stay in the dashboard (marker file `archived` in the run folder).

### Changed
- Every run works in its own git worktree (`~/.local/state/delegate/worktrees/<run id>`, branch `delegate/<run id>`), so runs never touch each other or your checkout. Shown on the run; set `worktree: false` in a workflow to use the folder itself. Worktrees are kept after the run (the work lives there): `git worktree remove <path>` when done.
- Agent sessions are titled `workflow/step/run id` (a loop step adds `#round`).
- Workflows > Runs lists runs that are running now first, and the nav shows how many.
- Dashboard sections: **Chats**, **Workflows** (Runs and Definitions), **Costs & budgets** (Spend and Limits) and **Claude usage**. A workflow's definition is shown as a readable plan (inputs, steps, prompts, repeat rules) and as the YAML file; runs show their inputs and a readable log. Old links (`#runs`, `#budgets`, `#workflows/<run>`) still work.
- The `delegating-to-cheap-models` skill is retired: models delegate through the `delegate` MCP and the `quick-task` / `quick-image` workflows. Its scripts stay as the engine's backend (`skills/delegating-to-cheap-models/`, notes in `BACKEND.md`).
- New shipped workflows `quick-task` and `quick-image`. A step's `tier` may now be a `{{vars.x}}` template.
- The dashboard host defaults to `localhost` (desktop links only open for localhost); host and port come from `config.json` everywhere (server bind, links, skills). The opencode address is read from `opencode service status` instead of being written in the code.

### Added
- Workflows tab shows the workflow file (path and YAML) of the selected run.
- **Workflows.** YAML files you write, run by an engine (`mcp/engine.py`): `agent`, `shell`, `diff` and `loop` steps; loops run at most 3 rounds and cannot nest; agents keep their memory across rounds through named sessions; shell steps get vars and step outputs as environment variables.
- **MCP server `delegate`** (`.mcp.json`). A model can list and read workflows, start one by name with vars, follow its status and logs, read a step's output, stop or resume it, send a message to the running step's agent (`workflow_message`) and read that agent's transcript (`workflow_transcript`). It cannot create, change or pass workflow YAML.
- Shipped workflows: `write-review-docs`, `write-review`, `document-review`, `draft-feedback`, `image-generate`.
- **Run logs.** Per run: `state.json`, `events.jsonl` (levels, step, cost, exit code), full prompts and outputs, `diff.patch`. Application log `~/.local/state/delegate/delegate.log` (rotating, tracebacks).
- **Resume** a failed, stopped or crashed run; passed steps are kept.
- **Dashboard Workflows tab**: start a run, watch steps and logs, stop, resume, and message the running step's agent.
- `python3 mcp/engine.py doctor` checks the setup.
- **Dashboard links.** The address lives in `config.json`; MCP results carry a `ui` link to the run, dashboard deep links (`#workflows/<run_id>`) open that run, and starting a run starts the dashboard if needed.
- **Desktop mod `delegate-runs`** (pane beside the chat, status line entry, toast when a run ends). Lives in `~/.claude/dev-mods/<session>/delegate-runs/` for now; not yet part of this repo.
- Skill `delegate-workflows`: tells the model to show the dashboard link, how to follow and steer runs, and how to report.
- Agent rules file (`agent-rules.md`) loaded into every delegated agent: read in slices, no re-reads, no hanging commands, no identical retries.

### Changed
- The `delegating-to-cheap-models` skill now lives in this repo (`skills/delegating-to-cheap-models/`); `~/.claude/skills/delegating-to-cheap-models` is a symlink to it.
- Dashboard redesigned: named design tokens in light and dark, 4–64 spacing and 12–32 type scales, loading, empty and error states, visible focus, reduced-motion support, phone layout.
- opencode's free-model provider is disabled and the default model is DeepSeek Flash.

### Fixed
- `agents.sh` no longer restarts the opencode service while sessions are running (a restart aborted them).
- `agents.sh run` retries once on OpenRouter routing errors ("Model unavailable", "No endpoints found").
- A stop request on a workflow is reported as stopped, not failed.

## [0.1.0]

### Added
- `/delegate-tests`: DeepSeek runs tests and fixes failures, Gemini reviews, gated by the daily DeepSeek budget.
- `/delegate-budget`: today's and this month's DeepSeek spend.
- `delegation-routing` skill and `budget_gate.py`.
