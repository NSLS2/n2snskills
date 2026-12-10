# n2c-status

OpenCode 2 terminal UI plugin that shows, in the sidebar, which NSLS-II API
tokens the session can see, how long each has left and what access it gives.

## Why

Skills such as `loki-logs`, `mimir-metrics`, `epics-pv-live`, `m365-read` or
`github-pat` need a token file, and inside `bwopencode2` only the tokens mounted
with `--n2c-token` exist. When a skill fails with 401 or "no token", the first
question is which tokens are there and whether they have run out. This panel
answers that at a glance.

## When it is active

OpenCode loads `index.js` from `/etc/opencode/plugins` on every host, and the
terminal UI then loads the panel (`tui.tsx`, exported as `./tui` in
`package.json`). The panel and its commands exist only when the launcher sets
`N2SN_CREDS_DIR`, which `bwopencode2` does when it mounts tokens with
`--n2c-token` and `bla` does for a beamline agent. For everyone else the plugin
shows nothing, registers no command and reads no file. The server part
(`index.js`) does nothing at all.

## What it shows

It reads every `$N2SN_CREDS_DIR/<name>/token` (the files the host helpers
`n2c-token`, `github-token`, `m365-token` and `slack-token` write, mounted by
the launcher).

| Token file | What the plugin can tell |
| --- | --- |
| Entra access token (observability, epics, epics-services, docs, croplog, aifapim, m365, sharepoint) | Time left (`exp`), lifetime (`iat`), roles or scopes, and the skills they open |
| `github`, `slack` | Opaque. Expiry is estimated from when the file was written (8 and 12 hours), shown with `~` |
| `slack-write-list` | The names of the lists (never their ids) |

- A coloured dot and the time left: green, amber under 15 minutes, red when
  expired or when the file cannot be used (a symlink, too large, not a file,
  empty or not readable).
- A five-cell bar for the share of the token's lifetime that is left.
- The header shows how many are valid, expiring, expired or in error.
- Three views, cycled with the icon at the right of the header (or chosen with
  the palette command "Choose the N2C tokens panel view"): **count** (default,
  "3 roles"), **compact** (name and time only) and **full** (every role).
- Click the header to fold the panel, and a token for its detail: state, expiry
  in Eastern time, user, audience, roles, scopes, the skills it opens, and the
  host command that renews it. `/n2c` lists every token with the same detail.
- The view and the fold are kept per user in the terminal UI's own state.

## What it never does

- It decodes only the payload of an access token and keeps only `aud`, `scp`,
  `roles`, `upn` (or `preferred_username`), `exp` and `iat`. The raw token is
  never shown, logged or kept. Opaque tokens are read but never decoded or shown.
- It opens each file without following a symbolic link and without blocking,
  checks the open file, and reads at most 16 KiB.
- Every text taken from a file is stripped of control characters and cut to a
  short length; a nonsensical `exp` or `iat` is ignored.
- It makes no network request, starts no program and writes nothing outside its
  own view setting.

## Files

| File | Contents |
| --- | --- |
| `index.js` | The server part: does nothing, so that OpenCode loads the plugin |
| `package.json` | Exports `index.js` and the TUI part (`./tui`) |
| `tui.tsx` | The sidebar panel, commands and dialogs |
| `lib.ts` | Reading and describing the token files; no UI imports |
| `lib.test.ts` | Tests for `lib.ts`: `node --test lib.test.ts` in this folder (Node 22.18 or newer) |

There are no dependencies; the UI imports only what OpenCode provides
(`@opencode/plugin/tui`, `@opentui/core`, `solid-js`).
