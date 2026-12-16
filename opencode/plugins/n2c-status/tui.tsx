// n2c-status for OpenCode v2 (TUI plugin): a sidebar panel that shows which NSLS-II API tokens this
// session can see (the files n2c-token, m365-token, github-token and slack-token keep under
// ${N2SN_CREDS_DIR:-$XDG_RUNTIME_DIR/nsls2/creds}), how long each has left, and what access it gives.
// Click the header to fold the panel, the icon at its right to cycle the view (count, compact, full;
// the palette command picks one), and a token for its detail. `/n2c` opens a list with the full
// detail (roles, scopes, expiry in Eastern time, the skills each opens).
//
// Read-only: it reads the files, decodes only the payload of an access token (see lib.ts), makes no
// network calls and never shows or keeps a token. In a bwopencode2 sandbox it shows what was mounted
// with --n2c-token.
//
// Loaded on every host with index.js, but inert unless the launcher asks for it: the panel and its
// commands exist only when N2SN_CREDS_DIR is set, which bwopencode2 and bla do when they mount
// tokens (see README.md).
import { Plugin } from "@opencode/plugin/tui"
import { TextAttributes, type RGBA } from "@opentui/core"
import { createSignal, For, Show } from "solid-js"
import {
  countLine,
  credsRoot,
  detail,
  fractionLeft,
  leftLabel,
  noTokensHint,
  overall,
  readTokens,
  summary,
  summaryLines,
  type State,
  type TokenInfo,
} from "./lib.ts"

const REFRESH_MS = 30_000

// Views of the panel, in the order the header icon cycles through them.
type View = "count" | "compact" | "full"
const VIEWS: { id: View; icon: string; title: string; description: string }[] = [
  { id: "count", icon: "▤", title: "Count", description: "One line under each token: the number of roles or scopes" },
  { id: "compact", icon: "▭", title: "Compact", description: "Only the token name and the time left" },
  { id: "full", icon: "▦", title: "Full", description: "Every role or scope, wrapped" },
]
const BAR_CELLS = 5
// Characters a line under a token may use, including its two-space indent: the inside of the border
// and padding of a default-width sidebar.
const LINE_CHARS = 32
// A press and release on the same element within this time is a click.
const CLICK_MS = 1000

type Color = RGBA | string
type MouseLike = { button?: number; stopPropagation?: () => void }

// Mouse handlers that act on a left click made on this element: a press here, then a release here. A
// release alone (for example the end of a text selection) does nothing. The action runs after the
// release so that a dialog it opens is not closed by that release.
function onClick(action: () => void) {
  let pressedAt = 0
  return {
    onMouseDown: (event?: MouseLike) => {
      event?.stopPropagation?.()
      pressedAt = event?.button === undefined || event.button === 0 ? Date.now() : 0
    },
    onMouseUp: (event?: MouseLike) => {
      event?.stopPropagation?.()
      const clicked = pressedAt !== 0 && Date.now() - pressedAt < CLICK_MS
      pressedAt = 0
      if (clicked) setTimeout(action, 0)
    },
  }
}

// Theme token by path; undefined when this theme does not have it. Colors are RGBA objects.
function pick(obj: unknown, path: string): unknown {
  let cur: unknown = obj
  for (const key of path.split(".")) {
    if (typeof cur !== "object" || cur === null) return undefined
    cur = (cur as Record<string, unknown>)[key]
  }
  return cur ?? undefined
}

export default Plugin.define({
  id: "n2c-status",
  setup(context) {
    if (!process.env.N2SN_CREDS_DIR) return
    const root = credsRoot(process.env, process.getuid?.())
    const [tokens, setTokens] = createSignal<TokenInfo[]>([])
    const [loaded, setLoaded] = createSignal(false)

    // Panel settings, kept across sessions: folded, and the view (see VIEWS).
    type Prefs = { collapsed: boolean; view: View }
    let store: Partial<Prefs> | undefined
    let saveStore: ((fn: (draft: Prefs) => void) => unknown) | undefined
    try {
      // The store is a reactive object and a function that takes a draft to change and saves it.
      ;[store, saveStore] = context.storage.store("panel", { initial: { collapsed: false, view: "count" } }) as never
    } catch {
      store = undefined
    }
    const save = (fn: (draft: Prefs) => void) => {
      try {
        void Promise.resolve(saveStore?.(fn)).catch(() => {})
      } catch {
        // keep the in-memory state only
      }
    }
    // Read the store on every render (it is reactive and may load after setup). A choice made in this
    // window is kept for this window; other windows read it from the store when they start.
    const [localCollapsed, setCollapsed] = createSignal<boolean>()
    const [localView, setView] = createSignal<View>()
    const collapsed = () => localCollapsed() ?? store?.collapsed === true
    const view = (): View => {
      const v = localView() ?? store?.view
      return VIEWS.some((x) => x.id === v) ? (v as View) : "count"
    }
    const toggle = () => {
      const next = !collapsed()
      setCollapsed(next)
      save((draft) => void (draft.collapsed = next))
    }
    const chooseView = (next: View) => {
      setView(next)
      if (collapsed()) toggle()
      save((draft) => void (draft.view = next))
    }
    const nextView = () => {
      const i = VIEWS.findIndex((v) => v.id === view())
      chooseView(VIEWS[(i + 1) % VIEWS.length]!.id)
    }
    const pickView = async () => {
      const picked = await context.ui.dialog.select({
        title: "N2C tokens panel view",
        current: view(),
        options: VIEWS.map((v) => ({ title: `${v.icon}  ${v.title}`, value: v.id, description: v.description })),
      })
      if (picked) chooseView(picked as View)
    }

    // One read at a time; a caller that comes while a read runs waits for that read.
    let running: Promise<void> | undefined
    const refresh = (): Promise<void> => {
      running ??= (async () => {
        try {
          setTokens(await readTokens(root))
        } catch {
          setTokens([])
        } finally {
          setLoaded(true)
          running = undefined
        }
      })()
      return running
    }
    void refresh()
    const timer = setInterval(() => void refresh(), REFRESH_MS)

    // Theme colours are read when the panel draws, not once here, so a theme switch reaches the panel.
    const themed = (path: string, fallback?: string): Color =>
      (pick(context.theme, path) as Color | undefined) ?? (fallback !== undefined ? fallback : (pick(context.theme, "text.base") as Color))
    const color = {
      get base() {
        return themed("text.base")
      },
      get muted() {
        return themed("text.muted")
      },
      get border() {
        return (pick(context.theme, "border.base") as Color | undefined) ?? themed("text.muted")
      },
      get title() {
        return themed("markdown.heading")
      },
      get ok() {
        return themed("text.feedback.success.base", "#7fd98f")
      },
      get soon() {
        return themed("text.feedback.warning.base", "#f5a742")
      },
      get bad() {
        return themed("text.feedback.error.base", "#e06b75")
      },
      get info() {
        return themed("text.feedback.info.base", "#57b5c2")
      },
    }

    const stateColor = (state: State): Color => {
      switch (state) {
        case "ok":
          return color.ok
        case "soon":
          return color.soon
        case "expired":
        case "bad":
        case "empty":
          return color.bad
        default:
          return color.info
      }
    }

    const showToken = async (token: TokenInfo) => {
      await context.ui.dialog.alert({ title: token.name, message: detail(token) })
    }
    const run = (task: () => Promise<unknown>) => () => void task().catch(() => {})

    const showList = async () => {
      await refresh()
      let current: string | undefined
      for (;;) {
        const list = tokens()
        if (!list.length) {
          await context.ui.dialog.alert({
            title: "N2C tokens",
            message: root
              ? `No tokens found in ${root}.\n${noTokensHint(process.env)}`
              : "No credentials directory (N2SN_CREDS_DIR or XDG_RUNTIME_DIR is not set).",
          })
          return
        }
        const name = await context.ui.dialog.select({
          title: "N2C tokens",
          current,
          options: list.map((tok) => ({
            title: `${tok.name}  ${leftLabel(tok)}`,
            value: tok.name,
            description: summary(tok, 120),
          })),
        })
        if (!name) return
        current = name
        const token = list.find((tok) => tok.name === name)
        if (token) await showToken(token)
      }
    }

    context.keymap.layer(() => ({
      mode: "global",
      commands: [
        {
          id: "n2c-status.show",
          title: "Show N2C tokens and access",
          group: "NSLS-II",
          palette: true,
          slash: { name: "n2c" },
          run: run(showList),
        },
        {
          id: "n2c-status.view",
          title: "Choose the N2C tokens panel view (count, compact, full)",
          group: "NSLS-II",
          palette: true,
          run: run(pickView),
        },
      ],
    }))

    function Bar(props: { token: TokenInfo }) {
      const cells = () => {
        const f = fractionLeft(props.token)
        if (f === undefined) return undefined
        const filled = props.token.minutesLeft !== undefined && props.token.minutesLeft > 0 ? Math.max(1, Math.round(f * BAR_CELLS)) : 0
        return { filled, empty: BAR_CELLS - filled }
      }
      return (
        <Show when={cells()}>
          {(c) => (
            <text>
              <span style={{ fg: stateColor(props.token.state) }}>{"▰".repeat(c().filled)}</span>
              <span style={{ fg: color.border }}>{"▱".repeat(c().empty)}</span>
            </text>
          )}
        </Show>
      )
    }

    function Row(props: { token: TokenInfo }) {
      const tok = () => props.token
      const dot = () => (tok().minutesLeft === undefined ? "○" : "●")
      const lines = () => {
        if (view() === "compact") return []
        if (view() === "full") return summaryLines(tok(), LINE_CHARS - 2)
        return [countLine(tok())].filter(Boolean)
      }
      const click = onClick(run(() => showToken(tok())))
      return (
        <box flexDirection="column" onMouseDown={click.onMouseDown} onMouseUp={click.onMouseUp}>
          <box flexDirection="row" justifyContent="space-between">
            <text>
              <span style={{ fg: stateColor(tok().state) }}>{`${dot()} `}</span>
              <span style={{ fg: color.base }}>{tok().name}</span>
            </text>
            <box flexDirection="row" gap={1}>
              <Bar token={tok()} />
              <text fg={tok().minutesLeft === undefined ? color.muted : stateColor(tok().state)}>{leftLabel(tok())}</text>
            </box>
          </box>
          <For each={lines()}>{(line) => <text fg={color.muted}>{`  ${line}`}</text>}</For>
        </box>
      )
    }

    function Panel() {
      const status = () => overall(tokens())
      const header = onClick(toggle)
      const icon = onClick(nextView)
      const sandboxed = Boolean(process.env.BWRAP_SANDBOX)
      return (
        <box flexDirection="column" border borderStyle="rounded" borderColor={color.border} marginBottom={1}>
          <box
            flexDirection="row"
            justifyContent="space-between"
            paddingX={1}
            border={collapsed() ? false : ["bottom"]}
            borderColor={color.border}
            onMouseDown={header.onMouseDown}
            onMouseUp={header.onMouseUp}
          >
            <text>
              <span style={{ fg: color.muted }}>{collapsed() ? "▶ " : "▾ "}</span>
              <span style={{ fg: color.title, attributes: TextAttributes.BOLD }}>N2C tokens</span>
            </text>
            <box flexDirection="row" gap={1}>
              <Show when={loaded()}>
                <text fg={stateColor(status().state)}>{status().text}</text>
              </Show>
              <text fg={color.muted} onMouseDown={icon.onMouseDown} onMouseUp={icon.onMouseUp}>
                {VIEWS.find((v) => v.id === view())?.icon ?? "▤"}
              </text>
            </box>
          </box>
          <Show when={!collapsed()}>
            <box flexDirection="column" paddingX={1}>
              <Show when={loaded() && tokens().length === 0}>
                <text fg={color.muted}>none mounted</text>
                <text fg={color.muted}>{sandboxed ? "relaunch with --n2c-token" : "host: n2c-token login"}</text>
              </Show>
              <For each={tokens()}>{(tok) => <Row token={tok} />}</For>
            </box>
          </Show>
        </box>
      )
    }

    const unslot = context.ui.slot({ append: "sidebar.content", render: () => <Panel /> })

    return () => {
      clearInterval(timer)
      try {
        unslot()
      } catch {
        // the slot is already gone
      }
    }
  },
})
