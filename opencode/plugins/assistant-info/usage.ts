// The caller's own AI gateway quota and usage, from the gateway's GET /usage/me. Tested by `node --test usage.test.ts`.
//
// The request goes only to https://$AIFAPIM_HOST, the gateway the session's model requests use, with the
// session's own gateway token ($AIFAPIM_TOKEN_FILE). The token is read for the request and never returned,
// logged or kept. Every text in the answer is cleaned and cut before it is shown.
import { clean, readSmall } from "./tokens.ts"

/** The cache figures of a period, kept apart from their words so the panel can colour the numbers. */
export type Cache = { read: string; write: string } | { processed: string }

/** The gateway's list-price cost, in USD. */
export type Cost = { day: string; month: string }

/** Short texts for the panel. `tier` is empty when the gateway gave no answer; `note` then says why. */
export type Usage = {
  tier: string
  day: string
  month: string
  note: string
  dayPercent?: number
  monthPercent?: number
  dayCache?: Cache
  monthCache?: Cache
  cost?: Cost
}

// A host name (letters, digits, dot, hyphen, underscore) or a bracketed IPv6 address, with an optional port:
// nothing that could add a path, a user or another scheme.
const HOST = /^([A-Za-z0-9._-]+|\[[0-9A-Fa-f:.]+\])(:\d{1,5})?$/

const compact = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 })

export const USAGE_NOTE = "Note: AI Gateway usage metrics displayed here may lag behind usage. Costs are approximate."

/** Green below 50%, amber up to 75%, red above, on the whole percent shown (rounded down, so 100% only when the quota is used up). */
export function level(percent: number | undefined): "ok" | "soon" | "bad" | undefined {
  if (percent === undefined) return undefined
  return percent < 50 ? "ok" : percent <= 75 ? "soon" : "bad"
}

function count(n: unknown): n is number {
  return typeof n === "number" && Number.isFinite(n) && n >= 0
}

// The gateway's quota counts prompt and completion tokens only. `quota_used` is that figure; `used` counts every
// token, Claude cache reads and writes included. The text and the percentage come from `quota_used`, or from `used`
// when the gateway does not send `quota_used` (an older gateway, where `used` was the same number). A `quota_used`
// that is present is never replaced by `used`, so a heavy cache user does not show as over quota.
// `cache` shows the cache reads and writes from `tokens`; without `tokens` it says how much `used` is when that is
// more than twice what counts.
function period(value: unknown): { text: string; percent?: number; cache?: Cache } {
  const v = (typeof value === "object" && value !== null ? value : {}) as Record<string, unknown>
  const { limit, used } = v
  if (!count(limit)) return { text: "unknown" }
  const figure = "quota_used" in v ? v.quota_used : used
  if (!count(figure)) return { text: `${compact.format(limit)} limit, use not known` }
  const percent = limit > 0 ? Math.min(100, Math.floor((figure / limit) * 100)) : 100
  const t = (typeof v.tokens === "object" && v.tokens !== null ? v.tokens : {}) as Record<string, unknown>
  const read = count(t.cache_read) ? t.cache_read : 0
  const write = count(t.cache_write) ? t.cache_write : 0
  const cache: Cache | undefined =
    read + write > 0
      ? { read: compact.format(read), write: compact.format(write) }
      : !("tokens" in v) && "quota_used" in v && count(used) && used > 2 * figure
        ? { processed: compact.format(used) }
        : undefined
  return { text: `${compact.format(figure)} of ${compact.format(limit)}`, percent, ...(cache && { cache }) }
}

const usd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" })

// `cost` is an estimate at list prices (the note says so). Only USD is shown; a period the gateway gives no number
// for says "not known".
function costOf(value: unknown): Cost | undefined {
  if (typeof value !== "object" || value === null) return undefined
  const c = value as Record<string, unknown>
  if (c.currency !== "USD" || !(count(c.day) || count(c.month))) return undefined
  const show = (n: unknown) => (count(n) ? usd.format(n) : "not known")
  return { day: show(c.day), month: show(c.month) }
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
  const cost = costOf(b.cost)
  return {
    tier: typeof b.tier === "string" && b.tier ? clean(b.tier, 32) : "unknown",
    day: day.text,
    month: month.text,
    note: typeof b.note === "string" ? clean(b.note, 400) : "",
    ...(day.percent !== undefined && { dayPercent: day.percent }),
    ...(month.percent !== undefined && { monthPercent: month.percent }),
    ...(day.cache && { dayCache: day.cache }),
    ...(month.cache && { monthCache: month.cache }),
    ...(cost && { cost }),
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
