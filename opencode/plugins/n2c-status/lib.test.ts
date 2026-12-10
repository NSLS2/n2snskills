// Run: node --test lib.test.ts   (Node 22.18 or newer strips the types itself)
// Every token here is made up; no real token is used.
import assert from "node:assert/strict"
import { chmod, mkdtemp, mkdir, rm, symlink, writeFile } from "node:fs/promises"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { test } from "node:test"
import * as L from "./lib.ts"

const NOW = Date.parse("2026-11-19T15:00:00Z")

function jwt(payload: Record<string, unknown>): string {
  const enc = (o: unknown) => Buffer.from(JSON.stringify(o)).toString("base64url")
  return `${enc({ alg: "none" })}.${enc(payload)}.sig`
}

test("credsRoot prefers N2SN_CREDS_DIR, then XDG_RUNTIME_DIR, then the uid", () => {
  assert.equal(L.credsRoot({ N2SN_CREDS_DIR: "/x" }), "/x")
  assert.equal(L.credsRoot({ XDG_RUNTIME_DIR: "/run/user/5" }), "/run/user/5/nsls2/creds")
  assert.equal(L.credsRoot({}, 7), "/run/user/7/nsls2/creds")
  assert.equal(L.credsRoot({}), undefined)
})

test("decodePayload keeps only the known claims and refuses non-JWTs", () => {
  const c = L.decodePayload(jwt({ aud: "a", scp: "x y", roles: ["R.Read", 5], upn: "u@bnl.gov", exp: 10, iat: 5, secret: "no" }))
  assert.deepEqual(c, { aud: "a", scp: "x y", roles: ["R.Read"], upn: "u@bnl.gov", exp: 10, iat: 5 })
  assert.equal(L.decodePayload("ghu_abcdef"), undefined)
  assert.equal(L.decodePayload("a.b.c"), undefined)
  assert.equal(L.decodePayload(""), undefined)
})

test("an Entra token gives state, time left, roles and skills", () => {
  const exp = NOW / 1000 + 58 * 60 + 30
  const t = L.describeToken("observability", jwt({ upn: "u@bnl.gov", roles: ["Logs.Read", "Metrics.Read", "IocLogs.Read"], scp: "access_as_user", exp }), NOW, NOW)
  assert.equal(t.state, "ok")
  assert.equal(t.minutesLeft, 58)
  assert.deepEqual(t.skills.map((s) => s.skill), ["loki-logs", "neteng-flow", "mimir-metrics"])
  assert.deepEqual(t.unmapped, ["IocLogs.Read"])
  const audit = L.describeToken("observability", jwt({ roles: ["AgentAudit.Read"], exp }), NOW, NOW)
  assert.deepEqual(audit.unmapped, [])
  assert.deepEqual(audit.skills.map((s) => s.skill), ["loki-logs (--target agents)", "mimir-metrics (--target agents)"])
})

test("states: soon under 15 minutes, expired at zero", () => {
  const mk = (min: number) => L.describeToken("docs", jwt({ roles: ["chat.read"], exp: NOW / 1000 + min * 60 }), NOW, NOW)
  assert.equal(mk(14).state, "soon")
  assert.equal(mk(15).state, "ok")
  assert.equal(mk(0).state, "expired")
  assert.equal(mk(-5).state, "expired")
  assert.equal(L.leftLabel(mk(-5)), "expired")
})

test("Graph scopes map to skills and plain scopes are not 'unmapped'", () => {
  const t = L.describeToken("m365", jwt({ scp: "Calendars.Read Mail.Read User.Read profile openid email", exp: NOW / 1000 + 3600 }), NOW, NOW)
  assert.deepEqual(t.skills.map((s) => s.skill), ["m365-read", "m365-read"])
  assert.deepEqual(t.unmapped, [])
  assert.equal(L.summary(t), "Calendars, Mail")
})

test("GitHub and Slack expiry is estimated from the file age, and the token is never decoded", () => {
  const t = L.describeToken("github", "ghu_" + "x".repeat(36), NOW - 3 * 3600 * 1000, NOW)
  assert.equal(t.state, "ok")
  assert.equal(t.estimated, true)
  assert.equal(t.ageMinutes, 180)
  assert.equal(t.minutesLeft, 300)
  assert.equal(L.leftLabel(t), "~5h 00m")
  assert.equal(L.fractionLeft(t), 300 / 480)
  assert.deepEqual(t.skills, [{ skill: "github-pat", via: "token present" }])
  assert.equal(L.summary(t), "8h token, refreshed 3h ago")
  assert.match(L.detail(t), /estimated/)
  assert.ok(!L.detail(t).includes("ghu_"))

  const s = L.describeToken("slack", "xoxe.xoxp-1", NOW - 13 * 3600 * 1000, NOW)
  assert.equal(s.state, "expired")
  assert.equal(L.leftLabel(s), "expired")
  assert.match(L.detail(s), /probably expired.*slack-token refresh/)
})

test("an opaque token without a known lifetime is only present", () => {
  const t = L.describeToken("other", "opaque", NOW - 60 * 60000, NOW)
  assert.equal(t.state, "present")
  assert.equal(L.summary(t), "present, expiry unknown")
  assert.equal(L.leftLabel(t), "1h ago")
  assert.equal(L.fractionLeft(t), undefined)
})

test("lifetime of an Entra token comes from iat and exp", () => {
  const t = L.describeToken("docs", jwt({ roles: ["chat.read"], iat: NOW / 1000 - 1800, exp: NOW / 1000 + 1800 }), NOW, NOW)
  assert.equal(t.lifetimeMinutes, 60)
  assert.equal(L.fractionLeft(t), 0.5)
  assert.equal(L.leftLabel(t), "30m")
})

test("overall status for the header", () => {
  const ok = L.describeToken("docs", jwt({ exp: NOW / 1000 + 3600 }), NOW, NOW)
  const soon = L.describeToken("epics", jwt({ exp: NOW / 1000 + 300 }), NOW, NOW)
  const gone = L.describeToken("m365", jwt({ exp: NOW / 1000 - 60 }), NOW, NOW)
  assert.deepEqual(L.overall([ok]), { state: "ok", text: "1 valid" })
  assert.deepEqual(L.overall([ok, soon]), { state: "soon", text: "1 expiring" })
  assert.deepEqual(L.overall([ok, soon, gone]), { state: "expired", text: "1 expired" })
  assert.deepEqual(L.overall([]), { state: "present", text: "none" })
})

test("the slack-write-list file gives list names only, not ids", () => {
  const raw = JSON.stringify({ lists: { projects: { list_id: "F0123" }, general: { list_id: "F0456" } }, team_id: "T1", user_id: "U1", version: 2 })
  const t = L.describeToken("slack-write-list", raw, NOW, NOW)
  assert.deepEqual(t.lists, ["general", "projects"])
  const text = L.detail(t) + L.summary(t)
  for (const secret of ["F0123", "T1", "U1"]) assert.ok(!text.includes(secret))
  assert.equal(L.describeToken("slack-write-list", "{not json", NOW, NOW).state, "bad")
})

test("an empty file is 'empty'", () => {
  assert.equal(L.describeToken("docs", "  \n", NOW, NOW).state, "empty")
})

test("summary cuts a long role list and counts the rest", () => {
  const roles = ["Metrics.Read", "Logs.Read", "Traces.Read", "Ansible.Read", "PutLog.Read", "Alerts.Read"]
  const t = L.describeToken("observability", jwt({ roles, exp: NOW / 1000 + 3600 }), NOW, NOW)
  assert.equal(L.summary(t, 30), "Metrics, Logs, Traces, Ansible +2")
  assert.equal(L.summary(t, 200), "Metrics, Logs, Traces, Ansible, PutLog, Alerts")
})

test("formatters", () => {
  assert.equal(L.formatLeft(58), "58m")
  assert.equal(L.formatLeft(192), "3h 12m")
  assert.equal(L.formatLeft(3000), "2d")
  assert.equal(L.formatAge(0), "just now")
  assert.equal(L.formatAge(90), "1h ago")
  assert.equal(L.eastern(Date.parse("2026-11-19T15:22:00Z")), "10:22 EST")
  assert.equal(L.eastern(Date.parse("2026-07-01T15:22:00Z")), "11:22 EDT")
})

test("readTokens reads the files, skips bad entries and sorts readable tokens first", async () => {
  const root = await mkdtemp(join(tmpdir(), "n2c-status-"))
  try {
    await mkdir(join(root, "docs"))
    await writeFile(join(root, "docs", "token"), jwt({ roles: ["chat.read"], exp: NOW / 1000 + 3600 }))
    await mkdir(join(root, "github"))
    await writeFile(join(root, "github", "token"), "ghu_abc")
    await mkdir(join(root, "nofile"))
    await mkdir(join(root, "big"))
    await writeFile(join(root, "big", "token"), "x".repeat(L.MAX_TOKEN_BYTES + 1))
    await writeFile(join(root, "stray-file"), "x")
    const tokens = await L.readTokens(root, NOW)
    assert.deepEqual(tokens.map((t) => t.name), ["docs", "github", "big"])
    const big = tokens.find((t) => t.name === "big")
    assert.equal(big?.state, "bad")
    assert.equal(big?.problem, "the token file is too large")
    assert.deepEqual(await L.readTokens(join(root, "missing"), NOW), [])
    assert.deepEqual(await L.readTokens(undefined, NOW), [])
  } finally {
    await rm(root, { recursive: true })
  }
})

test("no raw token text ever appears in the output", () => {
  const raw = jwt({ roles: ["Logs.Read"], exp: NOW / 1000 + 3600 })
  const t = L.describeToken("observability", raw, NOW, NOW)
  const all = JSON.stringify(t) + L.detail(t) + L.summary(t)
  assert.ok(!all.includes(raw))
  assert.ok(!all.includes(raw.split(".")[2] ?? "no"))
})

test("summaryLines lists every role, wrapped to the width", () => {
  const roles = ["Metrics.Read", "Logs.Read", "Traces.Read", "Ansible.Read", "PutLog.Read", "Alerts.Read", "IocLogs.Read"]
  const t = L.describeToken("observability", jwt({ roles, exp: NOW / 1000 + 3600 }), NOW, NOW)
  const lines = L.summaryLines(t, 24)
  assert.deepEqual(lines, ["Metrics, Logs, Traces,", "Ansible, PutLog, Alerts,", "IocLogs"])
  for (const line of lines) assert.ok(line.length <= 24)
  assert.equal(lines.join(" ").replace(/,/g, "").split(" ").length, roles.length)
  const gh = L.describeToken("github", "ghu_x", NOW - 60 * 60000, NOW)
  assert.deepEqual(L.summaryLines(gh), ["8h token, refreshed 1h ago"])
  assert.deepEqual(L.summaryLines(L.describeToken("docs", "", NOW, NOW)), [])
})

test("countLine gives the number of roles, scopes or lists, or the opaque token text", () => {
  const roles = L.describeToken("observability", jwt({ roles: ["Logs.Read", "Metrics.Read", "Traces.Read"], exp: NOW / 1000 + 3600 }), NOW, NOW)
  assert.equal(L.countLine(roles), "3 roles")
  const one = L.describeToken("docs", jwt({ roles: ["chat.read"], exp: NOW / 1000 + 3600 }), NOW, NOW)
  assert.equal(L.countLine(one), "1 role")
  const scopes = L.describeToken("m365", jwt({ scp: "Calendars.Read Mail.Read User.Read openid", exp: NOW / 1000 + 3600 }), NOW, NOW)
  assert.equal(L.countLine(scopes), "2 scopes")
  const lists = L.describeToken("slack-write-list", JSON.stringify({ version: 2, lists: { a: { list_id: "F1" } } }), NOW, NOW)
  assert.equal(L.countLine(lists), "1 list")
  assert.equal(L.countLine(L.describeToken("github", "ghu_x", NOW - 60 * 60000, NOW)), "8h token, refreshed 1h ago")
  assert.equal(L.countLine(L.describeToken("docs", "", NOW, NOW)), "")
})

test("each token names the helper that renews it", () => {
  const cases: Record<string, string> = {
    observability: "n2c-token refresh observability",
    epics: "n2c-token refresh epics",
    "epics-services": "n2c-token refresh epics-services",
    docs: "n2c-token refresh docs",
    croplog: "n2c-token refresh croplog",
    aifapim: "n2c-token refresh aifapim",
    m365: "m365-token refresh",
    sharepoint: "m365-token --profile sharepoint refresh",
    github: "github-token refresh",
    slack: "slack-token refresh",
    "slack-write-list": "slack-token write-init",
  }
  for (const [name, refresh] of Object.entries(cases)) assert.equal(L.hostCommands(name).refresh, refresh, name)
  assert.equal(L.hostCommands("sharepoint").login, "m365-token --profile sharepoint login")
  const gone = L.describeToken("sharepoint", jwt({ scp: "Files.Read.All", exp: NOW / 1000 - 60 }), NOW, NOW)
  assert.match(L.detail(gone, NOW), /m365-token --profile sharepoint refresh \(or m365-token --profile sharepoint login/)
  assert.match(L.detail(L.describeToken("m365", "", NOW, NOW), NOW), /empty\. Run on the host: m365-token refresh \(or m365-token login/)
  for (const minutes of [5, 120]) {
    const valid = L.describeToken("docs", jwt({ scp: "chat.read", exp: NOW / 1000 + minutes * 60 }), NOW, NOW)
    assert.match(L.detail(valid, NOW), /Renew on the host: n2c-token refresh docs \(or n2c-token login/, `${minutes} min left`)
  }
})

test("the no-tokens hint depends on the sandbox", () => {
  assert.match(L.noTokensHint({ BWRAP_SANDBOX: "bwopencode2" }), /Start bwopencode2 again with --n2c-token/)
  assert.match(L.noTokensHint({}), /On the host run: n2c-token login/)
})

test("one list is singular everywhere", () => {
  const t = L.describeToken("slack-write-list", JSON.stringify({ version: 2, lists: { todo: { list_id: "F9" } } }), NOW, NOW)
  assert.equal(L.summary(t), "1 list")
  assert.deepEqual(L.summaryLines(t), ["1 list"])
  assert.equal(L.countLine(t), "1 list")
})

test("the old single-list file is the list 'general'", () => {
  const t = L.describeToken("slack-write-list", JSON.stringify({ list_id: "F1", columns: {}, user_id: "U1" }), NOW, NOW)
  assert.deepEqual(t.lists, ["general"])
  assert.ok(!L.detail(t, NOW).includes("F1"))
  assert.match(L.detail(t, NOW), /does not expire/)
})

test("overall counts only working tokens as valid and names errors", () => {
  const ok = L.describeToken("docs", jwt({ exp: NOW / 1000 + 3600 }), NOW, NOW)
  const present = L.describeToken("slack-write-list", JSON.stringify({ version: 2, lists: {} }), NOW, NOW)
  const empty = L.describeToken("epics", "", NOW, NOW)
  const bad = L.describeToken("slack-write-list", "{oops", NOW, NOW)
  assert.deepEqual(L.overall([ok, present]), { state: "ok", text: "1 valid" })
  assert.deepEqual(L.overall([present]), { state: "present", text: "1 present" })
  assert.deepEqual(L.overall([ok, empty]), { state: "bad", text: "1 error" })
  assert.deepEqual(L.overall([ok, empty, bad]), { state: "bad", text: "2 errors" })
})

test("a token is valid until its last second, and shows <1m", () => {
  const at = (s: number) => L.describeToken("docs", jwt({ exp: NOW / 1000 + s }), NOW, NOW)
  assert.equal(at(30).state, "soon")
  assert.equal(L.leftLabel(at(30)), "<1m")
  assert.equal(at(0).state, "expired")
  assert.equal(at(-1).state, "expired")
  assert.equal(L.leftLabel(at(90)), "1m")
})

test("a file time in the future counts as now", () => {
  const t = L.describeToken("github", "ghu_x", NOW + 30 * 60000, NOW)
  assert.equal(t.minutesLeft, 480)
  assert.equal(t.ageMinutes, 0)
  assert.equal(L.leftLabel(t), "~8h 00m")
})

test("planted claims are cleaned and an absurd exp is dropped", () => {
  const t = L.describeToken("docs", jwt({ upn: "a\u001b[31m\nb@bnl.gov", roles: ["x\ny"], exp: 1e15 }), NOW, NOW)
  assert.equal(t.upn, "a [31m b@bnl.gov")
  assert.deepEqual(t.roles, ["x y"])
  assert.equal(t.expiresAt, undefined)
  assert.equal(t.state, "present")
  assert.equal(L.clean("x".repeat(500)).length, 120)
  assert.equal(L.eastern(Number.NaN), "unknown time")
})

test("eastern adds the date when it is not today", () => {
  const now = Date.parse("2026-11-19T22:00:00Z")
  assert.equal(L.eastern(Date.parse("2026-11-19T23:30:00Z"), now), "18:30 EST")
  assert.equal(L.eastern(Date.parse("2026-11-20T06:00:00Z"), now), "Nov 20 01:00 EST")
  assert.equal(L.eastern(Date.parse("2026-11-20T05:00:00Z")), "00:00 EST")
})

test("detail covers every state", () => {
  assert.match(L.detail(L.describeToken("docs", "", NOW, NOW), NOW), /file is empty/)
  assert.match(L.detail(L.describeToken("slack-write-list", "{oops", NOW, NOW), NOW), /not valid JSON/)
  assert.match(L.detail(L.describeToken("other", "opaque", NOW, NOW), NOW), /Expiry is not readable/)
  const ok = L.describeToken("docs", jwt({ roles: ["chat.read"], exp: NOW / 1000 + 3600 }), NOW, NOW)
  assert.match(L.detail(ok, NOW), /valid, 1h 00m left \(until 11:00 EST\)/)
})

test("preferred_username stands in for upn", () => {
  assert.equal(L.decodePayload(jwt({ preferred_username: "p@bnl.gov" }))?.upn, "p@bnl.gov")
})

test("credsRoot treats an empty XDG_RUNTIME_DIR as unset", () => {
  assert.equal(L.credsRoot({ XDG_RUNTIME_DIR: "" }, 9), "/run/user/9/nsls2/creds")
})

test("readTokens reports symlinks, unreadable files and special files, and skips missing ones", async () => {
  const root = await mkdtemp(join(tmpdir(), "n2c-status-"))
  try {
    await mkdir(join(root, "real"))
    await writeFile(join(root, "real", "token"), jwt({ roles: ["chat.read"], exp: NOW / 1000 + 3600 }))
    await mkdir(join(root, "link"))
    await symlink(join(root, "real", "token"), join(root, "link", "token"))
    await mkdir(join(root, "noperm"))
    await writeFile(join(root, "noperm", "token"), "x")
    await chmod(join(root, "noperm", "token"), 0o000)
    await mkdir(join(root, "dir"))
    await mkdir(join(root, "dir", "token"))
    await mkdir(join(root, "missing"))
    await symlink(join(root, "real"), join(root, "linkdir"))
    const tokens = await L.readTokens(root, NOW)
    const by = Object.fromEntries(tokens.map((t) => [t.name, t]))
    assert.deepEqual(Object.keys(by).sort(), ["dir", "link", "noperm", "real"])
    assert.equal(by.link?.problem, "the token file is a symlink")
    assert.equal(by.dir?.state, "bad")
    assert.equal(by.real?.state, "ok")
    // root can read a mode 000 file; only check the message when the read was refused
    if (by.noperm?.state === "bad") assert.match(by.noperm.problem ?? "", /permission denied/)
  } finally {
    await chmod(join(root, "noperm", "token"), 0o600).catch(() => {})
    await rm(root, { recursive: true })
  }
})

test("no part of a realistic token appears in the output", () => {
  const sig = "S".repeat(342)
  const raw = `${jwt({ roles: ["Logs.Read"], upn: "u@bnl.gov", exp: NOW / 1000 + 3600 }).replace(/\.sig$/, "")}.${sig}`
  const [header, payload] = raw.split(".")
  const t = L.describeToken("observability", raw, NOW, NOW)
  const all = JSON.stringify(t) + L.detail(t, NOW) + L.summary(t) + L.summaryLines(t).join("") + L.countLine(t)
  for (const part of [raw, header ?? "x", payload ?? "x", sig]) assert.ok(!all.includes(part))
})

test("names that are Object.prototype keys are plain unknown names", () => {
  const t = L.describeToken("observability", jwt({ roles: ["constructor", "toString", "Logs.Read"], exp: NOW / 1000 + 3600 }), NOW, NOW)
  assert.deepEqual(t.unmapped, ["constructor", "toString"])
  assert.deepEqual(t.skills.map((s) => s.skill), ["loki-logs", "neteng-flow"])
  const odd = L.describeToken("constructor", "opaque", NOW - 60000, NOW)
  assert.equal(odd.state, "present")
  assert.equal(odd.estimated, undefined)
  assert.deepEqual(odd.skills, [])
  assert.equal(L.hostCommands("constructor").refresh, "the helper that wrote it (refresh)")
  assert.equal(L.hostCommands("__proto__").login, "the helper that wrote it (login)")
})

test("a list file of an unknown shape is an error, an empty version 2 file is not", () => {
  for (const raw of ["{}", '{"version":2,"lists":[]}', '{"version":2}', "[]", '{"lists":{"a":{}}}']) {
    const t = L.describeToken("slack-write-list", raw, NOW, NOW)
    assert.equal(t.state, "bad", raw)
    assert.equal(t.problem, "the list file has an unknown format", raw)
    assert.deepEqual(t.skills, [], raw)
  }
  const empty = L.describeToken("slack-write-list", '{"version":2,"lists":{}}', NOW, NOW)
  assert.equal(empty.state, "present")
  assert.deepEqual(empty.lists, [])
})

test("a token with roles and scopes shows both", () => {
  const t = L.describeToken("observability", jwt({ roles: ["Logs.Read", "Metrics.Read"], scp: "Mail.Read openid access_as_user", exp: NOW / 1000 + 3600 }), NOW, NOW)
  assert.deepEqual(L.accessItems(t), ["Logs", "Metrics", "Mail"])
  assert.equal(L.summary(t, 200), "Logs, Metrics, Mail")
  assert.deepEqual(L.summaryLines(t, 200), ["Logs, Metrics, Mail"])
  assert.equal(L.countLine(t), "2 roles, 1 scope")
})
