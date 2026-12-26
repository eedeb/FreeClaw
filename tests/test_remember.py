"""Facts mentioned and not saved (src/remember.py), and search_context's look
at past conversations when memory has nothing (src/agent.py _said_about).

    python -m unittest tests.test_remember
"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src import agent, remember  # noqa: E402
from src import session as sessions  # noqa: E402

MEMORY = "## About-user\n- They live in Leeds.\n## Work\n## Projects\n- Building a shed.\n"


def u(text, **extra):
    return {"role": "user", "content": text, "ts": "2026-12-01 09:00", **extra}


def a(text, *calls):
    m = {"role": "assistant", "content": text}
    if calls:
        m["tool_calls"] = [{"id": str(i), "type": "function", "function": {"name": n, "arguments": json.dumps(args)}}
                           for i, (n, args) in enumerate(calls)]
    return m


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.files = os.path.join(self.dir.name, "files") + "/"
        os.makedirs(self.files)
        with open(self.files + "context.md", "w", encoding="utf-8") as f:
            f.write(MEMORY)
        self.sess = sessions.Session(name="sam", static_dir=self.files)
        self.sess.messages = [{"role": "system", "content": "s"}]
        ctx = sessions.use(self.sess)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

    def memory(self):
        with open(self.files + "context.md", encoding="utf-8") as f:
            return f.read()

    def archive(self, stamp, *messages):
        folder = os.path.join(self.dir.name, "history")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, stamp + ".json"), "w", encoding="utf-8") as f:
            json.dump({"archived_at": stamp, "messages": list(messages)}, f)

    def search(self, query):
        return agent._run_tool("search_context", {"query": query})


class TheirWords(Base):
    def test_everything_they_wrote_this_turn_and_nothing_else(self):
        messages = [self.sess.messages[0], u("earlier"), a("Earlier answer."), u("Main request"),
                    a("", ("web_search", {"query": "x"})), {"role": "tool", "content": "I live on a web page"},
                    u("and one more thing"), a("Draft."), u("[a check]", auto=True), a("Done.")]
        self.assertEqual(remember.their_words(messages, 3),
                         ("Main request\nand one more thing", "Earlier answer."))

    def test_a_turn_that_wrote_to_memory_is_left_alone(self):
        for call in (("add_context", {"header": "Work", "string": "x"}),
                     ("edit_file", {"filename": "context.md", "old_str": "a", "new_str": "b"})):
            self.assertEqual(remember.their_words([{}, u("I work nights"), a("", call), a("Ok.")], 1), ("", ""))

    def test_another_files_edit_is_not_memory(self):
        call = ("edit_file", {"filename": "essay.md", "old_str": "a", "new_str": "b"})
        self.assertEqual(remember.their_words([{}, u("I work nights"), a("", call), a("Ok.")], 1)[0], "I work nights")

    def test_a_scheduled_run_isnt_them_speaking(self):
        self.assertEqual(remember.their_words([{}, u(agent.PING_PREFIX + " [due]: brief"), a("Hi")], 1), ("", ""))


class AfterTurn(Base):
    def run_turn(self, notes, fact=0.9, text="I work at the pool", **sess):
        self.sess.messages += [u(text), a("Ok.")]
        self.sess.turn_start = 1
        for k, v in sess.items():
            setattr(self.sess, k, v)
        with mock.patch.object(remember.jev, "enabled", lambda: True), \
                mock.patch.object(remember.jev, "ask", lambda *a, **k: {"fact": {"noul": fact}}), \
                mock.patch.object(remember, "write_notes", mock.Mock(return_value=notes)) as write:
            thread = remember.after_turn(self.sess)
            if thread:
                thread.join(5)
        return thread, write

    def test_saved_and_visible_to_the_same_conversation(self):
        self.run_turn([{"section": "Work", "note": "Works at the pool.", "replaces": ""}])
        self.assertIn("## Work\n- Works at the pool.\n", self.memory())
        self.assertIn("Works at the pool", agent._live_context_block())

    def test_no_fact_no_request(self):
        _, write = self.run_turn([], fact=0.1)
        write.assert_not_called()
        self.assertEqual(self.memory(), MEMORY)

    def test_never_looked_at(self):
        for kw in ({"turn_start": 0}, {"depth": 1}, {"text": "thanks!"}, {"text": "x " * 2000}):
            with self.subTest(kw):
                self.sess.messages, self.sess.depth = self.sess.messages[:1], 0
                self.assertIsNone(self.run_turn([], **kw)[0])

    def test_a_failure_stays_quiet(self):
        with mock.patch.object(remember, "worth_a_look", side_effect=RuntimeError):
            self.assertEqual(remember._look(self.sess, "x", ""), 0)

    def test_waits_for_a_turn_that_is_running(self):
        self.sess.messages += [u("I work at the pool"), a("Ok.")]
        self.sess.turn_start = 1
        with mock.patch.object(remember.jev, "enabled", lambda: True), \
                mock.patch.object(remember, "worth_a_look", lambda *a: True), \
                mock.patch.object(remember, "write_notes",
                                  lambda *a: [{"section": "Work", "note": "Pool.", "replaces": ""}]):
            with self.sess.lock:
                thread = remember.after_turn(self.sess)
                thread.join(0.3)
                self.assertEqual(self.memory(), MEMORY)
            thread.join(5)
        self.assertIn("- Pool.", self.memory())


class Saving(Base):
    def test_a_line_no_longer_true_is_replaced(self):
        self.assertTrue(remember.save({"section": "About-user", "note": "They live in York.",
                                       "replaces": "- They live in Leeds."}))
        self.assertEqual(self.memory(), MEMORY.replace("Leeds", "York"))
        self.assertTrue(self.sess.context_dirty)

    def test_a_line_that_isnt_there_is_added_beside(self):
        remember.save({"section": "About-user", "note": "They live in York.", "replaces": "They live in"})
        self.assertIn("- They live in Leeds.\n- They live in York.", self.memory())

    def test_what_parse_lets_through(self):
        good = {"section": "Work", "note": "Works at the pool."}
        self.assertEqual([n["note"] for n in remember.parse("Sure: " + json.dumps({"notes": [good]}))], [good["note"]])
        for bad in ("", "no", "[]", '{"notes": "x"}', '{"notes": [1, {"note": "x"}]}', '{"notes": [}'):
            self.assertEqual(remember.parse(bad), [])
        self.assertEqual(remember.parse(json.dumps({"notes": [
            {"section": "Work", "note": "Card is 4111 1111 1111 1111"}, {"section": "Work", "note": "SSN 123-45-6789"},
            {"section": "Work", "note": "x" * 400}]})), [])


class SearchFallsBackToWhatWasSaid(Base):
    def setUp(self):
        super().setUp()
        self.archive("2026-12-01_100000", u("shiftly.com is my work scheduling software for the pool. When do I work next?"),
                     a("Your next shift is Saturday."), {"role": "tool", "content": "work schedule job shifts today"})
        for i in range(6):
            self.archive(f"2026-11-0{i + 1}_100000", u("What's the weather today?"), a("Sunny today."),
                         u(agent.PING_PREFIX + " [due]: work schedule shifts brief"))

    def test_an_empty_section(self):
        out = self.search("work schedule job shifts work today")
        self.assertIn("(this section is empty)", out)
        self.assertIn("shiftly.com", out)
        self.assertNotIn("PING", out)

    def test_no_match_at_all(self):
        self.assertIn("shiftly.com", self.search("shift scheduling"))

    def test_nothing_said_either(self):
        self.assertIn("Nothing in past conversations", self.search("violin teacher"))

    def test_a_match_in_memory_is_unchanged(self):
        self.assertEqual(self.search("Projects"), "## Projects\n- Building a shed.")
        self.assertEqual(self.search("shed"), "Entries matching 'shed':\n- [Projects] Building a shed.")

    def test_the_request_being_answered_isnt_a_find(self):
        self.sess.messages += [u("Where is my violin teacher's studio?")]
        self.assertIn("Nothing in past conversations", self.search("violin teacher"))

    def test_endings(self):
        self.assertEqual({agent._stem(w) for w in ("schedule", "schedules", "scheduled", "scheduling")}, {"schedul"})
        self.assertEqual(agent._stem("class"), "class")


if __name__ == "__main__":
    unittest.main()
