// One run card, exactly as the plugin's `cards.py json` gives it. The mod only draws these.
export type CardStep = { id: string; depth: number; status: string; mark: string; tone: string; name: string; detail: string; state: string; model: string; model_id?: string; time: string; cost: string; error: string; loop: boolean; chat: boolean; session?: string; can_use: string[]; access: string }
export type Card = {
  id: string; name: string; elapsed: string; title: string; workflow: string; kind: string; task?: string; turns?: number; model?: string; chat_step: string; status: string; mark: string; tone: string; summary: string; cost: string; now: string; error: string
  can_use: string[]; branch: string; worktree: string; pipeline: { steps: { id: string; status: string }[]; caption: string }; steps: CardStep[]; file: string; dashboard: string; dismissable: boolean; group?: string; questions?: Question[]
}
// What a run asks: an agent's question (answered in words) or a person step's choice (one of `signals`). `do` is the tool call that answers it.
export type Question = { id: string; run_id: string; step: string; kind: string; question: string; about?: string; since?: number; show?: string; signals?: string[]; do: string }
// One message of a run's agent chat, as `cards.py chat` gives it: tools are the tool names it called.
export type ChatMessage = { role: string; text: string; tools: string[] }

declare module 'claude-code' {
  interface PluginState {
    'delegate': {
      cards: Shaped<Card[]>; url: Shaped<string>; expanded: Shaped<string[]>
      model: Shaped<string>; chat: Shaped<Record<string, ChatMessage[]>>; fold: Shaped<string[]>; composer: Shaped<boolean>
      picked: Shaped<Record<string, string>>; costs: Shaped<string[]>; prompt: Shaped<string[]>; rename: Shaped<string>; draft: Shaped<Record<string, number>>; waiting: Shaped<Record<string, { text: string; at: number }>>; models: Shaped<{ default: string; options: { value: string; label: string }[]; engines: { value: string; label: string; models: string[] }[]; defaultEngine: string }>; engine: Shaped<string>; moving: Shaped<string>; mine: Shaped<string[]>; posted: Shaped<string[]>
    }
  }
}
