"""browser_do looks at the screen where the control list runs out
(src/fast_browser.py by_sight, src/jev.py browser_box).

    python tests/test_fast_browser_sight.py
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import src.fast_browser as fast_browser  # noqa: E402
import src.jev as jev  # noqa: E402

GAME = {"title": "Game", "url": "https://game.example/play", "elements": []}
MIDDLE = {"top": 0.4, "bottom": 0.6, "left": 0.4, "right": 0.6}


def box(edges=MIDDLE, confidence=0.9, there=0.95, risky=0.1):
    return {"box": edges, "confidence": confidence, "there": there, "risky": risky, "ms": 150}


def run(decisions, boxes, probe=None, look=True, goal="put an X in the middle square"):
    calls = []

    def step(args):
        calls.append(dict(args))
        if args["action"] == "probe":
            return probe if probe is not None else {"tag": "canvas", "text": ""}
        return dict(GAME)

    shot = (lambda: (b"jpeg", 1000, 500)) if look else None
    with mock.patch.object(fast_browser.jev, "browser_step", side_effect=decisions), \
            mock.patch.object(fast_browser.jev, "browser_box", side_effect=boxes):
        text, log = fast_browser.run(goal, step, lambda *a: None, lambda: False, look=shot)
    return text, log, calls


class TestSight(unittest.TestCase):
    def test_unsure_looks_and_clicks_the_middle_of_the_box(self):
        text, log, calls = run([{"move": "unsure"}, {"move": "done"}], [box()])
        clicks = [c for c in calls if c["action"] == "click"]
        self.assertEqual(clicks, [{"action": "click", "x": 500, "y": 250, "ref": 0, "label": "the spot at 500,250"}])
        self.assertIn("seen on the screen", text)
        self.assertTrue(text.startswith(fast_browser._ENDINGS["done"]))
        self.assertEqual([c["action"] for c in calls].index("probe") + 1,
                         [c["action"] for c in calls].index("click"))

    def test_without_a_look_it_hands_back_as_before(self):
        text, _log, calls = run([{"move": "unsure"}], [], look=False)
        self.assertIn("isn't a dead end", text)
        self.assertFalse([c for c in calls if c["action"] in ("probe", "click")])

    def test_no_box_hands_back(self):
        text, _log, calls = run([{"move": "unsure"}], [box(edges=None)])
        self.assertIn("isn't a dead end", text)
        self.assertFalse([c for c in calls if c["action"] == "click"])

    def test_a_risky_spot_is_never_clicked(self):
        for probe in ({"tag": "button", "text": "Place your order"},
                      {"tag": "button", "text": "Go", "form": "checkout"}):
            text, log, calls = run([{"move": "unsure"}], [box()], probe=probe)
            self.assertFalse([c for c in calls if c["action"] == "click"], probe)
            self.assertIn("refused", log[-1])

    def test_scroll_needs_a_surer_look(self):
        _t, _l, calls = run([{"move": "scroll"}, {"move": "done"}], [box(confidence=0.6)])
        self.assertEqual([c["action"] for c in calls], ["observe", "scroll"])
        _t, _l, calls = run([{"move": "scroll"}, {"move": "done"}], [box()])
        self.assertIn("click", [c["action"] for c in calls])

    def test_the_same_point_twice_hands_back(self):
        text, _log, calls = run([{"move": "unsure"}] * 3, [box(), box(), box()])
        self.assertEqual(len([c for c in calls if c["action"] == "click"]), 1)
        self.assertIn("isn't a dead end", text)

    def test_a_repeating_list_move_gets_a_look(self):
        link = {"kind": "link", "text": "Next", "x": 5, "y": 5}
        page = {"title": "P", "url": "https://x.example/", "elements": [link]}
        calls = []

        def step(args):
            calls.append(args["action"])
            return {"tag": "div", "text": "tile"} if args["action"] == "probe" else dict(page)

        with mock.patch.object(fast_browser.jev, "browser_step",
                               side_effect=[{"move": "click", "element": link}] * 2 + [{"move": "done"}]), \
                mock.patch.object(fast_browser.jev, "browser_box", side_effect=[box()]):
            text, _log = fast_browser.run("go", step, lambda *a: None, lambda: False,
                                          look=lambda: (b"j", 100, 100))
        self.assertEqual(calls, ["observe", "click", "probe", "click"])
        self.assertTrue(text.startswith(fast_browser._ENDINGS["done"]))


class TestBrowserBox(unittest.TestCase):
    def answers(self, conf=0.9, there=0.9, risky=0.1, edges=MIDDLE):
        return {"target": {"type": "box", "box": edges, "confidence": conf},
                "there": {"noul": there}, "risky": {"noul": risky}}

    def test_thresholds(self):
        cases = [((0.9, 0.9, 0.1), True), ((0.3, 0.9, 0.1), False),
                 ((0.9, 0.2, 0.1), False), ((0.9, 0.9, 0.8), False)]
        for (c, t, r), ok in cases:
            with mock.patch.object(jev, "ask_with_image", return_value=self.answers(c, t, r)):
                self.assertEqual(bool(jev.browser_box("g", b"x")["box"]), ok, (c, t, r))

    def test_bad_edges(self):
        for edges in ({"top": 0.6, "bottom": 0.4, "left": 0, "right": 1}, {"top": 0}, None):
            with mock.patch.object(jev, "ask_with_image", return_value=self.answers(edges=edges)):
                self.assertIsNone(jev.browser_box("g", b"x")["box"])

    def test_no_answer(self):
        with mock.patch.object(jev, "ask_with_image", return_value=None):
            self.assertIsNone(jev.browser_box("g", b"x"))

    def test_request_shape(self):
        seen = {}

        class R:
            status_code = 200

            def json(self):
                return {"answers": {"ok": 1}}

        def post(url, **kw):
            seen.update(kw)
            return R()

        with mock.patch.object(jev.httpx, "post", post):
            self.assertEqual(jev.ask_with_image({"goal": "g"}, b"jpeg", {}, key="k"), {"ok": 1})
        self.assertEqual(seen["headers"]["TypeSafe-Danger-Zone-Images"], "true")
        self.assertEqual(seen["files"]["screen"], ("screen.jpg", b"jpeg", "image/jpeg"))
        self.assertIn('"screen": "screen-1"', seen["files"]["request"][1])


if __name__ == "__main__":
    unittest.main()
