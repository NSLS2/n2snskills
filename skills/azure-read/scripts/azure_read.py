#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Read-only Azure helper: GET requests to Azure Resource Manager, Log Analytics and Microsoft Graph through the
NSLS-II read-only gateway, which checks the user's Entra token and reads as an app with Reader on one subscription.

The site file, the token and the HTTP requests come from the shared library in skills/_lib (see its docstring for
what it guarantees). This script adds the Azure part: the approved paths (identical to the gateway's rules), the
commands, paging, retries, masking of secret-looking text and JSON output. Only GET is ever sent; a Log Analytics
query goes in the query string.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "_lib"))
import n2sn_skills as lib

GUID = r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}"
# The only paths a request may use, matched without regard to case as HAProxy's `path_reg -i` does. The gateway's
# three access rules for this skill (named in the site notes) hold the same lists: change both together.
ARM_ALLOWED = [
    re.compile(
        r"/subscriptions(/[0-9a-f-]{36}(?!.*(\.\.|%2e|%2f|%5c))(/.*)?)?", re.IGNORECASE
    )
]
LOGS_ALLOWED = [re.compile(rf"/v1/workspaces/{GUID}/query", re.IGNORECASE)]
GRAPH_ALLOWED = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"/v1\.0/users/[^/%]+",
        r"/v1\.0/users/[^/%]+/(manager|transitiveMemberOf)",
        r"/v1\.0/groups",
        r"/v1\.0/groups/[^/%]+",
        r"/v1\.0/groups/[^/%]+/(members|transitiveMembers)",
    )
]
ARM_HOST = "management.azure.com"
GRAPH_HOST = "graph.microsoft.com"

GUID_RE = re.compile(GUID, re.IGNORECASE)
LOCATION_RE = re.compile(r"[a-z0-9]{2,40}")
GROUP_RE = re.compile(r"[-\w.()]{1,90}")
TYPE_RE = re.compile(r"[A-Za-z0-9.]{1,100}(/[A-Za-z0-9.]{1,100}){1,4}")
WORKSPACE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{2,62}")
UPN_RE = re.compile(r"[A-Za-z0-9._+'-]{1,113}@[A-Za-z0-9.-]{1,200}")
DISPLAY_NAME_RE = re.compile(r"[^\x00-\x1f\x7f]{1,256}")
API_VERSION_RE = re.compile(r"\d{4}-\d{2}-\d{2}(-preview)?")
PARAM_RE = re.compile(r"(\$?[A-Za-z][A-Za-z0-9_-]{0,40})=([^\x00-\x1f\x7f]{0,2000})")
# A Log Analytics time span: an ISO 8601 duration (P1D, PT6H) or start/end in RFC 3339
TIMESPAN_RE = re.compile(
    r"P(?=\d|T\d)(\d+D)?(T(?=\d)(\d+H)?(\d+M)?(\d+S)?)?"
    r"|\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d)?Z/\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d)?Z"
)

API = {  # ARM API versions, one per resource provider
    "subscription": "2022-12-01",
    "resources": "2021-04-01",
    "cognitive": "2024-10-01",
    "authorization": "2022-04-01",
    "insights": "2015-04-01",
    "workspaces": "2022-10-01",
}
MAX_REQUESTS = 30  # per command, retries and pages included
RETRY_BUDGET = 30.0  # seconds of waiting before retries, all attempts together
RETRIES = 2  # per request
RETRY_CODES = frozenset({429, 500, 502, 503, 504})
DEFAULT_PAGES, MAX_PAGES = 5, 20
DEFAULT_ROWS, MAX_ROWS = 100, 1000
MAX_QUERY = 8000  # characters of the encoded query string; HAProxy's buffer limits the whole request line
MAX_SINCE_NS = 90 * lib.UNIT_NS["d"]  # the activity log keeps 90 days
ERROR_TEXT = 2000  # characters of an error message printed

# --- Masking ---------------------------------------------------------------------------------------------------
# Reader cannot list keys or secrets, but tags, resource properties, log rows and error messages are free text and
# can hold one. These patterns are a convenience, not a guarantee.
_KEY_BEGIN = r"-----BEGIN [A-Z ]*(?:PRIVATE|SECRET) KEY(?: BLOCK)?-----"
_KEY_END = r"-----END [A-Z ]*(?:PRIVATE|SECRET) KEY(?: BLOCK)?-----"
_WORDS = r"password|passwd|pwd|secret|client_?secret|api[_-]?key|access_?token|refresh_?token|id_token"
# A value: double-quoted with escapes, single-quoted, or up to a separator; a quoted value is masked as a whole,
# a doubled quote inside it ("ab""cd", as in connection strings) included
_VALUE = r"""(?:"(?:\\.|""|[^"\\\n])*(?:"|\\?(?=\n)|\\?\Z)|'(?:''|[^'\n])*(?:'|(?=\n)|\Z)|[^\s;&"',]+)"""
TEXT_MASKS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(_KEY_BEGIN + r".*?(?:" + _KEY_END + r"|\Z)", re.DOTALL), "[redacted private key]"),
    (
        re.compile(r"(?i)(\bauthorization[\"']?[ \t]*[=:][ \t]*[\"']?)(?:(?:Bearer|Basic|Token)[ \t]+)?[^\s\"',;]{8,}"),
        r"\1[redacted]",
    ),
    # a credential after Bearer or Basic, not an ordinary word ("basic resource read permissions")
    (
        re.compile(r"(?i)\b(Bearer|Basic)[ \t]+(?!\[redacted)(?-i:(?![A-Za-z][a-z]+\b))[A-Za-z0-9._~+/=-]{8,}"),
        r"\1 [redacted]",
    ),
    (re.compile(r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*"), "[redacted token]"),
    # connection strings, SAS signatures, query strings and environment lines: NAME=value, where NAME may carry a
    # prefix (AZURE_CLIENT_SECRET, db.password) and the value may be quoted ("two words")
    (
        re.compile(
            r"(?i)((?<![A-Za-z0-9])(?:[A-Za-z0-9]+[_.-]){0,3}(?:AccountKey|SharedAccessKey|SharedAccessSignature|sig|"
            + _WORDS + r")[\"']?[ \t]*=[ \t]*)(?!\[redacted)" + _VALUE
        ),
        r"\1[redacted]",
    ),
    # "password": "value" inside JSON or a dictionary printed as text
    (
        re.compile(
            r"(?i)([\"'][\w.-]*(?:" + _WORDS + r"|token|credential)[\"'][ \t]*:[ \t]*)([\"'])(?!\[redacted)"
            r"(?:\\.|(?!\2)[^\\\n])+(?:\2|(?=\n)|\Z)"  # to the end of the line when the text was cut short
        ),
        r"\1\2[redacted]\2",
    ),
    # the same with a number ("pin": 1234); a count under a key that is only about tokens stays
    (
        re.compile(r"(?i)([\"'][\w.-]*(?:" + _WORDS + r"|credential)[\"'][ \t]*:[ \t]*)-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?(?![\w.])"),
        r'\1"[redacted]"',
    ),
    (
        re.compile(
            r"(?i)(--(?:[A-Za-z0-9]+-){0,3}(?:password|passwd|secret|token|api-?key)s?(?:[ \t]+|=))(?!-)" + _VALUE
        ),
        r"\1[redacted]",
    ),
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]{1,20})://[^\s/@:]+:[^\s/@]+@"), r"\1://[redacted]@"),
    (
        re.compile(
            r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,})"
        ),
        "[redacted token]",
    ),
)  # fmt: skip
SENSITIVE_KEY = re.compile(
    r"(?i)password|passwd|pwd|passphrase|secret|token|credential|psk|api[_-]?key|connectionstring|accountkey"
    r"|sharedaccesskey|primarykey|secondarykey"
)
# Azure writes numbers and flags as strings ("maxContextToken": "128000"). Such a value stays under a key whose only
# secret-like word is "token" (a count of tokens), never under a password or secret key.
PLAIN_VALUE = re.compile(r"(?i)-?\d+(\.\d+)?|true|false")


JSON_MISSES = 100


def mask_embedded_json(text: str) -> tuple[str, int]:
    """JSON objects inside text (a log cell, an error message) get the same masking as an answer from Azure, so a
    secret nested under a secret key ({"dbPassword": {"value": ...}}) is hidden too. An object with nothing to hide
    is left as it was written. Text cut short inside many braces would take quadratic time, so the scan stops after
    JSON_MISSES failed starts; the text masks still run on all of it."""
    decoder, parts, total, start, misses = json.JSONDecoder(), [], 0, 0, 0
    at = text.find("{")
    while at != -1 and misses < JSON_MISSES:
        try:
            value, end = decoder.raw_decode(text, at)
            shown, count = clean(value)
        except (ValueError, RecursionError):  # not JSON, or nested too deep to walk
            misses += 1
            at = text.find("{", at + 1)
            continue
        if count:
            parts += [text[start:at], json.dumps(shown, ensure_ascii=False)]
            start, total = end, total + count
        at = text.find("{", end)
    return "".join(parts) + text[start:], total


def mask_text(text: str) -> tuple[str, int]:
    text, total = mask_embedded_json(text)
    for pattern, replacement in TEXT_MASKS:
        text, count = pattern.subn(replacement, text)
        total += count
    return text, total


def secret_scalar(key: str, item: Any) -> bool:
    """A value printed under this key would be a secret. A number or true/false stays under a key whose only
    secret-like word is "token" (a count of tokens)."""
    if (
        item is None
        or item == ""
        or isinstance(item, bool)
        or not isinstance(item, (str, int, float))
    ):
        return False
    if not SENSITIVE_KEY.search(key):
        return False
    plain = not isinstance(item, str) or PLAIN_VALUE.fullmatch(item)
    return not (plain and not SENSITIVE_KEY.search(re.sub(r"(?i)token", "", key)))


def clean(value: Any, hidden: bool = False) -> tuple[Any, int]:
    """Mask every string. Everything under a secret-looking key is hidden, in nested objects and lists too."""
    if isinstance(value, dict):
        out, total = {}, 0
        for key, item in value.items():
            shown, masked = mask_text(key) if isinstance(key, str) else (key, 0)
            while masked and shown in out:  # two keys masked to the same text
                shown += " "
            total += masked
            name = str(key)
            if isinstance(item, (dict, list)):
                out[shown], count = clean(
                    item, hidden or bool(SENSITIVE_KEY.search(name))
                )
            elif not hidden and secret_scalar(name, item):
                out[shown], count = "[redacted]", 1
            else:
                out[shown], count = clean(item, hidden)
            total += count
        return out, total
    if isinstance(value, list):
        items = [clean(item, hidden) for item in value]
        return [item for item, _ in items], sum(count for _, count in items)
    if hidden and value not in (None, "") and not isinstance(value, bool):
        return "[redacted]", 1
    if isinstance(value, str):
        return mask_text(value)
    return value, 0


def warn(message: str) -> None:
    """Every message this script prints to standard error is masked: it can quote names and text from Azure."""
    lib.warn(mask_text(message)[0])


def emit(data: Any) -> None:
    data, masked = clean(data)
    lib.dump(data)
    if masked:
        warn(f"{masked} secret-looking value(s) masked as [redacted].")


# --- Arguments -------------------------------------------------------------------------------------------------
class Parser(argparse.ArgumentParser):
    """argparse that stops with an Exit instead of calling sys.exit, so the tests and run() see the code."""

    def error(self, message: str):
        raise lib.Exit(2, f"{self.format_usage()}{self.prog}: error: {message}")

    def exit(self, status: int = 0, message: str | None = None):
        raise lib.Exit(status, message.rstrip() if message else None)


def checked(pattern: re.Pattern[str], what: str):
    def check(text: str) -> str:
        if not pattern.fullmatch(text):
            raise argparse.ArgumentTypeError(f"not {what}: {text}")
        return text

    return check


def bounded(maximum: int):
    def check(text: str) -> int:
        if not text.isdigit() or not 1 <= int(text) <= maximum:
            raise argparse.ArgumentTypeError(f"must be a number from 1 to {maximum}")
        return int(text)

    return check


def principal(text: str) -> str:
    if GUID_RE.fullmatch(text) or UPN_RE.fullmatch(text):
        return text
    raise argparse.ArgumentTypeError(
        f"not an object ID or a user principal name (name@domain): {text}. To find a person by name, use bnl-ldap"
    )


def param(text: str) -> tuple[str, str]:
    match = PARAM_RE.fullmatch(text)
    if not match:
        raise argparse.ArgumentTypeError(f"not NAME=VALUE: {text}")
    return match.group(1), match.group(2)


def build_parser() -> Parser:
    parser = Parser(
        prog="azure_read.py",
        description="Read-only Azure Resource Manager, Log Analytics and Microsoft Graph through the NSLS-II gateway.",
    )
    sub = parser.add_subparsers(dest="command", required=True, parser_class=Parser)

    def add(name: str, help_text: str, pages: bool = False) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_text, description=help_text)
        if pages:
            p.add_argument("--max-pages", type=bounded(MAX_PAGES), default=DEFAULT_PAGES,
                           help=f"pages to follow (default {DEFAULT_PAGES})")  # fmt: skip
            p.add_argument(
                "--next",
                metavar="LINK",
                help="continue from the `next` link of an earlier answer",
            )
        return p

    location = checked(LOCATION_RE, "an Azure region name such as eastus2")
    group = checked(GROUP_RE, "a resource group name")

    add(
        "status",
        "token check (role, minutes left) and the subscription the gateway reads",
    )
    p = add(
        "usage",
        "Azure OpenAI and AI Services quota (usage and limit) in a region",
        pages=True,
    )
    p.add_argument("location", type=location)
    p.add_argument(
        "--name", help="only quotas whose name contains this text (case ignored)"
    )
    p = add(
        "models",
        "the model catalog of a region (versions, SKUs, capacity, token limits)",
        pages=True,
    )
    p.add_argument("location", type=location)
    p.add_argument(
        "--name", help="only models whose name contains this text (case ignored)"
    )
    p.add_argument("--format", help="only this model format, such as OpenAI")
    add("resource-groups", "the resource groups of the subscription", pages=True)
    p = add(
        "resources",
        "resources of the subscription or of one resource group",
        pages=True,
    )
    p.add_argument("--group", type=group)
    p.add_argument(
        "--type", type=checked(TYPE_RE, "a resource type such as Microsoft.Web/sites")
    )
    p = add("role-assignments", "Azure role assignments, with role names", pages=True)
    scope = p.add_mutually_exclusive_group()
    scope.add_argument(
        "--group", type=group, help="assignments that apply to this resource group"
    )
    scope.add_argument(
        "--scope",
        help="assignments that apply to this resource ID (under the subscription)",
    )
    p.add_argument("--assignee", type=checked(GUID_RE, "an object ID"),
                   help="only assignments that apply to this principal, through its groups too")  # fmt: skip
    p = add(
        "activity-log",
        "control-plane events (who changed what), newest first",
        pages=True,
    )
    p.add_argument("--group", type=group)
    p.add_argument(
        "--since",
        default="24h",
        help="how far back, such as 6h or 7d (default 24h, at most 90d)",
    )
    p.add_argument(
        "--details", action="store_true", help="include each event's properties"
    )
    p = add("get", "any ARM GET under the subscription", pages=True)
    p.add_argument("path", help="such as /subscriptions/ID/resourceGroups/RG")
    p.add_argument(
        "--api-version",
        required=True,
        type=checked(API_VERSION_RE, "an API version such as 2024-10-01"),
    )
    p.add_argument("--param", type=param, action="append", default=[], metavar="NAME=VALUE",
                   help="another query parameter, such as '$filter=...' (repeatable)")  # fmt: skip
    add("workspaces", "Log Analytics workspaces with their customer IDs", pages=True)
    p = add("logs", "a KQL query on a Log Analytics workspace")
    p.add_argument("workspace", help="workspace name or customer ID (see workspaces)")
    p.add_argument(
        "query", help="KQL; end it with `| take N` or a summarize to keep it small"
    )
    p.add_argument("--timespan", default="P1D", type=checked(TIMESPAN_RE, "an ISO 8601 duration such as PT6H or P7D"),
                   help="time range (default P1D)")  # fmt: skip
    p.add_argument("--limit", type=bounded(MAX_ROWS), default=DEFAULT_ROWS,
                   help=f"rows printed (default {DEFAULT_ROWS})")  # fmt: skip
    for name, help_text in (
        ("user", "a user by object ID or user principal name"),
        ("user-manager", "a user's manager"),
    ):
        add(name, help_text).add_argument("user", type=principal)
    add(
        "user-groups",
        "every group a user is in, directly or through other groups",
        pages=True,
    ).add_argument("user", type=principal)
    add("group", "a group by object ID or exact display name").add_argument(
        "group", type=checked(DISPLAY_NAME_RE, "a group name or ID")
    )
    p = add("group-members", "the members of a group", pages=True)
    p.add_argument("group", type=checked(DISPLAY_NAME_RE, "a group name or ID"))
    p.add_argument(
        "--transitive", action="store_true", help="members of nested groups too"
    )
    return parser


# --- Requests --------------------------------------------------------------------------------------------------


def retry_delay(retry_after: str, now: float, attempt: int) -> float:
    """Seconds to wait: Retry-After as seconds or as an HTTP date, else a doubling back-off."""
    if retry_after.isdigit():
        return float(retry_after)
    # Imported only after a throttled answer, to keep start-up light.
    from email.utils import parsedate_to_datetime

    try:
        return max(0.0, parsedate_to_datetime(retry_after).timestamp() - now)
    except (TypeError, ValueError):
        return 2.0**attempt


class Azure:
    """Three endpoints with one request budget and one retry budget."""

    def __init__(self, site_file: Path | None, transport: Any, clock: lib.Clock):
        site = lib.SiteFile(site_file)
        self.subscription = site.get("AZURE_SUBSCRIPTION_ID", GUID_RE).lower()
        self.clock = clock
        headers = {"Accept": "application/json"}

        def client(key: str, allow: list[re.Pattern[str]]) -> lib.Client:
            where = lib.endpoint(site, key, "AZURE_API_ROLE")
            return lib.Client(
                where, clock, transport, allow, headers=headers, check_auth=False
            )

        self.arm = client("AZURE_API_URL", ARM_ALLOWED)
        self.logs = client("AZURE_LOGS_API_URL", LOGS_ALLOWED)
        self.graph = client("GRAPH_API_URL", GRAPH_ALLOWED)
        self.requests = 0
        self.waited = 0.0

    @property
    def sub_path(self) -> str:
        return f"/subscriptions/{self.subscription}"

    def send(
        self, client: lib.Client, path: str, params: list[tuple[str, str]]
    ) -> lib.Reply:
        attempt = 0
        while True:
            if self.requests >= MAX_REQUESTS:
                lib.die(
                    f"Stopped after {MAX_REQUESTS} requests (pages and retries included); narrow the question."
                )
            self.requests += 1
            try:
                reply = client.get(path, params)
                status, retry_after = reply.status, reply.headers.get("retry-after", "")
            except lib.RequestFailed as exc:  # a time out
                reply, status, retry_after, error = None, 0, "", exc
            except lib.Unreachable as exc:
                reply, status, retry_after, error = None, -1, "", exc
            if (status not in RETRY_CODES and status > 0) or no_backend_token(reply):
                return reply
            delay = retry_delay(retry_after, self.clock.now_ns() / 1e9, attempt)
            if attempt >= RETRIES or self.waited + delay > RETRY_BUDGET:
                if reply is not None:
                    return reply
                if status == 0:
                    lib.die(
                        f"No answer from {urlsplit(client.where.base).netloc} in time; try again later.",
                        28,
                    )
                raise error
            attempt += 1
            self.waited += delay
            self.clock.sleep(delay)

    def json(self, client: lib.Client, path: str, params: list[tuple[str, str]]) -> Any:
        reply = self.send(client, path, params)
        if reply.status >= 300:
            failure(client, reply)
        try:
            return json.loads(reply.body)
        except ValueError:
            lib.die(
                f"Unexpected answer from {urlsplit(client.where.base).netloc} (not JSON, HTTP {reply.status})."
            )

    def pages(
        self,
        client: lib.Client,
        path: str,
        params: list[tuple[str, str]],
        args: argparse.Namespace,
    ) -> tuple[list[Any], str | None]:
        """Follow nextLink or @odata.nextLink up to --max-pages; return the items and the link still to follow."""
        if args.next:
            path, params = follow(args.next, self.host(client), path)
        return self.collect(client, path, params, args.max_pages)

    def host(self, client: lib.Client) -> str:
        return GRAPH_HOST if client is self.graph else ARM_HOST

    def collect(
        self, client: lib.Client, path: str, params: list[tuple[str, str]], count: int
    ) -> tuple[list[Any], str | None]:
        items: list[Any] = []
        link = None
        for _ in range(count):
            data = self.json(client, path, params)
            if not isinstance(data, dict) or not isinstance(data.get("value"), list):
                lib.die(f"Unexpected answer from {self.host(client)} (not a list).")
            items += data["value"]
            link = data.get("nextLink") or data.get("@odata.nextLink")
            if not link:
                return items, None
            path, params = follow(link, self.host(client), path)
        return items, link


def no_backend_token(reply: lib.Reply | None) -> bool:
    """HAProxy's own 503 when its token minter has not loaded a token: waiting a few seconds will not help."""
    return (
        reply is not None
        and reply.status == 503
        and "no backend token" in reply.body.lower()
    )


def segment(text: str) -> str:
    """One path segment, percent-encoded (a resource group name may hold letters outside ASCII)."""
    return quote(text, safe="()")


def encoded(path: str) -> str:
    """A path given by the user, percent-encoded; escapes already in it are kept."""
    return quote(path, safe="/%()@!$*,;=:+'~")


def follow(link: str, host: str, path: str) -> tuple[str, list[tuple[str, str]]]:
    """The path and query of a next link, which must point at the same Microsoft host and the same path."""
    try:
        parts = urlsplit(link)
        port = parts.port
    except (
        ValueError
    ):  # an unparsable host or port; the message below is masked, the parser's is not
        lib.die(
            f"refusing a next link that does not point at https://{host}: {link}", 2
        )
    if (
        parts.scheme != "https"
        or (parts.hostname or "").lower() != host
        # API Management writes the default port into its links
        or port not in (None, 443)
        or parts.username
    ):
        lib.die(
            f"refusing a next link that does not point at https://{host}: {link}", 2
        )
    if unquote(parts.path).lower() != unquote(path).lower():
        lib.die(
            f"refusing a next link for another path ({parts.path}); give it to the command that printed it",
            2,
        )
    return parts.path, parse_qsl(parts.query, keep_blank_values=True)


def error_messages(error: Any, depth: int = 0) -> list[str]:
    """code: message of an Azure or Graph error and of its inner errors (Log Analytics nests the KQL problem)."""
    if not isinstance(error, dict) or depth > 5:
        return []
    text = ": ".join(str(error[k]) for k in ("code", "message") if error.get(k))
    out = [text] if text else []
    for key in ("innererror", "innerError", "details"):
        inner = error.get(key)
        for item in inner if isinstance(inner, list) else [inner]:
            out += error_messages(item, depth + 1)
    return out


def failure(client: lib.Client, reply: lib.Reply) -> NoReturn:
    where = client.where
    host = urlsplit(where.base).netloc
    try:
        body = json.loads(reply.body)
    except ValueError:
        body = None
    error = body.get("error") if isinstance(body, dict) else None
    status = reply.status
    if isinstance(error, str) or (
        status in (401, 403) and error is None
    ):  # HAProxy's own answer
        if status == 401:
            lib.die(f"Token rejected (invalid or expired). {where.ask_user}.")
        if status == 403:
            if error == "insufficient_scope":
                lib.die(
                    f"Access denied: the token lacks the {where.scope} scope. {where.ask_user}."
                )
            lib.die(
                f"Access denied: your account lacks the {where.role} role. Report it; do not look for a way round."
            )
    if no_backend_token(reply):
        lib.die(
            f"{host}: the gateway has no Azure token yet (its token minter has not run). Try again later."
        )
    if status == 405:
        lib.die(
            f"{host} refused the method (HTTP 405): the gateway rule does not allow GET here yet.",
            22,
        )
    if status == 404 and body is None:
        lib.die(
            f"HTTP 404 from {host}: the path is not published by the gateway, or the gateway is not deployed.",
            22,
        )
    messages = error_messages(error)
    text = "; ".join(messages) if messages else " ".join(reply.body.split())
    text = mask_text(text)[0][:ERROR_TEXT]
    hint = ""
    if status == 401:
        hint = " Microsoft refused the gateway's own token, not yours: tell an administrator (token minter)."
    if status == 403:
        hint = " The gateway reads with Reader on one subscription and a few Graph permissions; this is outside them."
    lib.die(
        f"HTTP {status} from {host}: {text.rstrip('.') or '(no message)'}.{hint}", 22
    )


def odata(text: str) -> str:
    return text.replace("'", "''")


def sliced(
    items: list[Any], link: str | None, shape=None, **extra: Any
) -> dict[str, Any]:
    out = {
        **extra,
        "count": len(items),
        "items": [shape(i) for i in items] if shape else items,
        "next": link,
    }
    if link:
        warn(
            "More results: raise --max-pages, narrow the question, or pass the `next` link with --next."
        )
    return out


# --- ARM commands ----------------------------------------------------------------------------------------------
def cmd_status(az: Azure, args: argparse.Namespace) -> Any:
    token = lib.load_token(az.arm.where, az.clock)
    claims = lib.token_claims(token) or {}
    left = (claims.get("exp", 0) - az.clock.now_ns() / 1e9) / 60
    roles = claims.get("roles") if isinstance(claims.get("roles"), list) else []
    sub = az.json(az.arm, az.sub_path, [("api-version", API["subscription"])])
    return {
        "sign_in": {
            "minutes_left": int(left),
            "has_role": az.arm.where.role in roles,
            "role": az.arm.where.role,
        },
        "subscription": {
            k: sub.get(k)
            for k in ("subscriptionId", "displayName", "state", "tenantId")
        },
    }


def location_path(az: Azure, location: str, what: str) -> str:
    return f"{az.sub_path}/providers/Microsoft.CognitiveServices/locations/{location}/{what}"


def contains(text: Any, wanted: str | None) -> bool:
    return wanted is None or wanted.lower() in str(text).lower()


def cmd_usage(az: Azure, args: argparse.Namespace) -> Any:
    items, link = az.pages(
        az.arm,
        location_path(az, args.location, "usages"),
        [("api-version", API["cognitive"])],
        args,
    )
    rows = [
        {"name": (u.get("name") or {}).get("value"), "current": u.get("currentValue"), "limit": u.get("limit"),
         "unit": u.get("unit")}
        for u in items
    ]  # fmt: skip
    rows = [r for r in rows if contains(r["name"], args.name)]
    return sliced(
        sorted(rows, key=lambda r: str(r["name"])), link, location=args.location
    )


def shape_model(item: dict[str, Any]) -> dict[str, Any]:
    model = item.get("model") or {}
    return {
        "kind": item.get("kind"),
        "format": model.get("format"),
        "name": model.get("name"),
        "version": model.get("version"),
        "lifecycleStatus": model.get("lifecycleStatus"),
        "isDefaultVersion": model.get("isDefaultVersion"),
        "deprecation": model.get("deprecation"),
        "capabilities": model.get("capabilities"),
        "skus": [
            {"name": s.get("name"), "usageName": s.get("usageName"), "deprecationDate": s.get("deprecationDate"),
             "capacity": s.get("capacity")}
            for s in model.get("skus") or []
        ],
    }  # fmt: skip


def cmd_models(az: Azure, args: argparse.Namespace) -> Any:
    items, link = az.pages(
        az.arm,
        location_path(az, args.location, "models"),
        [("api-version", API["cognitive"])],
        args,
    )
    rows = [shape_model(i) for i in items]
    rows = [
        r
        for r in rows
        if contains(r["name"], args.name)
        and (args.format is None or r["format"] == args.format)
    ]
    return sliced(rows, link, location=args.location)


def resource_group_of(resource_id: Any) -> str | None:
    match = re.search(r"/resourceGroups/([^/]+)", str(resource_id), re.IGNORECASE)
    return match.group(1) if match else None


def cmd_resource_groups(az: Azure, args: argparse.Namespace) -> Any:
    items, link = az.pages(
        az.arm,
        f"{az.sub_path}/resourcegroups",
        [("api-version", API["resources"])],
        args,
    )
    shape = lambda g: {
        "name": g.get("name"),
        "location": g.get("location"),
        "tags": g.get("tags"),
    }
    return sliced(items, link, shape)


def cmd_resources(az: Azure, args: argparse.Namespace) -> Any:
    path = (
        f"{az.sub_path}/resourceGroups/{segment(args.group)}/resources"
        if args.group
        else f"{az.sub_path}/resources"
    )
    params = [("api-version", API["resources"])]
    if args.type:
        params.append(("$filter", f"resourceType eq '{odata(args.type)}'"))
    items, link = az.pages(az.arm, path, params, args)

    def shape(r: dict[str, Any]) -> dict[str, Any]:
        return {"name": r.get("name"), "type": r.get("type"), "resourceGroup": resource_group_of(r.get("id")),
                "location": r.get("location"), "kind": r.get("kind"), "sku": (r.get("sku") or {}).get("name"),
                "id": r.get("id")}  # fmt: skip

    return sliced(items, link, shape)


def cmd_role_assignments(az: Azure, args: argparse.Namespace) -> Any:
    scope = az.sub_path
    if args.group:
        scope = f"{az.sub_path}/resourceGroups/{segment(args.group)}"
    elif args.scope:
        scope = encoded(args.scope.rstrip("/"))
        if not scope.lower().startswith(az.sub_path):
            lib.die(f"--scope must be a resource ID under {az.sub_path}", 2)
    params = [("api-version", API["authorization"])]
    if args.assignee:
        params.append(("$filter", f"assignedTo('{args.assignee}')"))
    items, link = az.pages(
        az.arm,
        f"{scope}/providers/Microsoft.Authorization/roleAssignments",
        params,
        args,
    )
    definitions = az.json(
        az.arm,
        f"{az.sub_path}/providers/Microsoft.Authorization/roleDefinitions",
        [("api-version", API["authorization"])],
    )
    names = {
        str(d.get("name", "")).lower(): (d.get("properties") or {}).get("roleName")
        for d in definitions.get("value") or []
    }

    def shape(a: dict[str, Any]) -> dict[str, Any]:
        p = a.get("properties") or {}
        role_id = str(p.get("roleDefinitionId", "")).rsplit("/", 1)[-1].lower()
        row = {"role": names.get(role_id, role_id), "principalId": p.get("principalId"),
               "principalType": p.get("principalType"), "scope": p.get("scope"), "createdOn": p.get("createdOn")}  # fmt: skip
        if p.get("condition"):
            row["condition"] = p["condition"]
        return row

    return sliced(items, link, shape)


def cmd_activity_log(az: Azure, args: argparse.Namespace) -> Any:
    since = lib.parse_duration(args.since, "--since")
    if since > MAX_SINCE_NS:
        lib.die("--since can be at most 90d: the activity log keeps 90 days.", 2)
    now = az.clock.now_ns()
    flt = f"eventTimestamp ge '{lib.iso_sec(now - since)}' and eventTimestamp le '{lib.iso_sec(now)}'"
    if args.group:
        flt += f" and resourceGroupName eq '{odata(args.group)}'"
    fields = "eventTimestamp,operationName,status,subStatus,caller,resourceId,level,correlationId"
    params = [
        ("api-version", API["insights"]),
        ("$filter", flt),
        ("$select", fields + (",properties" if args.details else "")),
    ]
    items, link = az.pages(
        az.arm,
        f"{az.sub_path}/providers/Microsoft.Insights/eventtypes/management/values",
        params,
        args,
    )

    def shape(e: dict[str, Any]) -> dict[str, Any]:
        moment = lib.iso_to_datetime(e.get("eventTimestamp"))
        row = {"time": e.get("eventTimestamp"), "time_eastern": lib.eastern(moment) if moment else None,
               "operation": (e.get("operationName") or {}).get("localizedValue"),
               "status": (e.get("status") or {}).get("value"), "subStatus": (e.get("subStatus") or {}).get("localizedValue"),
               "caller": e.get("caller"), "resourceId": e.get("resourceId"), "level": e.get("level"),
               "correlationId": e.get("correlationId")}  # fmt: skip
        if args.details:
            row["properties"] = e.get("properties")
        return row

    return sliced(items, link, shape)


def cmd_get(az: Azure, args: argparse.Namespace) -> Any:
    path = args.path.rstrip("/") or "/"
    if not path.startswith("/subscriptions") or "?" in path or "#" in path:
        lib.die(
            "PATH must start with /subscriptions and have no query string (use --api-version and --param).",
            2,
        )
    path = encoded(path)
    params = [("api-version", args.api_version), *args.param]
    if args.next:
        return sliced(*az.pages(az.arm, path, params, args))
    data = az.json(az.arm, path, params)
    if not (
        isinstance(data, dict)
        and isinstance(data.get("value"), list)
        and data.get("nextLink")
    ):
        return data
    items, link = data["value"], data["nextLink"]
    if args.max_pages > 1:
        more, link = az.collect(
            az.arm, *follow(link, ARM_HOST, path), args.max_pages - 1
        )
        items += more
    return sliced(items, link)


def workspaces(
    az: Azure, args: argparse.Namespace
) -> tuple[list[dict[str, Any]], str | None]:
    items, link = az.pages(
        az.arm,
        f"{az.sub_path}/providers/Microsoft.OperationalInsights/workspaces",
        [("api-version", API["workspaces"])],
        args,
    )

    def shape(w: dict[str, Any]) -> dict[str, Any]:
        p = w.get("properties") or {}
        return {"name": w.get("name"), "resourceGroup": resource_group_of(w.get("id")), "location": w.get("location"),
                "customerId": p.get("customerId"), "retentionInDays": p.get("retentionInDays"),
                "sku": (p.get("sku") or {}).get("name")}  # fmt: skip

    return [shape(w) for w in items], link


def cmd_workspaces(az: Azure, args: argparse.Namespace) -> Any:
    items, link = workspaces(az, args)
    return sliced(items, link)


def cmd_logs(az: Azure, args: argparse.Namespace) -> Any:
    workspace = args.workspace
    if not GUID_RE.fullmatch(workspace):
        if not WORKSPACE_RE.fullmatch(workspace):
            lib.die(f"not a workspace name or customer ID: {workspace}", 2)
        args.max_pages, args.next = MAX_PAGES, None
        found = [
            w
            for w in workspaces(az, args)[0]
            if str(w["name"]).lower() == workspace.lower()
        ]
        if len(found) != 1 or not GUID_RE.fullmatch(str(found[0]["customerId"])):
            lib.die(
                f"No single workspace named {workspace} in the subscription (see the workspaces command)."
            )
        workspace = found[0]["customerId"]
    params = [("query", args.query), ("timespan", args.timespan)]
    if len(urlencode(params)) > MAX_QUERY:
        lib.die(
            f"The query is too long for a GET request (over {MAX_QUERY} characters once encoded); shorten it.",
            2,
        )
    data = az.json(az.logs, f"/v1/workspaces/{workspace.lower()}/query", params)
    if isinstance(data.get("error"), dict):
        warn(
            "Partial result: "
            + mask_text("; ".join(error_messages(data["error"])))[0][:ERROR_TEXT]
        )
    tables = []
    for table in data.get("tables") or []:
        columns = [c.get("name") for c in table.get("columns") or []]
        rows = table.get("rows") or []
        if len(rows) > args.limit:
            warn(
                f"{table.get('name')}: {len(rows) - args.limit} more rows not printed; add `| take N`, a "
                "summarize, or raise --limit."
            )
        tables.append({
            "name": table.get("name"),
            "columns": columns,
            "row_count": len(rows),
            "rows": [dict(zip(columns, r)) for r in rows[: args.limit]],
        })  # fmt: skip
    return {"workspace": workspace, "timespan": args.timespan, "tables": tables}


# --- Graph commands --------------------------------------------------------------------------------------------
USER_FIELDS = "id,displayName,userPrincipalName,mail,jobTitle,department,officeLocation,accountEnabled,userType"
GROUP_FIELDS = "id,displayName,description,mail,securityEnabled,mailEnabled,groupTypes,onPremisesSyncEnabled"
MEMBER_FIELDS = "id,displayName,userPrincipalName,mail"


def cmd_user(az: Azure, args: argparse.Namespace) -> Any:
    return plain(
        az.json(az.graph, f"/v1.0/users/{args.user}", [("$select", USER_FIELDS)])
    )


def cmd_user_manager(az: Azure, args: argparse.Namespace) -> Any:
    return shape_object(
        az.json(
            az.graph, f"/v1.0/users/{args.user}/manager", [("$select", USER_FIELDS)]
        )
    )


def plain(o: dict[str, Any]) -> dict[str, Any]:
    """A Graph object without its @odata annotations."""
    return {k: v for k, v in o.items() if not k.startswith("@")}


def shape_object(o: dict[str, Any]) -> dict[str, Any]:
    kind = str(o.get("@odata.type", "")).rsplit(".", 1)[-1] or None
    return {"type": kind, **plain(o)}


def cmd_user_groups(az: Azure, args: argparse.Namespace) -> Any:
    path = f"/v1.0/users/{args.user}/transitiveMemberOf"
    items, link = az.pages(
        az.graph,
        path,
        [("$select", "id,displayName,mail,securityEnabled"), ("$top", "999")],
        args,
    )
    return sliced(
        sorted(items, key=lambda g: str(g.get("displayName"))), link, shape_object
    )


def find_group(az: Azure, text: str) -> dict[str, Any]:
    if GUID_RE.fullmatch(text):
        return az.json(az.graph, f"/v1.0/groups/{text}", [("$select", GROUP_FIELDS)])
    data = az.json(
        az.graph,
        "/v1.0/groups",
        [("$filter", f"displayName eq '{odata(text)}'"), ("$select", GROUP_FIELDS)],
    )
    found = data.get("value") or []
    if len(found) != 1:
        lib.die(
            f"{len(found)} groups have the display name {text!r}; give the object ID instead."
        )
    return found[0]


def cmd_group(az: Azure, args: argparse.Namespace) -> Any:
    return plain(find_group(az, args.group))


def cmd_group_members(az: Azure, args: argparse.Namespace) -> Any:
    group = find_group(az, args.group)
    if not GUID_RE.fullmatch(str(group.get("id"))):
        lib.die("Unexpected answer from Graph (a group without an ID).")
    what = "transitiveMembers" if args.transitive else "members"
    items, link = az.pages(
        az.graph,
        f"/v1.0/groups/{group['id']}/{what}",
        [("$select", MEMBER_FIELDS), ("$top", "999")],
        args,
    )
    return sliced(
        items,
        link,
        shape_object,
        group={"id": group["id"], "displayName": group.get("displayName")},
    )


COMMANDS = {
    "status": cmd_status,
    "usage": cmd_usage,
    "models": cmd_models,
    "resource-groups": cmd_resource_groups,
    "resources": cmd_resources,
    "role-assignments": cmd_role_assignments,
    "activity-log": cmd_activity_log,
    "get": cmd_get,
    "workspaces": cmd_workspaces,
    "logs": cmd_logs,
    "user": cmd_user,
    "user-manager": cmd_user_manager,
    "user-groups": cmd_user_groups,
    "group": cmd_group,
    "group-members": cmd_group_members,
}


def run(
    argv: list[str],
    site_file: Path | None = None,
    transport: Any = None,
    clock: lib.Clock | None = None,
) -> int:
    """Run one command and return the exit code. `site_file`, `transport` and `clock` are for the tests only."""
    try:
        args = build_parser().parse_args(argv)
        az = Azure(site_file, transport, clock or lib.Clock())
        emit(COMMANDS[args.command](az, args))
    except lib.Exit as exc:
        if exc.message:
            warn(exc.message)
        return exc.code
    except BrokenPipeError:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
