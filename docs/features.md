# Delegate: what it can and cannot do

## It can

**Hand off work**
- Give one agent a job in plain words, from Claude, the runs pane or the dashboard
- Continue the same chat later; the agent remembers it
- Limit each agent to reading, running commands, or editing files
- Give each run its own copy of your project, on its own git branch

**Run workflows**
- Mix seven kinds of step, and call other workflows as an eighth:
  - **Agent:** an AI model does a job
  - **Side by side:** 2 to 8 agents work at the same time, each on its own model
  - **Code:** your own script or command runs, with no AI cost
  - **Decision:** a model picks the next path from your answers
  - **Person:** the run waits for you to approve, choose or comment
  - **Repeat:** steps run again until a check passes, up to 3 rounds
  - **Changes:** collects what changed, for a reviewer to read
- Let an agent ask you when it is missing something, or show you a plan first, and go on with your answer
- Bundle questions into one message, with background, choices and a recommendation
- Show a workflow's variables, their values in a run, and which steps use them
- Answer questions in the dashboard or in the Claude Code chat that started the run
- Send questions to your own program, when that is what started the run
- Run any script: Python, Node, Bash, tests or builds
- Take different paths depending on a result
- Start on a schedule, or when a file appears in a folder
- Refuse a workflow that could break a rule you set
- Show each workflow as a map, where you can add, change, move and delete steps

**Do these jobs with ready-made workflows**
- Write code, test it and have it reviewed
- Write documents and check them against the code
- Draft any text and improve it with a critic
- Make images
- Make a 3D game model, with files for Blender and Unreal
- Test a website with up to 8 agents at once
- Carry out many tasks in parallel from one plan, then check and merge them

**Use the plans you already pay for** (through the included daemon)
- Run agents on your Claude or ChatGPT plan instead of paid API credit
- Mix plan and API models in one workflow
- Show what is left of each plan and when it resets, for several accounts
- Show which projects, chats and skills use your Claude quota

**Use many models and agents**
- Use DeepSeek, Gemini, Claude, OpenAI and other OpenRouter models, chosen per step
- Run through OpenCode, Claude Code or Codex
- Use five ready agents, or make your own with instructions, tools, skills and memory

**Use a browser**
- Open websites in its own Chrome window, and click, type and drag
- Show you its pointer, step and cost while it works
- Use a login you made once by hand

**Follow and control**
- Show every step, log, chat and cost live
- Message an agent while it works
- Pause, stop, resume, or restart from any step with another model
- Switch between day, night and your computer's theme
- Show runs beside your chat in the Claude desktop app

**Control costs**
- Show spend by day, model and session
- Stop work at a limit per day, month or run

**Connect**
- Use other tool servers (MCP), and keep their secrets in the macOS keychain
- Install with one line on Mac, Linux, or Windows through WSL

## It cannot

- Run in the cloud, or while your computer is off
- Work in the normal Claude chat; it needs Claude Code or the Code tab
- Run on Windows without WSL
- Work offline
- Share a dashboard or runs with a team
- Be opened from your phone or another computer
- Run a schedule while the dashboard is closed
- Run code steps side by side; only agents can
- Repeat more than 3 rounds, or put a repeat or side by side agents inside a repeat
- Put a person step inside a repeat (an agent there can still ask you)
- Hear sound or judge the look of a website in a swarm test
- Use a Claude or ChatGPT plan unless Claude Code or Codex is installed and signed in
- Merge finished work into your main branch for you
