"""Carrying a request through (src/agent.py): a closing offer is held back
while the reply streams (_OfferHold) and dropped when the follow-through
check carries the turn on, so the person never reads a "Want me to…?" that is
then answered without them; and the browser says how much page is left
(src/browser_server.py extent_line).

    python -m unittest tests.test_persistence
"""
import os
import sys
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import src.agent as agent  # noqa: E402
import src.session as sessions  # noqa: E402
from src.browser_server import extent_line  # noqa: E402


def streamed(text, step=4):
    hold = agent._OfferHold()
    shown = "".join(hold.feed(text[i:i + step]) for i in range(0, len(text), step))
    return shown, hold


def chunk(content=None, finish=None):
    delta = types.SimpleNamespace(content=content, tool_calls=None, reasoning=None, reasoning_content=None)
    return types.SimpleNamespace(usage=None, reasoning_items=None,
                                 choices=[types.SimpleNamespace(delta=delta, finish_reason=finish)])


class TestOfferHold(unittest.TestCase):
    def test_a_closing_offer_waits(self):
        shown, hold = streamed("The cart has 4 items; 3 are further down. Want me to scroll and list them?")
        self.assertEqual(shown, "The cart has 4 items; 3 are further down. ")
        self.assertEqual(hold.closing_offer(), "Want me to scroll and list them?")

    def test_markdown_around_it(self):
        _shown, hold = streamed("Done.\n\n**Want me to** check again Friday?")
        self.assertTrue(hold.closing_offer())

    def test_an_offer_followed_by_more_is_shown(self):
        shown, hold = streamed("I can also email it. Here's the summary: all good.")
        self.assertEqual(shown, "I can also email it. Here's the summary: all good.")
        self.assertEqual(hold.closing_offer(), "")

    def test_real_questions_and_approvals_are_never_held(self):
        for text in ("Two options. Should I go with the blue one or the red one?",
                     "Found it for $320. Want me to book it?",
                     "Drafted. Want me to send it?",
                     "Would you like me to set a reminder or add it to your calendar?"):
            shown, hold = streamed(text)
            self.assertEqual(shown, text, text)
            self.assertEqual(hold.closing_offer(), "", text)

    def test_a_sentence_that_only_starts_like_one(self):
        shown, hold = streamed("Here you go.\nWant a")
        self.assertEqual(hold.closing_offer(), "")
        self.assertEqual(shown + hold.release(), "Here you go.\nWant a")


class TestTurn(unittest.TestCase):
    def run_turn(self, reply, nudge, then="Here are all four: a, b, c, d."):
        streams = [[chunk(reply, finish="stop")], [chunk(then, finish="stop")]]
        judged = []

        def fake_follow(text):
            judged.append(text)
            if nudge and len(judged) == 1:
                return {"status": "partway", "shares": {}, "promise": 0, "nudge": True, "ms": 1}
            return None

        sess = sessions.Session(name="persist")
        sess.messages.append({"role": "system", "content": "s"})
        with sessions.use(sess), \
                mock.patch.object(agent, "_create_completion", lambda **kw: (iter(streams.pop(0)), "test")), \
                mock.patch.object(agent, "_jev_route", lambda *a, **k: None), \
                mock.patch.object(agent, "_follow_through", fake_follow), \
                mock.patch.object(agent, "_refresh_volatile", lambda *a, **k: None), \
                mock.patch.object(agent, "_refresh_stale_context", lambda *a, **k: None), \
                mock.patch.object(agent, "_note_provider_failure", lambda *a, **k: None), \
                mock.patch.object(agent.advisor, "after_reply", lambda *a, **k: None), \
                mock.patch.object(agent.Classy, "classify", lambda *a, **k: (["Followup"], [1.0])):
            events = list(agent.agent_stream(user_input="what's in my cart"))
        shown = "".join(e["text"] for e in events if e["type"] == "token")
        return shown, judged, sess.messages

    def test_carried_on_the_offer_is_never_shown_or_saved(self):
        shown, judged, messages = self.run_turn(
            "Your cart has 4 items; I can see one. Want me to scroll down and list the rest?", nudge=True)
        self.assertNotIn("Want me to", shown)
        self.assertEqual(judged[0], "Your cart has 4 items; I can see one.")
        replies = [m["content"] for m in messages if m["role"] == "assistant"]
        self.assertEqual(replies[0], "Your cart has 4 items; I can see one.")
        self.assertIn("Here are all four", shown)

    def test_finished_the_offer_is_shown(self):
        shown, judged, messages = self.run_turn(
            "All four items: a, b, c, d. Want me to check the prices again Friday?", nudge=False)
        self.assertTrue(shown.endswith("Want me to check the prices again Friday?"))
        self.assertEqual(judged[0], "All four items: a, b, c, d.")
        self.assertTrue(messages[-1]["content"].endswith("Friday?"))


class TestWithSteering(unittest.TestCase):
    def test_a_held_offer_goes_out_before_a_message_sent_mid_reply(self):
        import src.steering as steering
        sess = sessions.Session(name="persist-steer")
        sess.messages.append({"role": "system", "content": "s"})
        steering.start(sess)
        calls = []

        def fake_create(**kw):
            calls.append(1)
            if len(calls) == 1:
                steering.add(sess, "actually, just the total")
                return iter([chunk("Four items, $47.56. Want me to check the prices Friday?", finish="stop")]), "t"
            return iter([chunk("The total is $47.56.", finish="stop")]), "t"

        with sessions.use(sess), \
                mock.patch.object(agent, "_create_completion", fake_create), \
                mock.patch.object(agent, "_jev_route", lambda *a, **k: None), \
                mock.patch.object(agent, "_follow_through", lambda *a, **k: None), \
                mock.patch.object(agent, "_refresh_volatile", lambda *a, **k: None), \
                mock.patch.object(agent, "_refresh_stale_context", lambda *a, **k: None), \
                mock.patch.object(agent.advisor, "after_reply", lambda *a, **k: None), \
                mock.patch.object(agent.Classy, "classify", lambda *a, **k: (["Followup"], [1.0])):
            events = list(agent.agent_stream(user_input="what's in my cart"))
        kinds = [(e["type"], e.get("text")) for e in events if e["type"] in ("token", "steer")]
        offer = kinds.index(("token", "Want me to check the prices Friday?"))
        self.assertLess(offer, kinds.index(("steer", "actually, just the total")))
        steering.shut(sess)


class TestExtent(unittest.TestCase):
    def test_lines(self):
        self.assertEqual(extent_line(0, 800, 3200), "This is the top of the page; it goes on for about 3 more screens below.")
        self.assertEqual(extent_line(800, 800, 3200), "Scrolled partway down the page; it goes on for about 2 more screens below.")
        self.assertEqual(extent_line(2400, 800, 3200), "This is the bottom of the page.")
        self.assertEqual(extent_line(0, 800, 820), "")
        self.assertEqual(extent_line(None, None, None), "")


if __name__ == "__main__":
    unittest.main()
