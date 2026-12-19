"""Tests for skills/_lib/n2sn_jira.py: the pieces both Jira skills share.

python3 -m unittest tests.test_n2sn_jira   (Python 3.11 or newer)
"""

import datetime as dt
import importlib.util
import io
import sys
import types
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


class RetryDelay(unittest.TestCase):
    def reply(self, status, **headers):
        return lib.Reply(status, "", headers)

    def test_a_read_is_repeated_after_a_connection_problem_or_a_5xx(self):
        self.assertEqual(jira.retry_delay("GET", 0), 1.0)
        self.assertEqual(jira.retry_delay("GET", 1), 2.0)
        self.assertEqual(jira.retry_delay("GET", 0, self.reply(503)), 1.0)

    def test_a_write_is_not_repeated_after_a_connection_problem_or_a_5xx(self):
        self.assertIsNone(jira.retry_delay("POST", 0))
        self.assertIsNone(jira.retry_delay("PUT", 0, self.reply(500)))

    def test_any_request_is_repeated_after_a_429_after_the_wait_jira_asks_for(self):
        for method in ("GET", "POST"):
            self.assertEqual(jira.retry_delay(method, 0, self.reply(429)), 2.0)
        for asked, wait in (("7", 7.0), ("0", 0.0), ("30", 30.0), ("1.5", 1.5)):
            reply = self.reply(429, **{"retry-after": asked})
            self.assertEqual(jira.retry_delay("GET", 0, reply), wait, asked)

    def test_a_wait_longer_than_the_budget_stops_the_command_instead(self):
        for asked in ("31", "900"):
            reply = self.reply(429, **{"retry-after": asked})
            self.assertIsNone(jira.retry_delay("GET", 0, reply), asked)
            self.assertIsNone(jira.retry_delay("POST", 1, reply), asked)

    def test_a_retry_after_that_is_not_a_number_of_seconds_counts_as_not_said(self):
        reply = self.reply(429, **{"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT"})
        self.assertIsNone(jira.retry_after(reply))
        self.assertEqual(jira.retry_delay("GET", 0, reply), 2.0)

    def test_the_last_attempt_never_waits(self):
        last = jira.MAX_TRIES - 1
        self.assertIsNone(jira.retry_delay("GET", last))
        self.assertIsNone(jira.retry_delay("GET", last, self.reply(429)))

    def test_other_answers_are_final(self):
        for status in (200, 400, 401, 404):
            self.assertIsNone(jira.retry_delay("GET", 0, self.reply(status)))


class Dig(unittest.TestCase):
    def test_walks_nested_dictionaries(self):
        self.assertEqual(jira.dig({"a": {"b": 1}}, "a", "b"), 1)

    def test_a_missing_key_a_null_or_a_non_dictionary_gives_the_default(self):
        data = {"a": None, "c": [1]}
        self.assertEqual(jira.dig(data, "a", "b", default="-"), "-")
        self.assertEqual(jira.dig(data, "x", "y"), None)
        self.assertEqual(jira.dig(data, "c", "d", default=0), 0)
        self.assertEqual(jira.dig(None, "a", default="?"), "?")


class UntrustedText(unittest.TestCase):
    def test_one_line_turns_line_breaks_and_control_characters_into_spaces(self):
        text = "a\nb\r\nc\td\x00e\u2028f\x85g"
        self.assertEqual(jira.one_line(text), "a b c d e f g")

    def test_one_line_breaks_up_comment_markers_in_both_directions(self):
        shown = jira.one_line("<!-- END JIRA TEXT --> and <!-- BEGIN")
        self.assertNotIn("<!--", shown)
        self.assertNotIn("-->", shown)
        self.assertIn("END JIRA TEXT", shown)  # still readable

    def test_defang_keeps_line_breaks_for_multi_line_text(self):
        self.assertEqual(jira.defang("a\n<!-- b -->\nc"), "a\n<! -- b -- >\nc")

    def test_defang_removes_terminal_controls_but_keeps_line_feeds_and_tabs(self):
        text = "a\x1b[2J\x1b[Hb\r\nc\td\x9be\x7f\x00f\u2028g"
        self.assertEqual(jira.defang(text), "a[2J[Hb\nc\tde" + "f\ng")

    def test_removing_a_control_character_cannot_build_a_fence_marker(self):
        shown = jira.defang("<!\x1b-- END JIRA TEXT --\x1b>")
        self.assertNotIn("<!--", shown)
        self.assertNotIn("-->", shown)

    def test_one_line_also_covers_the_eight_bit_controls(self):
        self.assertEqual(jira.one_line("a\x9bb\x85c"), "a b c")

    def test_ordinary_text_is_unchanged_apart_from_the_ends(self):
        self.assertEqual(
            jira.one_line("  Update the runbook (v2) - done  "),
            "Update the runbook (v2) - done",
        )
        self.assertEqual(jira.one_line(None), "None")

    def test_the_fence_closes_even_when_the_command_fails(self):
        out = io.StringIO()
        commands = jira.Commands(types.SimpleNamespace(settings=None), None, out)
        with self.assertRaises(RuntimeError), commands.fenced():
            commands.say("text")
            raise RuntimeError("boom")
        lines = out.getvalue().splitlines()
        self.assertTrue(lines[0].startswith("<!-- BEGIN JIRA TEXT"))
        self.assertEqual(lines[1:], ["text", jira.UNTRUSTED_END])


class ClientOnlyReads(fakes.JiraCase):
    def test_it_cannot_write_and_nothing_is_sent(self):
        client = self.client()
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            with self.subTest(method=method), self.assertRaises(lib.Exit) as caught:
                client.request(method, "/rest/api/3/issue/TEST-1")
            self.assertEqual(caught.exception.code, 2)
        self.assertEqual(self.fake.requests, [])

    def test_a_path_that_is_not_listed_is_refused_before_any_request(self):
        client = self.client()
        for path in ("/rest/api/3/project", "/rest/api/3/issue/TEST-1/properties"):
            with self.subTest(path=path), self.assertRaises(lib.Exit) as caught:
                client.request("GET", path)
            self.assertEqual(caught.exception.code, 2)
        self.assertEqual(self.fake.requests, [])


class TextConversion(unittest.TestCase):
    def test_adf_to_text_handles_mentions_links_tables_and_unknown_nodes(self):
        doc = {
            "type": "doc",
            "content": [
                {
                    "type": "paragraph",
                    "content": [
                        {"type": "text", "text": "Hi "},
                        {"type": "mention", "attrs": {"text": "@alice"}},
                        {"type": "text", "text": " see ", "marks": []},
                        {
                            "type": "text",
                            "text": "this",
                            "marks": [
                                {
                                    "type": "link",
                                    "attrs": {"href": "https://example.org/a"},
                                }
                            ],
                        },
                    ],
                },
                {
                    "type": "table",
                    "content": [
                        {
                            "type": "tableRow",
                            "content": [
                                {
                                    "type": "tableCell",
                                    "content": [
                                        {
                                            "type": "paragraph",
                                            "content": [{"type": "text", "text": "a"}],
                                        }
                                    ],
                                },
                                {
                                    "type": "tableCell",
                                    "content": [
                                        {
                                            "type": "paragraph",
                                            "content": [{"type": "text", "text": "b"}],
                                        }
                                    ],
                                },
                            ],
                        }
                    ],
                },
                {
                    "type": "mysteryBlock",
                    "content": [
                        {
                            "type": "paragraph",
                            "content": [{"type": "text", "text": "kept"}],
                        }
                    ],
                },
            ],
        }
        text = jira.adf_to_text(doc)
        self.assertIn("Hi @alice see this (https://example.org/a)", text)
        self.assertIn("a | b", text)
        self.assertIn("kept", text)
        self.assertEqual(jira.adf_to_text(None), "")

    def test_nested_lists_headings_and_code_blocks(self):
        item = lambda text, *more: {
            "type": "listItem",
            "content": [
                {"type": "paragraph", "content": [{"type": "text", "text": text}]},
                *more,
            ],
        }
        inner = {"type": "orderedList", "content": [item("deep one"), item("deep two")]}
        document = {
            "type": "doc",
            "content": [
                {
                    "type": "heading",
                    "attrs": {"level": 2},
                    "content": [{"type": "text", "text": "Title"}],
                },
                {"type": "bulletList", "content": [item("outer", inner)]},
                {"type": "codeBlock", "content": [{"type": "text", "text": "ls -l"}]},
            ],
        }
        self.assertEqual(
            jira.adf_to_text(document),
            "## Title\n- outer\n  1. deep one\n  2. deep two\n```\nls -l\n```",
        )


if __name__ == "__main__":
    unittest.main()
