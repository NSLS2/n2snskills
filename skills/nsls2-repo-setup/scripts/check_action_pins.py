#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Check a repository's GitHub Actions pins and its pixi version.

Usage: check_action_pins.py [--pixi-version vX.Y.Z] [REPO_DIR]   (default: .)

1. Every ``pixi-version:`` in .github/workflows and .github/actions must be
   exactly the pixi NSLS-II runs in production (never newer, never older).
   Every pixi manifest (a pixi.toml, or a pyproject.toml with [tool.pixi]) must
   have a ``requires-pixi`` that excludes every pixi below the security floor
   (``SECURITY_FLOOR``, known vulnerabilities in older releases) and allows
   the production pixi. The operators >=, >, ==, ~=, <, <= and != are
   evaluated, joined by commas; any other form is reported as unverified.
   The production pixi itself must not be below the floor. The production
   version comes from production_pixi.py (/usr/bin/pixi, then
   NSLS2_PIXI_VERSION, then the site file) or ``--pixi-version``.
   This check is offline.
2. Every ``uses: owner/repo@<40-hex SHA>  # vX.Y.Z`` is looked up on GitHub: the
   tag in the comment must point to that SHA (a wrong comment, or a tag that
   has moved, is reported). Comments that are not a version (``# pinned by
   hand``) are skipped. A repository that GitHub redirects (renamed or
   transferred) is reported, with its new name; any other redirect is not
   followed and makes the check unverified. Queries api.github.com through the
   shared library (GH_TOKEN, or the sandbox's read-only GitHub token, is used
   if present).

Read-only; writes nothing. Exit status: 0 everything matches, 1 a mismatch was
found, 2 a lookup failed or something could not be verified (fail closed: an
unverified pin or requirement is never reported as fine). Uses only the standard
library and the shared library skills/_lib/n2sn_skills.py.
"""

import os
import re
import sys
import tomllib
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import http_json
import production_pixi as production_script

USES_RE = re.compile(
    r"^\s*(?:-\s*)?uses:\s*['\"]?([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)(/[^@\s'\"]*)?@([0-9a-f]{40})['\"]?\s*(?:#\s*(.*?))?\s*$"
)
VERSION_RE = re.compile(r"^v?[0-9]+(\.[0-9]+)*$")
PIXI_VERSION_RE = re.compile(
    r"""^\s*pixi-version:\s*(?:"([^"]*)"|'([^']*)'|([^\s#'"]*))\s*(?:#.*)?$"""
)
SETUP_PIXI_RE = re.compile(r"^(\s*)(-\s+)?uses:\s*['\"]?prefix-dev/setup-pixi@")
REQUIRES_LINE_RE = re.compile(r"^\s*requires-pixi\s*=")
TERM_RE = re.compile(r"(>=|<=|==|!=|~=|>|<)\s*([0-9]+(?:\.[0-9]+)*)")
# The first pixi release without the known vulnerabilities (the emSign CA
# incident). Raise it only for a pixi security fix, and keep the templates and
# references/pixi.md in step.
SECURITY_FLOOR = "0.82.1"
PRODUCTION_RE = re.compile(r"^v[0-9]+\.[0-9]+\.[0-9]+$")
SKIP_DIRS = {".git", ".pixi", ".tools", "node_modules", ".venv"}


class Renamed(NamedTuple):
    """The action's repository was renamed or transferred: `sha` is what the tag
    points to under its current name `current`."""

    sha: str | None
    current: str


def api(path):
    return http_json.get_json(f"https://api.github.com/{path}", github=True)


def tag_commit(repo, tag):
    """Commit SHA a tag points to (annotated tags are dereferenced), or None if absent."""
    try:
        obj = api(f"repos/{repo}/git/ref/tags/{tag}")["object"]
        if obj["type"] == "tag":
            obj = api(f"repos/{repo}/git/tags/{obj['sha']}")["object"]
        return obj["sha"]
    except http_json.NotFound:
        return None


def resolve_tag(repo, tag):
    """Commit SHA a tag points to, or None if there is no such tag. A repository
    GitHub redirects (renamed or transferred) gives a Renamed with the SHA under
    its current name. Any other redirect is not followed and raises Moved."""
    try:
        return tag_commit(repo, tag)
    except http_json.Moved as moved:
        current = http_json.renamed_to(moved)
        if current is None:
            raise
        return Renamed(tag_commit(current, tag), current)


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


def compare(a, b):
    """-1, 0 or 1; versions of different length are padded with zeros (0.83 == 0.83.0)."""
    size = max(len(a), len(b))
    a, b = a + (0,) * (size - len(a)), b + (0,) * (size - len(b))
    return (a > b) - (a < b)


def parse_spec(spec):
    """[(operator, version tuple)] for a comma-separated requirement, or None if
    any part is a form this check does not evaluate (wildcards, `|`, a bare version)."""
    terms = []
    for part in spec.split(","):
        match = TERM_RE.fullmatch(part.strip())
        if match is None:
            return None
        version = version_tuple(match.group(2))
        if match.group(1) == "~=" and len(version) < 2:
            return None
        terms.append((match.group(1), version))
    return terms


def satisfies(version, terms):
    for operator, ref in terms:
        order = compare(version, ref)
        if operator == "~=":  # >= ref, and the same release up to the last part
            size = len(ref) - 1
            ok = order >= 0 and compare(version[:size], ref[:size]) == 0
        else:
            ok = {
                ">=": order >= 0,
                ">": order > 0,
                "<=": order <= 0,
                "<": order < 0,
                "==": order == 0,
                "!=": order != 0,
            }[operator]
        if not ok:
            return False
    return True


def lower_bound(terms):
    """The version every allowed pixi is at or above, or None if the spec has no lower bound."""
    bounds = [v for op, v in terms if op in (">=", ">", "==", "~=")]
    if not bounds:
        return None
    best = bounds[0]
    for bound in bounds[1:]:
        if compare(bound, best) > 0:
            best = bound
    return best


def manifest_requirement(path):
    """(spec, line number) of the requires-pixi of a pixi manifest; spec is None when
    there is none, and the file is skipped (None) when it is not a pixi manifest."""
    text = path.read_text(encoding="utf-8", errors="replace")
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"{path}: not valid TOML ({exc})") from exc
    if path.name == "pyproject.toml":
        table = data.get("tool", {}).get("pixi")
        if not isinstance(table, dict):
            return None
    else:
        table = data
    workspace = table.get("workspace") or table.get("project") or {}
    spec = workspace.get("requires-pixi") if isinstance(workspace, dict) else None
    line = next(
        (
            n
            for n, text_line in enumerate(text.splitlines(), 1)
            if REQUIRES_LINE_RE.match(text_line)
        ),
        1,
    )
    return spec, line


def indent_of(line):
    return len(line) - len(line.lstrip())


def step_lines(lines, index, uses):
    """The lines of the step whose `uses:` line is lines[index], whatever the order
    of its keys: from the step's first line (the `- ` line above `uses:` when `with:`
    or `name:` come first) to the line before the next one that is less indented.
    `uses` is the SETUP_PIXI_RE match of that line."""
    column = len(uses.group(1)) + len(
        uses.group(2) or ""
    )  # where the step's keys start
    start = index
    if uses.group(2) is None:  # `uses:` is not on the `- ` line: look up for it
        for i in range(index - 1, -1, -1):
            line = lines[i]
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            if indent_of(line) >= column:
                start = i
                continue
            if line.lstrip().startswith("-"):
                start = i  # the step's first key shares this line with its dash
            break
    end = index + 1
    while end < len(lines):
        line = lines[end]
        if (
            line.strip()
            and not line.lstrip().startswith("#")
            and indent_of(line) < column
        ):
            break
        end += 1
    return lines[start:end]


def pixi_version_problems(where, lines, production):
    """The pixi-version lines that are not the production version (an empty value
    counts: setup-pixi then installs the latest pixi), and the setup-pixi steps
    that have no pixi-version at all."""
    problems = []
    for number, line in enumerate(lines, 1):
        match = PIXI_VERSION_RE.match(line)
        if match is None:
            continue
        value = next(group for group in match.groups() if group is not None)
        if value == "":
            problems.append(
                f"{where}:{number}: pixi-version is empty (setup-pixi then installs the"
                f" latest pixi), but NSLS-II production runs {production}"
            )
        elif value != production:
            problems.append(
                f"{where}:{number}: pixi-version is {value},"
                f" but NSLS-II production runs {production}"
            )
    for number, line in enumerate(lines, 1):
        step = SETUP_PIXI_RE.match(line)
        if step is None:
            continue
        step_text = step_lines(lines, number - 1, step)
        if not any(PIXI_VERSION_RE.match(later) for later in step_text):
            problems.append(
                f"{where}:{number}: this setup-pixi step has no pixi-version (it installs"
                f" the latest pixi); set it to {production}"
            )
    return problems


def check_pixi(root, production, unverified=None):
    """Return the pixi-version and requires-pixi problems under root. Requirements
    this check cannot evaluate are added to `unverified` (a list) when it is given."""
    problems = []
    unverified = [] if unverified is None else unverified
    floor = version_tuple(SECURITY_FLOOR)
    if compare(version_tuple(production), floor) < 0:
        problems.append(
            f"the production pixi {production} is below the security floor v{SECURITY_FLOOR}:"
            " do not pin CI to it; ask the maintainers to update the production pixi"
        )
    workflows = sorted(root.glob(".github/workflows/*.y*ml")) + sorted(
        root.glob(".github/actions/**/action.y*ml")
    )
    for path in workflows:
        text = path.read_text(encoding="utf-8", errors="replace")
        problems += pixi_version_problems(
            str(path.relative_to(root)), text.splitlines(), production
        )
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            if name not in ("pixi.toml", "pyproject.toml"):
                continue
            path = Path(dirpath) / name
            where = str(path.relative_to(root))
            try:
                found = manifest_requirement(path)
            except ValueError as exc:
                unverified.append(str(exc).replace(str(path), where))
                continue
            if found is None:
                continue
            spec, line = found
            advice = f'use ">={SECURITY_FLOOR}" or higher'
            if spec is None:
                problems.append(
                    f'{where}: no requires-pixi; add requires-pixi = ">={SECURITY_FLOOR}"'
                    " (the security floor)"
                )
                continue
            terms = parse_spec(spec) if isinstance(spec, str) else None
            if terms is None:
                unverified.append(
                    f'{where}:{line}: requires-pixi "{spec}" is not a form this check evaluates'
                    " (>=, >, ==, ~=, <, <= and != joined by commas are); check it by hand"
                )
                continue
            bound = lower_bound(terms)
            if bound is None:
                problems.append(
                    f'{where}:{line}: requires-pixi "{spec}" has no lower bound, so it admits'
                    f" pixi below the security floor {SECURITY_FLOOR}; {advice}"
                )
            elif compare(bound, floor) < 0:
                problems.append(
                    f'{where}:{line}: requires-pixi "{spec}" admits pixi below the security'
                    f" floor {SECURITY_FLOOR}; {advice}"
                )
            if not satisfies(version_tuple(production), terms):
                problems.append(
                    f'{where}:{line}: requires-pixi "{spec}" does not allow the production'
                    f" pixi {production}"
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
        where = f"{path.relative_to(root)}:{number}"
        if isinstance(actual, Renamed):
            mismatches.append(
                f"{where}: {repo} was renamed or moved to {actual.current}; update the"
                f" action's name (an old name can be taken over by someone else)"
            )
            actual = actual.sha
        if actual != sha:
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
    unverified = []
    try:
        production = production_pixi(override)
        problems = check_pixi(root, production, unverified)
        mismatches, checked = check(root)
    except (OSError, LookupError, ValueError) as exc:
        print(f"check_action_pins.py: lookup failed: {exc}", file=sys.stderr)
        return 2
    problems += mismatches
    for line in problems:
        print(line)
    for line in unverified:
        print(f"unverified: {line}")
    print(
        f"production pixi {production}; checked {checked} pinned action(s);"
        f" {len(problems)} problem(s), {len(unverified)} unverified",
        file=sys.stderr,
    )
    if problems:
        return 1
    return 2 if unverified else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
