---
name: slack-read
description: >
  Read Slack (NSLS-II) with the user's own read-only Slack token, in whatever workspaces that token covers:
  find a channel, read its recent messages or a thread, search messages, read a canvas or a Slack List, and
  look people up by ID or e-mail. Use when the user asks what was said in Slack, who said something, to summarise a channel or
  thread, to find a person's Slack profile, or to gather material from Slack for a presentation, a document
  or a report. It never writes to Slack and keeps direct messages out unless the user names the
  conversation. If it says the token is missing or refused, the user connects or renews Slack on the
  NSLS-II Assistant's Connections page.
---

# slack-read

Read-only access to Slack, so you can pull information from channels and look
people up. The token is the user's own, from the NSLS-II Assistant's Slack
connection, so it sees only what they can already read. `scripts/slack_read.py`
calls a fixed list of Slack read methods; there is no way to post, edit, react
or invite. Prerequisite is [uv](https://docs.astral.sh/uv/) (it installs the
pinned `pypdf` that checks PDFs). Run it from the skill directory:

```bash
scripts/slack-read --help
scripts/slack-read find-channel beamline-support
scripts/slack-read history C0123456789 --oldest 2026-10-01 --names
scripts/slack-read search 'in:#general after:2026-10-01 interlock'
scripts/slack-read user-by-email someone@bnl.gov
scripts/slack-read attachment C0123456789 1761234567.123456   # then read the printed PNG path
scripts/slack-read canvas F0123ABCD
scripts/slack-read list-items F0123ABCD
```

Run `auth-test` first in a session: it proves the token works and shows what it
is for. The assistant's token covers the whole organisation (Enterprise Grid):
`enterprise_id` is set, `is_enterprise_install` is true and `team_id` is empty.
A token of one workspace has a `team_id`. Either has to belong to the site's
organisation or workspace (`SLACK_ENTERPRISE_ID`, `SLACK_TEAM_ID` in
`../_site/nsls2.env`), and what it can read is what the token allows. For an
organisation-wide token Slack requires `team_id` on `channels`, `find-channel`,
`search`, `users` and `usergroup`: the script sends the site's workspace for
you, and `--team T0123ABCD` picks another one (`workspaces` lists the workspaces
the app has been added to). A channel in a workspace the app has not been added
to answers `team_access_not_granted`: tell the user that an Org Admin has to add
the app there.

The commands, the Slack method, scope and rate tier behind each one, and the
error messages are in [references/methods.md](references/methods.md). Output is
JSON; lists carry `next_cursor` for the next page.

## Rules

- **Read-only.** None must be added. If the user wants a message sent, tell them
  to send it themselves.
- **Direct messages stay out.** The connection has no direct-message scope, and
  `--allow-dm` is only for a direct or group conversation the user has *named*
  in this session. Never use it to browse, search all DMs or look for something.
  If a search would need DMs, say so and ask.
- **Attachments: only for a message the user pointed to.** `attachment` saves a
  message's images, text files and PDFs under `/tmp/opencode/slack-files` (lost
  when the session ends; the script refuses a directory that is a link, that is
  not yours with mode 0700, or that sits under a directory another user can
  change); look at a saved image by reading its path, then leave it there. Do
  not copy it into a repository, a document or a scratch directory, and do not
  download files from a channel in bulk. A screenshot is Slack content like any
  other: the AI policy applies. For a reply in a thread add `--thread-ts`. A PDF
  is saved only after its name, metadata and text were checked for OFFICIAL USE
  ONLY, CUI and export-control markings; a marked, encrypted, damaged or
  over-long PDF is listed as skipped and not saved (do not look for another way
  to read it), and a PDF with no text layer is saved with a `note` that it could
  not be checked. Read a saved PDF by its path.
- **Respect the deny list.** The channels in `SLACK_DENYLIST` of
  `../_site/nsls2.env` are removed from listings and searches and refused by
  every channel command. Do not try to read one by another route.
- **Content goes to the model.** Anything you read is sent to the AI gateway.
  The NSLS-II AI policy still applies: no sensitive, CUI, export-controlled,
  personal (PII), HIPAA or OFFICIAL USE ONLY material. If a channel looks like
  HR, security incidents or personnel matters, stop and ask first.
- **Use the least you need.** Search or read a narrow date range, take few
  messages, and prefer the summary over a bulk dump. Do not copy whole channels
  into files. Keep Slack text out of commits and public repos.
- **Quote carefully in documents.** For a presentation or report, paraphrase or
  attribute ("a beamline scientist in #beamline-support, 14 October 2026"). Name
  a person or quote them directly only if the user agrees. Credit the source in
  the notes: channel and date, and the permalink from `search`.
- **Canvases and lists: only ones the user names.** `canvas` and `list-items`
  cannot check the channel deny list (a canvas or list is not a channel), so
  read one only when the user gave its link or ID in this session, and treat it
  like any other Slack text (AI policy, paraphrase, no copying into
  repositories).
- **Never print the token.** It is in
  `${N2SN_CREDS_DIR:-$XDG_RUNTIME_DIR/nsls2/creds}/slack/token`; do not `cat` it
  or put it on a command line.
- **Be gentle with Slack.** Paging, `--names` and `find-channel` make several
  requests, and Slack counts its limits (20 to 100 requests a minute for each
  method) for the whole app and workspace, which every assistant user shares. Do
  not loop over many channels without the user's agreement.

## Token missing or refused

The user connects Slack once, on the NSLS-II Assistant's Connections page
(`/_assistant/connections`), and the assistant keeps the token renewed.

If a command says there is no token, tell the user to open that page and press
**Connect** for Slack. If Slack refuses the token (`token_expired`,
`token_revoked`, `invalid_auth`), or the token is for another organisation or
workspace, tell them to press **Renew now** there (or Disconnect, then Connect).
Then try again. If the page shows an error itself, it says what to do; pass it
on. Never ask for a Slack token or secret, and never try to sign in or refresh
it yourself.

## Finding things

- Channel name to ID: `find-channel NAME` (add `--contains` for part of a name).
  Slack IDs look like `C0123456789`.
- Messages by time: `history CHANNEL --oldest YYYY-MM-DD --latest YYYY-MM-DD`;
  add `--names` for real names.
- Threads: a message with `reply_count` has a `thread_ts`; read it with `replies
  CHANNEL THREAD_TS`.
- Across channels: `search` takes Slack's own syntax (`in:#channel`,
  `from:@name`, `after:2026-01-01`, quotes for phrases). It is Tier 2, so keep
  the number of searches small.
- Group mentions: `<!subteam^S01234567>` in a message is a user group;
  `usergroup S01234567` gives its handle and name. `pins CHANNEL` and `bookmarks
  CHANNEL` show what a channel keeps at the top; `reactions CHANNEL TS` shows
  who reacted to one message (`--names` for real names).
- People: `user ID` for a Slack ID (as seen in `history` output),
  `user-by-email` for an address.
- A canvas or list the user linked: the ID is the `F...` part of the link.
  `canvas ID` gives markdown (cut at 6000 characters unless `--full`);
  `list-items ID` gives the cells as text.

## Self-Improvement

After using this skill:

1. **If a command failed against the real Slack** (a field, a method or a scope
   that differs from `references/methods.md`): fix `scripts/slack_read.py`, add
   a test with the real shape in `tests/test_slack_read.py`, and correct
   `references/methods.md`.
2. **If a question needed a lookup the commands cannot do**: add a command only
   if it calls a Slack *read* method that no write scope is needed for, and add
   a test that proves the reader still calls no write method. A new scope has to
   be added to the NSLS-II Assistant's Slack app as well, and the people who use
   it have to connect again.
3. **If a channel should never be read**: add it to `SLACK_DENYLIST` in the site
   data (the Ansible `skills/nsls2.env.j2` template); a skill edit cannot do it.
4. **If a workaround was needed**: write it next to the guidance it changes.

**Proposing the change.** The installed copy of this skill is read-only and
shared by every NSLS-II user, so do not edit it; the updates described above are
proposals. When something here was wrong or missing and the lesson would help
other users, tell the user at the end of the task what should change and why,
and encourage them to open a pull request to `NSLS2/n2snskills`. If they agree,
make the change in a worktree of that repository based on `upstream/main` and
follow the `nsls2-commit` skill to commit it and hand over the pull request
command. A lesson that only applies to one repository belongs in that
repository's `AGENTS.md` instead. Suggest this once per session and do not
interrupt the task for it.
