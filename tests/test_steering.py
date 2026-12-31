"""Messages sent mid-turn (src/steering.py), side questions
(src/side_questions.py) and skills (src/skills.py).

    python -m unittest tests.test_steering
"""
import os
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import src.agent as agent  # noqa: E402
import src.session as sessions  # noqa: E402
import src.side_questions as side_questions  # noqa: E402
import src.skills as skills  # noqa: E402
import src.steering as steering  # noqa: E402


def chunk(content=None, calls=None, finish=None):
    delta = types.SimpleNamespace(content=content, tool_calls=calls, reasoning=None, reasoning_content=None)
    return types.SimpleNamespace(usage=None, reasoning_items=None,
                                 choices=[types.SimpleNamespace(delta=delta, finish_reason=finish)])


def call(index, call_id, name, arguments):
    return types.SimpleNamespace(index=index, id=call_id,
                                 function=types.SimpleNamespace(name=name, arguments=arguments))


def setUpModule():
    # Every request of a turn is scripted here: no last look (tests/test_last_look.py).
    env = mock.patch.dict(os.environ, {"FC_LAST_LOOK": "0"})
    env.start()
    unittest.addModuleCleanup(env.stop)


class TestQueue(unittest.TestCase):
    def test_only_while_a_turn_is_open(self):
        sess = sessions.Session(name="q")
        self.assertFalse(steering.add(sess, "too early"))
        steering.start(sess)
        self.assertTrue(steering.add(sess, "  also cc Sam  "))
        self.assertTrue(steering.pending(sess))
        self.assertEqual([i["text"] for i in steering.take(sess)], ["also cc Sam"])
        self.assertFalse(steering.pending(sess))
        # close() hands back what arrived late and stays open for it...
        steering.add(sess, "late one")
        self.assertEqual([i["text"] for i in steering.close(sess)], ["late one"])
        self.assertTrue(steering.is_open(sess))
        # ...and closes once nothing is waiting.
        self.assertEqual(steering.close(sess), [])
        self.assertFalse(steering.add(sess, "after the end"))

    def test_bounded(self):
        sess = sessions.Session(name="q2")
        steering.start(sess)
        for i in range(steering.MAX_WAITING):
            self.assertTrue(steering.add(sess, f"m{i}"))
        self.assertFalse(steering.add(sess, "one too many"))
        self.assertFalse(steering.add(sess, "   "))


class TestTurn(unittest.TestCase):
    def run_turn(self, streams, during_tool=None, during_request=None, before=()):
        streams = list(streams)
        sent = []
        sess = sessions.Session(name="steertest")
        sess.messages.append({"role": "system", "content": "s"})
        sess.messages.extend(before)
        steering.start(sess)

        def fake_create(**kw):
            sent.append([dict(m) for m in kw["messages"]])
            if during_request and len(sent) == during_request[0]:
                steering.add(sess, during_request[1])
            return iter(streams.pop(0)), "test"

        def fake_run(name, args, **kw):
            if during_tool:
                steering.add(sess, during_tool)
            return "tool ok"

        with sessions.use(sess), \
                mock.patch.object(agent, "_create_completion", fake_create), \
                mock.patch.object(agent, "_run_tool", fake_run), \
                mock.patch.object(agent, "_jev_route", lambda *a, **k: None), \
                mock.patch.object(agent, "_follow_through", lambda *a, **k: None), \
                mock.patch.object(agent, "_refresh_volatile", lambda *a, **k: None), \
                mock.patch.object(agent, "_refresh_stale_context", lambda *a, **k: None), \
                mock.patch.object(agent, "_note_provider_failure", lambda *a, **k: None), \
                mock.patch.object(agent.advisor, "after_reply", lambda *a, **k: None), \
                mock.patch.object(agent.Classy, "classify", lambda *a, **k: (["Followup"], [1.0])):
            events = list(agent.agent_stream(user_input="write the report"))
        return events, sent, sess

    def test_a_message_sent_while_a_tool_runs_is_read_with_its_result(self):
        events, sent, sess = self.run_turn(
            [[chunk(calls=[call(0, "c1", "read_file", '{"filename": "a.txt"}')], finish="tool_calls")],
             [chunk("Done, and Sam is cc'd.", finish="stop")]],
            during_tool="also cc Sam")
        self.assertIn({"type": "steer", "text": "also cc Sam"}, events)
        # The second request has the tool's answer, then the new message.
        self.assertEqual(sent[1][-2]["role"], "tool")
        self.assertEqual(sent[1][-1]["role"], "user")
        self.assertEqual(sent[1][-1]["content"], "also cc Sam")
        self.assertIn("steered", agent._INTERNAL_MESSAGE_KEYS)    # stripped before it's sent
        saved = [m for m in sess.messages if m.get("steered")]
        self.assertEqual(len(saved), 1)
        self.assertEqual(sess.messages[-1]["content"], "Done, and Sam is cc'd.")

    def test_a_message_sent_while_the_last_reply_streams_carries_the_turn_on(self):
        events, sent, sess = self.run_turn(
            [[chunk(calls=[call(0, "c1", "read_file", '{"filename": "a.txt"}')], finish="tool_calls")],
             [chunk("Here's the report.", finish="stop")],
             [chunk("Made it shorter.", finish="stop")]],
            during_request=(2, "make it shorter"))
        self.assertEqual(len(sent), 3)
        self.assertEqual(sent[2][-1]["content"], "make it shorter")
        self.assertEqual(sess.messages[-1]["content"], "Made it shorter.")
        self.assertIn({"type": "steer", "text": "make it shorter"}, events)

    def test_a_reaction_waits_for_the_end_and_changes_nothing(self):
        react = "Reacted \U0001f44d to \u201cI'll check the calendar\u2026\u201d"
        for when in ({"during_tool": react}, {"during_request": (2, react)}):
            events, sent, sess = self.run_turn(
                [[chunk(calls=[call(0, "c1", "read_file", '{"filename": "a.txt"}')], finish="tool_calls")],
                 [chunk("Here's the report.", finish="stop")]], **when)
            self.assertEqual(len(sent), 2)                       # no reply of its own
            self.assertNotIn("steer", [e["type"] for e in events])
            self.assertFalse(any("Reacted" in str(m.get("content")) for r in sent for m in r))
            self.assertEqual(sess.messages[-1]["content"], "Here's the report.")
            self.assertEqual(steering.close(sess), [])           # kept, for the next message
            self.assertEqual(sess.messages[-1]["content"], react)
            self.assertTrue(sess.messages[-1]["steered"])
            self.assertFalse(steering.is_open(sess))

    def test_reactions_are_read_just_ahead_of_the_next_message(self):
        r = {"role": "user", "content": "Reacted \u2764\ufe0f to \u201cHi\u201d", "steered": True}
        old = [{"role": "system", "content": "s"}, {"role": "user", "content": "q"}, {"role": "assistant", "content": "Hi"}]
        new = {"role": "user", "content": "next"}
        self.assertEqual(steering.turn_start(old + [new]), 3)
        self.assertEqual(steering.turn_start(old + [r, r, new]), 3)
        self.assertEqual(steering.turn_start(old[:1] + [new]), 1)

    def test_the_model_is_sent_the_reaction_then_the_message(self):
        react = "Reacted \u2764\ufe0f to \u201cHi there\u201d"
        _, sent, _ = self.run_turn([[chunk("Done.", finish="stop")]], before=[
            {"role": "user", "content": "hi"}, {"role": "assistant", "content": "Hi there"},
            {"role": "user", "content": react, "steered": True}])
        said = [m["content"] for m in sent[0] if m["role"] == "user"]
        self.assertEqual(said[-2], react)
        self.assertTrue(said[-1].startswith("write the report"))

    def test_a_turn_that_answers_something_comes_with_it(self):
        draft = "Here's the email:\n\n**To:** dana@homes.test\n\nCould I see it?\n\nShould I send it?"
        old = [{"role": "system", "content": "s"}, {"role": "user", "content": "find a flat"},
               {"role": "assistant", "content": draft}, {"role": "user", "content": "what's the weather"},
               {"role": "assistant", "content": "", "tool_calls": [{"id": "1"}]},
               {"role": "tool", "content": "sun"}, {"role": "assistant", "content": "Sunny. Need a coat?"}]

        def got(*texts):
            turn = [{"role": "user", "content": t} for t in texts]
            return steering.answered(old + turn, len(old))
        self.assertEqual(got("Reacted \U0001f44d (yes) to \u201cHere's the email: To: dana@homes.test Could I see it? Should\u2026\u201d"), {1, 2})
        self.assertEqual(got("Reacted \U0001f44d (yes) to \u201cSunny. Need a coat?\u201d"), {3, 6})
        self.assertEqual(got("Reacted \U0001f44d to a message"), {3, 6})
        for yes in ("Yes", "yes please!", "ok, send it", "No thanks"):
            self.assertEqual(got(yes), {3, 6}, yes)
        self.assertEqual(got("Reacted \u2764\ufe0f to \u201cHere's the email:\u201d", "yes"), {1, 2, 3, 6})
        for other in ("Find me a plumber", "yes and what about Thursday", ""):
            self.assertEqual(got(other), set(), other)
        route = types.SimpleNamespace(messages=[])
        react = {"role": "user", "content": "Reacted \U0001f44d (yes) to \u201cHere's the email:\u201d"}
        self.assertEqual(agent._jev_picked(old + [react], len(old), route), [(1, "text"), (2, "text")])

    def test_what_counts_as_a_reaction(self):
        for text in ("Reacted \u2764\ufe0f to \u201cHi\u201d", "Reacted \U0001f44d to a message",
                     "Reacted \U0001f44d (yes) to \u201cWant me to?\u201d", "Reacted \U0001f44e (no) to \u201cWant me to?\u201d"):
            self.assertTrue(steering.is_reaction(text))
        for text in ("also cc Sam", "Reacted \U0001f44d (maybe) to \u201cHi\u201d", "Reacted badly to the news", "Reacted \U0001f44d to \u201cHi\u201d and stop please"):
            self.assertFalse(steering.is_reaction(text))

    def test_nothing_waiting_changes_nothing(self):
        events, sent, sess = self.run_turn([[chunk("Hi!", finish="stop")]])
        self.assertEqual(len(sent), 1)
        self.assertFalse([e for e in events if e.get("type") == "steer"])


class TestSideQuestions(unittest.TestCase):
    def test_recognised(self):
        self.assertTrue(side_questions.is_side_question("/btw what's the address?"))
        self.assertTrue(side_questions.is_side_question("/BTW x"))
        self.assertFalse(side_questions.is_side_question("/btwx"))
        self.assertFalse(side_questions.is_side_question("by the way"))
        self.assertEqual(side_questions.question_of("/btw  what time?"), "what time?")

    def test_answer_uses_the_conversation_and_no_tools(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        with open(os.path.join(d, "context.md"), "w") as f:
            f.write("Lives at 12 Oak St.")
        conv = [{"role": "system", "content": "big prompt"},
                {"role": "user", "content": "book the dentist"},
                {"role": "assistant", "content": None, "tool_calls": [
                    {"id": "c1", "function": {"name": "web_search", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "c1", "content": "Dr. Lee, 555-0100"}]
        seen = {}

        def fake_create(**kw):
            seen.update(kw)
            seen["bound"] = sessions.current()
            return iter([chunk("12 Oak St."), chunk(None)]), "test"

        live = sessions.Session(name="me")
        with sessions.use(live), mock.patch.object(agent, "_create_completion", fake_create):
            out = side_questions.answer("me", "what's my address?", conv, d, "Talon")
        self.assertEqual(out, {"answer": "12 Oak St."})
        self.assertIsNone(seen["tools"])
        self.assertIsNot(seen["bound"], live)                   # its own Session, not the turn's
        prompt = seen["messages"][1]["content"]
        self.assertIn("12 Oak St.", prompt)
        self.assertIn("Dr. Lee, 555-0100", prompt)
        self.assertNotIn("big prompt", prompt)
        self.assertIn("Talon", seen["messages"][0]["content"])

    def test_failure_is_an_error_not_an_exception(self):
        def boom(**kw):
            raise RuntimeError("all providers failed")
        with mock.patch.object(agent, "_create_completion", boom):
            out = side_questions.answer("me", "q", [], tempfile.gettempdir())
        self.assertIn("error", out)


class TestSkills(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d)

    def test_save_use_list_delete(self):
        self.assertEqual(skills.run(self.d, {"action": "list"}), "No skills saved yet.")
        self.assertEqual(skills.block(self.d), "")
        out = skills.run(self.d, {"action": "save", "name": "Weekly newsletter",
                                  "description": "Write and send the Friday newsletter",
                                  "steps": "1. Pull wins\n2. Draft\n3. Send"})
        self.assertIn("Saved", out)
        self.assertTrue(os.path.exists(os.path.join(self.d, "skills", "weekly-newsletter.md")))
        self.assertIn("Weekly newsletter: Write and send the Friday newsletter", skills.block(self.d))
        used = skills.run(self.d, {"action": "use", "name": "weekly NEWSLETTER"})
        self.assertIn("2. Draft", used)
        # a unique part of a name finds it too
        self.assertIn("1. Pull wins", skills.run(self.d, {"action": "use", "name": "newsletter"}))
        self.assertIn("Updated", skills.run(self.d, {"action": "save", "name": "Weekly Newsletter",
                                                      "steps": "1. New steps"}))
        self.assertIn("1. New steps", skills.run(self.d, {"action": "use", "name": "weekly newsletter"}))
        self.assertIn("No skill called", skills.run(self.d, {"action": "use", "name": "invoices"}))
        self.assertIn("Deleted", skills.run(self.d, {"action": "delete", "name": "weekly newsletter"}))
        self.assertEqual(skills.block(self.d), "")

    def test_refusals(self):
        self.assertIn("needs the skill's name", skills.run(self.d, {"action": "use"}))
        self.assertIn("give the steps", skills.run(self.d, {"action": "save", "name": "x"}))
        self.assertIn("letter or number", skills.run(self.d, {"action": "save", "name": "!!!", "steps": "s"}))
        self.assertIn("use, save, list or delete", skills.run(self.d, {"action": "fly", "name": "x"}))

    def test_a_hand_written_file_is_read(self):
        os.makedirs(os.path.join(self.d, "skills"))
        with open(os.path.join(self.d, "skills", "invoices.md"), "w") as f:
            f.write("Just the steps, no header.")
        self.assertIn("- invoices", skills.block(self.d))
        self.assertIn("Just the steps", skills.run(self.d, {"action": "use", "name": "invoices"}))

    def test_the_agent_can_call_it(self):
        sess = sessions.Session(name="sk", static_dir=os.path.join(self.d, ""))
        with sessions.use(sess):
            out = agent._run_tool("skill", {"action": "save", "name": "Invoices", "steps": "1. Bill"})
            self.assertIn("Saved", out)
            self.assertIn("Invoices", agent._skills_block())
        self.assertIn("skill", [t["function"]["name"] for t in agent.build_context_tools()])


if __name__ == "__main__":
    unittest.main()
