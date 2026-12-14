"""Tests for quick setup (src/quick_setup.py, /api/quick-setup and /api/advisor
in Flask/main.py), prompt caching on OpenAI's own endpoint (agent._send,
responses_api CACHE_*), and thinking hard (src/thinking.py).

Run from the repo root:  python -m unittest discover -s tests
"""

import os
import shutil
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


class TestPlan(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import src.quick_setup as qs
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import FreeClaw: {e}")
        cls.qs = qs

    def test_first_and_the_rest_kept(self):
        groq = {"name": "Groq", "url": "https://api.groq.com/openai/v1", "key": "g", "model": "m", "enabled": True}
        providers, env, vision = self.qs.plan("openai", "sk-abc", [groq])
        self.assertEqual(providers[0]["url"], "https://api.openai.com/v1")
        self.assertEqual((providers[0]["model"], providers[0]["api"], providers[0]["key"]),
                         ("gpt-6-luna", "responses", "sk-abc"))
        self.assertEqual(providers[1], groq, "the others stay, as fallbacks")
        self.assertEqual(env[self.qs.ADVISOR_ENV], "on")
        self.assertEqual(env[self.qs.ADVISOR_MODEL_ENV], "gpt-6.2-sol")
        self.assertEqual(env[self.qs.PREMIUM_MODEL_ENV], "gpt-6.1-terra")
        self.assertEqual(env[self.qs.PREMIUM_PROVIDER_ENV], "OpenAI", "Terra asked of the same provider")
        self.assertEqual(vision, "OpenAI")

    def test_again_replaces_not_duplicates(self):
        old = {"name": "my openai", "url": "https://api.openai.com/v1/", "key": "old", "model": "x", "enabled": False}
        providers, _env, vision = self.qs.plan("openai", "sk-new", [old])
        self.assertEqual(len(providers), 1)
        self.assertEqual((providers[0]["name"], providers[0]["key"], providers[0]["enabled"]),
                         ("my openai", "sk-new", True))
        self.assertEqual(vision, "my openai")

    def test_name_clash(self):
        other = {"name": "OpenAI", "url": "https://proxy.example/v1", "key": "k", "model": "m"}
        providers, _env, _v = self.qs.plan("openai", "sk", [other])
        self.assertEqual(providers[0]["name"], "OpenAI (quick setup)")

    def test_keys(self):
        with self.assertRaises(self.qs.SetupError):
            self.qs.clean_key("", "OpenAI")
        with self.assertRaises(self.qs.SetupError):
            self.qs.clean_key("sk 'x", "OpenAI")
        self.assertEqual(self.qs.clean_key("  sk-1  ", "OpenAI"), "sk-1")
        refused = lambda *a, **k: SimpleNamespace(status_code=401)   # noqa: E731
        self.assertFalse(self.qs.check_key("openai", "sk", get=refused)[0])
        fine = lambda *a, **k: SimpleNamespace(status_code=200)      # noqa: E731
        self.assertTrue(self.qs.check_key("openai", "sk", get=fine)[0])

        def down(*a, **k):
            raise OSError("no network")
        self.assertTrue(self.qs.check_key("openai", "sk", get=down)[0], "can't check: let it through")

    def test_status(self):
        prov = [{"name": "OpenAI", "url": "https://api.openai.com/v1", "key": "sk-0123456789abcd", "model": "gpt-6-luna"}]
        st = self.qs.status({"FC_QUICK_SETUP": "openai", "FC_ADVISOR": "on", "FC_ADVISOR_MODEL": "gpt-6.2-sol"}, prov, "jk")
        self.assertEqual((st["preset"], st["provider"], st["key_hint"], st["jev"], st["advisor"]),
                         ("openai", "OpenAI", "abcd", True, True))
        self.assertTrue(any(p["id"] == "openai" for p in st["presets"]))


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
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.env = os.path.join(self.dir, ".env")
        with open(self.env, "w") as f:
            f.write("PROVIDER_NAMES='[\"Groq\"]'\nPROVIDER_URLS='[\"https://api.groq.com/openai/v1\"]'\n"
                    "PROVIDER_KEYS='[\"gk\"]'\nPROVIDER_MODELS='[\"m\"]'\nPROVIDER_ENABLED='[true]'\n")
        saved = {k: os.environ.get(k) for k in ("FC_ADVISOR", "FC_ADVISOR_MODEL", "FC_PREMIUM_MODEL",
                                                 "FC_QUICK_SETUP", "VISION_PROVIDER", "JEV_API_KEY")}
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
                                 for k, v in saved.items()])
        for p in (mock.patch.object(self.main, "_env_path", lambda: self.env),
                  mock.patch.object(self.agent, "_ENV_PATH", self.env),
                  mock.patch.object(self.agent, "invalidate_tools", lambda *a, **k: None)):
            p.start()
            self.addCleanup(p.stop)
        self.client = self.main.app.test_client()
        with self.client.session_transaction() as s:
            s["authenticated"] = True
            s["current_user"] = "qs-test"

    def test_setup(self):
        with mock.patch.object(self.main.quick_setup, "check_key", lambda *a: (True, "")), \
                mock.patch.object(self.main.jev, "check_key", lambda k: (True, "")):
            r = self.client.post("/api/quick-setup", json={"preset": "openai", "key": "sk-test-0123456789",
                                                            "jev_key": "jev-0123456789"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        providers = self.agent.read_providers()
        self.assertEqual([p["name"] for p in providers], ["OpenAI", "Groq"])
        self.assertEqual((providers[0]["model"], providers[0]["api"]), ("gpt-6-luna", "responses"))
        env = self.main._read_env()
        self.assertEqual((env["FC_ADVISOR"], env["FC_ADVISOR_MODEL"], env["FC_PREMIUM_MODEL"], env["VISION_PROVIDER"],
                          env["JEV_API_KEY"]), ("on", "gpt-6.2-sol", "gpt-6.1-terra", "OpenAI", "jev-0123456789"))
        st = self.client.get("/api/quick-setup").get_json()
        self.assertEqual((st["preset"], st["provider"]), ("openai", "OpenAI"))
        self.assertNotIn("sk-test-0123456789", r.get_data(as_text=True), "a key never comes back")

    def test_refused(self):
        with mock.patch.object(self.main.quick_setup, "check_key", lambda *a: (False, "OpenAI didn't accept that key.")):
            r = self.client.post("/api/quick-setup", json={"preset": "openai", "key": "sk-bad"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual([p["name"] for p in self.agent.read_providers()], ["Groq"], "nothing saved")
        self.assertEqual(self.client.post("/api/quick-setup", json={"preset": "nope", "key": "x"}).status_code, 400)
        self.assertEqual(self.client.post("/api/quick-setup", json={"preset": "openai"}).status_code, 400)
        anon = self.main.app.test_client()
        self.assertEqual(anon.get("/api/quick-setup").status_code, 401)

    def test_advisor(self):
        r = self.client.post("/api/advisor", json={"on": True, "model": "gpt-6.2-sol"})
        self.assertEqual(r.get_json(), {"on": True, "model": "gpt-6.2-sol"})
        self.assertEqual(self.client.post("/api/advisor", json={"on": "yes"}).status_code, 400)
        r = self.client.post("/api/advisor", json={"on": False})
        self.assertFalse(r.get_json()["on"])


class TestCaching(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import src.agent as agent
            import src.responses_api as responses_api
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import FreeClaw: {e}")
        cls.agent, cls.r = agent, responses_api

    def test_build_request(self):
        req = self.r.build_request({"model": "gpt-6-luna", "messages": [{"role": "user", "content": "hi"}],
                                    self.r.CACHE_KEY_KWARG: "fc-abc", self.r.CACHE_RETENTION_KWARG: "24h"})
        self.assertEqual((req["prompt_cache_key"], req["prompt_cache_retention"]), ("fc-abc", "24h"))
        plain = self.r.build_request({"model": "x", "messages": [{"role": "user", "content": "hi"}]})
        self.assertNotIn("prompt_cache_key", plain)
        self.assertNotIn("prompt_cache_retention", plain)

    def test_send_tags_openai_only(self):
        seen = []
        openai = SimpleNamespace(base_url="https://api.openai.com/v1/")
        other = SimpleNamespace(base_url="https://api.groq.com/openai/v1")
        kwargs = {"model": "gpt-6-luna", "messages": [], "tools": [{"type": "function"}]}
        with mock.patch.object(self.agent.responses_api, "create", lambda c, k: seen.append(k)), \
                mock.patch.object(self.agent, "_sess", lambda: SimpleNamespace(name="alice")), \
                mock.patch.object(self.agent, "_cache_wait", lambda name, **k: 0.0):
            self.agent._send(openai, "responses", dict(kwargs))
            self.agent._send(other, "responses", dict(kwargs))
            self.agent._send(openai, "responses", {**kwargs, "model": "gpt-4.1"})
        self.assertTrue(seen[0][self.r.CACHE_KEY_KWARG].startswith("fc-"))
        self.assertNotIn("alice", seen[0][self.r.CACHE_KEY_KWARG], "never the name itself")
        self.assertEqual(seen[0][self.r.CACHE_RETENTION_KWARG], "24h")
        self.assertNotIn(self.r.CACHE_KEY_KWARG, seen[1], "another provider: as before")
        self.assertNotIn(self.r.CACHE_RETENTION_KWARG, seen[2], "retention only asked of GPT-6")

    def test_gap(self):
        slept = []
        self.agent._cache_last.pop("bob", None)
        self.assertEqual(self.agent._cache_wait("bob", gap=2.0, sleep=slept.append), 0.0)
        waited = self.agent._cache_wait("bob", gap=2.0, sleep=slept.append)
        self.assertGreater(waited, 1.5)
        self.assertEqual(self.agent._cache_wait("bob", gap=0, sleep=slept.append), 0.0)


class TestThinking(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import src.thinking as thinking
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import FreeClaw: {e}")
        cls.t = thinking

    def fake(self):
        sess = SimpleNamespace(name="u", depth=0)
        seen = []

        def stream(user_input=None, tool_input=None, ping=False):
            seen.append(getattr(sess, "fc_hard", False))
            yield {"type": "x"}
        agent = SimpleNamespace(agent_stream=stream, _sess=lambda: sess)
        return agent, sess, seen

    def test_failures_move_it_up(self):
        agent, sess, seen = self.fake()
        self.t.install(agent)
        list(agent.agent_stream("hi"))
        list(agent.agent_stream(tool_input="Error: nope"))     # outside a turn: not counted
        self.assertFalse(sess.fc_hard)
        sess.fc_think, sess.fc_fails, sess.fc_hard = "chat", 0, False
        list(agent.agent_stream(tool_input="Error: nope"))
        self.assertFalse(sess.fc_hard)
        list(agent.agent_stream(tool_input="Tool reported an error: 500"))
        self.assertTrue(sess.fc_hard)
        self.assertEqual(self.t.effort_for(sess, {"tools": [1]}), self.t.HARD_EFFORT)
        self.assertIsNone(self.t.effort_for(sess, {}), "a helper request stays at low")
        self.assertFalse(self.t.failed("This was NOT done: it needs your approval"))

    def test_jev_question(self):
        agent, sess, _ = self.fake()
        asked = []
        jev = SimpleNamespace(ask=lambda state, q, *a, **k: asked.append(q) or
                              {"tag": {"choice": "code"}, "effort": {"probabilities": {"hard": 0.8}}})
        self.t.install(agent, jev)
        sess.fc_think, sess.fc_hard = "chat", False
        answers = jev.ask("s", {"tag": {}})
        self.assertIn("effort", asked[-1])
        self.assertNotIn("effort", answers, "the extra answer doesn't reach routing")
        self.assertTrue(sess.fc_hard)
        sess.fc_think, sess.fc_hard = "quiet", False             # a scheduled task: failures only
        jev.ask("s", {"tag": {}})
        self.assertNotIn("effort", asked[-1])
        self.assertFalse(sess.fc_hard)
        with mock.patch.dict(os.environ, {"FC_THINKING": "off"}):
            sess.fc_hard = True
            self.assertIsNone(self.t.effort_for(sess, {"tools": [1]}))


if __name__ == "__main__":
    unittest.main()
