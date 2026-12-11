"""JSON GET requests for the lookup scripts of nsls2-repo-setup.

The requests go through the shared library (skills/_lib/n2sn_skills.py): HTTPS
only, no proxy, a size limit, and no redirect is ever followed. A redirect is
raised as ``Moved`` for the caller to judge; the one a caller can explain is a
GitHub repository that was renamed or transferred (``renamed_to``).

The GitHub token (GH_TOKEN, or the sandbox's read-only token file) is sent only
to https://api.github.com/, and only when the caller asks for ``github=True``.
Without a token the request is anonymous, which GitHub limits to 60 per hour.
"""

import json
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

LIB_DIR = Path(__file__).resolve().parents[2] / "_lib"
GITHUB_API = "https://api.github.com/"
REDIRECTS = {301, 302, 303, 307, 308}
REPOSITORY_ID_RE = re.compile(r"^/repositories/([0-9]+)(?:/|$)")
FULL_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")

_lib = None
_transport = None


class NotFound(LookupError):
    """The server answered 404."""


class Moved(LookupError):
    """The server answered with a redirect, which is never followed."""

    def __init__(self, url, status, location):
        self.url, self.status, self.location = url, status, location
        super().__init__(
            f"{url} answered {status} and redirects to {location or 'an unknown place'}"
            " (redirects are not followed)"
        )


def library():
    global _lib
    if _lib is None:
        sys.path.insert(0, str(LIB_DIR))
        import n2sn_skills

        _lib = n2sn_skills
    return _lib


def github_headers():
    lib = library()
    try:
        env, _source = lib.github_env()
    except lib.GitHubTokenError as exc:
        raise ValueError(str(exc)) from exc
    token = env.get("GH_TOKEN")
    return {"Authorization": f"Bearer {token}"} if token else {}


def get_json(url, github=False, timeout=20):
    """The decoded JSON of a GET. Raises NotFound (404), Moved (a redirect),
    ConnectionError or TimeoutError (no answer, or any other status) and
    ValueError (not JSON)."""
    global _transport
    if github and not url.startswith(GITHUB_API):
        raise ValueError(f"refusing to send the GitHub token to {url}")
    headers = {
        "Accept": "application/vnd.github+json" if github else "application/json",
        "User-Agent": "nsls2-repo-setup",
    }
    if github:
        headers.update(github_headers())
    lib = library()
    if _transport is None:
        _transport = lib.Transport()
    status, body, reply = _transport(url, headers, timeout)
    if status in REDIRECTS:
        raise Moved(url, status, reply.get("location"))
    if status == 404:
        raise NotFound(f"{url} was not found")
    if status in (403, 429) and reply.get("x-ratelimit-remaining") == "0":
        raise ConnectionError(
            "the GitHub API rate limit is used up; set GH_TOKEN (or use the sandbox's GitHub token)"
        )
    if status != 200:
        raise ConnectionError(f"{url} answered HTTP {status}")
    return json.loads(body)


def renamed_to(moved):
    """The current owner/name of a GitHub repository that a redirect points to, or
    None when the redirect is anything else (another host, another path, no name).

    GitHub redirects a renamed or transferred repository to
    https://api.github.com/repositories/<id>/...; the name is read from the
    repository record, never from the redirected answer."""
    target = urlsplit(moved.location or "")
    match = REPOSITORY_ID_RE.match(target.path)
    if (
        not moved.url.startswith(GITHUB_API)
        or target.scheme != "https"
        or target.netloc != "api.github.com"
        or not match
    ):
        return None
    try:
        name = get_json(f"{GITHUB_API}repositories/{match.group(1)}", github=True)[
            "full_name"
        ]
    except (LookupError, ValueError):
        return None
    return name if isinstance(name, str) and FULL_NAME_RE.match(name) else None
