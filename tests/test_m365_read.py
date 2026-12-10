"""Unit tests for skills/m365-read/scripts/m365_read.py, against a fake Microsoft Graph on 127.0.0.1.

No network and no real credentials; standard library only, so pre-commit runs them with:

    python3 -m unittest discover -s tests

m365_read.py needs Python 3.11 or newer; with an older python3 these tests are skipped, and run with:

    uv run --python 3.12 python -m unittest tests.test_m365_read
"""

from __future__ import annotations

import base64
import contextlib
import datetime
import importlib.util
import io
import json
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

if not hasattr(datetime, "UTC"):  # added in Python 3.11
    raise unittest.SkipTest(
        "m365_read.py needs Python 3.11 or newer; "
        "run: uv run --python 3.12 python -m unittest discover -s tests"
    )

_SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "skills"
    / "m365-read"
    / "scripts"
    / "m365_read.py"
)
_spec = importlib.util.spec_from_file_location("m365_read", _SCRIPT)
m365_read = importlib.util.module_from_spec(_spec)
sys.modules["m365_read"] = m365_read
_spec.loader.exec_module(m365_read)

INBOX, HR = "AAMkADInbox0000000000000000", "AAMkADHRfolder00000000000000"
MSG = [f"AAMkADmessage{n:016d}" for n in range(1, 6)]
FOLDERS = {
    INBOX: {
        "id": INBOX,
        "displayName": "Inbox",
        "totalItemCount": 40,
        "unreadItemCount": 3,
        "childFolderCount": 0,
    },
    HR: {
        "id": HR,
        "displayName": "HR",
        "totalItemCount": 5,
        "unreadItemCount": 0,
        "childFolderCount": 0,
    },
}
WELL_KNOWN = {"inbox": INBOX}


def dt_parse(value: str) -> datetime.datetime:
    return datetime.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")


def b64(value: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()


def jwt(**claims) -> str:
    return f"{b64({'alg': 'none'})}.{b64(claims)}.c2lnbmF0dXJl"


FLAGS = {
    0: {
        "flagStatus": "flagged",
        "dueDateTime": {"dateTime": "2026-01-01T05:00:00.0000000", "timeZone": "UTC"},
    },
    1: {"flagStatus": "complete"},
    3: {"flagStatus": "flagged"},
    4: {"flagStatus": "flagged"},
}


def web_link(n: int) -> str:
    return f"https://outlook.office365.com/owa/?ItemID={MSG[n]}%3D&exvsurl=1&viewmodel=ReadMessageItem"


def message(n: int, sender: str, folder: str = INBOX, unread: bool = False) -> dict:
    return {
        "flag": FLAGS.get(n, {"flagStatus": "notFlagged"}),
        "id": MSG[n],
        "subject": f"Subject {n}",
        "from": {"emailAddress": {"name": sender.split("@")[0], "address": sender}},
        "receivedDateTime": f"2026-11-0{n + 1}T10:00:00Z",
        "isRead": not unread,
        "hasAttachments": n == 0,
        "importance": "normal",
        "parentFolderId": folder,
        "bodyPreview": f"preview {n}",
        "conversationId": "CONV1",
        "webLink": web_link(n),
        "toRecipients": [{"emailAddress": {"name": "Me", "address": "me@bnl.gov"}}],
        "ccRecipients": [],
        "sentDateTime": f"2026-11-0{n + 1}T09:59:00Z",
        "body": {
            "contentType": "text",
            "content": f"Body of message {n}. " + "x" * 8000,
        },
    }


CAL, CAL_HIDDEN = "AAMkADcalDefault0000000000", "AAMkADcalPrivate0000000000"
CALENDARS = {
    CAL: {"id": CAL, "name": "Calendar", "isDefaultCalendar": True, "canEdit": True},
    CAL_HIDDEN: {
        "id": CAL_HIDDEN,
        "name": "Personal",
        "isDefaultCalendar": False,
        "canEdit": True,
    },
}
EVT = [f"AAMkADevent{n:016d}" for n in range(1, 12)]


def event(
    n: int,
    subject: str,
    start: str,
    end: str,
    calendar: str = CAL,
    organizer: str = "alice@bnl.gov",
    **extra,
) -> dict:
    return {
        "id": EVT[n],
        "subject": subject,
        "start": {"dateTime": start + ".0000000", "timeZone": "UTC"},
        "end": {"dateTime": end + ".0000000", "timeZone": "UTC"},
        "isAllDay": False,
        "isCancelled": False,
        "showAs": "busy",
        "sensitivity": "normal",
        "type": "singleInstance",
        "isOnlineMeeting": False,
        "responseStatus": {"response": "accepted"},
        "location": {"displayName": "Bldg 741"},
        "organizer": {
            "emailAddress": {"name": organizer.split("@")[0], "address": organizer}
        },
        "bodyPreview": f"agenda {n}",
        "calendarId": calendar,
        "seriesMasterId": None,
        "recurrence": None,
        "attendees": [
            {
                "emailAddress": {"name": "Me", "address": "me@bnl.gov"},
                "type": "required",
                "status": {"response": "accepted"},
            }
        ],
        "body": {"contentType": "text", "content": f"Agenda {n}. " + "y" * 8000},
        **extra,
    }


EVENTS = [
    event(0, "Interlock review", "2026-11-05T15:00:00", "2026-11-05T16:00:00"),
    event(
        1, "Lab holiday", "2026-11-11T00:00:00", "2026-11-12T00:00:00", isAllDay=True
    ),
    event(
        2,
        "Private appointment",
        "2026-11-06T18:00:00",
        "2026-11-06T19:00:00",
        sensitivity="private",
    ),
    event(
        3,
        "Legal call",
        "2026-11-07T14:00:00",
        "2026-11-07T15:00:00",
        organizer="dave@lawfirm.example",
    ),
    event(4, "Far away", "2026-12-30T14:00:00", "2026-12-30T15:00:00"),
    event(
        5,
        "Family dinner",
        "2026-11-08T22:00:00",
        "2026-11-08T23:00:00",
        calendar=CAL_HIDDEN,
    ),
    event(6, "Late night", "2026-11-06T03:30:00", "2026-11-06T04:30:00"),
    event(
        7,
        "Zoom sync https://example.org/s?token=SUBJECTSECRET",
        "2026-11-20T15:00:00",
        "2026-11-20T16:00:00",
        location={
            "displayName": "Room 1; Https://bnl.zoomgov.com/j/1600000000?pwd=LOCSECRET"
        },
        bodyPreview="Join at bnl.zoomgov.com/j/1?pwd=PREVIEWSECRET now",
        body={
            "contentType": "text",
            "content": "Agenda. "
            + "y" * 5985
            + " https://bnl.zoomgov.com/j/9?pwd=CUTSECRET and teams.microsoft.com/l/meetup-join/19%3aTEAMSSECRET",
        },
    ),
    event(
        8,
        "Canceled: old sync",
        "2026-11-20T17:00:00",
        "2026-11-20T18:00:00",
        isCancelled=True,
    ),
    event(
        9,
        "Declined: optional talk",
        "2026-11-20T18:00:00",
        "2026-11-20T19:00:00",
        responseStatus={"response": "declined"},
    ),
]

SENT = "AAMkADSentItems00000000000"
ME = "someone@bnl.gov"


def turn(
    conversation: str,
    sender: str,
    sent: str,
    folder: str = INBOX,
    draft: bool = False,
    n: int = 0,
) -> dict:
    """One message of a conversation, for the `thread` tests (kept apart from MESSAGES so the other tests do not see it)."""
    return {
        "id": f"AAMkADthread{conversation[-3:]}{n:04d}000000000",
        "conversationId": conversation,
        "from": {"emailAddress": {"name": sender.split("@")[0], "address": sender}},
        "sentDateTime": sent,
        "receivedDateTime": sent,
        "lastModifiedDateTime": sent,
        "isDraft": draft,
        "parentFolderId": folder,
        "webLink": f"https://outlook.office365.com/owa/?ItemID=AAMkADthread{conversation[-3:]}{n:04d}000000000&exvsurl=1&viewmodel=ReadMessageItem",
    }


C1, C2, C3, C4, C5 = (f"AAQkADconversation{n:010d}" for n in range(1, 6))
THREADS = [
    turn(C1, "alice@bnl.gov", "2026-11-03T10:00:00Z", n=1),
    turn(C1, ME, "2026-11-04T10:00:00Z", SENT, n=2),
    turn(
        C1, "alice@bnl.gov", "2026-11-06T10:00:00Z", n=3
    ),  # replied once, then asked again
    turn(C2, "alice@bnl.gov", "2026-11-03T10:00:00Z", n=1),
    turn(C2, ME, "2026-11-04T10:00:00Z", SENT, n=2),
    turn(C3, "alice@bnl.gov", "2026-11-03T10:00:00Z", n=1),
    turn(C3, ME, "2026-11-08T10:00:00Z", SENT, draft=True, n=2),  # a draft, not sent
    turn(C4, ME, "2026-11-02T10:00:00Z", SENT, n=1),  # I started it
    turn(C5, "dave@lawfirm.example", "2026-11-05T10:00:00Z", n=1),
    turn(C5, ME, "2026-11-04T10:00:00Z", SENT, n=2),
]
MESSAGES = [
    message(0, "alice@bnl.gov", unread=True),
    message(1, "payroll@bnl.gov"),
    message(2, "bob@bnl.gov", folder=HR),
    message(3, "carol@bnl.gov"),
    message(4, "dave@lawfirm.example"),
]


class FakeGraph(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.tokens: set[str] = set()
        self.requests: list[
            tuple[str, str, dict, dict]
        ] = []  # method, path, query, headers
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}/v1.0"


class _Handler(BaseHTTPRequestHandler):
    server: FakeGraph

    def log_message(self, *args):
        pass

    def _send(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        path = urllib.parse.unquote(parsed.path)
        self.server.requests.append(("GET", path, query, dict(self.headers)))
        if self.headers.get("Authorization", "")[7:] not in self.server.tokens:
            return self._send(
                401,
                {
                    "error": {
                        "code": "InvalidAuthenticationToken",
                        "message": "Lifetime validation failed",
                    }
                },
            )
        route = path[len("/v1.0") :]
        if route == "/me":
            return self._send(
                200,
                {
                    "displayName": "Some One",
                    "mail": "someone@bnl.gov",
                    "userPrincipalName": "someone@bnl.gov",
                },
            )
        if route == "/me/mailFolders":
            return self._send(200, {"value": list(FOLDERS.values())})
        if route == "/me/calendar":
            return self._send(200, CALENDARS[CAL])
        if route == "/me/calendars":
            top = int(query.get("$top", 10))
            body = {"value": list(CALENDARS.values())[:top]}
            if top < len(CALENDARS):
                body["@odata.nextLink"] = (
                    f"{self.server.base}/me/calendars?%24skip={top}"
                )
            return self._send(200, body)
        parts = route.strip("/").split("/")
        if parts[:2] == ["me", "calendars"] and len(parts) == 3:
            found = CALENDARS.get(parts[2])
            return (
                self._send(200, found)
                if found
                else self._send(
                    404, {"error": {"code": "ErrorItemNotFound", "message": "no"}}
                )
            )
        if parts == ["me", "calendar", "calendarView"]:
            return self._calendar_view(CAL, query)
        if (
            parts[:2] == ["me", "calendars"]
            and len(parts) == 4
            and parts[3] == "calendarView"
        ):
            return self._calendar_view(parts[2], query)
        if parts[:2] == ["me", "events"] and len(parts) == 3:
            found = next((e for e in EVENTS if e["id"] == parts[2]), None)
            if not found:
                return self._send(
                    404, {"error": {"code": "ErrorItemNotFound", "message": "gone"}}
                )
            wanted = query.get("$select", "").split(",")
            shaped = {k: v for k, v in found.items() if k in wanted}
            return self._send(200, shaped)
        if parts == ["me", "mailFolders", "sentitems"]:
            return self._send(200, {"id": SENT})
        if parts[:2] == ["me", "mailFolders"] and len(parts) == 3:
            folder = FOLDERS.get(WELL_KNOWN.get(parts[2], parts[2]))
            return (
                self._send(200, folder)
                if folder
                else self._send(
                    404, {"error": {"code": "ErrorInvalidIdMalformed", "message": "no"}}
                )
            )
        if (
            parts[:2] == ["me", "mailFolders"]
            and len(parts) == 4
            and parts[3] == "messages"
        ):
            folder = WELL_KNOWN.get(parts[2], parts[2])
            return self._messages(
                [m for m in MESSAGES if m["parentFolderId"] == folder], query
            )
        if parts == ["me", "messages"] and "conversationId eq" in query.get(
            "$filter", ""
        ):
            wanted_id = query["$filter"].split("'")[1]
            return self._messages(
                [m for m in THREADS + MESSAGES if m.get("conversationId") == wanted_id],
                query,
            )
        if parts == ["me", "messages"]:
            return self._messages(MESSAGES, query)
        if parts[:2] == ["me", "messages"] and len(parts) == 3:
            found = next((m for m in MESSAGES if m["id"] == parts[2]), None)
            if not found:
                return self._send(
                    404, {"error": {"code": "ErrorItemNotFound", "message": "gone"}}
                )
            wanted = query.get("$select", "").split(",")
            if "$expand" in query:
                wanted.append("singleValueExtendedProperties")
            return self._send(200, {k: v for k, v in found.items() if k in wanted})
        if (
            parts[:2] == ["me", "messages"]
            and len(parts) == 4
            and parts[3] == "attachments"
        ):
            return self._send(
                200,
                {
                    "value": [
                        {
                            "id": "ATT1",
                            "name": "report.pdf",
                            "contentType": "application/pdf",
                            "size": 1234,
                            "isInline": False,
                            "contentBytes": "SECRET",
                        }
                    ]
                },
            )
        return self._send(404, {"error": {"code": "NotFound", "message": route}})

    def _calendar_view(self, calendar: str, query: dict) -> None:
        first, last = query["startDateTime"][:19], query["endDateTime"][:19]
        items = sorted(
            (
                e
                for e in EVENTS
                if e["calendarId"] == calendar
                and e["start"]["dateTime"][:19] < last
                and e["end"]["dateTime"][:19] > first
            ),
            key=lambda e: e["start"]["dateTime"],
        )
        wanted = query.get("$select", "").split(",") if query.get("$select") else None
        top, start = int(query.get("$top", 10)), int(query.get("$skip", "0"))
        body: dict = {
            "value": [
                {k: v for k, v in e.items() if wanted is None or k in wanted}
                for e in items[start : start + top]
            ]
        }
        if start + top < len(items):
            body["@odata.nextLink"] = (
                f"{self.server.base}{urllib.parse.urlparse(self.path).path}?%24top={top}&%24skip={start + top}"
            )
        self._send(200, body)

    def _messages(self, items: list[dict], query: dict) -> None:
        filt = query.get("$filter", "")
        if "isRead eq false" in filt:
            items = [m for m in items if not m["isRead"]]
        if "flag/flagStatus eq 'flagged'" in filt:
            items = [m for m in items if m["flag"]["flagStatus"] == "flagged"]
        if "from/emailAddress/address eq '" in filt:
            address = filt.split("from/emailAddress/address eq '")[1].split("'")[0]
            items = [
                m for m in items if m["from"]["emailAddress"]["address"] == address
            ]
        wanted = query.get("$select", "").split(",") if query.get("$select") else None
        if wanted and "$expand" in query:
            wanted.append("singleValueExtendedProperties")
        top, start = int(query.get("$top", 10)), int(query.get("$skiptoken", "0"))
        page = items[start : start + top]
        body: dict = {
            "value": [
                {k: v for k, v in m.items() if wanted is None or k in wanted}
                for m in page
            ]
        }
        if start + top < len(items):
            body["@odata.nextLink"] = (
                f"{self.server.base}{urllib.parse.urlparse(self.path).path}?%24top={top}&%24skiptoken={start + top}"
            )
        self._send(200, body)


TOKEN = jwt(scp="Mail.Read Calendars.Read Calendars.Read.Shared User.Read")


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.graph = FakeGraph()

    @classmethod
    def tearDownClass(cls):
        cls.graph.shutdown()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        creds = Path(self.tmp.name) / "creds"
        self.token_file = creds / "m365" / "token"
        self.token_file.parent.mkdir(parents=True)
        self.token_file.write_text(TOKEN + "\n")
        self.env = {"N2SN_CREDS_DIR": str(creds), "M365_GRAPH_BASE": self.graph.base}
        self.graph.tokens = {TOKEN}
        self.graph.requests = []
        patch = mock.patch("time.sleep", lambda seconds: None)
        patch.start()
        self.addCleanup(patch.stop)

    def read(self, *argv: str, env: dict | None = None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = m365_read.main(list(argv), env or self.env, sleep=lambda s: None)
        return code, out.getvalue(), err.getvalue()


class MailReadTests(Base):
    def json(self, *argv: str, **kwargs) -> dict:
        code, out, err = self.read(*argv, **kwargs)
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def test_folders(self):
        names = [f["name"] for f in self.json("folders")["folders"]]
        self.assertEqual(names, ["Inbox", "HR"])

    def test_folders_and_calendars_say_when_there_is_more(self):
        self.assertNotIn("incomplete", self.json("folders"))
        result = self.json("calendars", "--limit", "1")
        self.assertTrue(result["incomplete"])
        self.assertEqual(len(result["calendars"]), 1)

    def test_calendars(self):
        self.assertEqual(
            [c["name"] for c in self.json("calendars")["calendars"]],
            ["Calendar", "Personal"],
        )

    def test_whoami(self):
        self.assertEqual(self.json("whoami")["userPrincipalName"], "someone@bnl.gov")

    def test_only_get_requests_under_me_are_ever_made(self):
        self.json("whoami")
        self.json("folders")
        self.json("list", "inbox")
        self.json("search", "interlock")
        self.json("flagged")
        self.json("show", MSG[0])
        self.json("attachments", MSG[0])
        self.json("calendars")
        self.json("events")
        self.json("events", "--calendar", CAL)
        self.json("event", EVT[0])
        for method, path, _, _ in self.graph.requests:
            self.assertEqual(method, "GET")
            self.assertTrue(path.startswith("/v1.0/me"), path)

    def test_the_client_refuses_a_path_outside_me(self):
        graph = m365_read.Graph(TOKEN, self.graph.base)
        for path in (
            "/users/someone@bnl.gov/messages",
            "/me/../users",
            "/sites",
            "/mex",
            "me/messages",
        ):
            with self.assertRaises(m365_read.Fail):
                graph.get(path)

    def test_list_returns_headers_only_by_default(self):
        result = self.json("list", "inbox", "--since", "2026-10-01")
        self.assertEqual(result["folder"], "inbox")
        subjects = {m["subject"] for m in result["messages"]}
        self.assertEqual(subjects, {"Subject 0", "Subject 1", "Subject 3", "Subject 4"})
        for shaped in result["messages"]:
            self.assertNotIn("preview", shaped)
            self.assertNotIn("body", shaped)
        select = next(
            q["$select"]
            for m, p, q, _ in self.graph.requests
            if p.endswith("/messages")
        )
        self.assertNotIn("body", select)
        self.assertIn("receivedDateTime", select)

    def test_list_filter_puts_the_sort_property_first_and_applies_options(self):
        self.json(
            "list",
            "inbox",
            "--since",
            "7d",
            "--unread",
            "--from",
            "alice@bnl.gov",
            "--until",
            "2026-11-04",
        )
        query = next(q for m, p, q, _ in self.graph.requests if p.endswith("/messages"))
        self.assertTrue(query["$filter"].startswith("receivedDateTime ge "))
        self.assertIn("isRead eq false", query["$filter"])
        self.assertIn("from/emailAddress/address eq 'alice@bnl.gov'", query["$filter"])
        self.assertIn("receivedDateTime lt 2026-11-05T00:00:00Z", query["$filter"])
        self.assertEqual(query["$orderby"], "receivedDateTime desc")

    def test_list_search_flagged_and_show_return_the_outlook_web_link(self):
        listed = self.json("list", "inbox", "--since", "2026-10-01")["messages"]
        self.assertTrue(
            all(m["web_link"] == web_link(int(m["subject"][-1])) for m in listed)
        )
        self.assertIn("web_link", self.json("flagged")["messages"][0])
        self.assertIn("web_link", self.json("search", "subject:Subject")["messages"][0])
        shown = self.json("show", MSG[3])
        self.assertEqual(shown["web_link"], web_link(3))
        self.assertEqual(
            shown["links_hidden"], 0
        )  # the web link is not counted as a hidden link
        selects = [
            q["$select"]
            for m, p, q, _ in self.graph.requests
            if "$select" in q and "/messages" in p
        ]
        self.assertTrue(
            all("webLink" in s.split(",") for s in selects if "subject" in s)
        )

    def test_a_web_link_of_another_host_or_shape_is_not_returned(self):
        good = web_link(0)
        bad = [
            "https://evil.example/owa/?ItemID=AAMkADmsg0000000000000000&exvsurl=1&viewmodel=ReadMessageItem",
            "https://outlook.office365.com.evil.example/owa/?ItemID=AAMkADmsg0000000000000000&exvsurl=1&viewmodel=ReadMessageItem",
            "http://outlook.office365.com/owa/?ItemID=AAMkADmsg0000000000000000&exvsurl=1&viewmodel=ReadMessageItem",
            good + "&pwd=1",
            good.replace("&exvsurl=1", ""),
            "https://outlook.office365.com/owa/?ItemID=short&exvsurl=1&viewmodel=ReadMessageItem",
            "https://outlook.office365.com/owa/?ItemID=AAMkADmsg0000000000000000\n&exvsurl=1&viewmodel=ReadMessageItem",
            good + "\n",
            None,
            5,
        ]
        self.assertEqual(
            m365_read.shape_message({**message(0, "alice@bnl.gov"), "webLink": good})[
                "web_link"
            ],
            good,
        )
        for value in bad:
            self.assertNotIn(
                "web_link",
                m365_read.shape_message(
                    {**message(0, "alice@bnl.gov"), "webLink": value}
                ),
                value,
            )
        other_host = "https://outlook.office.com/owa/?ItemID=AAMkADmsg0000000000000000&exvsurl=1&viewmodel=ReadMessageItem"
        self.assertEqual(
            m365_read.shape_message(
                {**message(0, "alice@bnl.gov"), "webLink": other_host}
            )["web_link"],
            other_host,
        )

    def test_list_search_and_flagged_give_the_conversation_id(self):
        for result in (
            self.json("list", "inbox", "--since", "2026-10-01"),
            self.json("flagged"),
            self.json("search", "subject:Subject"),
        ):
            self.assertTrue(
                all(m["conversation_id"] == "CONV1" for m in result["messages"])
            )
        select = next(
            q["$select"]
            for m, p, q, _ in self.graph.requests
            if p.endswith("/messages") and "$select" in q
        )
        self.assertIn("conversationId", select.split(","))

    def thread(self, *ids: str) -> dict:
        patcher = mock.patch.object(
            m365_read,
            "now_utc",
            lambda: datetime.datetime(2026, 11, 9, 10, 0, tzinfo=datetime.UTC),
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        return {t["conversation_id"]: t for t in self.json("thread", *ids)["threads"]}

    def test_thread_says_reply_pending_when_someone_wrote_after_my_reply(self):
        t = self.thread(C1)[C1]
        self.assertEqual(
            (t["state"], t["messages"], t["days_since_last"]), ("reply_pending", 3, 3)
        )
        self.assertEqual(
            (t["my_last_reply"], t["their_last"]),
            ("2026-11-04T10:00:00Z", "2026-11-06T10:00:00Z"),
        )
        self.assertEqual(
            (t["last"]["from"]["address"], t["last"]["from_me"]),
            ("alice@bnl.gov", False),
        )
        self.assertRegex(
            t["last"]["web_link"], r"^https://outlook\.office365\.com/owa/\?ItemID="
        )

    def test_thread_says_replied_when_my_message_is_the_newest(self):
        results = self.thread(C2, C4)
        self.assertEqual(
            (
                results[C2]["state"],
                results[C2]["days_since_last"],
                results[C2]["draft_saved"],
            ),
            ("replied", 5, False),
        )
        self.assertEqual(
            (results[C4]["state"], results[C4]["their_last"]),
            ("replied", None),
            "a thread I started, nobody answered yet",
        )

    def test_a_saved_draft_is_not_a_reply(self):
        t = self.thread(C3)[C3]
        self.assertEqual(
            (t["state"], t["messages"], t["draft_saved"]), ("reply_pending", 1, True)
        )
        self.assertIsNone(t["my_last_reply"])

    def test_the_newest_message_decides_not_the_order_they_arrive(self):
        t = self.thread(
            C5
        )[
            C5
        ]  # Graph does not sort: the later message from me was listed last, but dave's is newest
        self.assertEqual(
            (t["state"], t["last"]["from"]["address"]),
            ("reply_pending", "dave@lawfirm.example"),
        )

    def test_thread_returns_headers_only_and_makes_few_requests(self):
        result = self.json("thread", C1, C2, C3)
        self.assertNotIn("subject", json.dumps(result))
        self.assertNotIn("body", json.dumps(result))
        paths = [p for m, p, q, _ in self.graph.requests]
        self.assertEqual(
            paths.count("/v1.0/me"),
            1,
            "who you are is asked once for all conversations",
        )
        self.assertEqual(paths.count("/v1.0/me/messages"), 3)
        selects = [
            q["$select"]
            for m, p, q, _ in self.graph.requests
            if p == "/v1.0/me/messages"
        ]
        self.assertTrue(
            all(
                "body" not in s.split(",") and "subject" not in s.split(",")
                for s in selects
            )
        )

    def test_thread_counts_only_the_mailbox_addresses_as_mine(self):
        self.json("thread", C1)
        me = [q for m, p, q, _ in self.graph.requests if p == "/v1.0/me"]
        self.assertEqual(me[0]["$select"], "mail,userPrincipalName")
        shaped = m365_read.shape_thread(
            "conv",
            [
                {
                    "sentDateTime": "2026-11-06T10:00:00Z",
                    "from": {
                        "emailAddress": {
                            "name": "Me, at home",
                            "address": "me@home.example",
                        }
                    },
                }
            ],
            {"someone@bnl.gov"},
            None,
        )
        self.assertEqual(shaped["state"], "reply_pending")

    def test_links_in_display_names_are_hidden_and_counted(self):
        links = m365_read.Links()
        entry = {
            "emailAddress": {
                "name": "Join https://example.org/j?pwd=NAMESECRET",
                "address": "a@example.org",
            }
        }
        self.assertEqual(
            m365_read.person(entry, links),
            {"name": "Join <link>", "address": "a@example.org"},
        )
        self.assertEqual(links.count, 1)
        self.assertNotIn("NAMESECRET", json.dumps(m365_read.person(entry)))

    def test_thread_checks_its_arguments(self):
        for bad in ("short", "AAQk'; DROP", "x" * 700):
            code, _, err = self.read("thread", bad)
            self.assertEqual(code, 1, bad)
            self.assertIn("invalid conversation id", err)
        code, _, err = self.read(
            "thread", *[f"AAQkADconversation{n:010d}" for n in range(16)]
        )
        self.assertEqual(code, 1)
        self.assertIn("at most 15", err)
        self.assertEqual(
            [
                p
                for m, p, q, _ in self.graph.requests
                if "messages" in p and "conversationId" in q.get("$filter", "")
            ],
            [],
        )

    def test_list_shows_the_flag_status_and_due_date(self):
        by_subject = {
            m["subject"]: m
            for m in self.json("list", "inbox", "--since", "2026-10-01")["messages"]
        }
        self.assertEqual(
            (
                by_subject["Subject 0"]["flag_status"],
                by_subject["Subject 0"]["flag_due"],
            ),
            ("flagged", "2026-01-01"),
        )
        self.assertEqual(
            (
                by_subject["Subject 1"]["flag_status"],
                by_subject["Subject 1"]["flag_due"],
            ),
            ("complete", None),
        )

    def test_flagged_lists_only_flagged_mail_in_any_folder_without_bodies(self):
        result = self.json("flagged")
        self.assertEqual(
            [m["subject"] for m in result["messages"]],
            ["Subject 0", "Subject 3", "Subject 4"],
        )
        self.assertEqual(
            [m["overdue"] for m in result["messages"]], [True, False, False]
        )
        self.assertNotIn("body", json.dumps(result))
        queries = [
            (p, q) for m, p, q, _ in self.graph.requests if p.endswith("/messages")
        ]
        self.assertEqual(queries[0][0], "/v1.0/me/messages")  # all folders, not one
        self.assertTrue(queries[0][1]["$filter"].startswith("receivedDateTime ge "))
        self.assertIn("flag/flagStatus eq 'flagged'", queries[0][1]["$filter"])
        self.assertEqual(queries[0][1]["$orderby"], "receivedDateTime desc")
        self.assertNotIn("body", queries[0][1]["$select"].split(","))

    def test_flagged_since_all_overdue_and_paging(self):
        self.json("flagged", "--since", "2026-10-01")
        self.json("flagged", "--all")
        filters = [
            q["$filter"]
            for m, p, q, _ in self.graph.requests
            if p == "/v1.0/me/messages"
        ]
        self.assertIn("receivedDateTime ge 2026-10-01T00:00:00Z", filters[0])
        self.assertIn(
            "receivedDateTime ge 2000-01-01T00:00:00Z", filters[1]
        )  # $orderby needs a date clause even for "all"
        self.assertEqual(
            [m["subject"] for m in self.json("flagged", "--overdue")["messages"]],
            ["Subject 0"],
        )
        first = self.json("flagged", "--limit", "1")
        self.assertRegex(first["next_cursor"], r"^skiptoken:[0-9]+$")
        second = self.json("flagged", "--limit", "1", "--cursor", first["next_cursor"])
        self.assertNotEqual(first["messages"][0]["id"], second["messages"][0]["id"])

    def test_flagged_refuses_a_bad_date_and_a_bad_cursor(self):
        for argv in (
            ("flagged", "--since", "last week"),
            ("flagged", "--cursor", "http://evil"),
        ):
            code, _, _err = self.read(*argv)
            self.assertEqual(code, 1, argv)

    def test_list_preview_is_opt_in_and_short(self):
        result = self.json("list", "inbox", "--preview")
        self.assertEqual(result["messages"][0]["preview"][:8], "preview ")

    def test_list_pages_with_a_cursor(self):
        first = self.json("list", "inbox", "--limit", "2")
        self.assertEqual(len(first["messages"]), 2)
        self.assertRegex(first["next_cursor"], r"^skiptoken:[0-9]+$")
        second = self.json(
            "list", "inbox", "--limit", "2", "--cursor", first["next_cursor"]
        )
        self.assertNotEqual(
            [m["id"] for m in first["messages"]], [m["id"] for m in second["messages"]]
        )
        self.assertNotIn(
            "127.0.0.1", json.dumps(first)
        )  # the nextLink itself is not shown (only the Outlook web_link is)

    def test_show_returns_a_plain_text_body_clipped_and_asks_for_text(self):
        result = self.json("show", MSG[0])
        self.assertEqual(result["body_type"], "text")
        self.assertTrue(result["body"].endswith("[...]"))
        self.assertEqual(len(result["body"]), m365_read.BODY_LIMIT + len(" [...]"))
        self.assertEqual(result["to"][0]["address"], "me@bnl.gov")
        prefer = [
            h.get("Prefer")
            for m, p, q, h in self.graph.requests
            if "body" in q.get("$select", "")
        ]
        self.assertEqual(prefer, ['outlook.body-content-type="text"'])
        self.assertGreater(
            len(self.json("show", MSG[0], "--full")["body"]), m365_read.BODY_LIMIT + 100
        )

    def test_more_than_50_attachments_are_flagged(self):
        page = {"value": [], "@odata.nextLink": "https://graph.microsoft.com/next"}
        graph = mock.Mock()
        graph.get.side_effect = [{"id": MSG[0]}, page]
        result = m365_read.cmd_attachments(graph, mock.Mock(id=MSG[0]))
        self.assertTrue(result["incomplete"])

    def test_attachments_are_names_and_sizes_only(self):
        result = self.json("attachments", MSG[0])
        self.assertEqual(
            result["attachments"],
            [
                {
                    "id": "ATT1",
                    "name": "report.pdf",
                    "contentType": "application/pdf",
                    "size": 1234,
                    "isInline": False,
                }
            ],
        )
        self.assertNotIn("SECRET", json.dumps(result))
        self.assertFalse([r for r in self.graph.requests if "$value" in r[1]])
        self.assertNotIn("incomplete", result)

    def test_search_wraps_the_text_in_quotes_and_rejects_quotes_and_backslashes(self):
        self.json("search", "from:alice subject:interlock")
        query = next(
            q for m, p, q, _ in self.graph.requests if p == "/v1.0/me/messages"
        )
        self.assertEqual(query["$search"], '"from:alice subject:interlock"')
        for bad in ('say "hi"', "back\\slash", "x" * 301, "line\nbreak"):
            self.graph.requests.clear()
            self.assertEqual(self.read("search", bad)[0], 1, bad)
            self.assertEqual(self.graph.requests, [])

    def test_bad_arguments_are_rejected_before_any_request(self):
        for argv in (
            ("list", "../../users"),
            ("list", "inbox", "--since", "yesterday"),
            ("list", "inbox", "--from", "a b"),
            ("list", "inbox", "--cursor", "bad cursor"),
            ("show", "short"),
            ("attachments", "x/../y"),
            ("list", "inbox", "--limit", "0"),
            ("list", "inbox", "--until", "2026-13-45"),
        ):
            self.graph.requests.clear()
            self.assertEqual(self.read(*argv)[0], 1, argv)
            self.assertEqual(self.graph.requests, [], argv)

    def test_limits_are_capped(self):
        self.json("list", "inbox", "--limit", "5000")
        query = next(q for m, p, q, _ in self.graph.requests if p.endswith("/messages"))
        self.assertEqual(query["$top"], "50")

    def test_a_refused_token_says_to_renew_on_the_connections_page(self):
        self.graph.tokens.clear()
        code, _, err = self.read("whoami")
        self.assertEqual(code, 1)
        self.assertIn("Connections page", err)
        self.assertIn("Renew now", err)
        self.assertNotIn("m365-token", err)
        self.assertNotIn(TOKEN, err)

    def test_a_missing_or_bad_token_file(self):
        self.token_file.write_text("not-a-jwt")
        code, _, err = self.read("whoami")
        self.assertEqual(code, 1)
        self.assertIn("valid access token", err)
        self.assertIn("Connections page", err)
        self.token_file.unlink()
        code, _, err = self.read("whoami")
        self.assertEqual(code, 1)
        self.assertIn("No Microsoft 365 token", err)
        self.assertIn("press Connect", err)
        self.assertEqual(self.graph.requests, [])

    def test_the_graph_base_is_restricted(self):
        code, _, err = self.read(
            "whoami", env={**self.env, "M365_GRAPH_BASE": "https://evil.example/v1.0"}
        )
        self.assertEqual(code, 1)
        self.assertIn("M365_GRAPH_BASE", err)

    def test_not_found_is_explained(self):
        code, _, err = self.read("show", "AAMkADdoesnotexist0000000000")
        self.assertEqual(code, 1)
        self.assertIn("Not found", err)

    def test_the_token_is_never_printed(self):
        token = TOKEN
        for argv in (
            ("whoami",),
            ("folders",),
            ("list", "inbox"),
            ("show", MSG[0]),
            ("search", "x"),
        ):
            _code, out, err = self.read(*argv)
            self.assertNotIn(token, out + err)

    # --- calendar --------------------------------------------------------------------------------
    def events(self, *argv: str, **kwargs) -> dict:
        return self.json(
            "events", "--start", "2026-11-05", "--end", "2026-11-12", *argv, **kwargs
        )

    def test_events_are_in_time_order_in_the_chosen_zone_with_no_bodies(self):
        result = self.events()
        self.assertEqual(
            [e["subject"] for e in result["events"]],
            [
                "Interlock review",
                "Late night",
                "(hidden: marked private)",
                "Legal call",
                "Lab holiday",
            ],
        )
        by_subject = {e["subject"]: e for e in result["events"]}
        self.assertEqual(
            by_subject["Interlock review"]["start"], "2026-11-05T10:00-05:00"
        )  # 15:00Z in New York after DST ends
        self.assertEqual(
            by_subject["Late night"]["start"], "2026-11-05T22:30-05:00"
        )  # the previous evening, local time
        self.assertEqual(result["time_zone"], "America/New_York")
        self.assertEqual(by_subject["Interlock review"]["location"], "Bldg 741")
        self.assertEqual(
            by_subject["Interlock review"]["organizer"],
            {"name": "alice", "address": "alice@bnl.gov"},
        )
        for shaped in result["events"]:
            self.assertNotIn("body", shaped)
            self.assertNotIn("preview", shaped)
        select = next(
            q["$select"]
            for m, p, q, _ in self.graph.requests
            if p.endswith("/calendarView")
        )
        for word in ("body", "attendees", "onlineMeeting"):
            self.assertNotIn(word, select)

    def test_a_zone_changes_the_day_boundaries_and_the_times(self):
        in_utc = self.events("--tz", "UTC")
        self.assertEqual(in_utc["time_zone"], "UTC")
        starts = {e["subject"]: e["start"] for e in in_utc["events"]}
        self.assertEqual(starts["Interlock review"], "2026-11-05T15:00+00:00")
        query = [
            q for m, p, q, _ in self.graph.requests if p.endswith("/calendarView")
        ][-1]
        self.assertEqual(
            (query["startDateTime"], query["endDateTime"]),
            ("2026-11-05T00:00:00Z", "2026-11-13T00:00:00Z"),
        )
        self.graph.requests.clear()
        self.events()
        query = next(
            q for m, p, q, _ in self.graph.requests if p.endswith("/calendarView")
        )
        self.assertEqual(
            (query["startDateTime"], query["endDateTime"]),
            ("2026-11-05T05:00:00Z", "2026-11-13T05:00:00Z"),
        )

    def test_an_all_day_event_only_touching_the_days_asked_for_is_left_out(self):
        holiday = next(
            e for e in EVENTS if e["isAllDay"]
        )  # 2026-11-11, ends 2026-11-12
        graph = mock.Mock()
        graph.get.return_value = {"value": [holiday]}
        for start, kept in (("2026-11-10", 0), ("2026-11-11", 1), ("2026-11-12", 0)):
            args = m365_read.build_parser().parse_args(
                ["events", "--start", start, "--days", "1"]
            )
            result = m365_read.cmd_events(graph, args)
            self.assertEqual(len(result["events"]), kept, start)

    def test_an_occurrence_of_a_repeating_meeting_is_recurring(self):
        for kind, expected in (
            ("occurrence", True),
            ("exception", True),
            ("seriesMaster", True),
            ("singleInstance", False),
        ):
            with mock.patch.dict(EVENTS[0], {"type": kind, "recurrence": None}):
                self.assertEqual(
                    self.json("event", EVT[0])["recurring"], expected, kind
                )

    def test_an_all_day_event_stays_a_date(self):
        holiday = next(
            e for e in self.events()["events"] if e["subject"] == "Lab holiday"
        )
        self.assertEqual(
            (holiday["all_day"], holiday["start"], holiday["end"]),
            (True, "2026-11-11", "2026-11-12"),
        )

    def test_the_default_range_is_a_week_from_today_and_days_can_replace_end(self):
        self.json("events")
        query = next(
            q for m, p, q, _ in self.graph.requests if p.endswith("/calendarView")
        )
        new_york = ZoneInfo("America/New_York")
        first, end = (
            dt_parse(query[k]).replace(tzinfo=datetime.UTC).astimezone(new_york)
            for k in ("startDateTime", "endDateTime")
        )
        # days, not hours: a week across a change of clocks is 7 days +/- 1 hour
        self.assertEqual((end.date() - first.date()).days, 7)
        self.assertEqual((first.hour, first.minute, end.hour, end.minute), (0, 0, 0, 0))
        self.graph.requests.clear()
        self.json("events", "--start", "2026-11-05", "--days", "3")
        query = next(
            q for m, p, q, _ in self.graph.requests if p.endswith("/calendarView")
        )
        self.assertEqual(query["endDateTime"], "2026-11-08T05:00:00Z")

    def test_events_ask_graph_for_utc_and_sort_by_start(self):
        self.events()
        _method, path, query, headers = next(
            r for r in self.graph.requests if r[1].endswith("/calendarView")
        )
        self.assertEqual(path, "/v1.0/me/calendar/calendarView")
        self.assertEqual(headers["Prefer"], 'outlook.timezone="UTC"')
        self.assertEqual(query["$orderby"], "start/dateTime")

    def test_a_private_event_shows_only_its_time_and_busy_status(self):
        hidden = next(
            e for e in self.events()["events"] if e["sensitivity"] == "private"
        )
        self.assertEqual(
            (hidden["subject"], hidden["location"], hidden["organizer"]),
            ("(hidden: marked private)", None, None),
        )
        self.assertEqual(
            (hidden["show_as"], hidden["start"]), ("busy", "2026-11-06T13:00-05:00")
        )
        self.assertNotIn("Private appointment", json.dumps(self.events("--preview")))
        self.graph.requests.clear()
        code, _, err = self.read("event", EVT[2])
        self.assertEqual(code, 1)
        self.assertIn("marked private", err)
        self.assertNotIn("Agenda 2", err)

    def test_a_marked_message_shows_only_its_sender_and_date(self):
        marked = {
            "singleValueExtendedProperties": [
                {
                    "id": "String {00020386-0000-0000-C000-000000000046} Name x",
                    "value": "0",
                },
                {"id": "Integer 0x36", "value": "3"},
            ],
            "subject": "Salary review",
            "bodyPreview": "PRIVATEPREVIEW",
        }
        with mock.patch.dict(MESSAGES[0], marked):
            for result in (
                self.json("list", "inbox", "--since", "2026-10-01", "--preview"),
                self.json("search", "x", "--preview"),
                self.json("flagged"),
            ):
                hidden = next(m for m in result["messages"] if m["id"] == MSG[0])
                hidden.pop("overdue", None)  # flagged adds it
                self.assertEqual(
                    hidden,
                    {
                        "id": MSG[0],
                        "subject": "(hidden: marked confidential)",
                        "from": {"name": "alice", "address": "alice@bnl.gov"},
                        "received": "2026-11-01T10:00:00Z",
                        "sensitivity": "confidential",
                    },
                )
                self.assertNotIn("Salary", json.dumps(result))
                self.assertNotIn("PRIVATEPREVIEW", json.dumps(result))
            for command in ("show", "attachments"):
                code, out, err = self.read(command, MSG[0])
                self.assertEqual(code, 1, command)
                self.assertIn("marked confidential", err)
                self.assertNotIn("Body of message", out + err)
        expands = [
            q.get("$expand")
            for _, p, q, _ in self.graph.requests
            if p.startswith("/v1.0/me/m")
            and "$select" in q
            and "subject" in q["$select"]
        ]
        self.assertTrue(expands)
        self.assertTrue(all(e == m365_read.SENSITIVITY_EXPAND for e in expands))

    def test_a_message_with_an_unknown_sensitivity_counts_as_marked(self):
        self.assertEqual(
            m365_read.message_sensitivity(
                {
                    "singleValueExtendedProperties": [
                        {"id": "Integer 0x0036", "value": "9"}
                    ]
                }
            ),
            "restricted",
        )
        self.assertEqual(m365_read.message_sensitivity({}), "normal")

    def test_a_thread_longer_than_one_page_is_incomplete(self):
        long = [
            turn(C4, "alice@bnl.gov", f"2026-11-0{1 + n % 8}T10:00:00Z", n=n)
            for n in range(60)
        ]
        with mock.patch.object(sys.modules[__name__], "THREADS", long):
            t = self.thread(C4)[C4]
        self.assertEqual((t["state"], t["incomplete"]), ("unknown", True))

    def test_retry_after_is_honoured_or_ends_the_command(self):
        self.assertEqual(m365_read.retry_after("5", 3), 5)
        self.assertEqual(m365_read.retry_after(None, 3), 3)
        for header in ("180", "Wed, 09 Dec 2026 07:00:00 GMT"):
            with self.assertRaises(m365_read.Fail):
                m365_read.retry_after(header, 3)

    def test_an_id_must_match_in_full(self):
        code, _, err = self.read("show", MSG[0] + "\n")
        self.assertEqual(code, 1)
        self.assertIn("invalid message id", err)

    def test_events_page_with_a_cursor(self):
        first = self.events("--limit", "2")
        self.assertEqual(len(first["events"]), 2)
        self.assertRegex(first["next_cursor"], r"^skip:[0-9]+$")
        second = self.events("--limit", "2", "--cursor", first["next_cursor"])
        self.assertNotEqual(
            [e["id"] for e in first["events"]], [e["id"] for e in second["events"]]
        )
        self.assertNotIn("http", json.dumps(first))

    def day(self, *argv: str, **kwargs) -> dict:
        return self.json(
            "events",
            "--start",
            "2026-11-20",
            "--days",
            "1",
            "--tz",
            "UTC",
            *argv,
            **kwargs,
        )

    def test_cancelled_events_are_left_out_unless_asked_for(self):
        result = self.day()
        subjects = [e["subject"] for e in result["events"]]
        self.assertNotIn("Canceled: old sync", subjects)
        self.assertEqual(result["cancelled_hidden"], 1)
        self.assertIn(
            "Declined: optional talk",
            subjects,
            "declined events stay, marked by my_response",
        )
        self.assertEqual(
            next(e for e in result["events"] if e["subject"].startswith("Declined"))[
                "my_response"
            ],
            "declined",
        )
        everything = self.day("--include-cancelled")
        self.assertIn(
            "Canceled: old sync", [e["subject"] for e in everything["events"]]
        )
        self.assertEqual(everything["cancelled_hidden"], 0)
        self.assertEqual(self.events()["cancelled_hidden"], 0)

    def test_links_are_hidden_in_events_with_a_count(self):
        result = self.day("--preview")
        text = json.dumps(result)
        for secret in (
            "SUBJECTSECRET",
            "LOCSECRET",
            "PREVIEWSECRET",
            "pwd=",
            "zoomgov.com",
        ):
            self.assertNotIn(secret, text)
        zoom = next(e for e in result["events"] if e["subject"].startswith("Zoom sync"))
        self.assertEqual(zoom["subject"], "Zoom sync <link>")
        self.assertEqual(zoom["location"], "Room 1; <link>")
        self.assertEqual(zoom["preview"], "Join at <link> now")
        self.assertEqual(
            result["links_hidden"], 3
        )  # subject, location and preview; the list has no body
        self.assertEqual(self.events()["links_hidden"], 0)

    def test_links_are_hidden_in_an_event_body_before_it_is_cut(self):
        for argv in ((), ("--full",)):
            result = self.json("event", EVT[7], *argv)
            text = json.dumps(result)
            for secret in (
                "CUTSECRET",
                "TEAMSSECRET",
                "SUBJECTSECRET",
                "LOCSECRET",
                "pwd=",
                "meetup-join",
                "zoomgov.com",
            ):
                self.assertNotIn(secret, text, argv)
            self.assertIn("<link>", result["body"])
            self.assertEqual(result["links_hidden"], 4)
        clipped = self.json("event", EVT[7])["body"]
        self.assertTrue(clipped.endswith("[...]") or "<link>" in clipped)

    def test_link_patterns_hide_links_in_any_case_and_leave_ordinary_text(self):
        links = m365_read.Links()
        for link in (
            "https://a.example/x?pwd=1",
            "Https://bnl.zoomgov.com/j/1?pwd=S",
            "HTTP://X.EXAMPLE/Y",
            "bnl.zoomgov.com/j/1600000000?pwd=ABC",
            "us02web.zoom.us/j/123?pwd=abc",
            "zoom.us/j/55",
            "teams.microsoft.com/l/meetup-join/19%3aabc%40thread/0",
        ):
            self.assertEqual(
                links.hide(f"Join: {link} later"), "Join: <link> later", link
            )
        self.assertEqual(links.count, 7)
        for plain in (
            "Bldg. 741 Rm 177",
            "Conference Room A - Bldg 725 | ZOOM for Remote Staff",
            "Microsoft Teams Meeting",
            "Zoom",
            "5L180",
            "someone@bnl.gov",
            "see zoom.us today",
            "Front office; B745 Rm 129",
            "",
        ):
            self.assertEqual(links.hide(plain), plain)
        self.assertEqual(links.count, 7, "ordinary text is never counted")
        self.assertIsNone(links.hide(None))

    def test_a_link_with_brackets_or_quotes_is_hidden_in_full(self):
        links = m365_read.Links()
        for text in (
            "see https://example.org/a(b)?token=SECRET1 now",
            "host https://[2001:db8::1]:8080/x?token=SECRET2 now",
            "it's https://example.org/o'brien?token=SECRET3 now",
            "(see https://example.org/x?token=SECRET4) now",
        ):
            hidden = links.hide(text)
            self.assertNotIn("SECRET", hidden, text)
            self.assertTrue(hidden.endswith(" now"), hidden)

    def test_links_are_hidden_in_mail_previews_and_bodies(self):
        secret = {
            "subject": "See https://example.org/a?token=MAILSUBJECT",
            "bodyPreview": "Join zoomgov.com/j/7?pwd=MAILPREVIEW",
            "body": {
                "contentType": "text",
                "content": "Hi. "
                + "x" * 5995
                + " https://bnl.zoomgov.com/j/9?pwd=MAILBODY",
            },
        }
        with mock.patch.dict(MESSAGES[0], secret):
            listed = self.json("list", "inbox", "--since", "2026-10-01", "--preview")
            shown = self.json("show", MSG[0])
            searched = self.json("search", "x", "--preview")
        for result in (listed, shown, searched):
            text = json.dumps(result)
            for hidden in (
                "MAILSUBJECT",
                "MAILPREVIEW",
                "MAILBODY",
                "pwd=",
                "zoomgov.com",
            ):
                self.assertNotIn(hidden, text)
            self.assertGreaterEqual(result["links_hidden"], 1)

    def test_events_preview_is_opt_in(self):
        shown = next(
            e
            for e in self.events("--preview")["events"]
            if e["subject"] == "Interlock review"
        )
        self.assertEqual(shown["preview"], "agenda 0")

    def test_event_returns_a_clipped_plain_text_body_and_attendees_and_no_join_link(
        self,
    ):
        result = self.json("event", EVT[0])
        self.assertEqual(result["body_type"], "text")
        self.assertEqual(len(result["body"]), m365_read.BODY_LIMIT + len(" [...]"))
        self.assertEqual(result["attendees"][0]["address"], "me@bnl.gov")
        self.assertEqual(result["start"], "2026-11-05T10:00-05:00")
        for key in ("joinUrl", "onlineMeeting", "webLink"):
            self.assertNotIn(key, json.dumps(result))
        prefer = [
            h.get("Prefer")
            for m, p, q, h in self.graph.requests
            if "body" in q.get("$select", "")
        ]
        self.assertEqual(
            prefer, ['outlook.timezone="UTC", outlook.body-content-type="text"']
        )
        self.assertGreater(
            len(self.json("event", EVT[0], "--full")["body"]),
            m365_read.BODY_LIMIT + 100,
        )

    def test_bad_calendar_arguments_are_rejected_before_any_request(self):
        for argv in (
            ("events", "--start", "tomorrow"),
            ("events", "--start", "2026-13-45"),
            ("events", "--tz", "Not/AZone"),
            ("events", "--tz", "../../etc/passwd"),
            ("events", "--calendar", "../users"),
            ("events", "--end", "2026-11-01", "--start", "2026-11-05"),
            ("events", "--start", "2026-01-01", "--end", "2026-12-31"),
            ("events", "--days", "0"),
            ("events", "--end", "2026-11-09", "--days", "3"),
            ("events", "--cursor", "bad cursor"),
            ("event", "short"),
            ("event", "x/../y"),
            ("event", EVT[0], "--tz", "nowhere"),
        ):
            self.graph.requests.clear()
            self.assertEqual(self.read(*argv)[0], 1, argv)
            self.assertEqual(self.graph.requests, [], argv)

    def test_event_limits_are_capped(self):
        self.json("events", "--start", "2026-11-05", "--limit", "5000")
        query = next(
            q for m, p, q, _ in self.graph.requests if p.endswith("/calendarView")
        )
        self.assertEqual(query["$top"], "100")

    def test_the_token_is_never_printed_by_calendar_commands(self):
        token = TOKEN
        for argv in (("calendars",), ("events",), ("event", EVT[0])):
            _code, out, err = self.read(*argv)
            self.assertNotIn(token, out + err)


if __name__ == "__main__":
    unittest.main()
