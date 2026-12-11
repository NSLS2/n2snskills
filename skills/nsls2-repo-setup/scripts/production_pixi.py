#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Print the pixi version NSLS-II runs in production, as vX.Y.Z.

The `pixi-version:` of every GitHub Actions workflow must be exactly this
version, never a newer or an older one. The facility installs it from its own
package repository as /usr/bin/pixi; it changes only when the facility updates
the pixi on its production hosts. Read-only; the source used is named on stderr.

Order:

1. `/usr/bin/pixi --version`, by absolute path and never the pixi on PATH: a
   personal ~/.pixi/bin/pixi may be newer. A binary that prints anything other
   than "pixi X.Y.Z" is an error, not a reason to fall back.
2. NSLS2_PIXI_VERSION=vX.Y.Z, set by the caller, for a host without
   /usr/bin/pixi. An agent fills it from the satellite-read skill, which can
   show the pixi version the production hosts are offered (the site file says how).
3. PIXI_PRODUCTION_VERSION in the site file (`_site/nsls2.env`, read through
   the shared library), which the site keeps in step with its production hosts.

If none of them gives a version the script prints nothing on stdout, says where
to get it, and exits 1. It never guesses and never takes the latest release.
NSLS2_PIXI_BIN replaces /usr/bin/pixi (for tests only).

Usage: production_pixi.py
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

PIXI_BIN = "/usr/bin/pixi"
SITE_KEY = "PIXI_PRODUCTION_VERSION"
VERSION_RE = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")
OUTPUT_RE = re.compile(r"pixi ([0-9]+\.[0-9]+\.[0-9]+)")
LIB_DIR = Path(__file__).resolve().parents[2] / "_lib"


def from_binary(path: str) -> str | None:
    """The version `path --version` prints, or None if there is no such executable."""
    if not (os.path.isfile(path) and os.access(path, os.X_OK)):
        return None
    try:
        run = subprocess.run(
            [path, "--version"], capture_output=True, text=True, timeout=30, check=False
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"cannot run {path} --version: {exc}") from exc
    match = OUTPUT_RE.fullmatch(run.stdout.strip()) if run.returncode == 0 else None
    if match is None:
        raise ValueError(f"unexpected output from {path} --version")
    return f"v{match.group(1)}"


def from_environment(environ: dict[str, str]) -> str | None:
    value = environ.get("NSLS2_PIXI_VERSION")
    if not value:
        return None
    if VERSION_RE.fullmatch(value) is None:
        raise ValueError("NSLS2_PIXI_VERSION must look like vX.Y.Z")
    return value


def from_site_file(path: Path | None = None) -> str | None:
    """PIXI_PRODUCTION_VERSION from the site file, or None if there is no site file or no key."""
    sys.path.insert(0, str(LIB_DIR))
    import n2sn_skills as lib

    site_path = path or lib.default_site_file()
    if not site_path.is_file():
        return None
    try:
        return lib.SiteFile(site_path).optional(SITE_KEY, VERSION_RE)
    except lib.Exit as exc:
        raise ValueError(exc.message) from exc


def production_version(
    environ: dict[str, str] | None = None,
    binary: str = PIXI_BIN,
    site_file: Path | None = None,
) -> tuple[str, str]:
    """(version, source) for the production pixi; ValueError when it cannot be found."""
    environ = os.environ if environ is None else environ
    binary = environ.get("NSLS2_PIXI_BIN") or binary
    for source, find in (
        (binary, lambda: from_binary(binary)),
        ("NSLS2_PIXI_VERSION", lambda: from_environment(environ)),
        (f"{SITE_KEY} in the site file", lambda: from_site_file(site_file)),
    ):
        version = find()
        if version is not None:
            return version, source
    raise ValueError(
        f"no {binary}, no NSLS2_PIXI_VERSION and no {SITE_KEY} in the site file. "
        "Read the version from `/usr/bin/pixi --version` on an NSLS-II host, or from "
        "the satellite-read skill (the site file says how to look it up), and run "
        "again with NSLS2_PIXI_VERSION=vX.Y.Z."
    )


def main() -> int:
    try:
        version, source = production_version()
    except ValueError as exc:
        print(f"production_pixi.py: {exc}", file=sys.stderr)
        return 1
    print(f"production_pixi.py: {version} from {source}", file=sys.stderr)
    print(version)
    return 0


if __name__ == "__main__":
    sys.exit(main())
