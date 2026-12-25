"""Watched pages (src/watches.py): what counts as new, when the agent is woken,
a site that wants a person, the Tasks window's routes, and the browser's look()
against a real Chromium.

    python -m unittest tests.test_watches        (from the repo root)
"""
import asyncio
import json
import os
import shutil
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "Flask"))
os.environ["FC_WATCH_PRIVATE"] = "1"

try:
    import main
    import src.agent as agent
    import src.watches as watches
except Exception as e:                                       # pragma: no cover
    raise unittest.SkipTest(f"Couldn't import FreeClaw: {e}")

SITE = {"rows": [], "status": 200, "check": False, "scripted": False}
FILLER = "".join(f"<p>Guide to renting in the city, part {n}: what to ask before you sign.</p>" for n in range(30))


class Site(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        rows = "".join(f"<li><b>{p}</b> <span>{a}</span><br>1 bd<br>{d}</li>" for p, a, d in SITE["rows"])
        if self.path == "/rows":
            body, kind = rows, "text/html"
        elif self.path == "/moved":
            self.send_response(302)
            self.send_header("Location", "/")
            self.end_headers()
            return
        elif SITE["check"]:
            body, kind = "<title>Access denied</title><p>Press &amp; Hold to confirm you are a human</p>", "text/html"
        elif SITE["scripted"]:
            body, kind = ("<h1>Homes</h1><ul id=l></ul><script>fetch('/rows').then(r=>r.text())"
                          ".then(t=>{l.innerHTML=t})</script>"), "text/html"
        else:
            body, kind = f"<h1>Homes</h1><p>Updated {int(time.time()) % 50 + 2} min ago</p><ul>{rows}</ul>{FILLER}", "text/html"
        data = body.encode()
        self.send_response(SITE["status"])
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


ROWS = [("$1,900", "12 Oak St", "No pets"), ("$2,100", "4 Elm St", "Dogs OK")]
MATCH = ("$1,350", "88 Alder St", "Dogs OK")


def jev(p):
    return mock.patch.object(watches, "judge", side_effect=lambda *a: p)


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_address[1]}/"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        SITE.update(rows=list(ROWS), status=200, check=False, scripted=False)
        self.user = "watchtest-" + os.urandom(3).hex()
        os.makedirs(os.path.join(main.STATIC_DIR, self.user, "files"), exist_ok=True)
        self.addCleanup(shutil.rmtree, os.path.join(main.STATIC_DIR, self.user), True)
        p = mock.patch.object(watches, "look_in_browser", return_value=None)      # no browser, unless a test says
        self.browser = p.start()
        self.addCleanup(p.stop)

    def add(self, looking="a 1-bedroom under $1,400 that takes dogs"):
        w, said = watches.add(self.user, self.url, looking, "Homes")
        self.assertIsNotNone(w, said)
        return w["id"]

    def one(self):
        return watches.read(self.user)[0]


class TestWhatsNew(Base):
    def test_quiet_until_something_new(self):
        wid = self.add()
        with jev(0.9) as asked:
            for _ in range(4):
                self.assertEqual(watches.check(self.user, wid), "quiet")
            self.assertEqual(asked.call_count, 0, "nothing new: nothing is asked")
            SITE["rows"].insert(0, MATCH)
            self.assertEqual(watches.check(self.user, wid), "woke")
            text = asked.call_args[0][2]
        self.assertIn("$1,350", text)
        self.assertIn("88 Alder St", text)
        self.assertIn("Dogs OK", text, "said though it was on the page before")
        wake = watches.take_wakes(self.user)
        self.assertEqual(len(wake), 1)
        self.assertNotIn("\n", wake[0])
        self.assertIn("$1,350", wake[0])
        self.assertEqual(watches.take_wakes(self.user), [], "handed over once")
        with jev(0.9):
            self.assertEqual(watches.check(self.user, wid), "quiet")

    def test_new_but_not_it(self):
        wid = self.add()
        SITE["rows"].insert(0, ("$3,000", "1 Pine St", "No pets"))
        with jev(0.05):
            self.assertEqual(watches.check(self.user, wid), "quiet")
        self.assertEqual(watches.take_wakes(self.user), [])

    def test_no_jev_wakes_anyway(self):
        wid = self.add()
        SITE["rows"].insert(0, MATCH)
        with jev(None):
            self.assertEqual(watches.check(self.user, wid), "woke")

    def test_a_told_listing_that_flickers_is_told_once(self):
        wid = self.add()
        with jev(0.9):
            SITE["rows"].insert(0, MATCH)
            self.assertEqual(watches.check(self.user, wid), "woke")
            SITE["rows"].pop(0)
            for _ in range(5):
                watches.check(self.user, wid)
            SITE["rows"].insert(0, MATCH)
            self.assertEqual(watches.check(self.user, wid), "quiet")

    def test_a_told_listing_still_there_is_never_told_again(self):
        wid, real = self.add(), time.time
        with jev(0.9):
            SITE["rows"].insert(0, MATCH)
            self.assertEqual(watches.check(self.user, wid), "woke")
            for hours in (20, 40, 100):                    # looks far apart, one failing between
                with mock.patch.object(watches.time, "time", lambda h=hours: real() + h * 3600):
                    self.assertEqual(watches.check(self.user, wid), "quiet", f"{hours} hours on")
                SITE["status"] = 500
                with mock.patch.object(watches.time, "time", lambda h=hours: real() + h * 3600 + 900):
                    self.assertEqual(watches.check(self.user, wid), "failed")
                SITE["status"] = 200
            SITE["rows"].pop(0)
            with mock.patch.object(watches.time, "time", lambda: real() + 101 * 3600):
                self.assertEqual(watches.check(self.user, wid), "quiet")
            SITE["rows"].insert(0, MATCH)
            with mock.patch.object(watches.time, "time", lambda: real() + 130 * 3600):
                self.assertEqual(watches.check(self.user, wid), "woke", "gone more than a day: news again")

    def test_back_after_a_while_is_new(self):
        SITE["rows"].insert(0, MATCH)
        wid = self.add()
        with jev(0.9):
            SITE["rows"].pop(0)
            for _ in range(watches.RECENT_LOOKS + 1):
                self.assertEqual(watches.check(self.user, wid), "quiet")
            SITE["rows"].insert(0, MATCH)
            self.assertEqual(watches.check(self.user, wid), "woke")

    def test_a_page_that_never_settles_rests(self):
        wid = self.add()
        with jev(0.9):
            for n in range(watches.MAX_WAKES):
                SITE["rows"].insert(0, (f"${1000 + n}", f"{n} New St", "Dogs OK"))
                self.assertEqual(watches.check(self.user, wid), "woke")
        self.assertGreater(self.one()["next"], time.time() + 20 * 3600)

    def test_no_page_text_kept(self):
        self.add()
        with open(watches.path_for(self.user)) as f:
            self.assertNotIn("Oak St", f.read())


class TestTrouble(Base):
    def test_human_check_tells_them_once_then_recovers(self):
        self.browser.side_effect = lambda u, url: {"text": "Homes " * 400, "status": 200, "check": False}
        SITE["status"] = 403
        wid = self.add()
        self.assertEqual(self.one()["how"], "browser")
        self.browser.side_effect = lambda u, url: {"text": "Press & Hold", "status": 403, "check": True}
        self.assertEqual(watches.check(self.user, wid), "blocked")
        self.assertEqual(self.one()["status"], "needs_you")
        self.assertEqual(len(watches.take_wakes(self.user)), 1)
        self.assertEqual(watches.check(self.user, wid), "blocked")
        self.assertEqual(watches.take_wakes(self.user), [], "said once")
        self.browser.side_effect = lambda u, url: {"text": "Homes " * 400, "status": 200, "check": False}
        self.assertEqual(watches.check(self.user, wid), "quiet")
        self.assertEqual(self.one()["status"], "watching")

    def test_refused_plain_request_moves_to_the_browser(self):
        wid = self.add()
        self.assertEqual(self.one()["how"], "page")
        SITE["status"] = 403
        self.assertEqual(watches.check(self.user, wid), "later")
        self.browser.side_effect = lambda u, url: {"text": "Different\nlines\n" * 200, "status": 200}
        with jev(0.9):
            self.assertEqual(watches.check(self.user, wid), "quiet", "starts over, not all of it new")

    def test_an_outage_isnt_news(self):
        wid = self.add()
        SITE["status"] = 500
        for _ in range(3):
            self.assertEqual(watches.check(self.user, wid), "failed")
        self.assertEqual(watches.take_wakes(self.user), [])
        SITE["status"] = 200
        with jev(0.9):
            self.assertEqual(watches.check(self.user, wid), "quiet")

    def test_a_page_its_scripts_fill_is_read_in_the_browser(self):
        SITE["scripted"] = True
        self.browser.side_effect = lambda u, url: {"text": "Homes\n$1,900\n12 Oak St\n1 bd\nNo pets", "status": 200}
        self.add()
        self.assertEqual(self.one()["how"], "browser")

    def test_busy_browser_waits(self):
        SITE["scripted"] = True
        self.browser.side_effect = lambda u, url: {"text": "Homes\n$1,900\n12 Oak St", "status": 200}
        wid = self.add()
        self.browser.side_effect = lambda u, url: {"busy": True}
        self.assertEqual(watches.check(self.user, wid), "later")
        self.assertEqual(self.one()["status"], "watching")


class TestAddresses(Base):
    def test_only_the_public_web(self):
        with mock.patch.dict(os.environ, {"FC_WATCH_PRIVATE": "0"}):
            for bad in ("http://127.0.0.1/", "http://localhost:7000/x", "http://169.254.169.254/latest", "http://10.0.0.5",
                        "file:///etc/passwd", "http://[::1]/", "http://u:p@example.com/", "ftp://example.com", "",
                        "http://0x7f000001/", "http://2130706433/"):
                self.assertIsNone(watches.clean_url(bad)[0], bad)
            with self.assertRaises(watches.Unreadable):
                watches.fetch(self.url)

    def test_redirects_are_followed_and_checked(self):
        self.assertIn("12 Oak St", watches.fetch(self.url + "moved"))
        real = watches._public
        with mock.patch.object(watches, "_public", side_effect=[True, False]):
            with self.assertRaises(watches.Unreadable):
                watches.fetch(self.url + "moved")
        self.assertIs(watches._public, real)


class TestToolsAndWindow(Base):
    def test_tools(self):
        out = watches.run_tool(self.user, "watch_page", {"url": self.url, "looking_for": "x", "name": "Homes"})
        self.assertIn("every 15 minutes", out)
        self.assertIn("Homes", watches.prompt_block(self.user))
        self.assertIn("already", watches.run_tool(self.user, "watch_page", {"url": self.url, "looking_for": "X", "name": "b"}))
        self.assertTrue(watches.run_tool(self.user, "stop_watching", {"match": "nope"}).startswith("Error"))
        self.assertIn("Stopped", watches.run_tool(self.user, "stop_watching", {"match": "homes"}))
        self.assertEqual(watches.prompt_block(self.user), "")
        names = {t["function"]["name"] for t in agent.build_file_tools()}
        self.assertLessEqual({"watch_page", "stop_watching"}, names)

    def test_most_at_once(self):
        with mock.patch.object(watches, "limits", return_value={"max": 1, "every": 900}):
            self.add()
            self.assertIsNone(watches.add(self.user, self.url, "other")[0])

    def client(self, user):
        c = main.app.test_client()
        with c.session_transaction() as s:
            s["authenticated"], s["current_user"] = True, user
        return c

    def test_window(self):
        c = self.client(self.user)
        self.assertIn(b'data-tab="watching"', c.get(f"/schedule?user={self.user}&tab=watching").data)
        r = c.post("/api/watches", json={"user": self.user, "url": self.url, "looking_for": "a price drop"})
        self.assertEqual(r.status_code, 200)
        w = r.get_json()["watches"][0]
        self.assertNotIn("seen", w)
        self.assertEqual(c.post("/api/watches", json={"user": self.user, "url": "", "looking_for": "x"}).status_code, 400)
        c.post("/api/watches", json={"user": self.user, "id": w["id"]})
        self.assertEqual(watches.due(self.user), [w["id"]])
        self.assertEqual(c.delete(f"/api/watches?user={self.user}&id={w['id']}").get_json()["watches"], [])
        self.assertNotEqual(main.app.test_client().get(f"/api/watches?user={self.user}").status_code, 200)

    def test_found_wakes_the_agent(self):
        self.add()
        SITE["rows"].insert(0, MATCH)
        watches.due_now(self.user, self.one()["id"])
        heard = []

        def turn(user_input=None, ping=False, **kw):
            heard.append((user_input, ping))
            yield {"type": "text", "text": "One just got listed."}
        with jev(0.9):
            watches.run_due([self.user], lambda n: main.sessions.use(main.sessions.for_user(n)))
        with mock.patch.object(main, "list_users", return_value=[self.user]), \
                mock.patch.object(main.agent, "agent_stream", turn):
            main._fire_due_pings(wait=True)
        self.assertEqual(len(heard), 1)
        self.assertTrue(heard[0][1])
        self.assertIn("Routine: Watching.", heard[0][0])
        self.assertIn("$1,350", heard[0][0])
        entry = main.activity.read(main.activity.path_for(self.user))[-1]
        self.assertEqual(entry["title"], "Watching")


class TestLook(Base):
    """The browser's own part, in a real Chromium."""

    def test_look(self):
        import src.browser_server as bs
        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as p:
                if not os.path.exists(p.chromium.executable_path):
                    raise RuntimeError
        except Exception:                                    # noqa: BLE001
            self.skipTest("no Chromium")
        events = []

        async def go():
            b = bs.Browser(lambda *a: events.append(a))
            t = bs.Tools(b, lambda *a: events.append(a))
            try:
                SITE["scripted"] = True
                got = json.loads((await t.t_look(self.url))[0]["text"])
                closed = not b.alive()
                page = await b.ensure()
                await page.goto(self.url + "rows")
                again = json.loads((await t.t_look(self.url))[0]["text"])
                same = b.current() is page and not b.new_tab and len(b.context.pages) == 1
                SITE.update(scripted=False, check=True, status=403)
                blocked = json.loads((await t.t_look(self.url))[0]["text"])
                return got, closed, again, same, blocked
            finally:
                await b.close()
        got, closed, again, same, blocked = asyncio.run(go())
        self.assertIn("12 Oak St", got["text"], "what the page's script brought")
        self.assertFalse(got["check"])
        self.assertTrue(closed, "a browser nobody was using is closed again")
        self.assertIn("12 Oak St", again["text"])
        self.assertTrue(same, "the agent's own tab is where it was")
        self.assertEqual((blocked["status"], blocked["check"]), (403, True))


if __name__ == "__main__":
    unittest.main()
