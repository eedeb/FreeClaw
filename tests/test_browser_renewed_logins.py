"""Logins kept current while the agent browses, the browser started ahead of
the first step, and steps that name what they act on.

    python -m unittest tests.test_browser_renewed_logins
"""
import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import src.browser_live as browser_live  # noqa: E402
import src.browser_profiles as profiles  # noqa: E402
import src.browser_server as bs  # noqa: E402


def cookie(name, value, domain=".shop.example", expires=-1):
    return {"name": name, "value": value, "domain": domain, "path": "/", "expires": expires}


class Context:
    def __init__(self, cookies):
        self.jar = cookies

    async def cookies(self):
        return list(self.jar)


class TestChanges(unittest.TestCase):
    def browser(self, cookies):
        b = bs.Browser(lambda *a: None)
        b.context = Context(cookies)
        b.alive = lambda: True
        return b

    def test_only_what_was_renewed_and_only_once(self):
        b = self.browser([cookie("sid", "1"), cookie("theme", "dark")])
        b.note_jar(b.context.jar)
        self.assertEqual(asyncio.run(b.login_changes()), [])
        b.context.jar = [cookie("sid", "2"), cookie("theme", "dark")]
        self.assertEqual([c["value"] for c in asyncio.run(b.login_changes())], ["2"])
        self.assertEqual(asyncio.run(b.login_changes()), [])

    def test_a_longer_life_counts_as_renewed(self):
        b = self.browser([cookie("sid", "1", expires=1000)])
        b.note_jar(b.context.jar)
        b.context.jar = [cookie("sid", "1", expires=1010)]
        self.assertEqual(asyncio.run(b.login_changes()), [])
        b.context.jar = [cookie("sid", "1", expires=90000)]
        self.assertEqual(len(asyncio.run(b.login_changes())), 1)

    def test_a_browser_that_started_signed_out_saves_nothing(self):
        b = self.browser([cookie("sid", "anonymous")])
        self.assertEqual(asyncio.run(b.login_changes()), [])


class TestSaving(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        p = mock.patch.object(profiles, "PROFILES_ROOT", self.root)
        p.start()
        self.addCleanup(p.stop)
        profiles.ensure_dir("ann")

    def saved(self):
        with open(profiles.state_path("ann"), encoding="utf-8") as f:
            return {(c["domain"], c["name"]): c["value"] for c in json.load(f)["cookies"]}

    def test_renewed_logins_replace_the_old_ones_and_keep_the_rest(self):
        profiles.write_state("ann", {"cookies": [cookie("sid", "1"), cookie("x", "1", "other.example")],
                                     "origins": [{"origin": "https://shop.example", "localStorage": []}]})
        self.assertTrue(profiles.renew("ann", [cookie("sid", "2"), cookie("csrf", "n", "www.shop.example")]))
        self.assertEqual(self.saved(), {(".shop.example", "sid"): "2", ("other.example", "x"): "1",
                                        ("www.shop.example", "csrf"): "n"})
        with open(profiles.state_path("ann"), encoding="utf-8") as f:
            self.assertEqual(len(json.load(f)["origins"]), 1)

    def test_a_site_never_signed_in_to_isnt_added(self):
        profiles.write_state("ann", {"cookies": [cookie("sid", "1")], "origins": []})
        self.assertFalse(profiles.renew("ann", [cookie("t", "1", ".elsewhere.example")]))
        self.assertEqual(list(self.saved()), [(".shop.example", "sid")])

    def test_cleared_logins_stay_cleared(self):
        profiles.write_state("ann", {"cookies": [cookie("sid", "1")], "origins": []})
        profiles.clear("ann")
        self.assertFalse(profiles.renew("ann", [cookie("sid", "2")]))
        self.assertFalse(profiles.has_state("ann"))

    def test_the_browsers_event_reaches_the_file(self):
        import src.browser_handoff as handoff
        profiles.write_state("ann", {"cookies": [cookie("sid", "1")], "origins": []})
        browser_live.publish("ann", types.SimpleNamespace(notify=lambda *a: True, alive=lambda: True), "logins",
                             {"renewed": True, "state_file": handoff.write_state_file(
                                 {"cookies": [cookie("sid", "2")]})})
        self.assertEqual(self.saved(), {(".shop.example", "sid"): "2"})


class TestNamed(unittest.TestCase):
    def tools(self, hits):
        t = bs.Tools(mock.MagicMock(), lambda *a: None)

        async def ensure():
            return None

        async def matches(page, text):
            return hits
        t.b.ensure, t._matches = ensure, matches
        return t

    def hit(self, text, x=10, y=20, on=True, interactive=True):
        return {"kind": "button", "text": text, "x": x, "y": y, "onScreen": on, "interactive": interactive}

    def named(self, hits, text="Continue"):
        return asyncio.run(self.tools(hits)._named(text))

    def test_the_one_exact_control(self):
        self.assertEqual(self.named([self.hit("Continue with Google", 5, 5), self.hit("Continue", 30, 40)]), (30, 40))

    def test_two_alike_are_never_guessed_between(self):
        out = self.named([self.hit("Continue", 1, 1), self.hit("Continue", 9, 9)])
        self.assertIn("Not clicked", out)

    def test_nothing_there(self):
        self.assertIn("nothing matching", self.named([]))


class TestWarm(unittest.TestCase):
    def test_not_offered_to_the_model(self):
        import src.mcp_client as mcp_client
        server = next(s for s in mcp_client.BUILTIN_SERVERS if s.get("needs_browser"))
        self.assertIn("warm", server["exclude_tools"])

    def test_only_when_the_message_needs_the_browser(self):
        try:
            import src.agent as agent
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import the agent: {e}")
        server = {"name": "browser", "builtin": True, "needs_browser": True}
        started = []
        with mock.patch.object(agent, "registry_for", lambda u: {"mcp_browser_click": {"server": server}}), \
                mock.patch.object(agent, "_tools_user", lambda: "ann"), \
                mock.patch.object(agent.mcp_client, "for_user", lambda s, u: s), \
                mock.patch.object(agent.mcp_client, "warm_browser", started.append), \
                mock.patch.object(agent.browser_live, "status", lambda u: {"live": False}):
            for p in (None, 0.45, 0.9):
                agent._warm_browser(types.SimpleNamespace(servers={"mcp:browser": p} if p else {}))
        self.assertEqual(len(started), 1)

    def test_it_doesnt_wait(self):
        import src.mcp_client as mcp_client
        with mock.patch.object(mcp_client, "call_tool", lambda *a: time.sleep(0.5)):
            began = time.monotonic()
            mcp_client.warm_browser({})
            self.assertLess(time.monotonic() - began, 0.2)


if __name__ == "__main__":
    unittest.main()
