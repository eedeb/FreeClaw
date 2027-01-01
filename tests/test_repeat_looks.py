"""The guard on repeated calls, for the browser's looking tools: a changed
picture is a new answer, asking again isn't a loop by itself, and a page that
never answers differently (or never stops changing) is still held. And the rest of src/repeat_guard.py.

    python tests/test_repeat_looks.py"""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src import repeat_guard as guard                        # noqa: E402
from src.mcp_client import ToolText                          # noqa: E402

SHOT, READ = "mcp_browser_screenshot", "mcp_browser_read_text"
SAME = "A game | https://example.com/"


class RepeatLooks(unittest.TestCase):
    def setUp(self):
        self.sess = types.SimpleNamespace(turn_tool_names=[])

    def step(self, name, result, args=None):
        """What the turn does with a call: '' when it ran, else why not."""
        held = guard.check(self.sess, name, args or {})
        if held:
            return held[0]
        guard.note(self.sess, name, args or {}, result)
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
        got = [self.step(READ, f"clock {i}") for i in range(guard.IN_A_ROW + 1)]
        self.assertEqual(got, [""] * guard.IN_A_ROW + ["same_call"])

    def test_the_same_answer_twice_is_enough_elsewhere(self):
        self.assertEqual([self.step("run", "nothing", {"cmd": "ls"}) for _ in range(3)], ["", "", "same_answer"])

    def test_its_answer_comes_back_and_then_it_is_off(self):
        for _ in range(2):
            self.step("run", "two files", {"cmd": "ls"})
        why, text = guard.check(self.sess, "run", {"cmd": "ls"})
        self.assertIn("two files", text)
        self.step("run", "x", {"cmd": "ls"})
        tools = [{"function": {"name": "run"}}, {"name": "read_file"}]
        self.assertEqual(guard.left(self.sess, tools), tools[1:])
        self.assertEqual(self.step("run", "x", {"cmd": "pwd"}), "off")
        guard.reset(self.sess)
        self.assertEqual(self.step("run", "x", {"cmd": "ls"}), "")

    def test_different_calls_are_never_held(self):
        for name in ("run", "read_file", "search_history", "mcp_browser_navigate"):
            self.assertEqual([self.step(name, "same", {"q": str(i)}) for i in range(30)], [""] * 30, name)

    def test_steps_whose_repeat_is_progress(self):
        for name in ("mcp_browser_scroll", "mcp_browser_key", "check_job"):
            self.assertEqual([self.step(name, "same") for _ in range(20)], [""] * 20, name)

    def test_the_most_one_turn_gets(self):
        for name, args in (("add_context", lambda i: {"string": str(i)}), ("web_search", lambda i: {"query": str(i)}),
                           ("mcp_mail_send_email", lambda i: {"to": "Ann@x.com", "body": str(i)})):
            most = guard.MOST[name.replace("mcp_mail_", "")][0]
            got = [self.step(name, str(i), args(i)) for i in range(most + 1)]
            self.assertEqual(got, [""] * most + ["most"], name)
        self.assertEqual(self.step("mcp_mail_send_email", "ok", {"to": "bob@x.com", "body": "1"}), "",
                         "someone else still gets theirs")

    def test_a_new_turn_starts_over(self):
        for _ in range(3):
            self.step("run", "x", {"cmd": "ls"})
        self.sess.turn_tool_names = []
        self.assertEqual(self.step("run", "x", {"cmd": "ls"}), "")


if __name__ == "__main__":
    unittest.main()
