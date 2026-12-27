"""Tables in the chat keep their words whole: each sits in a box that scrolls sideways
(.table-scroll) when it's wider than the bubble (Flask/templates/chat.html).

Run from the repo root:  python -m unittest discover -s tests
"""

import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
with open(os.path.join(ROOT, "Flask", "templates", "chat.html"), encoding="utf-8") as f:
    PAGE = f.read()


def rule(selector):
    found = re.search(r"(?m)^    " + re.escape(selector) + r" \{(.*?)\}", PAGE, re.S)
    return found.group(1) if found else ""


class TestTableScroll(unittest.TestCase):

    def test_a_wide_table_scrolls_inside_the_bubble(self):
        self.assertIn("overflow-x: auto", rule(".table-scroll"))
        self.assertIn("max-width: 100%", rule(".table-scroll"))
        self.assertIn("max-width: 100%", rule(".bubble"))

    def test_columns_are_never_squeezed_into_pieces(self):
        self.assertIn("width: max-content", rule(".table-scroll table"))
        self.assertIn("word-break: normal", rule(".table-scroll th, .table-scroll td"))

    def test_the_box_comes_from_the_renderer_not_from_edited_html(self):
        # A host may clean the finished HTML (marked's postprocess hook). Cutting into that
        # HTML with a search and replace afterwards could undo the cleaning.
        self.assertIn("marked.use({ renderer: { table(", PAGE)
        self.assertNotIn("replace(/<table", PAGE)


if __name__ == "__main__":
    unittest.main()
