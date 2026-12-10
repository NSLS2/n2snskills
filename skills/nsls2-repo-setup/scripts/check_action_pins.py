#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Check a repository's GitHub Actions pins and its pixi version.

Usage: check_action_pins.py [--pixi-version vX.Y.Z] [REPO_DIR]   (default: .)

1. Every ``pixi-version:`` in .github/workflows and .github/actions must be
   exactly the pixi NSLS-II runs in production (never newer, never older), and
   no ``requires-pixi`` floor in a pixi.toml or pyproject.toml may be above it.
   The production version comes from production_pixi.py (/usr/bin/pixi, then
   NSLS2_PIXI_VERSION, then the site file) or ``--pixi-version``.
   This check is offline.
2. Every ``uses: owner/repo@<40-hex SHA>  # vX.Y.Z`` is looked up on GitHub: the
   tag in the comment must point to that SHA (a wrong comment, or a tag that
   has moved, is reported). Comments that are not a version (``# pinned by
   hand``) are skipped. Queries api.github.com (GH_TOKEN is used if set).

Read-only; writes nothing. Exit status: 0 everything matches, 1 a mismatch was
found, 2 a lookup failed (fail closed: an unverified pin is never reported as
fine). Uses only the standard library.
"""

import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import production_pixi as production_script

USES_RE = re.compile(
    r"^\s*(?:-\s*)?uses:\s*['\"]?([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)(/[^@\s'\"]*)?@([0-9a-f]{40})['\"]?\s*(?:#\s*(.*?))?\s*$"
)
VERSION_RE = re.compile(r"^v?[0-9]+(\.[0-9]+)*$")
PIXI_VERSION_RE = re.compile(r"^\s*pixi-version:\s*['\"]?([^\s'\"#]+)['\"]?")
REQUIRES_RE = re.compile(r"^\s*requires-pixi\s*=\s*['\"]([^'\"]*)['\"]")
FLOOR_RE = re.compile(r">=\s*([0-9]+(?:\.[0-9]+)*)")
PRODUCTION_RE = re.compile(r"^v[0-9]+\.[0-9]+\.[0-9]+$")
SKIP_DIRS = {".git", ".pixi", ".tools", "node_modules", ".venv"}


def api(path):
    headers = {"Accept": "application/vnd.github+json"}
    token = os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(f"https://api.github.com/{path}", headers=headers)
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.load(response)


def resolve_tag(repo, tag):
    """Commit SHA a tag points to (annotated tags are dereferenced), or None if absent."""
    try:
        obj = api(f"repos/{repo}/git/ref/tags/{tag}")["object"]
        if obj["type"] == "tag":
            obj = api(f"repos/{repo}/git/tags/{obj['sha']}")["object"]
        return obj["sha"]
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def production_pixi(override=None):
    """The pixi version CI must use: the override, else production_pixi.py."""
    if override is not None:
        version = override
    else:
        version, source = production_script.production_version()
        sys.stderr.write(
            f"check_action_pins.py: production pixi {version} from {source}\n"
        )
    if not PRODUCTION_RE.match(version):
        raise ValueError(
            f"production pixi version must look like vX.Y.Z, not {version!r}"
        )
    return version


def version_tuple(text):
    return tuple(int(part) for part in text.lstrip("v").split("."))


def check_pixi(root, production):
    """Return the pixi-version and requires-pixi problems under root."""
    problems = []
    workflows = sorted(root.glob(".github/workflows/*.y*ml")) + sorted(
        root.glob(".github/actions/**/action.y*ml")
    )
    for path in workflows:
        text = path.read_text(encoding="utf-8", errors="replace")
        for number, line in enumerate(text.splitlines(), 1):
            match = PIXI_VERSION_RE.match(line)
            if match and match.group(1) != production:
                problems.append(
                    f"{path.relative_to(root)}:{number}: pixi-version is {match.group(1)},"
                    f" but NSLS-II production runs {production}"
                )
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            if name not in ("pixi.toml", "pyproject.toml"):
                continue
            path = Path(dirpath) / name
            text = path.read_text(encoding="utf-8", errors="replace")
            for number, line in enumerate(text.splitlines(), 1):
                match = REQUIRES_RE.match(line)
                floor = FLOOR_RE.search(match.group(1)) if match else None
                if floor and version_tuple(floor.group(1)) > version_tuple(production):
                    problems.append(
                        f"{path.relative_to(root)}:{number}: requires-pixi {match.group(1)} is above"
                        f" the production pixi {production}"
                    )
    return problems


def find_pins(root):
    """Yield (path, line number, repo, sha, version comment) for every pinned `uses:`."""
    files = sorted(root.glob(".github/workflows/*.y*ml")) + sorted(
        root.glob(".github/actions/**/action.y*ml")
    )
    for path in files:
        for number, line in enumerate(
            path.read_text(encoding="utf-8", errors="replace").splitlines(), 1
        ):
            match = USES_RE.match(line)
            if match:
                yield (
                    path,
                    number,
                    match.group(1),
                    match.group(3),
                    (match.group(4) or "").strip(),
                )


def check(root, resolve=None):
    """Return (mismatches, checked) for the pins under root."""
    resolve = resolve or resolve_tag
    cache = {}
    mismatches = []
    checked = 0
    for path, number, repo, sha, comment in find_pins(root):
        token = comment.split()[0] if comment else ""
        if not VERSION_RE.match(token):
            continue
        key = (repo, token)
        if key not in cache:
            cache[key] = resolve(repo, token)
        actual = cache[key]
        checked += 1
        if actual != sha:
            where = f"{path.relative_to(root)}:{number}"
            if actual is None:
                mismatches.append(
                    f"{where}: {repo}@{sha[:12]} is labelled {token}, but {repo} has no tag {token}"
                )
            else:
                mismatches.append(
                    f"{where}: {repo}@{sha[:12]} is labelled {token}, but {token} is {actual[:12]}"
                )
    return mismatches, checked


def main(argv):
    override = None
    args = list(argv)
    if "--pixi-version" in args:
        index = args.index("--pixi-version")
        if index + 1 >= len(args):
            print("check_action_pins.py: --pixi-version needs a value", file=sys.stderr)
            return 2
        override = args[index + 1]
        del args[index : index + 2]
    root = Path(args[0] if args else ".")
    if not root.is_dir():
        print(f"check_action_pins.py: not a directory: {root}", file=sys.stderr)
        return 2
    try:
        production = production_pixi(override)
        problems = check_pixi(root, production)
        mismatches, checked = check(root)
    except (urllib.error.URLError, TimeoutError, KeyError, ValueError) as exc:
        print(f"check_action_pins.py: lookup failed: {exc}", file=sys.stderr)
        return 2
    problems += mismatches
    for line in problems:
        print(line)
    print(
        f"production pixi {production}; checked {checked} pinned action(s);"
        f" {len(problems)} problem(s)",
        file=sys.stderr,
    )
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
