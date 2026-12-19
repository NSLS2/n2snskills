"""Tests for skills/jira-read: the read commands, the credentials and the client, against a fake Jira server.

python3 -m unittest tests.test_jira_read   (Python 3.11 or newer)
"""

import datetime as dt
import importlib.util
import subprocess
import sys
import unittest
from pathlib import Path

if not hasattr(dt, "UTC"):  # added in Python 3.11
    raise unittest.SkipTest("the Jira skills need Python 3.11 or newer")

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent


def load(name, path):
    """Load a module by path once, so that every test file shares it."""
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, path)
        sys.modules[name] = module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return sys.modules[name]


fakes = load("jira_fakes_under_test", TESTS / "jira_fakes.py")
jira, lib = fakes.jira, fakes.lib
TOKEN, CLOUD, SITE, ALICE, BOB = (
    fakes.TOKEN,
    fakes.CLOUD,
    fakes.SITE,
    fakes.ALICE,
    fakes.BOB,
)
FakeClock = fakes.FakeClock
read = load(
    "jira_read_under_test", ROOT / "skills" / "jira-read" / "scripts" / "jira_read.py"
)


def doc(text, bullets=()):
    """A Jira document with one paragraph and, optionally, a bullet list."""
    para = {"type": "paragraph", "content": [{"type": "text", "text": text}]}
    content = [para]
    if bullets:
        items = [
            {
                "type": "listItem",
                "content": [
                    {"type": "paragraph", "content": [{"type": "text", "text": b}]}
                ],
            }
            for b in bullets
        ]
        content.append({"type": "bulletList", "content": items})
    return {"type": "doc", "version": 1, "content": content}


class Base(fakes.JiraCase):
    run_script = staticmethod(read.run)


class Retries(Base):
    def test_a_read_is_repeated_after_a_connection_problem_and_a_5xx(self):
        self.fake.drop = 2
        code, _out, _ = self.go("whoami")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.fake.requests), 3)
        self.fake.requests.clear()
        self.fake.script, self.fake.script_method = [(503, {})], "GET"
        self.assertEqual(self.go("whoami")[0], 0)
        self.assertEqual(len(self.fake.requests), 2)

    def test_a_read_gives_up_after_three_tries(self):
        self.fake.drop = 5
        code, _, err = self.go("whoami")
        self.assertEqual(code, 1)
        self.assertIn("Could not reach", err)
        self.assertEqual(len(self.fake.requests), 3)


class Credentials(Base):
    def test_the_token_is_sent_as_a_bearer_token_and_needs_no_address(self):
        code, out, _ = self.go("whoami")
        self.assertEqual(code, 0)
        request = self.fake.requests[0]
        self.assertEqual(request["headers"]["Authorization"], f"Bearer {TOKEN}")
        self.assertEqual(request["host"], "api.atlassian-us-gov-mod.com")
        self.assertEqual(request["headers"]["Accept"], "application/json")
        self.assertIn("Bearer token from", out)
        self.assertNotIn(TOKEN, out)

    def test_an_e_mail_file_beside_the_token_is_ignored(self):
        (self.creds / "email").write_text("alice@example.org\n")
        self.go("whoami")
        sent = self.fake.requests[0]["headers"]["Authorization"]
        self.assertEqual(sent, f"Bearer {TOKEN}")

    def test_a_jwt_shaped_token_is_sent_the_same_way(self):
        (self.creds / "token").write_text("eyJhbGciOiJub25l.eyJzdWIiOiJ4In0.c2ln\n")
        self.go("whoami")
        sent = self.fake.requests[0]["headers"]["Authorization"]
        self.assertEqual(sent, "Bearer eyJhbGciOiJub25l.eyJzdWIiOiJ4In0.c2ln")

    def test_401_asks_for_a_new_token_and_never_shows_it(self):
        self.fake.script = [(401, {})]
        code, _, err = self.go("whoami")
        self.assertEqual(code, 1)
        self.assertIn("refused the token", err)
        self.assertIn("create a new Atlassian API token", err)
        self.assertNotIn("e-mail", err)

    def test_missing_token(self):
        (self.creds / "token").unlink()
        code, _, err = self.go("whoami")
        self.assertEqual(code, 1)
        self.assertIn("Jira token missing", err)
        self.assertEqual(self.fake.requests, [])

    def test_a_token_with_odd_characters_is_unreadable(self):
        (self.creds / "token").write_text("short\n")
        code, _, err = self.go("whoami")
        self.assertEqual(code, 1)
        self.assertIn("Jira token unreadable", err)
        self.assertNotIn("short", err)

    def test_site_file_must_name_a_jira_host(self):
        self.site.write_text(
            SITE.replace("api.atlassian-us-gov-mod.com", "evil.example.com")
        )
        code, _, err = self.go("whoami")
        self.assertEqual(code, 1)
        self.assertIn("unexpected value", err)
        self.assertEqual(self.fake.requests, [])

    def test_a_token_path_that_climbs_out_is_refused(self):
        self.site.write_text(SITE.replace("jira/token", "../token"))
        code, _, _err = self.go("whoami")
        self.assertEqual(code, 1)
        self.assertEqual(self.fake.requests, [])

    def test_missing_site_file(self):
        self.site.unlink()
        code, _, err = self.go("whoami")
        self.assertEqual(code, 1)
        self.assertIn("is missing", err)


class Guards(Base):
    def test_delete_and_unknown_paths_are_refused_before_any_request(self):
        client = self.client()
        for method, path in (
            ("DELETE", "/rest/api/3/issue/TEST-1"),
            ("GET", "/rest/api/3/issue/TEST-1/properties"),
            ("PUT", "/rest/api/3/issue"),
            ("POST", "/rest/api/3/project"),
            ("GET", "/rest/api/2/myself"),
        ):
            with self.assertRaises(lib.Exit) as caught:
                client.request(method, path)
            self.assertEqual(caught.exception.code, 2)
        self.assertEqual(self.fake.requests, [])

    def test_429_is_retried_and_waited_for(self):
        self.fake.script = [(429, {}), (429, {})]
        code, _out, _ = self.go("whoami")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.fake.requests), 3)
        self.assertIn(1.0, self.clock.slept)

    def test_redirect_is_refused(self):
        self.fake.script = [(302, {})]
        code, _, err = self.go("whoami")
        self.assertEqual(code, 1)
        self.assertIn("redirected", err)

    def test_400_shows_jira_detail(self):
        self.fake.script = [
            (400, {"errorMessages": [], "errors": {"duedate": "bad date"}})
        ]
        _, _, err = self.go("whoami")
        self.assertIn("duedate: bad date", err)


class Reads(Base):
    def test_issue_shows_text_links_and_comments(self):
        self.fake.issues["TEST-3"]["description"] = doc(
            "Do the thing.", bullets=["step one", "step two"]
        )
        self.fake.issues["TEST-3"]["comments"] = [
            {
                "created": f"2026-12-0{n}T10:00:00.000+0000",
                "author": BOB,
                "body": doc(f"comment {n}"),
            }
            for n in range(1, 5)
        ]
        self.fake.links.append(("Blocks", "TEST-4", "TEST-3"))
        code, out, _ = self.go("issue", "TEST-3", "--comments", "2")
        self.assertEqual(code, 0)
        self.assertIn("is blocked by: TEST-4", out)
        self.assertIn("- step one", out)
        self.assertIn("comment 4", out)
        self.assertIn("comment 3", out)
        self.assertNotIn("comment 2", out)
        self.assertIn("UNTRUSTED EXTERNAL DATA", out)
        self.assertIn("OVERDUE 8d", out)
        self.assertEqual(self.writes(), [])

    def test_search_pages_and_limit(self):
        self.fake.page_size = 2
        code, out, _ = self.go("search", "parent = TEST-2", "--max", "10")
        self.assertEqual(code, 0)
        self.assertIn("4 issue(s)", out)
        self.assertEqual(
            len([r for r in self.fake.requests if r["path"].endswith("search/jql")]), 2
        )
        self.fake.requests.clear()
        _, out, _ = self.go("search", "parent = TEST-2", "--max", "3")
        self.assertIn("3 issue(s); more exist", out)

    def test_tree_for_an_initiative_shows_two_levels_blockers_and_counts(self):
        self.fake.links.append(("Blocks", "TEST-4", "TEST-3"))
        code, out, _ = self.go("tree", "TEST-1")
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertTrue(lines[1].startswith("  TEST-2"))
        self.assertTrue(lines[2].startswith("    TEST-3"))
        self.assertIn("<- blocked by TEST-4 (In Progress)", out)
        self.assertIn("counts: 1 Completed, 1 In Progress, 3 Open", out)

    def test_tree_does_not_flag_a_finished_blocker(self):
        self.fake.links.append(("Blocks", "TEST-5", "TEST-3"))
        _, out, _ = self.go("tree", "TEST-2")
        self.assertNotIn("blocked by", out)

    def test_overdue_uses_the_clock_and_ignores_finished_issues(self):
        _, out, _ = self.go("tree", "TEST-2")
        self.assertRegex(out, r"TEST-3 .*OVERDUE 8d")
        self.assertNotRegex(out, r"TEST-5 .*OVERDUE")

    def test_mine_groups_by_parent_and_skips_finished(self):
        code, out, _ = self.go("mine")
        self.assertEqual(code, 0)
        self.assertIn("TEST-2 Epic one", out)
        self.assertIn("TEST-3", out)
        self.assertNotIn("TEST-5", out)
        self.assertIn("group(s)", out)

    def test_history_gives_the_completion_date(self):
        _, out, _ = self.go("history", "TEST-5")
        self.assertIn("completed_on: 2026-12-05T10:00", out)
        self.assertLess(
            out.index("Open -> In Progress"), out.index("In Progress -> Completed")
        )
        _, out, _ = self.go("history", "TEST-3")
        self.assertIn("(not completed)", out)

    def test_transitions_and_user(self):
        _, out, _ = self.go("transitions", "TEST-3")
        self.assertIn("Begin work -> In Progress", out)
        _, out, _ = self.go("user", "bob@example.org")
        self.assertIn("acc-bob | Example, Bob", out)

    def test_export_csv_and_no_overwrite(self):
        target = self.dir / "out.csv"
        code, _out, _ = self.go(
            "export", "parent = TEST-2", "--csv", str(target), "--completed-on"
        )
        self.assertEqual(code, 0)
        text = target.read_text(encoding="utf-8-sig").splitlines()
        self.assertEqual(
            text[0], "key,type,status,assignee,due,parent,summary,completed_on"
        )
        self.assertTrue(
            any(
                line.startswith(
                    "TEST-5,Task,Completed,Example,2026-12-01,TEST-2,Finished task,2026-12-05T10:00"
                )
                for line in text
            )
        )
        code, _, _err = self.go("export", "parent = TEST-2", "--csv", str(target))
        self.assertEqual(code, 3)
        self.assertEqual(
            self.go("export", "parent = TEST-2", "--csv", str(target), "--force")[0], 0
        )

    def test_unknown_issue_is_a_clear_failure(self):
        code, _, err = self.go("issue", "TEST-999")
        self.assertEqual(code, 1)
        self.assertIn("Not found", err)

    def test_bad_key_is_usage_error(self):
        code, _, _err = self.go("issue", "not-a-key")
        self.assertEqual(code, 2)

    def test_issue_shows_the_estimate(self):
        self.fake.issues["TEST-3"]["estimate"] = "2d"
        _, out, _ = self.go("issue", "TEST-3")
        self.assertIn("estimate 2d | watchers 0", out)
        _, out, _ = self.go("issue", "TEST-6")
        self.assertIn("estimate - |", out)

    def test_watch_lists(self):
        self.fake.issues["TEST-3"]["watchers"] = ["acc-bob"]
        _, out, _ = self.go("watch", "TEST-3")
        self.assertIn("1 watcher(s)", out)
        self.assertIn("Example, Bob | bob@example.org", out)


class StartUp(unittest.TestCase):
    def test_help_is_cheap_and_imports_no_network_modules(self):
        code = (
            "import importlib.util,sys;"
            f"s=importlib.util.spec_from_file_location('j',{str(ROOT / 'skills' / 'jira-read' / 'scripts' / 'jira_read.py')!r});m=importlib.util.module_from_spec(s);"
            "s.loader.exec_module(m);\ntry:\n m.run(['--help'])\nexcept SystemExit: pass\n"
            "print(sorted(x for x in ('http.client','csv','gzip','ssl') if x in sys.modules))"
        )
        result = subprocess.run(
            [sys.executable, "-c", code], check=False, capture_output=True, text=True
        )
        self.assertIn(
            "[]", result.stdout.splitlines()[-1], result.stdout + result.stderr
        )


if __name__ == "__main__":
    unittest.main()


if __name__ == "__main__":
    unittest.main()
