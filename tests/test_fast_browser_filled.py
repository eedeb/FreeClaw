"""browser_do doesn't offer a field again once it has typed into it, until
something is pressed (src/fast_browser.py `filled`).

    python tests/test_fast_browser_filled.py
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import src.fast_browser as fast_browser  # noqa: E402
import src.jev as jev  # noqa: E402

FIELD = {"kind": "text field", "text": "Your answer", "x": 10, "y": 10, "ref": 1}
BUTTON = {"kind": "button", "text": "DIVE", "x": 50, "y": 10, "ref": 2}
PAGE = {"title": "Game", "url": "https://game.example/", "elements": [FIELD, BUTTON]}


class TestFilled(unittest.TestCase):
    def test_a_typed_field_is_avoided_until_a_click(self):
        avoids = []

        def step(goal, page, done, can_go_back=True, avoid=()):
            avoids.append(set(avoid))
            return [{"move": "type", "element": FIELD}, {"move": "click", "element": BUTTON},
                    {"move": "done"}][len(avoids) - 1]

        with mock.patch.object(fast_browser.jev, "browser_step", step):
            text, _log = fast_browser.run("type Canberra and submit", lambda a: dict(PAGE),
                                          lambda *a: "Canberra", lambda: False)
        key = jev.control_key(FIELD)
        self.assertNotIn(key, avoids[0])
        self.assertIn(key, avoids[1])
        self.assertNotIn(key, avoids[2])
        self.assertIn('typed "Canberra"', text)
        self.assertIn('clicked button "DIVE"', text)


class TestDisbelievedDone(unittest.TestCase):
    def step(self, probs, met):
        answers = {"next": {"choice": max(probs, key=probs.get), "probabilities": probs},
                   "done": {"noul": met}}
        with mock.patch.object(jev, "ask", lambda *a, **k: answers):
            return jev.browser_step("type it and submit", PAGE, ["typed"], avoid={jev.control_key(FIELD)})

    def test_the_next_best_control_when_plainly_not_done(self):
        r = self.step({"e2": 0.26, "done": 0.58, "scroll": 0.06, "back": 0.04, "stop": 0.06}, met=0.13)
        self.assertEqual((r["move"], r["element"]["text"]), ("click", "DIVE"))
        self.assertAlmostEqual(r["p"], 0.62, places=2)

    def test_still_unsure_when_it_may_be_done(self):
        self.assertEqual(self.step({"e2": 0.26, "done": 0.58, "stop": 0.16}, met=0.42)["move"], "unsure")

    def test_still_unsure_when_nothing_else_is_clear(self):
        r = self.step({"e2": 0.1, "done": 0.58, "scroll": 0.1, "back": 0.11, "stop": 0.11}, met=0.1)
        self.assertEqual(r["move"], "unsure")


if __name__ == "__main__":
    unittest.main()
