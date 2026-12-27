import { Plugin } from "@opencode/plugin"
import { AssistantInfo } from "./rpc.ts"
import { accessItems, clean, credsRoot, leftLabel, readTokens, summary } from "./tokens.ts"

const CACHE_MS = 60_000
const TIMEOUT_MS = 4_000

async function version(base: unknown, path: string): Promise<string> {
  if (typeof base !== "string" || !base) return "not set"
  try {
    const res = await fetch(base.replace(/\/+$/, "") + path, { signal: AbortSignal.timeout(TIMEOUT_MS), redirect: "error" })
    if (!res.ok) return `unknown (HTTP ${res.status})`
    const body = (await res.json()) as { version?: unknown }
    return typeof body.version === "string" ? clean(body.version, 40) : "unknown"
  } catch {
    return "unknown"
  }
}

export default Plugin.define({
  id: "assistant-info",
  async setup(ctx) {
    if (typeof ctx.options.routerUrl !== "string" || !ctx.options.routerUrl) return
    let cached: { at: number; value: unknown } | undefined
    const status = async () => {
      if (cached && Date.now() - cached.at < CACHE_MS) return cached.value
      const [tokens, hub, router] = await Promise.all([
        readTokens(credsRoot(process.env, process.getuid?.())),
        version(ctx.options.hubUrl, "/hub/api"),
        version(ctx.options.routerUrl, "/_assistant/health"),
      ])
      const value = {
        tokens: tokens.map((t) => ({ name: t.name, state: t.state, left: leftLabel(t), access: accessItems(t).join(", ") || summary(t) })),
        hub,
        router,
      }
      // A token file is empty for a moment while its helper rewrites it: show that once, do not keep it.
      cached = tokens.some((t) => t.state === "empty") ? undefined : { at: Date.now(), value }
      return value
    }
    const registration = await ctx.rpc.register(AssistantInfo, { status: status as never })
    return () => registration.dispose()
  },
})
