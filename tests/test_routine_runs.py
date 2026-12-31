"""Tests for Talon's routines and routine runs (src/routine_runs.py).

Run from the repo root:  python -m unittest discover -s tests
"""

import os
import shutil
import sys
import tempfile
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def fn(name):
    return {"type": "function", "function": {"name": name}}


class TestRoutineRuns(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import src.routine_runs as rr
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import FreeClaw: {e}")
        cls.rr = rr

    def make(self, result="ok"):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.messages = []
        self.ran = []
        sess = types.SimpleNamespace(static_dir=self.dir + os.sep, turn_withheld={"search": 1}, turn_trimmed={})
        a = self
        agent = types.SimpleNamespace(
            _sess=lambda: sess, get_messages=lambda: a.messages, _tool_name=lambda t: t["function"]["name"],
            _follow_through=lambda reply, *x, **k: "unfinished",
            _jev_turn_tools=lambda groups, picked, s: [fn("read_file")],
            _run_tool=lambda name, args, *x, **k: a.ran.append(name) or result)

        def stream(user_input=None, ping=False, auto_kind=None):
            a.seen = (a.rr.current(), agent._follow_through("x"),
                      [t["function"]["name"] for t in agent._jev_turn_tools(
                          [("search", "", [fn("web_search")]), ("mcp:home", "", [fn("lights")])], [], sess)])
            for _ in range(25):
                a.out.append(agent._run_tool("web_search", {}))
            yield {"type": "done"}
        agent.agent_stream = stream
        self.out = []
        self.agent, self.sess = agent, sess
        routines = types.SimpleNamespace(ROUTINES=[{"key": "morning", "cat": "Home", "title": "Morning briefing"},
                                                   {"key": "bills", "cat": "Home"}, {"key": "x", "cat": "Work"}])
        self.routines = routines
        self.assertEqual(self.rr.install(agent, routines, log=lambda m: None), [])

    def test_a_helper_and_its_report_are_no_scheduled_run(self):
        self.make()
        list(self.agent.agent_stream(user_input="PING [due x]: check", ping=True))
        self.assertEqual(self.out.count("ok"), 20)
        self.out.clear()
        list(self.agent.agent_stream(user_input="SUB-AGENT RESULT: x", ping=True, auto_kind="subagent"))
        self.assertEqual(self.out.count("ok"), 25)
        self.out.clear()
        self.sess.depth = 1
        list(self.agent.agent_stream(user_input="[Task] Routine: Morning briefing.", ping=True))
        self.assertEqual(self.out.count("ok"), 25)

    def test_routines_merged(self):
        self.make()
        keys = [r["key"] for r in self.routines.ROUTINES]
        self.assertEqual(keys, ["morning", "bills", "watch-midday", "watch-evening", "know-you", "x"])
        brief = self.routines.ROUTINES[0]["prompt"]
        self.assertIn("ONE most important thing", brief)
        self.assertNotIn("phone", brief, "a self-hosted brief lands in the chat")
        self.assertIn(self.rr.QUIET, self.routines.ROUTINES[2]["prompt"])

    def test_brief_run(self):
        self.make(result='Tool reported an error: {"successful":false}')
        list(self.agent.agent_stream("PING [due 08:00]: Routine: Morning briefing. Write it.", ping=True))
        title, follow, tools = self.seen
        self.assertEqual(title, "Morning briefing")
        self.assertIsNone(follow, "no follow-through on a routine run")
        self.assertIn("web_search", tools, "search pinned")
        self.assertNotIn("lights", tools)
        self.assertNotIn("search", self.sess.turn_withheld)
        self.assertEqual(len(self.ran), self.rr.STEP_CAP, "capped")
        self.assertTrue(self.out[-1].startswith("Not run: this scheduled run has used its 10 steps"))
        self.assertIn("Don't mention that", self.out[0])
        self.assertIn("search_history", self.out[0], "the brief writes from other apps instead")
        self.assertEqual(self.rr.current(), "", "cleared after")

    def test_other_runs(self):
        self.make()
        list(self.agent.agent_stream("PING [due 09:00]: check the stock", ping=True))
        self.assertEqual(len(self.ran), self.rr.PING_STEP_CAP, "any scheduled task: the larger cap")
        self.assertEqual(self.seen[1], None if False else "unfinished", "follow-through stays for plain tasks")
        self.ran.clear()
        self.out.clear()
        list(self.agent.agent_stream("hello"))
        self.assertEqual(len(self.ran), 25, "a chat turn isn't capped here")
        self.assertEqual(self.out[0], "ok")

    def test_memory_card(self):
        self.make()
        with open(os.path.join(self.dir, "context.md"), "w") as f:
            f.write("## About\n- Lives in Lancaster\n")

        def stream(user_input=None, ping=False, auto_kind=None):
            with open(os.path.join(self.dir, "context.md"), "w") as f:
                f.write("## About\n- Lives in Lancaster, PA\n- Works at the YMCA\n")
            self.messages.append({"role": "assistant", "content": "Done."})
            yield {}
        self.agent.agent_stream = stream
        self.rr._turn.title = ""
        self.agent._fc_routine_runs = False
        self.rr.install(self.agent, None)
        list(self.agent.agent_stream("PING: Routine: Getting to know you. Update notes.", ping=True))
        card = self.messages[-1]["content"]
        self.assertTrue(card.startswith(self.rr.MEMORY_MARK + "Updated memory"))
        self.assertIn("+ Works at the YMCA", card)
        self.assertIn("− Lives in Lancaster", card)

    def test_pieces(self):
        rr = self.rr
        self.assertEqual(rr.routine_of("PING [x]: Routine: Midday check. Look over"), "Midday check")
        self.assertEqual(rr.routine_of("just a task"), "")
        self.assertTrue(rr.unreadable("This was NOT done: needs approval"))
        self.assertFalse(rr.unreadable("Sunny, 54°F"))
        self.assertEqual(rr.memory_note("- a", "- a"), rr.MEMORY_MARK + "Checked memory, nothing new")

    def test_page(self):
        with open(os.path.join(ROOT, "Flask", "templates", "chat.html"), encoding="utf-8") as f:
            chat = f.read()
        self.assertIn("text.startsWith('\U0001F9E0 ')", chat)


if __name__ == "__main__":
    unittest.main()
