// NSLS-II session info for OpenCode v2 (TUI plugin): a sidebar panel with the OpenCode version, the user's AI
// gateway use (tier, today and this month, with the share used coloured), and the NSLS-II API tokens this
// session can see with the time each has left. Shown only when there is something to show: a session with
// no gateway token and no token files gets no panel.
//
// Read-only. It reads the token files and asks the AI gateway for the user's own usage (see usage.ts), once a
// minute, and never shows or keeps a token. The Assistant's own pages and buttons are in the GUI part.
import { Plugin } from "@opencode/plugin/tui"
import { TextAttributes, type RGBA } from "@opentui/core"
import { join } from "node:path"
import { createSignal, For, Show } from "solid-js"
import { credsRoot, leftLabel, readTokens, type State, type TokenInfo } from "./tokens.ts"
import { gatewayUsage, level, USAGE_NOTE, type Usage } from "./usage.ts"

const REFRESH_MS = 60_000
const TIMEOUT_MS = 4_000
// Characters of the note on one line: the inside of the border and padding of a default-width sidebar.
const NOTE_CHARS = 30
// Width of the label column, so the values line up and a label is never squeezed ("This month" is the longest).
const LABEL_WIDTH = 11

type Color = RGBA | string

function wrap(text: string, width: number): string[] {
  const lines: string[] = []
  let line = ""
  for (const word of text.split(" ")) {
    if (line && line.length + 1 + word.length > width) {
      lines.push(line)
      line = word
    } else line = line ? `${line} ${word}` : word
  }
  return line ? [...lines, line] : lines
}

// Theme token by path; undefined when this theme does not have it.
function pick(obj: unknown, path: string): unknown {
  let cur: unknown = obj
  for (const key of path.split(".")) {
    if (typeof cur !== "object" || cur === null) return undefined
    cur = (cur as Record<string, unknown>)[key]
  }
  return cur ?? undefined
}

export default Plugin.define({
  id: "assistant-info",
  setup(context) {
    const root = credsRoot(process.env, process.getuid?.())
    const [tokens, setTokens] = createSignal<TokenInfo[]>([])
    const [gateway, setGateway] = createSignal<Usage | undefined>()
    const [loaded, setLoaded] = createSignal(false)

    // One read at a time; a caller that comes while a read runs waits for that read.
    let running: Promise<void> | undefined
    const refresh = (): Promise<void> => {
      running ??= (async () => {
        try {
          const [list, usage] = await Promise.all([readTokens(root), gatewayUsage(process.env, TIMEOUT_MS, root && join(root, "aifapim", "token"))])
          setTokens(list)
          setGateway(usage)
        } catch {
          setTokens([])
          setGateway(undefined)
        } finally {
          setLoaded(true)
          running = undefined
        }
      })()
      return running
    }
    void refresh()
    const timer = setInterval(() => void refresh(), REFRESH_MS)

    // Getters, so each draw reads the current theme (context.theme follows a theme switch).
    const color = {
      get base() {
        return pick(context.theme, "text.base")
      },
      get muted() {
        return pick(context.theme, "text.muted") ?? pick(context.theme, "text.base")
      },
      get border() {
        return pick(context.theme, "border.base") ?? pick(context.theme, "text.muted")
      },
      get title() {
        return pick(context.theme, "markdown.heading") ?? pick(context.theme, "text.base")
      },
      get ok() {
        return pick(context.theme, "text.feedback.success.base") ?? "#7fd98f"
      },
      get soon() {
        return pick(context.theme, "text.feedback.warning.base") ?? "#f5a742"
      },
      get bad() {
        return pick(context.theme, "text.feedback.error.base") ?? "#e06b75"
      },
      get info() {
        return pick(context.theme, "text.feedback.info.base") ?? "#57b5c2"
      },
    } as Record<string, Color>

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

    context.keymap.layer(() => ({
      mode: "global",
      commands: [
        {
          id: "assistant-info.refresh",
          title: "Refresh NSLS-II session info",
          group: "NSLS-II",
          palette: true,
          slash: { name: "sessioninfo" },
          run: () => void refresh().catch(() => {}),
        },
      ],
    }))

    function Field(props: { label: string; value: string; percent?: number; cache?: { read?: string; write?: string; processed?: string } }) {
      const l = () => level(props.percent)
      return (
        <box flexDirection="column">
          <box flexDirection="row">
            <box width={LABEL_WIDTH} flexShrink={0}>
              <text fg={color.muted}>{props.label}</text>
            </box>
            <text fg={color.base}>{props.value}</text>
            <Show when={l()}>
              <text fg={color[l()!]}>{` (${props.percent}%)`}</text>
            </Show>
          </box>
          <Show when={props.cache}>
            {(c) => (
              <text>
                <span style={{ fg: color.muted }}>{c().processed ? "  " : "  Cache "}</span>
                <span style={{ fg: color.base }}>{c().processed ?? c().read ?? "0"}</span>
                <span style={{ fg: color.muted }}>{c().processed ? " processed incl. cache" : " read, "}</span>
                <Show when={!c().processed}>
                  <span style={{ fg: color.base }}>{c().write ?? "0"}</span>
                  <span style={{ fg: color.muted }}>{" write"}</span>
                </Show>
              </text>
            )}
          </Show>
        </box>
      )
    }

    function Gateway(props: { usage: Usage }) {
      const u = () => props.usage
      return (
        <box flexDirection="column">
          <text fg={color.title} attributes={TextAttributes.BOLD}>
            AI gateway
          </text>
          <Show when={u().tier} fallback={<text fg={color.muted}>Usage not available</text>}>
            <Field label="Tier" value={u().tier} />
            <Field label="Today" value={u().day} percent={u().dayPercent} cache={u().dayCache} />
            <Field label="This month" value={u().month} percent={u().monthPercent} cache={u().monthCache} />
            <Show when={u().cost}>
              {(c) => (
                <>
                  <Field label="Cost today" value={c().day} />
                  <Field label="Cost month" value={c().month} />
                </>
              )}
            </Show>
          </Show>
          <For each={wrap(u().tier ? USAGE_NOTE : u().note, NOTE_CHARS)}>{(line) => <text fg={color.muted}>{line}</text>}</For>
        </box>
      )
    }

    function Tokens() {
      return (
        <box flexDirection="column">
          <text fg={color.title} attributes={TextAttributes.BOLD}>
            Tokens
          </text>
          <For each={tokens()}>
            {(tok) => (
              <box flexDirection="row" justifyContent="space-between">
                <text>
                  <span style={{ fg: stateColor(tok.state) }}>{`${tok.minutesLeft === undefined ? "○" : "●"} `}</span>
                  <span style={{ fg: color.base }}>{tok.name}</span>
                </text>
                <text fg={tok.minutesLeft === undefined ? color.muted : stateColor(tok.state)}>{leftLabel(tok)}</text>
              </box>
            )}
          </For>
        </box>
      )
    }

    function Panel() {
      return (
        <Show when={loaded() && (gateway() || tokens().length > 0)}>
          <box
            flexDirection="column"
            border
            borderStyle="rounded"
            borderColor={color.border}
            paddingX={1}
            marginBottom={1}
            gap={1}
          >
            <box flexDirection="column">
              <text fg={color.title} attributes={TextAttributes.BOLD}>
                NSLS-II
              </text>
              <Field label="OpenCode" value={context.app.version} />
            </box>
            <Show when={gateway()}>{(usage) => <Gateway usage={usage()} />}</Show>
            <Show when={tokens().length > 0}>
              <Tokens />
            </Show>
          </box>
        </Show>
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
