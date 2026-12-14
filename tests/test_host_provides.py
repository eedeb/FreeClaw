"""Tests for FC_HOST_PROVIDES (src/host_provides.py): a host's own versions of
features stand in for FreeClaw's, which then aren't installed at all.

Run from the repo root:  python -m unittest discover -s tests
"""

import json
import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

PROBE = r"""
import json, sys
sys.path.insert(0, "."); sys.path.insert(0, "Flask")
import main, src.agent as agent, src.approvals as approvals
rules = {r.rule for r in main.app.url_map.iter_rules()}
names = [t["function"]["name"] for t in agent.build_file_tools()]
with main.app.test_request_context("/"):
    from flask import render_template_string
    page = render_template_string("{% if not host_provides('permissions') %}P{% endif %}")
print(json.dumps({"perms": getattr(agent, "_fc_app_permissions", False), "calc": getattr(agent, "_fc_calc", False),
                  "call": "/call" in rules, "perm_route": "/api/permissions" in rules,
                  "own_routes": sorted(r for r in ("/api/premium", "/api/premium/model", "/api/theme", "/api/advisor",
                                                   "/eagle/talon-eagle.js") if r in rules),
                  "watch": "watch_video" in names, "safe": getattr(approvals, "_fc_command_safety", False),
                  "page": page}))
"""


def probe(value):
    env = dict(os.environ, FC_HOST_PROVIDES=value)
    out = subprocess.run([sys.executable, "-c", PROBE], cwd=ROOT, env=env, capture_output=True, text=True,
                         timeout=240)
    line = [l for l in out.stdout.splitlines() if l.startswith("{")]
    if not line:
        raise unittest.SkipTest(f"Couldn't start FreeClaw: {out.stderr[-300:]}")
    return json.loads(line[-1])


class TestHostProvides(unittest.TestCase):
    def test_names(self):
        import src.host_provides as hp
        from unittest import mock
        with mock.patch.dict(os.environ, {hp.ENV: " Permissions, video_calls ,"}):
            self.assertTrue(hp.provided("permissions"))
            self.assertTrue(hp.provided("video_calls"))
            self.assertFalse(hp.provided("themes"))
        with mock.patch.dict(os.environ, {hp.ENV: ""}):
            self.assertEqual(hp.names(), set())

    def test_stands_down(self):
        d = probe("permissions,video_calls,watch_video,command_safety")
        self.assertEqual((d["perms"], d["call"], d["perm_route"], d["watch"], d["safe"], d["page"]),
                         (False, False, False, False, False, ""))
        self.assertTrue(d["calc"], "what the host doesn't name is FreeClaw's as before")

    def test_routes_leave_the_path_to_the_host(self):
        # Two rules for one path: the first registered (FreeClaw's) would win,
        # and the host's own /api/premium or /api/theme would never be reached.
        self.assertEqual(probe("premium,themes,advisor")["own_routes"], [])
        self.assertEqual(len(probe("")["own_routes"]), 5)

    def test_unset(self):
        d = probe("")
        self.assertEqual((d["perms"], d["call"], d["perm_route"], d["watch"], d["safe"], d["page"]),
                         (True, True, True, True, True, "P"))


if __name__ == "__main__":
    unittest.main()
