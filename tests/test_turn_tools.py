"""The tools every routed turn gets (src/turn_tools.py), and the page's side of a replaced draft.

Run from the repo root:  python -m unittest discover -s tests
"""

import os
import sys
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def fn(name):
    return {"type": "function", "function": {"name": name, "parameters": {}}}


class TestTurnTools(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import src.turn_tools as tt
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import FreeClaw: {e}")
        cls.tt = tt

    def test_keep_tools(self):
        files = [fn("read_file"), fn("add_ping"), fn("edit_file")]
        memory = [fn("search_history")]
        groups = [("files", "files", files), ("memory", "memory", memory),
                  ("mcp:mail", "mail", [fn("mcp_mail_send")]), ("device", "sub-agents", [fn("spawn_subagent")])]
        agent = types.SimpleNamespace(
            _JEV_BUILTIN_GROUPS=[("files", "build_files", "files"), ("memory", "build_memory", "memory")],
            build_files=lambda: files, build_memory=lambda: memory,
            _tool_name=lambda t: t["function"]["name"],
            _load_tools_tool=lambda available: fn("load_tools") | {"available": sorted(available)})
        sess = types.SimpleNamespace(turn_withheld={"memory": ("memory", memory), "mcp:mail": ("mail", [fn("mcp_mail_send")])},
                                     turn_trimmed={"files": [fn("add_ping"), fn("edit_file")]})
        agent._jev_turn_tools = lambda g, picked, s: [fn("read_file"), fn("load_tools")]
        self.assertTrue(self.tt.keep_tools(agent))
        out = agent._jev_turn_tools(groups, ["read_file"], sess)
        names = [t["function"]["name"] for t in out]
        for n in ("read_file", "add_ping", "edit_file", "search_history", "spawn_subagent"):
            self.assertIn(n, names)
        self.assertNotIn("mcp_mail_send", names, "only the kept ones")
        self.assertEqual(list(sess.turn_withheld), ["mcp:mail"], "a kept group isn't offered to load_tools")
        self.assertEqual(sess.turn_trimmed, {}, "nor called left out")
        loader = next(t for t in out if t["function"]["name"] == "load_tools")
        self.assertEqual(loader["available"], ["mcp:mail"])


class TestPage(unittest.TestCase):
    def test_page(self):
        chat = open(os.path.join(ROOT, "Flask", "templates", "chat.html"), encoding="utf-8").read()
        self.assertIn("evt.type === 'advisor' && evt.resume && evt.hide", chat)
        self.assertIn("!(msg.follow && msg.follow.hidden)", chat)
        self.assertIn("refreshMcpApps();\n              window.postMessage({type: 'freeclaw-mcp-changed'}", chat,
                      "the switches follow the chat's tool list (src/tool_universe.py)")


if __name__ == "__main__":
    unittest.main()
