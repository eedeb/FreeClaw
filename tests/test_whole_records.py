"""What the checks are shown, and what the agent is told of what it didn't see:
a long reply judged by both its ends, a finished answer looked at rather than
nudged, what a step wrote, results with their middle cut out, and how a page
is linked.

    python -m unittest tests.test_whole_records
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_last_look import FIX, OK, LastLook as Looked     # noqa: E402
from test_advisor import answer, tool_step                 # noqa: E402
import src.dev_server as dev                               # noqa: E402
import src.jev as jev                                      # noqa: E402

PARTWAY = {"status": "partway", "shares": {"partway": 0.92}, "promise": 0.01, "nudge": True, "whole": 0.0,
           "hands_over": 0.98}


class Checks(Looked):
    def nudges(self, msgs):
        return [m for m in msgs if m.get("auto") and "follow-through check" in m["content"]]

    def test_a_finished_answer_gets_its_look_and_no_nudge(self):
        events, sent, _, msgs = self.turn([tool_step(1), answer("Three things: a, b, c.")], [OK], follow=[PARTWAY])
        self.assertEqual((len(sent), len(self.asked)), (2, 1))
        self.assertEqual(self.said(events), "Three things: a, b, c.")
        self.assertFalse(any(m.get("auto") for m in msgs))

    def test_what_the_look_finds_missing_is_written_into_one_answer(self):
        then = [PARTWAY, {**PARTWAY, "nudge": False}]
        events, _, _, msgs = self.turn([tool_step(1), answer("a and b."), answer("a, b and c.")], [FIX, OK],
                                      follow=then)
        self.assertEqual(self.said(events), "a, b and c.")
        self.assertFalse(self.nudges(msgs))
        note = next(m for m in msgs if m.get("auto"))["content"]
        self.assertIn("What they asked, which your answer is to:", note[-700:])

    def test_a_promise_or_a_look_that_couldnt_be_had_is_still_nudged(self):
        then = [{**PARTWAY, "promise": 0.95}, {**PARTWAY, "nudge": False}]
        *_, msgs = self.turn([tool_step(1), answer("Next, I'll open the rest."), answer("Done.")], [OK],
                             follow=then)
        self.assertEqual(len(self.nudges(msgs)), 1)

    def test_a_failed_look_falls_back_to_the_nudge(self):
        then = [PARTWAY, {**PARTWAY, "nudge": False}]
        *_, msgs = self.turn([tool_step(1), answer("a and b."), answer("And c.")], [RuntimeError("down"), OK],
                             follow=then)
        self.assertEqual(len(self.nudges(msgs)), 1)
        # The look after a nudge is told what's already on their screen.
        self.assertIn("ALREADY TOLD THEM THIS TURN", self.asked[1][0])
        self.assertIn("a and b.", self.asked[1][0].split("ALREADY TOLD")[1])

    def test_the_look_sees_everything_a_step_wrote(self):
        body = " ".join(f"draft-to-{n}@example.com" for n in range(60))
        msgs = [{"role": "user", "content": "go"},
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "1", "function": {"name": "make_drafts", "arguments": body}},
                    {"id": "2", "function": {"name": "create_file", "arguments": body}}]},
                {"role": "tool", "tool_call_id": "1", "content": "ok"}]
        drafts, file = self.look.steps(msgs, 0).split("create_file(")
        self.assertIn("draft-to-59@", drafts)
        self.assertNotIn("draft-to-59@", file)
        self.assertIn("[cut:", file)

    def test_the_look_knows_what_earlier_messages_read(self):
        msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "read them"},
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "1", "function": {"name": "read_file", "arguments": '{"filename": "quotes.csv"}'}}]},
                {"role": "tool", "tool_call_id": "1", "content": "rows"},
                {"role": "user", "content": "now a page"}]
        self.assertIn("quotes.csv", self.look.before(msgs, 4))
        self.assertEqual(self.look.before(msgs, 1), "")

    def test_a_reply_is_sent_back_three_times_at_most(self):
        msgs = [{"role": "user", "content": "go"}] + [{"role": "user", "auto": True, "content": "check"}] * 3
        with mock.patch.object(self.agent, "_whole_check", side_effect=AssertionError):
            self.assertIsNone(self.agent._reply_verdict(None, msgs, "Done.", PARTWAY))

    def test_results_that_came_back_cut_are_named(self):
        cut = dev.Trimmer(head=10, tail=10)
        cut.feed("row\n" * 50)
        msgs = [{"role": "user", "content": "go"},
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "1", "function": {"name": "run", "arguments": '{"cmd": "cat all.csv"}'}}]},
                {"role": "tool", "tool_call_id": "1", "content": cut.text()}]
        note = self.agent._unread(msgs)
        self.assertIn("cat all.csv", note)
        self.assertIn("180 characters cut from the middle, 45 lines", note)
        msgs[-1]["content"] = "row\n" * 50
        self.assertEqual(self.agent._unread(msgs), "")

    def test_a_page_is_linked_by_its_path(self):
        a = self.agent
        with mock.patch.object(a, "_static_url", lambda d, f: "LINK"):
            with mock.patch.object(a, "_has_preview", lambda: True):
                page = a._link_note("/x/", "projects/board/index.html")
                self.assertIn("(projects/board/index.html)", page)
                self.assertIn("preview_site", page)
                self.assertNotIn("LINK", page)
            with mock.patch.object(a, "_has_preview", lambda: False):
                self.assertNotIn("preview_site", a._link_note("/x/", "projects/b/index.html"))
            self.assertEqual(a._link_note("/x/", "a.csv"), "The user can open it at LINK")


class PagesMadeOtherWays(unittest.TestCase):
    """The way to a private page is said by every tool that makes or tests one."""
    def setUp(self):
        import tempfile
        import src.dev_server as dev_server
        self.dev, self.root = dev_server, os.path.realpath(tempfile.mkdtemp())
        self.tools = dev_server.Tools.__new__(dev_server.Tools)

    def patch(self, *files):
        body = "".join(f"*** Add File: {f}\n+<p>hi</p>\n" for f in files)
        return self.tools.t_patch(self.root, {"patch": f"*** Begin Patch\n{body}*** End Patch"})

    def test_a_patch_that_adds_a_page(self):
        self.assertIn("(projects/board/index.html)", self.patch("projects/board/index.html"))
        self.assertNotIn("privately", self.patch("projects/board/notes.md"))

    def test_a_page_that_passes_its_test(self):
        self.patch("projects/b/index.html")
        for head, said in (("Checked projects/b/index.html (1.0s): no errors", True),
                           ("Checked projects/b/index.html (1.0s): 2 errors", False)):
            with mock.patch.object(self.dev.dev_check, "check", lambda *a: (head + "\nTitle: B", None)):
                out = self.tools.t_check(self.root, {"path": "projects/b"})
            self.assertEqual("(projects/b/index.html)" in out, said)


class Titles(unittest.TestCase):
    def test_a_chat_is_named_by_what_was_said(self):
        import src.users as users
        tag = '[File uploaded: "books.zip" \u2192 static/bob__Talon/files/ab12.zip]'
        title = lambda text: users.derive_title([{"role": "user", "content": text}])  # noqa: E731
        self.assertEqual(title(tag + "\n\nFind where I'm losing money."), "Find where I'm losing money.")
        self.assertEqual(title(tag), "books.zip")
        self.assertEqual(title("Hello"), "Hello")
        self.assertEqual(title(""), "New chat")


for _name in [n for n in dir(Looked) if n.startswith("test_") and n not in Checks.__dict__]:
    setattr(Checks, _name, None)                           # those run in their own file


class BothEnds(unittest.TestCase):
    def test_a_long_reply_is_judged_by_its_start_too(self):
        long = "THREE THINGS FIRST. " + "x" * 9000 + " THE END."
        got = jev.both_ends(long)
        self.assertTrue(got.startswith("THREE THINGS FIRST."))
        self.assertTrue(got.endswith("THE END."))
        self.assertIn("not shown here", got)
        self.assertEqual(jev.both_ends("short"), "short")


del Looked


if __name__ == "__main__":
    unittest.main()
