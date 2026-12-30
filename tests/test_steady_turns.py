"""What one turn does to its own next step: the prompt stays the same once the
turn has begun, an edit already made says so, and the advisor is called for a
turn that's stuck, not for one that is getting past its problems.

Run from the repo root:  python -m unittest tests.test_steady_turns
"""
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


class Base(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        try:
            import src.advisor as advisor
            import src.agent as agent
            import src.jev as jev
            import src.session as sessions
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import FreeClaw: {e}")
        cls.agent, cls.advisor, cls.jev, cls.sessions = agent, advisor, jev, sessions

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.sess = self.sessions.Session("ann", static_dir=tmp.name + "/")
        self.write("context.md", "## About-user\n- Lives in Leeds\n\n## Preferences\n- Short answers\n")
        for where, what in (("_sess", lambda: self.sess), ("_tools_user", lambda: "ann")):
            p = mock.patch.object(self.agent, where, what)
            p.start()
            self.addCleanup(p.stop)

    def write(self, name, text):
        with open(self.sess.static_dir + name, "w", encoding="utf-8") as f:
            f.write(text)

    def run_tool(self, name, **args):
        return str(self.agent._run_tool(name, args))


class TestThePromptHoldsStill(Base):

    def stable(self, says="Be useful."):
        with mock.patch.object(self.agent, "_session_instructions", lambda sess: says):
            if not self.sess.messages:
                self.sess.messages.append({"role": "system", "content":
                                           says + self.agent._context_block() + self.agent._VOLATILE_HEADER + "now"})
            self.agent._refresh_volatile()
        return self.sess.messages[0]["content"].partition(self.agent._VOLATILE_HEADER)[0]

    def test_a_note_saved_midway_leaves_the_front_alone(self):
        # Instructions ending in a newline, as an app's paragraph may.
        first = self.stable("Be useful.\n")
        self.sess.pin_turn_prefix(1, [])
        self.run_tool("add_context", header="About-user", string="Has a green bike")
        self.assertEqual(self.stable("Be useful.\n"), first)
        self.assertIn("Has a green bike", self.sess.messages[0]["content"])      # in the live part instead
        self.agent._clear_turn_prefix()
        self.assertEqual(self.stable("Be useful.\n"), first)                     # nor does the next message read it again

    def test_new_instructions_wait_for_the_next_message(self):
        first = self.stable()
        self.sess.pin_turn_prefix(1, [])
        self.assertEqual(self.stable("Be brief."), first)
        self.agent._clear_turn_prefix()
        self.assertTrue(self.stable("Be brief.").startswith("Be brief."))


class TestAnEditMadeAlready(Base):

    def test_the_same_edit_again_is_told_it_is_done(self):
        self.run_tool("edit_file", filename="context.md", old_str="Lives in Leeds", new_str="Lives in York")
        again = self.run_tool("edit_file", filename="context.md", old_str="Lives in Leeds", new_str="Lives in York now")
        self.assertTrue(again.startswith("Already done"), again)
        self.assertIn("Lives in York", again)

    def test_any_file_and_a_part_of_the_old_text(self):
        self.write("list.txt", "buy milk and eggs\n")
        self.run_tool("edit_file", filename="list.txt", old_str="buy milk and eggs", new_str="buy bread")
        self.assertIn("buy bread", self.run_tool("edit_file", filename="list.txt", old_str="milk and eggs", new_str="x"))

    def test_text_that_never_was_there_is_still_not_found(self):
        self.run_tool("edit_file", filename="context.md", old_str="Lives in Leeds", new_str="Lives in York")
        self.assertTrue(self.run_tool("edit_file", filename="context.md", old_str="Has two dogs", new_str="x")
                        .startswith("String not found"))

    def test_the_next_turn_starts_over(self):
        self.run_tool("edit_file", filename="context.md", old_str="Lives in Leeds", new_str="Lives in York")
        self.sess.reset_tool_run()
        self.assertTrue(self.run_tool("edit_file", filename="context.md", old_str="Lives in Leeds", new_str="x")
                        .startswith("String not found"))

    def test_the_echo_of_a_saved_note_follows_its_correction(self):
        self.run_tool("add_context", header="About-user", string="Visit is pending")
        self.run_tool("edit_file", filename="context.md", old_str="Visit is pending", new_str="Visit is on May 3")
        live = self.agent._live_context_block()
        self.assertIn("Visit is on May 3", live)
        self.assertNotIn("pending", live)
        self.run_tool("edit_file", filename="context.md", old_str="- Visit is on May 3\n", new_str="")
        self.assertNotIn("Visit", self.agent._live_context_block())


class TestStuck(Base):

    def turn(self, results, says, jev_on=True):
        """(advisor calls, Jev's questions) over a turn whose steps gave `results`."""
        asked, questions, says = [], [], list(says)
        messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "do it"}]

        def stuck(turn):
            questions.append(turn)
            return says.pop(0) if says else False
        with mock.patch.dict(os.environ, {"FC_ADVISOR": "1"}), \
                mock.patch.object(self.jev, "enabled", lambda: jev_on), \
                mock.patch.object(self.jev, "stuck", stuck if jev_on else lambda t: None), \
                mock.patch.object(self.advisor, "call", lambda u, k, content, **kw: asked.append(content) or
                                  {"verdict": "fix", "advice": "x", "kind": k, "ms": 1}):
            for i, r in enumerate(results):
                messages.append({"role": "assistant", "tool_calls": [{"id": f"c{i}", "function": {"name": "run", "arguments": "{}"}}]})
                why = self.advisor.note_tool(self.sess, "run", r)
                if why:
                    self.advisor.mid_turn(self.sess, "ann", messages, why, latest=(f"c{i}", r))
                messages.append({"role": "tool", "tool_call_id": f"c{i}", "content": r})
            trouble = self.advisor.had_trouble(self.sess)
        return asked, questions, trouble

    def test_problems_it_is_getting_past_bring_nobody(self):
        asked, questions, trouble = self.turn(["Error: a", "Error: b", "Error: c", "Error: d"], [False, False])
        self.assertEqual((len(asked), len(questions), trouble), (0, 2, False))

    def test_the_failure_it_gets_stuck_at_does(self):
        asked, _, _ = self.turn(["Error: x"] * 6, [False, True, True])
        self.assertEqual(len(asked), 1)
        self.assertIn("keep ending the same way", asked[0])

    def test_a_long_turn_is_asked_about_now_and_then(self):
        asked, questions, _ = self.turn(["ok"] * 36, [False, True])
        self.assertEqual((len(asked), len(questions)), (1, 2))

    def test_a_busy_turn_going_the_long_way_is_told_early(self):
        asked, questions, _ = self.turn(["ok"] * 12, ["", "astray"])
        self.assertEqual((len(asked), len(questions)), (1, 3))
        self.assertIn("hasn't gone to the thing itself", asked[0])

    def test_advice_it_strays_from_is_said_again_without_another_look(self):
        messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "read the meter"}]
        calls, said = [], []
        verdicts = iter(["astray", "stuck", "", "astray"])
        with mock.patch.dict(os.environ, {"FC_ADVISOR": "1"}), \
                mock.patch.object(self.jev, "enabled", lambda: True), \
                mock.patch.object(self.jev, "stuck", lambda t: next(verdicts)), \
                mock.patch.object(self.advisor, "allowed", lambda u: True), \
                mock.patch.object(self.advisor, "call", lambda *a, **k: calls.append(a) or {
                    "verdict": "fix", "advice": "Read the meter itself.", "kind": "trouble", "ms": 1}):
            for n in range(1, 10):
                why = self.advisor.note_tool(self.sess, "run", "ok")
                out = why and self.advisor.mid_turn(self.sess, "ann", messages, why, latest=("c", "ok"))
                if out:
                    said.append((n, bool(out.get("again")), self.advisor.on_result(out)))
        self.assertEqual([x[:2] for x in said], [(5, False), (7, True)])
        self.assertEqual(len(calls), 1)
        self.assertIn(self.advisor.MID_TURN_PREFIX + "\nRead the meter itself.", said[0][2])   # what the apps look for
        self.assertNotIn(self.advisor.MID_TURN_PREFIX, said[1][2])                             # so it's shown once
        self.assertIn("Read the meter itself.", said[1][2])

    def test_slow_steps_bring_a_look_sooner(self):
        clock = [0.0]
        with mock.patch.dict(os.environ, {"FC_ADVISOR": "1"}), \
                mock.patch.object(self.jev, "enabled", lambda: True), \
                mock.patch.object(self.advisor.time, "monotonic", lambda: clock[0]):
            why = []
            for _ in range(5):
                why.append(self.advisor.note_tool(self.sess, "run", "ok"))
                clock[0] += 40
        look = self.advisor.LOOK
        self.assertEqual(why, [None, None, look, None, look])

    def test_an_early_look_with_no_answer_brings_nobody(self):
        messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "do it"}]
        with mock.patch.dict(os.environ, {"FC_ADVISOR": "1"}), \
                mock.patch.object(self.jev, "enabled", lambda: True), \
                mock.patch.object(self.jev, "stuck", lambda t: None), \
                mock.patch.object(self.advisor, "call", side_effect=AssertionError("called")):
            why = [self.advisor.note_tool(self.sess, "run", "ok") for _ in range(5)]
            self.assertEqual(why[:4], [None] * 4)
            self.assertIsNone(self.advisor.mid_turn(self.sess, "ann", messages, why[4], latest=("c", "ok")))

    def test_what_jev_reads_and_says_about_a_turn_under_way(self):
        seen = []

        def says(stuck, long_way, there, direct=None, hunting=None):
            answers = {"stuck": stuck, "long_way": long_way, "there": there, "direct": direct, "hunting": hunting}
            return lambda state, questions, **k: seen.append(state) or {
                k: {"noul": v} for k, v in answers.items() if v is not None}
        with mock.patch.object(self.jev, "enabled", lambda: True):
            for scores, want in (((0.9, 0.9, 0.1), "stuck"), ((0.1, 0.9, 0.1), "astray"),
                                 ((0.1, 0.9, 0.9), ""), ((0.1, 0.5, 0.1), ""),
                                 # at the right computer, hunting there for word of the thing
                                 ((0.1, 0.6, 0.9, 0.2, 0.9), "astray"),
                                 ((0.1, 0.6, 0.9, 0.9, 0.9), ""),     # it has touched the thing
                                 ((0.1, 0.3, 0.9, 0.2, 0.9), ""),     # searching is the job
                                 ((0.1, 0.6, 0.9, 0.2, 0.3), "")):
                with mock.patch.object(self.jev, "ask", says(*scores)):
                    self.assertEqual(self.jev.stuck("REQUEST:\nfind the key\n" + "x" * 30000 + " the newest step"), want)
            with mock.patch.object(self.jev, "ask", lambda *a, **k: None):
                self.assertIsNone(self.jev.stuck("x"))
        self.assertIn("find the key", seen[0])
        self.assertIn("the newest step", seen[0])
        self.assertLess(len(seen[0]), self.jev.STUCK_CLIP + 10)

    def test_the_reply_check_reads_what_was_run_whatever_the_tool_calls_it(self):
        def step(name, args):
            return {"role": "assistant", "tool_calls": [{"id": "a", "function": {"name": name, "arguments": args}}]}
        for args, want in (('{"cmd": "ls /srv"}', "ls /srv"), ('{"command": "ls /srv"}', "ls /srv"),
                           ('{"input": "*** Begin Patch"}', "*** Begin Patch"), ('{"n": 3, "q": "tea"}', "tea"),
                           ("[]", "run()"), ("{", "run()")):
            lines, _ = self.agent._turn_actions([{"role": "system", "content": "s"}, {"role": "user", "content": "go"},
                                                 step("run", args)])
            self.assertIn(want, lines[0])

    def test_a_reply_that_comes_back_without_it_counts_as_giving_up(self):
        def said(empty, status="cant", **shares):
            return self.advisor.gave_up({"status": status, "shares": shares, "empty": empty})
        self.assertTrue(said(0.99, cant=0.5, partway=0.35))
        self.assertTrue(said(0.99, status="done", done=0.6, partway=0.3))     # honest, and still without it
        self.assertTrue(said(0.1, cant=0.8))
        self.assertFalse(said(0.1, status="done", done=0.9))
        self.assertFalse(said(0.99, status="needs_user", needs_user=0.9))     # it's asking them
        asks = {"status": "needs_user", "shares": {"needs_user": 0.9}}
        self.assertTrue(self.advisor.gave_up({**asks, "empty": 0.99, "own": 0.6}))    # for what it could get itself
        self.assertFalse(self.advisor.gave_up({**asks, "empty": 0.1, "own": 0.9}))    # an offer, or a next step
        self.assertFalse(self.advisor.gave_up(None))

    def give_up(self, result):
        """The advisor's look at a turn that gave up after `result`."""
        looks = []
        real, self.advisor.call = self.advisor.call, lambda user, kind, content, system=None, **k: (
            looks.append((content, system)) or {"verdict": "fine", "advice": "", "ms": 1, "kind": kind})
        can, self.advisor.can_call = self.advisor.can_call, lambda *a: True
        try:
            messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "find it"},
                        {"role": "assistant", "content": None, "tool_calls": [
                            {"id": "a", "function": {"name": "run", "arguments": "{}"}}]},
                        {"role": "tool", "tool_call_id": "a", "content": result}]
            sess = type("S", (), {"messages": messages, "turn_tool_names": ["run"]})()
            self.advisor.after_reply(sess, "u", messages, "It came back empty.",
                                     {"status": "done", "shares": {"done": 0.6}, "empty": 0.99, "advisor": False})
        finally:
            self.advisor.call, self.advisor.can_call = real, can
        return looks

    def test_giving_up_is_asked_what_is_left_to_try(self):
        (content, system), = self.give_up("exit 0\n[]")
        self.assertIs(system, self.advisor.GIVE_UP_PROMPT)
        self.assertIn("It came back empty.", content)

    def test_a_no_from_the_person_is_never_pushed_past(self):
        self.assertEqual(self.give_up("This was NOT done: the user said no to this approval."), [])

    def test_a_date_mentioned_gets_an_offer_not_a_reminder(self):
        with open(self.advisor.__file__.replace("advisor.py", "agent.py"), encoding="utf-8") as f:
            text = " ".join(f.read().split())
        self.assertIn("Don't schedule a reminder they didn't ask for", text)
        self.assertNotIn("add_ping a reminder early enough", text)

    def test_without_jev_the_count_decides(self):
        asked, _, _ = self.turn(["Error: x"] * 5, [], jev_on=False)
        self.assertEqual(len(asked), 1)


if __name__ == "__main__":
    unittest.main()
