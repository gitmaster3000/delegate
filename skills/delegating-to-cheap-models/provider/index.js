import { createClaudeCode as create } from "ai-sdk-provider-claude-code"
import { withLaunchSettings } from "./launch.js"

// `bridge` is ours (the generated config adds it, see mcp.js); the rest is the package's own options.
export const createClaudeCode = ({ bridge, ...options } = {}) => withLaunchSettings(create(options), process.env, bridge)
