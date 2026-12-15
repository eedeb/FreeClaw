"""The browser's download tool: what a saved file is called, where it goes, and
what is never saved.

    python tests/test_browser_download.py
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from src import browser_server as bs  # noqa: E402


class Names(unittest.TestCase):
    def test_the_sites_name_is_used_and_made_safe(self):
        self.assertEqual(bs._download_name("My Lab (1).pdf", "https://x/y", ""), "My Lab (1).pdf")
        self.assertEqual(bs._download_name("../../etc/passwd", "https://x/y", ""), "passwd")

    def test_falls_back_to_the_address_then_the_type(self):
        self.assertEqual(bs._download_name("", "https://x/a%20b/c.pdf?q=1", ""), "c.pdf")
        self.assertEqual(bs._download_name("", "https://x/dl", "application/pdf"), "dl.pdf")

    def test_pages_scripts_and_programs_are_refused(self):
        for name in ("a.html", "a.SVG", "a.js", "a.exe", "a.sh"):
            with self.assertRaises(bs.ToolError):
                bs._download_name(name, "https://x/y", "")

    def test_a_taken_name_gets_a_number(self):
        with tempfile.TemporaryDirectory() as d:
            first = bs._free_path(d, "lab.pdf")
            bs._write_file(first, b"x")
            self.assertEqual(os.path.basename(bs._free_path(d, "lab.pdf")), "lab (2).pdf")

    def test_the_tool_is_listed_and_known(self):
        self.assertIn("download", bs.TOOL_NAMES)


if __name__ == "__main__":
    unittest.main()
