# Delegate: user guide

## What it is

Delegate lets Claude hand work to other AI models, usually cheaper ones, while Claude stays in charge. You follow every step, chat and cost on a dashboard on your own computer.

You can hand over work in two ways:

- **A task:** one agent does one job that you describe in plain words.
- **A workflow:** a saved recipe of several steps. Some steps use AI, some run code, some wait for you.

## The words used here

| Word | Meaning |
|---|---|
| **Agent** | An AI model with instructions and permissions, such as a writer or a reviewer |
| **Step** | One thing a workflow does |
| **Workflow** | A saved list of steps, kept as a text file |
| **Run** | One time a task or workflow was started |
| **Input** | What you fill in at the start, such as a brief or a web address |
| **Engine** | The program that runs the agent: OpenCode, Claude Code or Codex |

## Start your first job

Ask Claude in the **Code** tab, in your own words:

> Have a cheap model list every TODO in this project.

> Run write-review: add a dark mode switch to the settings page. Check it with `npm test`.

> Have 3 agents test http://localhost:3000 for 3 minutes.

Claude starts the run and gives you a link to it. You can also press **New run** on the dashboard, or **New task** in the runs pane (`/delegate-runs`).

By default a run works in its own copy of your project, on its own git branch. Your files stay as they are until you take the result over. If you turn git off in Settings, or a workflow says `worktree: false`, it works in your folder directly.

---

## Workflows

### The kinds of step

A workflow can mix all of these.

| Step | Who does the work | Use it for | Costs AI money |
|---|---|---|---|
| **Agent** (`agent`) | An AI model | Writing, reviewing, planning, research | Yes |
| **Code** (`shell`) | Your computer | Tests, builds, scripts in Python, Node or anything you can start from a terminal | No, unless the script calls a model |
| **Changes** (`diff`) | Delegate | Recording which files changed, so a reviewer can read it | No |
| **Decision** (`decide`) | An AI model | Choosing the next path from fixed answers | Yes, one short call |
| **Person** (`person`) | You | Approving, choosing a picture, saying what to change | No |
| **Side by side** (`parallel`) | 2 to 8 AI agents at the same time | Several reviews or searches at once | Yes, each agent |
| **Repeat** (`loop`) | The steps inside it | Fix and check again, up to 3 rounds | Only its agent steps |
| **Workflow** (`workflow`) | Another saved workflow | Reusing a recipe inside another | What that workflow costs |

**A good rule:** use code for anything with one right answer, and an agent for anything that needs judgement. Code is free, fast and gives the same result each time.

### Agent step

```yaml
- id: write
  agent: writer                 # a named agent
  prompt: "{{vars.brief}}"
```

Or choose the model and permission yourself:

```yaml
- id: summary
  agent: {model: flash, tier: ro}
  prompt: "Summarise the README in five lines."
```

| Permission | The agent can |
|---|---|
| `ro` | Read and search files, and read web pages |
| `sh` | Also run commands |
| `rw` | Also edit files |

`sh` has no editing tools, but a command can still change files. The Codex engine always has full access.

### Code step

Any command or script. No AI is involved.

```yaml
- id: tests
  shell: npm test

- id: report
  shell: python3 scripts/report.py "$VAR_month"
```

- It passes when the command ends normally, and fails when it ends with an error.
- Inputs arrive as `$VAR_name`. Results of earlier steps arrive as `$STEP_id_OUTPUT`.
- It can choose the next path by printing `SIGNAL: <word>` as its last line.

### Changes step

```yaml
- id: changes
  diff: true
```

A later agent can then read the file at `{{run.diff}}`.

### Decision step

A model must answer with exactly one of your words. Each word leads somewhere.

```yaml
- id: size
  decide: "Is this a small fix or a big change?"
  given: "{{vars.brief}}"
  signals: [small, big]
  next: {small: write, big: plan}
```

### Person step

The run stops and waits for you. It can show text or pictures.

```yaml
- id: approve
  person: "Publish this?"
  show: "{{steps.draft.output}}"
  signals: [publish, stop]
  next: {publish: publish, stop: end}
```

Answer under **Needs you** at the top of the dashboard, or in the Claude Code chat that started the run: the question arrives there too, and the first answer counts. A person step cannot sit inside a repeat, or in a workflow started by another workflow.

![The Needs you list: an agent's question with a text box, and a yes or no choice](images/needs-you.png)

### When an agent has a question

An agent that cannot go on without something only you know asks you, in the same two places. The same works for a plan that needs your yes. Type the answer, such as "1a, 2b", and it goes on in the same chat. If nobody answers in 30 minutes, it decides by itself and says what it assumed.

Every run's agents follow the same rules (`skills/needs-you/SKILL.md`), so you are not flooded:

- They ask only what changes their work and is not in the files.
- They put everything into one message, at most 3 in a step.
- They give the background, the choices, what they recommend, and what they do if you say nothing.

Questions from several runs that arrive together come into the Claude Code chat as one message.

### Side by side step

Two to eight agents work at the same time. Each has its own model, engine, chat, log and cost.

```yaml
- id: panel
  min_ok: 2                       # optional: enough when 2 of the 3 finish
  parallel:
    - id: security
      agent: {model: sonnet, tier: ro}
      prompt: "Look for security problems in {{run.diff}}"
    - id: tests
      agent: {model: flash, tier: ro}
      prompt: "Which tests are missing for {{run.diff}}?"
    - id: wording
      agent: {model: gemini, tier: ro}
      prompt: "Check the texts people will read in {{run.diff}}"
- id: verdict
  agent: {model: sonnet, tier: ro}
  prompt: "Sum up these three reviews: {{steps.panel.output}}"
```

- The next step starts when all of them have ended. One failing does not stop the others.
- `{{steps.panel.security.output}}` is one agent's answer, `{{steps.panel.output}}` is all of them.
- They share one folder, so do not let two of them edit the same files.
- It cannot sit inside a repeat.

### Repeat step

```yaml
- id: build
  loop: {}
  max: 3
  until: {step: review, matches: "^VERDICT: PASS"}
  steps:
    - id: write
      agent: {name: writer, session: writer}
      prompt: "{{vars.brief}}"
      prompt_retry: "Fix these problems: {{steps.review.output}}"
    - id: review
      agent: reviewer
      prompt: "Check the work against: {{vars.brief}}"
```

`session: writer` lets the writer remember earlier rounds. If the last round does not pass, the run fails. Add `on_exhausted: continue` to go on instead.

### Workflow step

```yaml
- id: docs
  workflow: document-review
  vars: {task: "Update the docs for {{vars.brief}}"}
```

### How steps are connected

Steps run from top to bottom.

- A step uses variables in double braces, such as `{{vars.brief}}`. See the table below.
- `next:` jumps to another step, or to `end`.
- `on_error: continue` goes on when a step fails. `timeout:` sets its longest time in seconds; the default is 30 minutes.

### Variables

You name a workflow's variables under `vars:`, with a default, or `null` when it must be given. Whoever starts a run fills them in.

| Variable | What it is | In a code step |
|---|---|---|
| `{{vars.brief}}` | A variable of the workflow | `$VAR_brief` |
| `{{steps.review.output}}` | What an earlier step answered (also `.status`) | `$STEP_review_OUTPUT` |
| `{{run.id}}` | The run's own number | `$RUN_ID` |
| `{{run.origin}}` | The folder the run was started from | `$RUN_ORIGIN` |
| `{{run.diff}}` | The file with the changes a Changes step collected | `$RUN_DIFF` |
| `{{loop.i}}`, `{{loop.max}}` | The round of a repeat, and the most there can be | |

- **Library:** a workflow lists its variables and which steps use each one. Pick a step to see what it uses.
- **Runs:** **More > Show run request** lists every variable of the run with its value. A step's **Details** shows its own, and the prompt with all of them filled in.
- Variables stay the same during a run. To change one, restart the run with another value: ask Claude, "restart that run with a different brief".

### A complete example

It mixes agents, code and a person: an agent writes release notes, code checks their length, you approve, code saves the file.

```yaml
name: release-notes
description: Drafts release notes, checks them, asks you, then saves them.
vars:
  since: null          # required: a git tag, such as v1.2.0
steps:
  - id: commits                                    # code
    shell: git log --oneline "$VAR_since"..HEAD
  - id: draft                                      # agent
    agent: {model: flash, tier: ro}
    prompt: |
      Write release notes for users, at most 200 words, from these commits:
      {{steps.commits.output}}
  - id: length                                     # code
    shell: test "$(printf '%s' "$STEP_draft_OUTPUT" | wc -w)" -le 200
  - id: approve                                    # person
    person: "Save these release notes?"
    show: "{{steps.draft.output}}"
    signals: [save, stop]
    next: {save: save, stop: end}
  - id: save                                       # code
    shell: printf '%s\n' "$STEP_draft_OUTPUT" > RELEASE_NOTES.md
properties:
  - name: nothing is saved before you are asked
    only_after: {what: save, first: approve}
output: "{{steps.draft.output}}"
```

### Make your own

1. Ask Claude: *"Write me a Delegate workflow that…"*, or start from the example above.
2. Save it as `~/.local/state/delegate/workflows/<name>.yaml`.
3. Open **Library** on the dashboard to see it as a map. There you can add, change, move and delete steps.
4. Start it from there, or ask Claude to run it by name.

To change a ready-made workflow, edit it in the Library and save. That makes your own copy, and you can go back to the original.

### Start it by itself

```yaml
triggers:
  - every: weekdays 08:00
    dir: ~/Projects/shop
  - file: {folder: ~/Inbox, pattern: "*.pdf", var: document}
    dir: ~/Projects/shop
```

Times can be `15 minutes`, `hour`, `day 08:00`, `weekdays 08:00` or `monday 09:30`. For a file trigger, the workflow needs an input with the name in `var`.

A trigger is off until you switch it on in the Library. It only works while the dashboard is running.

### Rules that must always hold

With `properties:` you state what must be true on every possible path. Delegate checks this before a run starts and refuses a workflow that can break it.

| Rule | Meaning |
|---|---|
| `never` | This never happens |
| `only_after` | This happens only after that |
| `at_most` | This happens at most so many times |
| `eventually` | Every run that passes has done this |
| `always_followed` | After this, that always follows |

---

## Ready-made workflows

| Workflow | Give it | You get | Kinds of step |
|---|---|---|---|
| `quick-task` | A job | The answer or the change | Agent |
| `write-review` | A brief, and your test command | Checked and reviewed code | Agents, code, changes, repeat |
| `write-review-docs` | The same | The same, then the docs | Agents, code, changes, repeat |
| `document-review` | What to document | Docs checked against the code | Agents, changes, repeat |
| `draft-feedback` | What to write | A text improved by a critic | Agents, repeat |
| `quick-image` | A description | Pictures | Code that calls an image model |
| `image-generate` | A description | Pictures improved by a critic | Code, agent, repeat |
| `game-asset` | A look and sizes | A 3D model, a Blender file and an FBX | Agents, code, person, repeat |
| `swarm-test` | A web address | One table of what broke | Code that starts the testers, agent |
| `wave` | A plan with many tasks | All tasks done in parallel, merged and checked | Code that starts other workflows and asks an agent if needed |

`write-review`, step by step:

![write, changes, checks, review, and again until it passes](images/workflow-write-review.png)

`game-asset`, with two moments where you choose:

![pictures, your choice, plan, build and review, your approval, export](images/workflow-game-asset.png)

### Swarm test

Up to 8 agents use your website at the same time, each in its own Chrome window. They click and type like a visitor. Another agent merges their reports into one table: the problem, how bad it is, who found it and how to repeat it.

- Give each tester a job, or let Delegate give them roles such as first-time visitor or keyboard-only user.
- If the site needs a login, sign in once by hand with a test account. No password reaches a model.
- They read text, structure and errors. They do not judge the look or hear sound.

### Wave

For several related tasks. Claude writes the plan, with the files and checks for each task. Independent tasks run in parallel, and each is checked before it is merged onto the wave's own branch. You decide when that branch goes into your project.

---

## Agents

| Agent | Job | Model | Permission |
|---|---|---|---|
| Planner | Turns a brief into an exact plan | Claude Sonnet | Edit |
| Writer | Does the work from the plan | DeepSeek Flash | Edit |
| Reviewer | Judges the work, never edits | Claude Sonnet | Run commands |
| Scout | Finds and sums up | Claude Haiku | Read only |
| Coordinator | Decides what to do when a wave task gets stuck | Claude Sonnet | Run commands |

Under **Library > Agents** you can change these or make your own: instructions, model, engine, permission, tools, skills and memory. Memory can be for all projects or for one.

![The Reviewer agent: engine, model, access, memory and instructions](images/agents.png)

### Use the plans you already pay for

Agents can run on your Claude or ChatGPT plan instead of paid API credit. The included daemon starts the Claude Code or Codex program you are already signed in to. **Settings > Daemon** shows which of them it found.

- Pick the **Claude Code** or **Codex** engine for a task, a step or an agent.
- The run costs plan quota, not dollars. The dashboard shows the two apart.
- **Usage > Subscription quota** shows how much of each plan is left and when it resets, for every account you add.

You can mix them in one workflow: a cheap API model writes, and Claude on your plan reviews.

### Engines

| Engine | Runs | Good to know |
|---|---|---|
| **OpenCode** | Any model | The default |
| **Claude Code** | Claude | Uses your own plugins and skills, so each turn costs more. |
| **Codex** | OpenAI models | Uses your own sign-in and has full access. |

---

## The dashboard

| Page | What you do there |
|---|---|
| **Runs** | Start work, follow it, answer questions |
| **Library** | See and change workflows and agents |
| **Usage** | See spend, set limits, check plan quota |
| **Settings** | Defaults, the daemon, secrets, connected tools, website logins |

The three buttons at the top right switch between day, night and your computer's own theme.

![A run that waits for an answer, with its map](images/run.png)

### Follow and steer a run

Open a run to see its map. Pick a step for its details, log and chat.

| You want to | Do this |
|---|---|
| Correct the agent while it works | Write in its **Chat** |
| Hold the run | **Pause** |
| End it | **Stop run**; you can resume it later |
| Go on after a failure | **Retry run** or **Resume run**; finished steps are kept |
| Redo from one step | Ask Claude: *"Restart this run from the write step with Sonnet"* |
| Take work the reviewer did not pass | Ask Claude: *"Accept this run as it is"* |

Claude can do all of these for you. The last two have no button on the dashboard.

### Costs and limits

- **Spend** shows cost by day, model and session.
- **Budgets** sets limits per day, month or run. A used-up limit stops new runs, and running work is checked every 10 seconds while the dashboard is open.
- Work on a subscription shows as plan use, not dollars.
- `/delegate-budget` shows what you have spent, in the chat.

### Connected tools and secrets

Under **Settings** you can add other tool servers (MCP). Agents get none of them, and no browser, unless you switch them on for a run, a workflow or an agent. Secrets are kept in the macOS keychain, or in a private file on Linux, and are never shown again.

---

## Good to know

- **Agents work on your computer.** They can change files and run commands, so use projects you can restore.
- **The dashboard is local, the models are not.** Prompts and code go to the companies whose models you choose.
- **A passed review is not a guarantee.** Read risky changes yourself, such as payments, sign-in or deleting data.

| Problem | Try |
|---|---|
| A run says it was not started because of the budget | Raise the limit under **Usage > Budgets** |
| A run waits | Answer under **Needs you**, or in the chat that started it |
| The review never passes | Ask Claude to restart the writer step with a stronger model |
| An engine is not in the list | Install Claude Code or Codex and sign in, then look at **Settings > Daemon** |
| The dashboard does not open | Run `/delegate-runs`, which starts it |
