"""The main agent can add to a running sub-agent's work, or stop it
(src/subagents.py message / take_messages).

    python -m unittest tests.test_subagent_messages
"""
import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import src.subagents as subagents  # noqa: E402


class TestMessages(unittest.TestCase):
    def setUp(self):
        self.child = types.SimpleNamespace()
        self.parent = types.SimpleNamespace(name="acme__Boss")
        p = [mock.patch.object(subagents, "children", lambda parent: ["acme__Boss-subagent-1"]),
             mock.patch.object(subagents, "display_name", lambda n: n.split("__", 1)[-1]),
             mock.patch.object(subagents.sessions, "for_user", lambda n: self.child),
             mock.patch.object(subagents.cancellation, "request_stop", lambda s: setattr(s, "stop", True))]
        for x in p:
            x.start()
            self.addCleanup(x.stop)

    def test_by_any_of_its_names(self):
        for name in ("Boss-subagent-1", "acme__Boss-subagent-1", "1", '"boss-subagent-1"'):
            self.assertEqual(subagents._find("acme__Boss", name), "acme__Boss-subagent-1", name)
        self.assertIsNone(subagents._find("acme__Boss", "2"))

    def test_messages_wait_and_are_taken_once(self):
        out = subagents.message(self.parent, "Boss-subagent-1", "Also run the tests.")
        self.assertIn("Sent to", out)
        subagents.message(self.parent, "1", "And push.")
        self.assertEqual(subagents.take_messages(self.child), ["Also run the tests.", "And push."])
        self.assertEqual(subagents.take_messages(self.child), [])

    def test_stop(self):
        subagents.message(self.parent, "1", "pending")
        out = subagents.message(self.parent, "1", "", stop=True)
        self.assertIn("Stopping", out)
        self.assertTrue(self.child.stop and self.child.stopped_by_parent)
        self.assertEqual(subagents.take_messages(self.child), [])

    def test_unknown_or_empty(self):
        self.assertIn("running: \"Boss-subagent-1\"", subagents.message(self.parent, "7", "x"))
        self.assertIn("Nothing to send", subagents.message(self.parent, "1", "  "))



class TestOnlyWhenAsked(unittest.TestCase):
    def say(self, *texts, **kw):
        return [{"role": "assistant" if i % 2 else "user", "content": t, **kw} for i, t in enumerate(texts)]

    def test_by_the_words_when_nobody_can_be_asked(self):
        with mock.patch.object(subagents.jev, "ask", lambda *a, **k: None):
            self.assertTrue(subagents.asked_for(self.say("Use sub-agents for this")))
            self.assertFalse(subagents.asked_for(self.say("Rewrite the firmware and test it")))
            self.assertFalse(subagents.asked_for(self.say("SUB-AGENT RESULT: x", auto_kind="subagent")))
            self.assertFalse(subagents.asked_for([]))

    def test_jev_decides_and_sees_what_a_yes_answers(self):
        seen = []
        with mock.patch.object(subagents.jev, "ask", lambda s, q, **k: seen.append(s) or {"asked": {"noul": 0.9}}):
            self.assertTrue(subagents.asked_for(self.say("Plan it", "Want me to split it between two helpers?", "yes")))
        self.assertIn("two helpers", seen[0]["messages"])

    def test_not_asked_is_not_started(self):
        import src.agent as agent
        started = []
        sess = types.SimpleNamespace(depth=0, messages=self.say("Fix it"), turn_tool_names=[])
        with mock.patch.object(agent, "_sess", lambda: sess), \
                mock.patch.object(agent, "_subagent_launcher", lambda p, t: started.append(t) or "Started"), \
                mock.patch.object(agent.cancellation, "is_stopped", lambda *a: False):
            with mock.patch.object(subagents, "asked_for", lambda m: False):
                self.assertEqual(agent._run_subagent("part one"), subagents.NOT_ASKED)
                self.assertFalse(hasattr(sess, "handed_over"))
            with mock.patch.object(subagents, "asked_for", lambda m: True):
                self.assertEqual(agent._run_subagent("part one"), "Started")
        self.assertEqual(started, ["part one"])


if __name__ == "__main__":
    unittest.main()
