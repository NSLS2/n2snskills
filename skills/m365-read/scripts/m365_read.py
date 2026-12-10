#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Read-only mail and calendar helper.

It calls only GET requests under /me on Microsoft Graph, with the user's own short-lived delegated token, which the
NSLS-II Assistant's Microsoft 365 connection keeps in ${N2SN_CREDS_DIR:-$XDG_RUNTIME_DIR/nsls2/creds}/m365/token
(mounted read-only into the session). The token acts as the signed-in user with Mail.Read, Calendars.Read and
Calendars.Read.Shared, so it can read only that user's own mailbox and the calendars they can open. This script never
sends, changes or deletes mail or events, never downloads an attachment, never prints the token, and fetches a message
body or event details only with `show` and `event`. Links in anything it returns (meeting and join links often carry a
passcode) are replaced with <link>, and the number is reported as links_hidden. The one link it does return is
`web_link` on a message, only when it is an Outlook on the web link of the exact form Graph gives (it opens the message
for the signed-in user and carries no secret).

The token file comes from the shared library in skills/_lib. Output is JSON.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "_lib"))
import n2sn_skills as lib

if TYPE_CHECKING:  # zoneinfo is loaded by zone(), only for the calendar commands
    from zoneinfo import ZoneInfo

GRAPH_BASE = "https://graph.microsoft.com/v1.0"
LOOPBACK = re.compile(r"^http://127\.0\.0\.1:[0-9]{2,5}(/[A-Za-z0-9._/-]*)?$")
ID_RE = re.compile(r"^[A-Za-z0-9_=+/-]{20,600}$")  # a Graph message or folder id
WELL_KNOWN = {"inbox", "sentitems", "drafts", "archive", "deleteditems", "junkemail"}
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+$")
CURSOR_RE = re.compile(r"^(skiptoken|skip):[\x21-\x7e]{1,2000}$")
SEARCH_RE = re.compile(
    r"^[^\x00-\x1f\"\\]{1,300}$"
)  # no quotes or backslashes: they would break out of $search="..."
SINCE_RE = re.compile(r"^(?:([0-9]{4}-[0-9]{2}-[0-9]{2})|([0-9]{1,3})d)$")
BODY_LIMIT = 6000
PREVIEW_LIMIT = 255
EXPIRED_CODES = {"InvalidAuthenticationToken", "TokenExpired", "Unauthorized"}
MAX_RETRY_AFTER = 60
# Outlook's sensitivity of a message (PidTagSensitivity): 0 normal, 1 personal, 2 private, 3 confidential.
SENSITIVITY_PROPERTY = "Integer 0x0036"
SENSITIVITY_EXPAND = (
    f"singleValueExtendedProperties($filter=id eq '{SENSITIVITY_PROPERTY}')"
)
SENSITIVITY_NAMES = {"1": "personal", "2": "private", "3": "confidential"}
LIST_SELECT = "id,subject,from,receivedDateTime,isRead,hasAttachments,importance,parentFolderId,flag,webLink,conversationId"
THREAD_SELECT = "id,from,sentDateTime,receivedDateTime,lastModifiedDateTime,isDraft,parentFolderId,webLink,conversationId"
THREAD_LIMIT = 15
WEBLINK_RE = re.compile(
    r"^https://outlook\.office(?:365)?\.com/owa/\?ItemID=[A-Za-z0-9%_=+.-]{20,800}&exvsurl=1&viewmodel=ReadMessageItem$"
)
EVENT_SELECT = (
    "id,subject,start,end,isAllDay,isCancelled,location,organizer,showAs,sensitivity,type,"
    "responseStatus,isOnlineMeeting"
)
TZ_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+){0,2}$")
DEFAULT_TZ = "America/New_York"
MAX_DAYS = 62
FRACTION_RE = re.compile(r"\.([0-9]+)$")

RECONNECT = (
    "Open the NSLS-II Assistant's Connections page (/_assistant/connections) and press Connect for Microsoft 365, "
    "or Renew now if it is already connected."
)


class Fail(Exception):
    """An error for the user (never contains the token)."""


# --- Links ---------------------------------------------------------------------------------------
# A link runs to the next space, <, > or ": brackets and quotes can be part of a URL (a(b)?token=..., an IPv6 host), so a
# closing bracket right after a link is hidden with it rather than leaving the rest of the URL in the text.
LINK_RE = re.compile(
    r"https?://[^\s<>\"]+"
    r"|(?:[a-z0-9-]+\.)*(?:zoom\.us|zoomgov\.com)/[^\s<>\"]+"
    r"|teams\.microsoft\.com/l/[^\s<>\"]+",
    re.IGNORECASE,
)


class Links:
    """Replaces links with <link> in every text that is returned (in any letter case, and bare Zoom and Teams
    addresses too), and counts them. Meeting links often carry a passcode, so they are never shown."""

    def __init__(self) -> None:
        self.count = 0

    def hide(self, text: str | None) -> str | None:
        if not text:
            return text
        hidden, found = LINK_RE.subn("<link>", text)
        self.count += found
        return hidden


# --- Token and request ---------------------------------------------------------------------------
def load_token(env: dict[str, str]) -> str:
    path = lib.m365_token_file(env)
    if not path.is_file():
        raise Fail(
            f"No Microsoft 365 token at {path}. {RECONNECT} Do not try to sign in yourself."
        )
    token = lib.read_m365_token(path)
    if token is None:
        raise Fail(
            f"The Microsoft 365 token file {path} does not hold a valid access token. {RECONNECT}"
        )
    return token


def graph_base(env: dict[str, str]) -> str:
    base = env.get("M365_GRAPH_BASE", GRAPH_BASE).rstrip("/")
    if base != GRAPH_BASE and not LOOPBACK.match(base):
        raise Fail(
            "M365_GRAPH_BASE must be https://graph.microsoft.com/v1.0 (or http://127.0.0.1:PORT/... for tests)"
        )
    return base


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def retry_after(header: str | None, default: int) -> int:
    """Seconds to wait before a retry. A wait longer than MAX_RETRY_AFTER (or a date) ends the command instead."""
    try:
        delay = default if header is None else int(header)
    except ValueError:
        delay = MAX_RETRY_AFTER + 1
    if delay > MAX_RETRY_AFTER:
        raise Fail(
            f"Graph asks to wait {header} before the next request; try again later."
        )
    return max(delay, 0)


def query_string(params: dict[str, str | int | None]) -> str:
    """Graph wants $-prefixed keys; build the string by hand so they stay readable."""
    return "&".join(
        f"{key}={urllib.parse.quote(str(value), safe='')}"
        for key, value in params.items()
        if value is not None
    )


class Graph:
    """A read-only Graph client: GET requests under /me, token in a header (never in a process argument)."""

    def __init__(self, token: str, base: str = GRAPH_BASE, sleep=time.sleep):
        self._token, self._base, self._sleep = token, base, sleep

    def get(
        self, path: str, params: dict | None = None, prefer: str | None = None
    ) -> dict:
        if not (path == "/me" or path.startswith("/me/")) or ".." in path.split("/"):
            raise Fail(f"refusing a request outside /me: {path}")
        url = f"{self._base}{path}" + (f"?{query_string(params)}" if params else "")
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/json",
        }
        if prefer:
            headers["Prefer"] = prefer
        request = urllib.request.Request(url, headers=headers, method="GET")
        for attempt in range(3):
            try:
                with _opener.open(request, timeout=30) as response:
                    return json.loads(response.read(8_388_608) or b"{}")
            except urllib.error.HTTPError as err:
                try:
                    body = json.loads(err.read(1_048_576) or b"{}")
                except ValueError:
                    body = {}
                if err.code in (429, 500, 502, 503, 504) and attempt < 2:
                    self._sleep(
                        retry_after(err.headers.get("Retry-After"), 3 * (attempt + 1))
                    )
                    continue
                raise Fail(self._explain(path, err.code, body)) from None
            except (urllib.error.URLError, TimeoutError, OSError):
                if attempt < 2:
                    self._sleep(3 * (attempt + 1))
                    continue
                raise Fail(
                    f"Request to Graph ({path.split('/')[2] if path.count('/') > 1 else path}) failed."
                ) from None
            except ValueError:
                raise Fail("Graph sent something that is not JSON.") from None
        raise Fail("Graph did not answer.")

    @staticmethod
    def _explain(path: str, status: int, body: dict) -> str:
        error = body.get("error", {}) if isinstance(body.get("error"), dict) else {}
        code, message = (
            str(error.get("code", "unknown_error")),
            str(error.get("message", ""))[:200],
        )
        if status == 401 or code in EXPIRED_CODES:
            return f"Graph refused the token ({code}). {RECONNECT}"
        if status == 403:
            return (
                f"Graph denied this request ({code}): the token may lack Mail.Read, Calendars.Read or "
                f"Calendars.Read.Shared. {RECONNECT} {message}"
            )
        if status == 404:
            return f"Not found ({code}): check the id; ids from an old listing can go stale."
        if status == 429:
            return "Graph rate limit; wait a minute and ask for fewer items."
        return f"Graph error {status} ({code}): {message}"


# --- Output shaping ------------------------------------------------------------------------------
def clip(text: str | None, limit: int, full: bool = False) -> str:
    text = text or ""
    return text if full or len(text) <= limit else text[:limit] + " [...]"


def person(entry: dict | None, links: Links | None = None) -> dict | None:
    """Name and address; a link in the display name is hidden like any other."""
    address = (entry or {}).get("emailAddress")
    return (
        {
            "name": (links or Links()).hide(address.get("name")),
            "address": address.get("address"),
        }
        if address
        else None
    )


def sender_address(message: dict) -> str | None:
    return ((message.get("from") or {}).get("emailAddress") or {}).get("address")


def outlook_link(message: dict) -> str | None:
    """Graph's webLink, only when it has the exact form of an Outlook on the web message link."""
    link = message.get("webLink")
    return link if isinstance(link, str) and WEBLINK_RE.fullmatch(link) else None


def message_sensitivity(message: dict) -> str:
    """normal, or personal, private or confidential when Outlook marks the message so (unknown values count as marked).
    Graph may write the property id as `Integer 0x36`, so the tag is compared as a number."""
    for prop in message.get("singleValueExtendedProperties") or []:
        kind, _, tag = str(prop.get("id", "")).partition(" ")
        try:
            if kind.lower() != "integer" or int(tag, 16) != 0x36:
                continue
        except ValueError:
            continue
        value = str(prop.get("value", "0"))
        return "normal" if value == "0" else SENSITIVITY_NAMES.get(value, "restricted")
    return "normal"


def refuse_marked(message: dict) -> None:
    sensitivity = message_sensitivity(message)
    if sensitivity != "normal":
        raise Fail(
            f"That message is marked {sensitivity}; not reading it. Ask the user to open it in Outlook."
        )


def shape_message(
    message: dict, preview: bool = False, links: Links | None = None
) -> dict:
    links = links or Links()
    sensitivity = message_sensitivity(message)
    if sensitivity != "normal":  # only who sent it and when, as for a private event
        return {
            "id": message.get("id"),
            "subject": f"(hidden: marked {sensitivity})",
            "from": person(message.get("from"), links),
            "received": message.get("receivedDateTime"),
            "sensitivity": sensitivity,
        }
    shaped = {
        "id": message.get("id"),
        "subject": links.hide(message.get("subject")),
        "from": person(message.get("from"), links),
        "received": message.get("receivedDateTime"),
        "is_read": message.get("isRead"),
        "has_attachments": message.get("hasAttachments"),
        "importance": message.get("importance"),
    }
    if outlook_link(message):
        shaped["web_link"] = outlook_link(
            message
        )  # opens the message in Outlook on the web, for the signed-in user only
    if message.get("conversationId"):
        shaped["conversation_id"] = message["conversationId"]  # for `thread`
    flag = message.get("flag")
    if flag is not None:
        shaped["flag_status"] = flag.get("flagStatus")
        shaped["flag_due"] = flag_due(flag)
    if preview:
        shaped["preview"] = clip(links.hide(message.get("bodyPreview")), PREVIEW_LIMIT)
    return shaped


def flag_due(flag: dict) -> str | None:
    """The due date of a follow-up flag as YYYY-MM-DD, or None."""
    return ((flag.get("dueDateTime") or {}).get("dateTime") or "")[:10] or None


def next_cursor(body: dict) -> str | None:
    """Turn @odata.nextLink into a small cursor; the link itself is never followed or shown."""
    link = body.get("@odata.nextLink")
    if not link:
        return None
    query = urllib.parse.parse_qs(urllib.parse.urlparse(link).query)
    for key in ("$skiptoken", "$skip"):
        if query.get(key):
            return f"{key[1:]}:{query[key][0]}"
    return None


def to_utc(value: str, end_of_day: bool = False) -> str:
    """YYYY-MM-DD or a number of days like 7d (N days ago) -> an ISO UTC time for $filter."""
    found = SINCE_RE.match(value)
    if not found:
        raise Fail(
            f"invalid date (use YYYY-MM-DD or a number of days like 7d): {value}"
        )
    if found.group(2):
        moment = dt.datetime.now(dt.UTC) - dt.timedelta(days=int(found.group(2)))
        return moment.strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        day = dt.datetime.strptime(found.group(1), "%Y-%m-%d").replace(tzinfo=dt.UTC)
    except ValueError:
        raise Fail(f"invalid date: {value}") from None
    return (day + dt.timedelta(days=1 if end_of_day else 0)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def capped(value: int | None, maximum: int, default: int) -> int:
    chosen = default if value is None else value
    if chosen < 1:
        raise Fail("the number must be at least 1")
    return min(chosen, maximum)


def valid(value: str, pattern: re.Pattern, label: str) -> str:
    if not pattern.fullmatch(value):
        raise Fail(f"invalid {label}")
    return value


def folder_ref(value: str) -> str:
    """A well-known folder name or an id from `folders`."""
    if value.lower() in WELL_KNOWN:
        return value.lower()
    return valid(
        value,
        ID_RE,
        "folder (use inbox, sentitems, drafts, archive, deleteditems, junkemail, or an id from `folders`)",
    )


def quote_id(value: str) -> str:
    return urllib.parse.quote(value, safe="")


# --- Commands ------------------------------------------------------------------------------------
def cmd_whoami(graph: Graph, args) -> dict:
    me = graph.get("/me", {"$select": "displayName,mail,userPrincipalName"})
    return {k: me.get(k) for k in ("displayName", "mail", "userPrincipalName")}


def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def shape_thread(
    conversation: str, messages: list[dict], mine: set[str], sent_id: str | None
) -> dict:
    """Who wrote last in a conversation, from the headers only (no subject, preview or body)."""
    rows = []
    for m in messages:
        address = (sender_address(m) or "").lower()
        rows.append(
            {
                "date": m.get("sentDateTime") or m.get("receivedDateTime") or "",
                "from": person(m.get("from")),
                "from_me": address in mine
                or bool(sent_id and m.get("parentFolderId") == sent_id),
                "is_draft": bool(m.get("isDraft")),
                "modified": m.get("lastModifiedDateTime") or "",
                "web_link": outlook_link(m),
            }
        )
    sent = sorted((r for r in rows if not r["is_draft"]), key=lambda r: r["date"])
    drafts = [r for r in rows if r["is_draft"]]
    last = sent[-1] if sent else None
    mine_sent = [r for r in sent if r["from_me"]]
    theirs = [r for r in sent if not r["from_me"]]
    result = {
        "conversation_id": conversation,
        "state": "unknown",
        "messages": len(sent),
        "my_last_reply": mine_sent[-1]["date"] if mine_sent else None,
        "their_last": theirs[-1]["date"] if theirs else None,
        "draft_saved": any(
            d["modified"] > (last["date"] if last else "")
            or d["date"] > (last["date"] if last else "")
            for d in drafts
        ),
    }
    if last:
        result["state"] = "replied" if last["from_me"] else "reply_pending"
        try:
            when = dt.datetime.strptime(last["date"][:19], "%Y-%m-%dT%H:%M:%S").replace(
                tzinfo=dt.UTC
            )
            days = (now_utc() - when).days
        except ValueError:
            days = None
        result["last"] = {
            "date": last["date"],
            "from": last["from"],
            "from_me": last["from_me"],
            "web_link": last["web_link"],
        }
        result["days_since_last"] = days
    return result


def cmd_thread(graph: Graph, args) -> dict:
    """For each conversation id (from `conversation_id` in list, search and flagged): did I reply, or is a reply pending?
    The state is decided by the newest message that is not a draft: from me means replied, from anyone else means a reply
    is pending. One request for who you are, one for the Sent Items folder and one per conversation."""
    if len(args.conversations) > THREAD_LIMIT:
        raise Fail(f"at most {THREAD_LIMIT} conversations in one run")
    ids = [valid(c, ID_RE, "conversation id") for c in args.conversations]
    # The mailbox's own addresses only: otherMails are contact addresses, and a message from one of them
    # is a message to answer. Outgoing mail is also recognised by the Sent Items folder.
    me = graph.get("/me", {"$select": "mail,userPrincipalName"})
    mine = {str(a).lower() for a in (me.get("mail"), me.get("userPrincipalName")) if a}
    sent_id = graph.get("/me/mailFolders/sentitems", {"$select": "id"}).get("id")
    threads = []
    for conversation in ids:
        body = graph.get(
            "/me/messages",
            {
                "$filter": f"conversationId eq '{conversation}'",
                "$select": THREAD_SELECT,
                "$top": 50,
            },
        )
        thread = shape_thread(conversation, body.get("value", []), mine, sent_id)
        if body.get(
            "@odata.nextLink"
        ):  # more than one page: the newest message may not be in it
            thread.update(state="unknown", incomplete=True)
        threads.append(thread)
    return {
        "threads": threads,
        "note": "the newest message that is not a draft decides: from you means replied, from anyone else means reply_pending; "
        "a conversation of more than 50 messages is incomplete and its state unknown",
    }


def more_pages(body: dict) -> dict:
    """`incomplete` when Graph has another page: these lists are not paged, so the caller asks for a higher --limit."""
    if body.get("@odata.nextLink"):
        return {
            "incomplete": True,
            "more": "Graph has more; ask again with a higher --limit",
        }
    return {}


def cmd_folders(graph: Graph, args) -> dict:
    body = graph.get(
        "/me/mailFolders",
        {
            "$top": capped(args.limit, 100, 50),
            "$select": "id,displayName,totalItemCount,unreadItemCount,childFolderCount",
        },
    )
    return {
        "folders": [
            {
                "id": f.get("id"),
                "name": f.get("displayName"),
                "total": f.get("totalItemCount"),
                "unread": f.get("unreadItemCount"),
                "children": f.get("childFolderCount"),
            }
            for f in body.get("value", [])
        ],
        **more_pages(body),
        "note": "well-known names also work: inbox, sentitems, drafts, archive, deleteditems, junkemail",
    }


def cmd_list(graph: Graph, args) -> dict:
    folder = folder_ref(args.folder)
    clauses = [
        f"receivedDateTime ge {to_utc(args.since or '7d')}"
    ]  # first, because $orderby needs it first
    if args.until:
        clauses.append(f"receivedDateTime lt {to_utc(args.until, end_of_day=True)}")
    if args.unread:
        clauses.append("isRead eq false")
    if args.sender:
        clauses.append(
            f"from/emailAddress/address eq '{valid(args.sender, EMAIL_RE, 'sender address')}'"
        )
    params = {
        "$select": LIST_SELECT + (",bodyPreview" if args.preview else ""),
        "$expand": SENSITIVITY_EXPAND,
        "$orderby": "receivedDateTime desc",
        "$filter": " and ".join(clauses),
        "$top": capped(args.limit, 50, 25),
    }
    if args.cursor:
        kind, _, value = valid(args.cursor, CURSOR_RE, "cursor").partition(":")
        params["$" + kind] = value
    body = graph.get(f"/me/mailFolders/{quote_id(folder)}/messages", params)
    links = Links()
    return {
        "folder": folder,
        "messages": [
            shape_message(m, args.preview, links) for m in body.get("value", [])
        ],
        "links_hidden": links.count,
        "next_cursor": next_cursor(body),
    }


def cmd_flagged(graph: Graph, args) -> dict:
    # the date clause comes first and is always present: Graph refuses $orderby on receivedDateTime without it
    start = "2000-01-01T00:00:00Z" if args.all else to_utc(args.since or "90d")
    clauses = [f"receivedDateTime ge {start}", "flag/flagStatus eq 'flagged'"]
    params = {
        "$select": LIST_SELECT,
        "$expand": SENSITIVITY_EXPAND,
        "$filter": " and ".join(clauses),
        "$orderby": "receivedDateTime desc",
        "$top": capped(args.limit, 50, 25),
    }
    if args.cursor:
        kind, _, value = valid(args.cursor, CURSOR_RE, "cursor").partition(":")
        params["$" + kind] = value
    body = graph.get("/me/messages", params)
    today = dt.datetime.now(dt.UTC).strftime("%Y-%m-%d")
    links = Links()
    shaped = [shape_message(m, False, links) for m in body.get("value", [])]
    for item in shaped:
        item["overdue"] = bool(item.get("flag_due") and item["flag_due"] < today)
    if args.overdue:
        shaped = [m for m in shaped if m["overdue"]]
    return {
        "messages": shaped,
        "links_hidden": links.count,
        "next_cursor": next_cursor(body),
        "note": "messages marked for follow-up in every folder, newest first; --overdue filters this page only",
    }


def cmd_search(graph: Graph, args) -> dict:
    query = valid(
        args.query,
        SEARCH_RE,
        "search text (up to 300 characters, no double quotes or backslashes)",
    )
    path = "/me/messages"
    if args.folder:
        folder = folder_ref(args.folder)
        path = f"/me/mailFolders/{quote_id(folder)}/messages"
    params = {
        "$search": f'"{query}"',
        "$select": LIST_SELECT + (",bodyPreview" if args.preview else ""),
        "$expand": SENSITIVITY_EXPAND,
        "$top": capped(args.limit, 50, 20),
    }
    body = graph.get(path, params)
    links = Links()
    return {
        "messages": [
            shape_message(m, args.preview, links) for m in body.get("value", [])
        ],
        "links_hidden": links.count,
        "note": "search results come in relevance order; $search cannot be combined with date filters",
    }


def cmd_show(graph: Graph, args) -> dict:
    message_id = quote_id(valid(args.id, ID_RE, "message id"))
    select = "id,subject,from,toRecipients,ccRecipients,receivedDateTime,sentDateTime,isRead,hasAttachments,importance,conversationId,webLink,body"
    message = graph.get(
        f"/me/messages/{message_id}",
        {"$select": select, "$expand": SENSITIVITY_EXPAND},
        prefer='outlook.body-content-type="text"',
    )
    refuse_marked(message)
    body = message.get("body") or {}
    links = Links()
    shaped = shape_message(message, links=links)
    text = links.hide(
        body.get("content")
    )  # before clipping, so a link cut in half cannot leak
    return {
        **shaped,
        "to": [
            p for r in message.get("toRecipients", [])[:20] if (p := person(r, links))
        ],
        "cc": [
            p for r in message.get("ccRecipients", [])[:20] if (p := person(r, links))
        ],
        "sent": message.get("sentDateTime"),
        "conversation_id": message.get("conversationId"),
        "body_type": body.get("contentType"),
        "body": clip(text, BODY_LIMIT, args.full),
        "links_hidden": links.count,
    }


def cmd_attachments(graph: Graph, args) -> dict:
    message_id = quote_id(valid(args.id, ID_RE, "message id"))
    refuse_marked(
        graph.get(
            f"/me/messages/{message_id}",
            {"$select": "id", "$expand": SENSITIVITY_EXPAND},
        )
    )
    body = graph.get(
        f"/me/messages/{message_id}/attachments",
        {"$select": "id,name,contentType,size,isInline", "$top": 50},
    )
    return {
        "attachments": [
            {k: a.get(k) for k in ("id", "name", "contentType", "size", "isInline")}
            for a in body.get("value", [])
        ],
        **(
            {"incomplete": True, "more": "the message has more than 50 attachments"}
            if body.get("@odata.nextLink")
            else {}
        ),
        "note": "names and sizes only; attachment contents are never downloaded",
    }


# --- Calendar ------------------------------------------------------------------------------------
def zone(name: str) -> ZoneInfo:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        return ZoneInfo(
            valid(
                name, TZ_RE, "time zone (an IANA name such as America/New_York or UTC)"
            )
        )
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise Fail(
            f"unknown time zone: {name} (use an IANA name such as America/New_York or UTC)"
        ) from None


def local_day(value: str, tz: ZoneInfo) -> dt.date:
    """YYYY-MM-DD or `today` (in the chosen zone)."""
    if value.lower() == "today":
        return dt.datetime.now(tz).date()
    try:
        return dt.datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        raise Fail(f"invalid date (use YYYY-MM-DD or today): {value}") from None


def day_start_utc(day: dt.date, tz: ZoneInfo) -> str:
    return (
        dt.datetime(day.year, day.month, day.day, tzinfo=tz)
        .astimezone(dt.UTC)
        .strftime("%Y-%m-%dT%H:%M:%SZ")
    )


def graph_time(entry: dict | None, tz: ZoneInfo, all_day: bool) -> str | None:
    """Graph's {dateTime, timeZone} (asked for in UTC) -> an ISO time in the chosen zone; an all-day event stays a date."""
    value = (entry or {}).get("dateTime")
    if not value:
        return None
    try:
        moment = dt.datetime.fromisoformat(
            FRACTION_RE.sub(lambda m: "." + m.group(1)[:6].ljust(6, "0"), value)
        )
    except ValueError:
        return value
    if all_day:
        return moment.date().isoformat()
    return moment.replace(tzinfo=dt.UTC).astimezone(tz).isoformat(timespec="minutes")


def private_event(event: dict) -> bool:
    return event.get("sensitivity") not in (None, "normal")


def shape_event(
    event: dict, tz: ZoneInfo, preview: bool = False, links: Links | None = None
) -> dict:
    links = links or Links()
    all_day = bool(event.get("isAllDay"))
    shaped = {
        "id": event.get("id"),
        "start": graph_time(event.get("start"), tz, all_day),
        "end": graph_time(event.get("end"), tz, all_day),
        "all_day": all_day,
        "show_as": event.get("showAs"),
        "cancelled": event.get("isCancelled"),
        "type": event.get("type"),
        "sensitivity": event.get("sensitivity"),
        "my_response": (event.get("responseStatus") or {}).get("response"),
        "online_meeting": event.get("isOnlineMeeting"),
    }
    if private_event(
        event
    ):  # only the time and busy status of a private, personal or confidential event
        shaped.update(
            {
                "subject": "(hidden: marked " + str(event.get("sensitivity")) + ")",
                "location": None,
                "organizer": None,
            }
        )
        return shaped
    shaped.update(
        {
            "subject": links.hide(event.get("subject")),
            "location": links.hide((event.get("location") or {}).get("displayName"))
            or None,
            "organizer": person(event.get("organizer"), links),
        }
    )
    if preview:
        shaped["preview"] = clip(links.hide(event.get("bodyPreview")), PREVIEW_LIMIT)
    return shaped


def cmd_calendars(graph: Graph, args) -> dict:
    body = graph.get(
        "/me/calendars",
        {
            "$top": capped(args.limit, 50, 25),
            "$select": "id,name,isDefaultCalendar,canEdit",
        },
    )
    return {
        "calendars": [
            {
                "id": c.get("id"),
                "name": c.get("name"),
                "is_default": c.get("isDefaultCalendar"),
                "can_edit": c.get("canEdit"),
            }
            for c in body.get("value", [])
        ],
        **more_pages(body),
        "note": "events without --calendar come from the default calendar",
    }


def cmd_events(graph: Graph, args) -> dict:
    tz = zone(args.tz)
    first = local_day(args.start or "today", tz)
    if args.end and args.days:
        raise Fail("use --end or --days, not both")
    last = (
        local_day(args.end, tz)
        if args.end
        else first + dt.timedelta(days=capped(args.days, MAX_DAYS, 7) - 1)
    )
    if last < first:
        raise Fail("--end is before --start")
    if (last - first).days >= MAX_DAYS:
        raise Fail(f"at most {MAX_DAYS} days at a time")
    params = {
        "startDateTime": day_start_utc(first, tz),
        "endDateTime": day_start_utc(last + dt.timedelta(days=1), tz),
        "$select": EVENT_SELECT + (",bodyPreview" if args.preview else ""),
        "$orderby": "start/dateTime",
        "$top": capped(args.limit, 100, 50),
    }
    if args.cursor:
        kind, _, value = valid(args.cursor, CURSOR_RE, "cursor").partition(":")
        params["$" + kind] = value
    base = (
        "/me/calendar"
        if args.calendar is None
        else f"/me/calendars/{quote_id(valid(args.calendar, ID_RE, 'calendar id (from `calendars`)'))}"
    )
    body = graph.get(f"{base}/calendarView", params, prefer='outlook.timezone="UTC"')
    # Graph also returns an all-day event that only touches the window (its end date is the first day, or it starts
    # the day after): keep an all-day event only when its dates overlap the days asked for (the end date is exclusive).
    events = [
        e
        for e in body.get("value", [])
        if not e.get("isAllDay")
        or (
            graph_time(e.get("start"), tz, True) <= last.isoformat()
            and graph_time(e.get("end"), tz, True) > first.isoformat()
        )
    ]
    shown = (
        events
        if args.include_cancelled
        else [e for e in events if not e.get("isCancelled")]
    )
    links = Links()
    return {
        "calendar": args.calendar or "default",
        "from": first.isoformat(),
        "to": last.isoformat(),
        "time_zone": str(tz),
        "events": [shape_event(e, tz, args.preview, links) for e in shown],
        "cancelled_hidden": len(events) - len(shown),
        "links_hidden": links.count,
        "next_cursor": next_cursor(body),
        "note": "times are in the time zone above; an all-day event shows dates and its end date is the day after it ends; "
        "cancelled events are left out unless --include-cancelled (the limit counts them)",
    }


def cmd_event(graph: Graph, args) -> dict:
    tz = zone(args.tz)
    event_id = quote_id(valid(args.id, ID_RE, "event id"))
    select = EVENT_SELECT + ",attendees,body,seriesMasterId,recurrence"
    event = graph.get(
        f"/me/events/{event_id}",
        {"$select": select},
        prefer='outlook.timezone="UTC", outlook.body-content-type="text"',
    )
    if private_event(
        event
    ):  # checked on the answer that holds the body, before anything is returned
        raise Fail(
            f"That event is marked {event.get('sensitivity')}; not reading it. Ask the user to open it in Outlook."
        )
    body = event.get("body") or {}
    attendees = event.get("attendees") or []
    links = Links()
    shaped = shape_event(event, tz, links=links)
    text = links.hide(
        body.get("content")
    )  # before clipping, so a link cut in half cannot leak
    return {
        **shaped,
        "attendees": [
            {
                "name": links.hide((a.get("emailAddress") or {}).get("name")),
                "address": (a.get("emailAddress") or {}).get("address"),
                "type": a.get("type"),
                "response": (a.get("status") or {}).get("response"),
            }
            for a in attendees[:30]
        ],
        "attendee_count": len(attendees),
        # Graph gives `recurrence` only on the series master; an occurrence or exception (what `events` lists) has
        # its type and seriesMasterId instead
        "recurring": bool(event.get("recurrence"))
        or event.get("type") in ("occurrence", "exception", "seriesMaster"),
        "series_master_id": event.get("seriesMasterId"),
        "body_type": body.get("contentType"),
        "body": clip(text, BODY_LIMIT, args.full),
        "links_hidden": links.count,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="m365-read",
        description="Read-only access to your own mailbox and calendars (JSON output). Bodies only with `show` and `event`.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name: str, handler, help_text: str) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=help_text)
        sub.set_defaults(handler=handler)
        return sub

    add("whoami", cmd_whoami, "whose mailbox this is (checks the token works)")
    sub = add("folders", cmd_folders, "mail folders with counts")
    sub.add_argument("--limit", type=int, help="up to 100, default 50")
    sub = add("list", cmd_list, "message headers in a folder, newest first (no bodies)")
    sub.add_argument(
        "folder",
        help="inbox, sentitems, drafts, archive, deleteditems, junkemail, or an id from `folders`",
    )
    sub.add_argument(
        "--since", help="YYYY-MM-DD or a number of days like 7d (default 7d)"
    )
    sub.add_argument("--until", help="YYYY-MM-DD (that whole day is included)")
    sub.add_argument("--unread", action="store_true")
    sub.add_argument("--from", dest="sender", help="only mail from this address")
    sub.add_argument("--limit", type=int, help="up to 50, default 25")
    sub.add_argument("--cursor", help="next_cursor from the previous call")
    sub.add_argument(
        "--preview",
        action="store_true",
        help=f"add the first {PREVIEW_LIMIT} characters of each body",
    )
    sub = add(
        "flagged",
        cmd_flagged,
        "messages flagged for follow-up in any folder, newest first (no bodies)",
    )
    sub.add_argument(
        "--since", help="YYYY-MM-DD or a number of days like 7d (default 90d)"
    )
    sub.add_argument(
        "--all",
        action="store_true",
        help="every flagged message, however old (instead of --since)",
    )
    sub.add_argument(
        "--overdue",
        action="store_true",
        help="only flags whose due date has passed (applied to the page returned)",
    )
    sub.add_argument("--limit", type=int, help="up to 50, default 25")
    sub.add_argument("--cursor", help="next_cursor from the previous call")
    sub = add(
        "search",
        cmd_search,
        "search all mail or one folder (KQL: from:alice subject:interlock)",
    )
    sub.add_argument("query")
    sub.add_argument("--folder")
    sub.add_argument("--limit", type=int, help="up to 50, default 20")
    sub.add_argument("--preview", action="store_true")
    sub = add(
        "show",
        cmd_show,
        "one message in full, as plain text (the only command that returns a body)",
    )
    sub.add_argument("id")
    sub.add_argument(
        "--full",
        action="store_true",
        help=f"do not cut the body at {BODY_LIMIT} characters",
    )
    sub = add(
        "thread",
        cmd_thread,
        f"did you reply? the state of up to {THREAD_LIMIT} conversations (ids from conversation_id), from headers only",
    )
    sub.add_argument("conversations", nargs="+", metavar="CONVERSATION_ID")
    sub = add(
        "attachments",
        cmd_attachments,
        "attachment names and sizes of one message (never contents)",
    )
    sub.add_argument("id")
    sub = add(
        "calendars",
        cmd_calendars,
        "your calendars (events come from the default one unless --calendar is given)",
    )
    sub.add_argument("--limit", type=int, help="up to 50, default 25")
    sub = add(
        "events",
        cmd_events,
        "events in a date range, in time order, repeating meetings expanded (no bodies)",
    )
    sub.add_argument("--start", help="YYYY-MM-DD or today (default today)")
    sub.add_argument(
        "--end",
        help="YYYY-MM-DD, that whole day is included (default: 7 days from --start)",
    )
    sub.add_argument(
        "--days",
        type=int,
        help=f"number of days from --start, up to {MAX_DAYS} (instead of --end)",
    )
    sub.add_argument(
        "--calendar", help="an id from `calendars` (default: the default calendar)"
    )
    sub.add_argument(
        "--tz",
        default=DEFAULT_TZ,
        help=f"IANA time zone for days and times (default {DEFAULT_TZ})",
    )
    sub.add_argument("--limit", type=int, help="up to 100, default 50")
    sub.add_argument("--cursor", help="next_cursor from the previous call")
    sub.add_argument(
        "--preview",
        action="store_true",
        help=f"add the first {PREVIEW_LIMIT} characters of each body",
    )
    sub.add_argument(
        "--include-cancelled",
        action="store_true",
        help="also show cancelled events (left out by default)",
    )
    sub = add(
        "event",
        cmd_event,
        "one event in full, as plain text (the only command that returns an event body or attendees)",
    )
    sub.add_argument("id")
    sub.add_argument(
        "--tz",
        default=DEFAULT_TZ,
        help=f"IANA time zone for times (default {DEFAULT_TZ})",
    )
    sub.add_argument(
        "--full",
        action="store_true",
        help=f"do not cut the body at {BODY_LIMIT} characters",
    )
    return parser


def main(
    argv: list[str] | None = None, env: dict[str, str] | None = None, sleep=time.sleep
) -> int:
    args = build_parser().parse_args(argv)
    environment = dict(os.environ if env is None else env)
    try:
        graph = Graph(load_token(environment), graph_base(environment), sleep=sleep)
        print(json.dumps(args.handler(graph, args), indent=2, ensure_ascii=False))
    except Fail as err:
        print(f"m365-read: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
