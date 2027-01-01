"""The browser says how much page is left (src/browser_server.py extent_line).

    python -m unittest tests.test_persistence
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from src.browser_server import extent_line  # noqa: E402


class TestExtent(unittest.TestCase):
    def test_lines(self):
        self.assertEqual(extent_line(0, 800, 3200), "This is the top of the page; it goes on for about 3 more screens below.")
        self.assertEqual(extent_line(800, 800, 3200), "Scrolled partway down the page; it goes on for about 2 more screens below.")
        self.assertEqual(extent_line(2400, 800, 3200), "This is the bottom of the page.")
        self.assertEqual(extent_line(0, 800, 820), "")
        self.assertEqual(extent_line(None, None, None), "")


if __name__ == "__main__":
    unittest.main()
