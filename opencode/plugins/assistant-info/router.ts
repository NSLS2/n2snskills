// The `routerUrl` option, else $N2SN_ROUTER_URL, which the Assistant sets for its own sessions: an origin
// with http or https only, or none.
export function routerOrigin(option: unknown, env: Record<string, string | undefined>): string {
  const value = typeof option === "string" && option ? option : env.N2SN_ROUTER_URL
  if (!value) return ""
  try {
    const url = new URL(value)
    return url.protocol === "https:" || url.protocol === "http:" ? url.origin : ""
  } catch {
    return ""
  }
}
