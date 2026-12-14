"""Tests for the Terra button (src/premium.py, /api/premium in Flask/main.py,
Flask/templates/_premium.html).

Run from the repo root:  python -m unittest discover -s tests
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


class TestPremium(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import src.premium as premium
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import FreeClaw: {e}")
        cls.p = premium

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        env = mock.patch.dict(os.environ, {"FC_PREMIUM_MODEL": "gpt-6.1-terra"})
        env.start()
        self.addCleanup(env.stop)
        for k in ("FC_PREMIUM_LABEL", "FC_PREMIUM_PROVIDER"):
            os.environ.pop(k, None)

    def test_label(self):
        self.assertEqual(self.p.label(), "Terra")
        self.assertEqual(self.p.label("claude-opus-5-5"), "claude-opus-5-5", "not a word: the model's own name")
        with mock.patch.dict(os.environ, {"FC_PREMIUM_LABEL": "Big"}):
            self.assertEqual(self.p.label(), "Big")

    def test_switch(self):
        self.assertFalse(self.p.switched_on(self.dir))
        self.assertTrue(self.p.switch(self.dir, True))
        self.assertTrue(self.p.switched_on(self.dir))
        self.assertTrue(self.p.switch(self.dir, False))
        self.assertFalse(self.p.switched_on(self.dir))
        self.assertFalse(self.p.switched_on(None))

    def test_swap(self):
        sess = SimpleNamespace(fc_terra=True, turn_tag="Code")
        step = {"model": "gpt-6-luna", "tools": [{"type": "function"}]}
        self.assertEqual(self.p.swap("OpenAI", "OpenAI", step, sess)["model"], "gpt-6.1-terra")
        self.assertEqual(sess.turn_tag, "Code · Terra", "the reply says which model")
        self.p.swap("OpenAI", "OpenAI", step, sess)
        self.assertEqual(sess.turn_tag, "Code · Terra", "said once")
        self.assertEqual(self.p.swap("Groq", "OpenAI", step, sess)["model"], "gpt-6-luna",
                         "a fallback keeps its own model")
        self.assertEqual(self.p.swap("OpenAI", "OpenAI", {"model": "gpt-6-luna"}, sess)["model"], "gpt-6-luna",
                         "a helper request (no tools) stays")
        sess.fc_terra = False
        self.assertEqual(self.p.swap("OpenAI", "OpenAI", step, sess)["model"], "gpt-6-luna")
        with mock.patch.dict(os.environ, {"FC_PREMIUM_PROVIDER": "Groq"}):
            sess.fc_terra = True
            self.assertEqual(self.p.swap("Groq", "OpenAI", step, sess)["model"], "gpt-6.1-terra")
        with mock.patch.dict(os.environ, {"FC_PREMIUM_MODEL": ""}):
            self.assertEqual(self.p.swap("OpenAI", "OpenAI", step, sess)["model"], "gpt-6-luna")

    def test_turns(self):
        # static_dir is the agent's files/ folder; the switch is in the folder above it
        files = os.path.join(self.dir, "files")
        os.makedirs(files, exist_ok=True)
        sess = SimpleNamespace(name="ann", depth=0, static_dir=files + os.sep)
        parent = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, parent, True)
        seen = []

        def stream(user_input=None, tool_input=None, ping=False):
            seen.append(sess.fc_terra)
            yield {}
        agent = SimpleNamespace(agent_stream=stream, _sess=lambda: sess)
        self.p.install(agent, parent_dir=lambda name: parent if name == "helper" else None)
        sess.fc_premium_wanted = True
        list(agent.agent_stream("hi"))
        self.assertEqual(seen[-1], True, "sent with the button")
        self.assertFalse(sess.fc_terra, "only for that turn")
        list(agent.agent_stream("again"))
        self.assertEqual(seen[-1], False, "the flag is used up")
        list(agent.agent_stream("PING", ping=True))
        self.assertEqual(seen[-1], False, "a scheduled task: the switch, off")
        self.p.switch(self.dir, True)
        list(agent.agent_stream("PING", ping=True))
        self.assertEqual(seen[-1], True, "...on")
        sess.name, sess.depth = "helper", 1
        list(agent.agent_stream("task"))
        self.assertEqual(seen[-1], False, "a sub-agent follows its parent's switch")
        self.p.switch(parent, True)
        list(agent.agent_stream("task"))
        self.assertEqual(seen[-1], True)


class TestEndpoints(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, os.path.join(ROOT, "Flask"))
        try:
            import src.agent as agent
            import main
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import FreeClaw: {e}")
        cls.agent, cls.main = agent, main

    def setUp(self):
        self.user = "terratest-" + os.urandom(3).hex()
        self.home = self.main.user_dir(self.user)
        os.makedirs(self.home, exist_ok=True)
        self.addCleanup(shutil.rmtree, self.home, True)
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.env = os.path.join(self.dir, ".env")
        open(self.env, "w").close()
        saved = {k: os.environ.get(k) for k in ("FC_PREMIUM_MODEL", "FC_PREMIUM_LABEL", "FC_PREMIUM_PROVIDER")}
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
                                 for k, v in saved.items()])
        p = mock.patch.object(self.main, "_env_path", lambda: self.env)
        p.start()
        self.addCleanup(p.stop)
        self.client = self.main.app.test_client()
        with self.client.session_transaction() as s:
            s["authenticated"] = True
            s["current_user"] = self.user

    def test_flow(self):
        os.environ.pop("FC_PREMIUM_MODEL", None)
        d = self.client.get("/api/premium").get_json()
        self.assertEqual((d["model"], d["on"]), (None, False), "no model: no button")
        self.assertEqual(self.client.post("/api/premium", json={"on": True}).status_code, 400)
        r = self.client.post("/api/premium/model", json={"model": "gpt-6.1-terra", "provider": "OpenAI"})
        self.assertEqual(r.get_json(), {"model": "gpt-6.1-terra", "label": "Terra", "provider": "OpenAI"})
        self.assertEqual(self.client.post("/api/premium", json={"on": True}).get_json()["on"], True)
        self.assertTrue(os.path.exists(os.path.join(self.home, ".premium.json")), "kept per agent")
        self.assertEqual(self.client.get("/api/premium").get_json()["on"], True)
        self.assertEqual(self.client.post("/api/premium", json={"on": "yes"}).status_code, 400)
        self.assertEqual(self.client.post("/api/premium/model", json={"model": "a b"}).status_code, 400)
        self.assertEqual(self.main.app.test_client().get("/api/premium").status_code, 401)

    def test_page(self):
        src = open(os.path.join(ROOT, "Flask", "main.py"), encoding="utf-8").read()
        self.assertIn("setattr(sess, premium.WANT_ATTR, bool(isinstance(data, dict) and data.get('premium')))", src)
        agent_src = open(os.path.join(ROOT, "src", "agent.py"), encoding="utf-8").read()
        self.assertIn("plain_kwargs = premium.swap(name, first_provider, plain_kwargs, _sess())", agent_src)
        page = open(os.path.join(ROOT, "Flask", "templates", "chat.html"), encoding="utf-8").read()
        self.assertIn('{% include "_premium.html" %}', page)
        html = open(os.path.join(ROOT, "Flask", "templates", "_premium.html"), encoding="utf-8").read()
        js = "\n".join(re.findall(r"<script>([\s\S]*?)</script>", html))
        f = tempfile.NamedTemporaryFile("w", suffix=".js", delete=False)
        f.write(js)
        f.close()
        self.addCleanup(os.remove, f.name)
        try:
            ok = subprocess.run(["node", "--check", f.name], capture_output=True).returncode == 0
        except FileNotFoundError:
            self.skipTest("no node")
        self.assertTrue(ok)
        self.assertIn("body.premium = true", js)


if __name__ == "__main__":
    unittest.main()
