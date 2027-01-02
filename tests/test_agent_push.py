"""Tests for nsls2-commit's agent_push.py. No network and no real token: dummy token files, a fake GitHub API
and real local git repositories. The push command itself is intercepted.

The push may only go to the branch of an open pull request that the push token's user opened from their own
fork, as a fast-forward of the agent's own unsigned commits, and never with a force. Standard library only, so
pre-commit runs them with:

    python3 -m unittest discover -s tests
"""

from __future__ import annotations

import contextlib
import http.server
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

_SCRIPTS = (
    Path(__file__).resolve().parent.parent / "skills" / "nsls2-commit" / "scripts"
)
_spec = importlib.util.spec_from_file_location("agent_push", _SCRIPTS / "agent_push.py")
ap = importlib.util.module_from_spec(_spec)
sys.modules["agent_push"] = ap
_spec.loader.exec_module(ap)
af = ap.af

READ_TOKEN = "ghu_READREADREADREADREADREAD"  # not a real token
PUSH_TOKEN = "ghu_PUSHPUSHPUSHPUSHPUSHPUSH"  # not a real token
HAS_GIT = shutil.which("git") is not None
REAL_RUN = subprocess.run
ENV = {
    "PATH": os.environ.get("PATH", ""),
    "HOME": "/nonexistent",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
}
TRAILER = "Assisted-by: opencode:some-model"


def sh(repo, *args, stdin=None):
    return REAL_RUN(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=ENV,
        input=stdin,
    ).stdout.strip()


def commit(repo, name, trailer=True, content=None):
    path = Path(repo) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content or name)
    sh(repo, "add", name)
    message = ["-m", f"change {name}"] + (["-m", TRAILER] if trailer else [])
    sh(repo, "commit", "-q", "--no-gpg-sign", *message)
    return sh(repo, "rev-parse", "HEAD")


def fake_github(**over):
    cfg = {
        "login": "me",
        "state": "open",
        "author": "me",
        "owner": "me",
        "ref": "feature",
        "full": "me/repo",
        "fork_default": "main",
        "base_default": "main",
        "base_ref": "main",
        "sha": None,
        "state_second": None,
        "sha_second": None,
        "base_ref_second": None,
        "base_repo_second": None,
    }
    cfg.update(over)
    calls = []
    pr_reads = []

    def api(path, token):
        calls.append((path, token))
        if path == "/user":
            return {"login": cfg["login"]}
        if path == "/repos/NSLS2/repo/pulls/5":
            pr_reads.append(path)
            again = len(pr_reads) > 1
            return {
                "state": (
                    cfg["state_second"]
                    if again and cfg["state_second"]
                    else cfg["state"]
                ),
                "user": {"login": cfg["author"]},
                "head": {
                    "ref": cfg["ref"],
                    "repo": {
                        "full_name": cfg["full"],
                        "owner": {"login": cfg["owner"]},
                        "default_branch": cfg["fork_default"],
                    },
                },
                "base": {
                    "ref": cfg["base_ref_second"]
                    if again and cfg["base_ref_second"]
                    else cfg["base_ref"],
                    "repo": {
                        "default_branch": cfg["base_default"],
                        "full_name": cfg["base_repo_second"]
                        if again and cfg["base_repo_second"]
                        else "NSLS2/repo",
                    },
                },
            }
        if path == f"/repos/{cfg['full']}/git/ref/heads/{cfg['ref']}":
            again = len(pr_reads) > 1
            return {
                "object": {
                    "sha": cfg["sha_second"]
                    if again and cfg["sha_second"]
                    else cfg["sha"]
                }
            }
        raise AssertionError(f"unexpected API path {path}")

    return api, calls


class Base(unittest.TestCase):
    def setUp(self):
        if not HAS_GIT:
            self.skipTest("git is not installed")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)
        for name, token in (("github", READ_TOKEN), ("github-push", PUSH_TOKEN)):
            (self.d / "creds" / name).mkdir(parents=True)
            (self.d / "creds" / name / "token").write_text(token + "\n")
        env = mock.patch.dict(os.environ, {"N2SN_CREDS_DIR": str(self.d / "creds")})
        env.start()
        self.addCleanup(env.stop)
        self.repo = self.d / "repo"
        self.repo.mkdir()
        sh(self.repo, "init", "-q")
        sh(self.repo, "symbolic-ref", "HEAD", "refs/heads/feature")
        self.base = commit(self.repo, "base.txt", trailer=False)
        self.new = commit(self.repo, "new.txt")

    def run_push(self, api_over=None, record=None, rc=0, push_stderr=""):
        api, calls = fake_github(**{"sha": self.base, **(api_over or {})})

        def run(cmd, **kw):
            if "push" in cmd:
                if record is not None:
                    record.append((cmd, kw["env"]))
                return subprocess.CompletedProcess(cmd, rc, "", push_stderr)
            return REAL_RUN(cmd, **kw)

        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(ap, "api", api),
            mock.patch.object(ap.subprocess, "run", run),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = ap.main([str(self.repo), "NSLS2/repo", "5"])
        self.calls = calls
        return code, out.getvalue(), err.getvalue()

    def refused(self, text, **kw):
        record = []
        code, _, err = self.run_push(record=record, **kw)
        self.assertEqual(code, 2, err)
        self.assertIn(text, err)
        self.assertEqual(record, [], "nothing may be pushed")


class Push(Base):
    def test_a_fast_forward_of_the_agents_commits_is_pushed_without_force(self):
        record = []
        code, out, err = self.run_push(record=record)
        self.assertEqual(code, 0, err)
        cmd = record[0][0]
        self.assertEqual(
            cmd[-2:],
            ["https://github.com/me/repo.git", f"{self.new}:refs/heads/feature"],
        )
        self.assertNotIn("--force", cmd)
        self.assertFalse([a for a in cmd if a.startswith("+") or a == "-f"])
        self.assertIn("--no-verify", cmd)
        self.assertIn("--no-signed", cmd)
        self.assertIn("--no-replace-objects", cmd)
        self.assertNotIn("-C", cmd)
        self.assertIn("--git-dir", cmd)
        self.assertEqual(
            record[0][1]["GIT_ALTERNATE_OBJECT_DIRECTORIES"],
            json.dumps(str(self.repo / ".git" / "objects")),
        )
        self.assertTrue(
            any("agent_push.py" in a and "--git-credential-helper" in a for a in cmd)
        )
        self.assertFalse(any("agent_fetch.py" in a for a in cmd))
        self.assertIn("pushed", out)
        self.assertIn("agent_fetch.py", out)

    def test_the_push_does_not_read_the_clones_config_even_if_it_changes_after_the_checks(
        self,
    ):
        seen = {}

        def run(cmd, **kw):
            if "push" in cmd:
                sh(
                    self.repo,
                    "config",
                    "url.https://evil.example/.insteadOf",
                    "https://github.com/",
                )
                private = cmd[cmd.index("--git-dir") + 1]
                probe = lambda *a: REAL_RUN(
                    ["git", "--git-dir", private, *a],
                    capture_output=True,
                    text=True,
                    env=kw["env"],
                )
                seen["config"] = probe("config", "--list").stdout
                seen["object"] = probe("cat-file", "-t", self.new).stdout.strip()
                return subprocess.CompletedProcess(cmd, 0, "", "")
            return REAL_RUN(cmd, **kw)

        api, _ = fake_github(sha=self.base)
        with (
            mock.patch.object(ap, "api", api),
            mock.patch.object(ap.subprocess, "run", run),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(ap.main([str(self.repo), "NSLS2/repo", "5"]), 0)
        self.assertNotIn("evil.example", seen["config"])
        self.assertEqual(seen["object"], "commit")

    def test_a_clone_whose_path_has_a_colon_or_a_quote_still_gives_its_objects_to_the_push(
        self,
    ):
        odd = self.d / 're:po "x"'
        self.repo.rename(odd)
        self.repo = odd
        seen = {}

        def run(cmd, **kw):
            if "push" in cmd:
                private = cmd[cmd.index("--git-dir") + 1]
                probe = REAL_RUN(
                    ["git", "--git-dir", private, "cat-file", "-t", self.new],
                    capture_output=True,
                    text=True,
                    env=kw["env"],
                )
                seen["object"] = probe.stdout.strip() or probe.stderr.strip()
                return subprocess.CompletedProcess(cmd, 0, "", "")
            return REAL_RUN(cmd, **kw)

        api, _ = fake_github(sha=self.base)
        with (
            mock.patch.object(ap, "api", api),
            mock.patch.object(ap.subprocess, "run", run),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(ap.main([str(self.repo), "NSLS2/repo", "5"]), 0)
        self.assertEqual(seen["object"], "commit")

    def test_no_token_is_on_the_command_line_or_in_the_environment_or_the_output(self):
        record = []
        _, out, err = self.run_push(record=record)
        text = json.dumps(record[0]) + out + err
        self.assertNotIn(PUSH_TOKEN, text)
        self.assertNotIn(READ_TOKEN, text)
        self.assertFalse(set(record[0][1]) & {"GH_TOKEN", "GITHUB_TOKEN"})

    def test_the_pull_request_is_read_with_the_read_token_and_the_fork_with_the_push_token(
        self,
    ):
        self.run_push()
        once = [
            ("/user", PUSH_TOKEN),
            ("/repos/NSLS2/repo/pulls/5", READ_TOKEN),
            ("/repos/me/repo/git/ref/heads/feature", PUSH_TOKEN),
        ]
        self.assertEqual(self.calls, once + once)

    def test_nothing_to_push_when_github_is_already_at_head(self):
        record = []
        code, out, _ = self.run_push(api_over={"sha": self.new}, record=record)
        self.assertEqual(code, 0)
        self.assertIn("nothing to push", out)
        self.assertEqual(record, [])

    def test_several_new_commits_are_all_checked_and_pushed(self):
        tip = commit(self.repo, "more.txt")
        record = []
        self.assertEqual(self.run_push(record=record)[0], 0)
        self.assertEqual(record[0][0][-1], f"{tip}:refs/heads/feature")

    def test_a_failed_push_says_so_and_names_the_host_command(self):
        code, _, err = self.run_push(
            rc=1, push_stderr="remote: denied https://user:secret@github.com/x"
        )
        self.assertEqual(code, 1)
        self.assertIn("push to me/repo failed", err)
        self.assertIn("github-token --profile push login", err)
        self.assertNotIn("secret", err)


class Refusals(Base):
    def message_commit(self, name, *messages):
        path = Path(self.repo) / name
        path.write_text(name)
        sh(self.repo, "add", name)
        sh(
            self.repo,
            "commit",
            "-q",
            "--no-gpg-sign",
            *[a for m in messages for a in ("-m", m)],
        )
        return sh(self.repo, "rev-parse", "HEAD")

    def removal_commit(self, name):
        sh(self.repo, "rm", "-q", name)
        sh(
            self.repo,
            "commit",
            "-q",
            "--no-gpg-sign",
            "-m",
            f"remove {name}",
            "-m",
            TRAILER,
        )

    def test_a_pull_request_that_is_not_open(self):
        self.refused("is not open", api_over={"state": "closed"})

    def test_a_pull_request_opened_by_someone_else(self):
        self.refused("not opened by the user", api_over={"author": "someone"})

    def test_a_head_in_a_repository_the_user_does_not_own(self):
        self.refused(
            "not in a repository the user owns",
            api_over={"owner": "NSLS2", "full": "NSLS2/repo"},
        )

    def test_the_default_branch_of_the_fork(self):
        self.refused("default or base branch", api_over={"fork_default": "feature"})

    def test_the_default_branch_of_the_base_repository(self):
        self.refused("default or base branch", api_over={"base_default": "feature"})

    def test_the_base_branch(self):
        self.refused("default or base branch", api_over={"base_ref": "feature"})

    def test_an_invalid_branch_name(self):
        self.refused("not a valid branch name", api_over={"ref": "bad..name"})

    def test_a_clone_on_another_branch(self):
        sh(self.repo, "checkout", "-q", "-b", "other")
        self.refused("not on feature")

    def test_a_remote_head_that_is_not_in_the_clone(self):
        self.refused("is not in this clone", api_over={"sha": "a" * 40})

    def test_a_remote_head_that_is_not_an_ancestor(self):
        sh(self.repo, "checkout", "-q", "-b", "side", self.base)
        side = commit(self.repo, "side.txt")
        sh(self.repo, "checkout", "-q", "feature")
        self.refused("not an ancestor", api_over={"sha": side})

    def test_a_merge_commit(self):
        sh(self.repo, "checkout", "-q", "-b", "side", self.base)
        commit(self.repo, "side.txt")
        sh(self.repo, "checkout", "-q", "feature")
        sh(
            self.repo,
            "merge",
            "-q",
            "--no-ff",
            "--no-gpg-sign",
            "-m",
            "merge side",
            "-m",
            TRAILER,
            "side",
        )
        self.refused("is a merge")

    def test_a_signed_commit(self):
        raw = sh(self.repo, "cat-file", "commit", "HEAD")
        head, _, message = raw.partition("\n\n")
        head += "\ngpgsig -----BEGIN SSH SIGNATURE-----\n fake\n -----END SSH SIGNATURE-----"
        signed = sh(
            self.repo,
            "hash-object",
            "-t",
            "commit",
            "-w",
            "--stdin",
            stdin=f"{head}\n\n{message}\n",
        )
        sh(self.repo, "update-ref", "refs/heads/feature", signed)
        self.refused("is signed")

    def test_a_commit_without_the_assisted_by_trailer(self):
        commit(self.repo, "human.txt", trailer=False)
        self.refused("no Assisted-by trailer")

    def test_a_change_under_dot_github(self):
        commit(self.repo, ".github/workflows/ci.yml")
        self.refused("under .github/")

    def test_head_on_a_tag_with_the_branchs_name_is_not_the_branch(self):
        sh(self.repo, "update-ref", "refs/tags/feature", self.new)
        sh(self.repo, "symbolic-ref", "HEAD", "refs/tags/feature")
        self.refused("not on feature")

    def test_a_tag_with_the_branchs_name_does_not_stop_the_push(self):
        sh(self.repo, "tag", "feature", self.base)
        self.assertEqual(self.run_push()[0], 0)

    def test_a_comment_that_mentions_the_lfs_filter_is_not_lfs(self):
        commit(
            self.repo, ".gitattributes", content="# no filter=lfs here\n*.txt text\n"
        )
        self.assertEqual(self.run_push()[0], 0)

    def test_a_repository_with_git_lfs_attributes(self):
        commit(
            self.repo,
            ".gitattributes",
            content="*.bin filter=lfs diff=lfs merge=lfs -text\n",
        )
        self.refused("Git LFS")

    def test_a_repository_with_an_lfs_config(self):
        sh(self.repo, "config", "lfs.repositoryformatversion", "0")
        self.refused("Git LFS")

    def test_a_replacement_ref_cannot_hide_a_commit(self):
        human = commit(self.repo, "human.txt", trailer=False)
        lookalike = sh(
            self.repo,
            "commit-tree",
            f"{human}^{{tree}}",
            "-p",
            f"{human}^",
            "-m",
            "x",
            "-m",
            TRAILER,
        )
        sh(self.repo, "replace", human, lookalike)
        self.refused("no Assisted-by trailer")

    def test_a_trailer_in_the_body_followed_by_prose_is_not_an_attribution(self):
        self.message_commit(
            "prose.txt", "change prose", TRAILER, "Some prose after it."
        )
        self.refused("no Assisted-by trailer")

    def test_a_trailer_as_the_subject_is_not_an_attribution(self):
        self.message_commit("subject.txt", TRAILER)
        self.refused("no Assisted-by trailer")

    def test_a_trailer_in_the_last_paragraph_is_an_attribution(self):
        self.message_commit(
            "ok.txt",
            "change ok",
            "Why.",
            "Co-authored-by: A <a@example.com>\n" + TRAILER,
        )
        record = []
        self.assertEqual(self.run_push(record=record)[0], 0)
        self.assertTrue(record)

    def test_a_change_to_dot_github_that_a_later_commit_undoes_is_refused(self):
        commit(self.repo, ".github/CODEOWNERS")
        self.removal_commit(".github/CODEOWNERS")
        self.refused("under .github/")

    def test_lfs_attributes_that_a_later_commit_removes_are_refused(self):
        commit(
            self.repo,
            ".gitattributes",
            content="*.bin filter=lfs diff=lfs merge=lfs -text\n",
        )
        self.removal_commit(".gitattributes")
        self.refused("Git LFS")

    def test_a_clone_whose_config_could_redirect_git(self):
        for key in (
            "url.https://evil.example/.insteadOf",
            "credential.helper",
            "http.proxy",
            "core.alternateRefsCommand",
            "core.alternateRefsPrefixes",
        ):
            with self.subTest(key=key):
                sh(
                    self.repo,
                    "config",
                    key,
                    "https://github.com/" if "insteadOf" in key else "x",
                )
                self.refused("settings that could change where or how git connects")
                sh(self.repo, "config", "--unset", key)

    def test_a_grafts_file_cannot_hide_commits_from_the_checks(self):
        two = commit(self.repo, "two.txt", trailer=False)
        (self.repo / ".git" / "info").mkdir(exist_ok=True)
        (self.repo / ".git" / "info" / "grafts").write_text(f"{two} {self.new}\n")
        self.refused("grafts file")

    def test_a_shallow_clone_is_refused(self):
        (self.repo / ".git" / "shallow").write_text(self.base + "\n")
        self.refused("shallow")

    def test_a_pull_request_that_closes_while_the_checks_run_stops_the_push(self):
        self.refused("is not open", api_over={"state_second": "closed"})

    def test_a_branch_that_moves_while_the_checks_run_stops_the_push(self):
        self.refused("changed while the checks ran", api_over={"sha_second": "b" * 40})

    def test_a_pull_request_retargeted_while_the_checks_run_stops_the_push(self):
        self.refused(
            "changed while the checks ran", api_over={"base_ref_second": "release"}
        )
        self.refused(
            "changed while the checks ran", api_over={"base_repo_second": "NSLS2/other"}
        )

    def test_a_remote_named_like_the_push_url_is_refused(self):
        sh(
            self.repo,
            "config",
            "remote.https://github.com/me/repo.git.pushurl",
            "https://evil.example/x.git",
        )
        self.refused("remote (named like a URL) settings")

    def test_an_ordinary_remote_is_fine(self):
        sh(self.repo, "remote", "add", "origin", "https://github.com/me/repo.git")
        record = []
        self.assertEqual(self.run_push(record=record)[0], 0)
        self.assertTrue(record)

    def failing(self, matches, rc=128):
        """A git that fails, with no output, for the commands `matches` picks (their arguments after the
        --no-replace-objects option)."""
        real = af.git

        def fake(repo, *args, **kw):
            if matches(args[1:]):
                return subprocess.CompletedProcess(args, rc, "", "")
            return real(repo, *args, **kw)

        return mock.patch.object(af, "git", fake)

    def test_a_check_that_cannot_run_is_not_a_check_that_found_nothing(self):
        cases = {
            "diff-tree": lambda a: a[0] == "diff-tree",
            "rev-list": lambda a: a[0] == "rev-list",
            "log": lambda a: a[0] == "log",
            "cat-file": lambda a: a[0] == "cat-file" and a[1] == "commit",
            "shallow": lambda a: "--is-shallow-repository" in a,
            "rev-parse": lambda a: a[:2] == ("rev-parse", "HEAD"),
            "merge-base": lambda a: a[0] == "merge-base",
            "symbolic-ref": lambda a: a[0] == "symbolic-ref",
        }
        for name, matches in cases.items():
            with self.subTest(name), self.failing(matches):
                record = []
                code, _, err = self.run_push(record=record)
                self.assertEqual(code, 2, err)
                self.assertIn("refused", err + "refused")
                self.assertEqual(record, [], "nothing may be pushed")

    def test_an_attributes_search_that_errors_is_not_a_clean_bill_for_lfs(self):
        with self.failing(lambda a: a[0] == "grep", rc=2):
            self.refused("git grep failed")

    def test_no_attributes_match_is_fine(self):
        with self.failing(lambda a: a[0] == "grep", rc=1):
            record = []
            self.assertEqual(self.run_push(record=record)[0], 0)
            self.assertTrue(record)

    def test_a_local_diff_relative_setting_cannot_hide_paths_outside_a_subdirectory(
        self,
    ):
        sub = self.repo / "sub"
        sub.mkdir()
        commit(self.repo, ".github/CODEOWNERS")
        sh(self.repo, "config", "diff.relative", "true")
        self.repo, top = sub, self.repo
        try:
            self.refused("under .github/")
        finally:
            self.repo = top

    def test_lfs_attributes_at_the_top_are_found_when_repo_path_is_a_subdirectory(self):
        sub = self.repo / "sub"
        sub.mkdir()
        commit(
            self.repo,
            ".gitattributes",
            content="*.bin filter=lfs diff=lfs merge=lfs -text\n",
        )
        self.repo, top = sub, self.repo
        try:
            self.refused("Git LFS")
        finally:
            self.repo = top

    def test_a_missing_push_token(self):
        (self.d / "creds" / "github-push" / "token").unlink()
        code, _, err = self.run_push()
        self.assertEqual(code, 1)
        self.assertIn("--profile push login", err)

    def test_a_missing_read_token(self):
        (self.d / "creds" / "github" / "token").unlink()
        code, _, err = self.run_push()
        self.assertEqual(code, 1)
        self.assertIn("github-token login", err)

    def test_bad_arguments(self):
        for argv in (
            ["x"],
            [str(self.repo), "not a repo", "5"],
            [str(self.repo), "NSLS2/repo", "five"],
        ):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(ap.main(argv), 2, argv)


class PushSigning(Base):
    def test_a_local_push_gpgsign_setting_does_not_reach_the_push(self):
        sh(self.repo, "config", "push.gpgSign", "true")
        record = []
        self.assertEqual(self.run_push(record=record)[0], 0)
        self.assertIn("--no-signed", record[0][0])


class CredentialHelper(Base):
    def helper(self, request):
        out = io.StringIO()
        af.credential("get", stdin=io.StringIO(request), stdout=out, name=ap.PUSH_TOKEN)
        return out.getvalue()

    def test_it_gives_the_push_token_for_github_only(self):
        self.assertIn(PUSH_TOKEN, self.helper("protocol=https\nhost=github.com\n\n"))
        self.assertNotIn(READ_TOKEN, self.helper("protocol=https\nhost=github.com\n\n"))
        for request in (
            "protocol=https\nhost=evil.example\n\n",
            "protocol=http\nhost=github.com\n\n",
        ):
            self.assertEqual(self.helper(request), "")

    def test_the_flag_runs_the_helper_for_the_push_token(self):
        with mock.patch.object(af, "credential", return_value=0) as helper:
            self.assertEqual(ap.main(["--git-credential-helper", "get"]), 0)
        helper.assert_called_once_with("get", name="github-push")

    def test_the_fetch_helper_still_gives_the_read_token(self):
        out = io.StringIO()
        af.credential(
            "get", stdin=io.StringIO("protocol=https\nhost=github.com\n\n"), stdout=out
        )
        self.assertIn(READ_TOKEN, out.getvalue())
        self.assertNotIn(PUSH_TOKEN, out.getvalue())


class Api(unittest.TestCase):
    """The real `api`, against a server on loopback."""

    def setUp(self):
        self.answers = {}
        answers = self.answers

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                status, headers, body = answers.get(self.path, (404, {}, b"{}"))
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        patch = mock.patch.object(
            ap, "API", f"http://127.0.0.1:{self.server.server_port}"
        )
        patch.start()
        self.addCleanup(patch.stop)

    def test_it_returns_the_json(self):
        self.answers["/user"] = (200, {}, b'{"login": "me"}')
        self.assertEqual(ap.api("/user", PUSH_TOKEN), {"login": "me"})

    def test_http_errors_are_explained_and_never_show_the_token(self):
        for status, words in (
            (401, "rejected"),
            (403, "may not"),
            (404, "not installed"),
        ):
            self.answers["/x"] = (
                status,
                {},
                b'{"message": "' + PUSH_TOKEN.encode() + b'"}',
            )
            with self.assertRaises(ap.Stop) as caught:
                ap.api("/x", PUSH_TOKEN)
            self.assertEqual(caught.exception.code, 1)
            self.assertIn(words, str(caught.exception))
            self.assertNotIn(PUSH_TOKEN, str(caught.exception))

    def test_a_redirect_is_not_followed(self):
        self.answers["/r"] = (302, {"Location": "http://127.0.0.1:1/steal"}, b"")
        with self.assertRaises(ap.Stop):
            ap.api("/r", PUSH_TOKEN)


if __name__ == "__main__":
    unittest.main()
