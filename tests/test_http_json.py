"""Tests for the shared JSON helper of skills/nsls2-repo-setup and the redirect handling
of the scripts that use it. Everything runs offline: the transport is a stub.
"""

import contextlib
import importlib.util
import io
import json
import os
import pathlib
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.dont_write_bytecode = True

SKILL = pathlib.Path(__file__).resolve().parents[1] / "skills" / "nsls2-repo-setup"
SCRIPTS = SKILL / "scripts"
sys.path.insert(0, str(SCRIPTS))  # the scripts import http_json by this name
import http_json


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pins = load("check_action_pins")
pin_release = load("pin_release_tools")
latest = load("latest_versions")

API = "https://api.github.com/"


class FakeTransport:
    """Answers by URL: a dict of url -> (status, content, headers), or an exception to raise."""

    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def __call__(self, url, headers, timeout, body=None):
        self.calls.append((url, dict(headers)))
        answer = self.answers[url]
        if isinstance(answer, BaseException):
            raise answer
        status, content, reply = answer
        if not isinstance(content, bytes):
            content = json.dumps(content).encode()
        return status, content, reply


def ok(content):
    return 200, content, {}


def moved(location, status=301):
    return status, b"", {"location": location}


@contextlib.contextmanager
def transport(answers, token="secret-token"):
    fake = FakeTransport(answers)
    env = {"GH_TOKEN": token} if token else {}
    with (
        mock.patch.dict(os.environ, env, clear=True),
        mock.patch.object(http_json, "_transport", fake),
    ):
        yield fake


class GetJsonTests(unittest.TestCase):
    def test_the_token_goes_only_to_the_github_api_when_asked(self):
        url = f"{API}repos/a/b/releases/latest"
        with transport({url: ok({"x": 1}), "https://nodejs.org/x": ok([1])}) as fake:
            self.assertEqual(http_json.get_json(url, github=True), {"x": 1})
            self.assertEqual(http_json.get_json("https://nodejs.org/x"), [1])
        self.assertEqual(fake.calls[0][1]["Authorization"], "Bearer secret-token")
        self.assertNotIn("Authorization", fake.calls[1][1])

    def test_a_github_token_is_never_sent_to_another_host(self):
        with transport({}) as fake:
            for url in (
                "https://evil.example/x",
                "https://api.github.com.evil.example/x",
            ):
                with self.assertRaises(ValueError):
                    http_json.get_json(url, github=True)
        self.assertEqual(fake.calls, [])

    def test_without_a_token_the_request_is_anonymous(self):
        url = f"{API}repos/a/b"
        with transport({url: ok({})}, token=None) as fake:
            http_json.get_json(url, github=True)
        self.assertNotIn("Authorization", fake.calls[0][1])

    def test_statuses_and_bad_bodies(self):
        url = f"{API}x"
        cases = {
            "404": ((404, b"", {}), http_json.NotFound),
            "500": ((500, b"", {}), ConnectionError),
            "403 without a limit": ((403, b"", {}), ConnectionError),
            "bad json": ((200, b"<html>", {}), ValueError),
        }
        for name, (answer, error) in cases.items():
            with transport({url: answer}), self.assertRaises(error, msg=name):
                http_json.get_json(url, github=True)

    def test_the_rate_limit_says_so(self):
        url = f"{API}x"
        limited = (403, b"", {"x-ratelimit-remaining": "0"})
        with transport({url: limited}), self.assertRaises(ConnectionError) as caught:
            http_json.get_json(url, github=True)
        self.assertIn("rate limit", str(caught.exception))

    def test_a_timeout_is_not_swallowed(self):
        url = f"{API}x"
        with transport({url: TimeoutError()}), self.assertRaises(TimeoutError):
            http_json.get_json(url, github=True)

    def test_every_redirect_status_raises_moved_without_a_second_request(self):
        url = f"{API}repos/old/name/releases/latest"
        target = f"{API}repositories/7/releases/latest"
        for status in (301, 302, 303, 307, 308):
            with (
                transport({url: moved(target, status)}) as fake,
                self.assertRaises(http_json.Moved) as caught,
            ):
                http_json.get_json(url, github=True)
            self.assertEqual(len(fake.calls), 1, status)
            self.assertEqual(caught.exception.status, status)
            self.assertEqual(caught.exception.location, target)

    def test_a_redirect_without_a_location_is_described(self):
        url = f"{API}x"
        with (
            transport({url: (301, b"", {})}),
            self.assertRaises(http_json.Moved) as caught,
        ):
            http_json.get_json(url, github=True)
        self.assertIn("unknown place", str(caught.exception))


class RenamedToTests(unittest.TestCase):
    OLD = f"{API}repos/old/name/releases/latest"

    def rename(self, location, answers=None):
        answers = {self.OLD: moved(location), **(answers or {})}
        with transport(answers) as fake:
            try:
                http_json.get_json(self.OLD, github=True)
            except http_json.Moved as exc:
                return http_json.renamed_to(exc), fake
        raise AssertionError("no redirect")

    def test_a_renamed_repository_gives_its_current_name(self):
        name, fake = self.rename(
            f"{API}repositories/7/releases/latest",
            {f"{API}repositories/7": ok({"full_name": "new/name"})},
        )
        self.assertEqual(name, "new/name")
        self.assertEqual(
            [url for url, _ in fake.calls], [self.OLD, f"{API}repositories/7"]
        )
        self.assertEqual(fake.calls[1][1]["Authorization"], "Bearer secret-token")

    def test_any_other_redirect_is_not_followed_or_explained(self):
        for location in (
            "https://evil.example/repositories/7/releases/latest",
            "http://api.github.com/repositories/7/releases/latest",
            f"{API}repos/new/name/releases/latest",
            f"{API}repositories/notanumber",
            "",
        ):
            name, fake = self.rename(location)
            self.assertIsNone(name, location)
            self.assertEqual(len(fake.calls), 1, location)  # only the first request

    def test_a_name_that_cannot_be_trusted_is_dropped(self):
        for full_name in ("a b/c", "a/b/c", "", None, 5):
            name, _ = self.rename(
                f"{API}repositories/7/x",
                {f"{API}repositories/7": ok({"full_name": full_name})},
            )
            self.assertIsNone(name, full_name)

    def test_a_failed_name_lookup_gives_no_name(self):
        name, _ = self.rename(
            f"{API}repositories/7/x", {f"{API}repositories/7": (404, b"", {})}
        )
        self.assertIsNone(name)


class ResolveTagTests(unittest.TestCase):
    COMMIT = types.MappingProxyType({"object": {"type": "commit", "sha": "c" * 40}})

    def test_a_tag_is_resolved_and_a_missing_one_is_none(self):
        ref = f"{API}repos/a/b/git/ref/tags/v1"
        with transport({ref: ok(dict(self.COMMIT))}):
            self.assertEqual(pins.resolve_tag("a/b", "v1"), "c" * 40)
        with transport({ref: (404, b"", {})}):
            self.assertIsNone(pins.resolve_tag("a/b", "v1"))

    def test_an_annotated_tag_is_dereferenced(self):
        with transport(
            {
                f"{API}repos/a/b/git/ref/tags/v1": ok(
                    {"object": {"type": "tag", "sha": "t" * 40}}
                ),
                f"{API}repos/a/b/git/tags/{'t' * 40}": ok(
                    {"object": {"sha": "c" * 40}}
                ),
            }
        ):
            self.assertEqual(pins.resolve_tag("a/b", "v1"), "c" * 40)

    def test_a_renamed_repository_is_resolved_under_its_new_name(self):
        with transport(
            {
                f"{API}repos/old/name/git/ref/tags/v1": moved(
                    f"{API}repositories/7/git/ref/tags/v1"
                ),
                f"{API}repositories/7": ok({"full_name": "new/name"}),
                f"{API}repos/new/name/git/ref/tags/v1": ok(dict(self.COMMIT)),
            }
        ):
            self.assertEqual(
                pins.resolve_tag("old/name", "v1"), pins.Renamed("c" * 40, "new/name")
            )

    def test_any_other_redirect_stays_an_error(self):
        answers = {f"{API}repos/a/b/git/ref/tags/v1": moved("https://evil.example/x")}
        with transport(answers), self.assertRaises(http_json.Moved):
            pins.resolve_tag("a/b", "v1")

    def test_a_second_redirect_after_a_rename_is_not_followed(self):
        with (
            transport(
                {
                    f"{API}repos/old/name/git/ref/tags/v1": moved(
                        f"{API}repositories/7/git/ref/tags/v1"
                    ),
                    f"{API}repositories/7": ok({"full_name": "new/name"}),
                    f"{API}repos/new/name/git/ref/tags/v1": moved(
                        f"{API}repositories/8/git/ref/tags/v1"
                    ),
                }
            ),
            self.assertRaises(http_json.Moved),
        ):
            pins.resolve_tag("old/name", "v1")


class AuditRedirectTests(unittest.TestCase):
    SHA = "a" * 40

    def repository(self, tmp):
        root = pathlib.Path(tmp)
        workflow = root / ".github" / "workflows" / "x.yml"
        workflow.parent.mkdir(parents=True)
        workflow.write_text(
            f"steps:\n  - uses: old/name@{self.SHA} # v1\n", encoding="utf-8"
        )
        return root

    def audit(self, resolve):
        with tempfile.TemporaryDirectory() as tmp:
            return pins.check(self.repository(tmp), resolve=resolve)

    def test_a_renamed_action_is_reported_with_its_new_name(self):
        problems, checked = self.audit(
            lambda repo, tag: pins.Renamed(self.SHA, "new/name")
        )
        self.assertEqual(checked, 1)
        self.assertEqual(len(problems), 1)
        self.assertIn("old/name was renamed or moved to new/name", problems[0])
        self.assertIn("x.yml:2", problems[0])

    def test_a_renamed_action_whose_tag_moved_is_reported_twice(self):
        problems, _ = self.audit(lambda repo, tag: pins.Renamed("b" * 40, "new/name"))
        self.assertEqual(len(problems), 2)
        self.assertIn("is labelled v1, but v1 is bbbbbbbbbbbb", problems[1])

    def run_main(self, resolve):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.repository(tmp)
            out, err = io.StringIO(), io.StringIO()
            with (
                mock.patch.object(pins, "resolve_tag", resolve),
                contextlib.redirect_stdout(out),
                contextlib.redirect_stderr(err),
            ):
                status = pins.main(["--pixi-version", "v1.2.3", str(root)])
        return status, out.getvalue(), err.getvalue()

    def test_a_rename_exits_1_and_another_redirect_exits_2(self):
        status, out, _ = self.run_main(lambda r, t: pins.Renamed(self.SHA, "new/name"))
        self.assertEqual(status, 1)
        self.assertIn("new/name", out)

        def other(repo, tag):
            raise http_json.Moved(f"{API}x", 301, "https://evil.example/x")

        status, _, err = self.run_main(other)
        self.assertEqual(status, 2)
        self.assertIn("lookup failed", err)
        self.assertIn("redirects are not followed", err)


class ReleaseToolsRedirectTests(unittest.TestCase):
    def test_a_moved_tool_repository_fails_closed_and_names_the_new_one(self):
        name = next(iter(pin_release.CATALOG))
        repo = pin_release.CATALOG[name]["repo"]
        answers = {
            f"{API}repos/{repo}/releases/latest": moved(
                f"{API}repositories/7/releases/latest"
            ),
            f"{API}repositories/7": ok({"full_name": "new/name"}),
        }
        out, err = io.StringIO(), io.StringIO()
        with (
            transport(answers),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            status = pin_release.main([name])
        self.assertEqual(status, 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("it is now new/name: update CATALOG", err.getvalue())


class LatestVersionsFailureTests(unittest.TestCase):
    def run_main(self, get_json):
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(latest, "get_json", get_json),
            mock.patch.object(
                latest.production_script,
                "production_version",
                return_value=("v1.2.3", "a stub"),
            ),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            try:
                status = latest.main()
            except SystemExit as exit_:
                status = exit_.code
        return status, out.getvalue(), err.getvalue()

    def test_the_reason_of_a_failed_lookup_is_printed(self):
        def failing(url, github=False):
            raise ConnectionError("HTTP 503")

        status, out, err = self.run_main(failing)
        self.assertEqual(status, 1)
        self.assertEqual(out, "")
        self.assertIn("lookup failed for REV_PRE_COMMIT_HOOKS: HTTP 503", err)

    def test_a_redirect_is_reported_with_the_new_repository_name(self):
        def failing(url, github=False):
            raise http_json.Moved(url, 301, f"{API}repositories/7/releases/latest")

        with transport({f"{API}repositories/7": ok({"full_name": "new/name"})}):
            status, _, err = self.run_main(failing)
        self.assertEqual(status, 1)
        self.assertIn("redirects are not followed", err)
        self.assertIn("(the repository is now new/name)", err)


class NoRawHttpTests(unittest.TestCase):
    def test_the_lookup_scripts_use_the_shared_library_not_urllib(self):
        for name in ("check_action_pins", "pin_release_tools", "latest_versions"):
            text = (SCRIPTS / f"{name}.py").read_text(encoding="utf-8")
            self.assertNotIn("urllib", text, name)
            self.assertIn("import http_json", text, name)
        helper = (SCRIPTS / "http_json.py").read_text(encoding="utf-8")
        self.assertNotIn("urlopen", helper)
        self.assertIn("lib.Transport()", helper)


if __name__ == "__main__":
    unittest.main()
