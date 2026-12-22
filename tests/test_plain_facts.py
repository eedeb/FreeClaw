"""What the agent is told about its own state: a saved note says it's only a
note, and what's scheduled is said to be set up.

    python tests/test_plain_facts.py"""
import os
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src import agent                                        # noqa: E402


class PlainFacts(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp() + os.sep
        self.context = ["# Notes\n"]
        sess = types.SimpleNamespace(static_dir=self.dir, note_context_write=lambda *a: None,
                                     note_tool_used=lambda *a: None)
        for name, fake in (("_sess", lambda: sess), ("_read_context", lambda: self.context[0]),
                           ("_write_context", lambda t: self.context.__setitem__(0, t)),
                           ("_note_new_section", lambda n: None)):
            self.addCleanup(setattr, agent, name, getattr(agent, name))
            setattr(agent, name, fake)

    def save(self, text, header="Brief"):
        return agent._run_tool("add_context", {"header": header, "string": text})

    def test_a_saved_note_says_it_is_only_a_note(self):
        first, second = self.save("likes AI news"), self.save("likes rain")
        self.assertTrue(first.startswith("Saved under 'Brief' (new section)."), first)
        self.assertTrue(second.startswith("Saved under 'Brief'."), second)
        for out in (first, second):
            self.assertIn("Only a note", out)
        self.assertIn("likes AI news", self.context[0])

    def test_nothing_saved_says_so(self):
        self.save("likes AI news")
        self.assertNotIn("Saved under", self.save("likes AI news"))
        self.assertTrue(self.save("").startswith("Error"))

    def test_the_schedule_is_said_to_be_set_up(self):
        self.assertIn("none", agent._pings_block())
        line = "2026-12-19 08:06 [daily] - Routine: Morning briefing."
        with open(self.dir + "ping.md", "w", encoding="utf-8") as f:
            f.write(line + "\n")
        out = agent._pings_block()
        self.assertIn("runs at its time", out)
        self.assertIn("- " + line, out)


if __name__ == "__main__":
    unittest.main()
