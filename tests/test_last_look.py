"""The last look (src/last_look.py): what gets one, what it's shown, how what it
finds reaches the agent, and that it never holds a reply up.

Run from the repo root:  python -m unittest discover -s tests
"""
import base64
import io
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_advisor import Base, answer, tool_step          # noqa: E402


def picture(color=(200, 0, 0)):
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (1600, 1200), color).save(out, "JPEG")
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode()


OK = '{"compared": [], "verdict": "ok", "problems": []}'
FIX = '{"compared": ["total: differs"], "verdict": "fix", "problems": ["The total is $221, not $231."]}'


class LastLook(Base):

    def setUp(self):
        super().setUp()
        import src.last_look as last_look
        self.look = last_look
        self.asked = []
        p = mock.patch.dict(os.environ, {last_look.ENV: "1"})
        p.start()
        self.addCleanup(p.stop)

    def turn(self, streams, looks, **kw):
        looks = list(looks)

        def ask(sess, text, pics, hard):
            self.asked.append((text, list(pics), hard))
            got = looks.pop(0) if looks else OK
            if isinstance(got, Exception):
                raise got
            return got
        with mock.patch.object(self.look, "_ask", ask):
            return self.run_turn(streams, **kw)

    def said(self, events):
        return "".join(e.get("text", "") for e in events if e.get("type") == "token")

    def test_good_work_goes_out_once(self):
        events, sent, _, msgs = self.turn([tool_step(1), answer("It's $221.")], [OK])
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(self.said(events), "It's $221.")
        self.assertEqual(len(sent), 2)
        self.assertFalse(any(m.get("auto") for m in msgs))

    def test_what_it_finds_is_fixed_before_they_see_it(self):
        events, sent, _, msgs = self.turn([tool_step(1), answer("It's $231."), answer("It's $221.")], [FIX, OK])
        self.assertEqual(self.said(events), "It's $221.")
        note = next(m for m in msgs if m.get("auto"))
        self.assertEqual(note["auto_kind"], self.look.KIND)
        self.assertTrue(note["content"].startswith(self.look.PREFIX))
        self.assertIn("not $231", note["content"])
        self.assertIn(self.advisor.REDO_NOTE, note["content"])
        draft = next(m for m in msgs if m.get("content") == "It's $231.")
        self.assertTrue(draft["follow"]["hidden"])
        # The second look knows what the first one found.
        self.assertIn("not $231", self.asked[1][0])

    def test_two_looks_a_turn_at_most(self):
        events, _, _, _ = self.turn([tool_step(1), answer("a"), answer("b"), answer("c")], [FIX, FIX, FIX])
        self.assertEqual(len(self.asked), 2)
        self.assertEqual(self.said(events), "c")

    def test_never_holds_a_reply_up(self):
        for broken in ("not json", RuntimeError("down")):
            events, _, _, _ = self.turn([tool_step(1), answer("fine")], [broken])
            self.assertEqual(self.said(events), "fine")

    def test_small_talk_and_the_switch(self):
        self.turn([answer("You're welcome!")], [FIX])
        self.assertEqual(self.asked, [])
        self.turn([tool_step(1), answer("x")], [FIX], follow={"status": "done", "nudge": False, "hands_over": 0.1})
        self.assertEqual(self.asked, [])
        with mock.patch.dict(os.environ, {self.look.ENV: "0"}):
            self.turn([tool_step(1), answer("x")], [FIX])
        self.assertEqual(self.asked, [])

    def test_writing_without_a_tool_is_looked_at_too(self):
        self.turn([answer("An essay.")], [OK], follow={"status": "done", "nudge": False, "hands_over": 0.9})
        self.assertEqual(len(self.asked), 1)

    def test_not_after_a_no(self):
        self.turn([tool_step(1), answer("Okay, I won't.")], [FIX], results=["The user said no. Don't retry it."])
        self.assertEqual(self.asked, [])

    def test_it_reads_the_files_as_they_are_now(self):
        step = tool_step(1, "create_file", json.dumps({"filename": "menu.html", "content": "old"}))
        with mock.patch.object(self.look, "_read", lambda name: (f"now: {name}", [])):
            self.turn([step, answer("Made menu.html")], [OK])
        text, _, hard = self.asked[0]
        self.assertIn("now: menu.html", text)
        self.assertTrue(hard)

    def test_its_reads_are_not_the_turns(self):
        sess = self.sessions.Session(name="x")
        sess.turn_tool_names.append("create_file")

        def read(name):
            sess.note_tool_used("read_file")
            return "text", []
        with mock.patch.object(self.look, "_read", read):
            self.look.files(sess, [{"role": "system"}, {"role": "user", "content": "hi"}], 1, "see a.txt and b.csv")
        self.assertEqual(sess.turn_tool_names, ["create_file"])

    def test_pictures_theirs_from_before_and_the_work(self):
        msgs = [{"role": "system", "content": "s"},
                {"role": "user", "content": "build my room", "images": [picture()]},
                {"role": "assistant", "content": "done"},
                {"role": "user", "content": "no, in 3D"},
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "1", "function": {"name": "test_page", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "1", "content": "ok", "images": [picture()] * 9}]
        parts = self.look.pictures(msgs, 3)
        words = [p["text"] for p in parts if p["type"] == "text"]
        self.assertEqual(sum("The person sent" in w for w in words), 1)
        self.assertEqual(sum("test_page" in w for w in words), self.look.GOT)

    def test_files_named_once(self):
        msgs = [{"role": "assistant", "tool_calls": [{"function": {
            "name": "apply_patch", "arguments": json.dumps(
                {"patch": "*** Begin Patch\n*** Update File: site/index.html\n*** Add File: site/a.js\n"})}}]}]
        self.assertEqual(self.look.made(msgs, 0, "It's in index.html, see https://x.example/b.html"),
                         ["site/index.html", "site/a.js"])

    def test_parse(self):
        self.assertEqual(self.look.parse(OK), [])
        self.assertEqual(len(self.look.parse("Here: " + FIX)), 1)
        self.assertIsNone(self.look.parse("hm"))


class TheirPhotosStay(Base):

    def test_screenshots_go_first(self):
        a = self.agent
        msgs = [{"role": "user", "content": "my room", "images": ["1", "2", "3", "4"]}]
        for _ in range(a._MAX_HISTORY_IMAGES + 1):
            msgs.append({"role": "tool", "content": "", "images": ["s"]})
            a._prune_history_images(msgs)
        self.assertEqual(len(msgs[0]["images"]), 4)
        self.assertEqual(sum(bool(m.get("images")) for m in msgs[1:]), a._KEEP_HISTORY_IMAGES)

    def test_theirs_still_have_an_end(self):
        a = self.agent
        msgs = [{"role": "user", "content": "", "images": ["1"]} for _ in range(a._MAX_HISTORY_IMAGES + 1)]
        a._prune_history_images(msgs)
        self.assertEqual(sum(bool(m.get("images")) for m in msgs), a._KEEP_HISTORY_IMAGES)


class HardTurnThenAnother(Base):
    """The message after a hard turn is sent that turn as it was, so the cache matches."""

    def test_the_effort_stays_with_the_work(self):
        import src.responses_api as ra
        msgs = [{"role": "system", "content": "s"},
                {"role": "user", "content": "build it", "ts": "1", "effort": "high"},
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "1", "function": {"name": "run", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "1", "content": "ok"},
                {"role": "assistant", "content": "Built."}]
        before = ra.build_request({"messages": msgs, ra.EFFORT_KEY: "high"})["input"]
        msgs.append({"role": "user", "content": "thanks", "ts": "2"})
        picked = [(1, "text"), (2, "full"), (3, "full"), (4, "full")]
        after = ra.build_request({"messages": self.agent._history_for_request(msgs, 5, 5, picked)})["input"]
        self.assertEqual(after[:len(before)], before)
        # Its answer alone: the work isn't sent, so neither is its effort.
        alone = self.agent._history_for_request(msgs, 5, 5, [(1, "text"), (4, "text")])
        self.assertNotIn("effort", alone[1])


if __name__ == "__main__":
    unittest.main()
