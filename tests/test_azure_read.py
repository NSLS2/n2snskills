"""Tests for skills/azure-read/scripts/azure_read.py.

The script is called in the same process with a made-up site file, an unexpired made-up token, a clock that only
moves when told to sleep and a fake transport that records every request. The answers are shaped like those of Azure
Resource Manager, Log Analytics and Microsoft Graph. No network, no real credentials, standard library only:

    python3 -m unittest discover -s tests
"""

from __future__ import annotations

import base64
import contextlib
import datetime as dt
import email.utils
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

if not hasattr(dt, "UTC"):  # added in Python 3.11
    raise unittest.SkipTest("azure_read.py needs Python 3.11 or newer")

_SKILL = Path(__file__).resolve().parents[1] / "skills" / "azure-read"
_spec = importlib.util.spec_from_file_location(
    "azure_read_under_test", _SKILL / "scripts" / "azure_read.py"
)
az = importlib.util.module_from_spec(_spec)
sys.modules["azure_read_under_test"] = az
_spec.loader.exec_module(az)

SUB = "11111111-2222-3333-4444-555555555555"
WS = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
ARM = "arm.example.nsls2.bnl.gov"
LOGS = "logs.example.nsls2.bnl.gov"
GRAPH = "graph.example.nsls2.bnl.gov"
SITE = f"""\
AZURE_API_URL=https://{ARM}
AZURE_LOGS_API_URL=https://{LOGS}
GRAPH_API_URL=https://{GRAPH}
AZURE_API_ROLE=Azure.Read
AZURE_SUBSCRIPTION_ID={SUB}
OBS_TOKEN_SUBPATH=observability/token
OBS_TOKEN_HELPER=token-helper.sh
OBS_SCOPE=access_as_user
"""
NOW = 1796742000  # 2026-12-08 15:00:00 UTC
SUBP = f"/subscriptions/{SUB}"


def _b64(data: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")


class FakeClock:
    def __init__(self):
        self.now = NOW * 10**9
        self.slept: list[float] = []

    def now_ns(self) -> int:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += int(seconds * 1e9)


class FakeTransport:
    """Answers by (host, path). An answer is a JSON value (200), or a list of (status, body, headers) used in turn."""

    def __init__(self, answers: dict):
        self.answers = {(h, p.lower()): a for (h, p), a in answers.items()}
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, url, headers, timeout):
        self.calls.append((url, headers))
        parts = urllib.parse.urlsplit(url)
        answer = self.answers.get((parts.netloc, parts.path.lower()))
        if answer is None:
            return 404, b"<html>not found</html>", {}
        if isinstance(answer, list) and answer and isinstance(answer[0], tuple):
            status, body, reply = answer.pop(0) if len(answer) > 1 else answer[0]
            return (
                status,
                (body if isinstance(body, str) else json.dumps(body)).encode(),
                reply,
            )
        return 200, json.dumps(answer).encode(), {}

    def request(self, index: int = 0) -> tuple[str, str, list[tuple[str, str]]]:
        parts = urllib.parse.urlsplit(self.calls[index][0])
        return (
            parts.netloc,
            parts.path,
            urllib.parse.parse_qsl(parts.query, keep_blank_values=True),
        )


class Base(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="azure-read-test-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.site_file = self.root / "nsls2.env"
        self.site_file.write_text(SITE)
        creds = self.root / "creds" / "observability"
        creds.mkdir(parents=True)
        self.token = f"{_b64({'alg': 'none'})}.{_b64({'exp': NOW + 3600, 'roles': ['Azure.Read']})}.sig"
        (creds / "token").write_text(self.token)
        patcher = mock.patch.dict(
            os.environ, {"N2SN_CREDS_DIR": str(self.root / "creds")}
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.clock = FakeClock()

    def cli(self, *argv: str, answers: dict | None = None):
        fake = FakeTransport(answers or {})
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = az.run(
                list(argv), site_file=self.site_file, transport=fake, clock=self.clock
            )
        self.assertNotIn(self.token, out.getvalue() + err.getvalue())
        return code, out.getvalue(), err.getvalue(), fake


class AllowList(unittest.TestCase):
    def allowed(self, patterns, path):
        return any(p.fullmatch(path) for p in patterns)

    def test_arm_stays_under_a_subscription(self):
        for path in (
            SUBP,
            f"{SUBP}/resourcegroups",
            f"{SUBP}/providers/Microsoft.Web/sites",
            "/subscriptions",
        ):
            self.assertTrue(self.allowed(az.ARM_ALLOWED, path), path)
        for path in (
            f"{SUBP}/../x",
            f"{SUBP}/a%2fb",
            f"{SUBP}/a%2Eb",
            f"{SUBP}/a%5cb",
            "/providers/x",
            "/tenants",
        ):
            self.assertFalse(self.allowed(az.ARM_ALLOWED, path), path)

    def test_logs_only_query_of_a_workspace(self):
        self.assertTrue(self.allowed(az.LOGS_ALLOWED, f"/v1/workspaces/{WS}/query"))
        for path in (
            "/v1/workspaces/name/query",
            f"/v1/workspaces/{WS}/metadata",
            "/v1/query",
        ):
            self.assertFalse(self.allowed(az.LOGS_ALLOWED, path), path)

    def test_graph_only_the_published_paths(self):
        for path in ("/v1.0/users/a@b.org", "/v1.0/users/x/manager", "/v1.0/users/x/transitiveMemberOf",
                     "/v1.0/groups", "/v1.0/groups/x", "/v1.0/groups/x/members", "/v1.0/groups/x/transitiveMembers"):  # fmt: skip
            self.assertTrue(self.allowed(az.GRAPH_ALLOWED, path), path)
        for path in ("/v1.0/users", "/v1.0/users/x/memberOf", "/v1.0/users/a%40b", "/v1.0/me", "/beta/users/x",
                     "/v1.0/applications", "/v1.0/groups/x/owners"):  # fmt: skip
            self.assertFalse(self.allowed(az.GRAPH_ALLOWED, path), path)


class Arm(Base):
    def test_status_shows_the_token_state_and_the_subscription_only(self):
        code, out, err, fake = self.cli("status", answers={(ARM, SUBP): {"subscriptionId": SUB, "displayName": "NSLS2",
                                                                          "state": "Enabled", "tags": {"a": "b"}}})  # fmt: skip
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual(
            data["sign_in"],
            {"minutes_left": 60, "has_role": True, "role": "Azure.Read"},
        )
        self.assertEqual(data["subscription"]["displayName"], "NSLS2")
        self.assertEqual(
            fake.request(), (ARM, SUBP, [("api-version", az.API["subscription"])])
        )
        self.assertEqual(fake.calls[0][1]["Authorization"], f"Bearer {self.token}")

    def test_usage_filters_and_sorts(self):
        path = f"{SUBP}/providers/Microsoft.CognitiveServices/locations/eastus2/usages"
        usages = {"value": [
            {"name": {"value": "OpenAI.Standard.gpt-4o"}, "currentValue": 10, "limit": 450, "unit": "Count"},
            {"name": {"value": "OpenAI.GlobalStandard.gpt-4o"}, "currentValue": 0, "limit": 30, "unit": "Count"},
            {"name": {"value": "AIServices.Other"}, "currentValue": 0, "limit": 1, "unit": "Count"},
        ]}  # fmt: skip
        code, out, err, _fake = self.cli(
            "usage", "eastus2", "--name", "GPT-4O", answers={(ARM, path): usages}
        )
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual(
            [r["name"] for r in data["items"]],
            ["OpenAI.GlobalStandard.gpt-4o", "OpenAI.Standard.gpt-4o"],
        )
        self.assertIsNone(data["next"])

    def test_bad_location_is_refused_before_any_request(self):
        code, _, _err, fake = self.cli("usage", "east/../us")
        self.assertEqual(code, 2)
        self.assertEqual(fake.calls, [])

    def test_resources_by_type_quotes_the_filter(self):
        path = f"{SUBP}/resourceGroups/rg-one/resources"
        item = {
            "name": "site1",
            "type": "Microsoft.Web/sites",
            "id": f"{path}/x/site1",
            "location": "eastus",
        }
        code, out, err, fake = self.cli("resources", "--group", "rg-one", "--type", "Microsoft.Web/sites",
                                        answers={(ARM, path): {"value": [item]}})  # fmt: skip
        self.assertEqual(code, 0, err)
        self.assertIn(
            ("$filter", "resourceType eq 'Microsoft.Web/sites'"), fake.request()[2]
        )
        self.assertEqual(json.loads(out)["items"][0]["resourceGroup"], "rg-one")

    def test_role_assignments_get_role_names(self):
        role = "acdd72a7-3385-48ef-bd42-f606fba81ae7"
        answers = {
            (ARM, f"{SUBP}/providers/Microsoft.Authorization/roleAssignments"): {"value": [{"properties": {
                "roleDefinitionId": f"{SUBP}/providers/Microsoft.Authorization/roleDefinitions/{role}",
                "principalId": WS, "principalType": "Group", "scope": SUBP}}]},
            (ARM, f"{SUBP}/providers/Microsoft.Authorization/roleDefinitions"): {"value": [
                {"name": role, "properties": {"roleName": "Reader"}}]},
        }  # fmt: skip
        code, out, err, fake = self.cli(
            "role-assignments", "--assignee", WS, answers=answers
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["items"][0]["role"], "Reader")
        self.assertIn(("$filter", f"assignedTo('{WS}')"), fake.request()[2])

    def test_role_assignments_scope_must_be_under_the_subscription(self):
        code, _, _, fake = self.cli(
            "role-assignments",
            "--scope",
            "/subscriptions/99999999-2222-3333-4444-555555555555",
        )
        self.assertEqual(code, 2)
        self.assertEqual(fake.calls, [])

    def test_activity_log_window_and_limit(self):
        path = f"{SUBP}/providers/Microsoft.Insights/eventtypes/management/values"
        event = {"eventTimestamp": "2026-12-08T14:00:00Z", "operationName": {"localizedValue": "Delete"},
                 "status": {"value": "Succeeded"}, "caller": "someone@example.org"}  # fmt: skip
        code, out, err, fake = self.cli("activity-log", "--since", "6h", "--group", "rg-one",
                                        answers={(ARM, path): {"value": [event]}})  # fmt: skip
        self.assertEqual(code, 0, err)
        params = dict(fake.request()[2])
        self.assertEqual(
            params["$filter"],
            "eventTimestamp ge '2026-12-08T09:00:00Z' and eventTimestamp le '2026-12-08T15:00:00Z' "
            "and resourceGroupName eq 'rg-one'",
        )
        self.assertEqual(
            json.loads(out)["items"][0]["time_eastern"], "2026-12-08 09:00:00 EST"
        )
        self.assertEqual(self.cli("activity-log", "--since", "91d")[0], 2)

    def test_get_needs_a_subscription_path(self):
        for path in (
            "/providers/Microsoft.Web",
            f"{SUBP}?api-version=1",
            "/subscriptions/x/../y",
        ):
            code, _, _, fake = self.cli("get", path, "--api-version", "2021-04-01")
            self.assertEqual(code, 2, path)
            self.assertEqual(fake.calls, [], path)

    def test_group_names_outside_ascii_are_encoded(self):
        path = f"{SUBP}/resourceGroups/rg-caf%C3%A9/providers/Microsoft.Authorization/roleAssignments"
        answers = {
            (ARM, path): {"value": []},
            (ARM, f"{SUBP}/providers/Microsoft.Authorization/roleDefinitions"): {
                "value": []
            },
        }
        code, _, err, fake = self.cli(
            "role-assignments", "--group", "rg-café", answers=answers
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(fake.request()[1], path)

    def test_get_passes_params(self):
        path = f"{SUBP}/resourceGroups/rg-one"
        code, out, err, fake = self.cli("get", path, "--api-version", "2021-04-01", "--param", "$expand=x",
                                        answers={(ARM, path): {"name": "rg-one"}})  # fmt: skip
        self.assertEqual(code, 0, err)
        self.assertEqual(
            fake.request()[2], [("api-version", "2021-04-01"), ("$expand", "x")]
        )
        self.assertEqual(json.loads(out), {"name": "rg-one"})


class Paging(Base):
    PATH = f"{SUBP}/resourcegroups"

    def answers(self, link_host="management.azure.com", link_path=None):
        link = f"https://{link_host}{link_path or self.PATH}?api-version=2021-04-01&%24skiptoken=abc"
        return {(ARM, self.PATH): [(200, {"value": [{"name": "rg-one"}], "nextLink": link}, {}),
                                   (200, {"value": [{"name": "rg-two"}]}, {})]}  # fmt: skip

    def test_next_link_is_sent_to_the_gateway(self):
        code, out, err, fake = self.cli("resource-groups", answers=self.answers())
        self.assertEqual(code, 0, err)
        self.assertEqual(
            [i["name"] for i in json.loads(out)["items"]], ["rg-one", "rg-two"]
        )
        host, path, params = fake.request(1)
        self.assertEqual((host, path), (ARM, self.PATH))
        self.assertIn(("$skiptoken", "abc"), params)

    def test_max_pages_returns_the_next_link_and_it_can_be_continued(self):
        code, out, err, _ = self.cli(
            "resource-groups", "--max-pages", "1", answers=self.answers()
        )
        self.assertEqual(code, 0, err)
        link = json.loads(out)["next"]
        self.assertIn("More results", err)
        code, out, err, fake = self.cli(
            "resource-groups", "--next", link, answers=self.answers()
        )
        self.assertEqual(code, 0, err)
        self.assertIn(("$skiptoken", "abc"), fake.request()[2])

    def test_next_link_to_another_host_is_refused(self):
        code, _, err, fake = self.cli(
            "resource-groups", answers=self.answers("evil.example.org")
        )
        self.assertEqual(code, 2)
        self.assertEqual(len(fake.calls), 1)
        self.assertIn("refusing a next link", err)

    def test_next_link_with_the_default_port_is_followed(self):
        code, out, err, fake = self.cli(
            "resource-groups", answers=self.answers("management.azure.com:443")
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(
            [i["name"] for i in json.loads(out)["items"]], ["rg-one", "rg-two"]
        )
        host, path, params = fake.request(1)
        self.assertEqual((host, path), (ARM, self.PATH))
        self.assertIn(("$skiptoken", "abc"), params)

    def test_next_link_with_another_port_is_refused(self):
        code, _, err, fake = self.cli(
            "resource-groups", answers=self.answers("management.azure.com:8443")
        )
        self.assertEqual(code, 2)
        self.assertEqual(len(fake.calls), 1)
        self.assertIn("refusing a next link", err)

    def test_next_link_with_a_malformed_port_is_refused(self):
        link = f"https://management.azure.com:password=maskprobe42{self.PATH}"
        code, _, err, fake = self.cli("resource-groups", "--next", link)
        self.assertEqual((code, fake.calls), (2, []))
        self.assertNotIn("Traceback", err)
        self.assertNotIn("maskprobe42", err)

    def test_next_link_path_is_compared_decoded(self):
        path = f"{SUBP}/resourceGroups/rg-caf%C3%A9/resources"
        link = f"https://management.azure.com{SUBP}/resourceGroups/rg-caf%c3%a9/resources?%24skiptoken=x"
        answers = {
            (ARM, path): [
                (200, {"value": [{"name": "one"}], "nextLink": link}, {}),
                (200, {"value": []}, {}),
            ]
        }
        code, _, err, fake = self.cli(
            "resources", "--group", "rg-café", answers=answers
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(fake.request()[1], path)
        self.assertEqual(len(fake.calls), 2)

    def test_next_link_to_another_path_is_refused(self):
        code, _, _, fake = self.cli(
            "resource-groups", answers=self.answers(link_path=f"{SUBP}/resources")
        )
        self.assertEqual(code, 2)
        self.assertEqual(len(fake.calls), 1)


class Logs(Base):
    def test_query_by_name_is_a_get_with_the_query_in_the_query_string(self):
        rows = [[f"row{i}", i] for i in range(3)]
        answers = {
            (ARM, f"{SUBP}/providers/Microsoft.OperationalInsights/workspaces"): {"value": [
                {"name": "law-one", "id": f"{SUBP}/resourceGroups/rg/providers/x/law-one",
                 "properties": {"customerId": WS}}]},
            (LOGS, f"/v1/workspaces/{WS}/query"): {"tables": [{"name": "PrimaryResult",
                "columns": [{"name": "Name", "type": "string"}, {"name": "N", "type": "int"}], "rows": rows}]},
        }  # fmt: skip
        code, out, err, fake = self.cli("logs", "LAW-ONE", "T | take 3", "--timespan", "PT6H", "--limit", "2",
                                        answers=answers)  # fmt: skip
        self.assertEqual(code, 0, err)
        self.assertEqual(
            fake.request(1),
            (
                LOGS,
                f"/v1/workspaces/{WS}/query",
                [("query", "T | take 3"), ("timespan", "PT6H")],
            ),
        )
        table = json.loads(out)["tables"][0]
        self.assertEqual(
            (table["name"], table["row_count"], table["rows"]),
            ("PrimaryResult", 3, [{"Name": "row0", "N": 0}, {"Name": "row1", "N": 1}]),
        )
        self.assertIn("PrimaryResult: 1 more rows", err)

    def test_more_rows_warning_masks_the_table_name(self):
        table = {
            "name": "password=maskprobe42",
            "columns": [{"name": "C"}],
            "rows": [[1], [2]],
        }
        answers = {(LOGS, f"/v1/workspaces/{WS}/query"): {"tables": [table]}}
        code, out, err, _ = self.cli("logs", WS, "T", "--limit", "1", answers=answers)
        self.assertEqual(code, 0, err)
        self.assertIn("1 more rows", err)
        self.assertNotIn("maskprobe42", out + err)

    def test_every_table_of_a_fork_is_printed(self):
        tables = [
            {"name": f"table_{i}", "columns": [{"name": "C"}], "rows": [[i]]}
            for i in range(3)
        ]
        answers = {(LOGS, f"/v1/workspaces/{WS}/query"): {"tables": tables}}
        code, out, err, _ = self.cli(
            "logs", WS, "T | fork (take 1) (take 1) (take 1)", answers=answers
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(
            [(t["name"], t["rows"]) for t in json.loads(out)["tables"]],
            [("table_0", [{"C": 0}]), ("table_1", [{"C": 1}]), ("table_2", [{"C": 2}])],
        )

    def test_long_query_and_bad_timespan_are_refused_before_sending(self):
        code, _, err, fake = self.cli("logs", WS, "T | where x == '" + "a" * 9000 + "'")
        self.assertEqual((code, fake.calls), (2, []))
        self.assertIn("too long", err)
        self.assertEqual(self.cli("logs", WS, "T", "--timespan", "1d")[0], 2)

    def test_kql_error_shows_the_inner_message(self):
        error = {"error": {"code": "BadArgumentError", "message": "The request had some invalid properties",
                           "innererror": {"code": "SyntaxError", "message": "Query could not be parsed at 'wherex'"}}}  # fmt: skip
        code, _, err, _ = self.cli(
            "logs",
            WS,
            "T | wherex x",
            answers={(LOGS, f"/v1/workspaces/{WS}/query"): [(400, error, {})]},
        )
        self.assertEqual(code, 22)
        self.assertIn("SyntaxError: Query could not be parsed at 'wherex'", err)


class Graph(Base):
    def test_user_by_upn(self):
        code, _, err, fake = self.cli("user", "jdoe@example.org",
                                      answers={(GRAPH, "/v1.0/users/jdoe@example.org"): {"id": WS}})  # fmt: skip
        self.assertEqual(code, 0, err)
        self.assertEqual(fake.request()[:2], (GRAPH, "/v1.0/users/jdoe@example.org"))

    def test_user_with_a_percent_or_a_plain_name_is_refused(self):
        for user in ("jdoe%40example.org", "John Doe", "x/../y"):
            code, _, _, fake = self.cli("user", user)
            self.assertEqual((code, fake.calls), (2, []), user)

    def test_group_by_name_escapes_quotes_and_members_use_its_id(self):
        answers = {
            (GRAPH, "/v1.0/groups"): {"value": [{"id": WS, "displayName": "o'group"}]},
            (GRAPH, f"/v1.0/groups/{WS}/transitiveMembers"): {"value": [
                {"@odata.type": "#microsoft.graph.user", "id": SUB, "displayName": "J"}]},
        }  # fmt: skip
        code, out, err, fake = self.cli(
            "group-members", "o'group", "--transitive", answers=answers
        )
        self.assertEqual(code, 0, err)
        self.assertIn(("$filter", "displayName eq 'o''group'"), fake.request()[2])
        self.assertEqual(json.loads(out)["items"][0]["type"], "user")

    def test_ambiguous_group_name(self):
        answers = {(GRAPH, "/v1.0/groups"): {"value": [{"id": WS}, {"id": SUB}]}}
        code, _, err, _ = self.cli("group", "dup", answers=answers)
        self.assertEqual(code, 1)
        self.assertIn("2 groups", err)


class Errors(Base):
    def run_status(self, *replies):
        return self.cli("status", answers={(ARM, SUBP): list(replies)})

    def test_gateway_401_and_403_name_the_remedy(self):
        code, _, err, _ = self.run_status((401, {"error": "invalid_token"}, {}))
        self.assertEqual(code, 1)
        self.assertIn("token-helper.sh", err)
        code, _, err, _ = self.run_status((403, {"error": "forbidden"}, {}))
        self.assertIn("lacks the Azure.Read role", err)
        code, _, err, _ = self.run_status((403, {"error": "insufficient_scope"}, {}))
        self.assertIn("access_as_user scope", err)

    def test_azure_errors_show_the_code(self):
        error = {"error": {"code": "AuthorizationFailed", "message": "no access"}}
        code, _, err, _ = self.run_status((403, error, {}))
        self.assertEqual(code, 22)
        self.assertIn("AuthorizationFailed: no access", err)
        self.assertIn("Reader", err)

    def test_no_backend_token_and_unpublished_path(self):
        code, _, err, _ = self.run_status(
            (503, "No backend token on this balancer yet", {})
        )
        self.assertIn("token minter", err)
        self.assertEqual(self.clock.slept, [])  # not retried: the gateway says why
        code, _, err, _ = self.cli("group", "x")
        self.assertEqual(code, 22)
        self.assertIn("not published", err)

    def test_method_refused(self):
        code, _, err, _ = self.cli(
            "logs",
            WS,
            "T",
            answers={(LOGS, f"/v1/workspaces/{WS}/query"): [(405, "", {})]},
        )
        self.assertEqual(code, 22)
        self.assertIn("405", err)

    def test_429_waits_for_retry_after(self):
        code, _, err, fake = self.run_status((429, {"error": {"code": "TooMany"}}, {"retry-after": "3"}),
                                             (200, {"displayName": "NSLS2"}, {}))  # fmt: skip
        self.assertEqual(code, 0, err)
        self.assertEqual((len(fake.calls), self.clock.slept), (2, [3.0]))

    def test_retry_after_as_an_http_date(self):
        when = email.utils.formatdate(NOW + 5, usegmt=True)
        code, _, err, fake = self.run_status((429, {"error": {"code": "TooMany"}}, {"retry-after": when}),
                                             (200, {"displayName": "NSLS2"}, {}))  # fmt: skip
        self.assertEqual(code, 0, err)
        self.assertEqual((len(fake.calls), self.clock.slept), (2, [5.0]))
        late = email.utils.formatdate(NOW + 60, usegmt=True)
        code, _, _, fake = self.run_status(
            (429, {"error": {"code": "TooMany"}}, {"retry-after": late})
        )
        self.assertEqual(
            (code, len(fake.calls)), (22, 1), "a wait past the budget is not made"
        )

    def test_retries_stop_within_the_budget(self):
        code, _, _err, fake = self.run_status((502, "bad gateway", {}))
        self.assertEqual(code, 22)
        self.assertEqual(len(fake.calls), az.RETRIES + 1)
        self.assertLessEqual(sum(self.clock.slept), az.RETRY_BUDGET)

    def test_expired_token_asks_for_the_helper(self):
        (self.root / "creds" / "observability" / "token").write_text(
            f"{_b64({})}.{_b64({'exp': NOW + 10})}.sig"
        )
        code, _, err, fake = self.cli("resource-groups")
        self.assertEqual((code, fake.calls), (1, []))
        self.assertIn("token-helper.sh", err)


class Masking(Base):
    def test_secrets_in_free_text_and_under_secret_keys_are_masked(self):
        # The header is joined at run time so that it does not look like a credential to the secret scanner.
        header = "Authorization" + ": " + "Bearer " + "abcdefgh123456"
        rows = [["Server=db;User Id=app;Password=hunter2pass;", f"request headers: {header}",
                 "https://acct.blob.core.windows.net/c?sv=2024&sig=fakesignature123", "app --client-secret fakevalue9"]]  # fmt: skip
        answers = {(LOGS, f"/v1/workspaces/{WS}/query"): {"tables": [{
            "columns": [{"name": n} for n in ("A", "B", "C", "D")], "rows": rows}]}}  # fmt: skip
        code, out, err, _ = self.cli("logs", WS, "T", answers=answers)
        self.assertEqual(code, 0, err)
        for secret in (
            "hunter2pass",
            "abcdefgh123456",
            "fakesignature123",
            "fakevalue9",
        ):
            self.assertNotIn(secret, out)
        self.assertIn("Server=db;User Id=app;Password=[redacted];", out)
        self.assertIn("masked", err)

    def test_doubled_quotes_in_connection_string_values_are_masked(self):
        for text in (
            'Server=db;Password="prefix""quoteprobe45";User=u',
            "Server=db;Password='prefix''quoteprobe45';User=u",
        ):
            self.assertEqual(
                az.mask_text(text), ("Server=db;Password=[redacted];User=u", 1)
            )
            cleaned, _ = az.clean({"message": text})
            self.assertNotIn("quoteprobe45", cleaned["message"])
        error = {
            "error": {"code": "BadRequest", "message": 'Password="ab""quoteprobe46";'}
        }
        code, _, err, _ = self.cli("status", answers={(ARM, SUBP): [(400, error, {})]})
        self.assertEqual(code, 22)
        self.assertNotIn("quoteprobe46", err)

    def test_camel_case_names_in_connection_strings_are_masked(self):
        text = "TenantId=t1;ClientSecret=maskprobe42;AccessToken=maskprobe43;RefreshToken=maskprobe44;Name=ok"
        cleaned, count = az.clean({"message": text})
        self.assertEqual(
            cleaned["message"],
            "TenantId=t1;ClientSecret=[redacted];AccessToken=[redacted];RefreshToken=[redacted];Name=ok",
        )
        self.assertEqual(count, 3)

    def test_numbers_under_secret_keys_in_embedded_json_are_masked(self):
        text = '{"password": 123456, "clientSecret": -98.5, "pwd": 1e10, "secret": -1.5E+3, "maxContextToken": 128000}'
        cleaned, count = az.clean({"message": text})
        self.assertEqual(
            cleaned["message"],
            '{"password": "[redacted]", "clientSecret": "[redacted]", "pwd": "[redacted]", "secret": "[redacted]", '
            '"maxContextToken": 128000}',
        )
        self.assertEqual(count, 4)

    def test_value_under_a_secret_key(self):
        path = f"{SUBP}/resourceGroups/rg"
        body = {
            "properties": {
                "adminPassword": "plainvalue1",
                "passwordCount": 3,
                "name": "ok",
            }
        }
        code, out, err, _ = self.cli(
            "get", path, "--api-version", "2021-04-01", answers={(ARM, path): body}
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(
            json.loads(out)["properties"],
            {
                "adminPassword": "[redacted]",
                "passwordCount": "[redacted]",
                "name": "ok",
            },
        )

    def test_numbers_and_flags_under_token_keys_stay(self):
        # the shape of a model's capabilities in the eastus2 catalog, 8 December 2026
        capabilities = {"maxContextToken": "128000", "maxOutputToken": "16384", "FineTuneTokensMaxValue": "2000000000",
                        "chatCompletion": "true", "tokenSecret": "notanumber"}  # fmt: skip
        cleaned, count = az.clean(capabilities)
        self.assertEqual(cleaned, {**capabilities, "tokenSecret": "[redacted]"})
        self.assertEqual(count, 1)

    def test_numbers_under_password_keys_are_still_masked(self):
        cleaned, _ = az.clean(
            {"password": "123456", "dbPassword": "true", "PromptTokens": "42"}
        )
        self.assertEqual(
            cleaned,
            {
                "password": "[redacted]",
                "dbPassword": "[redacted]",
                "PromptTokens": "42",
            },
        )

    def test_prefixed_names_and_quoted_values(self):
        cases = {
            "AZURE_CLIENT_SECRET=fakevalue7 next": "AZURE_CLIENT_SECRET=[redacted] next",
            'db.password="two words" next': "db.password=[redacted] next",
            "app --password 'two words' next": "app --password [redacted] next",
            "app --api-key=fakevalue8 next": "app --api-key=[redacted] next",
        }
        for text, expected in cases.items():
            self.assertEqual(az.mask_text(text)[0], expected, text)

    def test_quotes_and_escapes(self):
        # the cases from the Copilot review of NSLS2/n2snskills#103
        cases = {
            'APP_SECRET="prefix\\"tailfake1" next': "APP_SECRET=[redacted] next",
            '{"password": "\'tailfake2"} next': '{"password": "[redacted]"} next',
            "{'password': 'two \"words' } next": "{'password': '[redacted]' } next",
            '{"password": "cut short': '{"password": "[redacted]"',
        }
        for text, expected in cases.items():
            self.assertEqual(az.mask_text(text)[0], expected, text)

    def test_quoted_values_cut_short(self):
        # second Copilot review of NSLS2/n2snskills#103
        cases = {
            'Password="fakevalue42': "Password=[redacted]",
            'app --password "fakevalue42\nnext': "app --password [redacted]\nnext",
            "secret='fakevalue43": "secret=[redacted]",
            'Password="fakevalue44\\': "Password=[redacted]",
        }
        for text, expected in cases.items():
            self.assertEqual(az.mask_text(text)[0], expected, text)

    def test_nested_values_under_secret_keys(self):
        parameters = {
            "dbPassword": {"type": "SecureString", "value": "nested_probe_42"},
            "adminSecrets": [{"name": "a", "pin": 1234}],
            "location": {"type": "String", "value": "eastus2"},
            "maxContextToken": "128000",
        }
        cleaned, _ = az.clean(parameters)
        self.assertNotIn("nested_probe_42", json.dumps(cleaned))
        self.assertEqual(
            cleaned["adminSecrets"], [{"name": "[redacted]", "pin": "[redacted]"}]
        )
        self.assertEqual(cleaned["location"], parameters["location"])
        self.assertEqual(cleaned["maxContextToken"], "128000")

    def test_pwd_fields(self):
        cleaned, _ = az.clean(
            {"pwd": "fakevalue6", "dbPwd": "fakevalue7", "Name": "ok"}
        )
        self.assertEqual(
            cleaned, {"pwd": "[redacted]", "dbPwd": "[redacted]", "Name": "ok"}
        )

    def test_words_after_basic_or_bearer_stay(self):
        # the description of the built-in role Connector Writer, 9 December 2026
        text = "Write connectors and have basic resource read permissions; Bearer tokens expire"
        self.assertEqual(az.mask_text(text), (text, 0))
        credential = (
            "Basic " + "dXNlcjpwYXNzd29yZA" + "== and Bearer " + "abc123.def456"
        )
        self.assertEqual(
            az.mask_text(credential)[0], "Basic [redacted] and Bearer [redacted]"
        )

    def test_hyphenated_api_key_fields(self):
        cleaned, _ = az.clean({"api-key": "fakevalue3", "x-api-key": "fakevalue4"})
        self.assertEqual(cleaned, {"api-key": "[redacted]", "x-api-key": "[redacted]"})

    def test_keys_are_masked_too(self):
        cleaned, count = az.clean(
            {"password=maskprobe42": "a", "password=otherprobe": "b", "Name": "c"}
        )
        self.assertNotIn("maskprobe42", json.dumps(cleaned))
        # both keys mask to the same text and are both kept; their values are hidden as well
        self.assertEqual(sorted(cleaned.values()), ["[redacted]", "[redacted]", "c"])
        self.assertEqual(count, 4)

    def test_an_unparsable_next_link_is_refused_and_masked(self):
        link = f"https://[password=maskprobe42]{SUBP}/resourcegroups"
        code, _, err, _ = self.cli("resource-groups", "--next", link)
        self.assertEqual(code, 2)
        self.assertIn("refusing a next link", err)
        self.assertNotIn("maskprobe42", err)
        self.assertNotIn("Traceback", err)

    def test_messages_of_refusals_are_masked(self):
        link = f"https://evil.example.org{SUBP}/resourcegroups?password=maskprobe42"
        code, _, err, _ = self.cli("resource-groups", "--next", link)
        self.assertEqual(code, 2)
        self.assertIn("refusing a next link", err)
        self.assertNotIn("maskprobe42", err)

    def test_errors_are_masked_before_they_are_cut(self):
        url = "https://user:fakepass42@" + "h" * (az.ERROR_TEXT - 30) + ".example.org/"
        error = {"error": {"code": "BadRequest", "message": f"cannot reach {url}"}}
        code, _, err, _ = self.cli("status", answers={(ARM, SUBP): [(400, error, {})]})
        self.assertEqual(code, 22)
        self.assertNotIn("fakepass42", err)

    def test_partial_result_error_is_masked(self):
        body = {"tables": [{"columns": [{"name": "A"}], "rows": [[1]]}],
                "error": {"code": "PartialError", "message": "failed for password=fakevalue5"}}  # fmt: skip
        code, _, err, _ = self.cli(
            "logs", WS, "T", answers={(LOGS, f"/v1/workspaces/{WS}/query"): body}
        )
        self.assertEqual(code, 0, err)
        self.assertIn("Partial result", err)
        self.assertNotIn("fakevalue5", err)

    def test_nested_secret_in_a_json_log_cell_is_masked(self):
        cell = '{"dbPassword": {"type": "securestring", "value": "nestedprobe42"}, "location": "eastus"}'
        body = {"tables": [{"columns": [{"name": "Properties"}], "rows": [[cell]]}]}
        code, out, err, _ = self.cli(
            "logs", WS, "T", answers={(LOGS, f"/v1/workspaces/{WS}/query"): body}
        )
        self.assertEqual(code, 0, err)
        self.assertNotIn("nestedprobe42", out)
        shown = json.loads(json.loads(out)["tables"][0]["rows"][0]["Properties"])
        self.assertEqual(shown["dbPassword"]["value"], "[redacted]")
        self.assertEqual(shown["location"], "eastus")

    def test_nested_secret_in_json_inside_an_error_message_is_masked(self):
        message = 'deployment failed: {"parameters": {"adminSecret": {"value": "nestedprobe43"}}} (see portal)'
        error = {"error": {"code": "BadRequest", "message": message}}
        code, _, err, _ = self.cli("status", answers={(ARM, SUBP): [(400, error, {})]})
        self.assertEqual(code, 22)
        self.assertNotIn("nestedprobe43", err)
        self.assertIn("deployment failed:", err)

    def test_json_with_nothing_to_hide_keeps_its_layout(self):
        text = 'row {"a":1,  "b": [2, 3]} and {not json'
        self.assertEqual(az.mask_text(text), (text, 0))

    def test_cut_short_or_too_deep_json_falls_back_to_the_text_masks(self):
        for text in (
            '{"k": ' * 5000 + "password=deepprobe44",
            '{"x":' * 5000 + '"password=deepprobe44"' + "}" * 5000,
        ):
            shown, count = az.mask_text(text)
            self.assertNotIn("deepprobe44", shown)
            self.assertEqual(count, 1)

    def test_ordinary_text_is_untouched(self):
        text = "Deleted resource group rg-one; status=Succeeded; https://portal.azure.com/#view"
        self.assertEqual(az.mask_text(text), (text, 0))


if __name__ == "__main__":
    unittest.main()
