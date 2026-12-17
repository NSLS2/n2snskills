# slack-read: commands, Slack methods and scopes

All calls are `GET`, only to the methods in this table (any other is refused
before a request is made) (Slack accepts GET for its methods;
`canvases.getContent` and `slackLists.items.list` are documented as POST and
have not been tried with GET against the real service yet) with the user token
in an `Authorization` header. Rate tiers are Slack's: Tier 2 is 20+ requests a
minute, Tier 3 50+, Tier 4 100+. These are internal customer-built app limits
(the May 2025 reduction to 1 request a minute only applies to commercially
distributed apps outside the Marketplace). Slack counts them per app and
workspace, so every user of the NSLS-II Assistant shares them.

Every command first calls `auth.test` and stops unless the token is for the
site's organisation (`SLACK_ENTERPRISE_ID`: an organisation-wide token has
`enterprise_id` and no `team_id`) or workspace (`SLACK_TEAM_ID`). The scopes are
those of the token, not of this skill. The NSLS-II Assistant's Slack app grants
read scopes only: `channels:read`, `channels:history`, `groups:read`,
`groups:history`, `search:read`, `users:read`, `users:read.email`,
`usergroups:read`, `pins:read`, `bookmarks:read`, `reactions:read`,
`files:read`, `canvases:read` and `lists:read` (the same list as
`assets/slack-app-manifest.yaml` and `slack_user_scopes` in NSLS2/n2snassistant:
a command that needs another scope needs a change there first). It has no
direct-message scope (`im:*`, `mpim:*`), so `--allow-dm` finds nothing to read;
`search` can still return direct-message text, which is dropped unless
`--allow-dm` is given.

| Command | Slack method | User token scope | Tier | Notes |
| --- | --- | --- | --- | --- |
| `auth-test` | `auth.test` | none | special | who the token is. `team` and `team_id` are empty for an organisation-wide token, which has `enterprise_id` and `is_enterprise_install` |
| `workspaces` | `auth.teams.list` | none | 3 | the workspaces the app was added to, for an organisation-wide token; empty for a token of one workspace |
| `channels` | `conversations.list` | `channels:read`, `groups:read` (`im:read`, `mpim:read` with `--allow-dm`) | 2 | archived channels excluded; deny-listed channels removed |
| `find-channel` | `conversations.list` | as above | 2 | pages through all channels (at most 10 pages of 1000) |
| `channel-info` | `conversations.info` | `channels:read`, `groups:read`, `im:read`, `mpim:read` | 3 | refuses a deny-listed channel, and a DM without `--allow-dm` |
| `history` | `conversations.info` then `conversations.history` | `channels:history`, `groups:history`, `im:history`, `mpim:history` | 3 | up to 200 per page, text cut at 1500 characters unless `--full` |
| `replies` | `conversations.info` then `conversations.replies` | as above | 3 | thread messages; needs the thread's `ts` |
| `search` | `search.messages` | `search:read` | 2 | up to 50 per page; DM and group DM hits dropped unless `--allow-dm` |
| `canvas` | `canvases.getContent` | `canvases:read` | 3 | markdown, cut at 6000 characters unless `--full`; the channel deny list cannot be checked |
| `list-items` | `slackLists.items.list` | `lists:read` | 2 | up to 200 items per page; cells shown as text |
| `attachment` | `conversations.history` or `conversations.replies` (one message), then a download from `files.slack.com` | `files:read` plus the history scopes | 3 | saves the images, plain-text files and PDFs of one message to `/tmp/opencode/slack-files` (10 MB each; the directory must be yours, mode 0700 and not a link, and every directory above it owned by root or you and not writable by others unless sticky, like `/tmp`; `SLACK_READ_FILES_DIR` sets another one; each file is created new with mode 0600) and prints the paths; a PDF is checked first with pypdf and is skipped, not saved, if its name, metadata or text carries a restricted marking (OFFICIAL USE ONLY, CUI, export controlled) or it is encrypted, damaged or over 300 pages (a PDF with no text layer is saved with a `note`); other types are listed as skipped; refuses a deny-listed channel, a DM without `--allow-dm` and any other file host; a web page instead of the file means the token lacks `files:read` |
| `usergroup` | `usergroups.list` | `usergroups:read` | 2 | the handle and name of a `<!subteam^S...>` mention; `--members` adds up to 100 user IDs |
| `pins` | `conversations.info` then `pins.list` | `pins:read` | 2 | pinned messages; same channel checks as `history` |
| `bookmarks` | `conversations.info` then `bookmarks.list` | `bookmarks:read` | 3 | title, link and type; same channel checks |
| `reactions` | `conversations.info` then `reactions.get` (`full=true`) | `reactions:read` | 3 | who reacted to one message with what; `--names` adds real names |
| `user` | `users.info` | `users:read` | 4 | |
| `user-by-email` | `users.lookupByEmail` | `users:read.email` | 3 | |
| `users` | `users.list` | `users:read` | 2 | bots and deactivated users hidden |
| `history --names`, `replies --names` | `users.info` per distinct user (at most 40) | `users:read` | 4 | adds `user_names` |

## Output

JSON on standard output. Errors go to standard error with exit code 1; a bad
argument exits 1 before any request other than the `auth.test` check is made.
Slack requires `team_id` of an organisation-wide token on `conversations.list`,
`search.messages`, `users.list` and `usergroups.list` and ignores it for a
workspace token, so `channels`, `find-channel`, `search`, `users` and
`usergroup` always send it: `SLACK_TEAM_ID`, or `--team`. `workspaces` lists the
IDs the app was added to. Not tried against a real organisation-wide token yet.
Lists carry `next_cursor`: pass it back with `--cursor`. Dates are UTC
(`2026-10-29T14:03:20Z`).

## Direct messages

`im` and `mpim` conversations are never listed, read or searched unless
`--allow-dm` is given, and the agent may only give it for a conversation the
user named. `history`, `replies` and `channel-info` ask Slack what the
conversation is first, so a group DM cannot slip through under a channel-looking
ID.

## Deny list

`SLACK_DENYLIST` in `_site/nsls2.env`: channel IDs or names (no `#`), comma
separated; empty means none. The key must be present. Those channels are removed
from `channels`, `find-channel` and `search`, and refused by `channel-info`,
`history`, `replies`, `attachment`, `pins`, `bookmarks` and `reactions`. The
file is rendered by the deployment (Ansible `skills/nsls2.env.j2`), so a change
goes in through a pull request there.

## Errors

| Slack error | What the script says |
| --- | --- |
| `token_expired`, `invalid_auth`, `not_authed`, `token_revoked`, `account_inactive` | press Connect for Slack on the NSLS-II Assistant's Connections page, or Renew now if it is already connected |
| `missing_scope` | the scope Slack says is needed; tell the user, there is no other way to read it |
| `ratelimited`, HTTP 429 | retried up to 3 times after the `Retry-After` delay; a delay of more than 60 seconds ends the command; then ask for fewer items |
| `channel_not_found` | the channel is private and you are not in it, or the ID is wrong |
| `team_access_not_granted` | the app has not been added to that workspace; an Org Admin has to add it (`workspaces` lists the reachable ones) |
| `auth.test` is for another organisation or workspace | the token is not for the site's; connect Slack again |
