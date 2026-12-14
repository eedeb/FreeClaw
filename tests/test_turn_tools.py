"""Tests for the tools every routed turn gets and the add_context bound
(src/turn_tools.py), and for hiding a reply the advisor replaced
(src/advisor_hide.py).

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

    def test_add_context_bounds(self):
        saved = []
        sess = types.SimpleNamespace(turn_tool_names=[])

        def upstream(name, args, approved=False):
            saved.append(args["string"])
            return f"Saved under '{args['header']}'."
        agent = types.SimpleNamespace(_run_tool=upstream, _sess=lambda: sess)
        self.tt.guard_add_context(agent)
        run = lambda h, s: agent._run_tool("add_context", {"header": h, "string": s})   # noqa: E731
        self.assertTrue(run("Work", "The app is in App Store review as of Nov 16.").startswith("Saved"))
        again = run("Work", "The app is in App Store review since Nov 16 2026.")
        self.assertIn("NOT run", again, "much the same note again this turn")
        self.assertTrue(run("People", "Sam runs the bakery on Main Street.").startswith("Saved"))
        for i in range(20):
            run("N", f"fact number {i} about topic{i} zebra{i} quartz{i}")
        self.assertIn(f"{self.tt.ADD_CONTEXT_TURN_LIMIT} times", run("Z", "one more unrelated fact entirely"))
        sess.turn_tool_names = []                                # a new turn: counted afresh
        self.assertTrue(run("Work", "The app is in App Store review as of Nov 16.").startswith("Saved"))
        self.assertEqual(agent._run_tool("read_file", {"string": "x", "header": "y"}), "Saved under 'y'.",
                         "other tools pass straight through")

    def test_free_runs(self):
        held = object()
        agent = types.SimpleNamespace(_throttle_tool_call=lambda name, a=None: held, SAME_TOOL_RUN=held)
        self.assertTrue(self.tt.free_add_context_runs(agent))
        self.assertIsNone(agent._throttle_tool_call("add_context", {}), "different notes in a row aren't a loop")
        self.assertIs(agent._throttle_tool_call("web_search", {}), held)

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


class TestAdvisorHide(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.pop("FC_ADVISOR_HIDE", None)
        try:
            import src.advisor_hide as ah
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import FreeClaw: {e}")
        cls.ah = ah

    def test_hide(self):
        sess = types.SimpleNamespace()
        asked = []
        answers = {"status": {}, "hide": {"noul": 0.8}}
        jev = types.SimpleNamespace(ask=lambda state, q, *a, **k: asked.append(q) or answers,
                                    _p=lambda a, key: a[key]["noul"])
        verdict = {"verdict": "fix"}
        advisor = types.SimpleNamespace(after_reply=lambda *a: verdict)
        events = [{"type": "advisor", "resume": True}]
        agent = types.SimpleNamespace(_sess=lambda: sess, agent_stream=lambda *a, **k: iter(events))
        self.assertEqual(self.ah.install(agent, jev, advisor, log=lambda m: None), [])
        jev.ask("s", {"tag": {}})
        self.assertNotIn("hide", asked[-1], "only on the reply check's call")
        jev.ask("s", {"status": {}, "promise": {}})
        self.assertIn("hide", asked[-1])
        follow = {}
        msgs = [{"role": "assistant", "content": "Want me to check again?"}]
        advisor.after_reply(sess, "u", msgs, "r", follow)
        self.assertTrue(follow.get("hidden"))
        self.assertEqual(list(agent.agent_stream())[0].get("hide"), True, "the page is told")
        # a reply with tool calls, or a verdict that isn't fix: stays
        jev.ask("s", {"status": {}, "promise": {}})
        follow = {}
        advisor.after_reply(sess, "u", [{"role": "assistant", "content": "x", "tool_calls": [1]}], "r", follow)
        self.assertNotIn("hidden", follow)
        verdict["verdict"] = "fine"
        jev.ask("s", {"status": {}, "promise": {}})
        follow = {}
        advisor.after_reply(sess, "u", msgs, "r", follow)
        self.assertNotIn("hidden", follow)

    def test_page(self):
        chat = open(os.path.join(ROOT, "Flask", "templates", "chat.html"), encoding="utf-8").read()
        self.assertIn("if (evt.hide && liveWrap) liveWrap.style.display = 'none';", chat)
        self.assertIn("!(msg.follow && msg.follow.hidden)", chat)
        self.assertIn("refreshMcpApps();\n              window.postMessage({type: 'freeclaw-mcp-changed'}", chat,
                      "the switches follow the chat's tool list (src/tool_universe.py)")


if __name__ == "__main__":
    unittest.main()
