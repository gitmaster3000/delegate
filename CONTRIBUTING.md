# Contributing

Thank you for looking. Bug reports, ideas, workflows and code are all welcome, also small ones.

## Report a bug or an idea

Open an issue and say what you did, what you expected and what happened. For a run that went wrong, add the step's error from the dashboard. Remove keys and private text first.

Security problems go to a [private report](SECURITY.md), not an issue.

## Set up

You need Python 3.12, Node 22 and Claude Code, on a Mac, Linux or WSL.

```bash
git clone https://github.com/gitmaster3000/delegate.git
cd delegate
pip install -r mcp/requirements.txt pytest ruff
claude --plugin-dir .
```

If you already use Delegate, keep your own runs apart while you try things: set `DELEGATE_STATE` to an empty folder.

To see the dashboard alone:

```bash
DELEGATE_STATE=/tmp/delegate-dev python3 skills/delegating-to-cheap-models/report.py --port 49400
```

## Run the tests

```bash
python3 -m pytest tests -q
node --test tests/*.test.js
claude plugin test .
ruff check --select E9,F63,F7,F82 mcp skills tests daemon
```

No test calls a model or costs money: they use stand-ins such as `tests/fake_agents.sh`.

## Add a workflow

This is the easiest way to help.

1. Write a YAML file in `workflows/`. The [guide](docs/guide.md#workflows) explains every kind of step.
2. Check it: `python3 mcp/engine.py validate workflows/<name>.yaml`
3. Run it once on a real job.
4. Add a row to the table in `docs/guide.md`.

It should work in anyone's project: no paths, names or accounts of your own.

## Send a change

- One change per pull request. For something large, open an issue first.
- Add a test that fails without your change.
- Update the documents if people will notice the change, and add a line under "Unreleased" in `CHANGELOG.md`.
- Write what people read in short, plain sentences.
- Code written with AI is fine. Read it and test it before you send it.

[AGENTS.md](AGENTS.md) shows where things are in the code. By contributing you agree that your work is under the [MIT license](LICENSE).
