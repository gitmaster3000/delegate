// Which MCP servers a Claude session may use.
//
// Claude Code runs its own tools and never sees the MCP servers opencode holds, and opencode tells a provider neither
// the agent of a call nor that agent's permissions. So agents.sh records which agent each Claude session runs as, and
// the generated config hands this provider every server in Claude Code's own form and which agent may use which.
import { readFileSync } from "node:fs"
import { join } from "node:path"

// The settings that give a session its agent's servers: { mcpServers, allowedTools }, or {} when it gets none (no
// bridge, a session agents.sh did not start, a plain agent, a server that is no longer set up).
export function serversFor(bridge, session) {
  if (!bridge?.sessions || !/^[\w-]+$/.test(session ?? "")) return {}
  let agent
  try {
    agent = readFileSync(join(bridge.sessions, session), "utf8").trim()
  } catch {
    return {}
  }
  const names = (bridge.agents?.[agent] ?? []).filter((name) => bridge.servers?.[name])
  if (!names.length) return {}
  return {
    mcpServers: Object.fromEntries(names.map((name) => [name, bridge.servers[name]])),
    allowedTools: names.map((name) => `mcp__${name}`), // every tool of that server
  }
}
