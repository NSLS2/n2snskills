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
    // The version requests go over the network, so keep their answers a minute; the token files are local and
    // read every time, so a file caught while its helper rewrites it is read again on the next refresh.
    let versions: { at: number; hub: string; router: string } | undefined
    const status = async () => {
      const [tokens, fresh] = await Promise.all([
        readTokens(credsRoot(process.env, process.getuid?.())),
        versions && Date.now() - versions.at < CACHE_MS
          ? versions
          : Promise.all([version(ctx.options.hubUrl, "/hub/api"), version(ctx.options.routerUrl, "/_assistant/health")]).then(
              ([hub, router]) => (versions = { at: Date.now(), hub, router }),
            ),
      ])
      return {
        tokens: tokens.map((t) => ({ name: t.name, state: t.state, left: leftLabel(t), access: accessItems(t).join(", ") || summary(t) })),
        hub: fresh.hub,
        router: fresh.router,
      }
    }
    const registration = await ctx.rpc.register(AssistantInfo, { status: status as never })
    return () => registration.dispose()
  },
})
