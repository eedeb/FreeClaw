"""Tests for calculate (src/calc_tool.py) and generate_image (src/image_gen.py).

Run from the repo root:  python -m unittest discover -s tests
"""

import base64
import os
import shutil
import sys
import tempfile
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


class TestCalculate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import src.calc_tool as c
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import FreeClaw: {e}")
        cls.c = c

    def setUp(self):
        self.top = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.top, True)
        with open(os.path.join(self.top, "sales.csv"), "w") as f:
            f.write("date,region,product,units,price\n2026-11-01,East,Widget,10,4.5\n2026-11-02,West,Gadget,3,12.0\n"
                    "2026-11-03,East,Gadget,5,12.0\n2026-11-04,North,Widget,8,4.5\n2026-11-05,West,Widget,20,4.5\n"
                    "2026-11-06,North,Gizmo,2,30.0\n2026-11-07,East,Gizmo,1,30.0\n2026-11-08,West,Gizmo,4,30.0\n"
                    "2026-11-09,North,Gadget,6,12.0\n\n")
        with open(os.path.join(self.top, "bills.csv"), "w") as f:
            f.write('Item,Amount\nRent,"$1,250.00"\nPower,$84.10\nGym,n/a\n')

    def run_(self, **args):
        return self.c.run(args, self.top)

    def test_tables(self):
        r = self.run_(table="sales.csv", value="units*price", group_by="region")
        for want in ("East: 135", "North: 168", "West: 246", "All: 549"):
            self.assertIn(want, r)
        r = self.run_(table="files/bills.csv", value="amount")
        self.assertIn("1,334.1", r)
        self.assertIn("1 row(s) left out", r)
        self.assertIn("9", self.run_(table="sales.csv", op="count", group_by="product").split("All:")[-1])
        self.assertIn("'cost' isn't a column", self.run_(table="sales.csv", value="cost"))
        self.assertIn("isn't one of their files", self.run_(table="../../etc/passwd", value="x"))

    def test_expressions(self):
        self.assertTrue(self.run_(expression="(45.50*3+12)*1.06").endswith("= 157.41"))
        self.assertIn("Division by zero", self.run_(expression="1/0"))
        for bad in ("9**(9**9)", "10**400", "2**2**2**2**2", "__import__('os').system('id')",
                    "open('/etc/passwd').read()", "(1).__class__", "[x for x in range(9)]", "lambda: 1"):
            self.assertTrue(self.run_(expression=bad).startswith("Not worked out"), bad)

    def test_install(self):
        ran = []
        top = self.top
        ag = types.SimpleNamespace(build_file_tools=lambda: [{"function": {"name": "read_file"}}],
                                   _run_tool=lambda n, a, *x, **k: ran.append(n) or "ok",
                                   _tool_name=lambda t: t["function"]["name"], _tools_user=lambda: "u",
                                   _sess=lambda: None)
        import src.users as users
        real = users.conv_files_dir
        users.conv_files_dir = lambda user: top
        self.addCleanup(setattr, users, "conv_files_dir", real)
        self.assertEqual(self.c.install(ag), [])
        self.assertEqual([t["function"]["name"] for t in ag.build_file_tools()], ["read_file", "calculate"])
        self.assertIn("549", ag._run_tool("calculate", {"table": "sales.csv", "value": "units*price"}))
        self.assertEqual(ag._run_tool("read_file", {}), "ok")
        self.assertEqual(ran, ["read_file"])


class TestImages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import src.image_gen as ig
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import FreeClaw: {e}")
        cls.ig = ig

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        os.environ.pop("FC_IMAGES", None)

    def tool_text(self, text, images):
        return types.SimpleNamespace(text=text, images=images)

    def test_makes_one(self):
        sent = []
        png = b"\x89PNG fake"

        def post(key, body):
            sent.append((key, body))
            return 200, {"data": [{"b64_json": base64.b64encode(png).decode()}]}
        out = self.ig.run({"prompt": "a red fox", "quality": "high", "transparent": True, "model": "sunburst"},
                          "sk-1", self.dir, lambda d, n: f"/static/x/{n}", self.tool_text, post=post)
        key, body = sent[0]
        self.assertEqual(key, "sk-1")
        self.assertEqual((body["model"], body["quality"], body["background"]),
                         (self.ig.MODELS["sunburst"], "high", "transparent"))
        self.assertIn("![a-red-fox-", out.text)
        self.assertTrue(out.images[0].startswith("data:image/png;base64,"))
        self.assertEqual(len(os.listdir(self.dir)), 1, "saved in their files")
        with open(os.path.join(self.dir, os.listdir(self.dir)[0]), "rb") as f:
            self.assertEqual(f.read(), png)

    def test_refusals(self):
        never = lambda key, body: self.fail("no call")     # noqa: E731
        url = lambda d, n: n                                # noqa: E731
        self.assertIn("NOT done", self.ig.run({"prompt": "x"}, "sk", self.dir, url, self.tool_text,
                                              interactive=False, post=never), "not in a scheduled task")
        self.assertIn("OpenAI provider", self.ig.run({"prompt": "x"}, None, self.dir, url, self.tool_text, post=never))
        self.assertIn("Say what", self.ig.run({}, "sk", self.dir, url, self.tool_text, post=never))
        out = self.ig.run({"prompt": "x"}, "sk", self.dir, url, self.tool_text,
                          post=lambda k, b: (400, {"error": {"message": "bad size"}}))
        self.assertIn("bad size", out)
        os.environ["FC_IMAGES"] = "off"
        self.assertIn("switched off", self.ig.run({"prompt": "x"}, "sk", self.dir, url, self.tool_text, post=never))

    def test_key(self):
        provs = [{"url": "https://api.groq.com/openai/v1", "key": "g"},
                 {"url": "https://api.openai.com/v1", "key": "off", "enabled": False},
                 {"url": "https://api.openai.com/v1", "key": "sk-on"}]
        self.assertEqual(self.ig.openai_key(provs), "sk-on")
        self.assertIsNone(self.ig.openai_key([]))

    def test_with_the_agent(self):
        try:
            import src.agent as agent
            import src.turn_tools as tt
        except Exception as e:                               # pragma: no cover
            self.skipTest(f"Couldn't import FreeClaw: {e}")
        names = [agent._tool_name(t) for t in agent.build_file_tools()]
        self.assertIn("calculate", names)
        self.assertIn("generate_image", names)
        self.assertTrue({"calculate", "generate_image"} <= tt.keep_names(agent), "sent every turn")


if __name__ == "__main__":
    unittest.main()
