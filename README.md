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

## What it does

- **Workflows** mix AI agents, your own scripts, decisions, repeats and questions to you. They are text files you can also edit on a map.
- **Agents side by side:** 2 to 8 at the same time, each on its own model.
- **Your own plans:** agents can run on your Claude or ChatGPT plan instead of paid credit, through the included [daemon](daemon/README.md).
- **Website tests:** several agents use your site in their own Chrome windows and return one table of what broke.
- **Limits** per day, month or run stop work before it costs more than you want.
- **Control:** talk to an agent while it works, pause it, or restart from any step with another model.

Everything it can and cannot do is in the [feature list](docs/features.md).

## Good to know

- Agents work on your computer and can change files. Use projects you can restore.
- Prompts and code go to the companies whose models you choose.
- It has been used mostly on a Mac.

## More

- [User guide](docs/guide.md): workflows, every kind of step, agents, costs
- [Reference](docs/reference.md): file format, tools, settings, command line
- [Security](SECURITY.md) and [changes](CHANGELOG.md)

Found a bug or have an idea? Open an issue. To work on the code, clone the repository and start Claude with `claude --plugin-dir <folder>`; `python3 -m pytest tests` and `node --test tests/*.test.js` run the tests. Comments that mention `docs/adr` point to design notes that are not published.

## License

[MIT](LICENSE)
