"""Several files with one message: what the agent and the checks read, and the
chat page picking, sending and drawing them in a real Chromium.

    python -m unittest tests.test_many_files        (from the repo root)
"""
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "Flask"))

from PIL import Image  # noqa: E402
from src import agent, jev, this_request  # noqa: E402


def tags(*names):
    return "\n".join(f'[File uploaded: "{n}" → static/u/files/{n}]' for n in names)


def picture(color, size=(300, 200)):
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


class TestReading(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp() + os.sep
        self.addCleanup(shutil.rmtree, self.dir, True)
        for n in range(12):
            with open(f"{self.dir}{n}.png", "wb") as f:
                f.write(picture((n * 20, 0, 0)))
        with open(self.dir + "n.txt", "w") as f:
            f.write("hi")
        for p in (mock.patch.object(agent, "_sees_images", return_value=True),):
            p.start()
            self.addCleanup(p.stop)

    def attach(self, content):
        msg = {"role": "user", "content": content}
        agent._attach_upload(msg, self.dir)
        return msg

    def test_every_picture_goes_in_order(self):
        msg = self.attach(tags("2.png", "n.txt", "0.png", "gone.png") + "\n\nWhich?")
        want = [agent._image_data_url(f"{self.dir}{n}.png")[0] for n in (2, 0)]
        self.assertEqual(msg["images"], want)
        out = agent._with_tool_images([msg])[1]["content"]
        self.assertEqual(out[0]["text"], "The images they sent, in order:")
        self.assertEqual([p["image_url"]["url"] for p in out[1:]], want)

    def test_at_most_ten(self):
        self.assertEqual(len(self.attach(tags(*(f"{n}.png" for n in range(12))))["images"]), 10)

    def test_a_tag_further_down_is_words(self):
        self.assertNotIn("images", self.attach("look:\n" + tags("1.png")))

    def test_checks_see_the_words(self):
        said = tags(*(f"{n}.png" for n in range(10))) + "\n\nWhich of these is the best?\nThe blue one?"
        short = this_request.words(said)
        self.assertEqual(short, "[10 files sent: 0.png, 1.png, 2.png and 7 more] "
                                "Which of these is the best?\nThe blue one?")
        for same in ("just words", tags("1.png") + "\n\nWhat is it?", ""):
            self.assertEqual(this_request.words(same), same)
        cands = jev.candidates([{}, {"role": "user", "content": said}, {}], 2)
        self.assertIn("Which of these", jev.one_line(cands[0][2], jev.STATE_CLIP))

    def test_old_pictures_go_first_and_the_newest_stay(self):
        def left(*sizes):
            msgs = [{"images": ["x"] * n} for n in sizes]
            agent._prune_history_images(msgs)
            return [len(m.get("images") or ()) for m in msgs]
        self.assertEqual(left(*[1] * 8), [1] * 8)
        self.assertEqual(left(*[1] * 9), [0] * 6 + [1] * 3)       # as before
        self.assertEqual(left(10, 1, 1, 1), [10, 1, 1, 1])        # still looking at what was sent
        self.assertEqual(left(10, 10), [10, 10])
        self.assertEqual(left(10, 10, 10), [0, 0, 10])
        self.assertEqual(left(10, 10, 2, 3), [0, 0, 2, 3])


def _chromium():
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            pw.chromium.launch(headless=True).close()
        return True
    except Exception:                                    # noqa: BLE001
        return False


@unittest.skipUnless(_chromium(), "needs playwright and Chromium")
class TestPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import main
        except Exception as e:                           # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import Flask/main.py: {e}")
        from playwright.sync_api import sync_playwright
        from werkzeug.serving import make_server
        cls.main = main
        cls.user = "filestest-" + os.urandom(3).hex()
        cls.files = os.path.join(main.STATIC_DIR, cls.user, "files")
        os.makedirs(cls.files, exist_ok=True)
        cls.addClassCleanup(shutil.rmtree, os.path.dirname(cls.files), True)
        cls.server = make_server("127.0.0.1", 0, main.app, threaded=True)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.server.shutdown)
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"
        client = main.app.test_client()
        with client.session_transaction() as s:
            s["authenticated"] = True
            s["current_user"] = cls.user
        cookie = client.get_cookie(main.app.config.get("SESSION_COOKIE_NAME", "session"))
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = cls.pw.chromium.launch(headless=True)
        cls.addClassCleanup(cls.browser.close)
        cls.context = cls.browser.new_context(viewport={"width": 1100, "height": 800})
        cls.context.add_cookies([{"name": cookie.key, "value": cookie.value, "url": cls.url}])

    def setUp(self):
        self.page = self.context.new_page()
        self.addCleanup(self.page.close)
        self.errors, self.sent = [], []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))

        def chat(route):
            if route.request.method != "POST":
                return route.continue_()
            self.sent.append(json.loads(route.request.post_data)["message"])
            route.fulfill(content_type="text/event-stream", body='data: {"type": "nothing"}\n\n')
        self.page.route("**/chat", chat)
        self.page.goto(f"{self.url}/chat?user={self.user}", wait_until="domcontentloaded")
        self.page.wait_for_function("typeof marked !== 'undefined'")

    def pick(self, *files):
        with self.page.expect_file_chooser() as chooser:
            self.page.click("#upload-btn")
        self.assertTrue(chooser.value.is_multiple())
        chooser.value.set_files([{"name": n, "mimeType": m, "buffer": b} for n, m, b in files])

    def ready(self):
        self.page.wait_for_function("!document.querySelector('.file-preview.uploading')")

    def pictures(self, n):
        return [(f"p{i}.png", "image/png", picture((i * 20, 80, 160))) for i in range(n)]

    def test_pick_drop_one_and_send(self):
        page = self.page
        self.pick(*self.pictures(3))
        self.ready()
        self.pick(("notes.txt", "text/plain", b"hi"), ("p3.png", "image/png", picture((9, 9, 9))))
        self.ready()
        self.assertEqual(page.locator(".file-preview").count(), 5)
        self.assertEqual(page.locator(".file-preview.picture").count(), 4)
        page.locator(".file-remove-btn").nth(1).click()
        if os.environ.get("FC_SHOTS"):
            page.screenshot(path=os.path.join(os.environ["FC_SHOTS"], "picked.png"))
        page.fill("#user-input", "Which is best?")
        page.click("#send-btn")
        page.wait_for_selector(".message.user .msg-images .msg-image")
        files, words = this_request.uploads(self.sent[0])
        self.assertEqual([n for n, _ in files], ["p0.png", "p2.png", "notes.txt", "p3.png"])
        self.assertEqual(words, "Which is best?")
        for _n, path in files:
            self.assertTrue(os.path.isfile(os.path.join(self.files, os.path.basename(path))))
        self.assertEqual(page.locator(".message.user .msg-image").count(), 3)
        self.assertEqual(page.locator(".message.user .msg-caption").inner_text(), "Which is best?")
        self.assertEqual(page.locator(".file-preview").count(), 0)
        if os.environ.get("FC_SHOTS"):
            page.wait_for_function("[...document.querySelectorAll('.msg-image')].every(i => i.complete && i.naturalWidth)")
            page.screenshot(path=os.path.join(os.environ["FC_SHOTS"], "sent.png"))
        self.assertEqual(self.errors, [])

    def test_one_is_as_it_was(self):
        self.pick(*self.pictures(1))
        self.ready()
        self.page.click("#send-btn")
        self.page.wait_for_selector(".message.user .msg-image")
        self.assertRegex(self.sent[0], r'^\[File uploaded: "p0\.png" → static/\S+\.png\]$')
        self.assertEqual(self.page.locator(".msg-images").count(), 0)

    def test_more_than_ten(self):
        self.pick(*self.pictures(12))
        self.ready()
        self.assertEqual(self.page.locator(".file-preview").count(), 10)
        self.assertIn("so 2 were left out", self.page.locator(".sys-note").last.inner_text())

    def test_one_that_fails_is_left_behind(self):
        self.page.route("**/upload", lambda r: r.fulfill(json={"error": "That's too big."})
                        if b"bad.png" in r.request.post_data_buffer else r.continue_())
        self.pick(*self.pictures(2), ("bad.png", "image/png", picture((1, 2, 3))))
        self.ready()
        bad = self.page.locator(".file-preview").nth(2)
        self.assertEqual(bad.locator(".file-preview-status").inner_text(), "That's too big.")
        self.page.click("#send-btn")
        self.page.wait_for_selector(".message.user .msg-image")
        self.assertEqual(len(this_request.uploads(self.sent[0])[0]), 2)


if __name__ == "__main__":
    unittest.main()
