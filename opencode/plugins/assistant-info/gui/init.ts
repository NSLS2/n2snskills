import plugin from "@opencode/plugin"
import ui from "@opencode/ui"

type Cache = { read?: string; write?: string; processed?: string }
type Row = { name: string; state: string; left: string; access: string }
type Usage = {
  tier: string
  day: string
  month: string
  note: string
  dayPercent?: number
  monthPercent?: number
  dayCache?: Cache
  monthCache?: Cache
  cost?: { day: string; month: string }
}
type Status = { tokens: Row[]; hub?: string; router?: string; gateway?: Usage }

const STALE_MS = 60_000

const CONNECTIONS = ["github", "slack", "m365"]

const INK: Record<string, string> = { ok: "status-success", soon: "status-warning", expired: "status-danger", bad: "status-danger", empty: "status-danger" }

// Green below 50%, amber up to 75%, red above.
function tone(percent: number | undefined): string {
  if (percent === undefined) return "text-base"
  return percent < 50 ? "status-success" : percent <= 75 ? "status-warning" : "status-danger"
}

const USAGE_NOTE = "Note: AI Gateway usage metrics displayed here may lag behind usage. Costs are approximate."

function field(label: string, value: string, extra: ReturnType<typeof ui.text>[] = []) {
  return ui.row({ gap: 8 }, [ui.text(label, { color: "text-weak" }), ui.text(value, { color: "text-base" }), ...extra])
}

// The cache line: grey words, white numbers.
function cacheRow(cache: Cache) {
  const grey = (text: string) => ui.text(text, { size: 12, color: "text-weak" })
  const white = (text: string) => ui.text(text, { size: 12, color: "text-base" })
  return ui.row({ gap: 4 }, cache.processed
    ? [white(cache.processed), grey("processed incl. cache")]
    : [grey("Cache"), white(cache.read ?? "0"), grey("read,"), white(cache.write ?? "0"), grey("write")])
}

function usageRow(label: string, text: string, percent: number | undefined, cache?: Cache) {
  const row = field(label, text, percent === undefined ? [] : [ui.text(`(${percent}%)`, { color: tone(percent) })])
  return cache ? ui.col({ gap: 0 }, [row, cacheRow(cache)]) : row
}

function rows(status: Status | undefined, assistant: boolean): Row[] {
  if (!status) return []
  if (!assistant) return status.tokens
  const missing = CONNECTIONS.filter((name) => !status.tokens.some((t) => t.name === name))
  return [...status.tokens, ...missing.map((name) => ({ name, state: "empty", left: "not connected", access: "" }))]
}

export default plugin.defineWindow((ctx) => {
  const Layout = ctx.GetService("Layout")
  const Server = ctx.GetService("Server")
  const System = ctx.GetService("System")
  const App = ctx.GetService("App")
  const Theme = ctx.GetService("Theme")
  const changed = ctx.CreateSignal()
  // The router's origin, asked of the active server (its option or $N2SN_ROUTER_URL, checked there), so the
  // links and the health check use the same address. Empty until found.
  let routerUrl = ""
  let status: Status | undefined
  let error = ""
  let loading = false
  let loadedAt = 0
  let visible = true
  let stopped = false
  // The window talks to the server of the session it shows, so what was read belongs to that server only.
  let server = App.Route().server ?? ""
  // Each load has a number; a reply that is not for the latest one is dropped.
  let generation = 0

  App.RouteChanged.Connect((route) => {
    const next = route.server ?? ""
    if (next === server) return
    server = next
    generation++
    loading = false
    status = undefined
    error = ""
    loadedAt = 0
    routerUrl = ""
    findRouter()
    changed.Fire()
  })
  App.VisibilityChanged.Connect((shown: boolean) => {
    visible = shown
  })
  ctx.Disposing.Connect(() => {
    stopped = true
  })

  const page = (path: string) => {
    const scheme = Theme.Scheme()
    return routerUrl + path + (["light", "dark", "system"].includes(scheme) ? `?scheme=${scheme}` : "")
  }

  // Asked at start, when the server changes and on Refresh. An answer to an older question (or for another
  // server) is dropped.
  let asked = 0
  const findRouter = () => {
    const key = server
    const mine = ++asked
    task.spawn(async () => {
      const res = await Server.RpcAsync("assistant-info", "address", {}, key ? { server: key } : undefined)
      if (mine !== asked) return
      // A failed call keeps what was known; only an answer with no address clears it.
      if (!res.ok) return
      const found = (res.json as { output?: { routerUrl?: string } }).output?.routerUrl ?? ""
      if (found === routerUrl) return
      routerUrl = found
      changed.Fire()
    })
  }

  const load = () => {
    findRouter()
    const key = server
    const mine = ++generation
    loading = true
    loadedAt = System.Now()
    changed.Fire()
    task.spawn(async () => {
      const res = await Server.RpcAsync("assistant-info", "status", {}, key ? { server: key } : undefined)
      if (mine !== generation) return
      loading = false
      if (res.ok) {
        const body = res.json as { output?: Status }
        status = body.output
        error = status ? "" : "The status call returned nothing"
      } else error = res.error ?? "The status call failed"
      changed.Fire()
    })
  }

  task.spawn(async () => {
    while (!stopped) {
      await task.wait(STALE_MS / 1000)
      if (!stopped && visible && !loading && Layout.PanelState("main") === "visible") load()
    }
  })

  ctx.AddPanel({
    id: "main",
    title: "Session info",
    render: (view) => {
      // Load when the panel is first drawn, and again when it is drawn after a minute, so a reopened panel
      // does not show old times.
      if (!loading && System.Now() - loadedAt > STALE_MS) load()
      const open = (path: string) => view.Handler(() => System.OpenExternal(page(path)))
      return view.Memo("panel", `${changed.Version()}:${server}:${Server.Version()}`, () =>
        ui.col({ w: "full", h: "full", scrollY: true, pad: 16, gap: 12, fill: "bg-base" }, [
          ui.row({ gap: 8 }, [
            ...(routerUrl
              ? [
                  ui.button({ text: "Server", onPress: open("/_assistant/server") }),
                  ui.button({ text: "Connections", onPress: open("/_assistant/connections") }),
                  ui.button({ text: "Home", onPress: open("/") }),
                ]
              : []),
            ui.button({ text: "Refresh", loading, onPress: view.Handler(load) }),
          ]),
          ui.divider(),
          ui.text("Versions", { weight: "semibold" }),
          field("OpenCode", Server.Version() ?? "unknown"),
          ...(routerUrl ? [field("Router", status?.router ?? "…")] : []),
          ...(status?.hub ? [field("JupyterHub", status.hub)] : []),
          ...(status?.gateway
            ? [
                ui.divider(),
                ui.text("AI gateway", { weight: "semibold" }),
                ...(status.gateway.tier
                  ? [
                      field("Tier", status.gateway.tier),
                      usageRow("Today", status.gateway.day, status.gateway.dayPercent, status.gateway.dayCache),
                      usageRow("This month", status.gateway.month, status.gateway.monthPercent, status.gateway.monthCache),
                      ...(status.gateway.cost ? [field("Cost", `${status.gateway.cost.day} today, ${status.gateway.cost.month} this month`)] : []),
                    ]
                  : [ui.text("Usage not available")]),
                ui.text(status.gateway.tier ? USAGE_NOTE : status.gateway.note, { w: "full", wrap: true, size: 12, color: "text-weak" }),
              ]
            : []),
          ...(routerUrl || error || rows(status, !!routerUrl).length
            ? [ui.divider(), ui.text("Tokens", { weight: "semibold" })]
            : []),
          ...(error ? [ui.text(error, { color: "status-danger" })] : []),
          ...rows(status, !!routerUrl).map((t) =>
            ui.col({ w: "full", gap: 2 }, [
              ui.row({ gap: 8, align: "center" }, [
                ui.text(t.name, { weight: "semibold" }),
                ui.text(t.left, { color: INK[t.state] ?? "text-weak" }),
              ]),
              ...(t.access ? [ui.text(t.access, { w: "full", wrap: true, size: 12, color: "text-weak" })] : []),
            ]),
          ),
          ...(status && routerUrl && !rows(status, true).length ? [ui.text("No tokens found", { color: "text-weak" })] : []),
        ]),
      )
    },
  })

  ctx.AddCommand({
    id: "info",
    title: "Show tokens, gateway use and versions",
    slash: { name: "sessioninfo" },
    run: () => Layout.OpenPanel("main"),
  })

  // Shown while there is an address; the window asks again for each server, and `changed.Fire()` makes
  // OpenCode call `show` again.
  ctx.AddTitlebarItem({
    id: "home-btn",
    show: () => (routerUrl ? { label: "Assistant", title: "Open the assistant page", icon: "home" } : undefined),
    run: () => System.OpenExternal(page("/")),
  })

  ctx.AddTitlebarItem({
    id: "connections-btn",
    show: () => (routerUrl ? { label: "Connections", title: "Open the connections page", icon: "connections" } : undefined),
    run: () => System.OpenExternal(page("/_assistant/connections")),
  })

  findRouter()
})
