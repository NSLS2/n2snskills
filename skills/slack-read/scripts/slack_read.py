#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["pypdf==7.2.0"]
# ///
"""Read-only Slack helper.

It calls only an allowlist of read methods, with the user's own Slack token, which the NSLS-II Assistant's Slack
connection keeps in ${N2SN_CREDS_DIR:-$XDG_RUNTIME_DIR/nsls2/creds}/slack/token (mounted read-only into the
session). The token is either an organisation-wide one (Enterprise Grid: `auth.test` gives `enterprise_id`, and no
`team_id`) or one workspace's; it must belong to the site's organisation (SLACK_ENTERPRISE_ID) or workspace
(SLACK_TEAM_ID) in `_site/nsls2.env`, and what it can read is what the token allows. Slack requires `team_id` on some
methods for an organisation-wide token and ignores it for a workspace token, so it is always sent: SLACK_TEAM_ID, or
--team. It never writes to Slack, never prints the token, skips the channels in SLACK_DENYLIST and keeps direct messages
out unless asked (--allow-dm, only for a conversation the user named). pypdf checks a PDF for restricted markings before
it is saved.

The site file and the token file come from the shared library in skills/_lib. Output is JSON.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import io
import json
import os
import re
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "_lib"))
import n2sn_skills as lib

SLACK_API = "https://slack.com/api"
LOOPBACK_API = re.compile(r"^http://127\.0\.0\.1:[0-9]{2,5}/api$")
TEAM_RE = re.compile(r"T[A-Z0-9]{6,20}")
ENTERPRISE_RE = re.compile(r"(?:E[A-Z0-9]{6,20})?")
DENYLIST_RE = re.compile(r"(?:[A-Za-z0-9._-]+(?:,[A-Za-z0-9._-]+)*)?")
RECONNECT = (
    "Open the NSLS-II Assistant's Connections page (/_assistant/connections) and press Connect for Slack, or "
    "Renew now if it is already connected."
)
CHANNEL_RE = re.compile(r"^[CDG][A-Z0-9]{6,20}$")
USER_RE = re.compile(r"^[UW][A-Z0-9]{6,20}$")
TS_RE = re.compile(r"^[0-9]{10}\.[0-9]{6}$")
FILE_RE = re.compile(r"^F[A-Z0-9]{6,20}$")  # a canvas or a list: both are files
USERGROUP_RE = re.compile(r"^S[A-Z0-9]{6,20}$")
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+$")
CURSOR_RE = re.compile(r"^[A-Za-z0-9=_%+/.-]{1,300}$")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,79}$")
TEXT_LIMIT = 1500
CANVAS_LIMIT = 6000
FILE_SIZE_LIMIT = 10_000_000
FILE_TYPES = {
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
    "text/plain",
    "application/pdf",
}
PDF_MAX_PAGES = (
    300  # a longer PDF is not saved: its text cannot be checked for markings
)
PDF_MAX_CHARS = 2_000_000
MARKING_RE = re.compile(
    r"\b(official use only|ouo|fouo|cui|controlled unclassified(?: information)?|sbu|sensitive but unclassified|"
    r"export[- ]controlled|itar|export administration regulations)\b",
    re.IGNORECASE,
)
ZERO_WIDTH = re.compile("[\u200b\u200c\u200d\u2060\u00ad\ufeff]")
FILES_DIR = "/tmp/opencode/slack-files"
READ_METHODS = frozenset(
    {
        "auth.test",
        "auth.teams.list",
        "bookmarks.list",
        "canvases.getContent",
        "conversations.history",
        "conversations.info",
        "conversations.list",
        "conversations.replies",
        "pins.list",
        "reactions.get",
        "search.messages",
        "slackLists.items.list",
        "usergroups.list",
        "users.info",
        "users.list",
        "users.lookupByEmail",
    }
)
MAX_RETRY_AFTER = 60
FILE_HOST = "https://files.slack.com/"
EXPIRED_ERRORS = {
    "token_expired",
    "invalid_auth",
    "not_authed",
    "token_revoked",
    "account_inactive",
}


class Fail(lib.Exit):
    """An error for the user (never contains the token)."""

    def __init__(self, message: str):
        super().__init__(1, message)


# --- Token and request ---------------------------------------------------------------------------
def load_token(env: dict[str, str]) -> str:
    path = lib.slack_token_file(env)
    if path.is_symlink() or not path.is_file():
        raise Fail(
            f"No Slack token at {path}. {RECONNECT} Do not try to sign in yourself."
        )
    token = lib.read_slack_token(path)
    if token is None:
        raise Fail(
            f"The Slack token file {path} does not hold a valid user token. {RECONNECT}"
        )
    return token


def api_base(env: dict[str, str]) -> str:
    base = env.get("SLACK_API_BASE", SLACK_API)
    if base != SLACK_API and not LOOPBACK_API.match(base):
        raise Fail(
            "SLACK_API_BASE must be https://slack.com/api (or http://127.0.0.1:PORT/api for tests)"
        )
    return base


def retry_after(header: str | None, default: int) -> int:
    """Seconds to wait before a retry. A wait longer than MAX_RETRY_AFTER (or a date) ends the command instead."""
    try:
        delay = default if header is None else int(header)
    except ValueError:
        delay = MAX_RETRY_AFTER + 1
    if delay > MAX_RETRY_AFTER:
        raise Fail(
            f"Slack asks to wait {header} before the next request; try again later."
        )
    return max(delay, 0)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


class Slack:
    """A read-only Slack client: GET requests, token in a header (never in a process argument)."""

    def __init__(self, token: str, api: str = SLACK_API, sleep=time.sleep):
        self._token, self._api, self._sleep = token, api, sleep

    def call(self, method: str, **params) -> dict:
        if method not in READ_METHODS:
            raise Fail(
                f"refusing {method}: not one of the read methods this skill calls"
            )
        query = urllib.parse.urlencode(
            {k: v for k, v in params.items() if v is not None}
        )
        request = urllib.request.Request(
            f"{self._api}/{method}?{query}",
            headers={"Authorization": f"Bearer {self._token}"},
        )
        for attempt in range(3):
            try:
                with _opener.open(request, timeout=30) as response:
                    body = json.loads(response.read(4_194_304))
            except urllib.error.HTTPError as err:
                if err.code in (429, 500, 502, 503, 504) and attempt < 2:
                    self._sleep(
                        retry_after(err.headers.get("Retry-After"), 3 * (attempt + 1))
                    )
                    continue
                raise Fail(f"Slack ({method}) answered HTTP {err.code}.") from None
            except (urllib.error.URLError, TimeoutError, OSError):
                if attempt < 2:
                    self._sleep(3 * (attempt + 1))
                    continue
                raise Fail(f"Request to Slack ({method}) failed.") from None
            except ValueError:
                raise Fail(
                    f"Slack ({method}) sent something that is not JSON."
                ) from None
            if body.get("ok"):
                return body
            error = str(body.get("error", "unknown_error"))
            if error == "ratelimited" and attempt < 2:
                self._sleep(5 * (attempt + 1))
                continue
            raise Fail(self._explain(method, error, body))
        raise Fail(f"Slack ({method}) did not answer.")

    def download(self, url: str, limit: int) -> tuple[bytes, str]:
        """Fetch one private file with the token in a header. Only Slack's file host (or the test server) is allowed, and no redirects."""
        if not (
            url.startswith(FILE_HOST)
            or (
                self._api != SLACK_API
                and url.startswith(self._api.rsplit("/api", 1)[0] + "/files/")
            )
        ):
            raise Fail(
                "Slack gave a file link on an unexpected host; not downloading it."
            )
        request = urllib.request.Request(
            url, headers={"Authorization": f"Bearer {self._token}"}
        )
        try:
            with _opener.open(request, timeout=30) as response:
                data, kind = (
                    response.read(limit + 1),
                    response.headers.get_content_type(),
                )
        except (urllib.error.URLError, TimeoutError, OSError):
            raise Fail("Downloading the file from Slack failed.") from None
        if kind == "text/html":
            raise Fail(
                f"Slack answered with a web page instead of the file: the token lacks the files:read scope. {RECONNECT}"
            )
        if len(data) > limit:
            raise Fail("The file is larger than the download limit.")
        return data, kind

    @staticmethod
    def _explain(method: str, error: str, body: dict) -> str:
        if error in EXPIRED_ERRORS:
            return f"Slack refused the token ({error}). {RECONNECT}"
        if error == "missing_scope":
            return (
                f"The token lacks a scope for {method} (needed: {body.get('needed', '?')}, has: {body.get('provided', '?')}). "
                f"Tell the user; do not look for another way to read it. Direct messages are left out of the connection on purpose; "
                f"after a change to the Slack app: {RECONNECT}"
            )
        if error == "team_access_not_granted":
            return (
                f"The token has no access to that workspace ({method}: team_access_not_granted): the NSLS-II Assistant's "
                "Slack app has not been added to it. Tell the user, an Org Admin has to add the app to the workspace; "
                "`workspaces` lists the ones it can reach."
            )
        if error == "ratelimited":
            return (
                f"Slack rate limit on {method}; wait a minute and ask for fewer items."
            )
        return f"Slack error from {method}: {error}"


# --- Deny list, direct messages ------------------------------------------------------------------
def load_denylist(site: lib.SiteFile) -> set[str]:
    """SLACK_DENYLIST: channel IDs or names (no #), comma separated, that are never read or shown."""
    return {
        entry for entry in site.get("SLACK_DENYLIST", DENYLIST_RE).split(",") if entry
    }


def check_token(slack: Slack, site: lib.SiteFile) -> dict:
    """The token must be for the site's organisation (SLACK_ENTERPRISE_ID; an organisation-wide token has no team_id)
    or for the site's workspace (SLACK_TEAM_ID). Returns what auth.test said."""
    team, enterprise = (
        site.get("SLACK_TEAM_ID", TEAM_RE),
        site.get("SLACK_ENTERPRISE_ID", ENTERPRISE_RE),
    )
    me = slack.call("auth.test")
    if not (
        (enterprise and me.get("enterprise_id") == enterprise)
        or me.get("team_id") == team
    ):
        raise Fail(
            f"This token is for Slack {me.get('team') or me.get('enterprise_id') or 'another workspace'}, "
            f"not the NSLS-II one; not using it. {RECONNECT}"
        )
    return me


def is_denied(deny: set[str], channel_id: str | None, name: str | None) -> bool:
    return bool((channel_id and channel_id in deny) or (name and name in deny))


def guard(slack: Slack, deny: set[str], channel: str, allow_dm: bool) -> None:
    """Refuse a deny-listed channel, and a direct message unless --allow-dm was given."""
    channel_info = slack.call("conversations.info", channel=channel).get("channel", {})
    if is_denied(deny, channel, channel_info.get("name")):
        raise Fail(
            f"Channel {channel} ({channel_info.get('name') or 'unnamed'}) is in the deny list; not reading it."
        )
    if (channel_info.get("is_im") or channel_info.get("is_mpim")) and not allow_dm:
        raise Fail(
            f"{channel} is a direct message. Read it only when the user has named that conversation: add --allow-dm."
        )


# --- Output shaping ------------------------------------------------------------------------------
def clip(text: str | None, full: bool) -> str:
    text = text or ""
    return text if full or len(text) <= TEXT_LIMIT else text[:TEXT_LIMIT] + " [...]"


def iso(ts: str | None) -> str | None:
    return (
        dt.datetime.fromtimestamp(int(float(ts)), dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        if ts
        else None
    )


def shape_messages(body: dict, full: bool) -> dict:
    return {
        "messages": [
            {
                "ts": m.get("ts"),
                "date": iso(m.get("ts")),
                "user": m.get("user"),
                "bot_id": m.get("bot_id"),
                "subtype": m.get("subtype"),
                "text": clip(m.get("text"), full),
                "thread_ts": m.get("thread_ts"),
                "reply_count": m.get("reply_count"),
                "files": [f.get("name") for f in m.get("files", [])],
                "reactions": [
                    {"name": r.get("name"), "count": r.get("count")}
                    for r in m.get("reactions", [])
                ],
            }
            for m in body.get("messages", [])
        ],
        "has_more": bool(body.get("has_more")),
        "next_cursor": body.get("response_metadata", {}).get("next_cursor") or None,
    }


def user_name_map(slack: Slack, ids) -> dict[str, str]:
    """Look up each distinct user once (at most 40)."""
    names: dict[str, str] = {}
    for user_id in sorted({i for i in ids if i})[:40]:
        if USER_RE.match(user_id):
            user = slack.call("users.info", user=user_id).get("user", {})
            names[user_id] = user.get("real_name") or user.get("name") or user_id
    return names


def add_user_names(slack: Slack, shaped: dict) -> dict:
    return {
        **shaped,
        "user_names": user_name_map(
            slack, (m["user"] for m in shaped["messages"] if m.get("user"))
        ),
    }


def shape_user(user: dict) -> dict:
    profile = user.get("profile", {})
    return {
        "id": user.get("id"),
        "name": user.get("name"),
        "real_name": user.get("real_name"),
        "deleted": user.get("deleted"),
        "is_bot": user.get("is_bot"),
        "tz": user.get("tz"),
        "title": profile.get("title"),
        "display_name": profile.get("display_name"),
        "email": profile.get("email"),
        "status": profile.get("status_text"),
    }


def to_epoch(value: str) -> str:
    """YYYY-MM-DD or epoch seconds -> epoch seconds."""
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            return str(
                int(
                    dt.datetime.strptime(value, "%Y-%m-%d")
                    .replace(tzinfo=dt.UTC)
                    .timestamp()
                )
            )
        except ValueError:
            raise Fail(f"invalid date: {value}") from None
    if re.fullmatch(r"[0-9]{9,10}(\.[0-9]+)?", value):
        return value
    raise Fail(f"invalid date (use YYYY-MM-DD or epoch seconds): {value}")


def capped(value: int | None, maximum: int, default: int) -> int:
    chosen = default if value is None else value
    if chosen < 1:
        raise Fail("the number must be at least 1")
    return min(chosen, maximum)


def valid(value: str, pattern: re.Pattern, label: str) -> str:
    if not pattern.fullmatch(value):
        raise Fail(f"invalid {label}: {value}")
    return value


# --- Commands ------------------------------------------------------------------------------------
def cmd_auth_test(slack: Slack, deny: set[str], args) -> dict:
    return {
        k: args.me.get(k)
        for k in (
            "ok",
            "team",
            "team_id",
            "enterprise_id",
            "is_enterprise_install",
            "user",
            "user_id",
            "url",
        )
    }


def cmd_workspaces(slack: Slack, deny: set[str], args) -> dict:
    """The workspaces an organisation-wide token can reach (empty for a token of one workspace)."""
    body = slack.call(
        "auth.teams.list", limit=capped(args.limit, 1000, 100), cursor=args.cursor
    )
    return {
        "workspaces": [
            {"id": t.get("id"), "name": t.get("name")} for t in body.get("teams", [])
        ],
        "next_cursor": body.get("response_metadata", {}).get("next_cursor") or None,
    }


def cmd_channels(slack: Slack, deny: set[str], args) -> dict:
    types = args.types or "public_channel,private_channel"
    for kind in types.split(","):
        if kind in ("mpim", "im"):
            if not args.allow_dm:
                raise Fail(
                    f"type {kind} lists direct messages: add --allow-dm only if the user asked for them"
                )
        elif kind not in ("public_channel", "private_channel"):
            raise Fail(f"invalid type: {kind}")
    body = slack.call(
        "conversations.list",
        types=types,
        exclude_archived="true",
        limit=capped(args.limit, 1000, 100),
        cursor=args.cursor,
        team_id=args.team,
    )
    return {
        "channels": [
            {
                k: c.get(k)
                for k in (
                    "id",
                    "name",
                    "is_private",
                    "is_im",
                    "is_mpim",
                    "user",
                    "num_members",
                )
            }
            | {
                "topic": c.get("topic", {}).get("value", ""),
                "purpose": c.get("purpose", {}).get("value", ""),
            }
            for c in body.get("channels", [])
            if not is_denied(deny, c.get("id"), c.get("name"))
        ],
        "next_cursor": body.get("response_metadata", {}).get("next_cursor") or None,
    }


def cmd_find_channel(slack: Slack, deny: set[str], args) -> dict:
    wanted = valid(args.name.lstrip("#"), NAME_RE, "channel name")
    matches, cursor = [], None
    for _ in range(10):
        body = slack.call(
            "conversations.list",
            types="public_channel,private_channel",
            exclude_archived="true",
            limit=1000,
            cursor=cursor,
            team_id=args.team,
        )
        for c in body.get("channels", []):
            name = c.get("name") or ""
            if (wanted in name if args.contains else name == wanted) and not is_denied(
                deny, c.get("id"), name
            ):
                matches.append(
                    {k: c.get(k) for k in ("id", "name", "is_private", "num_members")}
                )
        cursor = body.get("response_metadata", {}).get("next_cursor")
        if not cursor:
            break
    return {"matches": matches, "searched_all_pages": not cursor}


def cmd_channel_info(slack: Slack, deny: set[str], args) -> dict:
    channel = valid(args.channel, CHANNEL_RE, "channel ID")
    guard(slack, deny, channel, args.allow_dm)
    c = slack.call("conversations.info", channel=channel).get("channel", {})
    return {
        "channel": {
            k: c.get(k)
            for k in (
                "id",
                "name",
                "is_private",
                "is_im",
                "is_mpim",
                "is_archived",
                "created",
                "creator",
                "num_members",
            )
        }
        | {
            "topic": c.get("topic", {}).get("value"),
            "purpose": c.get("purpose", {}).get("value"),
        }
    }


def cmd_history(slack: Slack, deny: set[str], args) -> dict:
    channel = valid(args.channel, CHANNEL_RE, "channel ID")
    params = {
        "limit": capped(args.limit, 200, 50),
        "cursor": args.cursor,
        "oldest": to_epoch(args.oldest) if args.oldest else None,
        "latest": to_epoch(args.latest) if args.latest else None,
    }
    guard(slack, deny, channel, args.allow_dm)
    shaped = shape_messages(
        slack.call("conversations.history", channel=channel, **params), args.full
    )
    return add_user_names(slack, shaped) if args.names else shaped


def cmd_replies(slack: Slack, deny: set[str], args) -> dict:
    channel = valid(args.channel, CHANNEL_RE, "channel ID")
    params = {
        "ts": valid(args.thread_ts, TS_RE, "thread ts (like 1761234567.123456)"),
        "limit": capped(args.limit, 200, 50),
        "cursor": args.cursor,
    }
    guard(slack, deny, channel, args.allow_dm)
    shaped = shape_messages(
        slack.call("conversations.replies", channel=channel, **params), args.full
    )
    return add_user_names(slack, shaped) if args.names else shaped


def cmd_search(slack: Slack, deny: set[str], args) -> dict:
    if len(args.query) > 500:
        raise Fail("query too long")
    body = slack.call(
        "search.messages",
        query=args.query,
        count=capped(args.count, 50, 20),
        page=args.page,
        sort="timestamp",
        sort_dir="desc",
        team_id=args.team,
    )
    result = body.get("messages", {})
    matches = []
    for m in result.get("matches", []):
        channel = m.get("channel", {})
        if (channel.get("is_im") or channel.get("is_mpim")) and not args.allow_dm:
            continue
        if is_denied(deny, channel.get("id"), channel.get("name")):
            continue
        matches.append(
            {
                "channel": {
                    k: channel.get(k)
                    for k in ("id", "name", "is_private", "is_im", "is_mpim")
                },
                "user": m.get("user"),
                "username": m.get("username"),
                "ts": m.get("ts"),
                "date": iso(m.get("ts")),
                "text": clip(m.get("text"), args.full),
                "permalink": m.get("permalink"),
            }
        )
    return {
        "total": result.get("total"),
        "paging": result.get("paging"),
        "matches": matches,
    }


def cmd_canvas(slack: Slack, deny: set[str], args) -> dict:
    """A canvas as markdown. Canvases are not channels, so the channel deny list cannot be checked: read only one the user named."""
    canvas = valid(args.canvas_id, FILE_RE, "canvas ID (like F0123ABCD)")
    content = (
        slack.call(
            "canvases.getContent", canvas_id=canvas, content_type="markdown"
        ).get("content")
        or ""
    )
    cut = args.full or len(content) <= CANVAS_LIMIT
    return {
        "canvas_id": canvas,
        "markdown": content if cut else content[:CANVAS_LIMIT] + " [...]",
        "truncated": not cut,
    }


def shape_list_item(item: dict) -> dict:
    fields = [
        {
            "column_id": f.get("column_id"),
            "key": f.get("key"),
            "text": clip(
                str(f.get("text") if f.get("text") is not None else f.get("value", "")),
                False,
            ),
        }
        for f in item.get("fields", [])
    ]
    return {
        "id": item.get("id"),
        "created": iso(str(item["date_created"])) if item.get("date_created") else None,
        "created_by": item.get("created_by"),
        "fields": fields,
    }


def cmd_list_items(slack: Slack, deny: set[str], args) -> dict:
    """Items of a Slack List. Like canvases, lists are not channels: read only one the user named."""
    body = slack.call(
        "slackLists.items.list",
        list_id=valid(args.list_id, FILE_RE, "list ID (like F0123ABCD)"),
        limit=capped(args.limit, 200, 50),
        cursor=args.cursor,
    )
    return {
        "items": [shape_list_item(i) for i in body.get("items", [])],
        "next_cursor": body.get("response_metadata", {}).get("next_cursor") or None,
    }


def one_message(slack: Slack, channel: str, ts: str, thread_ts: str | None) -> dict:
    """The one message at ts. A reply in a thread needs the thread's ts as well."""
    if thread_ts:
        body = slack.call(
            "conversations.replies",
            channel=channel,
            ts=thread_ts,
            oldest=ts,
            latest=ts,
            inclusive="true",
            limit=1,
        )
    else:
        body = slack.call(
            "conversations.history",
            channel=channel,
            oldest=ts,
            latest=ts,
            inclusive="true",
            limit=1,
        )
    message = next((m for m in body.get("messages", []) if m.get("ts") == ts), None)
    if not message:
        raise Fail(
            f"No message with ts {ts} in {channel} (for a reply in a thread, add --thread-ts)."
        )
    return message


def safe_name(file_id: str, name: str | None) -> str:
    return f"{file_id}-{re.sub(r'[^A-Za-z0-9._-]', '_', name or 'file')[:80]}"


def markings(text: str) -> set[str]:
    return {
        m.group(0).lower()
        for m in MARKING_RE.finditer(re.sub(r"\s+", " ", ZERO_WIDTH.sub("", text)))
    }


def check_pdf(name: str | None, data: bytes) -> tuple[str | None, str | None]:
    """Look for restricted markings in a PDF's name, metadata and text. Returns (reason to refuse it, note for the user)."""
    if markings(re.sub(r"[_.\-]+", " ", name or "")):
        return (
            "the file name carries a restricted marking (OFFICIAL USE ONLY, CUI or export controlled); not saved",
            None,
        )
    import pypdf

    try:
        reader = pypdf.PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            return (
                "the PDF is encrypted, so it cannot be checked for restricted markings; not saved",
                None,
            )
        if len(reader.pages) > PDF_MAX_PAGES:
            return (
                f"the PDF has more than {PDF_MAX_PAGES} pages, so it cannot be checked for restricted markings; not saved",
                None,
            )
        texts, spent = [" ".join(str(v) for v in (reader.metadata or {}).values())], 0
        for page in reader.pages:
            texts.append(page.extract_text() or "")
            spent += len(texts[-1])
            if spent > PDF_MAX_CHARS:
                return (
                    "the PDF holds too much text to check for restricted markings; not saved",
                    None,
                )
    except Exception:  # noqa: BLE001 - pypdf raises many types on a damaged file
        return (
            "the PDF could not be read, so it cannot be checked for restricted markings; not saved",
            None,
        )
    if markings("\n".join(texts)):
        return (
            "the PDF looks restricted (OFFICIAL USE ONLY, CUI or export controlled); not saved",
            None,
        )
    if not spent:
        return (
            None,
            "the PDF has no text layer (a scan?), so it could not be checked for restricted markings",
        )
    return None, None


def private_directory(directory: Path) -> tuple[Path, int]:
    """Open (making it if needed) a directory that only this user can use, without following a link, under parents that
    no other user can change (owned by root or this user, and not writable by others unless sticky, like /tmp). Files are
    then created inside it through the returned descriptor, and the returned path keeps pointing at them."""
    directory = Path(os.path.realpath(directory.parent)) / directory.name
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    for parent in directory.parents:
        info = os.stat(parent)
        if info.st_uid not in (0, os.getuid()) or (
            info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX
        ):
            raise Fail(
                f"{parent} can be changed by another user; not saving attachments under it. "
                "Set SLACK_READ_FILES_DIR to a directory of yours."
            )
    try:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise Fail(
            f"{directory} is not a directory (or is a link); not saving there."
        ) from None
    info = os.fstat(fd)
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        os.close(fd)
        raise Fail(
            f"{directory} is not a private directory of yours (owner you, mode 0700); not saving there."
        )
    return directory, fd


def cmd_attachment(slack: Slack, deny: set[str], args) -> dict:
    """Download the files of one message to a temporary directory (images, plain text and PDFs, at most 10 MB each) and give their paths.
    A PDF is saved only if its text carries no restricted marking."""
    channel = valid(args.channel, CHANNEL_RE, "channel ID")
    ts = valid(args.ts, TS_RE, "message ts (like 1761234567.123456)")
    thread_ts = (
        valid(args.thread_ts, TS_RE, "thread ts (like 1761234567.123456)")
        if args.thread_ts
        else None
    )
    guard(slack, deny, channel, args.allow_dm)
    directory = Path(os.environ.get("SLACK_READ_FILES_DIR") or FILES_DIR)
    directory, directory_fd = private_directory(directory)
    saved, skipped = [], []
    for f in one_message(slack, channel, ts, thread_ts).get("files", []):
        file_id, name, kind, size = (
            f.get("id") or "",
            f.get("name"),
            f.get("mimetype"),
            f.get("size") or 0,
        )
        url = f.get("url_private_download") or f.get("url_private")
        reason = (
            "the file id is not valid"
            if not FILE_RE.match(file_id)
            else "Slack gave no download link (hidden or external file)"
            if not url
            else f"type {kind} is not an image, plain text or PDF"
            if kind not in FILE_TYPES
            else f"larger than {FILE_SIZE_LIMIT // 1_000_000} MB"
            if size > FILE_SIZE_LIMIT
            else None
        )
        if reason:
            skipped.append({"name": name, "reason": reason})
            continue
        data, _ = slack.download(url, FILE_SIZE_LIMIT)
        note = None
        if kind == "application/pdf":
            refused, note = check_pdf(name, data)
            if refused:
                skipped.append({"name": name, "reason": refused})
                continue
        filename = safe_name(file_id, name)
        with contextlib.suppress(FileNotFoundError):
            os.unlink(filename, dir_fd=directory_fd)
        descriptor = os.open(
            filename,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=directory_fd,
        )
        path = directory / filename
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
        saved.append(
            {"name": name, "mimetype": kind, "bytes": len(data), "path": str(path)}
            | ({"note": note} if note else {})
        )
    os.close(directory_fd)
    return {"saved": saved, "skipped": skipped}


def cmd_usergroup(slack: Slack, deny: set[str], args) -> dict:
    wanted = (
        valid(args.usergroup_id, USERGROUP_RE, "user group ID (like S0123ABCD)")
        if args.usergroup_id
        else None
    )
    body = slack.call(
        "usergroups.list",
        include_users="true" if args.members else "false",
        include_disabled="false",
        team_id=args.team,
    )
    groups = [
        {
            "id": g.get("id"),
            "handle": g.get("handle"),
            "name": g.get("name"),
            "description": g.get("description"),
            "user_count": g.get("user_count"),
        }
        | ({"users": (g.get("users") or [])[:100]} if args.members else {})
        for g in body.get("usergroups", [])
        if wanted in (None, g.get("id"))
    ]
    if wanted and not groups:
        raise Fail(f"No user group {wanted} (or it is disabled).")
    return {"usergroups": groups}


def cmd_pins(slack: Slack, deny: set[str], args) -> dict:
    channel = valid(args.channel, CHANNEL_RE, "channel ID")
    guard(slack, deny, channel, args.allow_dm)
    items = []
    for item in slack.call("pins.list", channel=channel).get("items", []):
        m = item.get("message") or {}
        items.append(
            {
                "type": item.get("type"),
                "pinned_by": item.get("created_by"),
                "pinned": iso(str(item["created"])) if item.get("created") else None,
                "ts": m.get("ts"),
                "date": iso(m.get("ts")),
                "user": m.get("user"),
                "text": clip(m.get("text"), args.full),
                "files": [f.get("name") for f in (m.get("files") or [])],
                "permalink": m.get("permalink"),
            }
        )
    return {"items": items}


def cmd_bookmarks(slack: Slack, deny: set[str], args) -> dict:
    channel = valid(args.channel, CHANNEL_RE, "channel ID")
    guard(slack, deny, channel, args.allow_dm)
    return {
        "bookmarks": [
            {
                "id": b.get("id"),
                "title": b.get("title"),
                "link": b.get("link"),
                "type": b.get("type"),
                "emoji": b.get("emoji"),
                "created": iso(str(b["date_created"]))
                if b.get("date_created")
                else None,
            }
            for b in slack.call("bookmarks.list", channel_id=channel).get(
                "bookmarks", []
            )
        ]
    }


def cmd_reactions(slack: Slack, deny: set[str], args) -> dict:
    """Who reacted to one message, and with what."""
    channel = valid(args.channel, CHANNEL_RE, "channel ID")
    ts = valid(args.ts, TS_RE, "message ts (like 1761234567.123456)")
    guard(slack, deny, channel, args.allow_dm)
    message = slack.call(
        "reactions.get", channel=channel, timestamp=ts, full="true"
    ).get("message", {})
    reactions = [
        {
            "name": r.get("name"),
            "count": r.get("count"),
            "users": (r.get("users") or [])[:100],
        }
        for r in message.get("reactions", [])
    ]
    shaped = {"ts": ts, "reactions": reactions}
    if args.names:
        shaped["user_names"] = user_name_map(
            slack, (u for r in reactions for u in r["users"])
        )
    return shaped


def cmd_user(slack: Slack, deny: set[str], args) -> dict:
    return {
        "user": shape_user(
            slack.call("users.info", user=valid(args.user_id, USER_RE, "user ID")).get(
                "user", {}
            )
        )
    }


def cmd_user_by_email(slack: Slack, deny: set[str], args) -> dict:
    return {
        "user": shape_user(
            slack.call(
                "users.lookupByEmail",
                email=valid(args.email, EMAIL_RE, "e-mail address"),
            ).get("user", {})
        )
    }


def cmd_users(slack: Slack, deny: set[str], args) -> dict:
    body = slack.call(
        "users.list",
        limit=capped(args.limit, 200, 100),
        cursor=args.cursor,
        team_id=args.team,
    )
    return {
        "users": [
            {
                "id": u.get("id"),
                "name": u.get("name"),
                "real_name": u.get("real_name"),
                "title": u.get("profile", {}).get("title"),
                "email": u.get("profile", {}).get("email"),
            }
            for u in body.get("members", [])
            if not u.get("deleted") and (args.include_bots or not u.get("is_bot"))
        ],
        "next_cursor": body.get("response_metadata", {}).get("next_cursor") or None,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="slack-read",
        description="Read-only Slack access (JSON output). Direct messages need --allow-dm.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name: str, handler, help_text: str) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=help_text)
        sub.set_defaults(handler=handler)
        return sub

    def paging(sub, limit_help: str = "items to return") -> None:
        sub.add_argument("--limit", type=int, help=limit_help)
        sub.add_argument(
            "--cursor",
            type=lambda v: valid(v, CURSOR_RE, "cursor"),
            help="next_cursor from the previous call",
        )

    def team(sub) -> None:
        sub.add_argument(
            "--team",
            type=lambda v: valid(v, TEAM_RE, "workspace ID (like T0123ABCD)"),
            help="workspace ID (default: SLACK_TEAM_ID of the site file); see workspaces",
        )

    add(
        "auth-test", cmd_auth_test, "who the token is, which workspace and organisation"
    )
    sub = add(
        "workspaces",
        cmd_workspaces,
        "the workspaces an organisation-wide token can reach",
    )
    paging(sub, "up to 1000, default 100")
    sub = add("channels", cmd_channels, "list channels")
    team(sub)
    paging(sub, "up to 1000, default 100")
    sub.add_argument(
        "--types",
        help="public_channel,private_channel (default); mpim and im need --allow-dm",
    )
    sub.add_argument("--allow-dm", action="store_true")
    sub = add(
        "find-channel",
        cmd_find_channel,
        "find a public or private channel by name (returns its ID)",
    )
    team(sub)
    sub.add_argument("name")
    sub.add_argument("--contains", action="store_true", help="match part of the name")
    sub = add("channel-info", cmd_channel_info, "topic, purpose, member count")
    sub.add_argument("channel")
    sub.add_argument("--allow-dm", action="store_true")
    for name, text in (
        ("history", "messages in a channel"),
        ("replies", "messages in a thread"),
    ):
        sub = add(name, cmd_history if name == "history" else cmd_replies, text)
        sub.add_argument("channel")
        if name == "replies":
            sub.add_argument("thread_ts")
        else:
            sub.add_argument("--oldest", help="YYYY-MM-DD or epoch seconds")
            sub.add_argument("--latest", help="YYYY-MM-DD or epoch seconds")
        paging(sub, "up to 200, default 50")
        sub.add_argument(
            "--names", action="store_true", help="add real names for the users"
        )
        sub.add_argument(
            "--full",
            action="store_true",
            help=f"do not cut messages at {TEXT_LIMIT} characters",
        )
        sub.add_argument("--allow-dm", action="store_true")
    sub = add(
        "search",
        cmd_search,
        "search messages (Slack syntax: in:#chan from:@user after:2026-01-01)",
    )
    team(sub)
    sub.add_argument("query")
    sub.add_argument("--count", type=int, help="up to 50, default 20")
    sub.add_argument("--page", type=int)
    sub.add_argument("--full", action="store_true")
    sub.add_argument("--allow-dm", action="store_true")
    sub = add(
        "canvas",
        cmd_canvas,
        "a canvas as markdown (an ID like F0123ABCD, from a canvas link)",
    )
    sub.add_argument("canvas_id")
    sub.add_argument(
        "--full",
        action="store_true",
        help=f"do not cut the canvas at {CANVAS_LIMIT} characters",
    )
    sub = add(
        "list-items",
        cmd_list_items,
        "the items of a Slack List (an ID like F0123ABCD, from a list link)",
    )
    sub.add_argument("list_id")
    paging(sub, "up to 200, default 50")
    sub = add(
        "attachment",
        cmd_attachment,
        "download the images, text files and PDFs of one message to /tmp/opencode/slack-files (paths are printed; a PDF with a restricted marking is not saved)",
    )
    sub.add_argument("channel")
    sub.add_argument("ts", help="the message's ts (like 1761234567.123456)")
    sub.add_argument(
        "--thread-ts", help="the thread's ts, if the message is a reply in a thread"
    )
    sub.add_argument("--allow-dm", action="store_true")
    sub = add(
        "usergroup",
        cmd_usergroup,
        "a user group's handle and name from its ID (a <!subteam^S...> mention), or all groups",
    )
    team(sub)
    sub.add_argument("usergroup_id", nargs="?")
    sub.add_argument(
        "--members", action="store_true", help="add the member user IDs (at most 100)"
    )
    sub = add("pins", cmd_pins, "pinned messages of a channel")
    sub.add_argument("channel")
    sub.add_argument("--full", action="store_true")
    sub.add_argument("--allow-dm", action="store_true")
    sub = add("bookmarks", cmd_bookmarks, "bookmarks (links) of a channel")
    sub.add_argument("channel")
    sub.add_argument("--allow-dm", action="store_true")
    sub = add("reactions", cmd_reactions, "who reacted to one message and with what")
    sub.add_argument("channel")
    sub.add_argument("ts", help="the message's ts (like 1761234567.123456)")
    sub.add_argument(
        "--names", action="store_true", help="add real names for the users"
    )
    sub.add_argument("--allow-dm", action="store_true")
    sub = add("user", cmd_user, "name, title, e-mail, time zone")
    sub.add_argument("user_id")
    sub = add("user-by-email", cmd_user_by_email, "look a person up by e-mail")
    sub.add_argument("email")
    sub = add("users", cmd_users, "list people")
    team(sub)
    paging(sub, "up to 200, default 100")
    sub.add_argument("--include-bots", action="store_true")
    return parser


def main(
    argv: list[str] | None = None,
    env: dict[str, str] | None = None,
    sleep=time.sleep,
    site_file: Path | None = None,
) -> int:
    """Run one command and return the exit code. `env`, `sleep` and `site_file` are for the tests only."""
    environment = dict(os.environ if env is None else env)
    try:
        args = build_parser().parse_args(argv)
        site = lib.SiteFile(site_file)
        deny = load_denylist(site)
        slack = Slack(load_token(environment), api_base(environment), sleep=sleep)
        args.me = check_token(slack, site)
        if hasattr(args, "team"):
            args.team = args.team or site.get("SLACK_TEAM_ID", TEAM_RE)
        print(json.dumps(args.handler(slack, deny, args), indent=2, ensure_ascii=False))
    except lib.Exit as exc:
        if exc.message:
            print(exc.message, file=sys.stderr)
        return exc.code
    return 0


if __name__ == "__main__":
    sys.exit(main())
