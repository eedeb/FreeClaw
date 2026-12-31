"""One question at a time (src/one_at_a_time.py): which requests are taken apart,
what the agent is asked and in what order, what the person sees, and that a
question list that can't be had never costs them their answer.

Run from the repo root:  python -m unittest discover -s tests
"""
import json
import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_advisor import Base, answer, tool_step          # noqa: E402

TWO = json.dumps({"questions": [{"ask": "Which orders in a.csv have no payment in b.csv?", "short": "unpaid orders"},
                                {"ask": "Which rates in a.csv differ from rules.txt?", "short": "wrong rates"}]})


class OneAtATime(Base):

    def setUp(self):
        super().setUp()
        import src.jev as jev
        import src.last_look as last_look
        import src.one_at_a_time as one
        self.one, self.look, self.jev = one, last_look, jev
        p = mock.patch.dict(os.environ, {one.ENV: "1"})
        p.start()
        self.addCleanup(p.stop)

    def turn(self, streams, listed=TWO, broad=0.99, **kw):
        """A turn Jev called `broad`; `listed` is what the question request answers."""
        self.asked = []

        def ask(sess, text, pics, hard, system=None):
            self.asked.append((text, system))
            if isinstance(listed, Exception):
                raise listed
            return listed
        route = types.SimpleNamespace(broad=broad)
        real = self.agent._pin_turn_prefix

        def pin(*a, **k):
            real(*a, **k)
            sess = self.agent._sess()
            note = self.one.begin(sess, route) if not self.one.state(sess) else None
            if note:
                sess.messages.append({"role": "user", "content": note, "auto": True, "auto_kind": self.one.KIND, "ts": "x"})
        with mock.patch.object(self.look, "_ask", ask), mock.patch.object(self.agent, "_pin_turn_prefix", pin):
            return self.run_turn(streams, **kw)

    def said(self, events):
        return "".join(e.get("text", "") for e in events if e.get("type") == "token")

    def test_each_question_alone_then_one_answer(self):
        events, sent, _, msgs = self.turn([
            tool_step(1), answer("a.csv: orders. b.csv: payments."),
            tool_step(2), answer("Order 7 has no payment, $40."),
            tool_step(3), answer("Order 9 is $5 under."),
            answer("You're owed $40 for order 7, and order 9 was $5 under.")])
        self.assertEqual(self.said(events), "You're owed $40 for order 7, and order 9 was $5 under.")
        notes = [m["content"] for m in msgs if m.get("auto_kind") == self.one.KIND]
        self.assertEqual(len(notes), 4)
        self.assertIn("Question 1 of 2: Which orders", notes[1])
        self.assertNotIn("Which rates", notes[1])
        self.assertIn("Question 2 of 2: Which rates", notes[2])
        self.assertIn("What they asked: do it", notes[3])
        titles = [e["advice"] for e in events if e.get("kind") == self.one.KIND]
        self.assertEqual(titles, ["1 of 2: unpaid orders", "2 of 2: wrong rates", "Putting it together"])
        parts = [m["follow"]["part"] for m in msgs if (m.get("follow") or {}).get("part")]
        self.assertEqual(parts, ["What there is to go through", "unpaid orders", "wrong rates"])
        self.assertTrue(all(m["follow"]["hidden"] for m in msgs if (m.get("follow") or {}).get("part")))

    def test_the_question_request_sees_what_was_opened(self):
        self.turn([tool_step(1), answer("a.csv: orders."), answer("a"), answer("b"), answer("done")],
                  results=["order,amount\n7,40"])
        text, system = self.asked[0]
        self.assertIn("7,40", text)
        self.assertIn("a.csv: orders.", text)
        self.assertEqual(system, self.one.QUESTIONS_PROMPT)

    def test_any_other_request_goes_as_it_did(self):
        for broad in (0.8, None):
            events, sent, _, msgs = self.turn([tool_step(1), answer("It's 4.")], broad=broad)
            self.assertEqual(self.said(events), "It's 4.")
            self.assertEqual(self.asked, [])
            self.assertEqual(len(sent), 2)

    def test_off(self):
        with mock.patch.dict(os.environ, {self.one.ENV: "0"}):
            _, sent, _, _ = self.turn([answer("It's 4.")])
        self.assertEqual(len(sent), 1)
        with mock.patch.object(self.one, "allowed", lambda sess: False):       # the host says no
            _, sent, _, _ = self.turn([answer("It's 4.")])
        self.assertEqual(len(sent), 1)

    def test_no_questions_still_answers(self):
        for listed in ('{"questions": []}', "I can't say", RuntimeError("down")):
            events, _, _, msgs = self.turn([answer("No files were sent."), answer("Send me your records.")], listed=listed)
            self.assertEqual(self.said(events), "Send me your records.")

    def test_a_long_turn_answers_and_says_what_was_not_checked(self):
        with mock.patch.object(self.one, "steps_most", lambda sess: 2):
            events, _, _, msgs = self.turn([tool_step(1), answer("There."), answer("What I have.")])
        self.assertEqual(self.said(events), "What I have.")
        last = [m["content"] for m in msgs if m.get("auto_kind") == self.one.KIND][-1]
        self.assertIn("Not looked at: Which orders", last)

    def test_the_last_look_holds_the_answer_against_what_was_found(self):
        sess = self.sessions.Session(name="x")
        sess.messages += [{"role": "system", "content": "s"}, {"role": "user", "content": "find what's wrong"}]
        self.assertEqual(self.one.found(sess), "")
        sess._one_at_a_time = (sess.turn_tool_names, {"at": "answering", "answers": ["Order 7, $40."],
                                                      "questions": [{"ask": "Which are unpaid?", "short": "unpaid"}]})
        with self.sessions.use(sess):
            text, _, _ = self.look.brief(sess, sess.messages, "Nothing is wrong.")
        self.assertIn("Q: Which are unpaid?\nA: Order 7, $40.", text)
        self.assertTrue(self.one.split(sess))
        sess.reset_tool_run()                                # the next message starts without it
        self.assertFalse(self.one.split(sess))

    def test_reading_the_list(self):
        p = self.one.parse
        self.assertEqual(p('```json\n{"questions": ["Which are late?"]}\n```'), [{"ask": "Which are late?", "short": "Which are late?"}])
        self.assertEqual(len(p(json.dumps({"questions": [{"ask": f"q{i}"} for i in range(30)]}))), self.one.MOST)
        self.assertIsNone(p("nothing"))
        self.assertIsNone(p('{"questions": 3}'))

    def test_jev_is_asked_and_its_answer_reaches_the_route(self):
        q = self.jev._questions([], [], [])
        self.assertIn("broad", q)
        with mock.patch.object(self.jev, "api_key", lambda: "k"), \
                mock.patch.object(self.jev, "ask", lambda *a, **k: {"tag": {"choice": "Files"}, "broad": {"noul": 0.97}}):
            self.assertEqual(self.jev.route("what's wrong here", [{"role": "system", "content": ""}], 1, [], []).broad, 0.97)


if __name__ == "__main__":
    unittest.main()
