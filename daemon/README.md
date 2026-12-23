# qove-daemon

The small program that lets Delegate run agents on **your own Claude or ChatGPT plan**. It comes with Delegate, so there is nothing extra to install, and **Settings > Daemon** shows what it found.

It starts the real `claude` or `codex` program that you installed and signed in to. It never reads or stores your sign-in. It needs Python 3.9 or later and nothing else.

Despite the name it does not stay running: each command does one thing and ends.

```bash
bin/qove-daemon runtime list                        # which of the two are installed
echo "Sum up README.md" | bin/qove-daemon runtime run claude --model haiku --access ro
bin/qove-daemon runtime usage claude                # what is left of the plan
```

`runtime run` does one turn and prints one JSON line with the answer, the token counts and a `session_id`. Pass that id to `--resume` to continue the chat.

| Option | Meaning |
|---|---|
| `--access ro`, `sh`, `rw` | Read only, also the shell, also edit files. Codex only has `rw` |
| `--dir` | The folder to work in |
| `--system-file`, `--mcp-config`, `--mcp-strict` | Extra instructions and tool servers for this turn |
| `--deny-tool`, `--engine-arg` | Take a tool away; pass a switch on to the program |
| `--events`, `--raw-log` | Files that get each event, and everything the program prints |

Exit code 0: it worked. 1: it ran and failed; the JSON line says why. 2: it could not start; the reason is on standard error. Stopping it (Ctrl-C or SIGTERM) ends everything it started.

`QOVE_CLAUDE_PATH` and `QOVE_CODEX_PATH` name the programs when they are somewhere unusual. `DELEGATE_ENGINE_BIN` makes Delegate use another command in place of this one.
