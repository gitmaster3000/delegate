import { expect, test } from 'claude-code/testing'

const PANE = {
  plugin: 'delegate',
  component: 'Pane',
  requestId: 'delegate-runs',
  props: { title: 'Delegate runs', isFocused: false, bodyColumns: 60, placement: 'dock', scroll: { offset: 0, bodyRows: 30 }, view: {} },
} as const

// the panes the plugin opened, by id
const opened: string[] = []

// A press on a run in the list opens its card there; its "Open chat" opens the run's chat pane, which this mounts,
// as the surface would.
async function openRun($: any, list: any, id: string) {
  if (!(await list.find({ type: 'Button', key: `open-chat-${id}` }))) await list.press({ key: `run-${id}` })
  await list.press({ key: `open-chat-${id}` })
  return $.ui.mount({ ...PANE, requestId: `delegate-run-${id}`, surface: 'desktop' })
}
// opens the run's card in the list and gives the list back
async function expand(list: any, id: string) {
  await list.press({ key: `run-${id}` })
  return list
}

const CARD = {
  id: '20261109-100000-abcd', name: 'Fix the login form', title: 'write-review', workflow: 'write-review', status: 'passed', mark: '✓', tone: 'ok', summary: 'passed', cost: '$0.04', now: '', error: '', elapsed: '17m 16s',
  can_use: ['Nothing extra'], branch: 'delegate/20261109-100000-abcd', worktree: '', pipeline: { steps: [{ id: 'build', status: 'passed' }], caption: 'All 1 step is done' },
  steps: [{ id: 'build', depth: 0, status: 'passed', mark: '✓', tone: 'ok', name: 'build', detail: 'passed in round 2 of 3', state: '', model: '', time: '', cost: '$0.04', error: '', loop: true, can_use: ['Nothing extra'], access: 'edit' }],
  file: '/plugin/workflows/write-review.yaml', dashboard: 'http://localhost:49377/#workflows/20261109-100000-abcd', dismissable: true, kind: 'workflow',
}

const TASK = {
  id: '20261110-100000-abcd', name: 'Summarise the docs', title: 'Task', workflow: 'task', kind: 'task', task: 'Summarise the docs in the folder and list what is missing, in detail, with paths',
  status: 'running', mark: '●', tone: 'run', summary: '0/1 steps', cost: '$0.01', now: 'do', error: '', elapsed: '4s',
  can_use: ['Browser: on (Delegate profile)'], branch: '', worktree: '', pipeline: { steps: [{ id: 'do', status: 'running' }], caption: 'Step 1 of 1 · do' },
  steps: [{ id: 'do', depth: 0, status: 'running', mark: '●', tone: 'run', name: 'do', detail: 'running · DeepSeek Flash', state: 'running', model: 'DeepSeek Flash', time: '', cost: '', error: '', loop: false, can_use: ['Browser: on (Delegate profile)'], access: 'read only' }],
  file: '', dashboard: 'http://localhost:49377/#workflows/20261110-100000-abcd', dismissable: false,
}

function wire($: unknown, on: (name: string, fn: (x: unknown, e: any) => unknown) => void, cards: () => unknown[], argv: string[][] = [], said: unknown = { sent: true },
  chat: unknown[] = [{ role: 'assistant', text: 'All done.', tools: ['read'] }], models: unknown = null, fetchCards: unknown = null) {
  on('command.register', () => ({ value: { command: 'delegate-runs' } }))
  on('ui.open', (_, e) => { opened.push(String(e?.id)); return { value: { isPlaced: true } } })
  on('env.get', () => ({ value: '/home/me' }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('fs.read', () => ({ value: JSON.stringify({ url: 'http://localhost:49377/#workflows', python: 'python3', cards: '/plugin/cards.py' }) }))
  // The pane reads the runs and chats from the dashboard server first. Here there is no server (or, with `fetchCards`,
  // it answers the cards), so every other test exercises the fall back to cards.py.
  on('http.fetch', (_, e) => {
    const url = String(e?.url ?? '')
    if (fetchCards !== null && url.includes('/wf/cards')) return { value: { status: 200, ok: true, text: JSON.stringify(fetchCards) } }
    return { value: { status: 0, ok: false, text: '' } }
  })
  on('process.run', (_, e) => {
    argv.push([...(e?.argv ?? [])])
    if ((e?.argv ?? []).includes('say')) return { value: { exitCode: 0, stdout: JSON.stringify(said), stderr: '' } }
    if ((e?.argv ?? []).includes('models')) return { value: { exitCode: 0, stdout: JSON.stringify(models), stderr: '' } }
    if ((e?.argv ?? []).includes('chat')) return { value: { exitCode: 0, stdout: JSON.stringify(chat), stderr: '' } }
    return { value: { exitCode: 0, stdout: JSON.stringify(cards()), stderr: '' } }
  })
  on('clock.every', () => ({ value: {} }))
  on('ui.status', () => ({ value: {} }))
}

test('empty: one plain sentence and the way to start something', async ($, on) => {
  wire($, on, () => [])
  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find({ type: 'Text', text: /^No runs yet$/ })).toBeTruthy()
  expect(await ui.find({ type: 'Input' })).toBeTruthy()
  await ui.unmount()
})

test('one row per run: a short name and how long it ran, nothing else until it is opened', async ($, on) => {
  wire($, on, () => [TASK, CARD])
  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find({ type: 'Button', text: /^▼ Running 1$/ })).toBeTruthy()
  expect(await ui.find({ type: 'Button', text: /^▼ Finished 1$/ })).toBeTruthy()
  expect(await ui.find({ type: 'Button', text: /Summarise the docs/ })).toBeTruthy()
  expect(await ui.find({ type: 'Button', text: /Fix the login form/ })).toBeTruthy()
  expect(await ui.find({ type: 'Text', text: /^4s$/ })).toBeTruthy()
  expect(await ui.find({ type: 'Text', text: /^17m 16s$/ })).toBeTruthy()
  // closed rows carry no task text, no workflow name, no cost and no step
  expect(await ui.find({ type: 'Text', text: /in detail, with paths/ })).toBeUndefined()
  expect(await ui.find({ type: 'Text', text: /write-review/ })).toBeUndefined()
  expect(await ui.find({ type: 'Text', text: /\$0\.04/ })).toBeUndefined()
  expect(await ui.find({ type: 'Text', text: /repeats until approved/ })).toBeUndefined()
  await ui.unmount()
})

test('a press on a row opens its card in the list: its steps, one fact line, its actions', async ($, on) => {
  wire($, on, () => [CARD])
  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  ui = await expand(ui, CARD.id)
  expect(await ui.find({ type: 'Button', key: `open-chat-${CARD.id}` })).toBeTruthy()
  // a loop says its rounds in words
  expect(await ui.find({ type: 'Text', text: /^↻ passed in round 2 of 3$/ })).toBeTruthy()
  expect(await ui.find({ type: 'Text', text: /^Workflow · write-review · \$0\.04 · branch delegate\/20261109-100000-abcd$/ })).toBeTruthy()
  expect(await ui.find({ type: 'Link' })).toBeTruthy()
  // the cross on an ended row takes it off the pane
  expect(await ui.find({ type: 'Button', key: `x-${CARD.id}` })).toBeTruthy()
  expect(await ui.find({ type: 'Button', text: /workflow file/ })).toBeUndefined()
  await ui.unmount()
})

test('a running row opens on the step it is on and its live chat', async ($, on) => {
  wire($, on, () => [TASK])
  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  ui = await expand(ui, TASK.id)
  // a task is one conversation: it says which turn it is on, and lists no steps
  expect(await ui.find({ type: 'Button', text: /^▸ Turn 1 · \$0\.01$/ })).toBeTruthy()
  expect(await ui.find({ type: 'Text', text: /^do$/ })).toBeUndefined()
  // its chat pane has the chat whole, with a box to talk to the agent
  ui = await openRun($, ui, TASK.id)
  expect(await ui.find({ type: 'Markdown', text: /All done\./ })).toBeTruthy()
  expect(await ui.find({ type: 'Text', text: /^Used read$/ })).toBeTruthy()
  expect(await ui.find({ type: 'Input', key: `say-${TASK.id}` })).toBeTruthy()
  expect(await ui.find({ type: 'Button', text: /Show chat/ })).toBeUndefined()
  expect(await ui.find({ type: 'Text', text: /read only/ })).toBeUndefined()
  await ui.unmount()
})

test('rows say only what they show: no spoken sentence drawn as the row', async ($, on) => {
  wire($, on, () => [TASK, CARD])
  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find({ type: 'Button', text: /details/ })).toBeUndefined()
  expect(await ui.find({ type: 'Button', text: /, Done,/ })).toBeUndefined()
  await ui.unmount()
})

test('the stop button of a running row stops that run', async ($, on) => {
  const argv: string[][] = []
  wire($, on, () => [TASK], argv)
  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: `stop-${TASK.id}` })
  expect(argv.some(a => a.join(' ') === `python3 /plugin/cards.py stop ${TASK.id}`)).toBe(true)
  // a task has one stop; a workflow can stop its step alone or the whole run
  expect(await ui.find({ type: 'Button', key: `step-stop-${TASK.id}` })).toBeUndefined()
  // a running agent has its stop at the message box too
  ui = await openRun($, ui, TASK.id)
  await ui.press({ key: `chat-stop-${TASK.id}` })
  expect(argv.filter(a => a.join(' ') === `python3 /plugin/cards.py stop ${TASK.id}`).length).toBe(2)
  await ui.unmount()
})

test('Finished folds away and opens again', async ($, on) => {
  wire($, on, () => [CARD])
  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find({ type: 'Button', text: /Fix the login form/ })).toBeTruthy()
  await ui.press({ key: 'finished-toggle' })
  expect(await ui.find({ type: 'Button', text: /Fix the login form/ })).toBeUndefined()
  await ui.press({ key: 'finished-toggle' })
  expect(await ui.find({ type: 'Button', text: /Fix the login form/ })).toBeTruthy()
  await ui.unmount()
})

test('a failed run sits under Blocked with its reason on one line', async ($, on) => {
  wire($, on, () => [{ ...CARD, status: 'failed', mark: '✕', tone: 'fail', summary: 'failed', error: 'build: tests failed' }])
  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find({ type: 'Button', text: /^▼ Blocked 1$/ })).toBeTruthy()
  expect(await ui.find({ type: 'Text', text: /^Failed: build: tests failed$/ })).toBeTruthy()
  await ui.unmount()
})

test('Clear dismisses every finished run', async ($, on) => {
  const argv: string[][] = []
  wire($, on, () => [CARD], argv)

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: 'clear-finished' })
  expect(argv.some(a => a.join(' ') === `python3 /plugin/cards.py dismiss ${CARD.id}`)).toBe(true)
  await ui.unmount()
})

test('/delegate-runs starts the dashboard server', async ($, on) => {
  const argv: string[][] = []
  wire($, on, () => [], argv)

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  argv.length = 0
  await $.command.run({ command: 'delegate-runs' })
  expect(argv.some(a => a.join(' ') === 'python3 /plugin/engine.py ensure-ui')).toBe(true)
})

test('submitting the New task input starts a task', async ($, on) => {
  const argv: string[][] = []
  wire($, on, () => [TASK], argv)

  await $.session.start({ cwd: '/work/here', surface: 'desktop', isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  // with runs shown, the new task fields and the dashboard link are tucked behind one line
  expect(await ui.find({ type: 'Input', key: 'new-task' })).toBeUndefined()
  expect(await ui.find({ type: 'Link' })).toBeUndefined()
  await ui.press({ key: 'composer-toggle' })
  expect(await ui.find({ type: 'Link' })).toBeTruthy()
  await ui.input({ key: 'new-task', text: 'Summarise the docs' })
  const call = argv.find(a => a.includes('task'))
  expect(call).toBeTruthy()
  expect(call!.join(' ')).toContain('Summarise the docs')
  expect(call!.join(' ')).toContain('/work/here')
  await ui.unmount()
})

test('"Show chat" on a finished run draws its agent messages and tool calls', async ($, on) => {
  wire($, on, () => [CARD])

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  ui = await openRun($, ui, CARD.id)
  expect(await ui.find({ type: 'Markdown', text: /All done\./ })).toBeTruthy()
  expect(await ui.find({ type: 'Text', text: /^Used read$/ })).toBeTruthy()
  await ui.unmount()
})

test('a surface without Input or Select draws the runs alone', async ($, on) => {
  wire($, on, () => [TASK])

  await $.session.start({ cwd: '/', surface: 'mobile', isInteractive: true })
  const ui = await $.ui.mount({ ...PANE, surface: 'mobile' })
  expect(await ui.find({ type: 'Button', text: /Summarise the docs/ })).toBeTruthy()
  expect(await ui.find({ type: 'Input' })).toBeUndefined()
  expect(await ui.find({ type: 'Select' })).toBeUndefined()
  await ui.unmount()
})

test('a message the engine refuses is said in a toast, not dropped', async ($, on) => {
  const toasts: string[] = []
  wire($, on, () => [TASK], [], { sent: false, errors: ["step 'do' is still starting; try again in a moment"] })
  on('ui.toast', (_, e) => { toasts.push(String(e?.text ?? e)); return { value: {} } })

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  ui = await openRun($, ui, TASK.id)
  await ui.input({ key: `say-${TASK.id}`, text: 'Also list the tests' })
  expect(toasts.join(' ')).toContain('still starting')
  await ui.unmount()
})

const FLOW = {
  ...CARD, id: '20261109-110000-abcd', chat_step: 'review',
  steps: [
    { ...CARD.steps[0], id: 'write', name: 'write', loop: false, chat: true, model: 'DeepSeek Flash', detail: '' },
    { ...CARD.steps[0], id: 'diff', name: 'diff', loop: false, chat: false, detail: '' },
    { ...CARD.steps[0], id: 'review', name: 'review', loop: false, chat: true, model: 'Gemini', detail: '' },
  ],
}

test('a workflow chat names its step; picking another step reads that chat and a message goes to it', async ($, on) => {
  const argv: string[][] = []
  wire($, on, () => [FLOW], argv)

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  ui = await openRun($, ui, FLOW.id)
  // it opens on the last agent step that ran; steps with no agent are not offered
  expect(await ui.find({ type: 'Text', text: /^review$/ })).toBeTruthy()
  expect(await ui.find({ type: 'Button', key: `pick-${FLOW.id}-diff` })).toBeUndefined()
  expect(await ui.find({ type: 'Text', text: /This step has ended/ })).toBeTruthy()
  await ui.press({ key: `pick-${FLOW.id}-write` })
  expect(argv.some(a => a.join(' ').endsWith(`chat ${FLOW.id} write`))).toBe(true)
  await ui.input({ key: `say-${FLOW.id}`, text: 'Use tabs' })
  const say = argv.find(a => a.includes('say'))
  expect(say!.slice(-3)).toEqual([FLOW.id, 'Use tabs', 'write'])
  await ui.unmount()
})

test('a workflow run whose steps had no agent has no message box', async ($, on) => {
  wire($, on, () => [CARD])

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  ui = await openRun($, ui, CARD.id)
  expect(await ui.find({ type: 'Input', key: `say-${CARD.id}` })).toBeUndefined()
  await ui.unmount()
})

test('the cross takes an ended run off the pane', async ($, on) => {
  const argv: string[][] = []
  // as the plugin does: a dismissed run is no longer among the cards
  wire($, on, () => (argv.some(a => a.includes('dismiss')) ? [] : [CARD]), argv)

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await ui.press({ key: `x-${CARD.id}` })
  expect(argv.some(a => a.join(' ').endsWith(`dismiss ${CARD.id}`))).toBe(true)
  expect(await ui.find({ type: 'Button', key: `run-${CARD.id}` })).toBeUndefined()
  await ui.unmount()
})

test('on the desktop a run is a round card with a soft fill', async ($, on) => {
  wire($, on, () => [CARD])

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  const card = await ui.find({ type: 'Box', key: `row-${CARD.id}` })
  expect(card?.props.borderStyle).toBe('round')
  expect(card?.props.backgroundColor).toBeTruthy()
  await ui.unmount()
})

test('a finished task reads as a conversation: its turns counted, what was sent on the right, no step ticks', async ($, on) => {
  const done = { ...TASK, status: 'passed', mark: '✓', tone: 'ok', turns: 2, dismissable: true,
    steps: [{ ...TASK.steps[0], status: 'passed', mark: '✓' }, { ...TASK.steps[0], id: 'do-2', name: 'do-2', status: 'passed', mark: '✓' }] }
  wire($, on, () => [done], [], { continued: true }, [{ role: 'user', text: 'test' }, { role: 'assistant', text: 'All done.', tools: ['read'] }])

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  ui = await expand(ui, done.id)
  expect(await ui.find({ type: 'Button', text: /^▸ DeepSeek Flash · 2 turns · \$0\.01/ })).toBeTruthy()
  expect(await ui.find({ type: 'Text', text: /^do-2$/ })).toBeUndefined()
  // what each turn cost is one press away, named as turns
  await ui.press({ key: `costs-${done.id}` })
  expect(await ui.find({ type: 'Text', text: /^Turn 2$/ })).toBeTruthy()
  ui = await openRun($, ui, done.id)
  // what was sent is drawn as Markdown too, as what came back is
  expect(await ui.find({ type: 'Markdown', text: /^test$/ })).toBeTruthy()
  expect(await ui.find({ type: 'Markdown', text: /All done\./ })).toBeTruthy()
  expect(await ui.find({ type: 'Input', key: `say-${done.id}` })).toBeTruthy()
  await ui.unmount()
})

test('a chat opens with the prompt the step was sent: cut when long, whole when asked for', async ($, on) => {
  const prompt = 'Do the work. '.repeat(60).trim()
  const chat = [{ role: 'user', text: prompt, tools: [] }, ...Array.from({ length: 12 }, (_, i) => ({ role: 'assistant', text: `reply ${i}`, tools: [] }))]
  wire($, on, () => [FLOW], [], { sent: true }, chat)

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  ui = await openRun($, ui, FLOW.id)
  // the prompt stays first however many messages came after it
  expect(await ui.find({ type: 'Markdown', text: /^Do the work\..*…$/ })).toBeTruthy()
  expect(await ui.find({ type: 'Markdown', text: prompt })).toBeUndefined()
  await ui.press({ key: `prompt-${FLOW.id}/review` })
  expect(await ui.find({ type: 'Markdown', text: prompt })).toBeTruthy()
  await ui.unmount()
})

test('a run says whether it is a task or a workflow, shows its title, and takes a new one', async ($, on) => {
  const argv: string[][] = []
  wire($, on, () => [FLOW], argv)

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find({ type: 'Text', text: /^Workflow$/ })).toBeTruthy()
  ui = await expand(ui, FLOW.id)
  expect(await ui.find({ type: 'Text', text: `Workflow · ${FLOW.workflow}` })).toBeTruthy()
  await ui.press({ key: `rename-${FLOW.id}` })
  // ✕ leaves the title as it was
  expect(await ui.find({ type: 'Input', key: `title-${FLOW.id}` })).toBeTruthy()
  await ui.press({ key: `rename-cancel-${FLOW.id}` })
  expect(await ui.find({ type: 'Input', key: `title-${FLOW.id}` })).toBeUndefined()
  await ui.press({ key: `rename-${FLOW.id}` })
  expect((await ui.find({ type: 'Input', key: `title-${FLOW.id}` }))!.props.submitLabel).toBe('✓')
  await ui.input({ key: `title-${FLOW.id}`, text: 'Fix the login form' })
  expect(argv.find(a => a.includes('title'))!.slice(-3)).toEqual(['title', FLOW.id, 'Fix the login form'])
  expect(await ui.find({ type: 'Input', key: `title-${FLOW.id}` })).toBeUndefined()
  await ui.unmount()
})

test('a new task starts with the model set in Settings; the pane pickers offer the short names', async ($, on) => {
  const argv: string[][] = []
  wire($, on, () => [], argv, { sent: true }, [], { default: 'pro', models: [{ value: 'pro', label: 'DeepSeek Pro' }, { value: 'openrouter/x-ai/grok', label: 'x-ai/grok' }] })

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  const pick = await ui.find({ type: 'Select', key: 'new-model' })
  expect(pick!.props.value).toBe('pro')
  // the pane offers the short names; the long list of every model is the dashboard's
  expect(pick!.props.options.map((o: { value: string }) => o.value)).toEqual(['pro'])
  await ui.input({ key: 'new-task', text: 'Say hi' })
  expect(JSON.parse(argv.find(a => a.includes('task'))!.at(-1)!).model).toBe('pro')
  await ui.unmount()
})

test('a new task picks the engine first and the model after it; the model list is the engine\'s own', async ($, on) => {
  const argv: string[][] = []
  const catalog = { default: 'flash', default_engine: 'opencode', models: [{ value: 'flash', label: 'DeepSeek Flash' }, { value: 'sonnet', label: 'Claude Sonnet' }, { value: 'opus', label: 'Claude Opus' }],
    engines: [{ value: 'opencode', label: 'OpenCode: light start', models: ['flash', 'sonnet', 'opus'] }, { value: 'claude-code', label: 'Claude Code: your own Claude setup', models: ['sonnet', 'opus'] }] }
  wire($, on, () => [], argv, { sent: true }, [], catalog)

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect((await ui.find({ type: 'Select', key: 'new-engine' }))!.props.value).toBe('opencode')
  expect((await ui.find({ type: 'Select', key: 'new-model' }))!.props.value).toBe('flash')
  await ui.select({ key: 'new-engine', value: 'claude-code' })
  const model = await ui.find({ type: 'Select', key: 'new-model' })
  expect(model!.props.options.map((o: { value: string }) => o.value)).toEqual(['sonnet', 'opus'])
  expect(model!.props.value).toBe('sonnet') // flash cannot run on Claude Code: the first model it can run takes its place
  await ui.input({ key: 'new-task', text: 'Say hi' })
  const sent = JSON.parse(argv.find(a => a.includes('task'))!.at(-1)!)
  expect([sent.engine, sent.model]).toEqual(['claude-code', 'sonnet'])
  await ui.unmount()
})

test('runs are listed under the person\'s own groups, and an open run can be moved to one', async ($, on) => {
  const argv: string[][] = []
  wire($, on, () => [{ ...CARD, group: 'Billing' }, { ...TASK, group: '' }], argv)
  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find({ type: 'Text', text: /^Billing$/ })).toBeTruthy()
  expect(await ui.find({ type: 'Text', text: /^No group$/ })).toBeTruthy()
  await ui.press({ key: `run-${TASK.id}` })
  await ui.press({ key: `move-${TASK.id}` })
  await ui.press({ key: `to-group-${TASK.id}-Billing` })
  expect(argv.find(a => a.includes('group'))!.slice(-3)).toEqual(['group', TASK.id, 'Billing'])
  await ui.unmount()
})

test('the message box is the field of the surface, two lines to begin with, growing, cleared in place after a send', async ($, on) => {
  const argv: string[][] = []
  wire($, on, () => [TASK], argv)

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  ui = await openRun($, ui, TASK.id)
  // the field is drawn anew after each send (its key counts the sends), so it is found by the start of its key
  const box = async () => (await ui.findAll({ type: 'Input' })).find(f => String(f.key).startsWith(`say-${TASK.id}`))!.props
  expect((await box()).rows).toBe(2)
  // the field brings its own send button, named by submitLabel: nothing else is drawn for sending
  expect((await box()).submitLabel).toBe('Send')
  expect(await ui.find({ type: 'Button', key: `chat-stop-${TASK.id}` })).toBeTruthy()
  await ui.input({ key: `say-${TASK.id}`, text: 'one\ntwo\nthree\nfour\nfive', kind: 'change' })
  expect((await box()).rows).toBe(5)
  await ui.input({ key: `say-${TASK.id}`, text: 'one\ntwo\nthree' })
  expect(argv.find(a => a.includes('say'))!.slice(-3, -1)).toEqual([TASK.id, 'one\ntwo\nthree'])
  // sent: the box is empty and back to its starting height
  // cleared in the same field: empty, or one invisible character that is never sent
  expect((await box()).value.replace('\u200B', '')).toBe('')
  expect((await ui.findAll({ type: 'Input' })).filter(f => String(f.key).startsWith(`say-${TASK.id}`))).toHaveLength(1)
  expect((await box()).rows).toBe(2)
  await ui.unmount()
})

test('a running workflow can stop its step alone: the run goes on', async ($, on) => {
  const argv: string[][] = []
  const live = { ...FLOW, status: 'running', dismissable: false, steps: FLOW.steps.map(s => (s.id === 'review' ? { ...s, status: 'running' } : s)) }
  wire($, on, () => [live], argv)

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  ui = await openRun($, ui, live.id)
  await ui.press({ key: `step-stop-${live.id}` })
  expect(argv.some(a => a.join(' ').endsWith(`stop-step ${live.id}`))).toBe(true)
  expect(await ui.find({ type: 'Button', text: /^Stop run$/ })).toBeTruthy()
  await ui.unmount()
})

test('a message just sent shows at once with a Working line, until the agent has answered', async ($, on) => {
  wire($, on, () => [FLOW])

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  ui = await openRun($, ui, FLOW.id)
  expect(await ui.find({ type: 'Text', text: /Working/ })).toBeUndefined()
  await ui.input({ key: `say-${FLOW.id}`, text: 'Use tabs' })
  // the chat read back does not hold the message yet: it is drawn from what was sent
  expect(await ui.find({ type: 'Markdown', text: /^Use tabs$/ })).toBeTruthy()
  expect(await ui.find({ type: 'Text', text: /Working/ })).toBeTruthy()
  await ui.unmount()
})

test('a chat links straight to itself on the dashboard, where every control is', async ($, on) => {
  const flow = { ...FLOW, steps: FLOW.steps.map(s => (s.id === 'review' ? { ...s, session: 'ses_abc' } : s)) }
  wire($, on, () => [flow])

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  ui = await openRun($, ui, flow.id)
  const links = await ui.findAll({ type: 'Link' })
  expect(links.map(l => l.props.href)).toContain(`${flow.dashboard}/review`)
  await ui.unmount()
})

test('every group folds: Running too, and a starting run waits under Queued', async ($, on) => {
  const queued = { ...TASK, id: '20261110-100000-qqqq', status: 'starting' }
  wire($, on, () => [TASK, queued])

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find({ type: 'Button', text: /^▼ Queued 1$/ })).toBeTruthy()
  await ui.press({ key: 'running-toggle' })
  expect(await ui.find({ type: 'Button', text: /^▶ Running 1$/ })).toBeTruthy()
  expect(await ui.find({ type: 'Button', key: `run-${TASK.id}` })).toBeUndefined()
  expect(await ui.find({ type: 'Button', key: `run-${queued.id}` })).toBeTruthy()
  await ui.unmount()
})


test('the chat of a run opens in a pane of its own, named after the run', async ($, on) => {
  opened.length = 0
  wire($, on, () => [CARD])

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  const list = await $.ui.mount({ ...PANE, surface: 'desktop' })
  await list.press({ key: `run-${CARD.id}` })
  expect(opened).not.toContain(`delegate-run-${CARD.id}`)
  await list.press({ key: `open-chat-${CARD.id}` })
  expect(opened).toContain(`delegate-run-${CARD.id}`)
  // the list keeps its details, not the chat
  expect(await list.find({ type: 'Input', key: `say-${CARD.id}` })).toBeUndefined()
  await list.unmount()
})

test('every status group shows all the time, with 0 when it holds no run', async ($, on) => {
  wire($, on, () => [TASK])

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  for (const g of ['Blocked 0', 'Running 1', 'Queued 0', 'Stopped 0', 'Finished 0'])
    expect(await ui.find({ type: 'Button', text: new RegExp(`^▼ ${g}$`) })).toBeTruthy()
  await ui.unmount()
})

test('a chat pane keeps its writing card at its foot, the messages above it, and a button back to the newest', async ($, on) => {
  const chat = Array.from({ length: 6 }, (_, i) => ({ role: 'assistant', text: `reply ${i}`, tools: [] }))
  wire($, on, () => [{ ...TASK, status: 'passed', dismissable: true }], [], { sent: true }, chat)

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  ui = await openRun($, ui, TASK.id)
  for (const n of [0, 5]) expect(await ui.find({ type: 'Markdown', text: `reply ${n}` })).toBeTruthy()
  // laid out by rows in the pane's 30: the writing card sits at its foot (8 rows: the box's 2 and 6 around it)
  const card = (await ui.findAll({ type: 'Box' })).find(b => b.props.position === 'absolute' && b.props.height === 8)
  expect(card!.props.top).toBe(23)
  expect(await ui.find({ type: 'Button', key: `to-box-${TASK.id}` })).toBeTruthy()
  await ui.unmount()
})

test('the side chat names its model; it is switched in the full chat', async ($, on) => {
  wire($, on, () => [{ ...TASK, status: 'passed', dismissable: true }])

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  let ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  ui = await openRun($, ui, TASK.id)
  expect(await ui.find({ type: 'Text', text: 'Model · DeepSeek Flash' })).toBeTruthy()
  expect(await ui.find({ type: 'Select' })).toBeUndefined()
  await ui.unmount()
})

test('the pane reads the runs from the dashboard server, starting no cards.py json', async ($, on) => {
  const argv: string[][] = []
  wire($, on, () => [], argv, { sent: true }, [{ role: 'assistant', text: 'All done.', tools: ['read'] }], null, [TASK])

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find({ type: 'Button', text: /Summarise the docs/ })).toBeTruthy()
  expect(argv.some(a => a.includes('json'))).toBe(false)
  await ui.unmount()
})

test('when the dashboard server does not answer, the pane falls back to cards.py', async ($, on) => {
  const argv: string[][] = []
  wire($, on, () => [TASK], argv)

  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find({ type: 'Button', text: /Summarise the docs/ })).toBeTruthy()
  expect(argv.some(a => a.includes('json'))).toBe(true)
  await ui.unmount()
})

test('a run that waits for an answer is under Blocked, where Clear all cannot take it away', async ($, on) => {
  wire($, on, () => [{ ...CARD, status: 'waiting', mark: '◐', tone: 'warn', summary: 'needs an answer' }])
  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  const ui = await $.ui.mount({ ...PANE, surface: 'desktop' })
  expect(await ui.find({ type: 'Button', text: /^▼ Blocked 1$/ })).toBeTruthy()
  expect(await ui.find({ type: 'Button', text: /^▼ Finished 0$/ })).toBeTruthy()
  expect(await ui.find({ type: 'Button', text: /^Clear all$/ })).toBeUndefined()
  await ui.unmount()
})

const ASK = { id: 'r/paint/1/5', run_id: CARD.id, step: 'paint', kind: 'agent', question: 'Red or blue?', about: 'Paint the fence', since: 1, do: `workflow_message(${CARD.id}, <the answer>, step=paint)` }

test('a question goes, once, to the chat that started the run', async ($, on) => {
  const said: string[] = []
  let card: unknown = { ...CARD, status: 'running', questions: [] }
  wire($, on, () => [card])
  on('prompt.submit', (_, e: any) => { said.push(e.text); return { text: e.text } as any })
  on('ui.toast', () => ({ value: undefined }) as any)
  on('tool.call', () => ({ result: JSON.stringify({ started: true, run_id: CARD.id }) }))
  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  card = { ...CARD, status: 'waiting', questions: [ASK] }
  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  expect(said.length).toBe(0) // another chat started it
  await $.tool.call({ tool: 'mcp__plugin_delegate_delegate__workflow_run', workflow: 'x' } as any)
  card = { ...CARD, status: 'waiting', elapsed: '1s', questions: [ASK] }
  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  card = { ...CARD, status: 'waiting', elapsed: '2s', questions: [ASK] }
  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  expect(said.length).toBe(1)
  expect(said[0]).toContain('Red or blue?')
  expect(said[0]).toContain('workflow_message')
  expect(said[0]).toContain('Paint the fence')
  // two at once: one message; one just asked waits for others
  const ask = (n: number, since: number) => ({ ...ASK, id: `r/paint/${n}/${since}`, question: `Question ${n}?`, since })
  const now = Date.now() / 1000
  card = { ...CARD, status: 'waiting', elapsed: '3s', questions: [ask(2, now)] }
  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  expect(said.length).toBe(1)
  card = { ...CARD, status: 'waiting', elapsed: '4s', questions: [ask(2, now - 40), ask(3, now - 30)] }
  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true })
  expect(said.length).toBe(2)
  expect(said[1]).toContain('Question 2?')
  expect(said[1]).toContain('Question 3?')
})
