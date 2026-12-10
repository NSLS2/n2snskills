#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Print scripts/tools.json for assets/scripts/install_tools.py.

Usage: pin_release_tools.py TOOL [TOOL ...] > tools.json
       pin_release_tools.py --list

Looks up the latest GitHub release of each tool (never a remembered version) and
takes the SHA-256 of every platform's download from the release API's own
``digest`` field. Read-only: it queries api.github.com (GH_TOKEN is used if set)
and writes nothing but its standard output. Fails closed: if a release, a
download or a digest is missing, it prints nothing on stdout and exits 1.
Uses only the standard library.
"""

import json
import os
import re
import sys
import urllib.error
import urllib.request

PLATFORMS = ("linux-64", "linux-aarch64", "osx-64", "osx-arm64")

# repo, member (executable name inside a tarball, None for a bare binary),
# and the release asset name for each platform. {v} is the version without "v".
CATALOG = {
    "hadolint": {
        "repo": "hadolint/hadolint",
        "member": None,
        "assets": {
            "linux-64": "hadolint-linux-x86_64",
            "linux-aarch64": "hadolint-linux-arm64",
            "osx-64": "hadolint-macos-x86_64",
            "osx-arm64": "hadolint-macos-arm64",
        },
    },
    "dotenv-linter": {
        "repo": "dotenv-linter/dotenv-linter",
        "member": "dotenv-linter",
        "assets": {
            "linux-64": "dotenv-linter-linux-x86_64.tar.gz",
            "linux-aarch64": "dotenv-linter-linux-aarch64.tar.gz",
            "osx-64": "dotenv-linter-darwin-x86_64.tar.gz",
            "osx-arm64": "dotenv-linter-darwin-arm64.tar.gz",
        },
    },
    "editorconfig-checker": {
        "repo": "editorconfig-checker/editorconfig-checker",
        "member": "editorconfig-checker",
        "assets": {
            "linux-64": "editorconfig-checker-linux-amd64.tar.gz",
            "linux-aarch64": "editorconfig-checker-linux-arm64.tar.gz",
            "osx-64": "editorconfig-checker-darwin-all.tar.gz",
            "osx-arm64": "editorconfig-checker-darwin-all.tar.gz",
        },
    },
}

DIGEST_RE = re.compile(r"^sha256:([0-9a-f]{64})$")
VERSION_RE = re.compile(r"^v?[0-9]+(\.[0-9]+)*$")


def api(path):
    headers = {"Accept": "application/vnd.github+json"}
    token = os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(f"https://api.github.com/{path}", headers=headers)
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.load(response)


def pin(name):
    spec = CATALOG[name]
    release = api(f"repos/{spec['repo']}/releases/latest")
    tag = release["tag_name"]
    if not VERSION_RE.match(tag):
        raise ValueError(f"{name}: unexpected release tag {tag!r}")
    by_name = {a["name"]: a for a in release["assets"]}
    assets = {}
    for key in PLATFORMS:
        asset = by_name.get(spec["assets"][key])
        if asset is None:
            raise ValueError(f"{name} {tag}: no asset {spec['assets'][key]}")
        match = DIGEST_RE.match(asset.get("digest") or "")
        if match is None:
            raise ValueError(f"{name} {tag}: no sha256 digest for {asset['name']}")
        url = asset["browser_download_url"]
        if not url.startswith("https://github.com/"):
            raise ValueError(f"{name} {tag}: unexpected download URL {url}")
        assets[key] = {"url": url, "sha256": match.group(1)}
    return {"version": tag.lstrip("v"), "member": spec["member"], "assets": assets}


def main(argv):
    if argv == ["--list"]:
        print("\n".join(CATALOG))
        return 0
    unknown = [n for n in argv if n not in CATALOG]
    if not argv or unknown:
        print(
            f"usage: pin_release_tools.py TOOL ... (known: {', '.join(CATALOG)})",
            file=sys.stderr,
        )
        return 2
    try:
        tools = {name: pin(name) for name in argv}
    except (ValueError, KeyError, urllib.error.URLError, TimeoutError) as exc:
        print(f"pin_release_tools.py: lookup failed: {exc}", file=sys.stderr)
        return 1
    json.dump({"tools": tools}, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
