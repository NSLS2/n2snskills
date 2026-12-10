# m365-read: commands, Graph requests and permissions

Every call is a `GET` under `/me` on `https://graph.microsoft.com/v1.0`, with
the delegated user token in an `Authorization` header. The token is the NSLS-II
Assistant's, with the delegated `Mail.Read` (mail), `Calendars.Read` (calendar
commands), `Calendars.Read.Shared` (calendars others share with the user) and
`User.Read` (`whoami`). That is the same list as `m365_scopes` in
NSLS2/n2snassistant, and the assistant refuses a token with any other scope: a
command that needs another scope needs a change there first. Graph's mailbox
limits are per app and mailbox (about 10,000 requests per 10 minutes, 4
concurrent); this skill stays far below them.

| Command | Graph request | Notes |
| --- | --- | --- |
| `whoami` | `/me?$select=displayName,mail,userPrincipalName` | checks that the token works and whose mailbox it is |
| `folders` | `/me/mailFolders?$top=N` | display name, id, total and unread counts |
| `list FOLDER` | `/me/mailFolders/{id}/messages` | `$filter` on `receivedDateTime` first (Graph needs the `$orderby` property first), `$orderby receivedDateTime desc`, `$top` up to 50 (default 25); headers only |
| `search QUERY` | `/me/messages?$search="..."` (or the folder's `/messages`) | up to 50 (default 20); relevance order; `$search` cannot be combined with `$filter` or `$orderby` |
| `flagged` | `/me/messages?$filter=receivedDateTime ge ... and flag/flagStatus eq 'flagged'` | messages marked for follow-up in every folder; `$orderby receivedDateTime desc`; the date clause is always sent (Graph answers `InefficientFilter` without it, so `--all` uses 2000-01-01); `--since` default `90d`; `$top` up to 50 (default 25); `--overdue` is applied to the returned page, because Graph cannot filter on the due date together with this sort; headers only |
| `show ID` | `/me/messages/{id}` with the body and the sensitivity | `Prefer: outlook.body-content-type="text"` returns plain text; a marked message is refused before anything is returned |
| `calendars` | `/me/calendars?$select=id,name,isDefaultCalendar,canEdit` | the user's own calendars and those shared with them |
| `events` | `/me/calendar/calendarView` (or `/me/calendars/{id}/calendarView`) `?startDateTime=&endDateTime=` | `calendarView` expands repeating meetings; `$orderby start/dateTime`, `$top` up to 100 (default 50); `Prefer: outlook.timezone="UTC"`; the days are cut in `--tz` and sent as UTC; no body, attendees or join link is selected |
| `event ID` | `/me/events/{id}` with body and attendees | a marked event is refused before anything is returned; `Prefer: outlook.body-content-type="text"` returns plain text |
| `thread ID [ID ...]` | `/me?$select=mail,userPrincipalName`, `/me/mailFolders/sentitems?$select=id`, then `/me/messages?$filter=conversationId eq '{id}'&$select=...&$top=50` for each conversation | headers only; up to 15 conversations; the newest non-draft message decides `replied` (from you: the mailbox address or user name, or the Sent Items folder; other contact addresses count as someone else) or `reply_pending`; drafts are only reported as `draft_saved`; a conversation with more than 50 messages is `unknown` and `incomplete` |
| `attachments ID` | `/me/messages/{id}` (sensitivity only), then `/me/messages/{id}/attachments?$select=id,name,contentType,size,isInline` | names and sizes only, the first 50 (`incomplete: true` when there are more); `contentBytes` and `$value` are never requested |

## Sensitivity of mail

Outlook marks a message `personal`, `private` or `confidential` in the MAPI
property `PidTagSensitivity`. Graph v1.0 has no plain field for it, so `list`,
`search`, `flagged` and `show` add
`$expand=singleValueExtendedProperties($filter=id eq 'Integer 0x0036')`. A
marked message is returned as `id`, `subject` `(hidden: marked ...)`, `from`,
`received` and `sensitivity` only (no preview, link or flags), and `show` and
`attachments` refuse it. A value other than 0 to 3 counts as marked. Purview
sensitivity labels are a different thing and are not read.

## Fields returned

`list` and `search`: `id`, `subject`, `from` (`name`, `address`), `received`,
`is_read`, `has_attachments`, `importance`, `conversation_id`, `web_link` (opens
the message in Outlook on the web; see below), `flag_status` (`notFlagged`,
`flagged` or `complete`), `flag_due` (`YYYY-MM-DD` or null) and `preview` only
with `--preview`. `flagged` adds `overdue` (the flag has a due date before
today, UTC). `show` adds `to`, `cc` (up to 20 each), `sent`, `conversation_id`,
`body_type` and `body`. Dates are UTC (`2026-11-03T14:28:00Z`).

`events` and `event` return `id`, `start`, `end`, `all_day`, `subject`,
`location`, `organizer`, `show_as`, `cancelled`, `type`, `sensitivity`,
`my_response`, `online_meeting` (a flag only; the join link is never returned)
and `preview` only with `--preview`. `event` adds up to 30 `attendees` (`name`,
`address`, `type`, `response`), `attendee_count`, `recurring`,
`series_master_id`, `body_type` and `body`. Times are ISO times in `--tz` with
their offset (Graph is asked for UTC and converted here); an all-day event shows
dates, with the end date the day after it ends. An event whose `sensitivity` is
not `normal` (`personal`, `private`, `confidential`) is returned as time and
busy status only, with the subject replaced by `(hidden: marked ...)`, and
`event` refuses it.

## Links and cancelled events

Every text returned (subject, location, `--preview` text, message and event
bodies) goes through one filter that replaces `http://` and `https://` links in
any letter case, bare `zoom.us` and `zoomgov.com` addresses with a path, and
`teams.microsoft.com/l/...` addresses with `<link>`. Bodies are filtered before
they are cut at 6000 characters, so a link cut in half cannot leak. `list`,
`search`, `show`, `events` and `event` return `links_hidden` (the number
replaced). There is no option to show links. The one exception is `web_link` on
a message: Graph's `webLink`, returned only when it matches
`https://outlook.office365.com/owa/?ItemID=...&exvsurl=1&viewmodel=ReadMessageItem`
(host `outlook.office365.com` or `outlook.office.com`) in full, and left out
otherwise. It carries no secret and opens only for the signed-in user. It is not
counted in `links_hidden`. Graph builds it from the message id, so it stops
working if the message is moved to another folder. Events never return a link.
`events` leaves out cancelled events (`cancelled_hidden`; the limit counts them,
because Graph is not asked to filter) unless `--include-cancelled`; declined
events stay.

## Dates

`--since` and `--until` take `YYYY-MM-DD` or, for `--since`, a number of days
(`7d`). `--until DATE` includes that whole day. `search` takes dates in its own
query (`received>=2026-10-28`), not as flags. `events` takes `--start`
(`YYYY-MM-DD` or `today`, in `--tz`) and either `--end` (that day is included)
or `--days N`; the default is 7 days and the most is 62.

## Paging

`list` returns `next_cursor` (`skiptoken:...` or `skip:N`, taken from Graph's
`@odata.nextLink`, which is never followed or shown). Pass it back with
`--cursor` and the same other options. `events` pages the same way (`skip:N`).
`search` has no paging: narrow the query instead. `folders` and `calendars` are
not paged either: when Graph has more, they return `incomplete: true`; ask again
with a higher `--limit` (up to 100 and 50).

## Errors

Errors go to standard error with exit code 1; a bad argument exits 1 before any
request is made. A `401` or `InvalidAuthenticationToken` means the token is
expired or refused: press Renew now for Microsoft 365 on the assistant's
Connections page (Connect when there is no token). A `403` means the token lacks
a scope the request needs. `429` and `5xx` are retried up to twice after the
`Retry-After` delay; a delay of more than 60 seconds (or a date) ends the
command instead. A `404` for a message id usually means the message moved or was
deleted since it was listed.

## Why Graph and not IMAP or EWS

Graph is the supported, delegated, least-privilege route to Exchange Online:
read scopes only (`Mail.Read`, `Calendars.Read`, `Calendars.Read.Shared`), no
mailbox password, and a token that only the signed-in user's own sign-in can
produce.
