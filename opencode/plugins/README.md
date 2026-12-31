# Plugins

OpenCode 2 plugins for NSLS-II hosts. Merged to `main` and published to
`/nsls2/agents/opencode/plugins/`, which `/etc/opencode/plugins` points to on
every host, where OpenCode 2 loads each subfolder. Skills are in
[`../../skills/`](../../skills/) and agents in
[`../agents/`](../agents/).

A plugin runs inside every OpenCode 2 process on every host, and some handle
credentials. These rules are guidelines, not a check: no script validates a
plugin, so the change advisory board reviews every change (`CODEOWNERS`) and a
reviewer reads the code against them.

1. **Inert by default.** A plugin must do nothing unless the launcher asks for
   it, for example by setting an environment variable that only that launcher
   sets. [`nsls2-agents`](nsls2-agents/README.md) is loaded on every host, but
   the user's own configuration is the request: it creates only the agents a
   user names in its options, from the files the deployment puts next to it, and
   nothing without them. [`nsls2-defaults`](nsls2-defaults/README.md) works the
   same way with the site file as the request: it sets a default model only for
   the agents named in the options of `/etc/opencode/opencode.jsonc`, and nothing
   without them.
2. **One folder per plugin,** directly under `opencode/plugins/`, with
   `index.js` (or `index.ts`) and a `README.md` saying what it does and when it
   is active.
3. **No dependencies.** The published tree is read-only, so nothing is
   installed into it. Import only `node:` built-ins and files in the plugin's
   own folder. `package.json`, if present, holds only `"type": "module"` and
   similar, never `dependencies` or `scripts`.
4. **No connections and no programs.** A plugin changes the requests OpenCode
   makes. It does not make its own, and does not start processes.
5. **No secrets, and no site addresses.** Read them from the environment or
   from the deployed site file (`_site/nsls2.env`, see the
   [README](../../README.md#site-specific-facts-_site)).
6. **Never log or print a credential.**

## Documented exceptions

A rule above can be set aside for one plugin only when this section says so, the
plugin's own README says why, and the pull request that adds it is approved by
the change advisory board.

- **`aifapim-oauth`, rule 4 (no connections).** OpenCode's OAuth support asks
  the plugin that registers a sign-in method to perform the token exchange
  itself. The plugin therefore calls
  `https://login.microsoftonline.com/<tenant>/oauth2/v2.0/devicecode` and
  `/token`, and nothing else, only when a person chooses the sign-in or when
  OpenCode asks it to refresh that person's credential. It starts no process.
- **`aifapim-oauth`, rule 1 (inert by default).** It is loaded on every host,
  like `nsls2-agents`, and does nothing until a person signs in: it adds an
  entry to `/connect`, makes no request of its own, and leaves every request
  that has no OAuth token unchanged, with one exception: a request of
  `hermes-anthropic` or `hermes-openapi` whose URL lost its gateway host
  (`AIFAPIM_HOST` unset, so the host is its own path segment, `anthropic` or
  `openai`) is sent to the default gateway, for a key as well as a sign-in,
  because that request cannot work as written. Any other URL is left alone. It
  stays off for a service agent (`AIFAPIM_TOKEN_FILE` set).
- **`aifapim-oauth`, rule 5 (no site addresses).** It builds in public
  identifiers only: the Entra tenant, the NSLS-II AI Gateway sign-in public
  client and the gateway API's scope. The gateway hosts the token may go to come
  from the site file (`AIFAPIM_GATEWAY_HOSTS`), which no user setting can
  change. Nothing is overridable from the environment. No secret is built in.
- **`assistant-info`, rule 4 (no connections).** To show the versions of the
  NSLS-II Assistant router and JupyterHub, its server part asks
  `{routerUrl}/_assistant/health` and `{hubUrl}/hub/api`, at the addresses in
  its options, or the router's from `N2SN_ROUTER_URL`, which the Assistant
  sets. To show the user's own token quota and use, it asks
  `https://$AIFAPIM_HOST/usage/me` (the tokens that count against its quota)
  with the session's own gateway token, the
  gateway and token its model requests already use, and only when that token
  file can be read; its terminal UI part makes the same usage request once a
  minute from the terminal UI process. Nothing else. The version requests
  are made only for those addresses (the `routerUrl` / `hubUrl` options or
  `N2SN_ROUTER_URL`), which only the Assistant sets, and only when the panel
  asks.
- **`assistant-info`, rule 1 (inert by default).** It is loaded on every host
  and shows what the session has: gateway use when a gateway token is
  readable, token rows when the creds directory holds token files, and the
  Assistant's buttons only with `routerUrl`. Its server part registers an RPC
  everywhere but reads files and calls the network only when the panel asks.
  Its terminal UI part reads the token files and asks the gateway once a
  minute, and shows no panel when the session has no gateway token and no
  token files; the GUI panel in such a session shows only the OpenCode
  version.
- **`assistant-info`, rule 3 (no dependencies).** It imports
  `@opencode/plugin`, `@opencode/plugin/rpc`, `@opencode/plugin/tui`,
  `@opencode/ui`, `@opentui/core` and `solid-js`, which OpenCode provides to
  plugins (the GUI and terminal UI plugin APIs need them); nothing is
  installed. Its `package.json` holds `exports` for the server, RPC, terminal
  UI and GUI parts.
