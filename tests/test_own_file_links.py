"""A link to a file by its full path on the agent's own computer opens it in Files:
the chat page's own function, run in node."""
import json
import os
import re
import shutil
import subprocess
import unittest

PAGE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "Flask", "templates", "chat.html")
CASES = {
    "sandbox:/home/sprite/agents/Talon/files/projects/a.mp3": "projects/a.mp3",
    "/home/sprite/agents/My%20Bot/files/x.pdf": "x.pdf",
    "sandbox:/mnt/data/y.csv": "y.csv",
    "sandbox:projects/z.png": "projects/z.png",
    "https://a.example/home/x/agents/y/files/z": "https://a.example/home/x/agents/y/files/z",
    "projects/q": "projects/q", "/docs": "/docs", "": "",
}


@unittest.skipUnless(shutil.which("node"), "needs node")
class TestOwnFileLinks(unittest.TestCase):
    def test_links(self):
        with open(PAGE, encoding="utf-8") as f:
            fn = re.search(r"  function ownFileHref\(href\) \{.*?\n  \}\n", f.read(), re.S).group(0)
        out = subprocess.run(["node", "-e", f"{fn}\nconsole.log(JSON.stringify({json.dumps(list(CASES))}.map(ownFileHref)))"],
                             capture_output=True, text=True, timeout=20, check=True).stdout
        self.assertEqual(json.loads(out), list(CASES.values()))


if __name__ == "__main__":
    unittest.main()
