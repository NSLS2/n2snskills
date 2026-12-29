"""Tests for skills/tiled-read/scripts/tiled_get.py, tiled_py.py and tiled_runs.py.

Both scripts are called in the same process with a made-up site file, an unexpired made-up token and a fixed clock.
tiled_get.py gets a fake transport that records the request. tiled_py.py gets a fake `connect`, and its real
`connect` is run against stand-ins for the Tiled client packages, which are not installed here. tiled_runs.py gets
a fake client whose HTTP client records each GET. No network, no real
credentials, standard library only:

    python3 -m unittest discover -s tests
"""

from __future__ import annotations

import base64
import contextlib
import csv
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
tiled_runs = _load("tiled_runs")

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
        # A value already set on the host does not lift the cap.
        with mock.patch.dict(os.environ, {"TILED_RETRY_ATTEMPTS": "10"}):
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


class FakeReply:
    def __init__(self, status: int, body):
        self.status_code, self.body = status, body

    def json(self):
        return self.body


class FakeHttp:
    """Records each GET and answers by the longest known path the address ends with. It has no other method."""

    def __init__(self, replies: dict):
        self.replies, self.calls = replies, []

    def get(self, url, params=None):
        params = list(params or [])
        self.calls.append((url, params))
        path = url.split("/api/v1/", 1)[1]
        if path in self.replies:
            reply = self.replies[path]
            return FakeReply(*(reply(params) if callable(reply) else reply))
        return FakeReply(404, {})


class FakeColumn:
    def __init__(self, shape, values=None):
        self.shape, self.values, self.asked = shape, values, []
        self.dtype = type(
            "Float64", (), {"itemsize": 8, "__str__": lambda self: "float64"}
        )()

    def __getitem__(self, index):
        self.asked.append(index)
        return self.values[index] if self.values is not None else f"<{index}>"


class FakeNode(dict):
    v2 = property(lambda self: self)


def _selected(**fields):
    return {"attributes": {"metadata": {"selected": fields}}}


def _catalog(version: str):
    return (
        200,
        {
            "data": {
                "attributes": {
                    "specs": [{"name": "CatalogOfBlueskyRuns", "version": version}]
                }
            }
        },
    )


class Runs(Base):
    """tiled_runs.py: arguments choose what the server sends and how much is printed."""

    RUNS = (
        _selected(
            uid="u-old",
            scan_id=7,
            time=NOW - 9000,
            plan="count",
            exit="success",
            k0="Si",
        ),
        _selected(
            uid="u-new",
            scan_id=9,
            time=NOW - 100,
            plan="scan",
            exit=None,
            k0="x" * 2000,
        ),
        _selected(
            uid="u-mid", scan_id=8, time=NOW - 5000, plan="fly", exit="abort", k0=None
        ),
    )

    def runs(self, *argv: str, replies: dict | None = None, nodes: dict | None = None):
        http = FakeHttp(replies or {})
        client = FakeNode(nodes or {})
        client.context = types.SimpleNamespace(
            api_uri=f"https://{HOST}/api/v1/", http_client=http
        )
        connected = []

        def fake_connect(base, token):
            connected.append(base)
            return client

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = tiled_runs.run(
                list(argv),
                site_file=self.site_file,
                clock=FakeClock(),
                connect=fake_connect,
            )
        return code, out.getvalue(), err.getvalue(), http, connected

    def listing(self, version: str, *argv: str):
        replies = {
            "metadata/chx/raw": _catalog(version),
            "search/chx/raw": (200, {"data": list(self.RUNS), "meta": {"count": 3}}),
        }
        code, out, err, http, _ = self.runs("runs", "chx/raw", *argv, replies=replies)
        self.assertEqual((code, err), (0, ""))
        return out, dict(http.calls[-1][1]), http.calls[-1][1]

    def test_a_list_asks_the_server_for_a_few_fields_of_a_few_runs(self):
        out, params, _ = self.listing("1")
        self.assertEqual(
            (params["page[limit]"], params["sort"], params["fields"]),
            ("5", "-time", "metadata"),
        )
        self.assertIn('"uid": start.uid', params["select_metadata"])
        self.assertNotIn("k0", params["select_metadata"])
        lines = out.splitlines()
        self.assertIn("MongoDB", lines[0])
        self.assertEqual(
            [line.split()[1] for line in lines[1:4]], ["u-new", "u-mid", "u-old"]
        )
        self.assertIn("(no stop document)", lines[1])

    def test_keys_are_selected_by_path_and_a_long_value_is_cut(self):
        out, params, _ = self.listing("1", "--count", "25", "--keys", "plan_args.num")
        self.assertEqual(params["page[limit]"], "25")
        self.assertIn('"k0": start."plan_args"."num"', params["select_metadata"])
        self.assertIn("plan_args.num=(2000 characters, left out)", out)
        self.assertIn("plan_args.num=Si", out)
        self.assertNotIn("xxxx", out)

    def test_filters_become_search_conditions(self):
        _, _, sent = self.listing(
            "1",
            "--scan-id",
            "7",
            "--where",
            "plan_name=count",
            "--where",
            "num_points=5",
            "--since",
            "2026-12-14 18:00",
            "--tz",
            "UTC",
        )
        values = [
            value for name, value in sent if name == "filter[eq][condition][value]"
        ]
        self.assertEqual(values, ["7", '"count"', "5"])
        keys = [value for name, value in sent if name == "filter[eq][condition][key]"]
        self.assertEqual(keys, ["start.scan_id", "start.plan_name", "start.num_points"])
        self.assertIn(("filter[comparison][condition][operator]", "ge"), sent)
        self.assertIn(("filter[comparison][condition][value]", "1797271200.0"), sent)

    def test_a_postgresql_catalog_is_not_sorted_by_time_on_the_server(self):
        out, params, _ = self.listing("3.0")
        self.assertEqual(params["sort"], "-")
        self.assertIn("runs written last", out)
        out, params, _ = self.listing("3.0", "--scan-id", "7", "--count", "2")
        self.assertNotIn("sort", params)
        self.assertEqual(params["page[limit]"], "300")
        self.assertEqual(
            [line.split()[1] for line in out.splitlines()[1:]], ["u-new", "u-mid"]
        )

    def test_finished_leaves_out_runs_without_a_stop_document(self):
        out, _, _ = self.listing("1", "--finished")
        self.assertNotIn("u-new", out)
        self.assertIn("1 unfinished left out", out)

    def test_finished_keeps_a_run_that_was_aborted(self):
        out, _, _ = self.listing("1", "--finished")
        self.assertEqual(
            [line.split()[1] for line in out.splitlines()[1:3]], ["u-mid", "u-old"]
        )
        self.assertNotIn("another exit status", out)

    def test_exit_status_keeps_only_the_runs_that_ended_that_way(self):
        for status, uid in (("success", "u-old"), ("abort", "u-mid")):
            out, _, _ = self.listing("1", "--exit-status", status)
            lines = out.splitlines()
            self.assertEqual([line.split()[1] for line in lines[1:2]], [uid], status)
            self.assertEqual(
                lines[2:],
                ["1 unfinished left out.", "1 with another exit status left out."],
                status,
            )
        out, _, _ = self.listing("1", "--exit-status", "fail")
        self.assertEqual(len(out.splitlines()), 3, out)

    def test_count_is_the_number_printed_when_runs_are_left_out(self):
        # The newest run has no stop document and the next was aborted: one run is still printed.
        for argv, uid, limit in (
            (("--count", "1"), "u-new", "1"),
            (("--count", "1", "--finished"), "u-mid", "300"),
            (("--count", "1", "--exit-status", "success"), "u-old", "300"),
        ):
            out, params, _ = self.listing("1", *argv)
            self.assertEqual(params["page[limit]"], limit, argv)
            self.assertEqual(
                [line.split()[1] for line in out.splitlines()[1:2]], [uid], argv
            )
        out, _, _ = self.listing("1", "--count", "1", "--finished")
        self.assertNotIn("u-old", out)

    def test_too_few_matches_in_the_runs_read_says_older_runs_were_not_read(self):
        def listing(version: str, count: int, *argv: str):
            replies = {
                "metadata/chx/raw": _catalog(version),
                "search/chx/raw": (
                    200,
                    {"data": list(self.RUNS), "meta": {"count": count}},
                ),
            }
            code, out, err, _, _ = self.runs("runs", "chx/raw", *argv, replies=replies)
            self.assertEqual((code, err), (0, ""))
            return out

        out = listing("1", 1000, "--exit-status", "success")
        self.assertIn(
            "The 3 runs read hold 1 with the exit status success, fewer than --count 5; "
            "older runs were not read: add --until",
            out,
        )
        self.assertIn(
            "The 3 runs read hold 2 that are finished, fewer than --count 5",
            listing("1", 1000, "--finished"),
        )
        # Enough were found, or every run was read: nothing to add.
        for count, argv in ((1000, ("--count", "1")), (3, ())):
            out = listing("1", count, "--exit-status", "success", *argv)
            self.assertNotIn("older runs were not read", out, argv)
        # PostgreSQL with a filter reads matches in no order: its own note covers it.
        out = listing("3.0", 1000, "--scan-id", "7", "--exit-status", "success")
        self.assertIn("newer ones may be missing", out)
        self.assertNotIn("older runs were not read", out)

    def test_an_unknown_exit_status_is_refused_before_any_request(self):
        code, out, _, http, connected = self.runs(
            "runs", "chx/raw", "--exit-status", "ok"
        )
        self.assertEqual((code, out, http.calls, connected), (2, "", [], []))

    def test_something_that_is_not_a_catalog_of_runs_is_refused(self):
        replies = {
            "metadata/chx/sandbox": (200, {"data": {"attributes": {"specs": []}}})
        }
        code, out, err, _, _ = self.runs("runs", "chx/sandbox", replies=replies)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("not a catalog of runs", err)

    def one_run(self, *argv: str):
        selected = {
            "names": [
                "uid",
                "scan_id",
                "time",
                "plan_name",
                "sample_name",
                "energy_keV",
                "plan_args",
            ],
            "size": 7400,
            "stop": {
                "time": NOW + 12.5,
                "exit_status": "success",
                "num_events": {"primary": 8},
            },
            "uid": UID,
            "scan_id": 12,
            "time": NOW,
            "plan_name": "count",
            "sample_name": "Si",
            "detectors": None,
            "motors": None,
            "num_points": None,
            "k0": None,
            "k1": 3,
        }
        full = {
            "start": {
                "uid": UID,
                "scan_id": 12,
                "time": NOW,
                "plan_name": "count",
                "big": "y" * 400,
            },
            "stop": {"exit_status": "success"},
        }

        def metadata(params):
            body = (
                _selected(**selected)
                if "select_metadata" in dict(params)
                else {"attributes": {"metadata": full}}
            )
            return 200, {"data": body}

        replies = {
            f"metadata/chx/raw/{UID}": metadata,
            f"search/chx/raw/{UID}": (
                200,
                {"data": [{"id": "primary"}, {"id": "baseline"}]},
            ),
        }
        code, out, err, http, _ = self.runs(
            "run", f"chx/raw/{UID}", *argv, replies=replies
        )
        self.assertEqual((code, err), (0, ""))
        return out, dict(http.calls[0][1])

    def test_one_run_is_a_summary_with_the_names_of_the_other_keys(self):
        out, params = self.one_run()
        self.assertIn('"names": keys(start)', params["select_metadata"])
        self.assertIn(f"scan 12 | uid {UID}", out)
        self.assertIn("lasted 12.5 s", out)
        self.assertIn("events primary 8", out)
        self.assertIn("streams: primary, baseline", out)
        self.assertIn(
            "start document: 7 keys, 7.4 kB. Other keys (2): energy_keV, plan_args", out
        )

    def test_named_keys_are_selected_and_a_wrong_name_gets_the_ones_like_it(self):
        out, params = self.one_run("--keys", "energy,plan_args.num")
        self.assertIn('"k1": start."plan_args"."num"', params["select_metadata"])
        self.assertIn("energy = (no such key; like it: energy_keV)", out)
        self.assertIn("plan_args.num = 3", out)

    def test_all_asks_for_the_whole_document_and_still_cuts_a_long_value(self):
        out, params = self.one_run("--all")
        self.assertNotIn("select_metadata", params)
        self.assertIn("big = (400 characters, left out)", out)
        out, _ = self.one_run("--all", "--max-chars", "1000")
        self.assertIn("y" * 400, out)

    def catalogs(self, raw_time: int, migration_time: int, copied: bool):
        def children(version):
            return {
                "attributes": {
                    "specs": [{"name": "CatalogOfBlueskyRuns", "version": version}],
                    "structure": {"count": 10},
                }
            }

        replies = {
            "search/chx": (
                200,
                {
                    "data": [
                        {"id": "raw", **children("1")},
                        {"id": "migration", **children("3.0")},
                        {"id": "sandbox", "attributes": {"specs": [], "structure": {}}},
                    ]
                },
            ),
            "search/chx/raw": (200, {"data": [_selected(uid="r", time=raw_time)]}),
            "search/chx/migration": (
                200,
                {"data": [_selected(uid="m", time=migration_time)]},
            ),
        }
        if copied:
            replies["metadata/chx/migration/r"] = (200, {"data": {}})
        code, out, _, _, _ = self.runs("catalogs", "chx", replies=replies)
        self.assertEqual(code, 0)
        return out

    def test_catalogs_says_which_one_is_behind(self):
        self.assertIn(
            "migration is behind", self.catalogs(NOW, NOW - 500, copied=False)
        )
        self.assertIn(
            "migration has the newest run of raw",
            self.catalogs(NOW, NOW - 500, copied=True),
        )
        self.assertIn("Not checked", self.catalogs(NOW, NOW - 500, copied=True))
        out = self.catalogs(NOW - 500, NOW, copied=False)
        self.assertIn("raw is behind", out)
        self.assertIn("sandbox is not a catalog of runs", out)

    def data(self):
        image = FakeColumn((50, 512, 256))
        columns = {
            "time": FakeColumn((8,), [NOW + i for i in range(8)]),
            "x": FakeColumn((8,), list(range(8))),
            "image": image,
        }
        return image, {
            "chx": FakeNode(
                raw=FakeNode({UID: FakeNode(primary=FakeNode(data=columns))})
            )
        }

    def test_read_takes_a_slice_and_only_a_corner_of_a_detector_column(self):
        image, nodes = self.data()
        code, out, _, _, _ = self.runs(
            "read",
            f"chx/raw/{UID}",
            "--columns",
            "x,image",
            "--rows",
            "3",
            "--start",
            "2",
            "--frame",
            "4",
            "--corner",
            "2",
            nodes=nodes,
        )
        self.assertEqual(code, 0)
        self.assertEqual(image.asked, [(4, slice(None, 2), slice(None, 2))])
        self.assertIn("52.4 MB", out)
        self.assertEqual(
            [line.split()[0] for line in out.splitlines()[-4:-1]], ["2", "3", "4"]
        )
        self.assertIn("3 of 8 events shown", out)

    def test_csv_is_for_scalar_columns(self):
        _, nodes = self.data()
        code, out, _, _, _ = self.runs(
            "read",
            f"chx/raw/{UID}",
            "--columns",
            "x",
            "--rows",
            "2",
            "--csv",
            nodes=nodes,
        )
        self.assertEqual(
            (code, out), (0, f"time,x\n{float(NOW)!r},0\n{float(NOW + 1)!r},1\n")
        )
        code, _, err, _, _ = self.runs(
            "read", f"chx/raw/{UID}", "--columns", "image", "--csv", nodes=nodes
        )
        self.assertEqual(code, 2)
        self.assertIn("scalar columns only", err)

    def test_columns_gives_shape_and_size_and_a_wrong_name_lists_what_there_is(self):
        _, nodes = self.data()
        code, out, _, _, _ = self.runs("columns", f"chx/raw/{UID}", nodes=nodes)
        self.assertIn("image (50, 512, 256) float64 52.429 MB", out)
        code, _, err, _, _ = self.runs(
            "read", f"chx/raw/{UID}", "--columns", "nope", nodes=nodes
        )
        self.assertEqual(code, 1)
        self.assertIn("It has: time, x, image", err)
        code, _, err, _, _ = self.runs(
            "columns", f"chx/raw/{UID}", "--stream", "nope", nodes=nodes
        )
        self.assertIn("It has: primary", err)

    def test_columns_names_its_stream_and_time_is_printed_once(self):
        _, nodes = self.data()
        _, out, _, _, _ = self.runs("columns", f"chx/raw/{UID}", nodes=nodes)
        self.assertEqual(out.splitlines()[0], "columns of the stream primary:")
        _, out, _, _, _ = self.runs(
            "read",
            f"chx/raw/{UID}",
            "--columns",
            "time,x",
            "--rows",
            "1",
            "--csv",
            nodes=nodes,
        )
        self.assertEqual(out, f"time,x\n{float(NOW)!r},0\n")
        _, out, _, _, _ = self.runs(
            "read", f"chx/raw/{UID}", "--columns", "time", "--rows", "2", nodes=nodes
        )
        self.assertEqual(len(out.splitlines()), 4)

    def test_csv_quotes_what_needs_it_and_reads_back_the_same(self):
        labels = ["a,b", 'say "hi"', "two\nlines"]
        columns = {
            "time": FakeColumn((3,), [NOW, NOW + 1, NOW + 2]),
            "label": FakeColumn((3,), labels),
        }
        nodes = {
            "chx": FakeNode(
                raw=FakeNode({UID: FakeNode(primary=FakeNode(data=columns))})
            )
        }
        code, out, _, _, _ = self.runs(
            "read",
            f"chx/raw/{UID}",
            "--columns",
            "label",
            "--rows",
            "3",
            "--csv",
            nodes=nodes,
        )
        self.assertEqual(code, 0)
        rows = list(csv.reader(io.StringIO(out)))
        self.assertEqual(rows[0], ["time", "label"])
        self.assertEqual([row[1] for row in rows[1:]], labels)

    def test_a_csv_over_the_limit_is_refused_and_nothing_is_written(self):
        columns = {
            "time": FakeColumn((500,), [NOW + i for i in range(500)]),
            "x": FakeColumn((500,), list(range(500))),
        }
        nodes = {
            "chx": FakeNode(
                raw=FakeNode({UID: FakeNode(primary=FakeNode(data=columns))})
            )
        }
        argv = ["read", f"chx/raw/{UID}", "--columns", "x", "--rows", "500", "--csv"]
        code, out, err, _, _ = self.runs(*argv, "--max-output", "1000", nodes=nodes)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("nothing written", err)
        code, out, _, _, _ = self.runs(*argv, nodes=nodes)
        self.assertEqual((code, len(out.splitlines())), (0, 501))

    def test_long_output_is_cut_and_says_so(self):
        out, _, _ = self.listing(
            "1",
            "--keys",
            "plan_args.num",
            "--max-chars",
            "100000",
            "--max-output",
            "1000",
        )
        self.assertLess(len(out), 1200)
        self.assertIn("[cut:", out.splitlines()[-1])

    def test_bad_arguments_exit_2_without_connecting(self):
        for argv in (
            ["runs", "chx/raw", "--count", "0"],
            ["runs", "chx/raw", "--count", "301"],
            ["bogus"],
            [],
            ["read", f"chx/raw/{UID}"],
            ["runs", "chx/raw", "--tz", "Nowhere/Land"],
            ["read", f"chx/raw/{UID}", "--columns", "x", "--corner", "500"],
        ):
            with self.subTest(argv=argv):
                code, out, _, _, connected = self.runs(*argv)
                self.assertEqual((code, out, connected), (2, "", []))

    def test_a_time_that_cannot_be_read_is_refused(self):
        code, _, err, _, _ = self.runs(
            "runs",
            "chx/raw",
            "--since",
            "yesterday",
            replies={"metadata/chx/raw": _catalog("1")},
        )
        self.assertEqual(code, 2)
        self.assertIn("Not a time", err)

    def test_failures_are_one_line(self):
        code, out, err, _, _ = self.runs("run", "chx/raw/nope")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("Not found, or no access: chx/raw/nope", err)
        code, _, err, _, _ = self.runs(
            "runs", "chx/raw", replies={"metadata/chx/raw": (401, {})}
        )
        self.assertIn("Token rejected", err)
        self.assertIn("token-helper", err)
        code, _, err, _, _ = self.runs(
            "runs", "chx/raw", replies={"metadata/chx/raw": (500, {})}
        )
        self.assertEqual(code, 1)
        self.assertIn("HTTP 500", err)
        self.assertNotIn("Traceback", err)

    def test_a_missing_token_stops_before_connecting(self):
        self.token_file.unlink()
        code, out, err, _, connected = self.runs("runs", "chx/raw")
        self.assertEqual((code, out, connected), (1, "", []))
        self.assertIn("token-helper", err)

    def test_help_names_the_commands_and_says_the_skill_only_reads(self):
        code, out, _, _, connected = self.runs("--help")
        self.assertEqual((code, connected), (0, []))
        for word in (
            "catalogs",
            "runs",
            "columns",
            "read",
            "--keys",
            "--all",
            "This skill only reads",
        ):
            self.assertIn(word, out)

    def test_the_script_has_no_request_but_get(self):
        source = (_SKILL / "scripts" / "tiled_runs.py").read_text()
        self.assertNotRegex(source, r"\.(post|put|patch|delete|request|send)\(")
        self.assertNotRegex(
            source, r"\b(write_\w+|update_metadata|create_api_key|login)\b"
        )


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

    def test_no_example_names_an_endstation_or_starts_a_script_with_python(self):
        # An agent copies examples: a named endstation gets queried, "python3 script" fails on an old Python.
        for doc in self.DOCS:
            body = doc.read_text().split("---", 2)[-1]
            self.assertEqual(
                re.findall(r"\b(?:chx|smi)\b", body, re.IGNORECASE), [], doc.name
            )
            self.assertEqual(re.findall(r"python3? +\S*scripts/", body), [], doc.name)
        self.assertIn(
            "Do not start\none with `python` or `python3`", self.DOCS[0].read_text()
        )
        self.assertNotRegex(tiled_runs.EPILOG, r"\b(chx|smi)\b")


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
