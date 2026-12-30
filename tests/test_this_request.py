"""What a turn was asked, for the checks that judge it (src/this_request.py).

    python tests/test_this_request.py
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src import advisor, agent, this_request  # noqa: E402

JOB = "Which of my twenty shop orders never arrived? Go through every one of them and tell me which"


def chat(*texts, tool=False):
    out = [{"role": "system", "content": "s"}]
    for i, text in enumerate(texts):
        out.append({"role": "assistant" if i % 2 else "user", "content": text})
    if tool:
        out += [{"role": "assistant", "content": None, "tool_calls": [
                    {"id": "a", "function": {"name": "run", "arguments": '{"cmd": "ls"}'}}]},
                {"role": "tool", "tool_call_id": "a", "content": "x"}]
    return out


class TestRequest(unittest.TestCase):
    def test_a_short_message_comes_with_the_job(self):
        got = this_request.request(chat(JOB, "Sign in here first.", "ok", "Now the code.", "done"))
        self.assertTrue(got.startswith("done\n"))
        self.assertIn(JOB, got)
        self.assertIn("Now the code.", got)
        self.assertNotIn("Sign in here first.", got)

    def test_nothing_before_the_job_is_looked_at(self):
        self.assertNotIn("Older", this_request.request(chat("Older " * 30, "Yes.", JOB, "Sign in.", "done")))

    def test_a_long_message_and_a_first_one_stand_alone(self):
        self.assertEqual(this_request.request(chat("hello there", "Hi.", JOB)), JOB)
        self.assertEqual(this_request.request(chat("ran it")), "ran it")

    def test_notes_freeclaw_wrote_are_not_the_person(self):
        ms = chat(JOB, "Sign in.", "done")
        ms.append({"role": "user", "content": "keep going", "auto": True})
        self.assertTrue(this_request.request(ms).startswith("done\n"))

    def test_the_checks_get_it(self):
        ms = chat(JOB, "Sign in.", "done", tool=True)
        self.assertIn(JOB, advisor.digest(ms))
        self.assertIn(JOB, agent._turn_actions(ms)[1])

    def test_a_turn_without_tools_is_judged_by_what_was_said(self):
        self.assertEqual(agent._turn_actions(chat(JOB, "Order 14.", "thanks"))[1], "thanks")


if __name__ == "__main__":
    unittest.main()
