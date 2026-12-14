"""Tests for the themes and the live eagle (src/themes.py, /themes, /eagle and
/api/theme in Flask/main.py), message reactions (Flask/templates/_reactions.html)
and citation cleanup (src/citation_marks.py).

Run from the repo root:  python -m unittest discover -s tests
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

PAGE = ('<html><head><title>FreeClaw · Chat</title><style>/* <body> */</style></head><body class="x">'
        '<span class="sb-brand">FreeClaw</span><img src="https://freeclaw.eedeb.dev/eagle.png">'
        '<p>FreeClaw is open source.</p></body></html>')


class TestRender(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import src.themes as themes
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import FreeClaw: {e}")
        cls.t = themes

    def setUp(self):
        env = mock.patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        for k in ("FC_THEME", "FC_WORDMARK", "FC_EAGLE"):
            os.environ.pop(k, None)

    def test_talon_by_default(self):
        out = self.t.render(PAGE)
        self.assertEqual(self.t.selected(), "talon")
        self.assertIn('/themes/talon/theme.css?v=', out)
        self.assertLess(out.index("/themes/talon/theme.css"), out.index("</head>"), "in the head, after its style")
        self.assertGreater(out.index("/themes/talon/theme.css"), out.index("</style>"))
        self.assertIn("/themes/talon/mark.png", out, "the logo swapped")
        self.assertIn('/eagle/talon-eagle.js?v=', out)
        self.assertNotIn("talon-outfit", out, "no costume")
        self.assertIn("<p>FreeClaw is open source.</p>", out, "prose isn't renamed")

    def test_holiday_on_top(self):
        os.environ["FC_THEME"] = "christmas"
        os.environ["FC_WORDMARK"] = "Talon"
        out = self.t.render(PAGE)
        self.assertLess(out.index("/themes/talon/theme.css"), out.index("/themes/christmas/theme.css"))
        self.assertIn('<meta name="talon-outfit" content="santa">', out)
        self.assertIn('class="xmas-snow"', out)
        self.assertLess(out.index('<body class="x">'), out.index("xmas-snow"), "inside the real body, not the CSS comment")
        self.assertIn('<span class="sb-brand">Talon</span>', out)
        self.assertIn("<title>Talon · Chat", out)
        self.assertIn("<p>FreeClaw is open source.</p>", out)

    def test_classic_and_off(self):
        os.environ["FC_THEME"] = "classic"
        self.assertEqual(self.t.render(PAGE), PAGE)
        os.environ["FC_THEME"] = "talon"
        os.environ["FC_EAGLE"] = "off"
        self.assertNotIn("talon-eagle.js", self.t.render(PAGE))
        os.environ["FC_THEME"] = "nope"
        self.assertEqual(self.t.selected(), "talon")
        os.environ["FC_WORDMARK"] = '<script>'
        self.assertIn('<span class="sb-brand">FreeClaw</span>', self.t.render(PAGE), "no markup as a name")

    def test_files_there(self):
        for key, spec in self.t.THEMES.items():
            if spec.get("classic"):
                continue
            self.assertTrue(os.path.exists(os.path.join(self.t.THEMES_DIR, key, "theme.css")), key)
            self.assertTrue(os.path.exists(os.path.join(self.t.THEMES_DIR, key, spec["logo"])), key)
        self.assertTrue(os.path.getsize(os.path.join(self.t.EAGLE_DIR, "talon-eagle.js")) > 100000)
        css = open(os.path.join(self.t.THEMES_DIR, "talon", "theme.css"), encoding="utf-8").read()
        for url in re.findall(r"url\(([^)\"']+)\)", css):
            self.assertTrue(os.path.exists(os.path.join(self.t.THEMES_DIR, "talon", url)), url)


class TestRoutes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, os.path.join(ROOT, "Flask"))
        try:
            import main
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import FreeClaw: {e}")
        cls.main = main

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.env = os.path.join(self.dir, ".env")
        open(self.env, "w").close()
        saved = {k: os.environ.get(k) for k in ("FC_THEME", "FC_WORDMARK", "FC_EAGLE")}
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
                                 for k, v in saved.items()])
        p = mock.patch.object(self.main, "_env_path", lambda: self.env)
        p.start()
        self.addCleanup(p.stop)
        self.client = self.main.app.test_client()

    def test_files(self):
        c = self.client
        self.assertEqual(c.get("/eagle/talon-eagle.js").status_code, 200)
        self.assertEqual(c.get("/themes/christmas/theme.css").status_code, 200)
        self.assertEqual(c.get("/themes/talon/fonts/geist.woff2").status_code, 200)
        self.assertEqual(c.get("/themes/talon/../../src/agent.py").status_code, 404)
        self.assertEqual(c.get("/themes/nope/theme.css").status_code, 404)
        self.assertIn("/themes/talon/theme.css", c.get("/login").get_data(as_text=True), "the login page too")

    def test_api(self):
        c = self.client
        self.assertEqual(c.get("/api/theme").status_code, 401)
        with c.session_transaction() as s:
            s["authenticated"] = True
            s["current_user"] = "themetest"
        d = c.post("/api/theme", json={"theme": "halloween", "eagle": False, "wordmark": "Talon"}).get_json()
        self.assertEqual((d["theme"], d["eagle"], d["wordmark"]), ("halloween", False, "Talon"))
        self.assertIn("FC_THEME=halloween", open(self.env).read())
        self.assertEqual(c.post("/api/theme", json={"theme": "nope"}).status_code, 400)
        self.assertEqual(c.post("/api/theme", json={"wordmark": "<b>"}).status_code, 400)
        self.assertIn({"key": "classic", "name": "Classic FreeClaw"}, d["themes"])


class TestReactionsAndCitations(unittest.TestCase):
    def test_reactions_partial(self):
        chat = open(os.path.join(ROOT, "Flask", "templates", "chat.html"), encoding="utf-8").read()
        self.assertIn('{% include "_reactions.html" %}', chat)
        self.assertGreater(chat.index('{% include "_reactions.html" %}'), chat.index('id="messages"'),
                           "after the messages it hooks into")
        html = open(os.path.join(ROOT, "Flask", "templates", "_reactions.html"), encoding="utf-8").read()
        js = "\n".join(re.findall(r"<script>([\s\S]*?)</script>", html))
        self.assertIn("'Reacted ' + e + ' to \\u201c'", js)
        f = tempfile.NamedTemporaryFile("w", suffix=".js", delete=False)
        f.write(js)
        f.close()
        self.addCleanup(os.remove, f.name)
        try:
            ok = subprocess.run(["node", "--check", f.name], capture_output=True).returncode == 0
        except FileNotFoundError:
            self.skipTest("no node")
        self.assertTrue(ok)

    def test_citations(self):
        import src.citation_marks as cm
        text = "Sunny today citeturn0search1. More."
        self.assertEqual(cm.strip(text), "Sunny today. More.")
        self.assertEqual(cm.strip("plain"), "plain")


if __name__ == "__main__":
    unittest.main()
