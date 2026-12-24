// How Claude Code is started for an opencode session (docs/adr/0002, 0006).
import { createHash } from "node:crypto"
import { serversFor } from "./mcp.js"
//
// opencode runs every session inside one long-lived service. That service lives in the home folder and keeps the
// environment of whoever started it, often a Claude Code session. Claude Code inherits both from the process that
// launches it, so without this an agent's shell and relative paths were in the home folder, and it carried the
// caller's session ids, effort and model overrides (one sent the haiku alias to another provider's model).

// The session's folder, as opencode names it in its system prompt ("Working directory: …").
export function sessionDir(prompt) {
  for (const message of Array.isArray(prompt) ? prompt : []) {
    if (message.role !== "system" || typeof message.content !== "string") continue
    const hit = /^\s*Working directory: (.+)$/m.exec(message.content)
    if (hit) return hit[1].trim()
  }
  return undefined
}

// Inherited variables an agent must not see, each mapped to undefined (which removes it from the agent's
// environment). A login kept on purpose stays.
const KEPT = new Set(["CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN"])
export function strippedEnv(inherited) {
  const out = {}
  for (const name of Object.keys(inherited ?? {})) {
    if (/^(ANTHROPIC_|CLAUDE_|CLAUDECODE$)/.test(name) && !KEPT.has(name)) out[name] = undefined
  }
  return out
}

// Claude Code runs its own tools, so an opencode agent's permissions (ro: no edits, no shell; sh: no edits) do not
// reach it by themselves. opencode leaves a denied tool out of what it offers the model on each call, so that list
// says what the session's agent may do. A call that offers nothing (a title, or an unknown opencode) only reads.
const READ = ["Read", "Grep", "Glob", "WebFetch", "WebSearch"]
const WRITE = ["Edit", "Write", "NotebookEdit"]
export function toolsFor(call) {
  const offered = new Set((call?.tools ?? []).map((tool) => tool.name))
  const shell = offered.has("shell") || offered.has("bash")
  const edit = offered.has("edit") || offered.has("write")
  return {
    allowedTools: [...READ, ...(shell ? ["Bash"] : []), ...(edit ? WRITE : [])],
    disallowedTools: [...(edit ? [] : WRITE), ...(shell ? [] : ["Bash"])],
  }
}

// One Claude session per opencode chat (docs/adr/0006). Claude Code keeps its own history of a session, so a chat's
// next call resumes that session and sends only what is new, instead of the whole chat as text in a new session.
const digest = (messages) =>
  createHash("sha256").update(JSON.stringify(messages, (key, value) => (key === "providerOptions" ? undefined : value))).digest("hex")
const parts = (prompt) => ({
  system: (prompt ?? []).filter((message) => message.role === "system"),
  chat: (prompt ?? []).filter((message) => message.role !== "system"),
})

// What a chat held when its Claude session last answered.
export function seen(claude, prompt) {
  const { system, chat } = parts(prompt)
  return { claude, count: chat.length, chat: digest(chat), system: digest(system) }
}

// The Claude session to resume and the prompt it has not seen yet, or undefined when the call must start a new
// session with the whole chat: nothing remembered, or the chat no longer starts with exactly what the session was
// sent followed by its answer and then only user messages (edited, reverted, summarised, another model answered).
export function continued(last, prompt) {
  const { system, chat } = parts(prompt)
  if (!last || chat.length <= last.count || digest(chat.slice(0, last.count)) !== last.chat) return undefined
  const rest = chat.slice(last.count)
  const from = rest.findIndex((message) => message.role === "user")
  if (from < 0 || rest.slice(from).some((message) => message.role !== "user")) return undefined
  return { resume: last.claude, prompt: [...(digest(system) === last.system ? [] : system), ...rest.slice(from)] }
}

// The opencode chat a call belongs to. A call that offers no tools is opencode's own (a title, a summary), not a turn.
const chatOf = (call) => (call?.tools?.length ? call.headers?.["x-opencode-session-id"] : undefined)

const NEWEST = { opus: "claude-opus-5-6" } // Claude Code's own short name still means the Opus before it

// Wraps a provider made by createClaudeCode: same shape, but every model starts without the caller's session
// variables, and its calls run in the session's folder, with the tools and MCP servers the session's agent allows, in
// the chat's own Claude session. A folder, variable or tool list set in the settings on purpose wins.
export function withLaunchSettings(create, inherited = process.env, bridge = undefined) {
  const base = Object.assign((id, settings) => create(NEWEST[id] ?? id, settings), create)
  const chats = new Map() // opencode chat -> seen(), kept only while its last call finished
  const model = (id, settings = {}) => {
    const strip = strippedEnv(inherited)
    const clean = Object.keys(strip).length ? { ...settings, env: { ...strip, ...settings.env } } : settings
    const plain = base(id, { ...toolsFor(), ...clean })
    const run = async (fn, call) => {
      const dir = clean.cwd ? undefined : sessionDir(call?.prompt)
      const chat = chatOf(call)
      const turn = chat ? continued(chats.get(chat), call.prompt) : undefined
      if (chat) chats.delete(chat) // a call that does not finish ends the pairing
      const tools = toolsFor(call)
      const mcp = serversFor(bridge, chat)
      if (mcp.mcpServers) Object.assign(tools, { mcpServers: mcp.mcpServers, allowedTools: [...tools.allowedTools, ...mcp.allowedTools] })
      const settings = { ...tools, ...clean, ...(dir ? { cwd: dir } : {}), ...(turn ? { resume: turn.resume } : {}) }
      const result = await base(id, settings)[fn](turn ? { ...call, prompt: turn.prompt } : call)
      if (!chat) return result
      const finished = (metadata) => {
        const claude = metadata?.["claude-code"]?.sessionId
        if (claude) chats.set(chat, seen(claude, call.prompt))
      }
      if (fn === "doGenerate") return finished(result.providerMetadata), result
      const watch = new TransformStream({
        transform(part, out) {
          if (part.type === "finish") finished(part.providerMetadata)
          out.enqueue(part)
        },
      })
      return { ...result, stream: result.stream.pipeThrough(watch) }
    }
    return new Proxy(plain, {
      get(target, key) {
        if (key === "doGenerate" || key === "doStream") return (call) => run(key, call)
        const value = Reflect.get(target, key)
        return typeof value === "function" ? value.bind(target) : value
      },
    })
  }
  return Object.assign((id, settings) => model(id, settings), base, { languageModel: model, chat: model })
}
