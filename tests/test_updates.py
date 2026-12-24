"""Updates while working (src/agent.py UPDATES_INSTRUCTION): words a reply
carries beside a tool call are shown at once, kept in the conversation, and the
work carries on. Who's told to write them, what later turns are sent of them,
and what the API returns.

Run from the repo root:  python -m unittest tests.test_updates
"""
import json
import os
import shutil
import subprocess
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from src import agent  # noqa: E402
from tests import test_agent_stream as streams  # noqa: E402

SAID = "I'll read the file first."


class TestLoop(unittest.TestCase):
    def test_said_before_the_step_kept_and_the_work_goes_on(self):
        streams.TestStream.setUpClass()
        first = [streams.chunk(content=SAID), streams.chunk(calls=[streams.call(0, "a", "read_file", '{"filename": "a.txt"}')], finish="tool_calls")]
        events, ran, messages = streams.TestStream().run_turn([first, [streams.chunk(content="It says hi.", finish="stop")]])
        kinds = [e["type"] for e in events if e["type"] in ("token", "tool_call")]
        self.assertEqual(kinds, ["token", "tool_call", "token"])
        self.assertEqual(len(ran), 1)
        spoke = [m for m in messages if m["role"] == "assistant"]
        self.assertEqual([m["content"] for m in spoke], [SAID, "It says hi."])
        self.assertTrue(spoke[0]["tool_calls"])


class TestWhoIsTold(unittest.TestCase):
    def test_a_person_reading_the_chat(self):
        self.assertIn(agent.UPDATES_INSTRUCTION, agent._instructions())
        self.assertNotIn("no preamble", agent._instructions())

    def test_not_a_sub_agent_nor_speech(self):
        self.assertNotIn(agent.UPDATES_INSTRUCTION, agent._instructions(subagent=True))
        self.assertNotIn(agent.UPDATES_INSTRUCTION, agent._instructions(tts=True))

    def test_calls_and_scheduled_runs_are_excepted(self):
        self.assertIn("\U0001F4DE", agent.UPDATES_INSTRUCTION)
        self.assertIn(agent.PING_PREFIX, agent.UPDATES_INSTRUCTION)


class TestLaterTurns(unittest.TestCase):
    UPDATE = {"role": "assistant", "content": SAID, "tool_calls": [{"id": "a"}]}

    def test_older_updates_arent_sent_again(self):
        self.assertIsNone(agent._lean_message(self.UPDATE))
        self.assertEqual(agent._lean_message({"role": "assistant", "content": "It says hi."})["content"], "It says hi.")

    def test_one_picked_as_needed_is(self):
        self.assertEqual(agent._lean_message(self.UPDATE, clip=False), {"role": "assistant", "content": SAID})


class TestApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import Flask.main as main
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import FreeClaw: {e}")
        cls.main = main

    def setUp(self):
        self.user = "updtest-" + os.urandom(3).hex()
        home = os.path.join(self.main.STATIC_DIR, self.user)
        os.makedirs(os.path.join(home, "files"))
        self.addCleanup(shutil.rmtree, home, True)

    def ask(self, stream):
        def turn(user_input=None, **kw):
            for text in ("I'll look ", "now."):
                yield {"type": "token", "text": text}
            yield {"type": "tool_call", "name": "web_search", "arguments": {}}
            yield {"type": "tool_result", "name": "web_search", "result": "x"}
            for text in ("It's ", "five."):
                yield {"type": "token", "text": text}
        with mock.patch.dict(os.environ, {"FC_PASSWORD": "pw"}), \
                mock.patch.object(self.main, "api_is_enabled", lambda: True), \
                mock.patch.object(agent, "agent_stream", turn):
            r = self.main.app.test_client().post(
                "/v1/chat/completions", headers={"Authorization": "Bearer pw"},
                json={"model": self.user, "stream": stream, "messages": [{"role": "user", "content": "time?"}]})
            self.assertEqual(r.status_code, 200, r.get_data(as_text=True)[:200])
            return r.get_data(as_text=True)

    def test_the_answer_alone(self):
        self.assertEqual(json.loads(self.ask(False))["choices"][0]["message"]["content"], "It's five.")

    def test_streamed_as_paragraphs(self):
        pieces = [json.loads(ln[6:])["choices"][0]["delta"].get("content", "")
                  for ln in self.ask(True).splitlines() if ln.startswith("data: {")]
        self.assertEqual("".join(pieces), "I'll look now.\n\nIt's five.")


class TestWorkingLine(unittest.TestCase):
    """The chat's one line for a running turn (chat.html workingLine)."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(ROOT, "Flask", "templates", "chat.html"), encoding="utf-8") as f:
            cls.page = f.read()

    def function(self, name):
        start = self.page.index(f"  function {name}(")
        return self.page[start:self.page.index("\n  }\n", start) + 5]

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_each_step_in_plain_words(self):
        cases = [
            (["web_search", {"query": "dentist hours"}], "Searching for \u201cdentist hours\u201d"),
            (["mcp_Composio_COMPOSIO_MULTI_EXECUTE_TOOL", {"tools": [{"tool_slug": "GMAIL_FETCH_EMAILS"},
                                                                     {"tool_slug": "GMAIL_GET"}]}], "Using Gmail"),
            (["mcp_Composio_COMPOSIO_MULTI_EXECUTE_TOOL", {"tools": "oops"}], "Using your apps"),
            (["mcp_browser_navigate", {"url": "https://www.example.com/a?b=c"}], "Opening example.com"),
            (["mcp_browser_navigate", {"url": "::"}], "Using the browser"),
            (["mcp_developer_run", {"command": "ls"}], "Running code"),
            (["mcp_Stoop_stoop_do", None], "Using Stoop"),
            (["read_file", {"filename": "notes/plan.md"}], "Working on plan.md"),
            (["get_time", {}], "Using get time"),
        ]
        js = ("let mcpServers = [];\n" + self.function("stepName") + self.function("workingOn")
              + f"console.log(JSON.stringify({json.dumps([c[0] for c in cases])}.map(a => workingOn(...a))));")
        out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(json.loads(out.stdout or "null"), [c[1] for c in cases], out.stderr[-400:])

    def test_what_a_tool_was_given_is_never_html(self):
        self.assertIn("el.textContent = text;", self.function("stepNameEl"))
        self.assertNotIn("innerHTML", self.function("workingLine"))

    def test_the_mascot_and_hosts_still_find_the_steps(self):
        for hook in ('<span class="tool-live-label">running tool: ${name}</span>', "<span>tool: ${toolName}</span>",
                     '<span class="tool-name">${toolName}</span>', "'tool-group tool-live'"):
            self.assertIn(hook, self.page)


if __name__ == "__main__":
    unittest.main()
