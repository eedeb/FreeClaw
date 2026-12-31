"""Who can answer a turn's approval prompts (src/approvals.py attend/leave), whose request a
sub-agent's report turn is judged by, and looks in a row at a running job.

    python -m unittest tests.test_watched_turns
"""
import os
import sys
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src import approvals, dev_server, last_look, session as sessions, this_request  # noqa: E402


class TestWatchers(unittest.TestCase):
    def setUp(self):
        self.sess = sessions.Session(name="ann", static_dir="/tmp/")
        self.gone = []
        for p in (mock.patch.object(approvals, "LEFT_GRACE", 0.05),
                  mock.patch.object(approvals, "abandon_all", self.gone.append)):
            p.start()
            self.addCleanup(p.stop)

    def test_a_page_that_joins_a_scheduled_run_can_answer(self):
        self.assertFalse(self.sess.approval_interactive)
        approvals.attend(self.sess)
        self.assertTrue(self.sess.approval_interactive)

    def test_one_that_leaves_and_comes_back_keeps_its_question(self):
        approvals.attend(self.sess)
        approvals.leave(self.sess, "ann", lambda: True)
        approvals.attend(self.sess)
        time.sleep(0.15)
        self.assertTrue(self.sess.approval_interactive)
        self.assertEqual(self.gone, [])

    def test_the_last_one_to_leave_ends_it(self):
        approvals.attend(self.sess)
        approvals.attend(self.sess)
        approvals.leave(self.sess, "ann", lambda: True)
        time.sleep(0.15)
        self.assertTrue(self.sess.approval_interactive)
        approvals.leave(self.sess, "ann", lambda: True)
        time.sleep(0.15)
        self.assertFalse(self.sess.approval_interactive)
        self.assertEqual(self.gone, ["ann"])

    def test_a_turn_that_ended_takes_nothing_back(self):
        approvals.attend(self.sess)
        approvals.leave(self.sess, "ann", lambda: False)
        time.sleep(0.15)
        self.assertEqual(self.gone, [])


class TestReports(unittest.TestCase):
    def test_a_report_is_not_the_request(self):
        chat = [{"role": "system", "content": "s"}, {"role": "user", "content": "Make me a page about owls"},
                {"role": "assistant", "content": "On it."},
                {"role": "user", "content": "SUB-AGENT RESULT: draw nine owls", "auto_kind": "subagent"}]
        self.assertEqual(this_request.start_of_turn(chat), 1)
        sess = types.SimpleNamespace(turn_tool_names=[])
        with mock.patch.object(last_look.one_at_a_time, "found", lambda s: ""):
            text = last_look.brief(sess, chat, "Done.")[0]
        self.assertIn("THEY ASKED:\nMake me a page about owls", text)
        self.assertIn("draw nine owls", text.split("REPORTS FROM HELPERS")[1])


class TestLooks(unittest.TestCase):
    def test_each_look_in_a_row_stays_longer_and_ends_with_the_job(self):
        jobs = dev_server.Jobs()
        ends = time.monotonic() + 0.6
        job = types.SimpleNamespace(id="j1", touched=0, running=lambda: time.monotonic() < ends,
                                    report=lambda lines=None: "report")
        jobs.jobs["j1"] = job
        with mock.patch.object(dev_server, "JOB_LOOKS", (0, 5)):
            t = time.monotonic()
            jobs.check("j1")
            self.assertLess(time.monotonic() - t, 0.2)
            jobs.check("j1")
        self.assertTrue(0.3 < time.monotonic() - t < 2)


if __name__ == "__main__":
    unittest.main()
