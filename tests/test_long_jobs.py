"""Long jobs: a turn of hundreds of steps, what the agent keeps of the pages it
went through, and the check on a reply that answers for a whole set
(src/agent.py, src/fast_browser.py, src/browser_server.py).

    python -m unittest tests.test_long_jobs
"""
import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src import agent, browser_server, fast_browser, jev, session  # noqa: E402
from tests.test_agent_stream import call, chunk  # noqa: E402

FINE = {"status": "done", "shares": {"done": 1.0}, "nudge": False}


def setUpModule():
    # Every request of a turn is scripted here: no last look (tests/test_last_look.py).
    env = mock.patch.dict(os.environ, {"FC_LAST_LOOK": "0"})
    env.start()
    unittest.addModuleCleanup(env.stop)


class Turns(unittest.TestCase):
    def turn(self, answer, wrappers=0, follow=None, limit=None, **more):
        """One turn; `answer(n)` is what the nth request streams back.
        (events, session, [how each request was made])."""
        made, seen = [], []

        tool = more.get("run") or (lambda *a, **k: "ok")

        def run(name, *a, **k):
            sess.note_tool_used(name)                    # what _run_tool does first
            return tool(name, *a, **k)

        def create(**kw):
            made.append(kw)
            return iter(answer(len(made))), "test"
        sess = session.Session(name="longtest")
        sess.messages.append({"role": "system", "content": "s"})
        patches = [mock.patch.object(agent, "_create_completion", create),
                   mock.patch.object(agent, "_run_tool", run),
                   mock.patch.object(agent, "_jev_route", lambda *a, **k: None),
                   mock.patch.object(agent, "_throttle_tool_call", lambda *a, **k: None),
                   mock.patch.object(agent, "_same_answer_again", lambda *a, **k: None),
                   mock.patch.object(agent, "_follow_through", lambda *a, **k: dict(follow) if follow else None),
                   mock.patch.object(agent, "_refresh_volatile", lambda *a, **k: None),
                   mock.patch.object(agent, "_refresh_stale_context", lambda *a, **k: None),
                   mock.patch.object(agent, "_note_provider_failure", lambda *a, **k: None),
                   mock.patch.object(agent.advisor, "can_call", lambda *a, **k: False),
                   mock.patch.object(agent.Classy, "classify", lambda *a, **k: (["Followup"], [1.0]))]
        if limit is not None:
            patches.append(mock.patch.object(agent, "TURN_STEP_LIMIT", limit))
        stream = agent.agent_stream
        for n in range(wrappers):
            def wrapped(*a, _inner=stream, _n=n, **kw):
                if not _n:
                    seen.append(sorted(kw))
                yield from _inner(*a, **kw)
            stream = wrapped
        patches.append(mock.patch.object(agent, "agent_stream", stream))
        with session.use(sess):
            for p in patches:
                p.start()
            try:
                events = list(agent.agent_stream(user_input="go through them all"))
            finally:
                for p in patches:
                    p.stop()
        return events, sess, made, seen


class TestManySteps(Turns):
    def steps(self, n):
        return lambda k: ([chunk(calls=[call(0, f"c{k}", "run_thing", "{}")]), chunk(finish="tool_calls")]
                          if k <= n else [chunk("All done.", finish="stop")])

    def test_hundreds_of_steps_under_a_hosts_wrappers(self):
        events, sess, made, seen = self.turn(self.steps(400), wrappers=12, limit=0)
        self.assertEqual(len(made), 401)
        self.assertEqual(sess.messages[-1]["content"], "All done.")
        self.assertEqual(sum(e["type"] == "tool_result" for e in events), 400)
        # Each step still passes through what a host wrapped around the loop.
        self.assertEqual(len(seen), 401)
        # Every call has its answer right after it.
        for i, m in enumerate(sess.messages):
            if m.get("tool_calls"):
                self.assertEqual(sess.messages[i + 1].get("tool_call_id"), m["tool_calls"][0]["id"])
        self.assertFalse(sess.turn_stepping)

    def test_a_turn_with_no_end_is_told_to_answer(self):
        def answer(k):
            return self.steps(10 ** 6)(k) if self.made_with_tools(k) else [chunk("Got to 5.", finish="stop")]
        self.made_with_tools = lambda k: k <= 5
        _events, sess, made, _seen = self.turn(answer, limit=5)
        self.assertEqual(len(made), 6)
        self.assertIsNone(made[-1]["tools"])
        self.assertIn("used all 5 of its steps", made[-1]["messages"][0]["content"])
        self.assertNotIn("used all", sess.messages[0]["content"])

    def test_the_next_turn_starts_afresh_after_one_is_dropped(self):
        sess = session.Session(name="dropped")
        with session.use(sess), mock.patch.object(agent, "agent_stream", lambda **kw: iter([1, 2, 3])):
            gen = agent._rest_of_turn(resume=True)
            next(gen)
            self.assertTrue(sess.turn_stepping)
            gen.close()
        self.assertFalse(sess.turn_stepping)


class TestWholeSet(Turns):
    def answers(self, k):
        return ([chunk(calls=[call(0, f"c{k}", "run_thing", "{}")]), chunk(finish="tool_calls")] if k <= 5
                else [chunk("Two are missing." if k == 6 else "Three are missing.", finish="stop")])

    def test_asked_once_to_go_down_the_set_again(self):
        events, sess, made, _ = self.turn(self.answers, follow={**FINE, "whole": 0.9})
        self.assertEqual(len(made), 7)
        self.assertEqual(sess.messages[-1]["content"], "Three are missing.")
        first = next(m for m in sess.messages if m.get("content") == "Two are missing.")
        self.assertTrue(first["follow"]["hidden"])
        self.assertTrue(any(e["type"] == "advisor" and e.get("hide") for e in events))

    def test_not_for_one_thing_or_a_question_only_they_can_answer(self):
        for follow in ({**FINE, "whole": 0.3}, {**FINE, "status": "needs_user", "whole": 0.9}):
            _e, sess, made, _ = self.turn(self.answers, follow=follow)
            self.assertEqual((len(made), sess.messages[-1]["content"]), (6, "Two are missing."))

    def test_not_after_a_no(self):
        _e, _s, made, _ = self.turn(self.answers, follow={**FINE, "whole": 0.9},
                                    run=lambda *a, **k: "The user said no.")
        self.assertEqual(len(made), 6)


    def test_no_paid_look_at_what_it_has_just_gone_over(self):
        sess = session.Session(name="over")
        with mock.patch.object(agent.advisor, "can_call", lambda *a: True), \
                mock.patch.object(agent.advisor, "_review", lambda *a, **k: {"verdict": "fine"}):
            look = lambda: agent.advisor.after_reply(sess, "u", [], "Three.", {**FINE, "advisor": True})  # noqa: E731
            self.assertTrue(look())
            agent.advisor.went_over(sess)
            self.assertIsNone(look())
            agent.advisor._turn(sess)["loop"] = True
            self.assertTrue(look())


class TestClosingQuestion(unittest.TestCase):
    def judged(self, reply):
        asked = []
        sess = types.SimpleNamespace(turn_route=None, turn_tool_names=[], turn_prefix="x", turn_follow_ups=0,
                                     turn_usage={}, messages=[{"role": "system", "content": "s"},
                                                              {"role": "user", "content": "find them"}])
        with mock.patch.object(agent, "_sess", lambda: sess), mock.patch.object(agent, "_tools_user", lambda: "u"), \
                mock.patch.object(agent.cancellation, "is_stopped", lambda: False), \
                mock.patch.object(agent.jev, "enabled", lambda: True), \
                mock.patch.object(agent.advisor, "can_call", lambda *a: False), \
                mock.patch.object(agent.jev, "follow_through",
                                  lambda r, a, text, review=False: asked.append(text) or dict(FINE)):
            agent._follow_through(reply)
        return asked

    def test_an_offer_at_the_end_is_left_out_of_what_is_judged(self):
        for offer in ("Want me to draft a message to them?", "Would you like me to book it or wait?"):
            self.assertEqual(self.judged("Two are missing. " + offer), ["Two are missing."])

    def test_any_other_question_is_judged_with_the_rest(self):
        self.assertEqual(self.judged("Which account is it on?"), ["Which account is it on?"])
        self.assertEqual(self.judged("Want me to go on?"), ["Want me to go on?"])


class TestPagesPassed(unittest.TestCase):
    LINK = {"kind": "link", "text": "2", "x": 1, "y": 2}

    def run_over(self, pages):
        pages = iter(pages)
        moves = [{"move": "click", "element": {**self.LINK, "text": str(n)}} for n in range(9)]
        with mock.patch.object(fast_browser.jev, "browser_step", side_effect=moves):
            return fast_browser.run("go through the pages", lambda args: dict(next(pages)), lambda *a: None,
                                    lambda: False, max_steps=3)[0]

    def page(self, n, words):
        return {"title": f"P{n}", "url": f"https://example.org/?page={n}", "elements": [self.LINK], "words": words}

    def test_each_pages_words_come_back(self):
        text = self.run_over([self.page(n, f"row {n}") for n in range(1, 5)])
        for n in range(1, 5):
            self.assertIn(f"page={n}]\nrow {n}", text)

    def test_what_was_read_is_said_first(self):
        """Its readers see only the start of a long report (src/advisor.py)."""
        text, n = fast_browser._page_words([("A", "https://a.example/1", "one"), ("B", "https://a.example/2", "two")])
        self.assertEqual(n, 2)
        self.assertIn("two", text)
        self.assertEqual(fast_browser._page_words([]), ("", 0))
        pages = [{"title": "P", "url": f"https://a.example/{i}", "words": f"text {i}",
                  "elements": [{"kind": "link", "text": "Next", "x": 1, "y": 2}]} for i in range(4)]
        turn = iter(pages)
        moves = [{"move": "click", "element": pages[0]["elements"][0]}, {"move": "unsure"}]
        with mock.patch.object(fast_browser.jev, "browser_step", side_effect=moves):
            out = fast_browser.run("read them", lambda args: dict(next(turn)), lambda *a: None, lambda: False)[0]
        self.assertRegex(out.split("\n")[0], r"Read \d pages? on the way")

    def test_what_there_was_no_room_for_is_named(self):
        with mock.patch.object(fast_browser, "REPORT_WORDS", 100):
            text = self.run_over([self.page(n, str(n) * 60) for n in range(1, 5)])
        self.assertIn("1" * 60, text)
        self.assertNotIn("2" * 60, text)
        self.assertIn("text not included (open them to read them): https://example.org/?page=2", text)


class TestSameAnswer(unittest.TestCase):
    def test_a_page_with_its_words_and_without_is_the_same_page(self):
        head = "Shop | https://example.org/"
        self.assertEqual(agent._answer_digest(head + "\n\nText in view:\nLamp | $9"), agent._answer_digest(head))


class TestQuestion(unittest.TestCase):
    def test_whole_is_asked_and_reported(self):
        with mock.patch.object(jev, "enabled", lambda: True), \
                mock.patch.object(jev, "ask", lambda state, qs: {
                    "status": {"choice": "done", "probabilities": {"done": 1}}, "whole": {"noul": 0.8}}
                    if "whole" in qs else None):
            self.assertEqual(jev.follow_through("which bills", [], "two")["whole"], 0.8)


class TestClip(unittest.TestCase):
    def test_says_when_there_was_more(self):
        self.assertEqual(browser_server.clip_words("short", 10), "short")
        self.assertIn("read_text has the rest", browser_server.clip_words("x" * 50, 10))


if __name__ == "__main__":
    unittest.main()
