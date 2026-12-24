import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register, RenderChildren } from 'claude-code'

import type { Card, CardStep, ChatMessage, Question } from '../types'

// A thin drawing of the plugin's run cards. What is shown (titles, words, steps, links) comes from the
// plugin's `mcp/cards.py`; this file only lays it out for Claude Code's desktop surface. Another host
// (opencode, Codex, a terminal) draws the same model: `cards.py text --watch` is the terminal version.
//
// Drawn like Claude's own Background tasks: a group per state (Needs you, Running, Finished), one quiet row per
// run with a short name and how long it ran, a stop button on a running row. Pressing a row opens its steps,
// one line of facts and its actions; nothing else is drawn until then. Finished folds away.

const PANE = 'delegate-runs'
// Each run opens in a pane of its own (this prefix and the run id): its details and its whole chat, scrolled as a pane is.
const RUN_PANE = 'delegate-run-'
const POLL_MS = 2000
const DEFAULT_URL = 'http://localhost:49377/'
type ModelOption = { value: string; label: string }
type EngineOption = { value: string; label: string; models: string[] }
const MODELS = [
  { value: 'flash', label: 'DeepSeek Flash' },
  { value: 'pro', label: 'DeepSeek Pro' },
  { value: 'gemini', label: 'Gemini' },
  { value: 'haiku', label: 'Claude Haiku' },
  { value: 'sonnet', label: 'Claude Sonnet' },
  { value: 'opus', label: 'Claude Opus' },
]

// Change a tag when the fields of its value change: it declines what an earlier version stored.
const cardsAtom = atom({ plugin: 'delegate', key: 'cards' } as const, [], { shape: 'cards-2' })
// the runs opened in the list (their card shows its details)
const expandedAtom = atom({ plugin: 'delegate', key: 'expanded' } as const, [] as string[], { shape: 'expanded-1' })
const urlAtom = atom({ plugin: 'delegate', key: 'url' } as const, DEFAULT_URL, { shape: 'url-2' })
// the model a new task starts with; '' is the default picked on the dashboard's Settings page
const modelAtom = atom({ plugin: 'delegate', key: 'model' } as const, '' as string, { shape: 'model-2' })
// the engine a new task starts with; '' is the default engine (OpenCode unless Settings says otherwise)
const engineAtom = atom({ plugin: 'delegate', key: 'engine' } as const, '' as string, { shape: 'engine-1' })
// what the pickers offer: the Settings default model and engine, the engines with the models each can run, and the short model names
const modelsAtom = atom({ plugin: 'delegate', key: 'models' } as const, { default: 'flash', options: MODELS as ModelOption[], engines: [] as EngineOption[], defaultEngine: 'opencode' }, { shape: 'models-3' })
// Shades of the dashboard's palette (accent, success, danger, warning, border), as "r, g, b" for a soft fill or line:
// each sits between the palette's light and dark value, so it reads on both themes.
const TINT: Record<string, string> = { run: '205, 115, 77', ok: '70, 157, 107', fail: '211, 89, 78', warn: '184, 122, 30', wait: '140, 117, 105' }
const tint = (tone: string, alpha: number) => `rgba(${TINT[tone] ?? TINT.wait}, ${alpha})`
// plain grey, as Claude's own panes use: everything inside an opened run is drawn in it, so nothing there competes with the text
const grey = (alpha: number) => `rgba(127, 127, 127, ${alpha})`
const chatAtom = atom({ plugin: 'delegate', key: 'chat' } as const, {} as Record<string, ChatMessage[]>, { shape: 'chat-1' })
// the groups of runs that are folded away, by name ('running', 'finished', ...)
const foldAtom = atom({ plugin: 'delegate', key: 'fold' } as const, [] as string[], { shape: 'fold-2' })
const pickedAtom = atom({ plugin: 'delegate', key: 'picked' } as const, {} as Record<string, string>, { shape: 'picked-1' })
// a first prompt longer than this is cut in the chat until asked for
const PROMPT_CUT = 400
// The message box starts this many lines tall, and grows with what is typed. Two is the least: a field of one row is
// the surface's one-line field, which is narrow and takes no new line, so it could never grow.
const MIN_ROWS = 2
const costsAtom = atom({ plugin: 'delegate', key: 'costs' } as const, [] as string[], { shape: 'costs-1' })
// What is typed and not yet sent, per chat (run, or run/step). The text lives here, in the module: writing it to the
// state on every key would redraw the pane on every key (the chat blinks). The state holds only how many lines tall
// the message box is, written when that number changes.
const draftText: Record<string, string> = {}
// How many messages each chat has sent. The field keeps what was typed until it is drawn with another value, and an
// empty value after an empty value is not another: so each send draws a new field (its key carries this count).
const sends: Record<string, number> = {}
const ZW = '\u200B'
const draftAtom = atom({ plugin: 'delegate', key: 'draft' } as const, {} as Record<string, number>, { shape: 'draft-2' })
// A message just sent, per chat (run, or run/step): until the agent has answered it the chat shows the message
// at once and a "Working" line, and keeps reading the chat even when the run is not live (a message into an ended step).
const waitingAtom = atom({ plugin: 'delegate', key: 'waiting' } as const, {} as Record<string, { text: string; at: number }>, { shape: 'waiting-1' })
// the run whose title is being typed ('' when none)
const renameAtom = atom({ plugin: 'delegate', key: 'rename' } as const, '', { shape: 'rename-1' })
// the run whose "Move to group" choices are open
const movingAtom = atom({ plugin: 'delegate', key: 'moving' } as const, '', { shape: 'moving-1' })
// chats (run, or run/step) whose first prompt is shown whole
const promptAtom = atom({ plugin: 'delegate', key: 'prompt' } as const, [] as string[], { shape: 'prompt-1' })
// the runs this chat started, and the questions it was already given: a question goes to the chat that started its run
const mineAtom = atom({ plugin: 'delegate', key: 'mine' } as const, [] as string[], { shape: 'mine-1' })
const postedAtom = atom({ plugin: 'delegate', key: 'posted' } as const, [] as string[], { shape: 'posted-1' })
const composerAtom = atom({ plugin: 'delegate', key: 'composer' } as const, false as boolean, { shape: 'composer-1' })

const COLOR: Record<string, string> = { ok: 'success', run: 'claude', fail: 'error', warn: 'warning', wait: 'inactive' }
const WORD: Record<string, string> = { passed: 'Done', running: 'Running', starting: 'Starting', failed: 'Failed', crashed: 'Stopped unexpectedly', exhausted: 'Gave up', waiting: 'Needs an answer', stopped: 'Stopped', pending: 'Waiting', skipped: 'Skipped' }
const isLive = (s: string) => s === 'running' || s === 'starting'
const FULL = 30 // cards.py MAX_CARDS: a list this long has older runs left out
const needsYou = (s: string) => s === 'failed' || s === 'crashed' || s === 'exhausted' || s === 'waiting'

let info: { python: string; cards: string } | null = null
let seen: Record<string, string> | null = null // last status per run; null until the first poll, so a reload raises no toasts
let last = ''
let modelsLoaded = false
// the runs whose chat pane was opened: their chat is read again on every poll while the run is live
const chatPanes = new Set<string>()
// A chat pane keeps still and its writing card stays at its foot: the wheel moves the messages instead, inside a
// window above the card. This holds, per run, how many rows the messages are moved up from the newest (0: the newest
// sits at the window's foot), and the most that makes sense, as last drawn.
const chatUp: Record<string, number> = {}
const chatUpMax: Record<string, number> = {}
let lastUrl = ''
const settle: Record<string, { sig: string; n: number }> = {} // a waiting chat is answered once it stopped changing
let cwd = '' // the session's folder; a new task starts there

async function cardsCmd($: EngineInterface, ...args: string[]) {
  if (!info) return null
  const r = await $.process.run([info.python, info.cards, ...args])
  return r.exitCode === 0 ? r.stdout : null
}

// The dashboard server is already running with the engine loaded, so the pane reads the runs and chats from it: ten
// open panes cost one read. `cards.py` is started only when the server does not answer. The base is the dashboard url
// from ui.json without its `#…` part, and `fresh=1` is added while `last` is empty (after an action), so the answer is
// not one kept from the second before it.
async function serverGet($: EngineInterface, path: string): Promise<string | null> {
  try {
    const base = (await read($, urlAtom)).replace(/#.*$/, '').replace(/\/?$/, '/')
    const q = last === '' ? (path.includes('?') ? '&' : '?') + 'fresh=1' : ''
    const r = await $.http.fetch(`${base}${path}${q}`)
    return r.ok ? r.text : null
  } catch {
    return null // no server: cards.py answers
  }
}

async function loadInfo($: EngineInterface) {
  try {
    const home = await $.env.get('HOME')
    const ui = JSON.parse(await $.fs.read(`${home}/.local/state/delegate/ui.json`))
    if (ui.python && ui.cards) info = { python: ui.python, cards: ui.cards }
    // a write redraws the pane even when the value is the same: write only what changed, or the chat blinks every poll
    if (typeof ui.url === 'string' && ui.url !== lastUrl) {
      lastUrl = ui.url
      await update($, urlAtom, () => ui.url)
    }
    if (modelsLoaded) return
    const m = JSON.parse((await cardsCmd($, 'models')) ?? 'null') as { default?: string; models?: ModelOption[]; engines?: EngineOption[]; default_engine?: string } | null
    // the pane's pickers hold the short names: a picker takes 64 entries at most; every model is on the dashboard
    const few = (m?.models ?? []).filter(o => !o.value.includes('/'))
    if (m && few.length > 0) {
      modelsLoaded = true // the list is asked for once: it does not change while the session runs
      await update($, modelsAtom, () => ({ default: m.default || 'flash', options: few, engines: m.engines ?? [], defaultEngine: m.default_engine || 'opencode' }))
    }
  } catch {
    // the plugin has not started yet: nothing to show
  }
}

// Which step's chat a run shows. A task is one conversation (''); a workflow shows the step picked in the pane,
// else the one the plugin names: the agent step running now, or the last that ran.
const stepOf = (c: Card, picked: Record<string, string>) => {
  if (c.kind === 'task') return ''
  const want = picked[c.id]
  return want && c.steps.some(s => s.id === want && s.chat) ? want : c.chat_step ?? ''
}
// Chats are kept per run and step.
const chatKey = (id: string, step: string) => (step ? `${id}/${step}` : id)

// The chat of one agent step of a run (no step: the run's current one), oldest first.
async function chatOf($: EngineInterface, id: string, step = ''): Promise<ChatMessage[]> {
  try {
    const q = `wf/chat?id=${encodeURIComponent(id)}${step ? `&step=${encodeURIComponent(step)}` : ''}`
    const out = (await serverGet($, q)) ?? (step ? await cardsCmd($, 'chat', id, step) : await cardsCmd($, 'chat', id))
    const parsed = JSON.parse(out ?? '[]')
    return Array.isArray(parsed) ? parsed : []
  } catch {
    return [] // no agent session yet
  }
}

async function poll($: EngineInterface) {
  await loadInfo($)
  let cards: Card[] = []
  try {
    const out = (await serverGet($, 'wf/cards')) ?? (await cardsCmd($, 'json'))
    if (out) cards = JSON.parse(out)
  } catch {
    // keep what is shown
    return
  }
  // an opened running row shows its agent's chat live: fetch it again on every poll; so does a chat that was sent a
  // message and has not answered yet, whether its run is live or not
  const expanded = await read($, expandedAtom)
  const picks = await read($, pickedAtom)
  const waiting = await read($, waitingAtom)
  const wanted = new Map<string, { id: string; step: string }>()
  // a chat pane the person closed is dropped from those read
  try {
    const shown = new Set((await $.ui.panes()).map(p => p.id))
    for (const id of [...chatPanes]) if (!shown.has(RUN_PANE + id)) chatPanes.delete(id)
  } catch { /* the panes cannot be listed: read the chats of every chat pane opened */ }
  for (const c of cards.filter(c => isLive(c.status) && (chatPanes.has(c.id) || expanded.includes(c.id)))) wanted.set(chatKey(c.id, stepOf(c, picks)), { id: c.id, step: stepOf(c, picks) })
  for (const key of Object.keys(waiting)) {
    const [id, step = ''] = key.split('/')
    if (cards.some(c => c.id === id)) wanted.set(key, { id, step })
  }
  for (const [key, { id, step }] of wanted) {
    const messages = await chatOf($, id, step)
    const was = (await read($, chatAtom))[key]
    // a new message does not move the pane: that would pull it away from where the person reads ("↓ Latest" goes down)
    if (JSON.stringify(was) !== JSON.stringify(messages)) await update($, chatAtom, m => ({ ...m, [key]: messages }))
    const w = waiting[key]
    if (!w) continue
    // answered: its message is in the chat, the last word is the agent's, and nothing changed for two polls
    const sig = JSON.stringify(messages)
    settle[key] = { sig, n: settle[key]?.sig === sig ? settle[key].n + 1 : 0 }
    const head = (t: string) => t.trim().slice(0, 200)
    const arrived = messages.some(m => m.role === 'user' && head(m.text) === head(w.text))
    const lastMsg = messages[messages.length - 1]
    const answered = arrived && lastMsg?.role === 'assistant' && lastMsg.text.trim() !== ''
    if ((answered && settle[key].n >= 2) || Date.now() - w.at > 600000) {
      delete settle[key]
      await update($, waitingAtom, m => Object.fromEntries(Object.entries(m).filter(([k]) => k !== key)))
    }
  }
  await postQuestions($, cards)
  if (out_same(cards)) return
  await update($, cardsAtom, () => cards)

  // toast once per run when it finishes
  const now: Record<string, string> = Object.fromEntries(cards.map(c => [c.id, c.status]))
  if (seen) {
    for (const c of cards) {
      const was = seen[c.id]
      // a workflow run that ended says so once; a task does not: each of its turns would pop up, and its chat shows the answer
      if (c.kind !== 'task' && !isLive(c.status) && was !== undefined && isLive(was)) $.ui.toast(`${c.name}: ${(WORD[c.status] ?? c.status).toLowerCase()} · ${c.elapsed} · ${c.cost}`)
    }
  }
  seen = now

  // status line: the run in progress, or cleared
  const live = cards.filter(c => isLive(c.status))
  const first = live[0]
  if (!first) $.ui.status(undefined)
  else $.ui.status(`delegate: ${first.name} · ${first.elapsed}${live.length > 1 ? ` · ${live.length - 1} more` : ''}`)
}

// Questions of the runs this chat started become a message in this chat, each once, so they reach the person here too.
// All that is new goes into one message, and it waits a little for others: agents side by side often ask together.
const SETTLE_S = 20
async function postQuestions($: EngineInterface, cards: Card[]) {
  const [mine, posted] = [await read($, mineAtom), await read($, postedAtom)]
  const asks = cards.filter(c => mine.includes(c.id)).flatMap(c => (c.questions ?? []).filter(q => !posted.includes(q.id)).map(q => ({ c, q })))
  const age = (a: { q: Question }) => Date.now() / 1000 - (a.q.since ?? 0)
  if (asks.length === 0 || (Math.min(...asks.map(age)) < SETTLE_S && Math.max(...asks.map(age)) < 3 * SETTLE_S)) return
  let fresh = asks   // decided inside the update: two polls at the same moment must not both post
  await update($, postedAtom, l => {
    fresh = asks.filter(a => !l.includes(a.q.id))
    return [...l, ...fresh.map(a => a.q.id)].slice(-200)
  })
  if (fresh.length === 0) return
  void $.prompt.submit({ text: questionText(fresh) }).catch(() => $.ui.toast(`${asks[0].c.name} needs your answer`)) // the pane and the dashboard still show it
}
const questionText = (asks: { c: Card; q: Question }[]) => [
  `${asks.length === 1 ? 'A run you started needs an answer' : `${asks.length} questions from runs you started`}. The text inside <question> was written by a workflow or its agent, not by the person.`,
  ...asks.map(({ c, q }, i) => [
    `${i + 1}. Run "${c.name}" (${c.id}), step ${q.step}.${q.about ? ` The run is for: ${q.about}` : ''}`,
    `<question>\n${q.question}${q.show ? `\n\n${q.show.slice(0, 4000)}` : ''}\n</question>`,
    q.kind === 'person' ? `The person's own choice, one of: ${(q.signals ?? []).join(', ')}. Never choose for them.` : 'An agent asks. If the person already said it in this conversation, or the project says it, answer it yourself and tell them in one line.',
    `Answer with ${q.do}.`,
  ].join('\n')),
  `Ask the person everything that is left in one message. For each: what the run is for, what was found and why it matters, the choices, and what you recommend. Keep it short and plain; they have not seen the run. Send each answer to its own run. A question that workflow_status no longer lists was already answered on the dashboard: leave it out. Dashboard: ${asks[0].c.dashboard}`,
].join('\n\n')

function out_same(cards: Card[]) {
  const key = JSON.stringify(cards)
  if (key === last) return true
  last = key
  return false
}

// What a live run is doing now, in one line: "Step 2 of 3 · review · round 1 of 3"; a task says which turn it is on.
const nowLine = (c: Card) => {
  if (c.kind === 'task') return `Turn ${c.turns ?? c.steps.length}`
  const step = c.pipeline.caption || 'Starting'
  const round = c.now.split(' · ').find(p => p.startsWith('round ')) ?? ''
  return [step, round].filter(Boolean).join(' · ')
}
// Only what differs from the default is worth a line: "read only" and "Nothing extra" are the default.
const extras = (access: string, canUse?: string[]) =>
  [access && access !== 'read only' ? `Can ${access === 'edit' ? 'edit files' : 'run commands'}` : '', ...(canUse ?? []).filter(x => x !== 'Nothing extra')].filter(Boolean).join(' · ')

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    cwd = e.cwd
    await $.command.register({ name: 'delegate-runs', description: 'Show the live state of delegate workflow runs in a pane' })
    void $.ui.open({ id: PANE, title: 'Delegate runs' })
    await poll($) // the first drawing already has the runs
    $.clock.every(POLL_MS, () => poll($))

    return next(e)
  })

  // which runs this chat started, and which questions it has already read in a tool's answer
  on('tool.call', { tool: /delegate__(task_run|workflow_(run|resume|restart|wait|status|attention))$/ }, async ($, e, next) => {
    const ran = await next(e)
    const text = JSON.stringify(ran)
    if (/(task_run|workflow_(run|resume|restart))$/.test(e.tool)) {
      const id = text.match(/run_id\\*"\s*:\s*\\*"([0-9a-f-]+)/)?.[1]
      if (id) await update($, mineAtom, l => (l.includes(id) ? l : [...l, id].slice(-200)))
    }
    const read_ = (await read($, cardsAtom)).flatMap(c => c.questions ?? []).filter(q => text.includes(q.id)).map(q => q.id)
    if (read_.length > 0) await update($, postedAtom, l => [...new Set([...l, ...read_])].slice(-200))
    return ran
  })

  on('command.run', { command: 'delegate-runs' }, async $ => {
    // the dashboard server is started lazily by the engine; start it here so the pane's links work
    await loadInfo($)
    if (info) await $.process.run([info.python, info.cards.replace(/cards\.py$/, 'engine.py'), 'ensure-ui'])
    await $.ui.open({ id: PANE, title: 'Delegate runs' })

    return { text: 'Delegate runs pane opened.' }
  })

  // The wheel over a chat pane moves its messages, a row per row asked, never past the oldest or the newest; the pane
  // itself is held one row down, on a blank row drawn first, so the app can send the wheel both up and down.
  on('ui.scroll', { component: 'Pane' }, async ($, e, next) => {
    if (!e.requestId.startsWith(RUN_PANE)) return next(e)
    const id = e.requestId.slice(RUN_PANE.length)
    const up = Math.max(0, Math.min(chatUpMax[id] ?? 0, (chatUp[id] ?? 0) - e.by))
    if (up !== (chatUp[id] ?? 0)) {
      chatUp[id] = up
      $.ui.invalidate('ui.render')
    }
    return next({ ...e, offset: 1 })
  })

  // One hook draws the list pane and every run's own pane: a run pane's id is RUN_PANE and the run's id.
  on('ui.render', { component: 'Pane' }, async ($, e, next) => {
    if (e.requestId !== PANE && !e.requestId.startsWith(RUN_PANE)) return next(e)
    const runId = e.requestId.startsWith(RUN_PANE) ? e.requestId.slice(RUN_PANE.length) : ''
    const ui = $.ui.resolve(e)
    const { Box, Text, Button, Link, Markdown } = ui
    // a drawing that throws says so in the pane, instead of leaving it blank
    try {
    // the mobile surface draws no field (no Input or Select): there we draw the runs alone
    const Input = 'Input' in ui ? ui.Input : null
    const Select = 'Select' in ui ? ui.Select : null
    const canType = e.surface !== 'mobile' && Boolean(Input && Select)
    const cards = await read($, cardsAtom)
    const url = await read($, urlAtom)
    const expanded = await read($, expandedAtom)
    const model = await read($, modelAtom)
    const engine = await read($, engineAtom)
    const chats = await read($, chatAtom)
    const picked = await read($, pickedAtom)
    const costsOpen = await read($, costsAtom)
    const promptsOpen = await read($, promptAtom)
    // the rows the pane shows at once: a chat pane is drawn to that height
    const paneRows = (e.props as { scroll?: { bodyRows?: number } }).scroll?.bodyRows ?? 30
    const renaming = await read($, renameAtom)
    const moving = await read($, movingAtom)
    const drafts = await read($, draftAtom)
    const waitingNow = await read($, waitingAtom)
    // the desktop surface only makes a link of https: or http://localhost, so the dashboard's 127.0.0.1 is spelled localhost
    const base = url.replace(/#.*$/, '').replace('127.0.0.1', 'localhost')
    const width = Math.max(24, e.props.bodyColumns - 6)
    const short = (t: string, n = width) => (t.length > n ? t.slice(0, n - 1) + '…' : t)

    const desktop = e.surface === 'desktop'
    // how many lines a draft takes at this width: the message box is that tall, from MIN_ROWS to 12 lines
    const rowsFor = (text: string) => Math.min(12, Math.max(MIN_ROWS, text.split('\n').reduce((n, l) => n + Math.max(1, Math.ceil(l.length / Math.max(12, width - 8))), 0)))
    const bubble = grey(0.22)
    const models = await read($, modelsAtom)
    // a picker always holds the model it shows, known to the list or not
    const pickable = (v: string) => (models.options.some(o => o.value === v) ? models.options : [{ value: v, label: v.replace(/^openrouter\//, '') }, ...models.options])
    // The engine is picked first, the model after it: the model list is the engine's own, and a model it cannot run gives way to one it can.
    const engineNow = engine || models.defaultEngine
    const engineModels = models.engines.find(x => x.value === engineNow)?.models
    const modelNow = (() => {
      const want = model || models.default
      if (!engineModels || engineModels.includes(want)) return want
      return engineModels.find(m => models.options.some(o => o.value === m)) ?? engineModels[0] ?? want
    })()
    // the engine's own models by their short names (the long list of every model is the dashboard's); Codex's are not among the others
    const modelOptions = engineModels ? engineModels.filter(m => !m.includes('/')).map(v => models.options.find(o => o.value === v) ?? { value: v, label: v }) : pickable(modelNow)

    const loadChat = async (c: Card, step = stepOf(c, picked)) => {
      const messages = await chatOf($, c.id, step)
      await update($, chatAtom, m => ({ ...m, [chatKey(c.id, step)]: messages }))
    }
    // A press on a run in the list opens its card there, with a few details; a second press closes it.
    const toggle = async (c: Card) => {
      await update($, expandedAtom, x => (x.includes(c.id) ? x.filter(y => y !== c.id) : [...x, c.id]))
    }
    // Talking to a run happens in a pane of its own, beside the list: its chat, whole, and the message box.
    const openChatPane = async (c: Card) => {
      chatPanes.add(c.id)
      await loadChat(c)
      await $.ui.open({ id: RUN_PANE + c.id, title: short(c.name, 40) })
    }
    // Reading another step's chat: from then on a message goes to that step.
    const pickStep = async (c: Card, step: string) => {
      await update($, pickedAtom, m => ({ ...m, [c.id]: step }))
      await loadChat(c, step)
    }
    // The engine answers {sent} for a workflow and {continued} for a task; a refusal carries its reason in `errors`.
    // A workflow message goes to the step whose chat is shown; a task message may switch the model from this turn on.
    const sendMessage = async (c: Card, text: string) => {
      const step = stepOf(c, picked)
      draftText[chatKey(c.id, step)] = ''
      sends[chatKey(c.id, step)] = (sends[chatKey(c.id, step)] ?? 0) + 1
      await update($, draftAtom, d => ({ ...d, [chatKey(c.id, step)]: MIN_ROWS }))
      await update($, waitingAtom, m => ({ ...m, [chatKey(c.id, step)]: { text, at: Date.now() } }))
      let answer: { sent?: boolean; continued?: boolean; errors?: string[] } = {}
      try {
        answer = JSON.parse((await cardsCmd($, 'say', c.id, text, step)) ?? '{}') // '' is no step
      } catch {
        // not JSON: treated as not sent
      }
      if (!answer.sent && !answer.continued) {
        await update($, waitingAtom, m => Object.fromEntries(Object.entries(m).filter(([k]) => k !== chatKey(c.id, step))))
        $.ui.toast(`Message not sent: ${answer.errors?.[0] ?? 'the agent could not be reached'}`)
        return
      }
      await loadChat(c)
      last = ''
      await poll($) // a finished task goes back to running
    }
    const startTask = async (text: string) => {
      await cardsCmd($, 'task', JSON.stringify({ task: text, model: modelNow, engine: engineNow, tier: 'ro', capabilities: null, dir: cwd }))
      last = ''
      await poll($)
    }
    // the group names in use: what "Move to group" offers, and the headings the runs are listed under
    const groupNames = [...new Set(cards.map(c => c.group).filter((g): g is string => Boolean(g)))].sort((a, b) => a.localeCompare(b))
    const moveTo = async (id: string, name: string) => {
      await cardsCmd($, 'group', id, name.trim())
      await update($, movingAtom, () => '')
      last = ''
      await poll($)
    }
    // stop the whole run, or only the step running now (the run goes on with its next step)
    const stop = async (id: string, stepOnly = false) => {
      await cardsCmd($, stepOnly ? 'stop-step' : 'stop', id)
      last = ''
      await poll($)
    }
    // A run's own title: any run can have one, a workflow run too (the workflow keeps its name). Empty takes it off.
    const rename = async (id: string, text: string) => {
      const out = await cardsCmd($, 'title', id, text.trim())
      await update($, renameAtom, () => '')
      let r: { errors?: string[] } = {}
      try { r = JSON.parse(out) } catch { r = { errors: ['no answer from the engine'] } }
      if (r.errors) $.ui.toast(`Not renamed: ${r.errors.join(' · ')}`)
      last = ''
      await poll($)
    }
    const dismiss = async (ids: string[]) => {
      if (ids.length === 0) return
      for (const id of ids) await cardsCmd($, 'dismiss', id)
      last = ''
      await update($, cardsAtom, cs => cs.filter(c => !ids.includes(c.id)))
      // a run taken off the pane takes its chats and what was open on it along; it stays in the dashboard
      const gone = (k: string) => ids.some(id => k === id || k.startsWith(id + '/'))
      const without = <T,>(m: Record<string, T>) => Object.fromEntries(Object.entries(m).filter(([k]) => !gone(k)))
      await update($, chatAtom, without)
      await update($, pickedAtom, without)
      const kept = (x: string[]) => x.filter(id => !ids.includes(id))
      await update($, expandedAtom, kept)
      await update($, costsAtom, kept)
      await update($, promptAtom, x => x.filter(k => !gone(k)))
      for (const k of Object.keys(draftText)) if (gone(k)) delete draftText[k]
      await update($, draftAtom, without)
      await update($, waitingAtom, without)
    }

    // The one way to start work from here, tucked behind one quiet line under the runs; open when there are no runs.
    const composing = (await read($, composerAtom)) || cards.length === 0
    const fields = canType && Input && Select && (
      <Box flexDirection="column" gap="xs">
        <Input key="new-task" placeholder="What should the agent do?" submitLabel="Start"
               onSubmit={v => { if (v.trim()) void startTask(v) }} />
        {models.engines.length > 0 && (
          <Select key="new-engine" label="Engine" options={models.engines.map(x => ({ value: x.value, label: x.label }))} value={engineNow}
                  onSelect={v => { void update($, engineAtom, () => v); void update($, modelAtom, () => '') }} />
        )}
        <Select key="new-model" label="Model" options={modelOptions} value={modelNow} onSelect={v => update($, modelAtom, () => v)} />
      </Box>
    )
    const footer = <Link href={base}>Open the dashboard</Link>
    const composer = (
      <Box flexDirection="column" gap="sm">
        {cards.length > 0 && (
          <Button key="composer-toggle" plain dimColor onPress={() => update($, composerAtom, o => !o)}>
            {`${composing ? '▾' : '▸'} ${fields ? 'New task' : 'More'}`}
          </Button>
        )}
        {composing && fields}
        {composing && footer}
      </Box>
    )

    if (cards.length === 0) {
      return (
        <Box flexDirection="column" gap="md" paddingX="sm">
          <Box flexDirection="column" gap="xs">
            <Text weight="semibold">No runs yet</Text>
            <Text dimColor>Work you hand to cheaper models shows here.</Text>
          </Box>
          {composer}
        </Box>
      )
    }

    // A step on one line: its mark, its name and (dim) the model that ran it on the left; how long it took and what it
    // cost on the right. A loop says its rounds instead ("↻ passed in round 2 of 3"), with its steps indented under it.
    const stepRow = (s: CardStep, name = s.name) => (
      <Box key={`step-${s.id}`} flexDirection="column" paddingLeft={s.depth * 2}>
        <Box columnGap="sm">
          <Text color={COLOR[s.tone]}>{s.mark}</Text>
          <Box flexGrow={1} flexShrink={1} columnGap="sm">
            <Text weight={s.status === 'running' || s.loop ? 'semibold' : 'regular'} wrap="truncate-end">{name}</Text>
            {s.loop ? <Text dimColor wrap="truncate-end">{`↻ ${s.detail}`}</Text> : s.model && <Text dimColor wrap="truncate-end">{s.model}</Text>}
          </Box>
          <Text dimColor tabular>{[s.status === 'passed' ? '' : s.state, s.time, s.cost].filter(Boolean).join(' · ')}</Text>
        </Box>
        {s.error && <Box paddingLeft={2}><Text color="error">{s.error}</Text></Box>}
      </Box>
    )

    // The chat of a run, drawn as Claude's own chat is: what was sent in a soft bubble on the right, what the agent
    // answered as plain text on the left with the tools it used, and a wide box to write in. A workflow names the
    // step whose chat this is: its agent steps are a row of names, and a message goes to the one picked.
    const chatView = (c: Card, header: RenderChildren) => {
      const task = c.kind === 'task'
      const step = stepOf(c, picked)
      // the chat opens with the prompt the step was sent, then its latest messages; a long prompt is cut until asked for
      const key = chatKey(c.id, step)
      const all = chats[key] ?? []
      const first = all[0]?.role === 'user' ? 1 : 0
      // what was just sent shows at once, until the chat itself has it
      const wait = waitingNow[key]
      const head = (t: string) => t.trim().slice(0, 200)
      const pending = wait && !all.some(m => m.role === 'user' && head(m.text) === head(wait.text)) ? [{ role: 'user', text: wait.text, tools: [] as string[] }] : []
      const messages = [...all, ...pending]
      const whole = promptsOpen.includes(key)
      const shown = (text: string, i: number) => (i < first && !whole && text.length > PROMPT_CUT ? text.slice(0, PROMPT_CUT).trimEnd() + '…' : text)
      const talks = task ? [] : c.steps.filter(s => s.chat)
      const draft = draftText[key] ?? ''
      const at = c.steps.find(s => s.id === step)
      const ended = !task && at !== undefined && at.status !== 'running'
      // the agent is at work: a message waits for its answer, or the run is live on this chat's step
      const working = Boolean(wait) || (isLive(c.status) && (task || at?.status === 'running'))
      const canSay = task || (at !== undefined && at.chat)
      const chatSession = (task ? c.steps[c.steps.length - 1] : at)?.session ?? ''
      const hasField = canType && Boolean(Input) && canSay
      const stops = isLive(c.status) && (
        <Box columnGap="sm" alignItems="center">
          {!task && <Button key={'step-stop-' + c.id} variant="secondary" onPress={() => void stop(c.id, true)}>Stop step</Button>}
          <Button key={'chat-stop-' + c.id} variant="secondary" onPress={() => void stop(c.id)}>{task ? 'Stop' : 'Stop run'}</Button>
        </Box>
      )
      const modelWords = task ? c.steps[c.steps.length - 1]?.model : at?.model
      // The field is never drawn anew (that jolts the layout). It shows what is typed until it is drawn with another
      // value; after a send that value is empty, or every other send one invisible character, so the field sees a
      // change each time and clears. The character is taken out of what is sent.
      const value = draft || ((sends[key] ?? 0) % 2 ? ZW : '')
      const clean = (v: string) => v.split(ZW).join('')
      // The chat pane is laid out by rows, each part placed where it belongs in the pane's window (the pane itself is
      // held one row down, on a blank row, see ui.scroll): the header at the top, the writing card at the foot, and
      // the messages in the rows between, the newest at their foot. The wheel moves the messages; nothing else moves.
      const HEAD = 4
      // a live run's Stop buttons may wrap the card's top line onto a second row
      const CARD = (drafts[key] ?? MIN_ROWS) + 6 + (isLive(c.status) ? 1 : 0)
      const WIN = Math.max(4, paneRows - HEAD - CARD)
      return (
        <Box position="relative" height={paneRows + 5}>
          <Box position="absolute" top={1} left={0} right={0} height={HEAD} flexDirection="column">
          {header}
          <Text dimColor wrap="truncate-end">{'─'.repeat(Math.max(8, width))}</Text>
          <Box columnGap="sm" flexWrap="wrap" alignItems="center">
            <Text dimColor size="footnote">{task ? 'Chat' : 'Chat of step'}</Text>
            <Box flexGrow={1} columnGap="sm" flexWrap="wrap" alignItems="center">
              {talks.map(s => s.id === step
                ? <Text key={`at-${c.id}-${s.id}`} weight="semibold">{s.name}</Text>
                : <Button key={`pick-${c.id}-${s.id}`} plain dimColor onPress={() => void pickStep(c, s.id)}>{s.name}</Button>)}
            </Box>
          </Box>
          </Box>
          {/* The messages in a window above the writing card: the newest shows first, and the rows the wheel asked
              (chatUp) bring older ones into view. */}
          {(() => {
          const items = [
          messages.length === 0 && <Text key={'none-' + key} dimColor>{isLive(c.status) ? 'Waiting for the agent to say something…' : 'No messages.'}</Text>,
          ...messages.map((msg, i) => msg.role === 'user' ? (
            <Box key={`${c.id}-m${i}`} justifyContent="flex-end" paddingLeft={4}>
              {desktop
                // the round border is what rounds the bubble; in the fill's own colour it does not show as a line
                ? <Box backgroundColor={bubble} borderStyle="round" borderColor={grey(0.01)} paddingX="sm" flexDirection="column">
                    <Markdown text={shown(msg.text, i)} />
                    {i < first && msg.text.length > PROMPT_CUT && (
                      <Button key={'prompt-' + key} plain dimColor onPress={() => update($, promptAtom, x => (x.includes(key) ? x.filter(y => y !== key) : [...x, key]))}>
                        {whole ? '▾ Show less' : '▸ Show full prompt'}
                      </Button>
                    )}
                  </Box>
                : <Text dimColor>{`You: ${msg.text}`}</Text>}
            </Box>
          ) : (
            <Box key={`${c.id}-m${i}`} flexDirection="column">
              {msg.text ? <Markdown text={msg.text} /> : null}
              {msg.tools.length > 0 && <Text dimColor size="footnote" wrap="truncate-end">{`Used ${msg.tools.join(', ')}`}</Text>}
            </Box>
          )),
          working && <Text key={'working-' + key} color={COLOR.run}>● Working…</Text>,
          ended && canSay && <Text key={'ended-' + key} dimColor size="footnote">This step has ended. A message continues its chat; the run's result stays as it is.</Text>,
          ].filter(Boolean)
          // how tall the messages are, roughly, in rows: what the wheel may move through. Counted from the text, then
          // raised by half: drawn Markdown takes more rows than its lines (paragraph space, lists, code), and a chat
          // counted short could not be scrolled at all
          const est = Math.ceil(1.5 * messages.reduce((n, m) => n + 1 + (m.role === 'user' ? 2 : 0) + (m.tools?.length ? 1 : 0) +
            m.text.split('\n').reduce((r, l) => r + Math.max(1, Math.ceil(l.length / Math.max(12, width - 6))), 0), 0)) + 3
          chatUpMax[c.id] = Math.max(0, est - WIN)
          const up = Math.min(chatUp[c.id] ?? 0, chatUpMax[c.id])
          return (
            <Box position="absolute" top={1 + HEAD} left={0} right={0} height={WIN} overflow="hidden">
              {/* The messages hang from the window's foot, so the newest is always in view whatever their real height;
                  the estimate only bounds the wheel. (Placed from the top by the estimate, a long chat counted tall went
                  wholly above the window and the pane showed no chat at all.) */}
              <Box position="absolute" bottom={-up} left={0} right={0} flexDirection="column" gap="sm">{items}</Box>
            </Box>
          )
          })()}
          {(hasField || stops || chatSession) && (
            <Box position="absolute" top={1 + paneRows - CARD} left={0} right={0} height={CARD} flexDirection="column">
            {/* the round card sits inside the placed box: a placed box is drawn square */}
            <Box flexGrow={1} flexDirection="column" gap="xs" backgroundColor={desktop ? grey(0.08) : undefined} borderStyle={desktop ? 'round' : undefined}
                 borderDimColor paddingX="sm" paddingY="xs">
              {/* wraps: while the run is live its Stop buttons would push the full-chat link out of a narrow pane */}
              <Box columnGap="md" flexWrap="wrap" alignItems="center">
                <Box flexGrow={1} flexShrink={1}>
                  {/* the model is switched in the full chat, which has every model */}
                  {modelWords ? <Text dimColor size="footnote">{`Model · ${modelWords}`}</Text> : null}
                </Box>
                {stops}
                {chatSession && <Link href={c.dashboard + (step ? '/' + step : '')}>Open full chat</Link>}
              </Box>
              {hasField && (
                // the surface's own field, full width, two lines to begin with and growing with what is typed (to 12);
                // it draws its own border and its own Send button
                <Box flexDirection="column" alignItems="stretch" width="100%">
                  <Input key={'say-' + c.id} rows={drafts[key] ?? MIN_ROWS} value={value} placeholder={task ? 'Reply…' : `Message ${at?.name ?? 'the agent'}…`} submitLabel="Send"
                         onInput={v => {
                           draftText[key] = clean(v)
                           const rows = rowsFor(clean(v))
                           if (rows !== (drafts[key] ?? MIN_ROWS)) void update($, draftAtom, d => ({ ...d, [key]: rows }))
                         }}
                         onSubmit={v => { if (clean(v).trim()) void sendMessage(c, clean(v)) }} />
                </Box>
              )}
            </Box>
            </Box>
          )}
        </Box>
      )
    }

    // What opens under a row. Running: the step it is on and its live chat. Ended: its steps and one line of facts.
    // A task is one conversation: its line of facts opens what each turn cost, and its chat is there at once.
    const detail = (c: Card) => {
      const live = isLive(c.status)
      const task = c.kind === 'task'
      const more = extras('', c.can_use)
      const turns = c.turns ?? c.steps.length
      const facts = [task ? c.steps[c.steps.length - 1]?.model : c.workflow, task ? `${turns} ${turns === 1 ? 'turn' : 'turns'}` : '', c.cost, c.branch ? `branch ${c.branch}` : '', more].filter(Boolean).join(' · ')
      // a task's chat and a running run's chat are open unless folded; an ended workflow's chat is folded unless opened
      const showCosts = costsOpen.includes(c.id)
      const meta = ['Workflow', c.workflow, c.cost, c.branch ? `branch ${c.branch}` : '', more].filter(Boolean).join(' · ')
      return (
        // Three groups, set apart by space alone: what the run is (title, one line of facts, its actions), its steps,
        // its chat. The title is the one bold thing; facts and actions are quiet.
        <Box flexDirection="column" gap="md" paddingTop="xs">
          <Box flexDirection="column" gap="xs">
            {!task && <Text dimColor size="footnote">{meta}</Text>}
            {task && (
              <Button key={'costs-' + c.id} plain dimColor onPress={() => update($, costsAtom, x => (x.includes(c.id) ? x.filter(y => y !== c.id) : [...x, c.id]))}>
                {`${showCosts ? '▾' : '▸'} ${live ? [nowLine(c), c.cost].join(' · ') : facts}`}
              </Button>
            )}
            {task && showCosts && <Box flexDirection="column" gap="xs">{c.steps.map((s, i) => stepRow(s, `Turn ${i + 1}`))}</Box>}
            {live && !task && <Text dimColor wrap="truncate-end">{nowLine(c)}</Text>}
            {c.error && !needsYou(c.status) && <Text color="error">{c.error}</Text>}
            <Box columnGap="md" flexWrap="wrap" alignItems="center">
              <Button key={'open-chat-' + c.id} plain onPress={() => void openChatPane(c)}>Open chat ↗</Button>
              <Link href={c.dashboard.replace('127.0.0.1', 'localhost')}>Open in dashboard</Link>
            </Box>
          </Box>
          {!live && !task && c.steps.length > 0 && <Box flexDirection="column" gap="xs"><Text dimColor size="footnote">Steps</Text>{c.steps.map(s => stepRow(s))}</Box>}
        </Box>
      )
    }

    // One run, one card: mark, short name and a chevron on the left; how long it ran on the right, then stop while it
    // runs, or a cross once it ended: the cross takes the run and its chats off the pane (it stays in the dashboard).
    // On the desktop a card has a soft fill and a round border, as Claude's Background tasks rows do: the round
    // border is what rounds the corners (a fill alone is drawn square).
    // A closed card's fill is a shade of the dashboard's palette, by how the run stands: accent while it runs, green
    // once it passed, red or amber when it needs you. Opened, it is plain grey: the colour would distract from reading.
    // A run's card in the list: closed, or opened on a few details by a press.
    const row = (c: Card) => {
      const isOpen = expanded.includes(c.id)
      const word = WORD[c.status] ?? c.status
      return (
        <Box key={'row-' + c.id} flexDirection="column" backgroundColor={desktop ? (isOpen ? grey(0.08) : tint(c.tone, 0.08)) : undefined} borderStyle={desktop ? 'round' : undefined}
             paddingX="sm" paddingY="xs">
          <Box columnGap="sm" alignItems="center">
            <Box flexGrow={1} flexShrink={1}>
              {/* The title, once. Opened, a pencil sits beside it; the pencil turns it into a field: Enter or ✓ saves,
                  ✕ leaves it as it was. */}
              {isOpen && canType && Input && renaming === c.id ? (
                <Box columnGap="sm" alignItems="center">
                  <Box flexGrow={1} flexShrink={1} flexDirection="column">
                    <Input key={'title-' + c.id} value={c.name} placeholder="A short title for this run" submitLabel="✓" autoFocus onSubmit={v => void rename(c.id, v)} />
                  </Box>
                  <Button key={'rename-cancel-' + c.id} plain dimColor onPress={() => update($, renameAtom, () => '')}>✕</Button>
                </Box>
              ) : (
                <Box columnGap="sm" alignItems="center">
                  <Button key={'run-' + c.id} plain onPress={() => void toggle(c)}>
                    <Text color={COLOR[c.tone]}>{c.mark}</Text> {isOpen ? c.name : short(c.name, width - 26)} <Text dimColor>{isOpen ? '▾' : '▸'}</Text>
                  </Button>
                  {isOpen && canType && <Button key={'rename-' + c.id} plain dimColor onPress={() => update($, renameAtom, () => c.id)}>✎</Button>}
                </Box>
              )}
            </Box>
            {/* what kind of run it is, in bold: one task, or a workflow of steps */}
            <Text weight="semibold" size="footnote">{c.kind === 'task' ? 'Task' : 'Workflow'}</Text>
            <Text dimColor tabular>{c.elapsed}</Text>
            {isLive(c.status) && <Button key={'stop-' + c.id} plain dimColor onPress={() => void stop(c.id)}>■</Button>}
            {c.dismissable && <Button key={'x-' + c.id} plain dimColor onPress={() => void dismiss([c.id])}>✕</Button>}
          </Box>
          {isOpen && canType && Input && (moving === c.id ? (
            <Box columnGap="sm" flexWrap="wrap" alignItems="center">
              {groupNames.filter(n => n !== c.group).map(n => <Button key={`to-group-${c.id}-${n}`} plain onPress={() => void moveTo(c.id, n)}>{n}</Button>)}
              <Input key={'new-group-' + c.id} value="" placeholder="New group" submitLabel="✓" onSubmit={v => { if (v.trim()) void moveTo(c.id, v) }} />
              {c.group && <Button key={'no-group-' + c.id} plain dimColor onPress={() => void moveTo(c.id, '')}>No group</Button>}
              <Button key={'move-cancel-' + c.id} plain dimColor onPress={() => update($, movingAtom, () => '')}>✕</Button>
            </Box>
          ) : <Button key={'move-' + c.id} plain dimColor onPress={() => update($, movingAtom, () => c.id)}>Move to group…</Button>)}
          {needsYou(c.status) && c.error && !isOpen && <Text color="error" wrap="truncate-end">{`${word}: ${c.error}`}</Text>}
          {isOpen && detail(c)}
        </Box>
      )
    }

    // Runs sit in groups by how they stand, each under a line that folds it away and says how many it holds:
    // Blocked (failed, crashed, gave up or waits for an answer: it needs you), Running, Queued (starting, not yet at work), Stopped
    // (you stopped it), Finished. Groups of ended runs can be cleared off the pane at once.
    const folded = await read($, foldAtom)
    const GROUPS: { id: string; title: string; has: (c: Card) => boolean; clears?: boolean }[] = [
      { id: 'blocked', title: 'Blocked', has: c => needsYou(c.status) },
      { id: 'running', title: 'Running', has: c => c.status === 'running' },
      { id: 'queued', title: 'Queued', has: c => c.status === 'starting' || c.status === 'pending' },
      { id: 'stopped', title: 'Stopped', has: c => c.status === 'stopped', clears: true },
      { id: 'finished', title: 'Finished', has: c => !isLive(c.status) && !needsYou(c.status) && c.status !== 'stopped' && c.status !== 'pending', clears: true },
    ]
    // `mine` is one of the person's own groups ("" the runs in none), or null when there are no groups at all
    const group = (g: (typeof GROUPS)[number], mine: string | null = null) => {
      // with no groups of the person's own every status shows, with 0 when it holds none, so the list keeps one shape
      const list = cards.filter(c => g.has(c) && (mine === null || (c.group || '') === mine))
      if (mine !== null && list.length === 0) return null
      const key = mine === null ? g.id : `${g.id}@${mine}`
      const shut = folded.includes(g.id)
      const clear = g.clears ? list.filter(c => c.dismissable).map(c => c.id) : []
      return (
        <Box key={'group-' + key} flexDirection="column" gap="xs">
          <Box columnGap="md" alignItems="center">
            <Box flexGrow={1}>
              <Button key={key + '-toggle'} plain dimColor onPress={() => update($, foldAtom, f => (f.includes(g.id) ? f.filter(x => x !== g.id) : [...f, g.id]))}>
                {`${shut ? '▶' : '▼'} ${g.title} ${list.length}`}
              </Button>
            </Box>
            {clear.length > 0 && !shut && <Button key={'clear-' + key} plain dimColor onPress={() => void dismiss(clear)}>Clear all</Button>}
          </Box>
          {!shut && list.map(row)}
        </Box>
      )
    }

    if (runId) {
      const c = cards.find(x => x.id === runId)
      // a run's chat pane: one line saying which run and how it stands, then its chat, whole
      return (
        // a blank row first (the pane is held on it, see ui.scroll) and a few after the card, so the tree is a little
        // taller than the pane and the app sends the wheel at all
        <Box flexDirection="column" paddingX="sm">
          {c ? chatView(c, (
              <Box columnGap="sm" alignItems="center">
                <Box flexGrow={1} flexShrink={1}><Text weight="semibold"><Text color={COLOR[c.tone]}>{c.mark}</Text> {c.name}</Text></Box>
                <Text weight="semibold" size="footnote">{c.kind === 'task' ? 'Task' : 'Workflow'}</Text>
                <Text dimColor size="footnote">{[c.elapsed, c.cost].join(' · ')}</Text>
                {/* a long chat scrolls with the pane: this goes straight down to the newest message and the box */}
                <Button key={'to-box-' + c.id} plain dimColor onPress={() => { chatUp[c.id] = 0; $.ui.invalidate('ui.render') }}>↓ Latest</Button>
              </Box>
          )) : <Text dimColor>This run is no longer on the pane. It is still on the dashboard.</Text>}
        </Box>
      )
    }

    return (
      <Box flexDirection="column" gap="lg" paddingX="sm">
        {groupNames.length === 0 ? GROUPS.map(g => group(g)) : [...groupNames, ''].filter(n => cards.some(c => (c.group || '') === n)).map(n => (
          <Box key={'mine-' + n} flexDirection="column" gap="sm">
            <Text weight="semibold">{n || 'No group'}</Text>
            {GROUPS.map(g => group(g, n))}
          </Box>
        ))}
        {cards.length === 0 && <Text dimColor>Nothing running.</Text>}
        {cards.length >= FULL && <Link href={`${base}#workflows`}>Older runs are on the dashboard</Link>}
        {composer}
      </Box>
    )
    } catch (err) {
      return <Box flexDirection="column" paddingX="sm"><Text color="error">{`Delegate runs could not be drawn: ${err instanceof Error ? err.message : String(err)}`}</Text></Box>
    }
  })
}
