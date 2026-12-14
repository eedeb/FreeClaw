"""Tests for Connected apps (src/composio_apps.py): Composio's apps in the App
Store on the install's own key, as a "Composio" MCP server per user.

Run from the repo root:  python -m unittest discover -s tests
"""

import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


class FakeComposio:
    """Composio's API, as far as connected apps use it."""

    def __init__(self):
        self.calls, self.sessions, self.links = [], 0, {}
        self.status = None

    def __call__(self, method, url, json=None, params=None, timeout=None, headers=None):
        path = url.split("/api/v3.1/", 1)[1]
        self.calls.append((method, path, json, headers.get("x-api-key")))
        if self.status:
            return self.resp(self.status, {"error": {"message": "nope"}})
        if path == "toolkits":
            return self.resp(200, {"items": [
                {"slug": "gmail", "name": "Gmail", "composio_managed_auth_schemes": ["OAUTH2"],
                 "meta": {"logo": "https://logos.composio.dev/gmail.svg", "description": "Email",
                          "categories": [{"name": "Communication"}]}},
                {"slug": "weathermap", "name": "Weather", "no_auth": True},
                {"slug": "custom", "name": "Needs your own app", "auth_schemes": ["OAUTH2"]},
                {"slug": "old", "name": "Old", "deprecated": True, "no_auth": True}]})
        if method == "POST" and path == "tool_router/session":
            self.sessions += 1
            return self.resp(200, {"session_id": f"s{self.sessions}",
                                   "mcp": {"url": f"https://backend.composio.dev/tool_router/s{self.sessions}/mcp"}})
        if path.endswith("/link"):
            return self.resp(200, {"redirect_url": "https://connect.composio.dev/link/abc"})
        if path == "connected_accounts":
            return self.resp(200, {"items": [{"id": "ca_1", "toolkit": {"slug": s}, "status": "ACTIVE"}
                                             for s in self.links]})
        return self.resp(200, {})

    @staticmethod
    def resp(code, body):
        raw = json.dumps(body).encode()
        return types.SimpleNamespace(status_code=code, content=raw, json=lambda: body)


class TestComposioApps(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import src.composio_apps as ca
            import src.users as users
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import FreeClaw: {e}")
        cls.ca, cls.users = ca, users

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        p = mock.patch.object(self.users, "user_dir", lambda name: os.path.join(self.dir, name) + os.sep)
        p.start()
        self.addCleanup(p.stop)
        self.fake = FakeComposio()
        p = mock.patch.object(self.ca, "_http", self.fake)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ, {"COMPOSIO_API_KEY": "ak_test_key_123456"})
        p.start()
        self.addCleanup(p.stop)
        self.ca._catalog.update(at=0, items=[])

    def test_catalog(self):
        apps = self.ca.catalog()
        self.assertEqual([a["slug"] for a in apps], ["gmail"],
                         "retired, deprecated and bring-your-own-sign-in apps are left out")
        self.assertEqual(apps[0]["categories"], ["Communication"])
        self.assertEqual(self.fake.calls[0][3], "ak_test_key_123456", "the key goes in x-api-key")

    def test_connect_makes_the_server(self):
        self.assertIsNone(self.ca.server_for("ann"), "nothing until something is connected")
        url = self.ca.connect_link("ann", "Gmail", "http://fc.local/apps/connected")
        self.assertEqual(url, "https://connect.composio.dev/link/abc")
        body = self.fake.calls[0][2]
        self.assertEqual(body["user_id"], "freeclaw-ann")
        self.assertIn("weathermap", body["toolkits"]["disable"])
        s = self.ca.server_for("ann")
        self.assertEqual((s["name"], s["header"], s["token"]), ("Composio", "x-api-key", "ak_test_key_123456"))
        self.assertTrue(s["url"].endswith("/s1/mcp"))
        self.ca.connect_link("ann", "slack", "http://x")
        self.assertEqual(self.fake.sessions, 1, "one session per user")
        self.assertIsNone(self.ca.server_for("bob"), "each user their own")
        with mock.patch.dict(os.environ, {"COMPOSIO_API_KEY": "ak_other_key_999999"}):
            self.assertIsNone(self.ca.server_for("ann"), "a new key: the old project's session isn't used")
            self.ca.connect_link("ann", "gmail", "http://x")
            self.assertEqual(self.fake.sessions, 2)

    def test_switch_and_disconnect(self):
        self.ca.connect_link("ann", "gmail", "http://x")
        self.fake.links = {"gmail": 1}
        self.assertEqual(self.ca.set_enabled("ann", "gmail", False), ["gmail"])
        patch = self.fake.calls[-1]
        self.assertEqual((patch[0], patch[1]), ("PATCH", "tool_router/session/s1"))
        self.assertIn("gmail", patch[2]["toolkits"]["disable"])
        self.assertTrue(self.ca.disconnect("ann", "gmail"))
        self.assertIn(("DELETE", "connected_accounts/ca_1"), [(c[0], c[1]) for c in self.fake.calls])
        self.assertEqual(self.ca.switched_off("ann"), [], "connected again later, it starts on")
        with self.assertRaises(self.ca.ComposioError):
            self.ca.set_enabled("ann", "../etc", True)

    def test_errors(self):
        self.fake.status = 401
        with self.assertRaises(self.ca.ComposioError) as e:
            self.ca.catalog()
        self.assertIn("didn't accept", str(e.exception))
        self.assertEqual(self.ca.check_key("bad")[0], False)
        self.fake.status = 500
        self.assertEqual(self.ca.check_key("ok-but-down")[0], True, "only a refusal fails a key")
        with mock.patch.dict(os.environ, {"COMPOSIO_API_KEY": ""}):
            self.assertFalse(self.ca.enabled())

    def test_read_servers(self):
        self.ca.connect_link("ann", "gmail", "http://x")
        base = [{"name": "browser", "enabled": True}]
        fake = types.SimpleNamespace(read_servers=lambda user=None: list(base),
                                     read_prefs=lambda user: {})
        self.ca.install(fake)
        names = [s["name"] for s in fake.read_servers("ann")]
        self.assertEqual(names, ["browser", "Composio"], "beside the other servers")
        self.assertEqual([s["name"] for s in fake.read_servers()], ["browser"], "install-wide: not added")
        fake.read_prefs = lambda user: {"Composio": False}
        self.assertFalse(fake.read_servers("ann")[-1]["enabled"], "the sidebar switch")
        base.append({"name": "Composio", "url": "https://connect.composio.dev/mcp", "enabled": True})
        servers = fake.read_servers("ann")
        self.assertEqual([s["name"] for s in servers], ["browser", "Composio", "Composio apps"],
                         "their own Composio server keeps its name; connected apps sit beside it")
        self.assertEqual(servers[1]["url"], "https://connect.composio.dev/mcp")
        self.assertTrue(servers[2]["url"].endswith("/s1/mcp"))


class TestRoutes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from flask import Flask
            import src.composio_apps as ca
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import: {e}")
        cls.Flask, cls.ca = Flask, ca

    def test_routes(self):
        saved = {}
        app = self.Flask("t")
        self.ca.install_ui(app, lambda: "ann", lambda: True, write_env=saved.update)
        c = app.test_client()
        with mock.patch.dict(os.environ, {"COMPOSIO_API_KEY": ""}):
            self.assertEqual(c.get("/api/composio/apps").get_json()["enabled"], False)
            with mock.patch.object(self.ca, "check_key", lambda k: (False, "Composio didn't accept that key.")):
                r = c.post("/api/composio/key", json={"key": "bad_key_1234567"})
                self.assertEqual(r.status_code, 400)
            with mock.patch.object(self.ca, "check_key", lambda k: (True, "")):
                r = c.post("/api/composio/key", json={"key": "good_key_1234567"})
                self.assertEqual(r.get_json(), {"set": True, "hint": "4567"})
            self.assertEqual(saved, {"COMPOSIO_API_KEY": "good_key_1234567"})
            self.assertEqual(c.post("/api/composio/key", json={"key": "a b"}).status_code, 400)
        self.assertIn(b"Connected", c.get("/apps/connected").data)
        app2 = self.Flask("t2")
        self.ca.install_ui(app2, lambda: "ann", lambda: False)
        self.assertEqual(app2.test_client().get("/api/composio/apps").status_code, 401)

    def test_page(self):
        with open(os.path.join(ROOT, "Flask", "templates", "appstore.html"), encoding="utf-8") as f:
            page = f.read()
        self.assertIn('data-tab="apps"', page)
        self.assertIn('{% include "_composio_apps.html" %}', page)
        self.assertIn('data-tab="custom"', page, "custom MCP servers are still there")


if __name__ == "__main__":
    unittest.main()
