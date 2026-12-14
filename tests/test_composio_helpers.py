"""Tests for Composio's tools leaner and clearer (src/composio_helpers.py).

Run from the repo root:  python -m unittest discover -s tests
"""

import json
import os
import sys
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

SEARCH_RESULT = {
    "successful": True,
    "data": {
        "results": [{"use_case": "send email", "primary_tool_slugs": ["GMAIL_SEND_EMAIL"],
                     "recommended_plan_steps": ["step " + "x" * 400], "known_pitfalls": ["p"] * 9,
                     "reference_workbench_snippet": "import x\n" * 200}],
        "toolkit_connection_statuses": [{"toolkit": "gmail", "has_active_connection": True},
                                        {"toolkit": "sendpulse", "has_active_connection": False,
                                         "status_message": "You MUST call COMPOSIO_MANAGE_CONNECTIONS"}],
        "tool_schemas": {"GMAIL_SEND_EMAIL": {"description": "Sends an email.", "input_schema": {
            "type": "object", "required": ["to"],
            "properties": {"to": {"type": "string", "description": "Recipient", "examples": ["a@b.c"] * 50},
                           "format": {"type": "string", "enum": ["html", "plain"]}}}}},
        "time_info": {"now": "x"},
    },
}


class TestHelpers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import src.composio_helpers as h
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import FreeClaw: {e}")
        cls.h = h

    def test_compact_search(self):
        raw = json.dumps(SEARCH_RESULT)
        out = json.loads(self.h.compact_search(raw))
        self.assertLess(len(json.dumps(out)), len(raw) / 2)
        self.assertEqual(out["tools"]["GMAIL_SEND_EMAIL"]["parameters"],
                         ["to (string, required): Recipient", "format (string) [one of: html | plain]"])
        self.assertEqual(len(out["results"][0]["pitfalls"]), self.h.PITFALLS)
        self.assertNotIn("time_info", out)
        sendpulse = out["connections"][1]
        self.assertIn("new outside service", sendpulse["status_message"])
        self.assertEqual(self.h.compact_search("not json"), "not json", "anything else as it was")

    def test_unlinked(self):
        text = self.h.unlinked("Error: No active connection found for toolkit(s) 'todoist' in this "
                               "session. To fix this, call COMPOSIO_MANAGE_CONNECTIONS.")
        self.assertIn("isn't connected to this account", text)
        self.assertNotIn("To fix this", text)

    def test_instagram_fields(self):
        args = {"tools": [{"tool_slug": "INSTAGRAM_LIST_ALL_MESSAGES", "arguments": {"fields": "id,message"}},
                          {"tool_slug": "INSTAGRAM_SEND_TEXT_MESSAGE", "arguments": {"text": "hi"}}]}
        self.assertEqual(self.h.complete(args), 1)
        self.assertIn("shares", args["tools"][0]["arguments"]["fields"])
        self.assertNotIn("fields", args["tools"][1]["arguments"], "sending is never touched")

    def test_install(self):
        calls = []
        mcp = types.SimpleNamespace(call_tool=lambda server, tool, args: calls.append(args) or (
            json.dumps(SEARCH_RESULT) if tool == "COMPOSIO_SEARCH_TOOLS" else "ok"))
        search = {"type": "function", "function": {
            "name": "mcp_Composio_COMPOSIO_SEARCH_TOOLS",
            "description": "Long text... User has manually connected the apps: gmail, slack.",
            "parameters": {"type": "object", "properties": {
                "thought": {"type": "string"}, "queries": {"type": "array", "description": "Examples: a, b"}}}}}
        other = {"type": "function", "function": {"name": "mcp_home_lights", "description": "Lights.",
                                                  "parameters": {}}}
        agent = types.SimpleNamespace(load_mcp_tools=lambda user=None: (
            [search, other], {"mcp_browser_navigate": {}}, True))
        self.h.install(agent, mcp)
        tools, _, _ = agent.load_mcp_tools("ann")
        fn = tools[0]["function"]
        self.assertTrue(fn["description"].startswith("Finds the tools for a task"))
        self.assertIn("Connected apps: gmail, slack", fn["description"])
        self.assertIn("Never for websites", fn["description"], "the agent has its own browser")
        self.assertNotIn("thought", fn["parameters"]["properties"])
        self.assertEqual(tools[1]["function"]["description"], "Lights.", "other servers untouched")
        self.assertLess(len(mcp.call_tool({}, "COMPOSIO_SEARCH_TOOLS", {})), len(json.dumps(SEARCH_RESULT)))
        args = {"tools": [{"tool_slug": "INSTAGRAM_LIST_ALL_MESSAGES", "arguments": {}}]}
        mcp.call_tool({}, "COMPOSIO_MULTI_EXECUTE_TOOL", args)
        self.assertIn("shares", calls[-1]["tools"][0]["arguments"]["fields"])


if __name__ == "__main__":
    unittest.main()
