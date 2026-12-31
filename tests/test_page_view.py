"""A page the agent made, opened as a page (src/page_view.py): what goes into it,
who may open it, and, in a real browser, that it works and can't reach out.

    python -m unittest tests.test_page_view
"""
import http.server
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import src.page_view as pv      # noqa: E402

PAGE = """<!doctype html><html><head><title>Board &amp; bills</title><link rel="stylesheet" href="style.css">
<script defer src="app.js"></script></head><body><p id="n">0</p><img src="dot.svg"><script>
const tried={};
const t=(k,f)=>{try{tried[k]=f()}catch(e){tried[k]='refused'}};
t('cookie',()=>document.cookie); t('parent',()=>parent.document.body.innerHTML); t('kept',()=>parent.localStorage.length);
t('string',()=>"</scr"+"ipt><b>");
</script></body></html>"""
FILES = {"files/p/style.css": b"p{color:rgb(1, 2, 3)}", "files/p/dot.svg": b"<svg xmlns='http://www.w3.org/2000/svg'/>",
         "files/p/app.js": b"const n=Number(localStorage.getItem('n')||0)+1;localStorage.setItem('n',n);"
                           b"localStorage.other='x';document.getElementById('n').textContent=n+' '+localStorage.length;",
         "files/secret.css": b"SECRET"}


class Parts(unittest.TestCase):
    def test_what_it_names_beside_it_goes_in(self):
        out = pv.with_parts(PAGE, "files/p/index.html", FILES.get)
        self.assertIn("<style>p{color", out)
        self.assertIn("DOMContentLoaded", out)
        self.assertIn('src="data:image/svg+xml;base64,', out)

    def test_nothing_from_outside_its_folder(self):
        for link in ("../secret.css", "/files/secret.css", "https://a.example/x.css", "x/../../secret.css", "//a/b.css"):
            page = f'<link rel="stylesheet" href="{link}">'
            self.assertEqual(pv.with_parts(page, "files/p/index.html", FILES.get), page)

    def test_nothing_in_the_page_ends_the_tabs_script(self):
        out = pv.shell("bob", "files/p/index.html", "<title></title></script><script>alert(1)</script>")
        self.assertEqual(out.count("</script>"), 1)
        out = pv.shell("bob", "files/p/x.html", "<title>&lt;script&gt;x</title>")
        self.assertIn("<title>&lt;script&gt;x</title>", out)


class Route(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import Flask.main as main
        cls.main = main

    def setUp(self):
        self.root = tempfile.mkdtemp()
        os.makedirs(self.root + "/files/p")
        for name, data in {"files/p/index.html": PAGE.encode(), **FILES}.items():
            with open(os.path.join(self.root, name), "wb") as f:
                f.write(data)
        p = mock.patch.object(self.main, "_user_root", lambda name: os.path.realpath(self.root))
        p.start()
        self.addCleanup(p.stop)

    def get(self, path, ok=True):
        with mock.patch.object(self.main, "_files_user", lambda n: (n, None) if ok else (None, ("no", 401))):
            with self.main.app.test_request_context("/"):
                return self.main.app.make_response(self.main.api_user_page("bob", path))

    def test_opens_a_page_and_nothing_else(self):
        got = self.get("files/p/index.html")
        self.assertEqual((got.status_code, got.mimetype), (200, "text/html"))
        self.assertEqual(got.headers["X-Frame-Options"], "DENY")
        for path in ("files/p/app.js", "files/p/none.html", "files/../conversation.json", "../x.html", "conversation.html"):
            self.assertEqual(self.get(path).status_code, 404, path)
        self.assertEqual(self.get("files/p/index.html", ok=False).status_code, 401)


class InABrowser(unittest.TestCase):
    def test_works_and_cannot_reach_out(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("no Playwright")
        body = pv.shell("bob", "files/p/index.html", pv.with_parts(PAGE, "files/p/index.html", FILES.get)).encode()
        asked = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                asked.append((self.path, self.headers.get("Cookie")))
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                if self.path == "/":
                    self.send_header("Set-Cookie", "session=secret; SameSite=Lax; Path=/")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch()
            except Exception:                            # noqa: BLE001
                self.skipTest("no Chromium")
            tab = browser.new_page()
            for visit in (1, 2):
                tab.goto(f"http://127.0.0.1:{server.server_port}/")
                frame = tab.frames[1]
                frame.wait_for_function("document.getElementById('n').textContent!=='0'")
                self.assertEqual(frame.inner_text("#n"), f"{visit} 2")          # kept between visits
                tab.wait_for_timeout(150)
            self.assertEqual(tab.title(), "Board & bills")
            self.assertEqual(frame.evaluate("getComputedStyle(document.getElementById('n')).color"), "rgb(1, 2, 3)")
            tried = frame.evaluate("tried")
            self.assertEqual((tried["cookie"], tried["parent"], tried["kept"]), ("refused",) * 3)
            frame.evaluate(f"fetch('http://127.0.0.1:{server.server_port}/api',{{credentials:'include',mode:'no-cors'}})"
                           ".then(()=>1,()=>0)")
            self.assertEqual([c for path, c in asked if path == "/api"], [None])   # no login goes with it
            browser.close()


if __name__ == "__main__":
    unittest.main()
