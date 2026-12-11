"""Install lint tools that are not available on conda-forge.

Each tool in scripts/tools.json is downloaded from its official GitHub
release, verified against the SHA-256 pinned there, and installed into
``.tools/bin`` (git-ignored). Nothing is executed or extracted before the
checksum matches. A download follows at most 3 redirects, over HTTPS, to
github.com and *.githubusercontent.com only.

Usage: install_tools.py [TOOL ...]   (default: every tool in tools.json)

To add or bump tools, regenerate tools.json with the nsls2-repo-setup skill's
scripts/pin_release_tools.py and review the diff.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import platform
import re
import shutil
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_JSON = Path(__file__).resolve().parent / "tools.json"
TOOLS_DIR = REPO_ROOT / ".tools"
BIN_DIR = TOOLS_DIR / "bin"

TIMEOUT_SECONDS = 60
MAX_ATTEMPTS = 4
CHUNK_SIZE = 1024 * 1024
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
MAX_REDIRECTS = 3
# GitHub release downloads redirect to its asset hosts; nothing else is followed.
REDIRECT_HOST_RE = re.compile(
    r"^(github\.com|[a-z0-9-]+(\.[a-z0-9-]+)*\.githubusercontent\.com)$"
)


class Asset(NamedTuple):
    url: str
    sha256: str


class Tool(NamedTuple):
    version: str
    # Name of the executable inside the tarball, or None when the download is
    # the executable itself.
    member: str | None
    assets: dict[str, Asset]


def load_tools(path: Path = TOOLS_JSON) -> dict[str, Tool]:
    data = json.loads(path.read_text(encoding="utf-8"))
    tools: dict[str, Tool] = {}
    for name, entry in data["tools"].items():
        assets = {
            key: Asset(a["url"], a["sha256"]) for key, a in entry["assets"].items()
        }
        for key, asset in assets.items():
            if not asset.url.startswith("https://") or not SHA256_RE.match(
                asset.sha256
            ):
                raise SystemExit(f"{path}: bad url or sha256 for {name} ({key})")
        tools[name] = Tool(entry["version"], entry.get("member"), assets)
    return tools


def platform_key() -> str:
    system = platform.system()
    machine = platform.machine().lower()
    arch = {"x86_64": "64", "amd64": "64", "arm64": "arm64", "aarch64": "aarch64"}.get(
        machine
    )
    if system == "Linux" and arch in ("64", "aarch64"):
        return f"linux-{arch}"
    if system == "Darwin" and arch in ("64", "arm64"):
        return f"osx-{arch}"
    raise SystemExit(f"Unsupported platform: {system} {machine}")


class RedirectPolicy(urllib.request.HTTPRedirectHandler):
    """Follow at most MAX_REDIRECTS redirects in all, only over HTTPS and only to GitHub's hosts.

    urllib's own limits count distinct URLs (and four visits to one URL), not hops,
    so each redirected request carries its own hop count.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        hops = getattr(req, "hops", 0) + 1
        if hops > MAX_REDIRECTS:
            raise urllib.error.HTTPError(
                req.full_url,
                code,
                f"refusing a redirect: more than {MAX_REDIRECTS} redirects",
                headers,
                fp,
            )
        target = urllib.parse.urlsplit(newurl)
        if target.scheme != "https" or not REDIRECT_HOST_RE.match(
            (target.hostname or "").lower()
        ):
            raise urllib.error.HTTPError(
                req.full_url,
                code,
                f"refusing a redirect to {newurl.split('?')[0]}",
                headers,
                fp,
            )
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None:
            redirected.hops = hops
        return redirected


def opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(RedirectPolicy)


def download(url: str, dest: Path) -> str:
    """Download ``url`` to ``dest`` and return its SHA-256 hex digest.

    Retries connection errors, timeouts and 5xx/429 responses with exponential
    backoff; any other HTTP error fails immediately. Redirects are limited by
    RedirectPolicy.
    """
    if not url.startswith("https://"):
        raise ValueError(f"Refusing to download over a non-HTTPS URL: {url}")
    for attempt in range(1, MAX_ATTEMPTS + 1):
        digest = hashlib.sha256()
        try:
            with (
                opener().open(url, timeout=TIMEOUT_SECONDS) as response,
                dest.open("wb") as out,
            ):
                while chunk := response.read(CHUNK_SIZE):
                    digest.update(chunk)
                    out.write(chunk)
            return digest.hexdigest()
        except urllib.error.HTTPError as exc:
            if exc.code != 429 and exc.code < 500:
                raise
            error: Exception = exc
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            error = exc
        if attempt == MAX_ATTEMPTS:
            raise error
        delay = 2**attempt
        print(f"  download failed ({error}); retrying in {delay}s", file=sys.stderr)
        time.sleep(delay)
    raise AssertionError("unreachable")


def install_file(source: Path, target: Path) -> None:
    """Atomically place an executable copy of ``source`` at ``target``.

    The copy is staged under a unique name in the target directory, so
    concurrent installers never share a staging file and the final rename
    stays on one filesystem.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, staging_name = tempfile.mkstemp(
        dir=target.parent, prefix=f".{target.name}."
    )
    staging = Path(staging_name)
    try:
        with os.fdopen(descriptor, "wb") as out, source.open("rb") as src:
            shutil.copyfileobj(src, out)
        staging.chmod(0o755)
        os.replace(staging, target)
    except BaseException:
        staging.unlink(missing_ok=True)
        raise


@contextlib.contextmanager
def install_lock() -> Iterator[None]:
    """Serialize installers so concurrent runs wait instead of downloading twice.

    If the filesystem cannot lock, carry on without it: staging files are
    unique, so concurrent installs remain safe, just redundant.
    """
    TOOLS_DIR.mkdir(parents=True, exist_ok=True)
    with (TOOLS_DIR / ".lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
        except OSError:
            print("  could not lock .tools; continuing without a lock", file=sys.stderr)
        yield


def extract_member(archive: Path, member: str, dest: Path) -> None:
    """Copy exactly one regular file out of a tarball without extracting anything else."""
    with tarfile.open(archive, "r:gz") as tar:
        info = tar.getmember(member)
        if not info.isfile():
            raise ValueError(f"{member} in {archive.name} is not a regular file")
        source = tar.extractfile(info)
        if source is None:
            raise ValueError(f"Cannot read {member} from {archive.name}")
        with source, dest.open("wb") as out:
            shutil.copyfileobj(source, out)


def is_installed(name: str, tool: Tool, key: str) -> bool:
    marker = TOOLS_DIR / f"{name}.installed"
    expected = f"{tool.version} {tool.assets[key].sha256}\n"
    return (
        (BIN_DIR / name).exists() and marker.exists() and marker.read_text() == expected
    )


def install(name: str, tool: Tool, key: str) -> None:
    if key not in tool.assets:
        raise SystemExit(f"{name} {tool.version} has no build for {key}")
    if is_installed(name, tool, key):
        return
    with install_lock():
        # Another process may have finished the install while we waited.
        if is_installed(name, tool, key):
            return
        asset = tool.assets[key]
        print(f"Installing {name} {tool.version} ({key})", file=sys.stderr)
        with tempfile.TemporaryDirectory(dir=TOOLS_DIR) as tmp:
            downloaded = Path(tmp) / "download"
            actual = download(asset.url, downloaded)
            if actual != asset.sha256:
                raise SystemExit(
                    f"SHA-256 mismatch for {asset.url}\n  expected {asset.sha256}\n  actual   {actual}"
                )
            if tool.member is None:
                install_file(downloaded, BIN_DIR / name)
            else:
                binary = Path(tmp) / "binary"
                extract_member(downloaded, tool.member, binary)
                install_file(binary, BIN_DIR / name)
        (TOOLS_DIR / f"{name}.installed").write_text(f"{tool.version} {asset.sha256}\n")


def main(argv: list[str]) -> int:
    tools = load_tools()
    names = argv or list(tools)
    unknown = [name for name in names if name not in tools]
    if unknown:
        print(
            f"Unknown tool(s): {', '.join(unknown)}. Known: {', '.join(tools)}",
            file=sys.stderr,
        )
        return 2
    key = platform_key()
    for name in names:
        install(name, tools[name], key)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
