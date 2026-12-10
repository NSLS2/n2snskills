// n2c-status: pure helpers (no TUI imports), so they can be tested with `node --test lib.test.ts`.
//
// They read the token files that the host helpers keep under
// ${N2SN_CREDS_DIR:-$XDG_RUNTIME_DIR/nsls2/creds}/<name>/token and say what each one is: n2c-token
// (observability, epics, epics-services, docs, croplog, aifapim), m365-token (m365, sharepoint), github-token (github)
// and slack-token (slack, slack-write-list).
//
// Safety: only the middle (payload) segment of an access token is decoded, and only these claims are
// kept: aud, scp, roles, upn, exp, iat. The raw token is never returned, logged or kept. Tokens that are
// not readable (GitHub, Slack) are only checked for presence and age; their expiry is estimated from the
// age, because github-token and slack-token rewrite the file in place each time they get a new token.
// The one other file read as JSON is the slack-write-list file, and only for the names of its lists.
// Every text taken from a file is cleaned of control characters and cut to a sane length.
import { constants } from "node:fs"
import { open, readdir } from "node:fs/promises"
import { join } from "node:path"

export type State = "ok" | "soon" | "expired" | "present" | "empty" | "bad"

export interface TokenInfo {
  name: string
  state: State
  /** Minutes left, for a token with an expiry (rounded down). Negative when expired. */
  minutesLeft?: number
  expiresAt?: number
  /** Minutes since the file changed. */
  ageMinutes?: number
  /** Whole lifetime of the token in minutes (exp - iat, or the fixed lifetime of an opaque token). */
  lifetimeMinutes?: number
  /** True when minutesLeft is estimated from the file's age (GitHub, Slack), not read from the token. */
  estimated?: boolean
  /** Why the file could not be used, for state "bad". */
  problem?: string
  upn?: string
  audience?: string
  roles: string[]
  scopes: string[]
  /** Names of the Slack Lists in a slack-write-list file. */
  lists: string[]
  /** Skills that this token's roles or scopes open, with the role that does it. */
  skills: SkillUse[]
  /** Roles or scopes that no skill uses (shown as they are). */
  unmapped: string[]
}

export interface SkillUse {
  skill: string
  via: string
}

export const SOON_MINUTES = 15
export const MAX_TOKEN_BYTES = 16 * 1024
const MAX_TEXT = 120
const MAX_ITEMS = 64
// Latest exp or iat accepted (year 2100), so a planted value cannot break date formatting.
const MAX_EPOCH_S = 4_102_444_800

// Role or scope -> skills. Checked against the skills and the NSLS-II site file (_site/nsls2.md) in
// /etc/opencode/skills; a role that is not here is shown without a skill.
const ROLE_SKILLS: Record<string, Record<string, string[]>> = {
  observability: {
    "Logs.Read": ["loki-logs", "neteng-flow"],
    "PutLog.Read": ["loki-logs (--target putlog)"],
    "BlueskyLogs.Read": ["loki-logs (--target bluesky)"],
    "Metrics.Read": ["mimir-metrics"],
    "Traces.Read": ["tempo-traces"],
    "Alerts.Read": ["alertmanager-read"],
    "Ansible.Read": ["ansible-read"],
    "Satellite.Read": ["satellite-read"],
    "Network.Read": ["neteng-nedi"],
    "TiledLogs.Read": ["loki-logs (--target tiled)"],
    "AgentAudit.Read": ["loki-logs (--target agents)", "mimir-metrics (--target agents)"],
  },
  epics: {
    "PV.Read": ["epics-pv-live"],
    "Archiver.Read": ["archiver-appliance (beamline config calls)"],
  },
  "epics-services": {
    "Olog.Read": ["olog-legacy (beamline logbooks)"],
  },
  docs: {
    "chat.read": ["n2sn-docs"],
  },
  m365: {
    "Mail.Read": ["m365-read"],
    "Calendars.Read": ["m365-read"],
    "Calendars.Read.Shared": ["m365-read"],
  },
  sharepoint: {
    "Files.Read.All": ["sharepoint-read"],
    "Sites.Read.All": ["sharepoint-read"],
  },
}

// Tokens that cannot be read: the skill that uses each.
const OPAQUE_SKILLS: Record<string, string> = {
  github: "github-pat",
  slack: "slack-read",
  "slack-write-list": "slack-write",
}

// Opaque tokens with a fixed lifetime (minutes). Their helpers write a new token into the file each
// time they refresh, so "file changed + lifetime" is when the token runs out: a GitHub App user token
// lasts 8 hours and a rotating Slack user token 12 hours.
export const OPAQUE_LIFETIME_MIN: Record<string, number> = {
  github: 8 * 60,
  slack: 12 * 60,
}

// The host helper that writes each token, and how to call it.
const HELPERS: Record<string, { refresh: string; login: string }> = {
  observability: { refresh: "n2c-token refresh observability", login: "n2c-token login" },
  epics: { refresh: "n2c-token refresh epics", login: "n2c-token login" },
  "epics-services": { refresh: "n2c-token refresh epics-services", login: "n2c-token login" },
  docs: { refresh: "n2c-token refresh docs", login: "n2c-token login" },
  croplog: { refresh: "n2c-token refresh croplog", login: "n2c-token login" },
  aifapim: { refresh: "n2c-token refresh aifapim", login: "n2c-token login" },
  m365: { refresh: "m365-token refresh", login: "m365-token login" },
  sharepoint: { refresh: "m365-token --profile sharepoint refresh", login: "m365-token --profile sharepoint login" },
  github: { refresh: "github-token refresh", login: "github-token login" },
  slack: { refresh: "slack-token refresh", login: "slack-token login" },
  "slack-write-list": { refresh: "slack-token write-init", login: "slack-token login" },
}

/** The host command that renews a token, and the one to sign in again when its session is gone. */
export function hostCommands(name: string): { refresh: string; login: string } {
  return own(HELPERS, name) ?? { refresh: "the helper that wrote it (refresh)", login: "the helper that wrote it (login)" }
}

/** What to do when no token is visible: relaunch the sandbox, or sign in on the host. */
export function noTokensHint(env: Record<string, string | undefined>): string {
  if (env.BWRAP_SANDBOX) return `Start ${env.BWRAP_SANDBOX} again with --n2c-token all (or the names you need).`
  return "On the host run: n2c-token login (and m365-token, github-token, slack-token for those)."
}

/** table[key] for an own property only: a name such as "constructor" must not find Object.prototype. */
function own<T>(table: Record<string, T>, key: string): T | undefined {
  return Object.hasOwn(table, key) ? table[key] : undefined
}

// Scopes that every Entra token carries and that open nothing by themselves.
const PLAIN_SCOPES = new Set(["openid", "profile", "email", "User.Read", "access_as_user", "User.Access"])

export function credsRoot(env: Record<string, string | undefined>, uid?: number): string | undefined {
  if (env.N2SN_CREDS_DIR) return env.N2SN_CREDS_DIR
  const runtime = env.XDG_RUNTIME_DIR || (uid !== undefined ? `/run/user/${uid}` : undefined)
  return runtime ? join(runtime, "nsls2", "creds") : undefined
}

/** Text from a file made safe to show: no control characters, at most `max` characters. */
export function clean(text: string, max = MAX_TEXT): string {
  const flat = text.replace(/[\u0000-\u001f\u007f-\u009f\u2028\u2029]/g, " ").trim()
  return flat.length > max ? `${flat.slice(0, max - 1)}…` : flat
}

export interface Claims {
  aud?: string
  scp?: string
  roles?: string[]
  upn?: string
  exp?: number
  iat?: number
}

function epoch(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) && value > 0 && value < MAX_EPOCH_S ? value : undefined
}

/** Decode the payload of a JWT. Returns undefined for anything that is not one. The signature is not checked. */
export function decodePayload(raw: string): Claims | undefined {
  const parts = raw.trim().split(".")
  if (parts.length !== 3 || !parts[1]) return undefined
  try {
    const json = Buffer.from(parts[1], "base64url").toString("utf8")
    const c = JSON.parse(json) as Record<string, unknown>
    if (typeof c !== "object" || c === null || Array.isArray(c)) return undefined
    const out: Claims = {}
    if (typeof c.aud === "string") out.aud = clean(c.aud)
    if (typeof c.scp === "string") out.scp = c.scp
    if (Array.isArray(c.roles))
      out.roles = c.roles
        .filter((r): r is string => typeof r === "string")
        .slice(0, MAX_ITEMS)
        .map((r) => clean(r, 64))
    if (typeof c.upn === "string") out.upn = clean(c.upn)
    else if (typeof c.preferred_username === "string") out.upn = clean(c.preferred_username)
    const exp = epoch(c.exp)
    if (exp !== undefined) out.exp = exp
    const iat = epoch(c.iat)
    if (iat !== undefined) out.iat = iat
    return out
  } catch {
    return undefined
  }
}

function mapSkills(name: string, entries: string[]): { skills: SkillUse[]; unmapped: string[] } {
  const table = own(ROLE_SKILLS, name) ?? {}
  const skills: SkillUse[] = []
  const unmapped: string[] = []
  for (const entry of entries) {
    const hit = own(table, entry)
    if (hit) for (const skill of hit) skills.push({ skill, via: entry })
    else if (!PLAIN_SCOPES.has(entry)) unmapped.push(entry)
  }
  return { skills, unmapped }
}

function timeLeft(expiresAt: number, nowMs: number): { state: State; minutesLeft: number } {
  const ms = expiresAt - nowMs
  const state: State = ms <= 0 ? "expired" : ms < SOON_MINUTES * 60000 ? "soon" : "ok"
  return { state, minutesLeft: Math.floor(ms / 60000) }
}

// Names of the lists in a slack-write-list file. Version 2 keeps them under `lists`; the older file is
// one list with its `list_id` at the top, which slack-token reads as `general` whatever the version. Any
// other shape gives undefined (an error).
function listNames(data: unknown): string[] | undefined {
  if (typeof data !== "object" || data === null || Array.isArray(data)) return undefined
  const d = data as Record<string, unknown>
  if (d.version === 2 && typeof d.lists === "object" && d.lists !== null && !Array.isArray(d.lists))
    return Object.keys(d.lists)
      .slice(0, MAX_ITEMS)
      .map((n) => clean(n, 64))
      .sort()
  if (typeof d.list_id === "string") return ["general"]
  return undefined
}

/** Describe one token file's content. `mtimeMs` is the file's modification time. */
export function describeToken(name: string, raw: string, mtimeMs: number, nowMs: number): TokenInfo {
  const base: TokenInfo = { name, state: "present", roles: [], scopes: [], lists: [], skills: [], unmapped: [] }
  const text = raw.trim()
  if (!text) return { ...base, state: "empty" }
  // A file time in the future (clock skew) counts as now.
  const written = Math.min(mtimeMs, nowMs)
  const ageMinutes = Math.floor((nowMs - written) / 60000)

  const claims = decodePayload(text)
  if (claims) {
    const roles = claims.roles ?? []
    const scopes = claims.scp
      ? claims.scp
          .split(/\s+/)
          .filter(Boolean)
          .slice(0, MAX_ITEMS)
          .map((s) => clean(s, 64))
      : []
    const { skills, unmapped } = mapSkills(name, [...roles, ...scopes])
    const info: TokenInfo = { ...base, upn: claims.upn, audience: claims.aud, roles, scopes, skills, unmapped, ageMinutes }
    if (claims.exp === undefined) return info
    const lifetimeMinutes =
      claims.iat !== undefined && claims.exp > claims.iat ? Math.round((claims.exp - claims.iat) / 60) : undefined
    return { ...info, ...timeLeft(claims.exp * 1000, nowMs), expiresAt: claims.exp * 1000, lifetimeMinutes }
  }

  const skill = own(OPAQUE_SKILLS, name)
  const info: TokenInfo = { ...base, ageMinutes, skills: skill ? [{ skill, via: "token present" }] : [] }
  const lifetime = own(OPAQUE_LIFETIME_MIN, name)
  if (lifetime !== undefined) {
    const expiresAt = written + lifetime * 60000
    return { ...info, ...timeLeft(expiresAt, nowMs), expiresAt, lifetimeMinutes: lifetime, estimated: true }
  }
  if (name === "slack-write-list") {
    let data: unknown
    try {
      data = JSON.parse(text)
    } catch {
      return { ...info, state: "bad", skills: [], problem: "the list file is not valid JSON" }
    }
    const lists = listNames(data)
    if (lists) return { ...info, lists }
    return { ...info, state: "bad", skills: [], problem: "the list file has an unknown format" }
  }
  return info
}

type ReadResult = { text: string; mtimeMs: number } | { missing: true } | { problem: string }

// Open without following a symlink and without blocking on a FIFO, check the open file (not the
// path), and never read more than the limit.
async function readSmall(path: string): Promise<ReadResult> {
  let fh
  try {
    fh = await open(path, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK)
  } catch (err) {
    const code = (err as NodeJS.ErrnoException).code
    if (code === "ENOENT" || code === "ENOTDIR") return { missing: true }
    if (code === "ELOOP") return { problem: "the token file is a symlink" }
    if (code === "EACCES" || code === "EPERM") return { problem: "the token file cannot be read (permission denied)" }
    return { problem: `the token file cannot be opened (${code ?? "error"})` }
  }
  try {
    const st = await fh.stat()
    if (!st.isFile()) return { problem: "the token path is not a regular file" }
    if (st.size > MAX_TOKEN_BYTES) return { problem: "the token file is too large" }
    const buf = Buffer.alloc(MAX_TOKEN_BYTES + 1)
    let used = 0
    while (used < buf.length) {
      const { bytesRead } = await fh.read(buf, used, buf.length - used, used)
      if (bytesRead === 0) break
      used += bytesRead
    }
    if (used > MAX_TOKEN_BYTES) return { problem: "the token file is too large" }
    return { text: buf.subarray(0, used).toString("utf8"), mtimeMs: st.mtimeMs }
  } catch (err) {
    return { problem: `the token file cannot be read (${(err as NodeJS.ErrnoException).code ?? "error"})` }
  } finally {
    await fh.close().catch(() => {})
  }
}

/** Read every <root>/<name>/token. A missing root gives an empty list. Sorted: readable tokens first, then by name. */
export async function readTokens(root: string | undefined, nowMs = Date.now()): Promise<TokenInfo[]> {
  if (!root) return []
  let names: string[]
  try {
    names = (await readdir(root, { withFileTypes: true })).filter((d) => d.isDirectory()).map((d) => d.name)
  } catch {
    return []
  }
  const out: TokenInfo[] = []
  for (const name of names) {
    if (!/^[A-Za-z0-9._-]{1,64}$/.test(name)) continue
    const file = await readSmall(join(root, name, "token"))
    if ("missing" in file) continue
    if ("problem" in file) {
      out.push({ name, state: "bad", problem: file.problem, roles: [], scopes: [], lists: [], skills: [], unmapped: [] })
      continue
    }
    out.push(describeToken(name, file.text, file.mtimeMs, nowMs))
  }
  return out.sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name))
}

function rank(t: TokenInfo): number {
  if (t.minutesLeft === undefined) return 2
  return t.estimated ? 1 : 0
}

/** Share of the token's lifetime that is left, 0 to 1, or undefined when the lifetime is not known. */
export function fractionLeft(t: TokenInfo): number | undefined {
  if (t.minutesLeft === undefined || !t.lifetimeMinutes) return undefined
  return Math.min(1, Math.max(0, t.minutesLeft / t.lifetimeMinutes))
}

/** Time left for the sidebar: "1h 05m", "<1m", "~5h 32m" when estimated, "expired". */
export function leftLabel(t: TokenInfo): string {
  if (t.state === "expired") return "expired"
  if (t.minutesLeft === undefined) {
    if (t.state === "empty") return "empty"
    if (t.state === "bad") return "error"
    return t.ageMinutes !== undefined ? formatAge(t.ageMinutes) : ""
  }
  const text = formatLeft(t.minutesLeft)
  return t.estimated ? `~${text}` : text
}

/** The worst state over all tokens, and a short text for the panel header. */
export function overall(tokens: TokenInfo[]): { state: State; text: string } {
  const count = (...states: State[]) => tokens.filter((t) => states.includes(t.state)).length
  if (!tokens.length) return { state: "present", text: "none" }
  const expired = count("expired")
  if (expired) return { state: "expired", text: `${expired} expired` }
  const errors = count("empty", "bad")
  if (errors) return { state: "bad", text: `${errors} error${errors === 1 ? "" : "s"}` }
  const soon = count("soon")
  if (soon) return { state: "soon", text: `${soon} expiring` }
  const valid = count("ok")
  if (valid) return { state: "ok", text: `${valid} valid` }
  return { state: "present", text: `${tokens.length} present` }
}

/** "58m", "3h 12m", "2d" for minutes left; "<1m" under a minute. */
export function formatLeft(minutes: number): string {
  if (minutes < 1) return "<1m"
  if (minutes < 60) return `${minutes}m`
  if (minutes < 60 * 24) return `${Math.floor(minutes / 60)}h ${String(minutes % 60).padStart(2, "0")}m`
  return `${Math.floor(minutes / 1440)}d`
}

/** "5m ago", "3h ago", "2d ago". */
export function formatAge(minutes: number): string {
  if (minutes < 1) return "just now"
  if (minutes < 60) return `${minutes}m ago`
  if (minutes < 60 * 24) return `${Math.floor(minutes / 60)}h ago`
  return `${Math.floor(minutes / 1440)}d ago`
}

const EASTERN = "America/New_York"

/** A time in US Eastern with the zone written out, e.g. "14:32 EST"; with the date ("Nov 20 02:30 EST")
 * when it is not on the same Eastern day as `nowMs`. */
export function eastern(ms: number, nowMs?: number): string {
  if (!Number.isFinite(ms) || Math.abs(ms) > 8.64e15) return "unknown time"
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: EASTERN,
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
    timeZoneName: "short",
  }).formatToParts(new Date(ms))
  const get = (type: string) => parts.find((p) => p.type === type)?.value ?? ""
  const hour = get("hour") === "24" ? "00" : get("hour")
  const time = `${hour}:${get("minute")} ${get("timeZoneName")}`
  if (nowMs === undefined) return time
  const day = (v: number) => new Intl.DateTimeFormat("en-US", { timeZone: EASTERN, dateStyle: "medium" }).format(new Date(v))
  if (day(ms) === day(nowMs)) return time
  const date = new Intl.DateTimeFormat("en-US", { timeZone: EASTERN, month: "short", day: "numeric" }).format(new Date(ms))
  return `${date} ${time}`
}

/** Short name of a role for the sidebar: "Logs.Read" -> "Logs". */
export function shortRole(role: string): string {
  return role.replace(/\.(Read|Access)$/, "")
}

function plural(n: number, word: string): string {
  return `${n} ${word}${n === 1 ? "" : "s"}`
}

function usefulScopes(t: TokenInfo): string[] {
  return t.scopes.filter((s) => !PLAIN_SCOPES.has(s))
}

/** The roles and then the useful scopes of a token, short names ("Logs.Read" -> "Logs", "Files.Read.All" -> "Files"). */
export function accessItems(t: TokenInfo): string[] {
  if (t.lists.length) return [plural(t.lists.length, "list")]
  return [...t.roles.map(shortRole), ...usefulScopes(t).map((s) => s.replace(/\.Read(\.All)?$/, ""))]
}

function fallbackText(t: TokenInfo): string {
  if (t.state === "bad") return t.problem ?? "cannot be read"
  if (t.estimated && t.lifetimeMinutes) return `${t.lifetimeMinutes / 60}h token, refreshed ${formatAge(t.ageMinutes ?? 0)}`
  if (t.state === "present" && t.minutesLeft === undefined) return "present, expiry unknown"
  return ""
}

/** One short line for the count view: "3 roles", "2 roles, 1 scope", "6 lists", or the text for an opaque token. */
export function countLine(t: TokenInfo): string {
  if (t.lists.length) return plural(t.lists.length, "list")
  const parts: string[] = []
  if (t.roles.length) parts.push(plural(t.roles.length, "role"))
  const scopes = usefulScopes(t).length
  if (scopes) parts.push(plural(scopes, "scope"))
  return parts.length ? parts.join(", ") : fallbackText(t)
}

/** Every role or scope, packed into lines of at most `width` characters (an item longer than that gets its own line). */
export function summaryLines(t: TokenInfo, width = 28): string[] {
  const items = accessItems(t)
  if (!items.length) {
    const text = fallbackText(t)
    return text ? [text] : []
  }
  const lines: string[] = []
  let line = ""
  items.forEach((item, i) => {
    const piece = i < items.length - 1 ? `${item},` : item
    if (line && line.length + 1 + piece.length > width) {
      lines.push(line)
      line = piece
    } else line = line ? `${line} ${piece}` : piece
  })
  if (line) lines.push(line)
  return lines
}

/** One line for a token (the /n2c list): the roles or scopes, cut to `max` characters with "+N" for the rest. */
export function summary(t: TokenInfo, max = 34): string {
  const items = accessItems(t)
  if (!items.length) return fallbackText(t)
  let text = ""
  let used = 0
  for (const item of items) {
    const next = text ? `${text}, ${item}` : item
    if (next.length > max && used > 0) break
    text = next
    used++
  }
  return used < items.length ? `${text} +${items.length - used}` : text
}

/** Full text for the detail dialog. */
export function detail(t: TokenInfo, nowMs = Date.now()): string {
  const lines: string[] = []
  const cmd = hostCommands(t.name)
  switch (t.state) {
    case "expired":
      lines.push(`State: ${t.estimated ? "probably " : ""}expired. Run on the host: ${cmd.refresh} (or ${cmd.login} if the session is gone).`)
      break
    case "soon":
    case "ok": {
      const about = t.estimated ? "about " : ""
      lines.push(`State: valid, ${about}${formatLeft(t.minutesLeft ?? 0)} left (until ${about}${eastern(t.expiresAt ?? 0, nowMs)}).`)
      lines.push(`Renew on the host: ${cmd.refresh} (or ${cmd.login} if the session is gone).`)
      break
    }
    case "empty":
      lines.push(`State: the file is empty. Run on the host: ${cmd.refresh} (or ${cmd.login} if the session is gone).`)
      break
    case "bad":
      lines.push(`State: ${t.problem ?? "the file could not be read"}.`)
      break
    default:
      lines.push(
        `State: present${t.ageMinutes !== undefined ? `, file changed ${formatAge(t.ageMinutes)}` : ""}.` +
          (t.name === "slack-write-list" ? " This file holds list ids and does not expire." : " Expiry is not readable from the sandbox."),
      )
  }
  if (t.estimated && t.lifetimeMinutes)
    lines.push(
      `The token cannot be read, so its expiry is estimated: written ${formatAge(t.ageMinutes ?? 0)}, and ${t.name} tokens last ${t.lifetimeMinutes / 60} hours. The host timer renews it before then.`,
    )
  if (t.upn) lines.push(`User: ${t.upn}`)
  if (t.audience) lines.push(`Audience: ${t.audience}`)
  if (t.roles.length) lines.push(`Roles: ${t.roles.join(", ")}`)
  const scopes = t.scopes.filter((s) => !PLAIN_SCOPES.has(s))
  if (scopes.length) lines.push(`Scopes: ${scopes.join(", ")}`)
  if (t.lists.length) lines.push(`Lists: ${t.lists.join(", ")}`)
  if (t.skills.length) {
    lines.push("Skills it opens:")
    for (const s of t.skills) lines.push(`  ${s.skill}${s.via === "token present" ? "" : `  (${s.via})`}`)
  }
  if (t.unmapped.length) lines.push(`No skill known for: ${t.unmapped.join(", ")}`)
  return lines.join("\n")
}
