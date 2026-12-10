"""Tests for skills/_lib/wait_exit.py, which waits for the exit= line of a command block the user runs.

Files in a temporary directory, no network, standard library only. The poll interval and the wait are
shortened so a test that has to time out takes a second:

    python3 -m unittest discover -s tests
"""

from __future__ import annotations

import contextlib
import datetime as dt
import importlib.util
import io
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

if not hasattr(dt, "UTC"):  # added in Python 3.11
    raise unittest.SkipTest("the skill scripts need Python 3.11 or newer")

SCRIPT = Path(__file__).resolve().parent.parent / "skills" / "_lib" / "wait_exit.py"
spec = importlib.util.spec_from_file_location("wait_exit", SCRIPT)
wait_exit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wait_exit)


class WaitExit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        for name, value in (("POLL", 0.05), ("WAIT_SECONDS", 1)):
            old = getattr(wait_exit, name)
            setattr(wait_exit, name, value)
            self.addCleanup(setattr, wait_exit, name, old)

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = wait_exit.main(["wait_exit.py", *args])
        return rc, out.getvalue(), err.getvalue()

    def test_prints_the_tail_of_a_finished_file(self):
        f = self.dir / "out.txt"
        f.write_text("+ date\nMon\nexit=0\n")
        rc, out, _ = self.run_main(str(f))
        self.assertEqual((rc, out), (0, "+ date\nMon\nexit=0\n"))

    def test_the_exit_code_of_the_block_does_not_change_the_result(self):
        f = self.dir / "out.txt"
        f.write_text("boom\nexit=7\n")
        rc, out, _ = self.run_main(str(f))
        self.assertEqual((rc, out), (0, "boom\nexit=7\n"))

    def test_waits_for_a_file_that_is_not_there_yet(self):
        f = self.dir / "out.txt"
        timer = threading.Timer(0.3, lambda: f.write_text("work\nexit=0\n"))
        timer.start()
        self.addCleanup(timer.cancel)
        wait_exit.WAIT_SECONDS = 5
        rc, out, _ = self.run_main(str(f))
        self.assertEqual((rc, out), (0, "work\nexit=0\n"))

    def test_waits_while_the_exit_line_is_missing(self):
        f = self.dir / "out.txt"
        f.write_text("still running\n")
        rc, out, err = self.run_main(str(f))
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("no exit= line", err)

    def test_an_exit_line_that_is_not_the_last_line_does_not_count(self):
        f = self.dir / "out.txt"
        f.write_text("exit=0\nmore output\n")
        self.assertEqual(self.run_main(str(f))[0], 1)

    def test_blank_lines_after_the_exit_line_are_ignored(self):
        f = self.dir / "out.txt"
        f.write_text("a\nexit=0\n\n  \n")
        self.assertEqual(self.run_main(str(f))[:2], (0, "a\nexit=0\n"))

    def test_a_file_from_an_earlier_run_is_ignored(self):
        f = self.dir / "out.txt"
        f.write_text("old result\nexit=0\n")
        old = time.time() - 600
        os.utime(f, (old, old))
        rc, out, err = self.run_main(str(f))
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("no exit= line", err)

    def test_only_a_txt_file_is_read(self):
        f = self.dir / "token"
        f.write_text("secret\nexit=0\n")
        rc, out, err = self.run_main(str(f))
        self.assertEqual((rc, out), (2, ""))
        self.assertIn("usage", err)

    def test_wrong_number_of_arguments(self):
        self.assertEqual(self.run_main()[0], 2)
        self.assertEqual(self.run_main("a.txt", "b.txt")[0], 2)

    def test_a_directory_is_not_read(self):
        d = self.dir / "dir.txt"
        d.mkdir()
        self.assertEqual(self.run_main(str(d))[:2], (1, ""))

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs named pipes")
    def test_a_named_pipe_does_not_hang_it(self):
        p = self.dir / "pipe.txt"
        os.mkfifo(p)
        self.assertEqual(self.run_main(str(p))[:2], (1, ""))

    def test_prints_only_the_last_lines_and_cuts_long_ones(self):
        f = self.dir / "out.txt"
        f.write_text(
            "".join(f"line {i}\n" for i in range(100)) + "x" * 1000 + "\nexit=0\n"
        )
        rc, out, _ = self.run_main(str(f))
        lines = out.splitlines()
        self.assertEqual(rc, 0)
        self.assertEqual(len(lines), wait_exit.TAIL_LINES)
        self.assertEqual(lines[-1], "exit=0")
        self.assertEqual(lines[-2], "x" * wait_exit.LINE_WIDTH)
        self.assertEqual(lines[0], "line 62")

    def test_reads_only_the_end_of_a_large_file(self):
        f = self.dir / "out.txt"
        f.write_text("y" * (3 * wait_exit.TAIL_BYTES) + "\nlast\nexit=0\n")
        rc, out, _ = self.run_main(str(f))
        self.assertEqual((rc, out.splitlines()[-2:]), (0, ["last", "exit=0"]))


if __name__ == "__main__":
    unittest.main()
