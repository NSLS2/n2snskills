#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "tiled[minimal-client]==0.2.24",
#     "bluesky-tiled-plugins==2.0.16",
#     "httpx2==2.18.1",
# ]
# ///
"""Run Python against Tiled with the Tiled Python client, already connected and signed in.

The code of a recipe (a one-liner with -c, a file, or standard input) runs with `client` defined: the root node of
the site's Tiled server. The site file and the token come from the shared library in skills/_lib, as for
tiled_get.py; the token is held in memory and added only to requests that go to the site's Tiled host. The Tiled
client and its packages are imported after the site file and the token were checked, so a missing token is reported
at once.

This skill only reads. The client also has methods that write (write_*, update_metadata, delete and others), and
this script does not block them: do not pass code that calls one, whatever the account behind the token may do.
"""

from __future__ import annotations

import os
import sys
import traceback
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "_lib"))
import n2sn_skills as lib

URL_KEY, SCOPE_KEY = "TILED_URL", "TILED_SCOPE"
SUBPATH_KEY, HELPER_KEY = "TILED_TOKEN_SUBPATH", "TILED_TOKEN_HELPER"

USAGE = """\
Usage: tiled_py.py -c CODE [ARG ...]
       tiled_py.py FILE [ARG ...]
       tiled_py.py - [ARG ...]        (the code is read from standard input)

Run Python code with the Tiled Python client connected to the site's Tiled server.
The code starts with one name defined:

  client    the root node (a tiled.client container)

ARG values are in sys.argv[1:]. Nothing is printed unless the code prints it.

Examples:
  tiled_py.py -c 'print(list(client))'
  tiled_py.py -c 'for run in client["A"]["B"].values().tail(5): print(run.start["uid"])'

This skill only reads: do not pass code that writes, deletes, signs in or
creates an API key.

Exit codes: 0 the code ran; 1 no usable site file or token, no connection, or
the code raised; 2 bad arguments.
"""


def connect(base: str, token: str) -> Any:
    """The root node of the Tiled server at `base`, signed in with the token."""
    # The client reads an API key from the environment even with trust_env=False and would send it to any host.
    os.environ.pop("TILED_API_KEY", None)
    # It repeats a failed or slow request up to 10 times; once is enough on a shared server.
    os.environ.setdefault("TILED_RETRY_ATTEMPTS", "2")
    import httpx2
    from tiled.client import from_uri

    host = urlsplit(base).hostname

    class Bearer(httpx2.Auth):
        """Adds the token to requests for the site's Tiled host, and to no other request."""

        def auth_flow(self, request):
            url = request.url
            if url.scheme == "https" and url.host == host and url.port in (None, 443):
                request.headers["Authorization"] = f"Bearer {token}"
            else:
                request.headers.pop("Authorization", None)
            yield request

    return from_uri(base, auth=Bearer(), remember_me=False, trust_env=False)


def connect_failed(exc: Exception, where: lib.Endpoint) -> lib.Exit:
    """One line for a connection that failed, in place of the client's traceback."""
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if status == 401:
        return lib.Exit(1, f"Token rejected (invalid or expired). {where.ask_user}.")
    host = urlsplit(where.base).hostname
    what = f"HTTP {status}" if status else type(exc).__name__
    return lib.Exit(
        1, f"Could not connect to Tiled at {host} ({what}). Do not retry in a loop."
    )


def source(argv: list[str]) -> tuple[str, str, list[str]]:
    """The code to run, the name it is reported under and its arguments."""
    first, rest = argv[0], argv[1:]
    if first == "-c":
        if not rest:
            raise lib.Exit(2, "-c requires the code to run. See tiled_py.py --help.")
        return rest[0], "<-c>", rest[1:]
    if first == "-":
        return sys.stdin.read(), "<stdin>", rest
    if first.startswith("-"):
        raise lib.Exit(2, f"Unknown option: {first}. See tiled_py.py --help.")
    try:
        return Path(first).read_text(), first, rest
    except (OSError, UnicodeDecodeError) as exc:
        raise lib.Exit(2, f"Cannot read {first}: {exc}") from None


def run(argv: list[str], site_file=None, clock=None, connect=connect) -> int:
    try:
        if not argv:
            raise lib.Exit(2, "The code to run is required. See tiled_py.py --help.")
        if argv[0] in ("-h", "--help"):
            print(USAGE, end="")
            return 0
        text, name, args = source(argv)
        code = compile(text, name, "exec")
        site = lib.SiteFile(site_file)
        where = lib.endpoint(
            site,
            URL_KEY,
            subpath_key=SUBPATH_KEY,
            helper_key=HELPER_KEY,
            scope_key=SCOPE_KEY,
        )
        token = lib.load_token(where, clock or lib.Clock(), "Tiled")
        try:
            client = connect(where.base, token)
        except lib.Exit:
            raise
        except Exception as exc:  # noqa: BLE001 - any failure to connect is reported in one line, without the token
            raise connect_failed(exc, where) from None
    except lib.Exit as exc:
        if exc.message:
            lib.warn(exc.message)
        return exc.code
    except SyntaxError:
        traceback.print_exc(limit=0)
        return 2
    saved = sys.argv
    sys.argv = [name, *args]
    try:
        exec(code, {"__name__": "__main__", "client": client})  # noqa: S102
    except SystemExit as exc:
        if exc.code is None or isinstance(exc.code, int):
            return exc.code or 0
        lib.warn(str(exc.code))
        return 1
    except BrokenPipeError:
        return 0
    except Exception as exc:  # noqa: BLE001 - whatever the recipe raised is shown as Python would show it
        if getattr(getattr(exc, "response", None), "status_code", None) == 401:
            lib.warn(f"Token rejected (invalid or expired). {where.ask_user}.")
            return 1
        traceback.print_exc()
        return 1
    finally:
        sys.argv = saved
    return 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
