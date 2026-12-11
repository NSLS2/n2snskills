#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Print the current release of every tool the nsls2-repo-setup templates pin.

Output is PLACEHOLDER=value lines (for example REV_GITLEAKS=v8.30.1). Read-only:
it queries the public GitHub, anaconda.org, nodejs.org and npm registry APIs and
never writes anything. It fails closed: if any lookup fails or returns an empty or malformed
value, it exits 1 and prints nothing on stdout, so a partial or empty set of
KEY=VALUE lines is never emitted. A GitHub token (GH_TOKEN, or the sandbox's
read-only token) raises the rate limit and is sent only to api.github.com. A redirect
is never followed: it fails the lookup, and names the repository's new name.

PIXI_VERSION is the exception: CI must run the pixi NSLS-II runs in production,
not the newest release (see production_pixi.py).
"""

from __future__ import annotations

import http.client
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import http_json
import production_pixi as production_script

TIMEOUT = 20

PATTERNS = {
    "version": r"^v?[0-9]+(\.[0-9]+)*([.+-][0-9A-Za-z.]+)?$",
    # conda versions may carry letters (1.0rc1, 2.0.0b1, 1.0post1) and an
    # epoch (1!2.0): start with a digit, allow only [0-9A-Za-z._+!-]
    "conda": r"^([0-9]+!)?[0-9][0-9A-Za-z._+-]*$",
    "major": r"^[0-9]+$",
    "sha": r"^[0-9a-f]{40}$",
}


class LookupFailed(Exception):
    pass


def get_json(url: str, github: bool = False):
    return http_json.get_json(url, github=github, timeout=TIMEOUT)


def gh_api(path: str):
    return get_json(f"https://api.github.com/{path}", github=True)


def latest_release(repo: str) -> str:
    return gh_api(f"repos/{repo}/releases/latest")["tag_name"]


def latest_tag(repo: str) -> str:
    return gh_api(f"repos/{repo}/tags?per_page=1")[0]["name"]


def tag_sha(repo: str, tag: str) -> str:
    """Commit SHA for a tag; an annotated tag is dereferenced."""
    obj = gh_api(f"repos/{repo}/git/ref/tags/{tag}")["object"]
    if obj["type"] == "tag":
        obj = gh_api(f"repos/{repo}/git/tags/{obj['sha']}")["object"]
    return obj["sha"]


def conda_latest(package: str) -> str:
    return get_json(f"https://api.anaconda.org/package/conda-forge/{package}")[
        "latest_version"
    ]


def node_lts() -> str:
    """Newest Node.js LTS release, without the leading v (nodejs.org)."""
    for release in get_json("https://nodejs.org/dist/index.json"):
        if release["lts"] is not False:
            return release["version"].removeprefix("v")
    raise LookupFailed("no LTS release listed")


def major_of_release(repo: str) -> str:
    return latest_release(repo).removeprefix("v").split(".")[0]


def npm_latest(package: str) -> str:
    """Latest published version of an npm package (registry.npmjs.org)."""
    return get_json(f"https://registry.npmjs.org/{package}/latest")["version"]


def biome_rev() -> str:
    """biomejs/pre-commit mirrors Biome's own versions as v<version> tags."""
    version = latest_release("biomejs/biome").rsplit("@", 1)[-1]  # @biomejs/biome@2.6.7
    tag_sha("biomejs/pre-commit", f"v{version}")  # fails if the mirror lacks the tag
    return f"v{version}"


def production_pixi() -> str:
    """The pixi NSLS-II runs in production, not the newest release."""
    try:
        version, source = production_script.production_version()
    except ValueError as exc:
        sys.stderr.write(f"latest_versions.py: {exc}\n")
        raise
    sys.stderr.write(f"latest_versions.py: PIXI_VERSION is {version} from {source}\n")
    return version


def main() -> int:
    results: list[str] = []
    value = ""

    def lookup(key: str, kind: str, func, *args) -> None:
        nonlocal value
        reason = ""
        try:
            candidate = func(*args)
        except (
            OSError,
            http.client.HTTPException,
            ValueError,
            LookupError,
            TypeError,
        ) as exc:
            candidate = None
            reason = f": {exc or type(exc).__name__}"
            if isinstance(exc, http_json.Moved):
                current = http_json.renamed_to(exc)
                if current:
                    reason += f" (the repository is now {current})"
        if not isinstance(candidate, str) or not re.match(PATTERNS[kind], candidate):
            sys.stderr.write(f"latest_versions.py: lookup failed for {key}{reason}\n")
            raise SystemExit(1)
        value = candidate
        results.append(f"{key}={value}")

    lookup(
        "REV_PRE_COMMIT_HOOKS", "version", latest_release, "pre-commit/pre-commit-hooks"
    )
    lookup(
        "REV_MARKDOWNLINT_CLI",
        "version",
        latest_release,
        "igorshubovych/markdownlint-cli",
    )
    lookup("REV_ACTIONLINT", "version", latest_release, "rhysd/actionlint")
    # The shellcheck-py project publishes tags, not GitHub releases
    lookup("REV_SHELLCHECK_PY", "version", latest_tag, "shellcheck-py/shellcheck-py")
    lookup("REV_GITLEAKS", "version", latest_release, "gitleaks/gitleaks")
    # Optional hook groups (assets/hooks): looked up always, so a group can be
    # added later without a second run; unused values are simply not substituted.
    lookup("REV_TAPLO", "version", latest_release, "ComPWA/taplo-pre-commit")
    lookup("REV_BIOME", "version", biome_rev)
    biome_version = value.removeprefix("v")
    lookup("VER_BIOME", "version", lambda: biome_version)
    lookup("VER_HTMLHINT", "version", npm_latest, "htmlhint")
    for package in (
        "ruff",
        "codespell",
        "yamllint",
        "zizmor",
        "mypy",
        "pytest",
        "trivy",
    ):
        lookup(f"VER_{package.upper()}", "conda", conda_latest, package)
    # NSLS-II production pixi (/usr/bin/pixi), never newer, never older
    lookup("PIXI_VERSION", "version", production_pixi)
    # Node for the markdownlint hook: prek pins this exact LTS release
    # (NODE_VERSION) and pixi.toml constrains nodejs to the same major line.
    lookup("NODE_VERSION", "version", node_lts)
    node_major = value.split(".")[0]
    lookup("NODE_MAJOR", "major", lambda: node_major)
    lookup("NODE_NEXT_MAJOR", "major", lambda: str(int(node_major) + 1))
    lookup("SETUP_PIXI_VERSION", "version", latest_release, "prefix-dev/setup-pixi")
    lookup("SETUP_PIXI_SHA", "sha", tag_sha, "prefix-dev/setup-pixi", value)
    lookup("ACTIONS_CHECKOUT_MAJOR", "major", major_of_release, "actions/checkout")
    lookup("ACTIONS_CACHE_MAJOR", "major", major_of_release, "actions/cache")
    lookup("ACTIONS_SETUP_NODE_MAJOR", "major", major_of_release, "actions/setup-node")

    sys.stdout.write("\n".join(results) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
