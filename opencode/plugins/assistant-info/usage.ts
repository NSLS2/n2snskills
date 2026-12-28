// The caller's own AI gateway quota and usage, from the gateway's GET /usage/me. Tested by `node --test usage.test.ts`.
//
// The request goes only to https://$AIFAPIM_HOST, the gateway the session's model requests use, with the
// session's own gateway token ($AIFAPIM_TOKEN_FILE). The token is read for the request and never returned,
// logged or kept. Every text in the answer is cleaned and cut before it is shown.
import { clean, readSmall } from "./tokens.ts"

/** Short texts for the panel. `tier` is empty when the gateway gave no answer; `note` then says why. */
export type Usage = { tier: string; day: string; month: string; note: string; dayPercent?: number; monthPercent?: number }

// A host name (letters, digits, dot, hyphen, underscore) or a bracketed IPv6 address, with an optional port:
// nothing that could add a path, a user or another scheme.
const HOST = /^([A-Za-z0-9._-]+|\[[0-9A-Fa-f:.]+\])(:\d{1,5})?$/

const compact = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 })

export const USAGE_NOTE = "Note: AI Gateway usage metrics displayed here may lag behind usage."

/** Green below 50%, amber up to 75%, red above. */
export function level(percent: number | undefined): "ok" | "soon" | "bad" | undefined {
  if (percent === undefined) return undefined
  return percent < 50 ? "ok" : percent <= 75 ? "soon" : "bad"
}

function count(n: unknown): n is number {
  return typeof n === "number" && Number.isFinite(n) && n >= 0
}

function period(value: unknown): { text: string; percent?: number } {
  const { limit, used } = (typeof value === "object" && value !== null ? value : {}) as Record<string, unknown>
  if (!count(limit)) return { text: "unknown" }
  if (!count(used)) return { text: `${compact.format(limit)} limit, use not known` }
  const percent = limit > 0 ? Math.min(100, Math.round((used / limit) * 100)) : 100
  return { text: `${compact.format(used)} of ${compact.format(limit)}`, percent }
}

function unavailable(note: string): Usage {
  return { tier: "", day: "", month: "", note }
}

/** The panel's texts from a /usage/me answer. */
export function describeUsage(body: unknown): Usage {
  if (typeof body !== "object" || body === null || Array.isArray(body)) return unavailable("the gateway's answer is not readable")
  const b = body as Record<string, unknown>
  const day = period(b.day)
  const month = period(b.month)
  return {
    tier: typeof b.tier === "string" && b.tier ? clean(b.tier, 32) : "unknown",
    day: day.text,
    month: month.text,
    note: typeof b.note === "string" ? clean(b.note, 200) : "",
    ...(day.percent !== undefined && { dayPercent: day.percent }),
    ...(month.percent !== undefined && { monthPercent: month.percent }),
  }
}

async function errorCode(res: Response): Promise<unknown> {
  try {
    return ((await res.json()) as { error?: { code?: unknown } })?.error?.code
  } catch {
    return undefined
  }
}

/**
 * Ask the gateway for the session's own quota and usage. Undefined when the session has no gateway token. The
 * token is $AIFAPIM_TOKEN_FILE, or `fallbackFile` (the aifapim token under the creds directory) when that is not set.
 */
export async function gatewayUsage(
  env: Record<string, string | undefined>,
  timeoutMs: number,
  fallbackFile?: string,
): Promise<Usage | undefined> {
  const path = env.AIFAPIM_TOKEN_FILE || fallbackFile
  const file = path ? await readSmall(path) : undefined
  const token = file && "text" in file ? file.text.trim() : ""
  if (!token) return undefined
  const host = (env.AIFAPIM_HOST ?? "").trim()
  if (!HOST.test(host)) return unavailable("no AI gateway is set for this session")
  try {
    const res = await fetch(`https://${host}/usage/me`, {
      headers: { Authorization: `Bearer ${token}` },
      signal: AbortSignal.timeout(timeoutMs),
      redirect: "error",
    })
    if (res.status === 429) return unavailable("asked too often; try again in a minute")
    // Only the gateway's own JSON refusal is read, for its code; Front Door's HTML 403 is "not available".
    if (res.status === 403 && (await errorCode(res)) === "key_blocked")
      return unavailable("your AI gateway access is blocked; ask the AI gateway team")
    if (!res.ok) return unavailable(`not available (HTTP ${res.status})`)
    return describeUsage(await res.json())
  } catch {
    return unavailable("not available")
  }
}
