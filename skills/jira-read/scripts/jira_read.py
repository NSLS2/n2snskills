#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Read NSLS-II Jira issues: initiatives, epics and tasks.

This script only reads: it makes GET requests to a short list of Jira REST paths and changes nothing; the client it
uses has no way to write. Requests go to the one Jira host named in the site file, through the shared library in
skills/_lib: redirects are not followed, no proxy is used and the requests are paced.

Credentials: the user's own Atlassian API token, the file jira/token of the credentials directory, sent as a Bearer
token (no e-mail address is needed). The token is held in memory only: it is never printed, put on a command line or
written anywhere.

Settings (API URL, browse URL, project, done status, start-date field, token location) come from the site file
`_site/nsls2.env` beside the skills, read as data.

Limits, on purpose (see "Limits" in SKILL.md): one user at a time, a tracker whose issues have tens of comments, and
a snapshot read over several requests, so a change made in Jira while a command runs may be missed.

Exit codes: 0 done, 1 failed, 2 bad usage, 3 refused by a safety rule (an existing file is not replaced).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "_lib"))
import n2sn_jira as jira
import n2sn_skills as lib

EXPORT_COLUMNS = ["key", "type", "status", "assignee", "due", "parent", "summary"]
FORMULA_START = ("=", "+", "-", "@")
INVISIBLE = " \t\r\n\x0b\x0c\x00\x01\x02\x03\x04\x05\x06\x07\x08\x0e\x0f\xa0"


def csv_cell(value: str) -> str:
    """A spreadsheet runs a cell that starts with = + - or @ as a formula, and Jira's text is written by others, so
    such a cell, and one that starts with a tab or a carriage return, gets a leading apostrophe and stays text.
    White space and control characters in front are looked through."""
    text = str(value)
    if text.lstrip(INVISIBLE).startswith(FORMULA_START) or text.startswith(
        ("\t", "\r")
    ):
        return "'" + text
    return text


FENCED_COMMANDS = {
    "issue",
    "search",
    "mine",
    "tree",
    "history",
    "transitions",
    "user",
    "watch",
}


def link_lines(fields: dict[str, Any]) -> Iterator[str]:
    """One line per issue link, worded from the point of view of this issue."""
    for link in fields.get("issuelinks") or []:
        kind = link.get("type") or {}
        phrase = kind.get("inward") if "inwardIssue" in link else kind.get("outward")
        other = link.get("inwardIssue") or link.get("outwardIssue") or {}
        other_fields = other.get("fields") or {}
        status = jira.one_line(jira.dig(other_fields, "status", "name", default="?"))
        summary = jira.one_line(other_fields.get("summary", ""))[:80]
        yield f"  {jira.one_line(phrase)}: {other.get('key')} [{status}] {summary}"


def shorten(text: str, args: argparse.Namespace, note: str) -> str:
    """`text` cut at --chars characters, with `note` after the cut, unless --full."""
    if args.full or len(text) <= args.chars:
        return text
    return text[: args.chars] + note


class ReadCommands(jira.Commands):
    def execute(self, name: str, args: argparse.Namespace) -> None:
        """Every command that prints text written by others prints it inside the untrusted-data fence, except with
        --json, whose output is an envelope that says the same."""
        if name in FENCED_COMMANDS and not getattr(args, "json", False):
            with self.fenced():
                super().execute(name, args)
        else:
            super().execute(name, args)

    def say_json(self, data: Any, **extra: Any) -> None:
        """The raw Jira answer, in an envelope that says it holds text written by others. `extra` adds keys that
        are ours, such as whether a search was cut short."""
        envelope = {"untrusted_external_data": jira.UNTRUSTED_NOTICE, "data": data}
        self.say(json.dumps({**envelope, **extra}, indent=1))

    def cmd_whoami(self, a: argparse.Namespace) -> None:
        me = self.jira.me()
        fields = [
            jira.display_name(me),
            jira.one_line(me.get("emailAddress")),
            f"accountId {jira.one_line(me.get('accountId'))}",
            f"active {jira.one_line(me.get('active'))}",
        ]
        self.say(" | ".join(fields))
        token_file = self.jira.client.auth.token_file
        self.say(
            f"credentials: Bearer token from {token_file}; API {self.s.api.split('/ex/')[0]}"
        )

    def cmd_issue(self, a: argparse.Namespace) -> None:
        fields = f"{jira.DETAIL_FIELDS},description,comment,labels,reporter,created,updated,{self.s.start_field}"
        data = self.jira.get_issue(a.key, fields)
        if a.json:
            self.say_json(data)
            return
        f = data["fields"]
        self.say(jira.issue_line(data, self.clock.today(), self.s.done))
        self.say(self.detail_line(f))
        self.say(
            f"  created {str(f.get('created'))[:10]} | updated {str(f.get('updated'))[:10]} | {self.s.browse}/browse/{data['key']}"
        )
        for line in link_lines(f):
            self.say(line)
        self.show_description(f, a)
        self.show_comments(f, a)

    def detail_line(self, f: dict[str, Any]) -> str:
        return (
            f"  type {jira.one_line(jira.dig(f, 'issuetype', 'name'))} | parent {jira.dig(f, 'parent', 'key', default='-')} | "
            f"reporter {jira.display_name(f.get('reporter'))} | start {f.get(self.s.start_field) or '-'} | "
            f"estimate {jira.one_line(jira.estimate_of(f))} | watchers {jira.watch_count(f)} | "
            f"labels {jira.one_line(', '.join(f.get('labels') or [])) or '-'}"
        )

    def show_description(self, f: dict[str, Any], a: argparse.Namespace) -> None:
        text = jira.defang(jira.adf_to_text(f.get("description")))
        if text:
            self.say("DESCRIPTION:\n" + shorten(text, a, "\n[cut; --full shows all]"))

    def show_comments(self, f: dict[str, Any], a: argparse.Namespace) -> None:
        shown, total = self.jira.recent_comments(a.key, f.get("comment"), a.comments)
        if total:
            self.say(f"COMMENTS ({total}; last {len(shown)} shown):")
        for c in shown:
            body = shorten(jira.defang(jira.adf_to_text(c.get("body"))), a, " [cut]")
            self.say(
                f"--- {c['created'][:16]} {jira.display_name(c.get('author'))}\n{body}"
            )

    def cmd_search(self, a: argparse.Namespace) -> None:
        issues, more = self.jira.search(a.jql, jira.LIST_FIELDS, a.max)
        if a.json:
            self.say_json(issues, more_exist=more)
            return
        today = self.clock.today()
        for issue in issues:
            self.say(jira.issue_line(issue, today, self.s.done))
        self.say(
            f"{len(issues)} issue(s)" + ("; more exist, raise --max" if more else "")
        )

    def cmd_mine(self, a: argparse.Namespace) -> None:
        done = "" if a.all else " AND statusCategory != Done"
        issues, more = self.jira.search(
            f"assignee = currentUser(){done} ORDER BY duedate ASC, key ASC",
            jira.LIST_FIELDS,
            a.max,
        )
        today = self.clock.today()
        groups: dict[str, list[dict[str, Any]]] = {}
        names: dict[str, str] = {}
        for issue in issues:
            parent = issue["fields"].get("parent") or {}
            key = parent.get("key", "(no parent)")
            summary = jira.dig(parent, "fields", "summary", default="")
            names[key] = jira.one_line(summary)[:70]
            groups.setdefault(key, []).append(issue)
        for key, items in groups.items():
            self.say(f"{key} {names[key]}")
            for issue in items:
                self.say(jira.issue_line(issue, today, self.s.done, "  "))
        self.say(
            f"{len(issues)} issue(s) in {len(groups)} group(s)"
            + ("; more exist, raise --max" if more else "")
        )

    def cmd_tree(self, a: argparse.Namespace) -> None:
        root = self.jira.get_issue(a.key)
        self.say(self.tree_line(root, 0))
        counts: dict[str, int] = {}
        root_type = jira.dig(root["fields"], "issuetype", "name")
        limit = a.depth or (2 if root_type == "Initiative" else 1)

        def children(parent: str) -> list[dict[str, Any]]:
            found, more = self.jira.search(
                f"parent = {parent} ORDER BY key ASC", jira.LIST_FIELDS, a.max
            )
            if more:
                self.say(f"  [more than {a.max} children of {parent}; raise --max]")
            return found

        def show(issue: dict[str, Any], depth: int) -> None:
            fields = issue["fields"]
            self.say(self.tree_line(issue, depth))
            name = jira.one_line(jira.dig(fields, "status", "name", default="?"))
            counts[name] = counts.get(name, 0) + 1
            kind = jira.dig(fields, "issuetype", "name")
            if depth < limit and (a.deep or kind in ("Epic", "Initiative")):
                for child in children(issue["key"]):
                    show(child, depth + 1)

        for child in children(a.key):
            show(child, 1)
        self.say("counts: " + ", ".join(f"{n} {s}" for s, n in sorted(counts.items())))

    def tree_line(self, issue: dict[str, Any], depth: int) -> str:
        """The line of an issue in the tree, with its unfinished blockers."""
        line = jira.issue_line(issue, self.clock.today(), self.s.done, "  " * depth)
        wait = jira.blockers(issue["fields"], self.s.done)
        return line + (f"  <- blocked by {', '.join(wait)}" if wait else "")

    def cmd_history(self, a: argparse.Namespace) -> None:
        rows = self.jira.status_history(a.key)
        for when, who, before, after in rows:
            self.say(
                f"{when} {who:<24} {jira.one_line(before)} -> {jira.one_line(after)}"
            )
        done = [r for r in rows if r[3] == self.s.done]
        self.say(f"completed_on: {done[-1][0] if done else '(not completed)'}")

    def cmd_transitions(self, a: argparse.Namespace) -> None:
        issue = self.jira.get_issue(a.key, "status")
        self.say(f"{a.key} is {jira.one_line(issue['fields']['status']['name'])}")
        for t in self.jira.transitions(a.key):
            self.say(
                f"  {jira.one_line(t['name'])} -> {jira.one_line(t['to']['name'])}"
            )

    def cmd_user(self, a: argparse.Namespace) -> None:
        if jira.EMAIL_RE.fullmatch(a.email) is None:
            raise jira.Fail("Give an e-mail address.", 2)
        found = self.jira.find_people(a.email)
        for u in found:
            self.say(
                f"{jira.one_line(u.get('accountId'))} | {jira.display_name(u)} | {jira.one_line(u.get('emailAddress'))}"
            )
        if not found:
            self.say("no match")

    def cmd_export(self, a: argparse.Namespace) -> None:
        path = Path(a.csv)
        if path.exists() and not a.force:
            raise jira.Fail(f"{path} exists; use --force to replace it.", 3)
        issues, more = self.jira.search(a.jql, jira.LIST_FIELDS, a.max)
        columns = EXPORT_COLUMNS + (["completed_on"] if a.completed_on else [])
        # Every row, with its completion date, is read before the file is opened: a Jira failure on the way then
        # leaves no partial file, and with --force the old file is not lost.
        rows = []
        for issue in issues:
            row = self.export_row(issue)
            if a.completed_on:
                row.append(self.jira.completed_on(issue["key"]))
            rows.append(row)
        self.write_csv(path, columns, rows, a.force)
        self.say(
            f"wrote {len(rows)} row(s) to {path}"
            + ("; more exist, raise --max" if more else "")
        )

    @staticmethod
    def write_csv(
        path: Path, columns: list[str], rows: list[list[str]], replace: bool
    ) -> None:
        import csv

        # "x" fails if another process made the file meanwhile; --force asks for "w".
        try:
            handle = path.open(
                "w" if replace else "x", newline="", encoding="utf-8-sig"
            )
        except FileExistsError:
            raise jira.Fail(f"{path} exists; use --force to replace it.", 3) from None
        with handle:
            writer = csv.writer(handle)
            writer.writerow(columns)
            for row in rows:
                writer.writerow([csv_cell(cell) for cell in row])

    @staticmethod
    def export_row(issue: dict[str, Any]) -> list[str]:
        f = issue["fields"]
        return [
            issue["key"],
            jira.dig(f, "issuetype", "name", default=""),
            jira.dig(f, "status", "name", default=""),
            jira.display_name(f.get("assignee")) if f.get("assignee") else "",
            f.get("duedate") or "",
            jira.dig(f, "parent", "key", default=""),
            f.get("summary", ""),
        ]

    def cmd_watch(self, a: argparse.Namespace) -> None:
        key = jira.need_key(a.key)
        listed = self.jira.get(f"/rest/api/3/issue/{key}/watchers") or {}
        people = listed.get("watchers", [])
        self.say(f"{key}: {len(people)} watcher(s)")
        for w in people:
            email = jira.one_line(w.get("emailAddress") or "-")
            self.say(f"  {jira.display_name(w)} | {email}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="jira_read.py", description=__doc__.split("\n\n")[0]
    )
    sub = p.add_subparsers(dest="command", required=True)

    def add(name: str, help_: str) -> argparse.ArgumentParser:
        return sub.add_parser(name, help=help_, description=help_)

    add("whoami", "the account behind the credentials")
    s = add("issue", "one issue: fields, links, description, recent comments")
    s.add_argument("key")
    s.add_argument(
        "--comments", type=int, default=5, help="how many recent comments (default 5)"
    )
    s.add_argument(
        "--chars",
        type=int,
        default=1500,
        help="cut each text at this length (default 1500)",
    )
    s.add_argument("--full", action="store_true", help="do not cut texts")
    s.add_argument(
        "--json",
        action="store_true",
        help="the raw Jira answer, wrapped with an untrusted-data notice",
    )
    s = add("search", "issues matching a JQL query")
    s.add_argument("jql")
    s.add_argument("--max", type=int, default=100)
    s.add_argument(
        "--json",
        action="store_true",
        help="the raw Jira answers, wrapped with an untrusted-data notice and a more_exist flag",
    )
    s = add("mine", "your open issues, grouped by parent and ordered by due date")
    s.add_argument("--all", action="store_true", help="include finished issues")
    s.add_argument("--max", type=int, default=200)
    s = add(
        "tree",
        "an initiative or epic with its children, due dates, blockers and status counts",
    )
    s.add_argument("key")
    s.add_argument(
        "--depth",
        type=int,
        default=0,
        help="levels below the key (default: 2 for an initiative, else 1)",
    )
    s.add_argument(
        "--deep", action="store_true", help="also open children that are not epics"
    )
    s.add_argument("--max", type=int, default=200)
    s = add("history", "status changes of an issue and when it was completed")
    s.add_argument("key")
    s = add("transitions", "the status changes an issue allows now")
    s.add_argument("key")
    s = add("user", "the Jira account for an e-mail address")
    s.add_argument("email")
    s = add("export", "write the issues of a JQL query to a CSV file")
    s.add_argument("jql")
    s.add_argument("--csv", required=True)
    s.add_argument(
        "--completed-on",
        action="store_true",
        help="add the completion date (one extra request per issue)",
    )
    s.add_argument("--force", action="store_true", help="replace an existing file")
    s.add_argument("--max", type=int, default=500)
    s = add("watch", "list the watchers of an issue")
    s.add_argument("key")
    return p


def run(argv: list[str], seams: jira.Seams | None = None) -> int:
    return jira.run(argv, build_parser(), ReadCommands, seams=seams)


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    return run(sys.argv[1:])


if __name__ == "__main__":
    lib.run_main(main)
