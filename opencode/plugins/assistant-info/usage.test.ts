// Run: node --test usage.test.ts   (Node 22.18 or newer strips the types itself)
// The gateway, its answers and the token are made up; fetch is replaced, so nothing leaves the machine.
import assert from "node:assert/strict"
import { mkdtemp, rm, writeFile } from "node:fs/promises"
import { tmpdir } from "node:os"
import { join } from "node:path"
import { test } from "node:test"
import { describeUsage, gatewayUsage, level } from "./usage.ts"

const ANSWER = {
  caller: { id: "00000000-0000-0000-0000-000000000000", name: "Alice Example", type: "user" },
  tier: "default",
  day: { limit: 5_000_000, used: 1_250_000, resets: "2026-11-20T00:00:00Z" },
  month: { limit: 50_000_000, used: null, resets: "2026-12-01T00:00:00Z" },
  models: null,
  as_of: null,
  note: "Usage is a few minutes behind.",
}

test("describeUsage gives the tier, use of each period and the note", () => {
  assert.deepEqual(describeUsage(ANSWER), {
    tier: "default",
    day: "1.3M of 5M",
    month: "50M limit, use not known",
    note: "Usage is a few minutes behind.",
    dayPercent: 25,
  })
})

test("describeUsage copes with odd answers", () => {
  assert.equal(describeUsage(null).tier, "")
  assert.equal(describeUsage([]).note, "the gateway's answer is not readable")
  const odd = describeUsage({ tier: "x\u001b[31m", day: { limit: -1 }, month: { limit: 10, used: 50 } })
  assert.equal(odd.tier, "x [31m")
  assert.equal(odd.day, "unknown")
  assert.equal(odd.month, "50 of 10")
})

const periods = (day: unknown) => describeUsage({ tier: "t", day, month: { limit: 100 } })

test("describeUsage takes the text and the percentage from quota_used, not used", () => {
  const u = periods({ limit: 250_000_000, used: 1_830_000_000, quota_used: 9_400_000 })
  assert.equal(u.day, "9.4M of 250M")
  assert.equal(u.dayPercent, 3)
  assert.equal(level(u.dayPercent), "ok")
  assert.deepEqual(u.dayCache, { processed: "1.8B" })
})

test("describeUsage shows the cache reads and writes from tokens", () => {
  const tokens = { input: 14_695, cache_read: 125_722_171, cache_write: 9_499_706, output: 307_817 }
  const u = periods({ limit: 250_000_000, used: 135_544_389, quota_used: 322_512, tokens })
  assert.deepEqual(u.dayCache, { read: "125.7M", write: "9.5M" })
  assert.equal(periods({ limit: 100, used: 10, quota_used: 10, tokens: { cache_read: 0, cache_write: 0 } }).dayCache, undefined)
  assert.deepEqual(periods({ limit: 100, used: 10, quota_used: 10, tokens: { cache_read: "x", cache_write: 7 } }).dayCache, { read: "0", write: "7" })
  // with tokens present, no total is guessed from used
  assert.equal(periods({ limit: 100, used: 1000, quota_used: 10, tokens: { input: 10 } }).dayCache, undefined)
})

test("describeUsage with used far above the limit stays ok when quota_used is small", () => {
  const u = periods({ limit: 100, used: 10_000, quota_used: 3 })
  assert.equal(u.dayPercent, 3)
  assert.equal(level(u.dayPercent), "ok")
})

test("describeUsage shows no processed line unless used is more than twice quota_used", () => {
  assert.equal(periods({ limit: 100, used: 20, quota_used: 10 }).dayCache, undefined)
  assert.deepEqual(periods({ limit: 100, used: 21, quota_used: 10 }).dayCache, { processed: "21" })
  assert.equal(periods({ limit: 100, used: null, quota_used: 10 }).dayCache, undefined)
})

test("describeUsage falls back to used when the gateway sends no quota_used", () => {
  const u = periods({ limit: 250_000_000, used: 62_500_000 })
  assert.equal(u.day, "62.5M of 250M")
  assert.equal(u.dayPercent, 25)
  assert.equal(u.dayCache, undefined)
})

test("describeUsage never draws a percentage from used when quota_used is present but unusable", () => {
  for (const quota_used of [null, -5, "9", NaN]) {
    const u = periods({ limit: 100, used: 50, quota_used })
    assert.equal(u.day, "100 limit, use not known")
    assert.equal(u.dayPercent, undefined)
    assert.equal(u.dayCache, undefined)
  }
})

test("describeUsage shows the cost in USD", () => {
  const cost = { currency: "USD", day: 64.234, month: 3459.55, estimated: true, unpriced_models: 8 }
  const u = describeUsage({ tier: "t", cost })
  assert.deepEqual(u.cost, { day: "$64.23", month: "$3,459.55" })
  assert.deepEqual(describeUsage({ tier: "t", cost: { currency: "USD", day: 0, month: 1 } }).cost, { day: "$0.00", month: "$1.00" })
  assert.deepEqual(describeUsage({ tier: "t", cost: { currency: "USD", day: null, month: 5 } }).cost, { day: "not known", month: "$5.00" })
})

test("describeUsage shows no cost when there is none, it is not USD or no number is usable", () => {
  for (const cost of [undefined, null, "x", [], { currency: "EUR", day: 1, month: 1 }, { currency: "USD", day: -1, month: "9" }, { day: 1, month: 1 }])
    assert.equal(describeUsage({ tier: "t", cost }).cost, undefined)
})

test("describeUsage keeps a long gateway note", () => {
  const note = `Used counts every token. ${"x".repeat(300)} Claude cache reads and writes are not in quota_used.`
  assert.equal(describeUsage({ tier: "t", note }).note, note)
})

async function withGateway(
  answer: (url: string, init: RequestInit) => Response | Promise<Response>,
  run: (env: Record<string, string>, calls: { url: string; auth: string | null }[]) => Promise<void>,
) {
  const dir = await mkdtemp(join(tmpdir(), "usage-"))
  const file = join(dir, "token")
  await writeFile(file, "header.payload.signature\n")
  const calls: { url: string; auth: string | null }[] = []
  const real = globalThis.fetch
  globalThis.fetch = (async (url: string, init: RequestInit) => {
    calls.push({ url: String(url), auth: new Headers(init.headers).get("authorization") })
    return answer(String(url), init)
  }) as typeof fetch
  try {
    await run({ AIFAPIM_HOST: "gateway.example.org", AIFAPIM_TOKEN_FILE: file }, calls)
  } finally {
    globalThis.fetch = real
    await rm(dir, { recursive: true })
  }
}

test("gatewayUsage asks /usage/me on the session's gateway with its own token, and returns no token", async () => {
  await withGateway(
    () => Response.json(ANSWER),
    async (env, calls) => {
      const usage = await gatewayUsage(env, 1000)
      assert.deepEqual(calls, [{ url: "https://gateway.example.org/usage/me", auth: "Bearer header.payload.signature" }])
      assert.equal(usage?.tier, "default")
      assert.ok(!JSON.stringify(usage).includes("payload"))
    },
  )
})

test("gatewayUsage accepts host names with an underscore or a port, and a bracketed IPv6 address", async () => {
  await withGateway(
    () => Response.json(ANSWER),
    async (env, calls) => {
      for (const host of ["gw_1.example.org:8443", "[::1]:8443"]) await gatewayUsage({ ...env, AIFAPIM_HOST: host }, 1000)
      assert.deepEqual(
        calls.map((c) => c.url),
        ["https://gw_1.example.org:8443/usage/me", "https://[::1]:8443/usage/me"],
      )
    },
  )
})

test("gatewayUsage uses the fallback token file when AIFAPIM_TOKEN_FILE is not set", async () => {
  await withGateway(
    () => Response.json(ANSWER),
    async (env, calls) => {
      const { AIFAPIM_TOKEN_FILE: file, ...rest } = env
      assert.equal(await gatewayUsage(rest, 1000), undefined)
      assert.equal((await gatewayUsage(rest, 1000, file))?.tier, "default")
      assert.equal(calls.length, 1)
    },
  )
})

test("gatewayUsage refuses a host that is not a plain host name, and returns nothing without a token", async () => {
  await withGateway(
    () => Response.json(ANSWER),
    async (env, calls) => {
      for (const host of ["", "evil.example.org/path", "user@gateway.example.org", "https://gateway.example.org", "[::1", "::1", "a b"])
        assert.equal((await gatewayUsage({ ...env, AIFAPIM_HOST: host }, 1000))?.note, "no AI gateway is set for this session")
      assert.equal(await gatewayUsage({ AIFAPIM_HOST: "gateway.example.org" }, 1000), undefined)
      assert.equal(await gatewayUsage({ ...env, AIFAPIM_TOKEN_FILE: "/nonexistent/token" }, 1000), undefined)
      assert.equal(calls.length, 0)
    },
  )
})

test("gatewayUsage says why when the gateway refuses or fails", async () => {
  await withGateway(
    () => new Response("", { status: 429 }),
    async (env) => assert.equal((await gatewayUsage(env, 1000))?.note, "asked too often; try again in a minute"),
  )
  await withGateway(
    () => Response.json({ error: { code: "key_blocked", message: "blocked" } }, { status: 403 }),
    async (env) => assert.equal((await gatewayUsage(env, 1000))?.note, "your AI gateway access is blocked; ask the AI gateway team"),
  )
  await withGateway(
    () => new Response("<html>The request is blocked.</html>", { status: 403, headers: { "content-type": "text/html" } }),
    async (env) => assert.equal((await gatewayUsage(env, 1000))?.note, "not available (HTTP 403)"),
  )
  await withGateway(
    () => new Response("<html>ok</html>", { status: 200, headers: { "content-type": "text/html" } }),
    async (env) => assert.equal((await gatewayUsage(env, 1000))?.note, "not available"),
  )
  await withGateway(
    () => new Response("", { status: 401 }),
    async (env) => assert.equal((await gatewayUsage(env, 1000))?.note, "not available (HTTP 401)"),
  )
  await withGateway(
    () => {
      throw new TypeError("redirect")
    },
    async (env) => assert.equal((await gatewayUsage(env, 1000))?.note, "not available"),
  )
})

test("describeUsage rounds the percentage down, so it never shows more than was used", () => {
  assert.equal(periods({ limit: 1000, quota_used: 496 }).dayPercent, 49)
  assert.equal(periods({ limit: 1000, quota_used: 995 }).dayPercent, 99)
  assert.equal(periods({ limit: 1000, quota_used: 1000 }).dayPercent, 100)
})

test("level is green below 50, amber up to 75 and red above, and nothing without a percentage", () => {
  assert.deepEqual([0, 49, 50, 75, 76, 100].map(level), ["ok", "ok", "soon", "soon", "bad", "bad"])
  assert.equal(level(undefined), undefined)
})
