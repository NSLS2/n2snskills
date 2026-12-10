"""Unit tests for skills/slack-read/scripts/slack_read.py, against a fake Slack Web API on 127.0.0.1.

No network and no real credentials; standard library only (the PDF tests need pypdf and are skipped without it), so
pre-commit runs them with:

    python3 -m unittest discover -s tests

To run the PDF tests as well:

    uv run --python 3.12 --with pypdf==7.2.0 python -m unittest tests.test_slack_read
"""

from __future__ import annotations

import contextlib
import datetime as dt
import importlib.util
import io
import json
import os
import shutil
import stat
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

if not hasattr(dt, "UTC"):  # added in Python 3.11
    raise unittest.SkipTest(
        "slack_read.py needs Python 3.11 or newer; "
        "run: uv run --python 3.12 python -m unittest discover -s tests"
    )

_SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "skills"
    / "slack-read"
    / "scripts"
    / "slack_read.py"
)
_spec = importlib.util.spec_from_file_location("slack_read", _SCRIPT)
slack_read = importlib.util.module_from_spec(_spec)
sys.modules["slack_read"] = slack_read
_spec.loader.exec_module(slack_read)

# Built at run time so that no line of this file looks like a Slack token to gitleaks.
TOKEN = "xoxe." + "xoxp-1-READERTOKEN0001"
EXPIRED_TOKEN = "xoxe." + "xoxp-1-EXPIREDTOKEN0001"
TEAM = "T0TESTTEAM1"
ORG = "E0TESTORG1"
ORG_TOKEN = {"team_id": None, "enterprise_id": ORG, "is_enterprise_install": True}


def site_text(denylist: str = "") -> str:
    return (
        f"SLACK_TEAM_ID={TEAM}\nSLACK_ENTERPRISE_ID={ORG}\nSLACK_DENYLIST={denylist}\n"
    )


def make_pdf(text: str | None) -> bytes:
    """A one-page PDF showing `text` (an empty page when it is None), built by hand so the tests need no PDF writer."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode() if text else b""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1) + b"".join(
        b"%010d 00000 n \n" % o for o in offsets
    )
    return out + b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )


PDFS = {
    "report.pdf": make_pdf("Beamline report"),
    "marked.pdf": make_pdf("OFFICIAL USE ONLY  Beamline report"),
    "scan.pdf": make_pdf(None),
    "broken.pdf": b"%PDF-1.4 this is not a PDF",
}

USERS = {
    "U0AAAAAAA": {
        "id": "U0AAAAAAA",
        "name": "robin",
        "real_name": "Robin Example",
        "tz": "America/New_York",
        "profile": {"title": "Group Leader", "email": "robin@example.org"},
    },
    "U0BBBBBBB": {
        "id": "U0BBBBBBB",
        "name": "alice",
        "real_name": "Alice Example",
        "profile": {"title": "Scientist", "email": "alice@bnl.gov"},
    },
    "U0CCCCCCC": {
        "id": "U0CCCCCCC",
        "name": "botty",
        "real_name": "Botty",
        "is_bot": True,
        "profile": {},
    },
}
CHANNELS = [
    {
        "id": "C0GENERAL1",
        "name": "general",
        "is_private": False,
        "num_members": 120,
        "topic": {"value": "hello"},
        "purpose": {"value": ""},
    },
    {"id": "C0SECRET11", "name": "hr-private", "is_private": True, "num_members": 3},
    {"id": "D0DIRECT11", "is_im": True, "user": "U0BBBBBBB"},
    {"id": "G0GROUPDM1", "name": "mpdm-a--b", "is_mpim": True, "num_members": 3},
]


class FakeSlack(ThreadingHTTPServer):
    """Just enough of the Slack Web API to read from."""

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.access_tokens = {TOKEN}
        self.seen_requests: list[str] = []
        self.params: list[tuple[str, dict]] = []
        self.auth = {"team_id": TEAM}
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}/api"


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, obj: dict) -> None:
        body = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_any(self) -> None:
        url = urllib.parse.urlparse(self.path)
        method = url.path.rsplit("/", 1)[-1]
        q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        srv, auth = self.server, self.headers.get("Authorization", "")
        srv.seen_requests.append(method)
        srv.params.append((method, q))
        token = auth[7:] if auth.startswith("Bearer ") else ""
        if token not in srv.access_tokens:
            return self.reply({"ok": False, "error": "token_expired"})
        if url.path.startswith("/files/"):
            srv.seen_requests.append("download:" + url.path)
            if url.path == "/files/page":
                body, kind = b"<!DOCTYPE html><html>Sign in</html>", "text/html"
            elif url.path.endswith(".pdf"):
                body, kind = PDFS[url.path.rsplit("/", 1)[1]], "application/pdf"
            else:
                body, kind = b"\x89PNG\r\n\x1a\nFAKE", "image/png"
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            return self.wfile.write(body)
        if method == "auth.test":
            return self.reply(
                {
                    "ok": True,
                    "team": "NSLS-II",
                    **srv.auth,
                    "user": "robin",
                    "user_id": "U0AAAAAAA",
                }
            )
        if method == "auth.teams.list":
            return self.reply(
                {
                    "ok": True,
                    "teams": [
                        {"id": "T0TESTTEAM1", "name": "one"},
                        {"id": "T0TESTTEAM2", "name": "two"},
                    ],
                    "response_metadata": {"next_cursor": ""},
                }
            )
        if method == "conversations.list":
            types = set(q.get("types", "public_channel").split(","))
            keep = [
                c
                for c in CHANNELS
                if (c.get("is_im") and "im" in types)
                or (c.get("is_mpim") and "mpim" in types)
                or (
                    not c.get("is_im")
                    and not c.get("is_mpim")
                    and ("private_channel" if c.get("is_private") else "public_channel")
                    in types
                )
            ]
            return self.reply(
                {
                    "ok": True,
                    "channels": keep,
                    "response_metadata": {"next_cursor": ""},
                }
            )
        if q.get("channel") == "C0OTHERWS1":
            return self.reply({"ok": False, "error": "team_access_not_granted"})
        if method == "conversations.info":
            channel = next((c for c in CHANNELS if c["id"] == q.get("channel")), None)
            return self.reply(
                {"ok": True, "channel": channel}
                if channel
                else {"ok": False, "error": "channel_not_found"}
            )
        if (
            method in ("conversations.history", "conversations.replies")
            and q.get("oldest")
            and q.get("oldest") == q.get("latest")
        ):
            host = srv.base[:-4]
            files = {
                "1761234570.000001": [
                    {
                        "id": "F0PNG00001",
                        "name": "Screenshot from 2026-11-07.png",
                        "mimetype": "image/png",
                        "size": 20,
                        "url_private_download": f"{host}/files/shot.png",
                    },
                    {
                        "id": "F0BIG00001",
                        "name": "big.png",
                        "mimetype": "image/png",
                        "size": 20_000_000,
                        "url_private_download": f"{host}/files/big.png",
                    },
                ],
                "1761234570.000005": [
                    {
                        "id": f"F0PDF0000{i}",
                        "name": name,
                        "mimetype": "application/pdf",
                        "size": len(PDFS[name]),
                        "url_private_download": f"{host}/files/{name}",
                    }
                    for i, name in enumerate(PDFS, 1)
                ]
                + [
                    {
                        "id": "F0PDF00009",
                        "name": "OUO notes.pdf",
                        "mimetype": "application/pdf",
                        "size": 20,
                        "url_private_download": f"{host}/files/report.pdf",
                    },
                    {
                        "id": "F0ZIP00001",
                        "name": "a.zip",
                        "mimetype": "application/zip",
                        "size": 20,
                        "url_private_download": f"{host}/files/a.zip",
                    },
                ],
                "1761234570.000002": [
                    {
                        "id": "F0PNG00002",
                        "name": "x.png",
                        "mimetype": "image/png",
                        "size": 20,
                        "url_private_download": f"{host}/files/page",
                    }
                ],
                "1761234570.000003": [
                    {
                        "id": "F0PNG00003",
                        "name": "x.png",
                        "mimetype": "image/png",
                        "size": 20,
                        "url_private_download": "https://evil.example/files/x.png",
                    }
                ],
                "1761234570.000004": [
                    {
                        "id": "F0PNG00004",
                        "name": "../../etc/x.png",
                        "mimetype": "image/png",
                        "size": 20,
                        "url_private_download": f"{host}/files/shot.png",
                    }
                ],
            }.get(q["oldest"], [])
            return self.reply(
                {
                    "ok": True,
                    "messages": [
                        {
                            "ts": q["oldest"],
                            "user": "U0BBBBBBB",
                            "text": "see attached",
                            "files": files,
                        }
                    ],
                }
            )
        if method == "usergroups.list":
            groups = [
                {
                    "id": "S0GROUP001",
                    "handle": "est-support",
                    "name": "EST support",
                    "description": "ESM",
                    "user_count": 2,
                    "users": ["U0AAAAAAA", "U0BBBBBBB"]
                    if q.get("include_users") == "true"
                    else None,
                }
            ]
            return self.reply({"ok": True, "usergroups": groups})
        if method == "pins.list":
            return self.reply(
                {
                    "ok": True,
                    "items": [
                        {
                            "type": "message",
                            "created": 1761234567,
                            "created_by": "U0AAAAAAA",
                            "message": {
                                "ts": "1761234560.123450",
                                "user": "U0BBBBBBB",
                                "text": "read me first",
                                "files": [{"name": "a.png"}],
                                "permalink": "https://x/p",
                            },
                        }
                    ],
                }
            )
        if method == "bookmarks.list":
            if q.get("channel_id") is None:
                return self.reply({"ok": False, "error": "invalid_arguments"})
            return self.reply(
                {
                    "ok": True,
                    "bookmarks": [
                        {
                            "id": "Bk0001",
                            "title": "Runbook",
                            "link": "https://wiki/x",
                            "type": "link",
                            "emoji": ":book:",
                            "date_created": 1761234567,
                        }
                    ],
                }
            )
        if method == "reactions.get":
            if q.get("full") != "true":
                return self.reply({"ok": False, "error": "invalid_arguments"})
            return self.reply(
                {
                    "ok": True,
                    "type": "message",
                    "message": {
                        "ts": q["timestamp"],
                        "reactions": [
                            {
                                "name": "eyes",
                                "count": 2,
                                "users": ["U0AAAAAAA", "U0BBBBBBB"],
                            },
                            {"name": "+1", "count": 1, "users": ["U0BBBBBBB"]},
                        ],
                    },
                }
            )
        if method in ("conversations.history", "conversations.replies"):
            count = 3 if method == "conversations.history" else 2
            messages = [
                {
                    "ts": f"176123456{i}.123450",
                    "user": "U0BBBBBBB",
                    "text": "x" * 3000 if i == 0 else f"message {i}",
                }
                for i in range(count)
            ]
            return self.reply(
                {
                    "ok": True,
                    "messages": messages,
                    "has_more": False,
                    "response_metadata": {"next_cursor": "dGVhbTpDMDYx="},
                }
            )
        if method == "canvases.getContent":
            if q.get("canvas_id") != "F0CANVAS01":
                return self.reply({"ok": False, "error": "canvas_not_found"})
            return self.reply(
                {"ok": True, "content": "# Plan\n\n- [ ] one\n" + "x" * 7000}
            )
        if method == "slackLists.items.list":
            if q.get("list_id") != "F0LIST0001":
                return self.reply({"ok": False, "error": "list_not_found"})
            item = {
                "id": "Rec0001",
                "list_id": "F0LIST0001",
                "date_created": 1761234567,
                "created_by": "U0AAAAAAA",
                "fields": [
                    {
                        "key": "title",
                        "column_id": "Col0TITLE",
                        "value": "[...]",
                        "text": "Reply to Tim",
                    },
                    {
                        "key": "todo_completed",
                        "column_id": "Col00",
                        "value": False,
                        "checkbox": [False],
                    },
                ],
            }
            return self.reply(
                {
                    "ok": True,
                    "items": [item],
                    "response_metadata": {"next_cursor": ""},
                }
            )
        if method == "users.info":
            user = USERS.get(q.get("user"))
            return self.reply(
                {"ok": True, "user": user}
                if user
                else {"ok": False, "error": "user_not_found"}
            )
        if method == "users.lookupByEmail":
            user = next(
                (
                    u
                    for u in USERS.values()
                    if u["profile"].get("email") == q.get("email")
                ),
                None,
            )
            return self.reply(
                {"ok": True, "user": user}
                if user
                else {"ok": False, "error": "users_not_found"}
            )
        if method == "users.list":
            return self.reply(
                {
                    "ok": True,
                    "members": list(USERS.values()),
                    "response_metadata": {"next_cursor": ""},
                }
            )
        if method == "search.messages":

            def hit(channel: dict, text: str) -> dict:
                return {
                    "channel": channel,
                    "user": "U0BBBBBBB",
                    "username": "alice",
                    "ts": "1761234567.123450",
                    "text": text,
                    "permalink": "https://x",
                }

            matches = [
                hit(
                    {"id": "C0GENERAL1", "name": "general"}, "in general: " + q["query"]
                ),
                hit({"id": "D0DIRECT11", "name": "alice", "is_im": True}, "secret dm"),
                hit(
                    {"id": "C0SECRET11", "name": "hr-private", "is_private": True},
                    "hr",
                ),
            ]
            return self.reply(
                {
                    "ok": True,
                    "messages": {
                        "total": 3,
                        "paging": {"page": 1, "pages": 1},
                        "matches": matches,
                    },
                }
            )
        return self.reply({"ok": False, "error": "unknown_method"})

    do_GET = do_POST = handle_any


def run(argv: list[str], env: dict[str, str], site_file: Path) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = slack_read.main(argv, env, site_file=site_file)
    return code, out.getvalue(), err.getvalue()


class SlackReadTests(unittest.TestCase):
    def setUp(self):
        self.server = FakeSlack()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.tmp = Path(tempfile.mkdtemp(prefix="slackreadtest-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.site_file = self.tmp / "nsls2.env"
        self.site_file.write_text(site_text())
        self.creds = self.tmp / "creds"
        self.token_file = self.creds / "slack" / "token"
        self.token_file.parent.mkdir(parents=True, mode=0o700)
        self.token_file.write_text(TOKEN + "\n")
        self.env = {
            "N2SN_CREDS_DIR": str(self.creds),
            "SLACK_API_BASE": self.server.base,
        }

    def read(self, *argv: str, env: dict | None = None) -> tuple[int, dict | None, str]:
        code, out, err = run(list(argv), env or self.env, self.site_file)
        return code, (json.loads(out) if out.strip() else None), err

    def test_auth_test_makes_one_request(self):
        code, body, _ = self.read("auth-test")
        self.assertEqual((code, body["user"], body["team_id"]), (0, "robin", TEAM))
        self.assertEqual(self.server.seen_requests, ["auth.test"])

    def test_every_command_checks_the_token_first(self):
        self.read("channels")
        self.assertEqual(self.server.seen_requests[0], "auth.test")

    def test_a_workspace_token_and_an_organisation_token_are_both_accepted(self):
        for auth in (
            {"team_id": TEAM},
            {"team_id": TEAM, "enterprise_id": ORG},
            ORG_TOKEN,
        ):
            self.server.auth = auth
            code, body, err = self.read("auth-test")
            self.assertEqual(code, 0, err)
            self.assertEqual(self.read("history", "C0GENERAL1")[0], 0)
        self.assertEqual(
            (body["team_id"], body["enterprise_id"], body["is_enterprise_install"]),
            (None, ORG, True),
        )

    def test_a_token_for_another_organisation_or_workspace_is_refused(self):
        for auth in (
            {"team_id": "T0OTHERTEAM"},
            {"team_id": "T0OTHERTEAM", "enterprise_id": "E0OTHERORG"},
            {
                "team_id": None,
                "enterprise_id": "E0OTHERORG",
                "is_enterprise_install": True,
            },
            {"team_id": None},
        ):
            self.server.auth = auth
            self.server.seen_requests.clear()
            code, out, err = run(["history", "C0GENERAL1"], self.env, self.site_file)
            self.assertEqual((code, out), (1, ""), auth)
            self.assertIn("not the NSLS-II one", err)
            self.assertIn("Connections page", err)
            self.assertEqual(self.server.seen_requests, ["auth.test"], auth)

    def test_without_an_organisation_in_the_site_file_only_the_workspace_counts(self):
        self.site_file.write_text(
            f"SLACK_TEAM_ID={TEAM}\nSLACK_ENTERPRISE_ID=\nSLACK_DENYLIST=\n"
        )
        self.server.auth = ORG_TOKEN
        self.assertEqual(self.read("auth-test")[0], 1)
        self.server.auth = {"team_id": TEAM}
        self.assertEqual(self.read("auth-test")[0], 0)

    def test_team_id_is_sent_to_the_methods_that_need_it_and_can_be_changed(self):
        _, body, _ = self.read("workspaces")
        self.assertEqual(
            [w["id"] for w in body["workspaces"]], ["T0TESTTEAM1", "T0TESTTEAM2"]
        )
        for argv, method in (
            (("channels",), "conversations.list"),
            (("find-channel", "general"), "conversations.list"),
            (("search", "x"), "search.messages"),
            (("users",), "users.list"),
            (("usergroup",), "usergroups.list"),
        ):
            for token in ({"team_id": TEAM}, ORG_TOKEN):
                self.server.auth = token
                self.read(*argv)
                self.read(*argv, "--team", "T0TESTTEAM2")
                sent = [q for m, q in self.server.params if m == method]
                self.assertEqual(sent[-2]["team_id"], TEAM, (argv, token))
                self.assertEqual(sent[-1]["team_id"], "T0TESTTEAM2", (argv, token))
        code, _, err = self.read("channels", "--team", "nsls2")
        self.assertEqual((code, "invalid workspace ID" in err), (1, True))
        self.assertEqual(self.read("history", "C0GENERAL1", "--cursor", "a b")[0], 1)

    def test_a_workspace_the_app_is_not_in_is_explained(self):
        code, _, err = self.read("history", "C0OTHERWS1")
        self.assertEqual(code, 1)
        self.assertIn("team_access_not_granted", err)
        self.assertIn("has not been added", err)

    def test_channels_hide_direct_messages_by_default(self):
        _, body, _ = self.read("channels")
        self.assertNotIn("D0DIRECT11", [c["id"] for c in body["channels"]])
        code, _, err = self.read("channels", "--types", "bogus")
        self.assertIn("invalid type", err)
        code, _, err = self.read("channels", "--types", "im")
        self.assertEqual(code, 1)
        self.assertIn("--allow-dm", err)
        _, body, _ = self.read("channels", "--types", "im", "--allow-dm")
        self.assertEqual(body["channels"][0]["id"], "D0DIRECT11")

    def test_history_truncates_names_and_paginates(self):
        _, body, _ = self.read("history", "C0GENERAL1", "--limit", "3")
        self.assertEqual(len(body["messages"]), 3)
        self.assertLess(len(body["messages"][0]["text"]), 1600)
        self.assertEqual(body["next_cursor"], "dGVhbTpDMDYx=")
        _, body, _ = self.read("history", "C0GENERAL1", "--full")
        self.assertGreater(len(body["messages"][0]["text"]), 2500)
        _, body, _ = self.read("history", "C0GENERAL1", "--names")
        self.assertEqual(body["user_names"], {"U0BBBBBBB": "Alice Example"})

    def test_direct_messages_need_allow_dm(self):
        for channel in ("D0DIRECT11", "G0GROUPDM1"):
            code, _, err = self.read("history", channel)
            self.assertEqual(code, 1, channel)
            self.assertIn("direct message", err)
        code, body, _ = self.read("history", "D0DIRECT11", "--allow-dm")
        self.assertEqual((code, len(body["messages"])), (0, 3))

    def test_search_drops_direct_messages(self):
        _, body, _ = self.read("search", 'a "quoted phrase" & more')
        ids = [m["channel"]["id"] for m in body["matches"]]
        self.assertEqual(ids, ["C0GENERAL1", "C0SECRET11"])
        self.assertIn("quoted phrase", body["matches"][0]["text"])
        _, body, _ = self.read("search", "deploy", "--allow-dm")
        self.assertIn("D0DIRECT11", [m["channel"]["id"] for m in body["matches"]])

    def test_deny_list_from_the_site_file(self):
        self.site_file.write_text(site_text("hr-private,C0GENERAL1"))
        _, body, _ = self.read("channels")
        self.assertEqual([c["id"] for c in body["channels"]], [])
        code, _, err = self.read("history", "C0GENERAL1")
        self.assertEqual(code, 1)
        self.assertIn("deny list", err)
        _, body, _ = self.read("search", "x")
        self.assertEqual(body["matches"], [])
        self.assertEqual(self.read("find-channel", "general")[1]["matches"], [])

    def test_the_site_file_must_have_valid_slack_keys(self):
        ok = f"SLACK_TEAM_ID={TEAM}\nSLACK_ENTERPRISE_ID={ORG}\n"
        for text, missing in (
            (
                f"SLACK_ENTERPRISE_ID={ORG}\nSLACK_DENYLIST=\n",
                "SLACK_TEAM_ID is not set",
            ),
            (
                f"SLACK_TEAM_ID={TEAM}\nSLACK_DENYLIST=\n",
                "SLACK_ENTERPRISE_ID is not set",
            ),
            (ok, "SLACK_DENYLIST is not set"),
            (ok + "SLACK_DENYLIST=a b\n", "unexpected value"),
            (
                f"SLACK_TEAM_ID=nsls2\nSLACK_ENTERPRISE_ID={ORG}\nSLACK_DENYLIST=\n",
                "unexpected value",
            ),
            (
                f"SLACK_TEAM_ID={TEAM}\nSLACK_ENTERPRISE_ID=org\nSLACK_DENYLIST=\n",
                "unexpected value",
            ),
        ):
            self.site_file.write_text(text)
            code, out, err = run(["auth-test"], self.env, self.site_file)
            self.assertEqual((code, out), (1, ""), text)
            self.assertIn(missing, err, text)
        self.assertEqual(
            self.server.seen_requests, [], "nothing is sent without site data"
        )

    def test_a_missing_site_file_stops_the_command(self):
        code, _, err = run(["auth-test"], self.env, self.tmp / "none.env")
        self.assertEqual(code, 1)
        self.assertIn("Site file", err)
        self.assertEqual(self.server.seen_requests, [])

    def test_canvas_is_read_as_markdown_and_cut_unless_full(self):
        code, out, err = self.read("canvas", "F0CANVAS01")
        self.assertEqual(code, 0, err)
        self.assertTrue(out["truncated"])
        self.assertTrue(
            out["markdown"].startswith("# Plan") and out["markdown"].endswith("[...]")
        )
        self.assertFalse(self.read("canvas", "F0CANVAS01", "--full")[1]["truncated"])
        self.assertEqual(self.read("canvas", "F0NOSUCH01")[0], 1)
        self.assertEqual(self.read("canvas", "not-an-id")[0], 1)

    def test_list_items_shows_cells_as_text(self):
        code, out, err = self.read("list-items", "F0LIST0001")
        self.assertEqual(code, 0, err)
        item = out["items"][0]
        self.assertEqual((item["id"], item["created_by"]), ("Rec0001", "U0AAAAAAA"))
        self.assertEqual(item["fields"][0]["text"], "Reply to Tim")
        self.assertEqual(
            self.read("list-items", "C0GENERAL1")[0], 1, "a channel id is not a list id"
        )

    def test_the_reader_never_uses_a_write_method(self):
        self.read("canvas", "F0CANVAS01")
        self.read("list-items", "F0LIST0001")
        self.assertFalse(
            [
                m
                for m in self.server.seen_requests
                if m.startswith(
                    (
                        "chat.",
                        "slackLists.create",
                        "slackLists.access",
                        "canvases.edit",
                        "canvases.create",
                        "canvases.delete",
                        "canvases.access",
                    )
                )
            ]
        )
        source = _SCRIPT.read_text().split('"""', 2)[2]
        self.assertNotRegex(
            source,
            r'slack\.call\("(chat|slackLists\.(create|items\.(create|update|delete))|canvases\.(create|edit|delete|access))',
        )

    def attach(self, *argv: str) -> tuple[int, dict | None, str]:
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        with mock.patch.dict(
            os.environ, {"SLACK_READ_FILES_DIR": directory + "/files"}
        ):
            result = self.read("attachment", *argv)
        self.files_dir = Path(directory) / "files"
        return result

    def test_attachment_saves_images_and_skips_other_files(self):
        code, body, err = self.attach("C0GENERAL1", "1761234570.000001")
        self.assertEqual(code, 0, err)
        self.assertEqual(
            [f["name"] for f in body["saved"]], ["Screenshot from 2026-11-07.png"]
        )
        path = Path(body["saved"][0]["path"])
        self.assertEqual(path.parent, self.files_dir)
        self.assertEqual(path.name, "F0PNG00001-Screenshot_from_2026-11-07.png")
        self.assertTrue(path.read_bytes().startswith(b"\x89PNG"))
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.files_dir.stat().st_mode), 0o700)
        reasons = {f["name"]: f["reason"] for f in body["skipped"]}
        self.assertIn("larger than", reasons["big.png"])
        self.assertEqual(
            [m for m in self.server.seen_requests if m.startswith("download:")],
            ["download:/files/shot.png"],
        )

    @unittest.skipUnless(importlib.util.find_spec("pypdf"), "needs pypdf")
    def test_attachment_saves_pdfs_without_restricted_markings(self):
        code, body, err = self.attach("C0GENERAL1", "1761234570.000005")
        self.assertEqual(code, 0, err)
        saved = {f["name"]: f for f in body["saved"]}
        self.assertEqual(sorted(saved), ["report.pdf", "scan.pdf"])
        self.assertEqual(
            Path(saved["report.pdf"]["path"]).read_bytes(), PDFS["report.pdf"]
        )
        self.assertNotIn("note", saved["report.pdf"])
        self.assertIn("no text layer", saved["scan.pdf"]["note"])
        reasons = {f["name"]: f["reason"] for f in body["skipped"]}
        self.assertIn("looks restricted", reasons["marked.pdf"])
        self.assertIn("could not be read", reasons["broken.pdf"])
        self.assertIn(
            "file name carries a restricted marking", reasons["OUO notes.pdf"]
        )
        self.assertIn("not an image, plain text or PDF", reasons["a.zip"])
        self.assertEqual(
            sorted(p.name for p in self.files_dir.iterdir()),
            ["F0PDF00001-report.pdf", "F0PDF00003-scan.pdf"],
        )
        self.assertNotIn("download:/files/a.zip", self.server.seen_requests)

    def test_a_marking_in_a_file_name_with_other_separators_is_found(self):
        for name in (
            "OUO_notes.pdf",
            "report_CUI.pdf",
            "OFFICIAL_USE_ONLY.pdf",
            "export-controlled.pdf",
            "plan.fouo.pdf",
        ):
            refused, _ = slack_read.check_pdf(name, b"")
            self.assertIn("file name carries a restricted marking", refused, name)

    def test_attachments_go_only_into_a_private_directory_of_yours(self):
        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, directory, True)
        (directory / "real").mkdir(mode=0o700)
        (directory / "link").symlink_to(directory / "real")
        (directory / "open").mkdir(mode=0o755)
        os.chmod(directory / "open", 0o755)
        for name, message in (
            ("link", "is a link"),
            ("open", "not a private directory of yours"),
        ):
            with mock.patch.dict(
                os.environ, {"SLACK_READ_FILES_DIR": str(directory / name)}
            ):
                code, _, err = self.read(
                    "attachment", "C0GENERAL1", "1761234570.000001"
                )
            self.assertEqual(code, 1, name)
            self.assertIn(message, err)
        self.assertEqual(list((directory / "real").iterdir()), [])

    def test_attachments_are_not_saved_under_a_parent_others_can_change(self):
        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, directory, True)
        shared = directory / "shared"
        shared.mkdir()
        os.chmod(shared, 0o777)
        with mock.patch.dict(
            os.environ, {"SLACK_READ_FILES_DIR": str(shared / "files")}
        ):
            code, _, err = self.read("attachment", "C0GENERAL1", "1761234570.000001")
        self.assertEqual(code, 1)
        self.assertIn("can be changed by another user", err)
        self.assertFalse(
            (shared / "files").exists() and any((shared / "files").iterdir())
        )
        os.chmod(
            shared, 0o1777
        )  # sticky, like /tmp: others cannot rename what is in it
        with mock.patch.dict(
            os.environ, {"SLACK_READ_FILES_DIR": str(shared / "files")}
        ):
            code, body, err = self.read("attachment", "C0GENERAL1", "1761234570.000001")
        self.assertEqual(code, 0, err)
        self.assertEqual(
            Path(body["saved"][0]["path"]).parent,
            Path(os.path.realpath(shared)) / "files",
        )

    def test_an_existing_file_is_replaced_by_a_new_private_one(self):
        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, directory, True)
        files = directory / "files"
        files.mkdir(mode=0o700)
        stale = files / "F0PNG00001-Screenshot_from_2026-11-07.png"
        stale.write_bytes(b"old")
        os.chmod(stale, 0o666)
        with mock.patch.dict(os.environ, {"SLACK_READ_FILES_DIR": str(files)}):
            code, _body, err = self.read(
                "attachment", "C0GENERAL1", "1761234570.000001"
            )
        self.assertEqual(code, 0, err)
        self.assertTrue(stale.read_bytes().startswith(b"\x89PNG"))
        self.assertEqual(stat.S_IMODE(stale.stat().st_mode), 0o600)

    def test_a_write_method_is_refused_before_any_request(self):
        client = slack_read.Slack(TOKEN, self.server.base)
        for method in ("chat.postMessage", "conversations.join", "canvases.edit"):
            with self.assertRaises(slack_read.Fail):
                client.call(method, channel="C0GENERAL1")
        self.assertEqual(self.server.seen_requests, [])

    def test_retry_after_is_honoured_or_ends_the_command(self):
        self.assertEqual(slack_read.retry_after("5", 3), 5)
        self.assertEqual(slack_read.retry_after(None, 3), 3)
        for header in ("180", "Wed, 09 Dec 2026 07:00:00 GMT"):
            with self.assertRaises(slack_read.Fail):
                slack_read.retry_after(header, 3)

    def test_an_id_must_match_in_full(self):
        for value in ("T0TESTTEAM1junk", "T0TESTTEAM1\n", "T" + "A" * 30):
            with self.assertRaises(slack_read.Fail):
                slack_read.valid(value, slack_read.TEAM_RE, "workspace ID")
        self.assertEqual(
            slack_read.valid("T0TESTTEAM1", slack_read.TEAM_RE, "workspace ID"),
            "T0TESTTEAM1",
        )

    def test_attachment_names_cannot_leave_the_directory(self):
        _, body, _ = self.attach("C0GENERAL1", "1761234570.000004")
        self.assertEqual(Path(body["saved"][0]["path"]).parent, self.files_dir)
        self.assertEqual(
            Path(body["saved"][0]["path"]).name, "F0PNG00004-.._.._etc_x.png"
        )

    def test_attachment_without_the_files_scope_is_explained(self):
        code, _, err = self.attach("C0GENERAL1", "1761234570.000002")
        self.assertEqual(code, 1)
        self.assertIn("files:read", err)
        self.assertIn("Connections page", err)
        self.assertEqual(list(self.files_dir.iterdir()), [])

    def test_attachment_only_from_slack_file_hosts(self):
        code, _, err = self.attach("C0GENERAL1", "1761234570.000003")
        self.assertEqual(code, 1)
        self.assertIn("unexpected host", err)

    def test_attachment_respects_direct_messages_and_the_deny_list(self):
        code, _, err = self.attach("D0DIRECT11", "1761234570.000001")
        self.assertEqual((code, "direct message" in err), (1, True))
        self.assertEqual(
            self.attach("D0DIRECT11", "1761234570.000001", "--allow-dm")[0], 0
        )
        self.site_file.write_text(site_text("C0GENERAL1"))
        code, _, err = self.attach("C0GENERAL1", "1761234570.000001")
        self.assertEqual((code, "deny list" in err), (1, True))

    def test_attachment_of_a_message_without_files_and_bad_arguments(self):
        code, body, _ = self.attach("C0GENERAL1", "1761234999.000001")
        self.assertEqual((code, body), (0, {"saved": [], "skipped": []}))
        self.assertEqual(self.attach("C0GENERAL1", "notatimestamp")[0], 1)
        self.assertEqual(
            self.attach("C0GENERAL1", "1761234570.000001", "--thread-ts", "bad")[0], 1
        )

    def test_usergroup_pins_bookmarks_and_reactions(self):
        _, body, _ = self.read("usergroup", "S0GROUP001")
        self.assertEqual(
            (body["usergroups"][0]["handle"], "users" in body["usergroups"][0]),
            ("est-support", False),
        )
        self.assertEqual(
            self.read("usergroup", "S0GROUP001", "--members")[1]["usergroups"][0][
                "users"
            ],
            ["U0AAAAAAA", "U0BBBBBBB"],
        )
        self.assertEqual(self.read("usergroup", "S0NOSUCH01")[0], 1)
        self.assertEqual(self.read("usergroup", "est-support")[0], 1)
        _, body, _ = self.read("pins", "C0GENERAL1")
        self.assertEqual(
            (
                body["items"][0]["text"],
                body["items"][0]["files"],
                body["items"][0]["pinned_by"],
            ),
            ("read me first", ["a.png"], "U0AAAAAAA"),
        )
        _, body, _ = self.read("bookmarks", "C0GENERAL1")
        self.assertEqual(
            (body["bookmarks"][0]["title"], body["bookmarks"][0]["link"]),
            ("Runbook", "https://wiki/x"),
        )
        _, body, _ = self.read(
            "reactions", "C0GENERAL1", "1761234560.123450", "--names"
        )
        self.assertEqual(
            [(r["name"], r["count"]) for r in body["reactions"]],
            [("eyes", 2), ("+1", 1)],
        )
        self.assertEqual(
            body["user_names"],
            {"U0AAAAAAA": "Robin Example", "U0BBBBBBB": "Alice Example"},
        )
        for command in ("pins", "bookmarks"):
            code, _, err = self.read(command, "D0DIRECT11")
            self.assertEqual((code, "direct message" in err), (1, True), command)
        self.assertEqual(
            self.read("reactions", "G0GROUPDM1", "1761234560.123450")[0], 1
        )

    def test_people(self):
        self.assertEqual(
            self.read("user", "U0AAAAAAA")[1]["user"]["real_name"], "Robin Example"
        )
        self.assertEqual(
            self.read("user-by-email", "alice@bnl.gov")[1]["user"]["id"], "U0BBBBBBB"
        )
        self.assertNotIn("botty", [u["name"] for u in self.read("users")[1]["users"]])

    def test_find_channel_and_replies(self):
        self.assertEqual(
            self.read("find-channel", "general")[1]["matches"][0]["id"], "C0GENERAL1"
        )
        self.assertEqual(
            self.read("find-channel", "gener", "--contains")[1]["matches"][0]["id"],
            "C0GENERAL1",
        )
        self.assertEqual(
            len(self.read("replies", "C0GENERAL1", "1761234568.123451")[1]["messages"]),
            2,
        )

    def test_bad_arguments_are_rejected_before_any_request(self):
        for argv in (
            ("history", "C0GENERAL1;rm"),
            ("replies", "C0GENERAL1", "notatimestamp"),
            ("user", "alice"),
            ("history", "C0GENERAL1", "--oldest", "yesterday"),
            ("user-by-email", "not an email"),
        ):
            self.assertEqual(self.read(*argv)[0], 1, argv)
        self.assertEqual(set(self.server.seen_requests), {"auth.test"})

    def test_a_refused_token_says_to_connect_slack_and_never_shows_the_token(self):
        self.token_file.write_text(EXPIRED_TOKEN + "\n")
        code, _, err = self.read("auth-test")
        self.assertEqual(code, 1)
        self.assertIn("Connections page", err)
        self.assertIn("token_expired", err)
        self.assertNotIn("EXPIREDTOKEN", err)
        self.assertIn("Renew now", err)
        self.assertNotIn("slack-token", err)

    def test_a_missing_empty_or_bad_token_file(self):
        self.token_file.unlink()
        code, _, err = self.read("auth-test")
        self.assertEqual(code, 1)
        self.assertIn("Connections page", err)
        self.token_file.write_text("")
        self.assertIn("Connections page", self.read("auth-test")[2])
        self.token_file.write_text("not-a-token")
        self.assertIn("valid user token", self.read("auth-test")[2])
        self.assertEqual(self.server.seen_requests, [])

    def test_a_symlinked_token_file_is_refused(self):
        real = self.tmp / "real-token"
        real.write_text(TOKEN)
        self.token_file.unlink()
        self.token_file.symlink_to(real)
        self.assertEqual(self.read("auth-test")[0], 1)
        self.assertEqual(self.server.seen_requests, [])

    def test_the_token_is_sent_in_a_header_only(self):
        seen = []
        real = slack_read.urllib.request.Request

        def spy(url, *args, **kwargs):
            seen.append(url)
            return real(url, *args, **kwargs)

        with mock.patch.object(slack_read.urllib.request, "Request", spy):
            self.read("history", "C0GENERAL1")
        self.assertTrue(seen)
        self.assertFalse([u for u in seen if "xox" in u])

    def test_api_base_is_restricted(self):
        code, _, err = self.read(
            "auth-test", env={**self.env, "SLACK_API_BASE": "https://evil.example/api"}
        )
        self.assertEqual(code, 1)
        self.assertIn("SLACK_API_BASE", err)


if __name__ == "__main__":
    unittest.main()
