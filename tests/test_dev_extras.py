"""Tests for the Developer extras: commands that run without asking
(src/command_safety.py), Permissions on code's app calls and Composio's remote
workbench (src/app_permissions.py), and connected apps from code
(src/workbench.py).

Run from the repo root:  python -m unittest discover -s tests
"""

import os
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


class TestCommandSafety(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import src.command_safety as cs
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import FreeClaw: {e}")
        cls.cs = cs

    def test_reads_pass(self):
        for cmd in ["ls -la", "cat notes.txt | grep todo | wc -l", "git status && git log --oneline -5",
                    "find . -name '*.py'", "head -20 a.csv 2>/dev/null", "echo files=$(ls | wc -l)",
                    "git diff HEAD~1 -- src/"]:
            self.assertTrue(self.cs.auto_allowed(cmd), cmd)

    def test_the_rest_asks(self):
        for cmd in ["rm -rf build", "mv a b", "cp a b", "touch x", "echo hi > ~/.bashrc", "cat a >> b",
                    "sed -i s/a/b/ f", "find . -delete", "find . -exec rm {} ;", "curl https://x",
                    "python script.py", "sh -c 'ls'", "xargs rm", "git push", "git commit -m x",
                    "$(cat f) x", "ls `pwd`", "env X=1 ls", "kill 1234", "ls; rm x", ""]:
            self.assertFalse(self.cs.auto_allowed(cmd), cmd)

    def test_install(self):
        approvals = types.SimpleNamespace(NEEDS_PROMPT="ask", ALLOWED="ok",
                                          check=lambda cmd, user=None: "ask")
        self.cs.install(approvals)
        self.cs.install(approvals)                           # idempotent
        self.assertEqual(approvals.check("ls"), "ok")
        self.assertEqual(approvals.check("rm x"), "ask")
        with mock.patch.dict(os.environ, {"FC_SAFE_COMMANDS": "off"}):
            self.assertEqual(approvals.check("ls"), "ask")


class TestCodeAndApps(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import src.app_permissions as p
            import src.users as users
            import src.workbench as wb
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import FreeClaw: {e}")
        cls.p, cls.users, cls.wb = p, users, wb

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        patch = mock.patch.object(self.users, "user_dir", lambda n: os.path.join(self.dir, n) + os.sep)
        patch.start()
        self.addCleanup(patch.stop)

    def test_workbench_check(self):
        mail = {"server": {"name": "mailer"}, "tool": "send_email"}
        read = {"server": {"name": "mailer"}, "tool": "list_emails"}
        self.assertIn("code can't ask", self.p.workbench_check("ann", mail, {"to": "x"}))
        self.assertIsNone(self.p.workbench_check("ann", read, {}))
        self.p.save("ann", send="allow")
        self.assertIsNone(self.p.workbench_check("ann", mail, {"to": "x", "body": "hi"}))
        self.assertIn("SSN" if False else "Social Security", self.p.workbench_check(
            "ann", mail, {"to": "x", "body": "mine is 123-45-6789"}))
        self.p.save("ann", change="never")
        self.assertIn("NOT done", self.p.workbench_check("ann", {"server": {"name": "notes"}, "tool": "delete_page"}, {}))
        self.assertIn(self.p.workbench_check, self.wb.CHECKS, "registered by src/agent.py")

    def test_connected_apps_reach_code(self):
        self.assertFalse(self.wb._builtin({"name": "Composio", "builtin": True, "composio_apps": True}))
        self.assertTrue(self.wb._builtin({"name": "browser", "builtin": True}))

    def test_remote_workbench(self):
        self.assertTrue(callable(self.p.remote_code_off))
        self.assertIn("COMPOSIO_REMOTE_WORKBENCH", self.p.REMOTE_CODE)
        self.assertIn("freeclaw_tools", self.p.REMOTE_OFF)


if __name__ == "__main__":
    unittest.main()
