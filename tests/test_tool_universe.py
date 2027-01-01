"""Tests for the conversation's tool list (src/tool_universe.py): Jev decides
which MCP servers a chat carries on its first message, then it only grows.

Run from the repo root:  python -m unittest discover -s tests
"""

import json
import os
import shutil
import sys
import tempfile
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def fn(name):
    return {"type": "function", "function": {"name": name, "description": name, "parameters": {}}}


SERVERS = {"browser": ["navigate", "click"], "mail": ["search", "send"], "home": ["lights", "tv"]}


class Fake:
    """A conversation, and the little of src/agent.py the choice reads."""

    def __init__(self, test, folder):
        import src.agent as agent
        import src.tool_universe as tu
        from unittest import mock
        self.tu, self.agent = tu, agent
        self.mcp = [fn(f"mcp_{s}_{t}") for s, ts in SERVERS.items() for t in ts]
        registry = {t["function"]["name"]: {"server": {"name": t["function"]["name"].split("_")[1],
                                                       "needs_browser": "browser" in t["function"]["name"]}}
                    for t in self.mcp}
        self.sess = types.SimpleNamespace(name="ann", depth=0, static_dir=os.path.join(folder, "files") + os.sep,
                                          messages=[{"role": "system"}], turn_withheld={})
        self.answers, self.chosen, self.local, self.key = {}, {}, False, True
        for p in (mock.patch.object(agent, "registry_for", lambda user: registry),
                  mock.patch.object(agent, "mcp_tools_for", lambda user: self.mcp),
                  mock.patch.object(agent, "_tools_user", lambda: "ann"),
                  mock.patch.object(tu.jev, "enabled", lambda: self.key)):
            p.start()
            test.addCleanup(p.stop)

    def say(self, text, ping=False):
        """A message: routed before it joins the conversation, as in agent_stream, then kept."""
        if not ping and self.tu.choosing(self.sess):
            self.tu.settle(self.sess, types.SimpleNamespace(servers=dict(self.chosen), local=self.local, tools=set(),
                                                           chances=dict(self.answers)))
        if not ping:
            self.sess.messages.append({"role": "user", "content": text, "ts": "t"})
        return self.state()

    def state(self):
        path = os.path.join(os.path.dirname(os.path.normpath(self.sess.static_dir)), ".tool_universe.json")
        try:
            with open(path) as f:
                return json.load(f)
        except OSError:
            return None

    def sent(self):
        return {t["function"]["name"] for t in self.tu.narrow(self.sess, [fn("add_context")] + self.mcp)}


class TestToolUniverse(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import src.tool_universe as tu
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import FreeClaw: {e}")
        cls.tu = tu

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        os.makedirs(os.path.join(self.dir, "files"))
        os.environ.pop("FC_TOOL_UNIVERSE", None)
        self.f = Fake(self, self.dir)

    def first(self, p):
        self.f.answers = {"mcp:" + k: v for k, v in p.items()}

    def test_first_message_decides(self):
        self.first({"browser": 0.9, "mail": 0.3, "home": 0.05})
        st = self.f.say("book me a table and email Sam")
        self.assertEqual(st["servers"], ["mcp:browser", "mcp:mail"])
        self.assertEqual(st["dropped"], ["mcp:home"])
        sent = self.f.sent()
        self.assertNotIn("mcp_home_lights", sent, "a server left out isn't sent")
        self.assertIn("mcp_mail_send", sent)
        self.assertIn("add_context", sent, "built-in tools stay")

    def test_greeting_waits(self):
        self.f.local = True
        self.assertEqual(self.f.say("hey"), {"pending": True})
        self.f.local = False
        self.first({"browser": 0.1, "mail": 0.9, "home": 0.1})
        st = self.f.say("check my email")
        self.assertEqual(st["servers"], ["mcp:mail"], "decided by the first message that says something")

    def test_only_grows(self):
        self.first({"browser": 0.9, "mail": 0.05, "home": 0.05})
        self.f.say("open example.com")
        self.f.chosen = {"mcp:mail": None}
        st = self.f.say("now email it to Sam")
        self.assertEqual(st["servers"], ["mcp:browser", "mcp:mail"], "Jev picked one it left out: added")
        self.f.chosen = {}
        self.first({"browser": 0.0, "mail": 0.0, "home": 0.0})
        st = self.f.say("thanks")
        self.assertEqual(st["servers"], ["mcp:browser", "mcp:mail"], "never taken out again")
        # the agent asks for a group the chat doesn't carry: it joins
        self.tu.join(self.f.sess, ["mcp:home"], "load_tools added")
        self.assertIn("mcp:home", self.f.state()["servers"])
        self.assertEqual(self.f.state()["dropped"], [])

    def test_reset_and_long_chats(self):
        self.f.sess.messages = [{"role": "system"}, {"role": "user", "content": "old", "ts": "t"},
                                {"role": "assistant", "content": "x"}]
        self.first({"browser": 0.0, "mail": 0.0, "home": 0.0})
        self.assertIsNone(self.f.say("more"), "a conversation from before: everything, nothing recorded")
        self.f.sess.messages = [{"role": "system"}]
        self.f.say("open a page")
        self.assertIsNotNone(self.f.state())
        self.tu.forget(self.f.sess)
        self.assertIsNone(self.f.state(), "a new conversation decides afresh")

    def test_rarely_used_tools_wait_to_be_asked_for(self):
        from unittest import mock
        agent, sess, hover = self.f.agent, self.f.sess, fn("mcp_browser_hover")
        groups = [("mcp:browser", "the browser", [fn("mcp_browser_click"), hover])]
        name = agent._tool_name
        sess.turn_route, sess.turn_prefix, sess.turn_notes, sess.turn_route_notes = None, {"tools": []}, "", ""
        with mock.patch.object(agent, "_sess", lambda: sess), \
                mock.patch.object(agent, "tools_for", lambda user: [fn("mcp_browser_click"), hover]):
            first = [name(t) for t in agent._jev_turn_tools(groups, {"mcp_browser_click", "mcp_browser_hover"}, sess)]
            self.assertNotIn("mcp_browser_hover", first)
            self.assertIn("load_tools", first)
            self.assertIn(agent.RARE_GROUP, sess.turn_withheld)
            self.assertNotIn("mcp_browser_hover", {name(t) for t in agent._tool_universe(sess)})
            sess.turn_prefix["tools"] = []
            self.assertIn("Loaded", agent._load_tools({"groups": [agent.RARE_GROUP]}))
            self.assertIn("mcp_browser_hover", {name(t) for t in sess.turn_prefix["tools"]})
            self.assertIn("mcp_browser_hover", {name(t) for t in agent._tool_universe(sess)})
            again = [name(t) for t in agent._jev_turn_tools(groups, {"mcp_browser_hover"}, sess)]
            self.assertIn("mcp_browser_hover", again, "for the rest of the conversation")
            sess.depth, sess.rare_tools = 1, False
            self.assertIn("mcp_browser_hover", {name(t) for t in agent._tool_universe(sess)}, "a sub-agent has them all")

    def test_not_applied(self):
        self.first({"browser": 0.0, "mail": 0.0, "home": 0.0})
        self.f.say("PING: a routine", ping=True)
        self.assertIsNone(self.f.state(), "a scheduled task never decides")
        self.f.sess.depth = 1
        self.f.say("a sub-agent's task")
        self.assertIsNone(self.f.state(), "nor a sub-agent")
        self.f.sess.depth = 0
        self.f.key = False
        self.f.say("no Jev key")
        self.assertIsNone(self.f.state(), "no Jev: as before")
        self.f.key = True
        os.environ["FC_TOOL_UNIVERSE"] = "off"
        try:
            self.f.say("switched off")
            self.assertIsNone(self.f.state())
        finally:
            os.environ.pop("FC_TOOL_UNIVERSE", None)


class TestSwitches(unittest.TestCase):
    """The chat page's MCP switches show the chat's own list (install_ui)."""

    @classmethod
    def setUpClass(cls):
        try:
            from flask import Flask, jsonify
            import src.tool_universe as tu
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import: {e}")
        cls.tu, cls.Flask, cls.jsonify = tu, Flask, staticmethod(jsonify)

    def test_switches(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        os.makedirs(os.path.join(root, "ann"))
        with open(os.path.join(root, "ann", ".tool_universe.json"), "w") as f:
            json.dump({"servers": ["mcp:mail"], "dropped": ["mcp:home"]}, f)
        app = self.Flask("t")
        app.add_url_rule("/api/mcp", "list", lambda: self.jsonify(
            {"servers": [{"name": "mail", "enabled": True}, {"name": "home", "enabled": True}]}))
        app.add_url_rule("/api/mcp/<name>", "patch", lambda name: self.jsonify({"ok": True}), methods=["PATCH"])
        self.tu.install_ui(app, root, lambda: "ann", lambda: True, log=lambda m: None)
        c = app.test_client()
        body = c.get("/api/mcp", headers={"Referer": "http://x/chat"}).get_json()
        home = next(s for s in body["servers"] if s["name"] == "home")
        self.assertEqual((home["enabled"], home.get("chat_off")), (False, True))
        body = c.get("/api/mcp", headers={"Referer": "http://x/settings"}).get_json()
        self.assertTrue(all(s["enabled"] for s in body["servers"]), "Settings shows the saved switches")
        c.patch("/api/mcp/home", json={"enabled": True}, headers={"Referer": "http://x/chat"})
        with open(os.path.join(root, "ann", ".tool_universe.json")) as f:
            self.assertIn("mcp:home", json.load(f)["servers"], "switched on in the sidebar: added")


if __name__ == "__main__":
    unittest.main()
