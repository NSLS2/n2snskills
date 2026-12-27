# assistant-info

Experimental OpenCode 2 plugin for the NSLS-II Assistant (OpenCode in the
browser, started by JupyterHub). It shows which tokens the session holds and
how long each has left, the versions of OpenCode, the Assistant router and
JupyterHub, and links to the Assistant's own pages.

## When it is active

OpenCode loads it from `/etc/opencode/plugins` on every host. It does nothing
until it is given the `routerUrl` option, which only the Assistant's OpenCode
configuration sets: without it the server part registers nothing, reads no
file and makes no request, and the GUI part adds no panel, command or button
(rule 1 in [`../README.md`](../README.md)).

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

No address is built in. `hubUrl` is optional: without it the JupyterHub
version shows as `not set`.

## What it does

- **Server part** (`index.ts`, `rpc.ts`, `tokens.ts`, `usage.ts`): one RPC method,
  `assistant-info.status`. It reads each `<name>/token` file under
  `$N2SN_CREDS_DIR` (or `$XDG_RUNTIME_DIR/nsls2/creds`) and returns, per
  token, its name, state, time left and the roles or scopes it holds. Only the
  payload of an Entra access token is decoded, and only the claims `aud`,
  `scp`, `roles`, `upn`, `exp` and `iat` are kept; the token itself is never
  returned, logged or kept. GitHub and Slack tokens cannot be read, so their
  expiry is estimated from the file's age. It also asks
  `{hubUrl}/hub/api` and `{routerUrl}/_assistant/health` for their versions
  (4 s timeout, no redirects), and asks the AI gateway for the session's own
  quota tier, its daily and monthly token limits and the tokens used so far
  (`GET https://$AIFAPIM_HOST/usage/me`, with the session's own gateway token
  from `$AIFAPIM_TOKEN_FILE`, sent only there). It keeps those three answers for
  60 s; the token files are read on every call.
- **GUI part** (`gui/`): an **Assistant** panel and the `/assistant` command
  that opens it, with buttons **Server**, **Connections** and **Home**, which
  open `{routerUrl}/_assistant/server`, `/_assistant/connections` and `/` in a
  new window, and **Refresh**. The panel reloads about once a minute while it
  is on screen (not while it is hidden or the window is minimised), and when
  it is drawn more than a minute after its last load. Two title-bar buttons,
  **Assistant** and **Connections**, open the same pages. In the installed app
  (PWA) window the router moves these pages to their app versions under
  `/_assistant/app/`; in a browser tab it leaves them alone. The plugin cannot
  tell the two apart itself. Each link carries OpenCode's colour scheme
  setting, read when the button is pressed: `?scheme=light`, `?scheme=dark`,
  or `?scheme=system`, which clears the router's remembered scheme so the page
  follows the system again. The panel's **AI gateway** section shows the tier
  and today's and this month's use against the limits; the gateway's figures
  are a few minutes behind. The GUI asks only for the `server-rpc` capability,
  and OpenCode asks the user to enable it the first time.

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
  above, to the addresses in its options, and the usage request to the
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
