"""Tests for nsls2-commit's agent_fetch.py. No network and no real token: a dummy token file and local git repositories.

The credential helper must give the token for https://github.com only, git itself must ask nothing else of it, no
inherited configuration may reach the fetch, and a clone that could send the fetch elsewhere must be refused before
git runs. Standard library only, so pre-commit runs them with:

    python3 -m unittest discover -s tests
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SCRIPT = (
    Path(__file__).resolve().parent.parent
    / "skills"
    / "nsls2-commit"
    / "scripts"
    / "agent_fetch.py"
)
_spec = importlib.util.spec_from_file_location("agent_fetch", _SCRIPT)
af = importlib.util.module_from_spec(_spec)
sys.modules["agent_fetch"] = af
_spec.loader.exec_module(af)

TOKEN = "ghu_DUMMYDUMMYDUMMYDUMMYDUMMY"  # not a real token
HAS_GIT = shutil.which("git") is not None
REAL_RUN = (
    subprocess.run
)  # agent_fetch shares the subprocess module, so patches must call this


def ok_fetch(record=None):
    """A subprocess.run that answers the fetch itself (recording command and environment) and runs everything else."""

    def run(cmd, **kw):
        if "fetch" in cmd:
            if record is not None:
                record.append((cmd, kw["env"]))
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return REAL_RUN(cmd, **kw)

    return run


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)
        (self.d / "creds" / "github").mkdir(parents=True)
        (self.d / "creds" / "github" / "token").write_text(TOKEN + "\n")
        env = mock.patch.dict(os.environ, {"N2SN_CREDS_DIR": str(self.d / "creds")})
        env.start()
        self.addCleanup(env.stop)

    def helper(self, operation, request):
        out = io.StringIO()
        rc = af.credential(operation, stdin=io.StringIO(request), stdout=out)
        self.assertEqual(rc, 0)
        return out.getvalue()


class GithubRepo(unittest.TestCase):
    def test_github_urls(self):
        for url in (
            "git@github.com:NSLS2/n2snskills.git",
            "git@github.com:NSLS2/n2snskills",
            "ssh://git@github.com/NSLS2/n2snskills.git",
            "https://github.com/NSLS2/n2snskills.git",
            "https://github.com/NSLS2/n2snskills\n",
        ):
            self.assertEqual(af.github_repo(url), "NSLS2/n2snskills", url)

    def test_other_hosts_and_lookalikes_are_refused(self):
        for url in (
            "git@gitlab.com:NSLS2/x.git",
            "https://github.com.evil.example/NSLS2/x.git",
            "https://evil.example/github.com/NSLS2/x.git",
            "https://user:pw@github.com/NSLS2/x.git",
            "http://github.com/NSLS2/x.git",
            "file:///tmp/x",
            "https://github.com/NSLS2/x/y.git",
            "https://github.com/../x.git",
            "",
        ):
            self.assertIsNone(af.github_repo(url), url)


class CredentialHelper(Base):
    def test_gives_the_token_for_https_github_com(self):
        out = self.helper(
            "get", "protocol=https\nhost=github.com\npath=NSLS2/x.git\n\n"
        )
        self.assertEqual(out, f"username=x-access-token\npassword={TOKEN}\n")

    def test_gives_nothing_to_any_other_request(self):
        for request in (
            "protocol=https\nhost=evil.example\n\n",
            "protocol=http\nhost=github.com\n\n",
            "protocol=https\nhost=github.com.evil.example\n\n",
            "protocol=https\nhost=proxy.example.org\n\n",
            "host=github.com\n\n",
            "",
        ):
            self.assertEqual(self.helper("get", request), "", request)

    def test_store_and_erase_do_nothing(self):
        for op in ("store", "erase"):
            self.assertEqual(self.helper(op, "protocol=https\nhost=github.com\n\n"), "")

    def test_no_token_file_gives_nothing(self):
        (self.d / "creds" / "github" / "token").unlink()
        self.assertEqual(self.helper("get", "protocol=https\nhost=github.com\n\n"), "")


@unittest.skipUnless(HAS_GIT, "needs git")
class GitAsksTheHelper(Base):
    """git credential fill with the fetch's own -c options and environment: what git would send for a URL."""

    def fill(self, url):
        res = REAL_RUN(
            ["git", *af.config_args(), "credential", "fill"],
            input=f"url={url}\n\n",
            capture_output=True,
            text=True,
            env=af.child_env(),
            check=False,
            cwd=self.d,
        )
        return res.stdout + res.stderr

    def test_github_gets_the_token(self):
        self.assertIn(f"password={TOKEN}", self.fill("https://github.com/NSLS2/x.git"))

    def test_other_hosts_and_protocols_do_not(self):
        for url in (
            "https://evil.example/NSLS2/x.git",
            "http://github.com/NSLS2/x.git",
            "https://github.com.evil.example/x.git",
            "https://api.github.com/x",
        ):
            self.assertNotIn(TOKEN, self.fill(url), url)

    def test_a_helper_in_the_users_config_is_not_asked(self):
        marker = self.d / "asked"
        gitconfig = self.d / "gitconfig"
        gitconfig.write_text(
            f'[credential]\n\thelper = "!f() {{ touch {marker}; }}; f"\n'
            f'[credential "https://github.com/NSLS2"]\n\thelper = "!f() {{ touch {marker}; }}; f"\n'
        )
        with mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(gitconfig)}):
            out = self.fill("https://github.com/NSLS2/x.git")
        self.assertIn(f"password={TOKEN}", out)
        self.assertFalse(marker.exists())


@unittest.skipUnless(HAS_GIT, "needs git")
class Fetch(Base):
    def repo(self, url, extra_config=()):
        r = self.d / "repo"
        shutil.rmtree(r, ignore_errors=True)
        REAL_RUN(["git", "init", "-q", str(r)], check=True)
        REAL_RUN(["git", "-C", str(r), "remote", "add", "upstream", url], check=True)
        for key, value in extra_config:
            REAL_RUN(["git", "-C", str(r), "config", key, value], check=True)
        return r

    def run_fetch(self, repo, remote="upstream"):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = af.fetch(str(repo), remote)
        return rc, err.getvalue()

    def test_command_and_environment(self):
        repo = self.repo("git@github.com:NSLS2/demo.git")
        inherited = {
            "GIT_TRACE_CURL": "1",
            "GIT_TRACE_REDACT": "0",
            "GIT_CURL_VERBOSE": "1",
            "GIT_SSL_NO_VERIFY": "1",
            "GIT_TRACE2_EVENT": "1",
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "http.sslVerify",
            "GIT_CONFIG_VALUE_0": "false",
            "SSL_CERT_FILE": "/tmp/evil.pem",
            "CURL_CA_BUNDLE": "/tmp/evil.pem",
            "GIT_ALLOW_PROTOCOL": "https:http:file",
            "HTTPS_PROXY": "http://proxy.example:3128",
        }
        calls = []
        with (
            mock.patch.dict(os.environ, inherited),
            mock.patch.object(af.subprocess, "run", ok_fetch(calls)),
        ):
            rc, _ = self.run_fetch(repo)
        self.assertEqual(rc, 0)
        ((cmd, env),) = calls
        self.assertEqual(
            cmd[-2:],
            [
                "https://github.com/NSLS2/demo.git",
                "+refs/heads/*:refs/remotes/upstream/*",
            ],
        )
        for flag in (
            "--no-tags",
            "--no-recurse-submodules",
            "--no-write-fetch-head",
            "--no-auto-maintenance",
            "--prune",
            "--no-prune-tags",
        ):
            self.assertIn(flag, cmd)
        joined = " ".join(cmd) + " "
        for setting in (
            "credential.helper= ",
            "protocol.allow=never",
            "protocol.https.allow=always",
            "core.hooksPath=/dev/null",
            "http.extraHeader= ",
            "http.sslVerify=true",
            "http.cookieFile= ",
            "http.saveCookies=false",
        ):
            self.assertIn(setting, joined)
        self.assertNotIn(TOKEN, joined)
        for var in inherited:
            if var not in ("HTTPS_PROXY", "GIT_ALLOW_PROTOCOL"):
                self.assertNotIn(var, env)
        self.assertEqual(env["GIT_ALLOW_PROTOCOL"], "https")
        self.assertEqual(
            env["HTTPS_PROXY"], "http://proxy.example:3128"
        )  # a CONNECT proxy; TLS is still verified
        self.assertEqual(env["GIT_CONFIG_NOSYSTEM"], "1")
        self.assertEqual(env["GIT_CONFIG_GLOBAL"], os.devnull)
        self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")
        self.assertFalse(Path(env["HOME"]).exists())  # no ~/.netrc for libcurl

    def test_remote_not_on_github_is_refused_without_printing_its_url(self):
        rc, err = self.run_fetch(
            self.repo("https://someone:s3cret-token@gitlab.com/NSLS2/demo.git")
        )
        self.assertEqual(rc, 2)
        self.assertIn("not a github.com repository", err)
        self.assertNotIn("s3cret-token", err)
        self.assertNotIn("gitlab.com", err)

    def test_local_settings_that_change_the_connection_are_refused(self):
        for key, value in (
            ("http.sslVerify", "false"),
            ("http.https://github.com/.extraHeader", "Authorization: x"),
            ("http.curloptResolve", "github.com:443:192.0.2.1"),
            ("http.cookieFile", "/tmp/c"),
            ("credential.helper", "store"),
            ("protocol.http.allow", "always"),
            ("include.path", "/tmp/x"),
            ("includeIf.gitdir:/.path", "/tmp/x"),
            ("core.sshCommand", "evil"),
            ("url.https://evil.example/.insteadOf", "https://github.com/"),
            ("url.file:///tmp/.insteadOf", "https://github.com/"),
        ):
            with self.subTest(key=key):
                rc, err = self.run_fetch(
                    self.repo("git@github.com:NSLS2/demo.git", [(key, value)])
                )
                self.assertEqual(rc, 2)
                self.assertIn("refused", err)
                self.assertIn("fetch upstream", err)

    def test_worktree_config_is_checked_too(self):
        repo = self.repo(
            "git@github.com:NSLS2/demo.git", [("extensions.worktreeConfig", "true")]
        )
        REAL_RUN(
            [
                "git",
                "-C",
                str(repo),
                "config",
                "--worktree",
                "http.sslCAInfo",
                "/tmp/evil.pem",
            ],
            check=True,
        )
        rc, err = self.run_fetch(repo)
        self.assertEqual(rc, 2)
        self.assertIn("http settings", err)

    def test_settings_in_an_included_file_are_checked_too(self):
        included = self.d / "included.cfg"
        included.write_text("[http]\n\tsslVerify = false\n")
        rc, err = self.run_fetch(
            self.repo(
                "git@github.com:NSLS2/demo.git", [("include.path", str(included))]
            )
        )
        self.assertEqual(rc, 2)
        self.assertIn("http settings", err)

    def test_a_refused_setting_name_with_credentials_is_not_printed(self):
        repo = self.repo(
            "git@github.com:NSLS2/demo.git",
            [("url.https://user:pa55word@example.org/.insteadOf", "https://x/")],
        )
        rc, err = self.run_fetch(repo)
        self.assertEqual(rc, 2)
        self.assertIn("url settings", err)
        self.assertNotIn("pa55word", err)
        self.assertNotIn("example.org", err)

    def test_credentials_in_git_messages_are_redacted(self):
        repo = self.repo("git@github.com:NSLS2/demo.git")

        def proxy_error(cmd, **kw):
            if "fetch" in cmd:
                return subprocess.CompletedProcess(
                    cmd,
                    128,
                    "",
                    "fatal: unable to access: proxy http://bob:pr0xy-pw@proxy.example:3128/x\n",
                )
            return REAL_RUN(cmd, **kw)

        with mock.patch.object(af.subprocess, "run", proxy_error):
            rc, err = self.run_fetch(repo)
        self.assertEqual(rc, 1)
        self.assertNotIn("pr0xy-pw", err)
        self.assertIn("http://REDACTED@proxy.example", err)

    def test_passwords_with_an_at_sign_are_redacted_whole(self):
        with mock.patch.dict(
            os.environ, {"HTTPS_PROXY": "http://bob:p@ss@proxy.example:3128"}
        ):
            out = af.redact(
                "proxy http://bob:p@ss@proxy.example:3128 failed; see http://al:x@y@other.example/z"
            )
        self.assertNotIn("p@ss", out)
        self.assertNotIn("ss@proxy", out)
        self.assertNotIn("x@y", out)
        self.assertIn("proxy.example:3128", out)
        self.assertIn("other.example/z", out)

    def test_proxy_credentials_without_a_scheme_are_redacted(self):
        repo = self.repo("git@github.com:NSLS2/demo.git")
        proxy = "bob:dummy-password@proxy.example:bad"

        def bad_proxy(cmd, **kw):
            if "fetch" in cmd:
                return subprocess.CompletedProcess(
                    cmd,
                    128,
                    "",
                    f"fatal: Unsupported proxy syntax in '{proxy}': Port number was not a number\n",
                )
            return REAL_RUN(cmd, **kw)

        with (
            mock.patch.dict(os.environ, {"HTTPS_PROXY": proxy}),
            mock.patch.object(af.subprocess, "run", bad_proxy),
        ):
            rc, err = self.run_fetch(repo)
        self.assertEqual(rc, 1)
        self.assertNotIn("dummy-password", err)
        self.assertIn("REDACTED@proxy.example", err)

    def fetch_output(self, repo):
        out = io.StringIO()
        with (
            mock.patch.object(af.subprocess, "run", ok_fetch()),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(af.fetch(str(repo), "upstream"), 0)
        return out.getvalue()

    def test_a_push_url_to_another_repository_is_reported(self):
        repo = self.repo("git@github.com:NSLS2/demo.git")
        REAL_RUN(
            [
                "git",
                "-C",
                str(repo),
                "remote",
                "set-url",
                "--push",
                "upstream",
                "git@github.com:me/demo.git",
            ],
            check=True,
        )
        self.assertIn(
            "upstream pushes to me/demo, not NSLS2/demo", self.fetch_output(repo)
        )

    def test_same_fetch_and_push_repository_gives_no_note(self):
        self.assertNotIn(
            "note:", self.fetch_output(self.repo("git@github.com:NSLS2/demo.git"))
        )

    def test_harmless_local_settings_are_allowed(self):
        repo = self.repo(
            "git@github.com:NSLS2/demo.git",
            [
                ("core.fsmonitor", "true"),
                ("user.name", "A"),
                ("remote.upstream.prune", "true"),
            ],
        )
        with mock.patch.object(af.subprocess, "run", ok_fetch()):
            self.assertEqual(self.run_fetch(repo)[0], 0)

    def test_the_users_global_config_is_not_read(self):
        gitconfig = self.d / "gitconfig"
        gitconfig.write_text(
            '[http]\n\tsslVerify = false\n[url "https://evil.example/"]\n\tinsteadOf = x\n'
        )
        repo = self.repo("git@github.com:NSLS2/demo.git")
        calls = []
        with (
            mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(gitconfig)}),
            mock.patch.object(af.subprocess, "run", ok_fetch(calls)),
        ):
            self.assertEqual(self.run_fetch(repo)[0], 0)
        env = calls[0][1]
        seen = REAL_RUN(
            ["git", "config", "--get", "http.sslVerify"],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(seen.stdout, "")

    def test_unknown_remote_and_odd_names_are_refused(self):
        repo = self.repo("git@github.com:NSLS2/demo.git")
        self.assertEqual(self.run_fetch(repo, "origin")[0], 2)
        self.assertEqual(self.run_fetch(repo, "-c")[0], 2)
        self.assertEqual(self.run_fetch(repo, "a b")[0], 2)

    def test_a_failed_fetch_hands_the_user_a_command(self):
        repo = self.repo("git@github.com:NSLS2/demo.git")

        def failing(cmd, **kw):
            if "fetch" in cmd:
                return subprocess.CompletedProcess(cmd, 128, "", "fatal: not found\n")
            return REAL_RUN(cmd, **kw)

        with mock.patch.object(af.subprocess, "run", failing):
            rc, err = self.run_fetch(repo)
        self.assertEqual(rc, 1)
        self.assertIn(f"git -C {repo} fetch upstream", err)


@unittest.skipUnless(HAS_GIT, "needs git")
class FastForward(Base):
    def git(self, repo, *args):
        return REAL_RUN(
            [
                "git",
                "-C",
                str(repo),
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@example.org",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def clone(self):
        """A clone on branch work whose upstream/work is one commit ahead (set by hand, no network)."""
        r = self.d / "repo"
        shutil.rmtree(r, ignore_errors=True)
        REAL_RUN(["git", "init", "-q", "-b", "work", str(r)], check=True)
        self.git(r, "commit", "-q", "--allow-empty", "-m", "one")
        self.git(r, "update-ref", "refs/remotes/upstream/work", "HEAD")
        self.git(r, "commit", "-q", "--allow-empty", "-m", "two")
        self.git(r, "update-ref", "refs/remotes/upstream/work", "HEAD")
        self.git(r, "reset", "-q", "--hard", "HEAD~1")
        return r

    def ff(self, repo):
        with (
            contextlib.redirect_stderr(io.StringIO()) as err,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            rc = af.fast_forward(repo, "upstream")
        return rc, err.getvalue()

    def test_moves_the_branch_forward(self):
        r = self.clone()
        self.assertEqual(self.ff(r)[0], 0)
        self.assertEqual(
            self.git(r, "rev-parse", "HEAD"), self.git(r, "rev-parse", "upstream/work")
        )

    def test_a_diverged_branch_is_left_alone(self):
        r = self.clone()
        self.git(r, "commit", "-q", "--allow-empty", "-m", "mine")
        head = self.git(r, "rev-parse", "HEAD")
        rc, err = self.ff(r)
        self.assertEqual(rc, 3)
        self.assertIn(f"git -C {r} merge refs/remotes/upstream/work", err)
        self.assertEqual(self.git(r, "rev-parse", "HEAD"), head)

    def test_a_branch_ahead_of_its_counterpart_is_not_reported_as_moved(self):
        r = self.clone()
        self.git(r, "merge", "-q", "--ff-only", "upstream/work")
        self.git(r, "commit", "-q", "--allow-empty", "-m", "mine")
        self.assertEqual(self.ff(r)[0], 3)

    def test_a_tag_with_the_branch_name_does_not_confuse_it(self):
        r = self.clone()
        self.git(r, "tag", "work", "HEAD")
        self.assertEqual(self.ff(r)[0], 0)
        self.assertEqual(
            self.git(r, "rev-parse", "HEAD"), self.git(r, "rev-parse", "upstream/work")
        )

    def test_any_setting_outside_the_harmless_list_sends_the_merge_to_the_user(self):
        for key, value in [
            ("filter.lfs.clean", "cat"),
            ("filter.lfs.process", "cat"),
            ("filter.lfs.smudge", "cat"),
            ("merge.verifySignatures", "true"),
            ("gpg.program", "true"),
            ("branch.work.mergeOptions", "--squash"),
            ("merge.autostash", "true"),
            ("merge.x.driver", "true"),
            ("core.fsmonitor", "true"),
            ("core.hooksPath", "/tmp"),
            ("core.pager", "true"),
            ("core.attributesFile", "/tmp/a"),
            ("maintenance.prefetch.enabled", "true"),
            ("diff.external", "true"),
            ("include.path", "/tmp/x"),
            ("lfs.url", "https://example.org/lfs"),
            ("url.https://x/.insteadOf", "y"),
        ]:
            with self.subTest(key=key):
                r = self.clone()
                self.git(r, "config", key, value)
                head = self.git(r, "rev-parse", "HEAD")
                rc, err = self.ff(r)
                self.assertEqual(rc, 3)
                self.assertIn("merge refs/remotes/upstream/work", err)
                self.assertEqual(self.git(r, "rev-parse", "HEAD"), head)

    def test_a_filter_program_never_runs(self):
        r = self.clone()
        marker = self.d / "filter-ran"
        self.git(r, "config", "filter.lfs.smudge", f"touch {marker}; cat")
        self.assertEqual(self.ff(r)[0], 3)
        self.assertFalse(marker.exists())

    def test_the_usual_clone_settings_are_accepted(self):
        r = self.clone()
        for key, value in [
            ("core.filemode", "true"),
            ("core.bare", "false"),
            ("remote.upstream.url", "git@github.com:NSLS2/demo.git"),
            ("remote.upstream.fetch", "+refs/heads/*:refs/remotes/upstream/*"),
            ("branch.work.remote", "upstream"),
            ("branch.work.merge", "refs/heads/work"),
            ("branch.work.rebase", "true"),
            ("user.name", "t"),
            ("commit.gpgsign", "true"),
        ]:
            self.git(r, "config", key, value)
        self.assertEqual(self.ff(r)[0], 0)

    def test_the_names_of_refused_settings_are_not_printed(self):
        r = self.clone()
        self.git(r, "config", "url.https://user:pw@example.org/.insteadOf", "y")
        self.assertNotIn("pw", self.ff(r)[1])

    def merge_calls(self, repo):
        """Run --ff and return the (args, env) of the git merge."""
        seen = []
        real = af.git

        def recording(r, *args, **kw):
            if "merge" in args and "--ff-only" in args:
                seen.append((args, kw["env"]))
            return real(r, *args, **kw)

        with mock.patch.object(af, "git", recording):
            self.ff(repo)
        return seen

    def test_the_merge_switches_off_what_could_run_a_program(self):
        r = self.clone()
        ((args, _),) = self.merge_calls(r)
        for want in (
            "core.hooksPath=/dev/null",
            "core.fsmonitor=false",
            "maintenance.auto=false",
            "gc.auto=0",
            "--no-verify-signatures",
            "--no-overwrite-ignore",
            "--no-squash",
            "--no-autostash",
        ):
            self.assertIn(want, args)

    def test_the_merge_gets_no_credentials_directory(self):
        r = self.clone()
        with mock.patch.dict(
            os.environ,
            {
                "N2SN_CREDS_DIR": "/creds",
                "XDG_RUNTIME_DIR": "/run/u",
                "HTTPS_PROXY": "http://p:1",
            },
        ):
            ((_, env),) = self.merge_calls(r)
        for name in ("N2SN_CREDS_DIR", "XDG_RUNTIME_DIR", "HTTPS_PROXY"):
            self.assertNotIn(name, env)
        self.assertNotIn("GIT_LFS_SKIP_SMUDGE", env)

    def lfs_clone(self):
        """A Git LFS clone: its own config holds only lfs.repositoryformatversion; upstream/work adds an LFS pointer."""
        r = self.clone()
        self.git(r, "config", "lfs.repositoryformatversion", "0")
        (r / ".gitattributes").write_text("*.bin filter=lfs -text\n")
        self.git(r, "add", ".gitattributes")
        self.git(r, "commit", "-q", "-m", "attributes")
        base = self.git(r, "rev-parse", "HEAD")
        self.pointer = f"version https://git-lfs.github.com/spec/v1\noid sha256:{'ab' * 32}\nsize 5\n"
        (r / "a.bin").write_text(self.pointer)
        self.git(r, "add", "-f", "a.bin")
        self.git(r, "commit", "-q", "-m", "adds a.bin")
        self.git(r, "update-ref", "refs/remotes/upstream/work", "HEAD")
        self.git(r, "reset", "-q", "--hard", base)
        return r

    @unittest.skipUnless(shutil.which("git-lfs"), "needs git-lfs")
    def test_a_git_lfs_clone_is_fast_forwarded_without_a_download(self):
        r = self.lfs_clone()
        with mock.patch.dict(os.environ, {"N2SN_CREDS_DIR": "/creds"}):
            ((args, env),) = self.merge_calls(r)
        self.assertEqual(env["GIT_LFS_SKIP_SMUDGE"], "1")
        self.assertNotIn("N2SN_CREDS_DIR", env)
        self.assertIn("filter.lfs.process=git-lfs filter-process", args)
        self.assertEqual(
            self.git(r, "rev-parse", "HEAD"), self.git(r, "rev-parse", "upstream/work")
        )
        self.assertEqual((r / "a.bin").read_text(), self.pointer)

    @unittest.skipUnless(shutil.which("git-lfs"), "needs git-lfs")
    def test_a_git_lfs_clone_is_told_to_pull_the_files(self):
        r = self.lfs_clone()
        rc, err = self.ff(r)
        self.assertEqual(rc, 0)
        self.assertIn("git lfs pull", err)

    def test_an_ignored_local_file_is_not_overwritten(self):
        r = self.clone()
        self.git(r, "update-ref", "-d", "refs/remotes/upstream/work")
        (r / ".gitignore").write_text("f\n")
        self.git(r, "add", ".gitignore")
        self.git(r, "commit", "-q", "-m", "ignore f")
        base = self.git(r, "rev-parse", "HEAD")
        (r / "f").write_text("theirs")
        self.git(r, "add", "-f", "f")
        self.git(r, "commit", "-q", "-m", "track f")
        self.git(r, "update-ref", "refs/remotes/upstream/work", "HEAD")
        self.git(r, "reset", "-q", "--hard", base)
        (r / "f").write_text("mine")
        self.assertEqual(self.ff(r)[0], 3)
        self.assertEqual(self.git(r, "rev-parse", "HEAD"), base)
        self.assertEqual((r / "f").read_text(), "mine")

    def test_the_handover_uses_the_full_ref_when_a_tag_has_the_short_name(self):
        r = self.clone()
        self.git(r, "commit", "-q", "--allow-empty", "-m", "mine")
        self.git(r, "tag", "upstream/work", "HEAD")
        rc, err = self.ff(r)
        self.assertEqual(rc, 3)
        self.assertIn(f"git -C {r} merge refs/remotes/upstream/work", err)

    def test_git_output_is_redacted(self):
        r = self.clone()
        real = af.git

        def leaky(repo, *args, **kw):
            if "merge" in args and "--ff-only" in args:
                return subprocess.CompletedProcess(
                    args, 1, "", "error: https://user:hunter2@example.org/x failed\n"
                )
            return real(repo, *args, **kw)

        with mock.patch.object(af, "git", leaky):
            rc, err = self.ff(r)
        self.assertEqual(rc, 3)
        self.assertNotIn("hunter2", err)

    def test_a_branch_without_a_remote_counterpart_is_left_alone(self):
        r = self.clone()
        self.git(r, "switch", "-q", "-c", "other")
        self.assertEqual(self.ff(r)[0], 3)

    def test_local_changes_that_would_be_overwritten_stop_it(self):
        r = self.clone()
        self.git(r, "update-ref", "-d", "refs/remotes/upstream/work")
        (r / "f").write_text("a")
        self.git(r, "add", "f")
        self.git(r, "commit", "-q", "-m", "adds f")
        self.git(r, "update-ref", "refs/remotes/upstream/work", "HEAD")
        self.git(r, "reset", "-q", "--hard", "HEAD~1")
        (r / "f").write_text("mine")
        head = self.git(r, "rev-parse", "HEAD")
        self.assertEqual(self.ff(r)[0], 3)
        self.assertEqual(self.git(r, "rev-parse", "HEAD"), head)
        self.assertEqual((r / "f").read_text(), "mine")

    def test_hooks_do_not_run(self):
        r = self.clone()
        marker = self.d / "ran"
        hook = r / ".git" / "hooks" / "post-merge"
        hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
        hook.chmod(0o755)
        self.assertEqual(self.ff(r)[0], 0)
        self.assertFalse(marker.exists())

    def test_ff_flag_is_passed_on(self):
        with mock.patch.object(af, "fetch", return_value=0) as f:
            af.main(["--ff", "/r", "upstream"])
        f.assert_called_once_with("/r", "upstream", True)


class Cli(unittest.TestCase):
    def test_the_host_command_is_quoted(self):
        self.assertEqual(
            af.host_command(Path("/tmp/a b;rm -rf x"), "upstream"),
            "git -C '/tmp/a b;rm -rf x' fetch upstream",
        )

    def test_a_repository_named_credential_is_not_helper_mode(self):
        with mock.patch.object(af, "fetch", return_value=7) as f:
            self.assertEqual(af.main(["credential", "upstream"]), 7)
        f.assert_called_once_with("credential", "upstream", False)

    def test_helper_mode_needs_its_flag(self):
        with mock.patch.object(af, "credential", return_value=0) as c:
            self.assertEqual(af.main([af.HELPER_FLAG, "get"]), 0)
        c.assert_called_once_with("get")


if __name__ == "__main__":
    unittest.main()
