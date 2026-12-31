# assistant-info

Experimental OpenCode 2 plugin for the NSLS-II Assistant (OpenCode in the
browser, started by JupyterHub). It shows which tokens the session holds and
how long each has left, the versions of OpenCode, the Assistant router and
JupyterHub, and links to the Assistant's own pages.

## When it is active

OpenCode loads it from `/etc/opencode/plugins` on every host, and it adapts to
where it runs. It shows only what the session has:

| Part | Shown when | Assistant | `bla --gui` | Plain `--server` web UI |
| --- | --- | --- | --- | --- |
| AI gateway use | a gateway token is readable (`$AIFAPIM_TOKEN_FILE`) | yes | yes | if signed in by token file |
| OpenCode version, **Refresh** | always | yes | yes | yes |
| Token rows | the creds directory holds token files | yes | those mounted | if present |
| Router and JupyterHub versions | `routerUrl` option or `$N2SN_ROUTER_URL` / `hubUrl` option | yes | no | no |
| **Server**, **Connections**, **Home**, title-bar buttons, rows for tokens not connected | `routerUrl` option or `$N2SN_ROUTER_URL` | yes | no | no |

Only the Assistant sets the router address (the `routerUrl` option, or the
`N2SN_ROUTER_URL` environment variable its server extension passes into the
sandbox; the option wins), so the buttons and links never appear
elsewhere. The panel is called **Session info** and the command is
`/sessioninfo` everywhere. The server part registers its RPC
everywhere but reads nothing and makes no request until the panel asks, and
with no gateway token and no token files the panel shows only the OpenCode
version (see the exception in [`../README.md`](../README.md)).

## Options

```json
{
  "plugins": [
    {
      "package": "/etc/opencode/plugins/assistant-info",
      "options": {
        "hubUrl": "https://jupyterhub.example.nsls2.bnl.gov",
        "routerUrl": "https://assistant.example.nsls2.bnl.gov"
      }
    }
  ]
}
```

Both options are optional and no address is built in. The router address
also comes from `N2SN_ROUTER_URL`, an http or https address of which only the
origin is used, when the option is not set; the Assistant sets it, so no
configuration is needed there. The window asks `assistant-info.address`
(no file is read and no request made) at start, when the server changes and on
Refresh, so its links and the health check use the same origin. A failed call
keeps the address already known. The title-bar buttons are shown while there is
one. Without `hubUrl` the
JupyterHub version is not shown; without `routerUrl` the plugin is not in
Assistant mode (see above).

## What it does

- **Server part** (`index.ts`, `rpc.ts`, `tokens.ts`, `usage.ts`): one RPC
  method, `assistant-info.status`. It reads each `<name>/token` file under
  `$N2SN_CREDS_DIR` (or `$XDG_RUNTIME_DIR/nsls2/creds`) and returns, per
  token, its name, state, time left and the roles or scopes it holds. Only the
  payload of an Entra access token is decoded, and only the claims `aud`,
  `scp`, `roles`, `upn`, `exp` and `iat` are kept; the token itself is never
  returned, logged or kept. GitHub and Slack tokens cannot be read, so their
  expiry is estimated from the file's age. It also asks `{hubUrl}/hub/api` and
  `{routerUrl}/_assistant/health` for their versions (4 s timeout, no
  redirects), and asks the AI gateway for the session's own quota tier, its
  daily and monthly token limits and the tokens that count against them (`GET
  https://$AIFAPIM_HOST/usage/me`, with the session's own gateway token from
  `$AIFAPIM_TOKEN_FILE`, sent only there). The gateway's quota counts prompt
  and completion tokens only, so Claude cache reads and writes do not count
  against it. The figure and the percentage come from the gateway's
  `quota_used`, or from `used` when a gateway sends no `quota_used`. A second
  line under the row shows the cache reads and writes from the answer's
  `tokens` ("Cache 125.7M read, 9.5M write"); a gateway that sends no `tokens`
  but a `used` more than twice `quota_used` gets "processed incl. cache"
  instead. Two rows, **Cost today** and **Cost month**, show the gateway's `cost`
  in USD; the note under the panel says costs are approximate (list prices, and
  models with no price are left out). There is no row without a USD `cost`. It
  keeps those three answers for 60 s; the token files are read on every call.
- **GUI part** (`gui/`): a **Session info** panel and the `/sessioninfo` command
  that opens it, with buttons **Server**, **Connections** and **Home**, which
  open `{routerUrl}/_assistant/server`, `/_assistant/connections` and `/` in a
  new window, and **Refresh**. The panel reloads about once a minute while it is
  on screen (not while it is hidden or the window is minimised), and when it is
  drawn more than a minute after its last load. Two title-bar buttons,
  **Assistant** and **Connections**, open the same pages. In the installed app
  (PWA) window the router moves these pages to their app versions under
  `/_assistant/app/`; in a browser tab it leaves them alone. The plugin cannot
  tell the two apart itself. Each link carries OpenCode's colour scheme setting,
  read when the button is pressed: `?scheme=light`, `?scheme=dark`, or
  `?scheme=system`, which clears the router's remembered scheme so the page
  follows the system again. The panel's **AI gateway** section shows the tier
  and today's and this month's use against the limits; the gateway's figures are
  a few minutes behind. The GUI asks only for the `server-rpc` capability, and
  OpenCode asks the user to enable it the first time.

- **TUI part** (`tui.tsx`): a sidebar panel for the terminal UI with the
  OpenCode version, the AI gateway use (tier, today and this month, the share
  used, rounded down, coloured green below 50%, amber up to 75%, red above,
  and the cache reads and writes) and the token rows with the time left. It
  has none of the Assistant's pages or buttons. It reads the token files and
  asks the gateway itself once a minute, in the process that runs the terminal
  UI, so it needs no server RPC. With no
  gateway token and no token files it shows no panel. The command
  `/sessioninfo` refreshes it.

It needs a router release with the app pages, a gateway release with
`GET /usage/me` (without it the section says usage is not available), and
OpenCode with GUI plugin contract 1.22 or newer. OpenCode's GUI plugin
documentation says the browser build loads no third-party plugin folders, but
the OpenCode 2.6.6 web UI does:
it fetches a plugin's files from the server (`/api/plugin/gui`), and a local
test plugin with a title-bar item and a panel loaded there on 2026-12-22, after
the user enabled it. A later release could change that.

## Exceptions to the plugin rules

- **Rule 4 (no connections):** the server part makes the two version requests
  above, to the addresses in its options (the router's also from
  `N2SN_ROUTER_URL`, which the Assistant sets) and only when the panel asks, and
  the usage request to the
  session's own AI gateway, and nothing else.
- **Rule 3 (no dependencies):** it imports `@opencode/plugin`,
  `@opencode/plugin/rpc` and `@opencode/ui`, which OpenCode itself provides to
  plugins; nothing is installed. `package.json` holds only `type` and the
  `exports` that point OpenCode at the server, RPC and GUI parts.

## Tests

```bash
node --test tokens.test.ts usage.test.ts
```

Node 22.18 or newer runs the TypeScript directly. Every token in the tests is
made up, and the usage tests replace `fetch`, so nothing leaves the machine.
