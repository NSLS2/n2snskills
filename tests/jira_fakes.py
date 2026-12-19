"""Fakes for the tests of the Jira skills: a fake Jira server, a fake clock and a base test case. Invented data only
(no network, no real people, hosts or projects). Not a test module itself; the test files load it by path.
"""

from __future__ import annotations

import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "skills" / "_lib"))
import n2sn_jira as jira
import n2sn_skills as lib

TOKEN = "FAKEAPITOKENfakefake1234567890"
CLOUD = "/ex/jira/11111111-2222-3333-4444-555555555555"
SITE = f"""# test settings
JIRA_API_URL=https://api.atlassian-us-gov-mod.com{CLOUD}
JIRA_BROWSE_URL=https://example.atlassian-us-gov-mod.net
JIRA_PROJECT=TEST
JIRA_DONE_STATUS=Completed
JIRA_START_FIELD=customfield_10000
JIRA_TOKEN_SUBPATH=jira/token
"""
ALICE = {
    "accountId": "acc-alice",
    "displayName": "Example, Alice",
    "emailAddress": "alice@example.org",
    "active": True,
}
BOB = {
    "accountId": "acc-bob",
    "displayName": "Example, Bob",
    "emailAddress": "bob@example.org",
    "active": True,
}
WORKFLOW = {
    "Open": [("Begin work", "In Progress"), ("Cancel issue", "Canceled")],
    "In Progress": [("Work completed", "Completed"), ("Back", "Open")],
    "Completed": [("Re-open", "In Progress")],
}
ISSUE_PATH = re.compile(
    r"/rest/api/3/issue/([A-Z]+-[0-9]+)(/comment|/transitions|/watchers|/changelog)?"
)
ISSUE_DEFAULTS = {
    "status": "Open",
    "assignee": None,
    "parent": None,
    "due": None,
    "labels": [],
    "description": None,
    "start": None,
    "estimate": None,
    "watchers": [],
    "changelog": [],
    "comments": [],
}


def status_object(name):
    done = "done" if name == "Completed" else "indeterminate"
    return {"name": name, "statusCategory": {"key": done}}


def status_change(when, before, after):
    """One changelog entry, by Bob, that moves an issue from `before` to `after`."""
    item = {"field": "status", "fromString": before, "toString": after}
    return {"created": when, "author": BOB, "items": [item]}


class FakeClock:
    NOW = 1_794_000_000

    def __init__(self, today="2026-12-18"):
        self._today = jira.dt.date.fromisoformat(today)
        self.slept = []
        self.now = self.NOW * 10**9

    def today(self):
        return self._today

    def now_ns(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += int(seconds * 1e9)


class FakeJira:
    """Just enough of the Jira REST API for the calls the skills make. Call it like the library's transport."""

    def __init__(self):
        self.requests, self.issues, self.links, self.script = [], {}, [], []
        self.drop = 0  # the next calls raise a connection error
        self.script_method = None  # answer scripted replies only to this method
        self.page_size = 100
        self.changelog_page_size = 100  # the most changelog entries one answer holds
        self.comment_page_limit = 1000  # the most comments the issue itself holds
        self.comment_endpoint_cap = (
            1000  # the most comments the comment endpoint answers with
        )
        self.retry_after = "1"  # what scripted answers say in Retry-After
        self.forbidden = []  # paths that end like this are answered with a 403
        self.me = ALICE  # the account /myself answers with
        self.raw_answer = (
            None  # bytes to answer every request with, as a 200, instead of JSON
        )
        self.arriving = []  # comments that appear on an issue when its comment endpoint is first read
        self.people = {"acc-alice": ALICE, "acc-bob": BOB}
        self.fixed_routes = {
            ("GET", "/rest/api/3/myself"): lambda q, b: self.me,
            ("GET", "/rest/api/3/user/assignable/search"): self.find_people,
            ("GET", "/rest/api/3/search/jql"): lambda q, b: self.search(q),
        }
        self.issue_routes = {
            ("GET", ""): self.get_issue,
            ("GET", "/watchers"): self.get_watchers,
            ("GET", "/transitions"): self.get_transitions,
            ("GET", "/changelog"): self.get_changelog,
            ("GET", "/comment"): self.get_comments,
        }

    def add(self, key, summary, kind="Task", **fields):
        unknown = set(fields) - set(ISSUE_DEFAULTS)
        assert not unknown, unknown
        defaults = {
            k: (list(v) if isinstance(v, list) else v)
            for k, v in ISSUE_DEFAULTS.items()
        }
        self.issues[key] = {
            "key": key,
            "summary": summary,
            "type": kind,
            **defaults,
            **fields,
        }

    # -- what an issue looks like to the script
    def shape(self, issue, wanted):
        parent = self.issues.get(issue["parent"])
        out = {
            "summary": issue["summary"],
            "status": status_object(issue["status"]),
            "issuetype": {"name": issue["type"]},
            "duedate": issue["due"],
            "assignee": self.people.get(issue["assignee"]),
            "labels": issue["labels"],
            "description": issue["description"],
            "parent": {"key": parent["key"], "fields": {"summary": parent["summary"]}}
            if parent
            else None,
            "comment": {
                "comments": issue["comments"][: self.comment_page_limit],
                "total": len(issue["comments"]),
            },
            "customfield_10000": issue["start"],
            "reporter": ALICE,
            "created": "2026-12-01T09:00:00.000+0000",
            "updated": "2026-12-02T09:00:00.000+0000",
            "issuelinks": self.link_entries(issue["key"]),
            "timetracking": {"originalEstimate": issue["estimate"]}
            if issue["estimate"]
            else {},
            "watches": {"watchCount": len(issue["watchers"]), "isWatching": False},
        }
        return {k: v for k, v in out.items() if k in wanted}

    def link_entries(self, key):
        entries = []
        for kind, blocker, blocked in self.links:
            blocks = kind == "Blocks"
            for me, other, side in (
                (blocked, blocker, "inwardIssue"),
                (blocker, blocked, "outwardIssue"),
            ):
                if key == me:
                    link_type = {
                        "name": kind,
                        "inward": "is blocked by" if blocks else "relates to",
                        "outward": "blocks" if blocks else "relates to",
                    }
                    entries.append({"type": link_type, side: self.link_end(other)})
        return entries

    def link_end(self, key):
        other = self.issues[key]
        fields = {"summary": other["summary"], "status": status_object(other["status"])}
        return {"key": key, "fields": fields}

    # -- the transport
    def __call__(self, url, headers, timeout, data=None, method="GET"):
        parts = urlsplit(url)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        body = json.loads(data) if data else None
        self.requests.append(
            {
                "method": method,
                "host": parts.netloc,
                "path": parts.path,
                "query": query,
                "body": body,
                "headers": headers,
            }
        )
        if self.drop and self.script_method in (None, method):
            self.drop -= 1
            raise ConnectionError("connection reset")
        if self.script and self.script_method in (None, method):
            status, payload = self.script.pop(0)
            headers = {"retry-after": self.retry_after}
            return status, json.dumps(payload).encode(), headers
        if any(parts.path.endswith(end) for end in self.forbidden):
            return 403, b'{"errorMessages": ["not allowed"]}', {}
        if self.raw_answer is not None:
            return 200, self.raw_answer, {}
        assert parts.path.startswith(CLOUD), parts.path
        reply = self.route(method, parts.path[len(CLOUD) :], query, body)
        status, payload = reply if isinstance(reply, tuple) else (200, reply)
        return status, json.dumps(payload).encode(), {}

    def route(self, method, path, query, body):
        handler = self.fixed_routes.get((method, path))
        if handler:
            return handler(query, body)
        match = ISSUE_PATH.fullmatch(path)
        if not match:
            return 404, {"errorMessages": ["no route"]}
        issue = self.issues.get(match.group(1))
        if issue is None:
            return 404, {"errorMessages": ["Issue does not exist"]}
        handler = self.issue_routes.get((method, match.group(2) or ""))
        if handler is None:
            return 404, {"errorMessages": ["no route"]}
        return handler(issue, query, body)

    # -- the routes
    def find_people(self, query, body):
        needle = query["query"].lower()
        return [p for p in self.people.values() if needle in p["emailAddress"].lower()]

    def get_issue(self, issue, query, body):
        wanted = query.get("fields", "").split(",")
        return {"key": issue["key"], "fields": self.shape(issue, wanted)}

    def get_changelog(self, issue, query, body):
        start = int(query.get("startAt", 0))
        size = min(int(query.get("maxResults", 100)), self.changelog_page_size)
        entries = issue["changelog"]
        return {
            "startAt": start,
            "maxResults": size,
            "total": len(entries),
            "isLast": start + size >= len(entries),
            "values": entries[start : start + size],
        }

    def get_comments(self, issue, query, body):
        issue["comments"].extend(self.arriving)
        self.arriving = []
        start = int(query.get("startAt", 0))
        size = min(int(query.get("maxResults", 100)), self.comment_endpoint_cap)
        comments = issue["comments"]
        return {
            "startAt": start,
            "maxResults": size,
            "total": len(comments),
            "comments": comments[start : start + size],
        }

    def get_watchers(self, issue, query, body):
        return {
            "watchCount": len(issue["watchers"]),
            "watchers": [self.people[w] for w in issue["watchers"]],
        }

    def get_transitions(self, issue, query, body):
        steps = WORKFLOW.get(issue["status"], [])
        return {
            "transitions": [
                {"id": str(n), "name": name, "to": {"name": to}}
                for n, (name, to) in enumerate(steps, 1)
            ]
        }

    def search(self, query):
        jql = query["jql"]
        found = list(self.issues.values())
        child = re.search(r"parent = ([A-Z]+-[0-9]+)", jql)
        if child:
            found = [i for i in found if i["parent"] == child.group(1)]
        if "currentUser()" in jql:
            found = [i for i in found if i["assignee"] == "acc-alice"]
            if "statusCategory != Done" in jql:
                found = [i for i in found if i["status"] != "Completed"]
        start = int(query.get("nextPageToken", 0))
        size = min(self.page_size, int(query["maxResults"]))
        wanted = query["fields"].split(",")
        result = {
            "issues": [
                {"key": i["key"], "fields": self.shape(i, wanted)}
                for i in found[start : start + size]
            ]
        }
        if start + size < len(found):
            result["nextPageToken"] = str(start + size)
        return result


def build_tracker(fake):
    """A small invented tracker: an initiative, an epic and four tasks, two of them Bob's."""
    fake.add("TEST-1", "Initiative A", kind="Initiative", assignee="acc-alice")
    fake.add(
        "TEST-2",
        "Epic one",
        kind="Epic",
        parent="TEST-1",
        assignee="acc-alice",
        due="2027-01-15",
    )
    fake.add(
        "TEST-3", "Own task", parent="TEST-2", assignee="acc-alice", due="2026-12-10"
    )
    fake.add(
        "TEST-4",
        "Bob's task",
        status="In Progress",
        parent="TEST-2",
        assignee="acc-bob",
        due="2026-12-30",
    )
    fake.add(
        "TEST-5",
        "Finished task",
        status="Completed",
        parent="TEST-2",
        assignee="acc-bob",
        due="2026-12-01",
        changelog=[
            status_change("2026-12-05T10:00:00.000+0000", "In Progress", "Completed"),
            status_change("2026-12-03T10:00:00.000+0000", "Open", "In Progress"),
        ],
    )
    fake.add("TEST-6", "Unassigned task", parent="TEST-2")


class JiraCase(unittest.TestCase):
    """A temporary site file and token directory, the fake Jira and a clock. A subclass sets `run_script` to the
    `run` function of the script under test (use `staticmethod(...)`)."""

    run_script = None

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.site = self.dir / "nsls2.env"
        self.site.write_text(SITE)
        self.creds = self.dir / "creds" / "jira"
        self.creds.mkdir(parents=True)
        (self.creds / "token").write_text(TOKEN + "\n")
        self.fake, self.clock = FakeJira(), FakeClock()
        build_tracker(self.fake)

    def environ(self):
        return {"N2SN_CREDS_DIR": str(self.dir / "creds")}

    def go(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        seams = jira.Seams(
            site_file=self.site,
            transport=self.fake,
            clock=self.clock,
            environ=self.environ(),
            out=out,
            err=err,
        )
        code = self.run_script(list(argv), seams)
        self.assertNotIn(TOKEN, out.getvalue() + err.getvalue())
        return code, out.getvalue(), err.getvalue()

    def client(self):
        settings = jira.Settings(lib.SiteFile(self.site))
        auth = jira.Auth(settings, self.environ())
        return jira.Client(settings, auth, self.fake, self.clock)

    def writes(self):
        return [r for r in self.fake.requests if r["method"] != "GET"]
