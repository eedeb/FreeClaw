"""The ping scheduler's pass (Flask/main.py): it waits on nobody. A user who
is mid-turn is passed over and keeps their ping, and everybody else's fire.

Run from the repo root:  python -m unittest discover -s tests
"""

import os
import shutil
import sys
import threading
import time
import unittest
from datetime import datetime, timedelta
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


class TestSchedulerPass(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, os.path.join(ROOT, "Flask"))
        try:
            import src.agent as agent
            import main
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import FreeClaw: {e}")
        cls.agent, cls.main = agent, main

    def make_user(self):
        user = "pingtest-" + os.urandom(3).hex()
        os.makedirs(os.path.join(self.main.STATIC_DIR, user, "files"), exist_ok=True)
        self.addCleanup(shutil.rmtree, os.path.join(self.main.STATIC_DIR, user), True)
        when = (datetime.now() - timedelta(minutes=1)).strftime(self.agent.PING_TIME_FORMAT)
        with open(self.main.user_ping_path(user), "w") as f:
            f.write(f"{when} - say hello\n")
        return user

    def test_a_busy_user_does_not_hold_up_the_others(self):
        busy, free = self.make_user(), self.make_user()
        ran = []

        def fake_stream(user_input=None, ping=False, **kw):
            ran.append(self.agent._sess().name)
            self.agent.get_messages().append({"role": "assistant", "content": "hello"})
            yield {"type": "token", "text": "hello"}

        # Somebody else's turn holds `busy`'s conversation lock.
        release = threading.Event()
        held = threading.Event()

        def hold():
            with self.main.sessions.for_user(busy).lock:
                held.set()
                release.wait(20)

        holder = threading.Thread(target=hold, daemon=True)
        holder.start()
        held.wait(5)
        try:
            with mock.patch.object(self.main, "list_users", return_value=[busy, free]), \
                    mock.patch.object(self.agent, "agent_stream", fake_stream):
                started = time.monotonic()
                self.main._fire_due_pings(wait=True)
                self.assertLess(time.monotonic() - started, 10)
                self.assertEqual(ran, [free])
                # Still on file for the pass after their turn ends.
                self.assertEqual(len(self.agent.read_ping_lines(self.main.user_ping_path(busy))), 1)
                release.set()
                holder.join(5)
                self.main._fire_due_pings(wait=True)
                self.assertEqual(ran, [free, busy])
        finally:
            release.set()
        self.assertEqual(self.agent.read_ping_lines(self.main.user_ping_path(busy)), [])


    def test_a_quiet_check_means_no_turn_and_a_loud_one_wakes_it(self):
        user = self.make_user()
        when = (datetime.now() - timedelta(minutes=1)).strftime(self.agent.PING_TIME_FORMAT)
        ran = []

        def fake_stream(user_input=None, ping=False, **kw):
            ran.append(user_input)
            self.agent.get_messages().append({"role": "assistant", "content": "ok"})
            yield {"type": "token", "text": "ok"}

        for answer, expect in (((False, ""), 0), ((True, "The check (`c`) ran and it printed:\n$79"), 1)):
            with open(self.main.user_ping_path(user), "w") as f:
                f.write(f"{when} - [check: python projects/toolbox/price.py] Tell them the price dropped.\n")
            with mock.patch.object(self.main, "list_users", return_value=[user]), \
                    mock.patch.object(self.agent, "agent_stream", fake_stream), \
                    mock.patch.object(self.agent, "run_ping_check", lambda u, c: answer):
                self.main._fire_due_pings(wait=True)
            self.assertEqual(len(ran), expect)
        self.assertIn("Tell them the price dropped.", ran[0])
        self.assertNotIn("[check:", ran[0])
        self.assertIn("$79", ran[0])

    def test_what_just_happened_is_not_called_an_old_note(self):
        user, got = self.make_user(), []
        os.remove(self.main.user_ping_path(user))
        just = self.main.watches.JustHappened("Your job c1 ended.")

        def fake_stream(user_input=None, ping=False, **kw):
            got.append(user_input)
            yield {"type": "token", "text": "ok"}

        with mock.patch.object(self.main, "list_users", return_value=[user]), \
                mock.patch.object(self.main.watches, "take_wakes", return_value=[just]), \
                mock.patch.object(self.agent, "agent_stream", fake_stream):
            self.main._fire_due_pings(wait=True)
        self.assertEqual(len(got), 1)
        self.assertIn("Your job c1 ended.", got[0])
        self.assertNotIn("calendar", got[0])

    def test_a_one_off_says_to_look_again_and_nothing_else_does(self):
        user = self.make_user()
        when = (datetime.now() - timedelta(minutes=1)).strftime(self.agent.PING_TIME_FORMAT)
        for line, expect in ((f"{when} - Tell them to leave by 5:40", True), (f"{when} [daily] - Water the plants", False),
                             (f"{when} - Routine: Watching. Something new", False),
                             (f"{when} - (retry) Routine: Watching. Something new", False)):
            ran = []

            def fake_stream(user_input=None, ping=False, **kw):
                ran.append(user_input)
                self.agent.get_messages().append({"role": "assistant", "content": "ok"})
                yield {"type": "token", "text": "ok"}
            with open(self.main.user_ping_path(user), "w") as f:
                f.write(line + "\n")
            with mock.patch.object(self.main, "list_users", return_value=[user]), \
                    mock.patch.object(self.agent, "agent_stream", fake_stream):
                self.main._fire_due_pings(wait=True)
            self.assertEqual(len(ran), 1, line)
            head, _, task = ran[0].partition("]: ")
            self.assertEqual("look again" in head, expect, ran[0])
            self.assertNotIn("look again", task)


if __name__ == "__main__":
    unittest.main()
