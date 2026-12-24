# Delegate

**Let Claude hand work to cheaper AI models, and watch every step.**

Delegate is a free plugin for Claude Code. Claude stays in charge and gives jobs to other models: DeepSeek, Gemini, Claude, OpenAI or any model on OpenRouter. A second model checks the work. You see each step, chat and cost on a page on your own computer.

![A run that waits for an answer: three agents reviewed side by side, and the map shows what comes next](docs/images/run.png)

## Install

**Mac or Linux**, in a terminal:

```bash
curl -fsSL https://raw.githubusercontent.com/gitmaster3000/delegate/main/install.sh | bash
```

**Windows:** run `wsl --install` in PowerShell, restart, open Ubuntu and run the same line there.

It installs what is missing in your home folder and asks for an [OpenRouter key](https://openrouter.ai/keys). You can skip the key if you only use your Claude or ChatGPT plan. Then quit and reopen Claude, and open the **Code** tab or start `claude` in a terminal.

## Try it

Ask Claude in your own words:

> Have a cheap model list every TODO in this project.

> Run write-review: add a dark mode switch to the settings page. Check it with `npm test`.

> Have 3 agents test http://localhost:3000 for 3 minutes.

## See it

**A question reaches you on every page**, and in the Claude Code chat that started the run.

![The Needs you list with an agent's question and a yes or no choice](docs/images/needs-you.png)

**Workflows are maps you can edit.** This one writes code, runs your tests and has a second model review it, up to three times:

![The write-review workflow: write, changes, checks, review, and again until it passes](docs/images/workflow-write-review.png)

**Costs per day and model**, with plan usage shown apart from paid credit.

<details><summary>More pictures: a 3D game asset, a website test, agents, night theme</summary>

A game asset: you pick a picture, agents build and check the model, you approve it.

![The game-asset workflow](docs/images/workflow-game-asset.png)

A website test by several agents:

![The swarm-test workflow](docs/images/workflow-swarm-test.png)

Agents, each with its own role, model, access, tools and memory:

![The Reviewer agent and its settings](docs/images/agents.png)

![The Library in the night theme](docs/images/night.png)

</details>

## What it does

- **Workflows** mix AI agents, your own scripts, decisions, repeats, questions to you and other workflows. They are text files you can also edit on a map. Ten come with it, for code, documents, images, game models and website tests.
- **Agents with a role:** each has its own instructions, model, tools, skills and memory.
- **Agents side by side:** 2 to 8 at the same time, each on its own model.
- **Your own plans:** agents can run on your Claude or ChatGPT plan instead of paid credit, through the included [daemon](daemon/README.md).
- **Website tests:** several agents use your site in their own Chrome windows and return one table of what broke.
- **Limits** per day, month or run stop work before it costs more than you want.
- **Control:** talk to an agent while it works, pause it, or restart from any step with another model.

Everything it can and cannot do is in the [feature list](docs/features.md).

## Good to know

- Agents work on your computer and can change files. Use projects you can restore.
- Prompts and code go to the companies whose models you choose.
- It has been used mostly on a Mac, with Claude Code in the Claude desktop app.
- The tools are a standard MCP server (`bin/delegate-mcp`), so another program that speaks MCP could drive them. That is not tested yet, and the side pane is only for Claude Code.

## More

- [User guide](docs/guide.md): workflows, every kind of step, agents, costs
- [Reference](docs/reference.md): file format, tools, settings, command line
- [Security](SECURITY.md) and [changes](CHANGELOG.md)
- [Contributing](CONTRIBUTING.md), and [AGENTS.md](AGENTS.md) for AI agents that work on this code

Found a bug or have an idea? Open an issue. Feedback is very welcome.

## License

[MIT](LICENSE)
