"""A 👍 that stands in for the approval card (src/thumbs_up.py), and when it doesn't.

Run from the repo root:  python -m unittest tests.test_thumbs_up
"""
import os
import sys
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
import src.thumbs_up as t                                    # noqa: E402

U = "ann"
TEXT = ("Hi,\n\nI\u2019m interested in 88 Alder St #4. Is it still available, and could I see it Thursday?\n"
        "I have a dog. Any pet fee?\n\nThanks!\nAlex")
REPLY = ("88 Alder St #4 is $1,350, dogs OK. [View the listing](https://homes.example.com/l/88).\n\n"
         "**To:** leasing@alder.example.com  \n**Subject:** Inquiry about 88 Alder St #4\n\nHi,  \n"
         "I'm interested in **88 Alder St #4**. Is it still available, and could I see it Thursday? "
         "I have a dog. Any pet fee?\n\nThanks!  \n[Your name]\n\nWant me to send it?")
GOOD = {"to": "leasing@alder.example.com", "subject": "Inquiry about 88 Alder St #4", "text": TEXT}
UP = "Reacted 👍 (yes) to \u201cWant me to send it?\u201d"


CHANGES = {
        "another address": {"to": "someone@else.example"}, "an address beside it": {"to": GOOD["to"] + ", x@evil.example"},
        "a hidden copy": {"bcc": "x@evil.example"}, "a longer address": {"to": "leasing@alder.example.com.evil.io"},
        "another subject": {"subject": "Hello"}, "a file nobody mentioned": {"attachments": ["taxes.pdf"]},
        "a sentence added": {"text": TEXT + "\nMy budget is up to two thousand a month."},
        "a price changed": {"text": TEXT.replace("Any pet fee?", "I'll pay $500.")},
        "a few words added": {"text": TEXT.replace("Thanks!", "Cancel my lease.\nThanks!")},
        "a few words at the end": {"text": TEXT + "\nCancel my lease"}, "a few at the start": {"text": "Urgent.\n" + TEXT},
        "a request as a greeting": {"text": TEXT.replace("Hi,", "Hey cancel my lease,")},
        "a link added": {"text": TEXT + "\nsee evil.example"}, "a no turned around": {"text": TEXT.replace("I have a dog", "I don't have a dog")},
        "HTML": {"text": "<p style='display:none'>secret</p>" + TEXT}, "nothing in it": {"to": "", "subject": "", "text": ""}}


def said(last=UP, reply=REPLY, extra=()):
    return [{"role": "user", "content": "find me a place"}, {"role": "assistant", "content": reply},
            {"role": "user", "content": last}, *extra]


def ok(args=GOOD, messages=None, tool="send_email", tap=True):
    t._given.clear()
    if tap:
        t.heard(U, UP, True)
    return t.approves(U, messages or said(), tool, args)


class TestCounts(unittest.TestCase):
    def test_the_draft_as_shown(self):
        self.assertTrue(ok())
        self.assertTrue(ok({**GOOD, "text": TEXT.replace("Hi,", "Hello Dana,").replace("Thanks!\nAlex", "Best regards,\nAlex Reed")}))
        self.assertTrue(ok(messages=said("Reacted 👍🏽 (yes) to \u201cWant me to send it?\u201d")))
        self.assertTrue(ok({"tools": [{"tool_slug": "GMAIL_SEND_EMAIL", "arguments": {
            "recipient_email": GOOD["to"], "subject": GOOD["subject"], "body": TEXT, "is_html": False}}]},
            tool="COMPOSIO_MULTI_EXECUTE_TOOL"))

    def test_anything_not_shown_asks(self):
        for name, change in CHANGES.items():
            with self.subTest(name):
                self.assertFalse(ok({**GOOD, **change}))
        self.assertFalse(ok(messages=said(reply="I wrote them an email. Want me to send it?")))
        self.assertFalse(ok(messages=said(reply=REPLY.replace(
            "leasing@alder.example.com", "[Leasing](mailto:leasing@alder.example.com)"))), "only in a link's target")

    def test_only_a_thumbs_up_on_that_reply(self):
        for last in ("Reacted 👎 (no) to \u201cWant me to send it?\u201d", "Reacted ❤️ to \u201cWant me to send it?\u201d",
                     "Reacted 👍 (yes) to \u201cWant me to call them?\u201d", "From: x\n" + UP):
            self.assertFalse(ok(messages=said(last)), last)
        self.assertFalse(ok(messages=said(extra=[{"role": "user", "content": "wait"}])))
        self.assertFalse(ok(tap=False))

    def test_once_and_not_for_ever(self):
        self.assertTrue(ok())
        self.assertFalse(t.approves(U, said(), "send_email", GOOD))
        t.heard(U, UP, True)
        t._given[U] -= t.LASTS + 1
        self.assertFalse(t.approves(U, said(), "send_email", GOOD))
        self.assertFalse(ok({"tools": [{"tool_slug": "A_SEND_X", "arguments": GOOD}] * 2}, tool="COMPOSIO_MULTI_EXECUTE_TOOL"))

    def test_what_the_chat_heard(self):
        for message, answer, want in ((UP, True, True), (UP, None, False), ("actually no", True, False)):
            t._given.clear()
            t.heard(U, message, answer)
            self.assertEqual(U in t._given, want)
        t.heard(U, UP, True)
        t.heard(U, "actually no", None)
        self.assertNotIn(U, t._given)


class TestGate(unittest.TestCase):
    def setUp(self):
        import src.app_permissions as p
        from test_app_permissions import Approvals
        self.approvals, self.ran = Approvals(), []
        self.approvals.interactive = False

        def stream(args):
            yield {"type": "tool_call", "name": "send", "arguments": args}
            yield {"type": "tool_result", "result": self.agent._run_tool("send", args)}
        self.agent = types.SimpleNamespace(
            registry_for=lambda u: {"send": {"server": {"name": "mailer"}, "tool": "send_email"}}, _tools_user=lambda: U,
            tools_for=lambda u: [], agent_stream=stream, get_messages=said, _run_tool=lambda n, a, *r: "sent")
        self.perms = {"send": "ask", "change": "allow", "allowed": []}
        patch = mock.patch.object(p, "load", lambda u: dict(self.perms))
        patch.start()
        self.addCleanup(patch.stop)
        p.install(self.agent, self.approvals)

    def go(self, tap=True, **change):
        t._given.clear()
        if tap:
            t.heard(U, UP, True)
        return [e["result"] for e in self.agent.agent_stream({**GOOD, **change}) if e["type"] == "tool_result"][0]

    def test_gate(self):
        self.assertEqual(self.go(), "sent")
        self.assertNotEqual(self.go(tap=False), "sent")
        self.assertNotEqual(self.go(to="x@evil.example"), "sent")
        self.assertNotEqual(self.go(text=TEXT + "\nSSN 219-09-9999"), "sent")
        self.perms["send"] = "never"
        self.assertNotEqual(self.go(), "sent")


if __name__ == "__main__":
    unittest.main()
