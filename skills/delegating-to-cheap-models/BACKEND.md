---
name: delegating-to-cheap-models
description: Use when about to do mechanical or high-volume work in an expensive-model session (Fable/Opus) — log tails, config fixes, file surveys, board/MCP sweeps, bulk edits, diagnostics, boilerplate — or when the user says quota is scarce, "you're too expensive", or asks to use sonnet/haiku for a step. Also for coding work: `agents.sh team` has DeepSeek (opencode + OpenRouter) write the code and Gemini review it, so the session model only reads a short verdict. Also when an image is needed (icon or logo concepts, illustrations, mockup art): `agents.sh image` generates them via OpenRouter. Every delegated agent shows up live in opencode's web UI, where the user can read, message and stop it.
---

# Delegating to Cheap Models

## Overview
The session model does judgment; cheap models do labor. The Agent tool's `model` override may NOT actually switch models (verified 2026-07-03). The reliable way is `agents.sh`: each agent is an **opencode session** on a shared background service, so the user sees all of them live in the browser (transcript, tool calls, stop, message, tokens, cost).

Everything goes through one script, `~/.claude/skills/delegating-to-cheap-models/agents.sh` (called `agents.sh` below). `delegate.sh`, `code.sh`, `team.sh`, `image.sh`, `agents-ui.sh` are thin shims for old callers.

## When to Use
- Any step you could hand a junior with exact instructions: diagnose why a service didn't start, grep/summarize a codebase, tail logs, survey MCP data, apply a precise config edit.
- NOT for: decisions, plans, reviews of another agent's conclusions, anything ambiguous — keep those in-session.

## Commands
```bash
agents.sh run   [-m model] [-t tier] [-d dir] [-s session] [-T title] [-b] "prompt" | brief.md
agents.sh team  [-d repo] [-r rounds] [-w writer] [-v reviewer] [-o outdir] [-b] brief.md
agents.sh image [-m model] [-o outdir] [-n count] [-r ref.png] [-l] "prompt"
agents.sh ui [-o]               # url of the web UI; -o opens it (one-time pairing link)
agents.sh report [-o]           # dashboard: recent runs, spend per day/model, cache use, analysis; -o opens it
agents.sh ls | stop <id> | msg <id> "text" | models
```
- **Model** (`-m`): `haiku` `sonnet` `opus` (Claude, subscription login, default `sonnet`), `flash` `pro` (DeepSeek), `gemini`, any opencode `provider/model`, or a `claude-*` id. Use `haiku` for trivial lookups.
- **Tier** (`-t`) = which tools the agent may call, the same for every model: `ro` read/search/web fetch only (default), `sh` adds shell, `rw` adds edits and writes. A tool list like `"Read Grep Bash"` also works (Edit/Write → rw, Bash → sh). `sh` blocks the edit tools but a shell can still write files with redirects: it is a guardrail, not a sandbox.
- Prompt must be self-contained: paths, ids, exact success criteria, "report X in format Y". The agent has no session context. Pass a brief file for long ones (write it with the Write tool, never a heredoc inside the run command: if the command is blocked the brief is lost; `run` refuses an empty brief).
- Output: the agent's final answer on stdout, a `[agents] session=… cost_usd=… cache_hit=…%` line on stderr. Sanity-check cost and cache.
- `-b` runs detached and prints the log path; the log ends with `[agents] exit=N`. Always use it for jobs over ~10 min (a Claude Code background Bash command dies at ~10 min). To be woken: background-Bash poll `grep -q '\[agents\] exit=' LOG` for up to ~9 min, then `tail -30 LOG`. `DELEGATE_LOG=<path>` picks the log.
- **Project grouping**: opencode groups sessions by the repo of the folder they run in. `-d` defaults to the calling chat's folder (`$PWD`, override `DELEGATE_PROJECT_DIR`), so a chat's agents land in that chat's project. Keep `-d` inside that repo (subdir or worktree) and never `cd` away first; a folder outside any git repo (e.g. the scratchpad) lands in "global".
- Chain: fire with `-b`, keep doing judgment work, read the log when done.

## The web UI and the report
`agents.sh report -o` opens the one app UI at the address in `config.json` (`ui.host`, `ui.port`; `agents.sh report` prints it) (`report.py` + `report.html` + `budget.py`; reads opencode's database read-only). Sections: **Workflows** (runs, definitions), **Costs & budgets** (spend, limits), **Claude usage** and **Chats**. Chats is (opencode's own UI embedded; the server fetches the one-time pairing link), **Runs & costs** (spend per day and model, cache hit, tokens, plain-language findings, recent runs; 24h/7d/30d/all), **Claude usage**, **Budgets**.
- Budgets (`budget.json`, edited on the tab, empty = no limit): OpenRouter in billed dollars per day, month and run; Claude subscription runs in delegated-run tokens (input + cache writes + output; cache reads not counted) per rolling 5 hours, rolling 7 days and run, plus the real plan percentages. The tab shows usage bars; a banner appears on every tab at 80%.
- Enforcement: `agents.sh run` refuses to start when a day/month/5h/week limit is used up (`budget.py check`); the report server checks every 10 s and interrupts running sessions that broke a per-run cap or whose bucket is used up, including ones started in a run's chat; stops are listed on the tab. The server must be running (`agents.sh report` starts it).
- **Claude usage tab** (`chats.py`): every Claude Code request this week or session, read from the transcripts in `~/.claude/projects`, tagged by origin (You, Skill by name, Subagent, Automation) and grouped by Project, Chat, Origin, Skill or Model, with search and project/origin/skill/model filters; clicking a row drills down. Shares are weighted by model list price (cache reads at 10%) and multiplied by the plan's real percentage for "≈ N% of the session / weekly quota". An estimate: this Mac only, Anthropic's real weighting is not published. Windows start at the plan's reset time minus 5 h / 7 days.
- Real plan quota: `budget.py` reads it with `claude -p "/usage"` (works headless, a local command with no model call; cached 60 s): current session % and weekly %, with reset times, shown on the Budgets tab. Limits "Stop at plan session/week %" block and stop Claude runs by those numbers; they count your whole account, not only delegated runs. Claude dollars elsewhere are list-price estimates, not billed.

The opencode UI address is whatever `opencode service status` prints (`agents.sh ui -o` opens it paired). Each agent is a session; the user can read the transcript and tool calls, send a message, stop it, and see tokens and cost, and can start new sessions with any model (Claude haiku/sonnet/opus, DeepSeek, Gemini). From the terminal: `agents.sh ls`, `msg`, `stop`.
- The service reads `OPENCODE_CONFIG` (this folder's `opencode.json`) and `OPENROUTER_API_KEY` from its own env; `agents.sh` keeps both current and restarts it when they change. After hand-editing `opencode.json`, run `opencode service restart`.
- `opencode.json` holds: OpenRouter provider pins (see caching), one Claude provider `claude-code` ("Claude": Fable 5.2, Opus 5.6, Sonnet 5.6, Haiku 5.5), and opencode agents `ro`/`sh` for every model. Claude Code runs its own tools, so `provider/launch.js` reads the agent's access from the tools opencode offers on each call (no edit tool: no Edit/Write; no shell tool: no Bash; nothing offered: read only). A chat keeps one Claude session: `launch.js` resumes it on the next message and sends only what is new; when the two histories may differ (edit, revert, summary, another model in between, a call that did not finish) the call starts a new session with the whole chat (ADR 0006). MCP servers reach Claude through a bridge, because Claude Code never sees the servers opencode holds and opencode tells a provider neither the agent of a call nor its permissions: the generated config gives the Claude provider a `bridge` (every server in Claude Code's form, which variant agent may use which), `agents.sh run` records the agent of each Claude session in `<state>/claude-sessions/<session>`, and `provider/mcp.js` starts Claude Code with exactly that agent's servers. Claude Code starts its own copy of a server, in the session's folder. A Claude chat started in the opencode UI itself, not through `agents.sh`, gets no MCP server. Claude cost in the UI is an estimate from list prices.
- Claude runs through `provider/` (`ai-sdk-provider-claude-code@3.7.1` + a one-export wrapper: opencode picks a package's first `create*` export and the raw package's first is an error helper). Each Claude run carries ~45k tokens of Claude Code system prompt (cached), so a trivial Haiku run costs about 1c and a Sonnet one 10-20c: use `flash` for tiny jobs.
- `agent-rules.md` (loaded through `instructions` in `opencode.json`) tells every delegated agent: read in slices, never re-read a file, no hanging commands, no identical retries. It exists because run logs showed 419 truncated reads, one file read 26 times, and 11 shell timeouts (exit 143).
- The `opencode` free-model provider is disabled (free limit 429 and region 403 failures when the UI defaulted to it); the default model is DeepSeek Flash.
- `agents.sh` never restarts the service while sessions are running (a restart aborts them); `run` retries once on `Model unavailable` / `No endpoints found` routing errors.
- `opencode run` hangs on an inherited stdin before creating its session; `agents.sh` closes stdin.

## Prompt caching (required: without cache hits, delegating is not worth it)
User directive 2026-11-02. Every run prints `cache_hit=N%`. A long run under ~70% means the cache is broken: find out why before delegating more.
- OpenRouter caches per provider. `opencode.json` pins each model to the same providers in the same order. A model missing from it gets routed freely and misses the cache when OpenRouter switches provider. Add it before using it.
- Keep one session per role across rounds (`-s`). `team` does this for writer and reviewer, so a fix round only pays for what changed.
- Keep the start of a prompt the same between runs and put what changes at the end. Gemini's cache lasts only minutes, so a cold first call pays full price (~$0.02).

## Coding: writer + reviewer (`agents.sh team`)
User directive 2026-11-02: coding goes to a cheap, fast writer (DeepSeek v4.1 Flash, tier rw) reviewed by Gemini 4 Argon (tier sh: it can run the checks but not edit, same session across rounds). The session model writes the brief and reads the verdict. On PASS, trust it and report; open the diff only for risky areas (auth, deletes, money, data migrations) or when the review looks thin.
```bash
agents.sh team -d /path/to/repo -b brief.md          # detached; log ends "[agents] exit=N"
agents.sh team -d repo -r 2 -o <scratchpad>/team brief.md   # foreground, max 2 rounds, logs in -o
agents.sh run -t rw -m flash brief.md                 # writer only, no review
```
- Loop: writer edits → `git diff` of this run only (against a snapshot of the tree, so earlier uncommitted work is left out) → Gemini reviews and runs the checks the brief names → FAIL findings go back to the same writer session until PASS or `-r` rounds (default 3).
- Output is a few lines: `[team] verdict=PASS rounds=N out=DIR`, diff path and shortstat, the review (`VERDICT`, `path:line: problem. fix.` lines, `TESTS:`), cost. Transcripts, `diff.patch` and reviews stay in the out dir; read them only when something fails.
- Brief = work order: files and line hints, exact behaviour, what not to touch ("working tree has uncommitted changes: do not revert"), "do not commit", "never hand-edit generated files, run X to regenerate", and the verify commands. The reviewer uses those same commands.
- `-w pro` for harder work; `-v sonnet` (or any model) to change the reviewer.
- The user runs heavy tests (Docker, real torrents) themselves. Briefs say to skip those.
- Auto mode's classifier may block runs as "Create Unsafe Agents" when agents get bypass-permission flags; the tiers use explicit tool allowlists instead, which it accepts. If a run is blocked, ask the user; don't work around it.

## Images (OpenRouter)
Claude can't draw raster images. `agents.sh image` has a cheap agent run `image.py` (OpenRouter image models, key from `~/.config/qove/openrouter.env`), so the run, the saved paths and the cost line appear in the UI.
```bash
agents.sh image -o <outdir> -n 3 "prompt"                             # Nano Banana 2.1 (default)
agents.sh image -m google/gemini-3-pro-image -o <outdir> "prompt"     # best detail
agents.sh image -r ref.png -o <outdir> "make the background darker"   # edit / follow a reference
agents.sh image -l                                                    # list image models
```
- Prints saved PNG paths; the image cost is on the `[image]` line (the agent's own cost is extra, under 1c). Each call is a paid generation: one precise prompt, `-n` variants, not many retries.
- Output is raster: for icons and logos, use it for concepts, then redraw the chosen one as SVG.

## Local zero-token tier (OpenClaw + qwen)
User directive 2026-07-14: for trivial-to-simple labor, prefer the on-device model (qwen3.6 via OpenClaw/ollama) — zero API tokens. It can do agentic work (read/write/edit/exec tools), but keep tasks simple; it is slower. Not shown in the web UI.
```bash
openclaw agent --local -m "work order here"
openclaw capability model run --local --model "ollama/qwen3.6:latest" --prompt "..."
```
- Tiering: qwen for trivial (text transforms, small edits, single-file lookups); `agents.sh run -m sonnet` for multi-step repo surveys; session model for judgment.
- One failure 2026-07-14: `No callable tools remain after resolving explicit tool allowlist`; if it recurs, use `agents.sh run -m haiku`.

## Common Mistakes
- Vague prompt → cheap model wanders → costs more than it saved. Write it like a work order.
- Tier `rw` for a read-only survey. Use the lowest tier the task needs.
- Delegating judgment ("should we…?") — cheap answer, expensive cleanup.
- MCP servers are not wired to the delegated agents; they get the built-in tools of their tier only.
