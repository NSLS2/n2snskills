"""Tests for skills/tiled-read/scripts/tiled_get.py and tiled_py.py.

Both scripts are called in the same process with a made-up site file, an unexpired made-up token and a fixed clock.
tiled_get.py gets a fake transport that records the request. tiled_py.py gets a fake `connect`, and its real
`connect` is run against stand-ins for the Tiled client packages, which are not installed here. No network, no real
credentials, standard library only:

    python3 -m unittest discover -s tests
"""

from __future__ import annotations

import base64
import contextlib
import datetime as dt
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

if not hasattr(dt, "UTC"):  # added in Python 3.11
    raise unittest.SkipTest("the tiled-read scripts need Python 3.11 or newer")

_SKILL = Path(__file__).resolve().parents[1] / "skills" / "tiled-read"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(
        f"{name}_under_test", _SKILL / "scripts" / f"{name}.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


tiled_get = _load("tiled_get")
tiled_py = _load("tiled_py")

HOST = "tiled.example.nsls2.bnl.gov"
SITE = f"""\
TILED_URL=https://{HOST}
TILED_SCOPE=read_only
TILED_TOKEN_SUBPATH=tiled/token
TILED_TOKEN_HELPER=token-helper
"""
NOW = 1_794_000_000
UID = "11111111-2222-3333-4444-555555555555"


def _b64(data: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")


class FakeClock:
    def now_ns(self) -> int:
        return NOW * 10**9

    def sleep(self, seconds: float) -> None:
        pass


class FakeTransport:
    """Answers every request with one body and records what was asked."""

    def __init__(self, body=None, status: int = 200, headers: dict | None = None):
        self.status, self.headers = status, headers or {}
        self.body = body if body is not None else {"data": []}
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, url, headers, timeout):
        self.calls.append((url, headers))
        text = self.body if isinstance(self.body, str) else json.dumps(self.body)
        return self.status, text.encode(), self.headers

    def request(self, index: int = 0) -> tuple[str, str, list[tuple[str, str]]]:
        parts = urllib.parse.urlsplit(self.calls[index][0])
        return (
            parts.netloc,
            parts.path,
            urllib.parse.parse_qsl(parts.query, keep_blank_values=True),
        )


class Base(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="tiled-test-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.site_file = self.root / "nsls2.env"
        self.site_file.write_text(SITE)
        self.token_file = self.root / "creds" / "tiled" / "token"
        self.token_file.parent.mkdir(parents=True)
        self.token = f"{_b64({'alg': 'none'})}.{_b64({'exp': NOW + 3600})}.sig"
        self.token_file.write_text(self.token)
        patcher = mock.patch.dict(
            os.environ, {"N2SN_CREDS_DIR": str(self.root / "creds")}
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def get(self, *argv: str, fake: FakeTransport | None = None):
        fake = fake or FakeTransport()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = tiled_get.run(
                list(argv), site_file=self.site_file, transport=fake, clock=FakeClock()
            )
        return code, out.getvalue(), err.getvalue(), fake

    def py(self, *argv: str, connect=None, stdin: str = ""):
        calls: list[tuple[str, str]] = []

        def fake_connect(base, token):
            calls.append((base, token))
            return {"a": 1}

        out, err = io.StringIO(), io.StringIO()
        with (
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
            mock.patch.object(sys, "stdin", io.StringIO(stdin)),
        ):
            code = tiled_py.run(
                list(argv),
                site_file=self.site_file,
                clock=FakeClock(),
                connect=connect or fake_connect,
            )
        return code, out.getvalue(), err.getvalue(), calls


class GetRequests(Base):
    def test_each_path_is_one_get_below_the_api_root(self):
        cases = {
            "/": "/api/v1/",
            "/auth/whoami": "/api/v1/auth/whoami",
            "/metadata": "/api/v1/metadata/",
            "/metadata/": "/api/v1/metadata/",
            "/metadata/a/b": "/api/v1/metadata/a/b",
            f"/metadata/a/raw/{UID}": f"/api/v1/metadata/a/raw/{UID}",
            "/search": "/api/v1/search/",
            "/search/a/b/": "/api/v1/search/a/b",
            "/search/a/b.c_d~e-f": "/api/v1/search/a/b.c_d~e-f",
        }
        for argument, path in cases.items():
            with self.subTest(argument=argument):
                code, _, err, fake = self.get(argument)
                self.assertEqual(code, 0, err)
                self.assertEqual(len(fake.calls), 1)
                self.assertEqual(fake.request()[:2], (HOST, path))

    def test_query_parameters_are_sent_in_order_and_may_repeat(self):
        _, _, _, fake = self.get(
            "/search/a/raw",
            "sort==-time",
            "fields==metadata",
            "fields==specs",
            "page[limit]==5",
            "filter[eq][condition][key]==start.plan_name",
            'filter[eq][condition][value]=="count"',
            "select_metadata=={scan_id: start.scan_id, ok: stop.exit_status == 'success'}",
            "fields==",
        )
        self.assertEqual(
            fake.request()[2],
            [
                ("sort", "-time"),
                ("fields", "metadata"),
                ("fields", "specs"),
                ("page[limit]", "5"),
                ("filter[eq][condition][key]", "start.plan_name"),
                ("filter[eq][condition][value]", '"count"'),
                (
                    "select_metadata",
                    "{scan_id: start.scan_id, ok: stop.exit_status == 'success'}",
                ),
                ("fields", ""),
            ],
        )

    def test_a_search_gets_a_small_page_unless_one_is_given(self):
        _, _, _, fake = self.get("/search/a", "fields==specs")
        self.assertEqual(
            fake.request()[2], [("fields", "specs"), ("page[limit]", "20")]
        )
        _, _, _, fake = self.get("/search", "page[limit]==300")
        self.assertEqual(fake.request()[2], [("page[limit]", "300")])
        for argument in ("/", "/auth/whoami", "/metadata/a"):
            _, _, _, fake = self.get(argument)
            self.assertEqual(fake.request()[2], [], argument)

    def test_the_token_goes_in_the_header_only_and_json_is_asked_for(self):
        code, out, err, fake = self.get("/metadata/a")
        self.assertEqual(code, 0, err)
        url, headers = fake.calls[0]
        self.assertEqual(headers["Authorization"], f"Bearer {self.token}")
        self.assertEqual(headers["Accept"], "application/json")
        self.assertNotIn(self.token, url + out + err)

    def test_the_answer_is_printed_unchanged(self):
        body = '{"data": {"id": "a", "attributes": {"metadata": {"k": "ü"}}},\n "meta": {}}'
        code, out, err, _ = self.get("/metadata/a", fake=FakeTransport(body))
        self.assertEqual((code, out, err), (0, body + "\n", ""))

    def test_whoami_leaves_out_api_keys_and_sessions(self):
        body = {
            "type": "user",
            "identities": [{"provider": "example", "id": "alice"}],
            "roles": [{"name": "user"}],
            "api_keys": [{"first_eight": "made-up1"}],
            "sessions": [{"uuid": "made-up"}],
        }
        code, out, _, _ = self.get("/auth/whoami", fake=FakeTransport(body))
        self.assertEqual(code, 0)
        self.assertEqual(sorted(json.loads(out)), ["identities", "roles", "type"])
        self.assertNotIn("made-up", out)


class GetArguments(Base):
    def test_help_prints_usage_and_makes_no_request(self):
        for flag in ("-h", "--help"):
            code, out, _, fake = self.get(flag)
            self.assertEqual((code, fake.calls), (0, []))
            self.assertIn("Usage: tiled_get.py", out)

    def test_no_argument_is_an_error(self):
        code, out, err, fake = self.get()
        self.assertEqual((code, out, fake.calls), (2, "", []))
        self.assertIn("PATH is required", err)

    def test_a_path_off_the_list_is_refused_without_a_request(self):
        for argument in (
            "/array/full/a/b",
            "/table/full/a",
            "/container/full/a",
            "/asset/bytes/a",
            "/auth/apikey",
            "/auth/principal",
            "/admin",
            "/metadata/a/../b",
            "/search/./a",
            "/search/a//b",
            "/search/a%2Fb",
            "/search/a b",
            "/search/a?x=1",
            "/search/a#b",
            "/search/@evil.example/x",
            "search/a",
            "//evil.example/search",
            "https://evil.example/api/v1/search",
            "/api/v1/search/a",
        ):
            with self.subTest(argument=argument):
                code, out, err, fake = self.get(argument)
                self.assertEqual((code, out, fake.calls), (2, "", []))
                self.assertIn("not a path this helper reads", err)

    def test_a_malformed_parameter_is_refused_without_a_request(self):
        for argument in ("sort=-time", "sort", "==x", "a b==c", "-X==POST"):
            with self.subTest(argument=argument):
                code, _, err, fake = self.get("/search/a", argument)
                self.assertEqual((code, fake.calls), (2, []))
                self.assertIn("NAME==VALUE", err)

    def test_the_page_size_must_be_1_to_300(self):
        for value in ("0", "301", "-1", "", "ten", "1e2", "٣"):
            with self.subTest(value=value):
                code, _, err, fake = self.get("/search/a", f"page[limit]=={value}")
                self.assertEqual((code, fake.calls), (2, []))
                self.assertIn("page[limit] must be 1 to 300", err)

    def test_an_api_key_parameter_is_refused_without_a_request(self):
        for name in ("api_key", "API_KEY"):
            code, out, err, fake = self.get("/search/a", f"{name}==made-up")
            self.assertEqual((code, out, fake.calls), (2, "", []), name)
            self.assertIn("api_key", err)
            self.assertNotIn("made-up", err)


class GetFailures(Base):
    def test_404_says_missing_or_no_access_and_keeps_standard_output_empty(self):
        fake = FakeTransport(
            {"detail": "No such entry: ['a', 'x']"},
            404,
            {"x-tiled-request-id": "0123456789abcdef"},
        )
        code, out, err, _ = self.get("/metadata/a/x", fake=fake)
        self.assertEqual((code, out), (22, ""))
        self.assertIn("HTTP 404", err)
        self.assertIn("no access", err)
        self.assertIn("Tiled request ID: 0123456789abcdef", err)
        self.assertIn("No such entry", err)

    def test_a_server_error_shows_the_request_id(self):
        fake = FakeTransport(
            {"detail": "Internal server error"},
            500,
            {"x-tiled-request-id": "fedcba9876543210"},
        )
        code, out, err, fake = self.get("/search/a", "sort==-start.time", fake=fake)
        self.assertEqual((code, out, len(fake.calls)), (22, "", 1))
        self.assertIn("HTTP 500", err)
        self.assertIn("fedcba9876543210", err)

    def test_401_asks_for_the_token_helper_and_does_not_retry(self):
        code, out, err, fake = self.get("/search/a", fake=FakeTransport("", 401))
        self.assertEqual((code, out, len(fake.calls)), (1, "", 1))
        self.assertIn("Token rejected", err)
        self.assertIn("token-helper", err)

    def test_403_says_refused_and_not_to_go_around(self):
        code, _, err, _ = self.get("/search/a", fake=FakeTransport("{}", 403))
        self.assertEqual(code, 22)
        self.assertIn("HTTP 403", err)
        self.assertIn("Do not try another way in", err)

    def test_a_time_out_exits_28(self):
        def slow(url, headers, timeout):
            raise TimeoutError

        code, out, err, _ = self.get("/search/a", fake=slow)
        self.assertEqual((code, out), (28, ""))
        self.assertIn("time out", err)

    def test_a_missing_token_stops_before_any_request(self):
        self.token_file.unlink()
        code, _, err, fake = self.get("/search/a")
        self.assertEqual((code, fake.calls), (1, []))
        self.assertIn("Tiled token missing", err)
        self.assertIn("token-helper", err)


class PyRun(Base):
    def test_the_code_runs_with_client_connected_to_the_site_server(self):
        code, out, err, calls = self.py("-c", "print(sorted(client), __name__)")
        self.assertEqual((code, out, err), (0, "['a'] __main__\n", ""))
        self.assertEqual(calls, [(f"https://{HOST}", self.token)])

    def test_arguments_are_in_sys_argv_and_it_is_restored(self):
        before = list(sys.argv)
        code, out, _, _ = self.py("-c", "import sys; print(sys.argv)", "x", "-y")
        self.assertEqual((code, out), (0, "['<-c>', 'x', '-y']\n"))
        self.assertEqual(sys.argv, before)

    def test_a_file_and_standard_input_are_run_the_same_way(self):
        recipe = self.root / "recipe.py"
        recipe.write_text("import sys\nprint(client['a'], sys.argv[1:])\n")
        code, out, _, _ = self.py(str(recipe), "z")
        self.assertEqual((code, out), (0, "1 ['z']\n"))
        code, out, _, _ = self.py("-", "z", stdin="print(client['a'] + 1)\n")
        self.assertEqual((code, out), (0, "2\n"))

    def test_help_makes_no_connection_and_loads_no_client_package(self):
        code, out, _, calls = self.py("--help")
        self.assertEqual((code, calls), (0, []))
        self.assertIn("Usage: tiled_py.py", out)
        self.assertFalse({"tiled", "httpx2"} & set(sys.modules))

    def test_bad_arguments_exit_2_without_a_connection(self):
        cases = {
            (): "code to run is required",
            ("-c",): "-c requires",
            ("--write",): "Unknown option",
            (str(self.root / "missing.py"),): "Cannot read",
        }
        for argv, message in cases.items():
            with self.subTest(argv=argv):
                code, out, err, calls = self.py(*argv)
                self.assertEqual((code, out, calls), (2, "", []))
                self.assertIn(message, err)

    def test_a_syntax_error_is_reported_before_connecting(self):
        code, _, err, calls = self.py("-c", "x =")
        self.assertEqual((code, calls), (2, []))
        self.assertIn("SyntaxError", err)

    def test_an_exception_in_the_code_prints_its_traceback_and_exits_1(self):
        code, out, err, _ = self.py("-c", "print('before')\nclient['nope']")
        self.assertEqual((code, out), (1, "before\n"))
        self.assertIn("KeyError: 'nope'", err)
        self.assertIn('File "<-c>", line 2', err)

    def test_sys_exit_in_the_code_sets_the_exit_code(self):
        self.assertEqual(self.py("-c", "raise SystemExit(3)")[0], 3)
        self.assertEqual(self.py("-c", "raise SystemExit")[0], 0)
        code, _, err, _ = self.py("-c", "raise SystemExit('stop here')")
        self.assertEqual((code, err), (1, "stop here\n"))

    def test_a_missing_site_file_or_token_stops_before_connecting(self):
        self.token_file.unlink()
        code, _, err, calls = self.py("-c", "print(1)")
        self.assertEqual((code, calls), (1, []))
        self.assertIn("Tiled token missing", err)
        self.assertIn("token-helper", err)
        self.site_file.unlink()
        code, _, err, calls = self.py("-c", "print(1)")
        self.assertEqual((code, calls), (1, []))
        self.assertIn("is missing", err)

    def test_an_expired_token_names_the_helper(self):
        self.token_file.write_text(
            f"{_b64({'alg': 'none'})}.{_b64({'exp': NOW - 5})}.sig"
        )
        code, _, err, calls = self.py("-c", "print(1)")
        self.assertEqual((code, calls), (1, []))
        self.assertIn("expired", err)
        self.assertIn("token-helper", err)

    def test_a_url_outside_the_site_domain_is_refused(self):
        self.site_file.write_text(SITE.replace(HOST, "tiled.example.com"))
        code, _, err, calls = self.py("-c", "print(1)")
        self.assertEqual((code, calls), (1, []))
        self.assertIn("TILED_URL", err)

    def test_the_token_is_not_printed_when_the_connection_fails(self):
        def failing(base, token):
            raise tiled_py.lib.Exit(1, "Could not reach the server.")

        code, out, err, _ = self.py("-c", "print(1)", connect=failing)
        self.assertEqual((code, out), (1, ""))
        self.assertNotIn(self.token, err)

    def test_a_rejected_token_names_the_helper_without_a_traceback(self):
        def rejected(base, token):
            error = RuntimeError(f"401 for a request with {token}")
            error.response = types.SimpleNamespace(status_code=401)
            raise error

        code, out, err, _ = self.py("-c", "print(1)", connect=rejected)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("Token rejected", err)
        self.assertIn("token-helper", err)
        self.assertNotIn("Traceback", err)
        self.assertNotIn(self.token, err)

    def test_a_connection_that_fails_is_one_line_without_the_token(self):
        def unreachable(base, token):
            raise ConnectionError(f"no route for {token}")

        code, out, err, _ = self.py("-c", "print(1)", connect=unreachable)
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(len(err.strip().splitlines()), 1, err)
        self.assertIn(HOST, err)
        self.assertIn("ConnectionError", err)
        self.assertNotIn(self.token, err)

    def test_another_failure_to_connect_names_its_status(self):
        def refused(base, token):
            error = RuntimeError("server error")
            error.response = types.SimpleNamespace(status_code=503)
            raise error

        code, _, err, _ = self.py("-c", "print(1)", connect=refused)
        self.assertEqual(code, 1)
        self.assertIn("HTTP 503", err)
        self.assertNotIn("Token rejected", err)

    def test_a_token_rejected_while_the_code_runs_names_the_helper(self):
        code = (
            "import types\n"
            "error = RuntimeError('401')\n"
            "error.response = types.SimpleNamespace(status_code=401)\n"
            "raise error\n"
        )
        status, _, err, _ = self.py("-c", code)
        self.assertEqual(status, 1)
        self.assertIn("Token rejected", err)
        self.assertIn("token-helper", err)
        self.assertNotIn("Traceback", err)

    def test_help_says_the_skill_only_reads(self):
        code, out, _, calls = self.py("--help")
        self.assertEqual((code, calls), (0, []))
        self.assertIn("only reads", out)


class FakeRequest:
    def __init__(self, url: str, headers: dict[str, str] | None = None):
        parts = urllib.parse.urlsplit(url)
        self.url = types.SimpleNamespace(
            scheme=parts.scheme, host=parts.hostname, port=parts.port
        )
        self.headers: dict[str, str] = dict(headers or {})


class PyConnect(unittest.TestCase):
    """The real connect(), with stand-ins for the client packages."""

    def setUp(self):
        self.calls: list[tuple[tuple, dict]] = []

        def from_uri(*args, **kwargs):
            self.calls.append((args, kwargs))
            return "root"

        httpx2 = types.ModuleType("httpx2")
        httpx2.Auth = type("Auth", (), {})
        tiled = types.ModuleType("tiled")
        client = types.ModuleType("tiled.client")
        client.from_uri = from_uri
        tiled.client = client
        for patcher in (
            mock.patch.dict(
                sys.modules, {"httpx2": httpx2, "tiled": tiled, "tiled.client": client}
            ),
            mock.patch.dict(os.environ),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.auth_base = httpx2.Auth

    def connect(self):
        root = tiled_py.connect(f"https://{HOST}", "made-up-token")
        (args, kwargs) = self.calls[0]
        return root, args, kwargs

    def test_it_connects_to_the_given_address_without_a_login_or_the_environment(self):
        root, args, kwargs = self.connect()
        self.assertEqual((root, args), ("root", (f"https://{HOST}",)))
        self.assertIsInstance(kwargs.pop("auth"), self.auth_base)
        self.assertEqual(kwargs, {"remember_me": False, "trust_env": False})

    def test_an_api_key_in_the_environment_is_dropped_before_connecting(self):
        with mock.patch.dict(os.environ, {"TILED_API_KEY": "made-up-key"}):
            self.connect()
            self.assertNotIn("TILED_API_KEY", os.environ)

    def test_the_client_is_told_to_repeat_a_failed_request_once_at_most(self):
        os.environ.pop("TILED_RETRY_ATTEMPTS", None)
        self.connect()
        self.assertEqual(os.environ["TILED_RETRY_ATTEMPTS"], "2")

    def test_a_credential_already_on_a_request_for_another_host_is_removed(self):
        headers = self.sent(
            "https://storage.example.org/bucket/file.h5",
            {"Authorization": "Apikey made-up-key"},
        )
        self.assertEqual(headers, {})

    def sent(self, url: str, headers: dict[str, str] | None = None) -> dict[str, str]:
        auth = self.connect()[2]["auth"]
        request = FakeRequest(url, headers)
        self.assertEqual(list(auth.auth_flow(request)), [request])
        return request.headers

    def test_the_token_is_added_for_the_site_server(self):
        for url in (f"https://{HOST}/api/v1/", f"https://{HOST}:443/api/v1/search/a"):
            self.assertEqual(
                self.sent(url), {"Authorization": "Bearer made-up-token"}, url
            )

    def test_the_token_is_not_added_for_anything_else(self):
        for url in (
            f"http://{HOST}/api/v1/",
            f"https://{HOST}:8443/api/v1/",
            f"https://x.{HOST}/api/v1/",
            f"https://{HOST}.evil.example/api/v1/",
            "https://storage.example.org/bucket/file.h5",
        ):
            self.assertEqual(self.sent(url), {}, url)


class ReadOnlyAudit(unittest.TestCase):
    """The skill only reads: no recipe in its documents writes, signs in or goes around the two scripts."""

    DOCS = (_SKILL / "SKILL.md", *sorted((_SKILL / "references").glob("*.md")))
    FORBIDDEN = types.MappingProxyType(
        {
            "a call that writes": r"\b(write_\w+|new|create_\w+|append_partition|register\w*|post_document"
            r"|update_metadata|replace_metadata|patch\w*|post|put|delete\w*|revoke_\w+|login|logout|authenticate"
            r"|export|download|raw_export|to_csv|to_hdf|to_netcdf|save\w*|tofile)\s*\(",
            "a deleted node or a file opened for writing": r"^\s*del\s+\w+\[|\bopen\([^)]*[\"\'][wax]|\|\s*tee\b",
            "another HTTP tool or client": r"\b(curl|wget|httpie|requests|httpx2?|from_uri|from_profile)\b|\bhttp "
            r"|context\.http_client",
            "an HTTP method option": r"(^|\s)(-X|--request)\b",
            "a sign-in": r"\btiled\s+(login|logout|api_key)\b",
            "an API key": r"api_key|TILED_API_KEY",
        }
    )
    # Output of a command sent to a file. `>/dev/null` and `2>&1` are allowed.
    REDIRECT = re.compile(r"(?<![0-9&<|=-])>>?\s*(?!/dev/null|&|>)\S")

    def blocks(self):
        for doc in self.DOCS:
            for block in re.findall(
                r"^```\w*\n(.*?)^```", doc.read_text(), re.MULTILINE | re.DOTALL
            ):
                yield doc.name, block

    def test_the_documents_have_recipes_to_check(self):
        names = {name for name, _ in self.blocks()}
        self.assertEqual(names, {"SKILL.md", "catalogs.md", "recipes.md"})

    def test_no_recipe_writes_signs_in_or_goes_around_the_scripts(self):
        for name, block in self.blocks():
            for what, pattern in self.FORBIDDEN.items():
                found = re.search(pattern, block, re.MULTILINE)
                self.assertIsNone(
                    found, f"{name}: {what}: {found and found.group(0)!r}"
                )

    def test_no_recipe_sends_output_to_a_file(self):
        for name, block in self.blocks():
            for line in block.splitlines():
                if "tiled_" in line or line.lstrip().startswith(("|", "jq", "'")):
                    self.assertIsNone(
                        self.REDIRECT.search(line), f"{name}: {line.strip()}"
                    )

    def test_the_audit_catches_what_it_should(self):
        for bad in (
            'run.update_metadata({"a": 1})',
            'client["a"].write_array(x)',
            'del client["a"]["b"]',
            'client["a"].delete_contents("b")',
            'client["a"].create_container("b")',
            'numpy.save("out.npy", data)',
            'open("out.txt", "w").write(text)',
            "scripts/tiled_get.py /search | tee out.json",
            "curl -H x https://tiled.example.nsls2.bnl.gov/api/v1/",
            "scripts/tiled_get.py /search -X PATCH",
            "tiled login",
            "node.export('out.csv')",
            "client.context.http_client.patch(url)",
        ):
            hit = any(re.search(p, bad, re.MULTILINE) for p in self.FORBIDDEN.values())
            self.assertTrue(hit, bad)
        self.assertIsNotNone(
            self.REDIRECT.search("scripts/tiled_get.py /search > out.json")
        )
        self.assertIsNone(
            self.REDIRECT.search("scripts/tiled_get.py / 2>&1 >/dev/null")
        )

    def test_the_skill_says_it_only_reads_and_links_resolve(self):
        text = self.DOCS[0].read_text()
        self.assertIn("## This skill only reads", text)
        for link in re.findall(r"\]\((references/[^)#]+)", text):
            self.assertTrue((_SKILL / link).is_file(), link)


class StartUp(unittest.TestCase):
    HEAVY = (
        "asyncio",
        "zoneinfo",
        "subprocess",
        "urllib.request",
        "http.client",
        "ssl",
    )

    def test_help_imports_no_heavy_module(self):
        code = (
            "import runpy, sys; sys.argv = sys.argv[1:]\n"
            "try:\n    runpy.run_path(sys.argv[0], run_name='__main__')\n"
            "except SystemExit:\n    pass\n"
            f"print(sorted(m for m in {self.HEAVY!r} if m in sys.modules))"
        )
        for script in ("tiled_get.py", "tiled_py.py"):
            with self.subTest(script=script):
                result = subprocess.run(
                    [
                        sys.executable,
                        "-c",
                        code,
                        str(_SKILL / "scripts" / script),
                        "-h",
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=60,
                )
                self.assertEqual(
                    result.stdout.strip().splitlines()[-1:], ["[]"], result.stderr
                )


@unittest.skipUnless(shutil.which("uv"), "uv is not installed")
class UvRun(unittest.TestCase):
    def test_help_runs_under_uv(self):
        # tiled_get.py only: tiled_py.py would download the Tiled client and its packages.
        result = subprocess.run(
            [str(_SKILL / "scripts" / "tiled_get.py"), "--help"],
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Usage: tiled_get.py", result.stdout)


if __name__ == "__main__":
    unittest.main()
