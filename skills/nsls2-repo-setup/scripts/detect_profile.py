#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Report the facts the nsls2-repo-setup audit needs, and the profile they suggest.

Usage: detect_profile.py [--json] [--no-git] [REPO_DIR]   (default: .)

Read-only; uses only the standard library. Looks at the tracked
files (``git ls-files``; ``--no-git`` walks the directory instead) and prints
``key: value`` lines, or JSON with ``--json``. In a new repository with no
tracked file yet it looks at the untracked files that git does not ignore,
and says so on standard error:

  python-dirs, node-dirs      directories with a Python project / package.json
  fastapi                     FastAPI is a dependency
  node[<dir>]                 per package.json: frameworks, test runner,
                              transformer, linters, npm scripts, Node source
  containerfiles, env-files, html-files, toml-files, shell-files, powershell-files
  pixi-manifests              every pixi manifest, and whether its lock is tracked
  pixi-in-pyproject           pyproject.toml files that hold pixi tables ([tool.pixi.*])
  yaml-custom-tags            tags such as !vault that check-yaml needs --unsafe for
  profiles                    suggested repository types (see references/profiles.md)
  js-tests                    the repository has JavaScript or TypeScript test files
  first-test                  languages with code but no tests: offer a first test
  hook-groups, workflows      suggested optional hook groups and workflows

The suggestions are a starting point: confirm them with the user.
"""

import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

SKIP_DIRS = {
    ".git",
    ".pixi",
    ".tools",
    "node_modules",
    ".venv",
    "__pycache__",
    "dist",
    "build",
    ".next",
    ".nuxt",
    ".turbo",
    "coverage",
}
CORE_TAGS = {
    "str",
    "int",
    "float",
    "bool",
    "null",
    "seq",
    "map",
    "binary",
    "timestamp",
    "set",
    "omap",
    "pairs",
}
QUOTED_RE = re.compile(r'"(?:[^"\\]|\\.)*"|\'(?:[^\']|\'\')*\'')
COMMENT_RE = re.compile(r"(^|\s)#.*$")
TEMPLATE_RE = re.compile(
    r"\{\{.*?\}\}|\{%.*?%\}"
)  # GitHub/Jinja expressions: !cancelled(), not x
# A tag is a node property: it comes where a node starts (after the indent and any
# "- " or "? ", after "key: ", after an anchor or another property, or in a flow
# collection after "[", "{", "," or ": "), never inside plain text such as
# `message: This is !important`.
PROPERTY_RE = re.compile(
    r"\s*(?:&\S+|(!<[^>\s]+>|!!?[A-Za-z][A-Za-z0-9_./:-]*))"
)  # an anchor, or a tag: shorthand (!vault, !!python/x) or verbatim (!<tag:example.org,2026:x>)
SEQUENCE_PREFIX_RE = re.compile(r"\s*(?:[-?]\s+)*")
IMPLICIT_KEY_RE = re.compile(r"[^\s#&!\[{][^#]*?:(?=\s|$)\s*")
YAML_CORE_PREFIX = "tag:yaml.org,2002:"
JS_TEST_RE = re.compile(
    r"\.(test|spec)\.[cm]?[jt]sx?$|(^|/)__tests__/.*\.[cm]?[jt]sx?$"
)
KEY_PREFIX_RE = re.compile(r"^\s*(?:-\s+)*")
BLOCK_RE = re.compile(r"(?::|^\s*-)\s*(?:![^\s]+\s+)?(?:&\S+\s+)?[|>][+-]?[0-9]?\s*$")


def git_files(root, *options):
    out = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", *options],
        check=True,
        capture_output=True,
    ).stdout.decode("utf-8", "surrogateescape")
    return sorted(p for p in out.split("\0") if p and (root / p).is_file())


def list_files(root, use_git):
    if use_git:
        try:
            files = git_files(root)
            if not files:
                # A new repository: nothing is tracked before the first commit.
                # Look at the files that would be added (untracked, not ignored).
                files = git_files(root, "--others", "--exclude-standard")
                if files:
                    print(
                        "detect_profile.py: no tracked files; looking at the "
                        "untracked files that git does not ignore",
                        file=sys.stderr,
                    )
            return files
        except (OSError, subprocess.CalledProcessError):
            pass
    files = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            files.append(os.path.relpath(os.path.join(dirpath, name), root))
    return sorted(files)


def read(root, rel):
    try:
        return (root / rel).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def directory(rel):
    return os.path.dirname(rel) or "."


def node_properties(code, pos):
    """(tags, position after them) for the anchors and tags that start at pos."""
    tags = []
    while match := PROPERTY_RE.match(code, pos):
        if match.group(1):
            tags.append(match.group(1))
        pos = match.end()
    return tags, pos


def line_tags(code):
    """The tags of one line of YAML (quotes, comments and expressions already removed)."""
    pos = SEQUENCE_PREFIX_RE.match(code).end()
    tags, pos = node_properties(code, pos)
    key = IMPLICIT_KEY_RE.match(code, pos)
    if key:
        found, pos = node_properties(code, key.end())
        tags += found
    # a flow collection: its nodes start after "[", "{", "," and ": "
    if not code[pos:].lstrip().startswith(("[", "{")):
        return tags
    depth = 0
    for i in range(pos, len(code)):
        char = code[i]
        if char in "[{":
            depth += 1
        elif char in "]}":
            depth = max(0, depth - 1)
        if depth and (
            char in "[{," or (char == ":" and code[i + 1 : i + 2] in ("", " ", "\t"))
        ):
            found, _ = node_properties(code, i + 1)
            tags += found
    return tags


def yaml_custom_tags(text):
    """Return the set of non-core YAML tags (!vault, !!python/object, ...) in text."""
    tags = set()
    block_indent = None
    for line in text.splitlines():
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        if block_indent is not None:
            if indent > block_indent:
                continue
            block_indent = None
        code = COMMENT_RE.sub("", TEMPLATE_RE.sub("", QUOTED_RE.sub('""', line)))
        for tag in line_tags(code):
            if tag.startswith("!!") and tag[2:] in CORE_TAGS:
                continue
            if tag.startswith("!<") and (
                tag[2:-1].removeprefix(YAML_CORE_PREFIX) in CORE_TAGS
                and tag[2:-1].startswith(YAML_CORE_PREFIX)
            ):
                continue
            tags.add(tag)
        block = BLOCK_RE.search(code)
        if block:
            # `- key: |` is a mapping key inside a sequence item: its text is indented past
            # the key's column, so a sibling key at that column ends the block scalar.
            block_indent = indent
            if code[block.start()] == ":":
                block_indent = len(KEY_PREFIX_RE.match(code).group(0))
    return tags


def node_facts(root, rel, filenames):
    try:
        data = json.loads(read(root, rel))
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    deps = {}
    for key in ("dependencies", "devDependencies", "peerDependencies"):
        if isinstance(data.get(key), dict):
            deps.update(data[key])
    base = directory(rel)
    prefix = "" if base == "." else base + "/"
    scripts = data.get("scripts") if isinstance(data.get("scripts"), dict) else {}
    engines = data.get("engines") if isinstance(data.get("engines"), dict) else {}

    def has(*names):
        return [n for n in names if n in deps]

    frameworks = has("next", "vite", "express", "react", "vue", "svelte", "typescript")
    if any("--ssr" in str(v) for v in scripts.values()):
        frameworks.append("vite-ssr")
    return {
        "dir": base,
        "type": data.get("type", "commonjs"),
        "frameworks": frameworks,
        "test-runner": has("jest", "vitest", "mocha", "@playwright/test"),
        "transformer": has(
            "babel-jest",
            "ts-jest",
            "@swc/jest",
            "@vitejs/plugin-react-swc",
            "@vitejs/plugin-react",
        ),
        "linters": has("@biomejs/biome", "eslint", "prettier", "husky"),
        "scripts": sorted(
            s for s in ("test", "typecheck", "build", "lint") if s in scripts
        ),
        "lockfile": "package-lock.json"
        if prefix + "package-lock.json" in filenames
        else "none",
        "node-version-source": [
            name for name in (".nvmrc", ".node-version") if prefix + name in filenames
        ]
        + (["engines.node"] if "node" in engines else []),
    }


def scan(root, use_git=True):
    root = Path(root)
    files = list_files(root, use_git)
    filenames = set(files)
    names = [os.path.basename(f) for f in files]

    def paths(pred):
        return [f for f in files if pred(f, os.path.basename(f))]

    result = {}
    manifests = paths(lambda f, n: n == "pixi.toml")
    pyproject_pixi = [
        f
        for f in paths(lambda f, n: n == "pyproject.toml")
        if re.search(r"^[ \t]*\[tool\.pixi[.\]]", read(root, f), re.MULTILINE)
    ]
    manifests += pyproject_pixi
    result["pixi-manifests"] = [
        {
            "manifest": m,
            "lock-tracked": f"{'' if directory(m) == '.' else directory(m) + '/'}pixi.lock"
            in filenames,
        }
        for m in sorted(manifests)
    ]
    result["pixi-in-pyproject"] = sorted(pyproject_pixi)

    py_markers = paths(
        lambda f, n: (
            n in ("pyproject.toml", "setup.py", "setup.cfg")
            or re.match(r"requirements.*\.txt$", n)
        )
    )

    def declares_python(manifest):
        """A pixi.toml with python among its top-level dependencies.

        The dependencies of a feature do not count: a lint-only manifest adds
        python to its dev feature for the helper scripts, which does not make
        the repository a Python project.
        """
        try:
            data = tomllib.loads(read(root, manifest))
        except tomllib.TOMLDecodeError:
            return False
        return "python" in data.get("dependencies", {})

    # A Python application whose only manifest is a pixi.toml (no pyproject.toml
    # and no requirements file): python is a dependency and its sources are there.
    pixi_python_dirs = {
        directory(m)
        for m in manifests
        if os.path.basename(m) == "pixi.toml"
        and declares_python(m)
        and any(
            f.endswith(".py")
            and (directory(m) == "." or f.startswith(directory(m) + "/"))
            for f in files
        )
    }
    py_dirs = sorted(
        {directory(f) for f in py_markers}
        | {directory(f) for f in files if f.endswith(".py") and "/" not in f}
        | pixi_python_dirs
    )
    result["python-dirs"] = py_dirs
    result["python-project"] = bool(pixi_python_dirs) or any(
        os.path.basename(f) in ("setup.py", "setup.cfg")
        or re.match(r"requirements.*\.txt$", os.path.basename(f))
        or (
            os.path.basename(f) == "pyproject.toml"
            and re.search(
                r"^\[(project|build-system|tool\.poetry)\]", read(root, f), re.MULTILINE
            )
        )
        for f in py_markers
    )
    result["python-tests"] = any(
        re.match(r"(test_.*|.*_test)\.py$", os.path.basename(f)) for f in files
    )
    dep_text = "\n".join(
        read(root, f)
        for f in files
        if os.path.basename(f)
        in ("pyproject.toml", "pixi.toml", "environment.yml", "environment.yaml")
        or re.match(r"requirements.*\.txt$", os.path.basename(f))
    )
    result["fastapi"] = bool(re.search(r"(?i)\bfastapi\b", dep_text))
    result["pytest"] = bool(re.search(r"(?i)\bpytest\b", dep_text)) or any(
        n in ("pytest.ini", "conftest.py") for n in names
    )
    result["mypy-config"] = bool(re.search(r"(?m)^\[tool\.mypy\]", dep_text)) or any(
        n in (".mypy.ini", "mypy.ini") for n in names
    )

    node = []
    for f in paths(lambda f, n: n == "package.json"):
        facts = node_facts(root, f, filenames)
        if facts:
            node.append(facts)
    result["node-dirs"] = [n["dir"] for n in node]
    result["node"] = {n["dir"]: n for n in node}
    # An installed runner does not mean there are tests: with none, jest exits 1.
    result["js-tests"] = any(JS_TEST_RE.search(f) for f in files)

    result["containerfiles"] = paths(
        lambda f, n: (
            n in ("Dockerfile", "Containerfile")
            or n.endswith((".dockerfile", ".containerfile"))
        )
    )
    result["env-files"] = paths(lambda f, n: re.match(r"\.env(\..+)?$", n) is not None)
    result["html-files"] = paths(lambda f, n: n.endswith((".html", ".htm")))
    result["toml-files"] = paths(
        lambda f, n: n.endswith(".toml") and n not in ("pixi.toml",)
    )
    result["shell-files"] = paths(lambda f, n: n.endswith((".sh", ".bash")))
    result["powershell-files"] = paths(
        lambda f, n: n.endswith((".ps1", ".psm1", ".psd1"))
    )
    result["editorconfig"] = ".editorconfig" in names
    result["existing-config"] = [
        f
        for f in (
            ".pre-commit-config.yaml",
            ".github/workflows/lint.yml",
            "AGENTS.md",
            "AI_DISCLOSURE.md",
            "LICENSE",
        )
        if f in filenames
    ]

    tags = {}
    for f in paths(lambda f, n: n.endswith((".yml", ".yaml"))):
        for tag in yaml_custom_tags(read(root, f)):
            tags.setdefault(tag, []).append(f)
    result["yaml-custom-tags"] = {t: sorted(fs) for t, fs in sorted(tags.items())}
    result["check-yaml-unsafe"] = bool(tags)

    profiles = []
    groups = []
    workflows = ["lint.yml", "pixi-lock.yml"]
    if result["python-project"]:
        profiles.append("fastapi-service" if result["fastapi"] else "python")
        groups.append("python-mypy")
        if result["python-tests"]:  # a pytest dependency alone: pytest exits 5
            groups.append("python-test")
            workflows.append("test.yml (python jobs)")
    for n in node:
        if "next" in n["frameworks"]:
            profiles.append("nextjs")
        elif "vite-ssr" in n["frameworks"] or (
            "vite" in n["frameworks"] and "express" in n["frameworks"]
        ):
            profiles.append("vite-ssr")
        else:
            profiles.append("javascript")
    if node:
        groups.append("js-biome")
        if result["js-tests"]:
            workflows.append("test.yml (js jobs)")
    if result["html-files"]:
        groups.append("html-htmlhint")
    if result["containerfiles"] or result["env-files"]:
        groups.append("containers")
    if (
        result["containerfiles"]
        or result["fastapi"]
        or any(p in profiles for p in ("vite-ssr", "nextjs"))
    ):
        groups.append("trivy")
        workflows.append("trivy.yml")
    optional = ["markdownlint-pre-push"]
    if result["editorconfig"]:
        optional.append("editorconfig")
    if result["toml-files"]:
        optional.append("toml-taplo")
    first_test = []
    if result["python-project"] and not result["python-tests"]:
        first_test.append("python")
    if node and not result["js-tests"]:
        first_test.append("js")
    result["first-test"] = first_test
    if not profiles:
        profiles.append("docs")
    result["profiles"] = sorted(set(profiles))
    result["hook-groups"] = sorted(set(groups))
    result["optional-hook-groups"] = sorted(set(optional))
    result["workflows"] = workflows
    return result


def join(values):
    return ",".join(values) or "-"


def render_node(directory_name, facts):
    return (
        f"node[{directory_name}]: type={facts['type']}"
        f" frameworks={join(facts['frameworks'])}"
        f" test-runner={join(facts['test-runner'])}"
        f" transformer={join(facts['transformer'])}"
        f" linters={join(facts['linters'])}"
        f" scripts={join(facts['scripts'])}"
        f" lockfile={facts['lockfile']}"
        f" node-version-source={join(facts['node-version-source'])}"
    )


def render(result):
    lines = []
    for key, value in result.items():
        if key == "node":
            lines.extend(render_node(name, facts) for name, facts in value.items())
        elif key == "pixi-manifests":
            manifests = ", ".join(
                f"{m['manifest']} (lock {'tracked' if m['lock-tracked'] else 'MISSING'})"
                for m in value
            )
            lines.append(f"pixi-manifests: {manifests or '-'}")
        elif key == "yaml-custom-tags":
            tags = "; ".join(
                f"{tag} in {', '.join(files[:3])}{' ...' if len(files) > 3 else ''}"
                for tag, files in value.items()
            )
            lines.append(f"yaml-custom-tags: {tags or '-'}")
        elif isinstance(value, bool):
            lines.append(f"{key}: {'yes' if value else 'no'}")
        elif isinstance(value, list):
            lines.append(f"{key}: {', '.join(value) or '-'}")
        else:
            lines.append(f"{key}: {value}")
    return "\n".join(lines)


def main(argv):
    as_json = "--json" in argv
    use_git = "--no-git" not in argv
    rest = [a for a in argv if not a.startswith("--")]
    root = Path(rest[0] if rest else ".")
    if not root.is_dir():
        print(f"detect_profile.py: not a directory: {root}", file=sys.stderr)
        return 2
    result = scan(root, use_git)
    print(json.dumps(result, indent=2) if as_json else render(result))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
