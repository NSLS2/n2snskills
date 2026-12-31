import { Plugin } from "@opencode/plugin"
import { AssistantInfo } from "./rpc.ts"
import { accessItems, clean, credsRoot, leftLabel, readTokens, summary } from "./tokens.ts"
import { routerOrigin } from "./router.ts"
import { gatewayUsage, type Usage } from "./usage.ts"

const CACHE_MS = 60_000
const TIMEOUT_MS = 4_000

async function version(base: unknown, path: string): Promise<string | undefined> {
  if (typeof base !== "string" || !base) return undefined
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
    // The requests go over the network, so keep their answers a minute (the gateway allows 10 usage calls a
    // minute). The pending requests are kept too, so calls that arrive together share one set. The token
    // files are local and read every time, so a file caught while its helper rewrites it is read again on
    // the next refresh.
    const routerUrl = routerOrigin(ctx.options.routerUrl, process.env)
    let remote: { at: number; answer: Promise<{ hub?: string; router?: string; gateway?: Usage }> } | undefined
    const status = async () => {
      if (!remote || Date.now() - remote.at >= CACHE_MS)
        remote = {
          at: Date.now(),
          answer: Promise.all([
            version(ctx.options.hubUrl, "/hub/api"),
            version(routerUrl, "/_assistant/health"),
            gatewayUsage(process.env, TIMEOUT_MS),
          ]).then(([hub, router, gateway]) => ({ hub, router, gateway })),
        }
      const [tokens, fresh] = await Promise.all([readTokens(credsRoot(process.env, process.getuid?.())), remote.answer])
      return {
        tokens: tokens.map((t) => ({ name: t.name, state: t.state, left: leftLabel(t), access: accessItems(t).join(", ") || summary(t) })),
        ...(fresh.hub && { hub: fresh.hub }),
        ...(fresh.router && { router: fresh.router }),
        ...(fresh.gateway && { gateway: fresh.gateway }),
      }
    }
    const registration = await ctx.rpc.register(AssistantInfo, { status: status as never, address: (async () => (routerUrl ? { routerUrl } : {})) as never })
    return () => registration.dispose()
  },
})
