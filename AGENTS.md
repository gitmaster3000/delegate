# For AI agents working on this code

Delegate is a Claude Code plugin. A Python engine runs workflows of steps, a local web page shows them, and a small MCP server lets Claude start and follow them. People read [README.md](README.md); how to contribute is in [CONTRIBUTING.md](CONTRIBUTING.md).

## Where things are

| Path | What |
|---|---|
| `mcp/server.py` | The MCP tools Claude calls (`workflow_run`, `task_run`, ...) |
| `mcp/engine.py` | Runs a workflow; each run is its own process |
| `mcp/steps/` | One file per kind of step |
| `mcp/questions.py` | What runs ask, and the answers |
| `mcp/engines.py`, `mcp/native.py` | OpenCode, Claude Code and Codex as engines |
| `mcp/wave.py` | Many tasks from one plan, merged and checked |
| `skills/delegating-to-cheap-models/agents.sh` | Starts one agent turn |
| `skills/delegating-to-cheap-models/report.py`, `report.html` | The dashboard: server and page |
| `hooks/register.tsx`, `types/index.d.ts` | The runs pane in Claude Code |
| `daemon/` | `qove-daemon`: runs agents through your own Claude Code or Codex |
| `workflows/`, `delegate-agents/` | The workflows and agents that come with it |
| `extension/` | The Chrome extension |

A run's files are in `~/.local/state/delegate/runs/<run_id>/`: `state.json`, `events.jsonl` and `steps/`.

## Commands

```bash
python3 -m pytest tests -q                                # everything in Python
python3 tests/test_questions.py                           # one file
node --test tests/*.test.js                               # the map
claude plugin validate . && claude plugin test .          # the pane
python3 mcp/engine.py validate workflows/<name>.yaml
```

## Rules

- Never use the real state folder in a test or a trial. Tests import `tests/_env.py`; elsewhere set `DELEGATE_STATE` to an empty folder.
- Never stop, restart or change runs you did not start.
- No test may call a model or need a key. Use `tests/fake_agents.sh` and `tests/fake_engine.py`.
- Never print or save a key. Secrets go through `mcp/vault.py`.
- The MCP tools must not let a model create or change workflow files. That is on purpose.
- The dashboard answers on this computer only, and every POST needs its token. Keep both.
- The dashboard is plain HTML, CSS and JavaScript in one file, without a build step. Use its colour and spacing tokens, and check the day and night themes at 375 px width.
- A new kind of step is a new class in `mcp/steps/`, not a branch in the engine.
- Anything new stays out of the way until somebody uses it.
- Text people see: short, plain sentences.

Comments that mention `docs/adr` point to design notes that are not published.
