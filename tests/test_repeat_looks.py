"""The guard on repeated calls, for the browser's looking tools: a changed
picture is a new answer, asking again isn't a loop by itself, and a page that
never answers differently (or never stops changing) is still held.

    python tests/test_repeat_looks.py"""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src import agent                                        # noqa: E402
from src.mcp_client import ToolText                          # noqa: E402

SHOT, READ = "mcp_browser_screenshot", "mcp_browser_read_text"
SAME = "A game | https://example.com/"


class RepeatLooks(unittest.TestCase):
    def setUp(self):
        self.sess = types.SimpleNamespace(last_tool_name=None, last_call_signature=None,
                                          consecutive_tool_calls=0, identical_tool_calls=0, turn_answers={})
        real = agent._sess
        agent._sess = lambda: self.sess
        self.addCleanup(setattr, agent, "_sess", real)

    def step(self, name, result, args=None):
        """What the turn does with a call: '' when it ran, else why not."""
        held = agent._throttle_tool_call(name, args or {})
        if held:
            return held
        if agent._same_answer_again(name, args or {}):
            return "same_answer"
        agent._note_answer(name, args or {}, result)
        return ""

    def shot(self, picture):
        return ToolText(SAME, [{"mime": "image/jpeg", "data": picture}])

    def test_a_changed_picture_is_a_new_answer(self):
        for i in range(5):
            self.assertEqual(self.step(SHOT, self.shot(f"p{i}")), "")
            self.assertEqual(self.step("mcp_browser_click", SAME, {"text": "Next"}), "")

    def test_the_same_picture_is_held(self):
        got = [self.step(SHOT, self.shot("p")) for _ in range(4)]
        self.assertEqual(got, ["", "", "", "same_answer"])

    def test_reading_until_it_changes(self):
        texts = ["counting", "counting", "round 2", "round 2", "round 2"]
        self.assertEqual([self.step(READ, t) for t in texts], [""] * 5)
        self.assertEqual(self.step(READ, "round 2"), "same_answer")

    def test_a_page_that_never_stops_changing_is_held(self):
        got = [self.step(READ, f"clock {i}") for i in range(agent.LOOK_RUN_LIMIT + 1)]
        self.assertEqual(got, [""] * agent.LOOK_RUN_LIMIT + [agent.IDENTICAL_REPEAT])

    def test_other_tools_are_held_as_before(self):
        self.assertEqual([self.step("mcp_mail_send", f"sent {i}", {"to": "a"}) for i in range(3)],
                         ["", "", agent.IDENTICAL_REPEAT])
        self.assertEqual([self.step("search_history", f"r{i}", {"q": str(i)}) for i in range(3)],
                         ["", "", agent.SAME_TOOL_RUN])


if __name__ == "__main__":
    unittest.main()
