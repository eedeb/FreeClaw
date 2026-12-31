"""The advisor (src/advisor.py): when it's called in, what it sees, how its
advice reaches the agent, and what keeps it cheap.

Run from the repo root:  python -m unittest discover -s tests
"""

import json
import os
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def chunk(content=None, calls=None, finish=None, usage=None):
    delta = types.SimpleNamespace(content=content, tool_calls=calls, reasoning=None,
                                  reasoning_content=None)
    return types.SimpleNamespace(usage=usage, reasoning_items=None,
                                 choices=[types.SimpleNamespace(delta=delta, finish_reason=finish)])


def call(index, call_id, name, arguments):
    return types.SimpleNamespace(index=index, id=call_id,
                                 function=types.SimpleNamespace(name=name, arguments=arguments))


def tool_step(i, name=None, args=None):
    # Alternating tools, so FreeClaw's repeat guard has nothing to hold back.
    name = name or ("read_file" if i % 2 else "list_files")
    args = args or json.dumps({"filename": f"x{i}.txt"})
    return [chunk(calls=[call(0, f"c{i}", name, args)], finish="tool_calls")]


def answer(text="done"):
    return [chunk(content=text, finish="stop")]


class Base(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        try:
            import src.advisor as advisor
            import src.agent as agent
            import src.session as sessions
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import FreeClaw: {e}")
        cls.agent, cls.sessions, cls.advisor = agent, sessions, advisor

    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"FC_ADVISOR": "1", "FC_LAST_LOOK": "0"})
        self.env.start()
        self.addCleanup(self.env.stop)

    def run_turn(self, streams, results=None, follow=None, verdicts=(), allowed=True):
        """One turn against `streams` (one per agent request). `results` gives
        each tool call's result in order; `verdicts` what the advisor answers.
        Returns (events, requests the agent sent, advisor calls, messages)."""
        agent, advisor = self.agent, self.advisor
        streams, results, verdicts = list(streams), list(results or []), list(verdicts)
        sent, asked = [], []

        def fake_create(**kw):
            sent.append(kw)
            return streams.pop(0), "test"

        def fake_run(name, args, **kw):
            return results.pop(0) if results else "ok"

        def fake_call(user, kind, content, **kw):
            asked.append((kind, content))
            v = verdicts.pop(0) if verdicts else {"verdict": "fine", "advice": ""}
            return {**v, "ms": 1, "kind": kind}

        sess = self.sessions.Session(name="advisortest")
        sess.static_dir = tempfile.mkdtemp() + "/files/"
        sess.messages.append({"role": "system", "content": "s"})
        with self.sessions.use(sess), \
                mock.patch.object(agent, "_create_completion", fake_create), \
                mock.patch.object(agent, "_run_tool", fake_run), \
                mock.patch.object(agent, "_jev_route", lambda *a, **k: None), \
                mock.patch.object(agent, "_follow_through",
                                  lambda *a, **k: (follow.pop(0) if follow else None)
                                  if isinstance(follow, list) else follow), \
                mock.patch.object(agent, "_refresh_volatile", lambda *a, **k: None), \
                mock.patch.object(agent, "_refresh_stale_context", lambda *a, **k: None), \
                mock.patch.object(agent, "_note_provider_failure", lambda *a, **k: None), \
                mock.patch.object(advisor, "call", fake_call), \
                mock.patch.object(advisor, "allowed", lambda user: allowed), \
                mock.patch.object(agent.Classy, "classify", lambda *a, **k: (["Followup"], [1.0])):
            events = list(agent.agent_stream(user_input="do it"))
        return events, sent, asked, sess.messages


class TestTriggers(Base):

    def test_a_quiet_turn_never_calls_it(self):
        _, _, asked, _ = self.run_turn([tool_step(1), tool_step(2), answer()])
        self.assertEqual(asked, [])

    def test_third_failure_brings_advice_onto_that_result(self):
        fix = {"verdict": "fix", "advice": "Use list_files to find the right name."}
        events, sent, asked, msgs = self.run_turn(
            [tool_step(1), tool_step(2), tool_step(3), answer()],
            results=["Error: not found", "Error: not found", "Error: not found"],
            verdicts=[fix])
        self.assertEqual([k for k, _ in asked], ["trouble"])
        self.assertIn("3 tool steps failed", asked[0][1])
        third = [m for m in msgs if m.get("role") == "tool"][2]["content"]
        self.assertIn(self.advisor.MID_TURN_PREFIX, third)
        self.assertIn("list_files", third)
        self.assertTrue(any(e.get("type") == "advisor" for e in events))
        # The agent's next request carries it.
        self.assertIn("list_files", json.dumps(sent[-1]["messages"]))

    def test_fine_mid_turn_adds_nothing(self):
        _, _, asked, msgs = self.run_turn(
            [tool_step(1), tool_step(2), tool_step(3), answer()],
            results=["Error: x", "Error: x", "Error: x"])
        self.assertEqual(len(asked), 1)
        self.assertNotIn(self.advisor.MID_TURN_PREFIX, json.dumps(msgs))

    def test_a_refusal_by_the_person_is_not_a_failure(self):
        no = "This was NOT done (Gmail: send email): the user said no."
        _, _, asked, _ = self.run_turn([tool_step(1), tool_step(2), tool_step(3), answer()],
                                       results=[no, no, no])
        self.assertEqual(asked, [])

    def test_reply_check_flag_resumes_the_turn_with_the_note(self):
        fix = {"verdict": "fix", "advice": "Tell them the email was not sent."}
        events, sent, asked, msgs = self.run_turn(
            [answer("Sent it!"), answer("Sorry, it wasn't sent.")],
            follow={"nudge": False, "advisor": True}, verdicts=[fix])
        self.assertEqual([k for k, _ in asked], ["reply"])
        self.assertIn("Sent it!", asked[0][1])
        notes = [m for m in msgs if m.get("auto_kind") == "advisor"]
        self.assertEqual(len(notes), 1)
        self.assertTrue(notes[0]["content"].startswith(self.advisor.NOTE_PREFIX))
        # A plain true, so apps that read "auto" as a boolean still load the chat.
        self.assertIs(notes[0]["auto"], True)
        self.assertEqual(len(sent), 2)
        self.assertTrue(any(e.get("type") == "advisor" and e.get("resume") for e in events))

    def test_only_once_a_turn(self):
        fix = {"verdict": "fix", "advice": "Do it again properly."}
        _, sent, asked, _ = self.run_turn(
            [answer("a"), answer("b")],
            follow={"nudge": False, "advisor": True}, verdicts=[fix, fix])
        self.assertEqual(len(asked), 1)
        self.assertEqual(len(sent), 2)

    def test_a_sure_give_up_calls_it_with_the_tools_it_had(self):
        fix = {"verdict": "fix", "advice": "save_from_link the video, then upload it."}
        events, sent, asked, msgs = self.run_turn(
            [answer("I can't upload that."), answer("Uploaded.")],
            follow={"nudge": False, "status": "cant", "shares": {"cant": 0.9}, "advisor": False},
            verdicts=[fix])
        self.assertEqual([k for k, _ in asked], ["reply"])
        self.assertIn("I can't upload that.", asked[0][1])
        self.assertIn("TOOLS IT HAD:", asked[0][1])
        self.assertIn("- read_file:", asked[0][1])
        self.assertNotIn("- ask_advisor:", asked[0][1])
        self.assertEqual(len(sent), 2)

    def test_the_tools_are_left_out_unless_another_may_be_the_way_out(self):
        _, _, asked, _ = self.run_turn([answer("Sent it!")], follow={"nudge": False, "advisor": True},
                                       verdicts=[{"verdict": "fine", "advice": ""}])
        self.assertNotIn("TOOLS IT HAD:", asked[0][1])

    def test_the_digest_has_the_step_that_just_ended_and_says_what_it_cut(self):
        call = lambda n: {"role": "assistant", "content": None, "tool_calls": [  # noqa: E731
            {"id": f"c{n}", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]}
        msgs = [{"role": "system", "content": ""}, {"role": "user", "content": "look"}]
        for n in range(6):
            msgs += [call(n), {"role": "tool", "tool_call_id": f"c{n}", "content": str(n) * 2000}]
        msgs.append(call(6))
        text = self.advisor.digest(msgs, latest=("c6", "Error: it is locked"))
        self.assertIn("-> Error: it is locked", text)
        self.assertNotIn("not started yet", text)
        self.assertIn("0" * 300 + "… [cut: 1700 more characters]", text)
        self.assertIn("5" * 900 + "… [cut: 1100 more characters]", text)

    def test_a_fix_without_a_problem_is_fine(self):
        got = self.advisor.parse('{"verdict": "fix", "problem": "none", "advice": "No correction needed."}')
        self.assertEqual(got["verdict"], "fine")
        got = self.advisor.parse('{"verdict": "fix", "problem": "wrong", "advice": "Say it failed."}')
        self.assertEqual(got["verdict"], "fix")

    def test_a_second_look_sends_the_same_tools(self):
        import src.responses_api as ra
        sent = []

        def fake(messages, tools, offered=None):
            sent.append(ra.build_request({"model": "m", "messages": messages, "tools": tools,
                                          ra.TOOL_UNIVERSE_KEY: offered}))
            calls = [{"id": "c", "type": "function", "function": {"name": "read_memory", "arguments": "{}"}}]
            return ("", calls, None, None) if tools else ('{"verdict": "fine", "advice": ""}', [], None, None)
        with mock.patch.object(self.advisor, "_request", fake), \
                mock.patch.object(self.advisor, "_run_advisor_tool", lambda *a: "x"):
            self.assertEqual(self.advisor.call("u", "reply", "digest")["verdict"], "fine")
        self.assertEqual(sent[0]["tools"], sent[1]["tools"])
        self.assertEqual(sent[1]["tool_choice"], "none")

    def test_an_unsure_give_up_or_a_question_back_does_not(self):
        for follow in ({"nudge": False, "status": "cant", "shares": {"cant": 0.5}},
                       {"nudge": False, "status": "needs_user", "shares": {"needs_user": 0.9}}):
            _, _, asked, _ = self.run_turn([answer("Hmm.")], follow=follow)
            self.assertEqual(asked, [])

    def test_tool_lines_and_describe_tool(self):
        advisor = self.advisor
        sess = self.sessions.Session(name="advisortools")
        long = {"type": "function", "function": {"name": "upload", "description": "Uploads. " + "x" * 500
                                                 + " Put {local_file} in a file field.",
                                                 "parameters": {"properties": {"file": {}}}}}
        sess.turn_prefix = {"tools": [long, advisor.ask_tool()]}
        sess.turn_withheld = {"search": ("search", [{"type": "function", "name": "web_search",
                                                     "description": "Searches the web."}])}
        lines = advisor.tool_lines(sess)
        self.assertTrue(lines[0].startswith("- upload: Uploads."))
        self.assertLess(len(lines[0]), advisor.TOOL_LINE_CLIP + 20)
        self.assertIn("load_tools", lines[1])
        self.assertEqual(lines[2], "- web_search: Searches the web.")
        self.assertFalse(any("ask_advisor" in x for x in lines))
        full = advisor.describe_tool(sess, "upload")
        self.assertIn("local_file", full)
        self.assertIn('"file"', full)
        self.assertIn("loadable", advisor.describe_tool(sess, "web_search"))
        self.assertIn("no tool named", advisor.describe_tool(sess, "nope"))

    def test_checkup_message_is_marked_after_its_turn(self):
        advisor = self.advisor
        msg = advisor.CHECKUP_PREFIX + " fix it"
        msgs = [{"role": "user", "content": "hi"}, {"role": "user", "content": msg},
                {"role": "assistant", "content": "Fixed."}]
        self.assertTrue(advisor.mark_checkup(msgs, msg))
        self.assertIs(msgs[1]["auto"], True)
        self.assertEqual(msgs[1]["auto_kind"], "advisor_checkup")
        self.assertNotIn("auto", msgs[0])

    def test_reply_after_unseen_trouble_without_jev(self):
        _, _, asked, _ = self.run_turn(
            [tool_step(i) for i in range(1, 26)] + [answer()])
        self.assertEqual([k for k, _ in asked], ["trouble"])

    def test_off_means_nothing(self):
        with mock.patch.dict(os.environ, {"FC_ADVISOR": ""}):
            _, sent, asked, _ = self.run_turn(
                [tool_step(1), tool_step(2), tool_step(3), answer()],
                results=["Error: x"] * 3, follow={"nudge": False, "advisor": True})
        self.assertEqual(asked, [])

    def test_not_allowed_means_nothing(self):
        _, _, asked, _ = self.run_turn(
            [tool_step(1), tool_step(2), tool_step(3), answer()],
            results=["Error: x"] * 3, follow={"nudge": False, "advisor": True}, allowed=False)
        self.assertEqual(asked, [])

    def test_follow_through_nudge_goes_first(self):
        fix = {"verdict": "fix", "advice": "x"}
        _, sent, asked, msgs = self.run_turn(
            [answer("half"), answer("all")],
            follow=[{"nudge": True, "advisor": True}, {"nudge": False, "advisor": False}],
            verdicts=[fix])
        # The nudge resumed the turn first; the advisor wasn't also called on
        # the reply the nudge replaced.
        self.assertTrue(any(m.get("auto") is True for m in msgs))
        self.assertEqual(asked, [])
        self.assertEqual(len(sent), 2)


    def test_a_loop_the_guard_keeps_holding_back(self):
        # (not add_context: src/turn_tools.py lets different notes through the
        # same-tool run and bounds them per turn instead)
        same = lambda i: tool_step(i, name="search_history", args=json.dumps({"query": f"n{i}"}))
        _, _, asked, _ = self.run_turn([same(i) for i in range(1, 8)] + [answer()])
        self.assertEqual([k for k, _ in asked], ["trouble"])
        self.assertIn("repeating", asked[0][1])

    def test_one_hold_back_alone_is_not_trouble(self):
        same = lambda i: tool_step(i, name="search_history", args=json.dumps({"query": f"n{i}"}))
        _, _, asked, _ = self.run_turn([same(1), same(2), same(3), answer()])
        self.assertEqual(asked, [])


class TestCheckedFirst(Base):
    """A reply after tool use waits for its check, so a person sees one answer."""

    FIX = {"verdict": "fix", "advice": "Look at January too."}
    FLAG = {"nudge": False, "advisor": True}

    def turn(self, streams, say="do it", jev_on=True, **kw):
        with mock.patch.object(self.agent.jev, "enabled", lambda: jev_on), \
                mock.patch.object(self.agent, "_jev_note_server_usage", lambda *a, **k: None):
            return self.run_turn(streams, **kw) if say == "do it" else self.run_said(say, streams, **kw)

    def run_said(self, say, streams, **kw):
        stream = self.agent.agent_stream
        with mock.patch.object(self.agent, "agent_stream",
                               lambda *a, **k: stream(*a, **({**k, "user_input": say} if k.get("user_input") else k))):
            return self.run_turn(streams, **kw)

    @staticmethod
    def shown(events):
        return "".join(e["text"] for e in events if e.get("type") == "token")

    @staticmethod
    def kinds(events, *want):
        return [e["type"] for e in events if e.get("type") in want]

    def test_only_the_second_answer_is_shown(self):
        events, sent, _, msgs = self.turn([tool_step(1), answer("Draft."), answer("Final.")],
                                          follow=[dict(self.FLAG), None], verdicts=[self.FIX])
        self.assertEqual(self.shown(events), "Final.")
        self.assertEqual(self.kinds(events, "checking", "advisor", "token"), ["checking", "advisor", "token"])
        event = next(e for e in events if e["type"] == "advisor")
        self.assertTrue(event["hide"])
        self.assertEqual(event["draft"], "Draft.")
        draft = next(m for m in msgs if m.get("content") == "Draft.")
        self.assertTrue(draft["follow"]["hidden"])
        self.assertIn(self.advisor.REDO_NOTE, next(m for m in msgs if m.get("auto_kind") == "advisor")["content"])

    def test_a_fine_reply_is_shown_whole_after_its_check(self):
        for follow in (dict(self.FLAG), {"nudge": False}, None):
            events, sent, _, msgs = self.turn(
                [tool_step(1), [chunk(content="All "), chunk(content="good. Want me to do more?", finish="stop")]],
                follow=follow)
            self.assertEqual(self.shown(events), "All good. Want me to do more?")
            self.assertEqual(self.kinds(events, "checking", "token"), ["checking", "token"])
            self.assertFalse((msgs[-1].get("follow") or {}).get("hidden"))

    def test_an_update_beside_a_tool_call_does_not_wait_for_a_check(self):
        update = [chunk(content="Now the calendar."),
                  chunk(calls=[call(0, "c2", "list_files", "{}")], finish="tool_calls")]
        events, *_ = self.turn([tool_step(1), update, answer("Done.")])
        order = self.kinds(events, "token", "tool_call", "checking")
        self.assertEqual(order, ["tool_call", "token", "tool_call", "checking", "token"])

    def test_no_tools_streams_as_written_and_is_replaced(self):
        words = [chunk(content="One "), chunk(content="two three four five six seven.", finish="stop")]
        events, *_ = self.turn([words, answer("Better.")], follow=[dict(self.FLAG), None], verdicts=[self.FIX])
        self.assertEqual(self.kinds(events, "checking"), [])
        at = [e["type"] for e in events].index("advisor")
        self.assertIn("seven", self.shown(events[:at]))
        self.assertTrue(events[at]["hide"])
        self.assertEqual(self.shown(events[at:]), "Better.")

    def test_no_second_answer_brings_the_draft_back(self):
        events, _, _, msgs = self.turn([tool_step(1), answer("Draft."), answer("")],
                                       follow=[dict(self.FLAG), None], verdicts=[self.FIX])
        self.assertEqual(self.shown(events), "Draft.")
        self.assertFalse(next(m for m in msgs if m.get("content") == "Draft.")["follow"].get("hidden"))

    def test_an_error_on_the_second_answer_keeps_the_draft_in_the_chat(self):
        def broken():
            raise RuntimeError("down")
            yield
        messages = []
        real = self.sessions.Session

        def session(*a, **k):
            s = real(*a, **k)
            messages.append(s.messages)
            return s
        with mock.patch.object(self.sessions, "Session", session):
            try:
                self.turn([tool_step(1), answer("Draft."), broken(), broken(), broken(), broken()],
                          follow=[dict(self.FLAG), None], verdicts=[self.FIX])
            except Exception:                                # noqa: BLE001 - how it fails isn't the point
                pass
        self.assertFalse(next(m for m in messages[0] if m.get("content") == "Draft.")["follow"].get("hidden"))

    def test_an_unfinished_reply_is_shown_before_it_carries_on(self):
        events, *_ = self.turn([tool_step(1), answer("Half."), answer("Rest.")],
                               follow=[{"nudge": True}, None])
        self.assertEqual([e.get("text") or e["type"] for e in events if e["type"] in ("token", "follow_through")],
                         ["Half.", "follow_through", "Rest."])

    def test_a_call_is_spoken_as_written(self):
        events, _, _, msgs = self.turn([tool_step(1), answer("Draft."), answer("Final.")], say="📞 do it",
                                       follow=[dict(self.FLAG), None], verdicts=[self.FIX])
        self.assertEqual(self.kinds(events, "checking"), [])
        self.assertEqual(self.shown(events), "Draft.Final.")
        self.assertFalse(any((m.get("follow") or {}).get("hidden") for m in msgs))

    def test_nothing_waits_when_no_look_can_come(self):
        for kw in ({"allowed": False}, {"jev_on": False}):
            events, *_ = self.turn([tool_step(1), answer("Done.")], **kw)
            self.assertEqual(self.kinds(events, "checking"), [])
            self.assertEqual(self.shown(events), "Done.")


class TestPieces(Base):

    def test_parse(self):
        p = self.advisor.parse
        self.assertEqual(p('{"verdict": "fine", "advice": ""}')["verdict"], "fine")
        self.assertEqual(p('```json\n{"verdict": "fix", "advice": "Cancel the duplicate."}\n```'),
                         {"verdict": "fix", "advice": "Cancel the duplicate."})
        self.assertEqual(p('{"verdict": "fix", "advice": ""}')["verdict"], "fine")
        self.assertEqual(p("Looks fine.")["verdict"], "fine")
        self.assertEqual(p("Cancel the duplicate ping.")["verdict"], "fix")
        self.assertEqual(p("")["verdict"], "fine")

    def test_digest_is_short_whatever_the_turn(self):
        msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "q" * 9000}]
        for i in range(200):
            msgs.append({"role": "assistant", "content": None, "tool_calls": [
                {"id": f"t{i}", "function": {"name": "read_file", "arguments": "a" * 5000}}]})
            msgs.append({"role": "tool", "tool_call_id": f"t{i}", "content": "r" * 5000})
        d = self.advisor.digest(msgs, reply="x" * 9000, trouble="why")
        self.assertLess(len(d), 30000)
        self.assertIn("earlier steps not shown", d)

    def test_failure_signals(self):
        f = self.advisor.failed
        self.assertTrue(f("Error: nope"))
        self.assertTrue(f('{"successful": false}'))
        self.assertTrue(f("'add_context' was NOT run: nothing was saved."))
        self.assertFalse(f("Saved under 'Work'."))
        self.assertFalse(f("This was NOT done (send): the user said no."))

    def test_the_marker_never_reaches_a_chat_provider(self):
        a = self.agent
        with mock.patch.dict(os.environ, {"FC_ADVISOR_MODEL": "big-model"}):
            chat = a._prepare_kwargs({"model": "m", "messages": [], self.advisor.ADVISOR_KEY: True},
                                     "small", None, "chat")
            resp = a._prepare_kwargs({"model": "m", "messages": [], self.advisor.ADVISOR_KEY: True},
                                     "small", None, "responses")
            plain = a._prepare_kwargs({"model": "m", "messages": []}, "small", None, "chat")
        self.assertEqual(chat["model"], "big-model")
        self.assertNotIn(self.advisor.ADVISOR_KEY, chat)
        self.assertEqual(resp["model"], "big-model")
        self.assertEqual(plain["model"], "small")

    def test_one_round_of_read_only_tools_then_an_answer(self):
        advisor = self.advisor
        sent = []
        streams = [[chunk(calls=[call(0, "m1", "read_memory", "{}")], finish="tool_calls")],
                   [chunk(content='{"verdict": "fix", "advice": "Remove the duplicate line."}',
                          finish="stop")]]

        def fake_create(**kw):
            sent.append(kw)
            return streams.pop(0), "test"
        sess = self.sessions.Session(name="advisortest2")
        with self.sessions.use(sess), \
                mock.patch.object(self.agent, "_create_completion", fake_create), \
                mock.patch.object(self.agent, "_read_context", lambda: "## Work\n- a\n- a\n"):
            out = advisor.call("u", "asked", "digest")
        self.assertEqual(out["verdict"], "fix")
        self.assertEqual(len(sent), 2)
        self.assertTrue(sent[0]["tools"] and not sent[1]["tools"])
        self.assertTrue(sent[0][advisor.ADVISOR_KEY])
        self.assertIn("- a", json.dumps(sent[1]["messages"]))
        names = {t["function"]["name"] for t in advisor.TOOLS}
        self.assertEqual(names, {"read_memory", "read_file", "search_history", "list_scheduled",
                                 "describe_tool"})

    def test_ask_tool_once_a_turn(self):
        advisor = self.advisor
        sess = self.sessions.Session(name="advisortest3")
        with mock.patch.object(advisor, "call", lambda *a, **k: {"verdict": "fine", "advice": "",
                                                                  "ms": 1, "kind": "asked"}):
            first = advisor.ask(sess, "u", [], "am I right?")
            second = advisor.ask(sess, "u", [], "and now?")
        self.assertIn("nothing wrong", first)
        self.assertIn("already been asked", second)

    def test_ask_tool_only_when_on(self):
        names = lambda: {t["function"]["name"] for t in self.agent.build_context_tools()}
        self.assertIn("ask_advisor", names())
        with mock.patch.dict(os.environ, {"FC_ADVISOR": ""}):
            self.assertNotIn("ask_advisor", names())

    def test_checkup_once_a_day_and_only_after_a_change(self):
        advisor = self.advisor
        home = tempfile.mkdtemp()
        files = os.path.join(home, "files") + "/"
        os.makedirs(files)
        with open(files + "context.md", "w") as f:
            f.write("## Work\n- a\n")
        self.assertTrue(advisor.checkup_due("u", files))
        with mock.patch.object(advisor, "call", lambda *a, **k: {"verdict": "fine", "advice": "",
                                                                  "ms": 1, "kind": "checkup"}):
            advisor.checkup("u", files, "## Work\n- a\n")
        self.assertFalse(advisor.checkup_due("u", files))
        self.assertTrue(os.path.exists(os.path.join(home, advisor.STATE_FILE)))
        self.assertFalse(os.path.exists(files + advisor.STATE_FILE))
        later = time.time() + advisor.CHECKUP_EVERY + 60
        self.assertFalse(advisor.checkup_due("u", files, now=later))   # unchanged
        os.utime(files + "context.md", (later - 30, later - 30))
        self.assertTrue(advisor.checkup_due("u", files, now=later))
        self.assertFalse(advisor.checkup_due("u", files, now=time.time() + 60))


class Pictures(Base):
    """2026-12-30: a page whose opening view was a blank wall passed as fine."""

    @staticmethod
    def shot(n, size=(1280, 800)):
        import base64
        import io
        from PIL import Image
        b = io.BytesIO()
        Image.new("RGB", size, (n * 20, 80, 90)).save(b, "PNG")
        return "data:image/png;base64," + base64.b64encode(b.getvalue()).decode()

    def turn(self, shots=1, sent=0):
        msgs = [{"role": "system", "content": "s"},
                {"role": "user", "content": "old", "ts": "1", "images": [self.shot(9)]},
                {"role": "assistant", "content": "ok"},
                {"role": "user", "content": "build it", "ts": "2", "images": [self.shot(n) for n in range(sent)]}]
        for i in range(shots):
            msgs += [{"role": "assistant", "content": None, "tool_calls": [
                         {"id": f"t{i}", "type": "function",
                          "function": {"name": "test_page", "arguments": json.dumps({"path": f"p{i}.html"})}}]},
                     {"role": "tool", "tool_call_id": f"t{i}", "content": "no errors", "images": [self.shot(i)]}]
        return msgs

    def test_only_this_turns_pictures_and_small(self):
        import base64
        import io
        from PIL import Image
        parts = self.advisor.pictures(self.turn(shots=6, sent=6))
        words = [p["text"] for p in parts if p["type"] == "text"]
        self.assertEqual(len(parts), 16)
        self.assertEqual(sum("The person sent" in w for w in words), 4)
        self.assertIn("p5.html", words[-1])
        self.assertNotIn("p1.html", " ".join(words))
        url = parts[-1]["image_url"]["url"]
        self.assertEqual(Image.open(io.BytesIO(base64.b64decode(url.split(",")[1]))).size, (768, 480))
        self.assertEqual(self.advisor.pictures(self.turn(shots=0)), [])
        self.assertEqual(self.advisor.pictures([]), [])

    def test_they_reach_the_model_and_a_blind_one_still_answers(self):
        import src.responses_api as ra
        sent = []

        def fake(messages, tools, offered=None):
            sent.append(ra.build_request({"model": "m", "messages": messages, "tools": tools}))
            if len(sent) == 1:
                raise RuntimeError("no pictures here")
            return '{"verdict": "fine"}', [], None, None

        sess = self.sessions.Session()
        with mock.patch.object(self.advisor, "_request", fake), \
                self.assertLogs(self.advisor.logger, "WARNING"):
            out = self.advisor._review(sess, "u", "reply", self.turn(), reply="Done")
        self.assertEqual(out["verdict"], "fine")
        self.assertIn("input_image", json.dumps(sent[0]))
        self.assertNotIn("input_image", json.dumps(sent[1]))


if __name__ == "__main__":
    unittest.main()
