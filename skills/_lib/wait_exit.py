#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Wait for a command block that the user runs, then print the end of its output.

Usage: wait_exit.py FILE.txt

An agent hands the user a block whose output goes to FILE with `tee` and whose last line is
`echo "exit=N" | tee -a FILE`. This waits for that line and prints the last 40 lines of FILE, so
the agent can start it once in the background, end its turn and carry on when the result arrives.

It reads nothing else: FILE must end in .txt and is printed only when its last line is exit=N,
which no credential file has. A file whose last change is more than a minute before this started
is ignored, so a rerun of the same block is not answered with the old result. It gives up after
30 minutes (exit 1).
"""

from __future__ import annotations

import re
import sys
import time
from pathlib import Path

POLL = 10
WAIT_SECONDS = 1800
STALE_SECONDS = 60
TAIL_BYTES = 65536
TAIL_LINES = 40
LINE_WIDTH = 300


def finished(path: Path, since: float) -> list[str] | None:
    """The lines of a file that was written after `since` and ends in exit=N, else None."""
    try:
        if not path.is_file() or path.stat().st_mtime < since:
            return None
        with path.open("rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - TAIL_BYTES))
            lines = f.read().decode(errors="replace").splitlines()
    except OSError:
        return None
    while lines and not lines[-1].strip():
        lines.pop()
    if lines and re.fullmatch(r"exit=\d+", lines[-1]):
        return lines
    return None


def main(argv: list[str]) -> int:
    if len(argv) != 2 or not argv[1].endswith(".txt"):
        print("usage: wait_exit.py FILE.txt", file=sys.stderr)
        return 2
    path = Path(argv[1])
    start = time.time()
    while True:
        lines = finished(path, start - STALE_SECONDS)
        if lines is not None:
            print("\n".join(line[:LINE_WIDTH] for line in lines[-TAIL_LINES:]))
            return 0
        if time.time() - start >= WAIT_SECONDS:
            print(
                f"no exit= line in {path} after {WAIT_SECONDS // 60} minutes",
                file=sys.stderr,
            )
            return 1
        time.sleep(POLL)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
