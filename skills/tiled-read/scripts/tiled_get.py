#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Read-only Tiled helper for one-liners: GET one path of the Tiled HTTP API and print the JSON answer, for jq.

It stands where `curl` or `http` would in a recipe, with the parts a recipe should not repeat: the site file, the
token and the HTTP request come from the shared library in skills/_lib (see its docstring for what it guarantees).
This script adds the Tiled part: the paths a request may use (server info, whoami, metadata and search; no data
routes), query parameters written as NAME==VALUE, a small default page size for a search, and Tiled's answers to a
failed request.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "_lib"))
import n2sn_skills as lib

URL_KEY, SCOPE_KEY = "TILED_URL", "TILED_SCOPE"
SUBPATH_KEY, HELPER_KEY = "TILED_TOKEN_SUBPATH", "TILED_TOKEN_HELPER"
API = "/api/v1"
# One key of a node path. It cannot be "." or "..", and it has no "%": a key with other characters is read with
# tiled_py.py, which encodes it.
SEGMENT = r"[A-Za-z0-9_~-][A-Za-z0-9._~-]*"
NODE = rf"(?:{SEGMENT}(?:/{SEGMENT})*)?"
# The only paths a request may use. Data routes (array, table, container/full, asset) are left out on purpose: an
# answer of any size would go to standard output.
ALLOWED = [
    re.compile(p)
    for p in (
        rf"{API}/",
        rf"{API}/auth/whoami",
        rf"{API}/metadata/{NODE}",
        rf"{API}/search/{NODE}",
    )
]
PARAM_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_.\[\]-]*)==(.*)", re.DOTALL)
PAGE_LIMIT = "page[limit]"
DEFAULT_PAGE_LIMIT = (
    "20"  # the server's own default is larger; ask for more with page[limit]==N
)
# The server takes 0 to 300. 0 is refused here: a large container then answered with no page at all, only after
# the request had run into the time limit.
MAX_PAGE_LIMIT = 300

USAGE = """\
Usage: tiled_get.py PATH [NAME==VALUE ...]

GET one path of the Tiled HTTP API (below /api/v1) and print the JSON answer.

Paths:
  /                    server version, the queries it supports
  /auth/whoami         the identity and roles behind the token (API keys and sessions left out)
  /metadata/NODE       one node: structure family, specs, metadata, structure
  /search/NODE         the children of a container, with filters, sorting and paging

NODE is a path of keys such as A/B/C; leave it out for the root. Query parameters are
written NAME==VALUE and may repeat. A search gets page[limit]==20 unless one is given
(1 to 300).

Examples:
  tiled_get.py /search 'fields==structure_family' | jq -r '.data[].id'
  tiled_get.py /search/A/B 'filter[eq][condition][key]==start.scan_id' \\
      'filter[eq][condition][value]==1234' 'fields==metadata' \\
      'select_metadata=={scan_id: start.scan_id, plan: start.plan_name}' 'omit_links==true' \\
      | jq -c '.data[] | {id} + .attributes.metadata.selected'

Exit codes: 0 answered; 1 no usable site file, token or connection; 2 bad arguments;
22 the server answered with an error (its message is on standard error); 28 timed out.
"""


def usage_error(message: str) -> lib.Exit:
    return lib.Exit(2, f"{message}. See tiled_get.py --help.")


def api_path(text: str) -> str:
    """The request path for a PATH argument, checked against the allow list."""
    trimmed = text.rstrip("/")
    if trimmed in ("/metadata", "/search"):
        trimmed += "/"  # the root node: the server redirects the form without the slash
    path = API + (trimmed or "/")
    if not text.startswith("/") or not any(p.fullmatch(path) for p in ALLOWED):
        raise usage_error(f"not a path this helper reads: {text}")
    return path


def query(args: list[str], path: str) -> list[tuple[str, str]]:
    params = []
    for arg in args:
        match = PARAM_RE.fullmatch(arg)
        if match is None:
            raise usage_error(f"not a NAME==VALUE query parameter: {arg}")
        name, value = match.groups()
        if name.lower() == "api_key":
            raise usage_error(
                "api_key is not accepted: the token from its file is the only credential"
            )
        if name == PAGE_LIMIT and not (
            value.isascii() and value.isdigit() and 1 <= int(value) <= MAX_PAGE_LIMIT
        ):
            raise usage_error(f"{PAGE_LIMIT} must be 1 to {MAX_PAGE_LIMIT}: {value}")
        params.append((name, value))
    if path.startswith(f"{API}/search/") and all(n != PAGE_LIMIT for n, _ in params):
        params.append((PAGE_LIMIT, DEFAULT_PAGE_LIMIT))
    return params


def failed(reply: lib.Reply, where: lib.Endpoint) -> lib.Exit:
    """What to say for an answer that is not a success. The server's message goes to standard error, so that a
    pipe into jq gets nothing rather than an error document."""
    if reply.status == 401:
        return lib.Exit(1, f"Token rejected (invalid or expired). {where.ask_user}.")
    lines = [f"Tiled request failed (HTTP {reply.status})."]
    if reply.status == 404:
        lines.append(
            "No such node, or the account behind the token has no access to it: Tiled answers 404 for both."
        )
    elif reply.status == 403:
        lines.append(
            "The server refused this for the account behind the token. Do not try another way in."
        )
    request_id = reply.headers.get("x-tiled-request-id")
    if request_id:
        lines.append(f"Tiled request ID: {request_id}")
    if reply.body.strip():
        lines.append(reply.body.strip())
    return lib.Exit(22, "\n".join(lines))


def without_credentials(body: str) -> str:
    """The whoami answer without the account's API keys and sessions, which no recipe needs."""
    try:
        answer = json.loads(body)
    except ValueError:
        return body
    if isinstance(answer, dict):
        for key in ("api_keys", "sessions"):
            answer.pop(key, None)
    return json.dumps(answer)


def run(argv: list[str], site_file=None, transport=None, clock=None) -> int:
    try:
        if not argv:
            raise usage_error("a PATH is required")
        if argv[0] in ("-h", "--help"):
            print(USAGE, end="")
            return 0
        path = api_path(argv[0])
        params = query(argv[1:], path)
        site = lib.SiteFile(site_file)
        where = lib.endpoint(
            site,
            URL_KEY,
            subpath_key=SUBPATH_KEY,
            helper_key=HELPER_KEY,
            scope_key=SCOPE_KEY,
        )
        client = lib.Client(
            where,
            clock=clock,
            transport=transport,
            allow=ALLOWED,
            token_label="Tiled",
            headers={"Accept": "application/json"},
            check_auth=False,
        )
        try:
            reply = client.get(path, params)
        except lib.RequestFailed as exc:
            raise lib.Exit(
                exc.exit_code, f"Tiled request failed ({exc.describe()})."
            ) from None
        if reply.status >= 300:
            raise failed(reply, where)
        body = reply.body
        if path == f"{API}/auth/whoami":
            body = without_credentials(body)
        sys.stdout.write(body if body.endswith("\n") else body + "\n")
    except lib.Exit as exc:
        if exc.message:
            lib.warn(exc.message)
        return exc.code
    except BrokenPipeError:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
