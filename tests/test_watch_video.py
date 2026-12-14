"""Tests for watch_video (src/watch_video.py). The decoding ones need ffmpeg
and are skipped without it.

Run from the repo root:  python -m unittest discover -s tests
"""

import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


class Pics(str):
    def __new__(cls, text, images=()):
        s = super().__new__(cls, text)
        s.images = list(images)
        return s


class TestWatchVideo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import src.watch_video as w
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import FreeClaw: {e}")
        cls.w = w

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def clip(self):
        if not shutil.which("ffmpeg"):
            self.skipTest("no ffmpeg")
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=duration=4:size=160x120:rate=10",
                        "-f", "lavfi", "-i", "sine=frequency=440:duration=4", "-shortest",
                        os.path.join(self.dir, "clip.mp4")], check=True)

    def test_a_file_of_theirs(self):
        self.clip()
        posted = []

        def post(url, key, data, name):
            posted.append((url, key, name))
            return 200, {"text": "a tone"}
        for sandbox in ("on", "off"):
            with mock.patch.dict(os.environ, {"FC_VIDEO_SANDBOX": sandbox}):
                out = self.w.run({"source": "clip.mp4", "frames": 2}, self.dir, Pics, post=post,
                                 transcriber=lambda: ("https://api.openai.com/v1", "sk-test"))
            self.assertIn("Length: 0:04", out, sandbox)
            self.assertIn("Transcript:\na tone", out)
            self.assertEqual(len(out.images), 2, sandbox)
        self.assertEqual(posted[0][:2], ("https://api.openai.com/v1/audio/transcriptions", "sk-test"))

    def test_no_openai_key(self):
        self.clip()
        out = self.w.run({"source": "clip.mp4", "frames": 0}, self.dir, Pics, transcriber=lambda: (None, None))
        self.assertIn("needs an OpenAI provider", out)

    def test_paths_stay_in_their_files(self):
        out = self.w.run({"source": "../../etc/passwd"}, self.dir, Pics)
        self.assertIn("no file", out)
        with open(os.path.join(self.dir, "notes.txt"), "w") as f:
            f.write("x")
        self.assertIn("doesn't look like a video", self.w.run({"source": "notes.txt"}, self.dir, Pics))
        self.assertIn("Say which video", self.w.run({}, self.dir, Pics))

    def test_a_site_that_refuses(self):
        out = self.w.run({"source": "https://www.youtube.com/watch?v=x"}, self.dir, Pics,
                         ytdlp=lambda args, workdir: (1, "", "ERROR: Sign in to confirm you're not a bot"),
                         previewer=lambda url: {"title": "A talk", "author": "Someone"})
        self.assertIn("only shows this video to signed-in visitors", out)
        self.assertIn("title: A talk", out)
        self.assertIn("send the video file", out)

    def test_only_decoders_run(self):
        with self.assertRaises(ValueError):
            self.w._sandbox_run(self.dir, ["/bin/sh", "-c", "id"])

    def test_walls(self):
        with mock.patch.object(self.w.shutil, "which", lambda n: "/usr/bin/bwrap" if n == "bwrap" else None):
            wall = self.w.walls(self.dir)
            self.assertIn("--unshare-all", wall)
            self.assertIn(self.dir, wall)
            self.assertNotIn("/home", wall)
            with mock.patch.dict(os.environ, {"FC_VIDEO_SANDBOX": "off"}):
                self.assertEqual(self.w.walls(self.dir), [])

    def test_installed(self):
        import src.agent as agent
        names = [t["function"]["name"] for t in agent.build_file_tools()]
        self.assertIn("watch_video", names)


if __name__ == "__main__":
    unittest.main()
