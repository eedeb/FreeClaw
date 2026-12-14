"""Tests for video calls (src/video_calls.py) and take_picture on them
(src/call_camera.py).

Run from the repo root:  python -m unittest discover -s tests
"""

import io
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
import urllib.error
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


class Upstream(io.BytesIO):
    def __init__(self, data):
        super().__init__(data)
        self.headers = {}


class TestVideoCalls(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from flask import Flask
            import src.users as users
            import src.video_calls as vc
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import: {e}")
        cls.Flask, cls.users, cls.vc = Flask, users, vc

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        p = mock.patch.object(self.users, "user_dir", lambda n: os.path.join(self.dir, n) + os.sep)
        p.start()
        self.addCleanup(p.stop)
        self.sent, self.key = [], "sk-test"
        app = self.Flask("t")
        app.add_url_rule("/login", "login", lambda: "login")

        def opener(req, timeout=None):
            self.sent.append((req.full_url, dict(req.headers), json.loads(req.data)))
            if self.fail:
                raise urllib.error.HTTPError(req.full_url, self.fail, "x", {}, io.BytesIO(
                    b'{"error": {"message": "Rate limit"}}'))
            return Upstream(b"\x01\x00" * 4800)
        self.fail = None
        self.vc.install(app, lambda: True, lambda: "Nova", key_of=lambda: self.key, opener=opener)
        self.c = app.test_client()

    def test_page(self):
        page = self.c.get("/call").get_data(as_text=True)
        self.assertIn("Nova", page)
        self.assertNotIn("{{AGENT}}", page)
        self.assertIn('src="call/talon.js?v=', page)
        self.assertEqual(self.c.get("/call/talon.js").status_code, 200, "eagle/talon-embed.js")

    def test_settings_and_voice(self):
        d = self.c.get("/api/voice").get_json()
        self.assertEqual((d["enabled"], d["voice"], d["model"]), (True, "cedar", "gpt-4o-mini-tts"))
        self.assertEqual(self.c.post("/api/voice", json={"voice": "marin", "camera": True}).get_json()["voice"], "marin")
        self.assertEqual(self.c.post("/api/voice", json={"voice": "alloy"}).status_code, 400)
        r = self.c.post("/api/voice/speak", json={"text": "Hello  there"})
        self.assertEqual((r.status_code, r.headers["X-Audio-Rate"], len(r.data)), (200, "24000", 9600))
        url, headers, body = self.sent[-1]
        self.assertEqual(url, "https://api.openai.com/v1/audio/speech")
        self.assertEqual(headers["Authorization"], "Bearer sk-test")
        self.assertEqual((body["voice"], body["input"], body["response_format"]), ("marin", "Hello there", "pcm"))

    def test_no_key_and_errors(self):
        self.fail = 429
        r = self.c.post("/api/voice/speak", json={"text": "hi"})
        self.assertEqual(r.status_code, 429)
        self.assertTrue(r.get_json()["out_of_credits"])
        self.key = None
        self.assertFalse(self.c.get("/api/voice").get_json()["enabled"], "the browser's voice, then")
        self.assertEqual(self.c.post("/api/voice/speak", json={"text": "hi"}).status_code, 403)

    def test_pages_wired(self):
        with open(os.path.join(ROOT, "Flask", "templates", "chat.html"), encoding="utf-8") as f:
            self.assertIn('id="video-call-btn"', f.read())
        with open(os.path.join(ROOT, "Flask", "templates", "settings.html"), encoding="utf-8") as f:
            self.assertIn('id="videocalls"', f.read())


class TestTakePicture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            sys.path.insert(0, os.path.join(ROOT, "Flask"))
            import main  # noqa: F401 — installs take_picture (Flask/main.py)
            import src.call_camera as cc
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import: {e}")
        cls.cc = cc

    def test_only_on_calls(self):
        self.assertTrue(self.cc.on_call([{"role": "user", "content": "📞 what is this?"}]))
        self.assertFalse(self.cc.on_call([{"role": "user", "content": "📞 hi"}, {"role": "user", "content": "typed"}]))
        import src.agent as agent
        self.assertIn("take_picture", [t["function"]["name"] for t in agent.build_file_tools()],
                      "always in the full list, for the cache")
        out = agent._run_tool("take_picture", {})
        self.assertIn("only on a video call", out)


if __name__ == "__main__":
    unittest.main()
