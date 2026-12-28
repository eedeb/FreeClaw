"""Tests for Settings → Permissions (src/app_permissions.py), sensitive details
(src/sensitive_data.py) and held steps (src/held_actions.py).

Run from the repo root:  python -m unittest discover -s tests
"""

import os
import shutil
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

COMPOSIO = {"name": "Composio", "builtin": True, "composio_apps": True}
MAIL = {"name": "mailer"}
BROWSER = {"name": "browser", "builtin": True}


def multi(*slugs, **arguments):
    return {"tools": [{"tool_slug": s, "arguments": dict(arguments)} for s in slugs]}


class Approvals:
    """Just enough of src/approvals.py."""
    NEEDS_PROMPT, ALLOWED = "needs_prompt", "allowed"
    DECISION_ONCE, DECISION_ALWAYS_EXACT, DECISION_ALWAYS_PROGRAM, DECISION_DENY = (
        "once", "always_exact", "always_program", "deny")
    _DECISION_TIMEOUT = "timeout"

    def __init__(self):
        self.interactive, self.answer, self.resolved = True, "once", []

    def current_user(self):
        return "ann"

    def is_interactive(self):
        return self.interactive

    def check(self, command):
        return self.NEEDS_PROMPT if "rm" in command else self.ALLOWED

    def open_request(self, text):
        req = types.SimpleNamespace(id="r1", text=text, feedback="")
        req.as_event = lambda: {"id": "r1", "command": text}
        return req

    def wait(self, req):
        return self.answer

    def was_approved(self, d):
        return d in ("once", "always_exact", "always_program")

    def resolve(self, rid, decision, *a):
        self.resolved.append(decision)

    def denial_message(self, decision, *a):
        return "FreeClaw's own refusal"


class TestGate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import src.app_permissions as p
            import src.held_actions as held
            import src.sensitive_data as sd
            import src.users as users
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import FreeClaw: {e}")
        cls.p, cls.held, cls.sd, cls.users = p, held, sd, users

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        patch = mock.patch.object(self.users, "user_dir", lambda n: os.path.join(self.dir, n) + os.sep)
        patch.start()
        self.addCleanup(patch.stop)
        os.makedirs(os.path.join(self.dir, "ann"))
        self.ran, self.messages = [], [{"role": "user", "content": "email Sam the plan"}]
        self.registry = {"mcp_Composio_COMPOSIO_MULTI_EXECUTE_TOOL": {"server": COMPOSIO, "tool": "COMPOSIO_MULTI_EXECUTE_TOOL"},
                         "mcp_mailer_send_email": {"server": MAIL, "tool": "send_email"},
                         "mcp_browser_click": {"server": BROWSER, "tool": "click"}}
        a = self
        self.agent = types.SimpleNamespace(
            registry_for=lambda u: a.registry, _tools_user=lambda: "ann", get_messages=lambda: a.messages,
            tools_for=lambda u: [{"type": "function", "function": {"name": "mcp_mailer_send_email",
                                                                    "parameters": {"required": ["to", "body"]}}}],
            agent_stream=self.stream, _run_tool=lambda name, args, *x, **k: a.ran.append(name) or "done")
        self.approvals = Approvals()
        self.p.install(self.agent, self.approvals, held=self.held, user_dir_of=self.users.user_dir)

    def stream(self, calls):
        for name, args in calls:
            yield {"type": "tool_call", "name": name, "arguments": args}
            self.out.append(self.agent._run_tool(name, args))

    def run_calls(self, *calls):
        self.out = []
        events = list(self.agent.agent_stream(list(calls)))
        return [e for e in events if e.get("type") == "approval_request"], self.out

    def test_classify(self):
        c = self.p.classify
        self.assertEqual([c("GMAIL_SEND_EMAIL"), c("GMAIL_FETCH_EMAILS"), c("GMAIL_LIST_SEND_AS"),
                          c("DISCORDBOT_CREATE_MESSAGE"), c("GMAIL_CREATE_EMAIL_DRAFT"), c("frobnicate")],
                         ["send", "read", "read", "send", "change", "change"])

    def test_defaults(self):
        cards, out = self.run_calls(("mcp_Composio_COMPOSIO_MULTI_EXECUTE_TOOL", multi("GMAIL_FETCH_EMAILS")),
                                    ("mcp_Composio_COMPOSIO_MULTI_EXECUTE_TOOL", multi("GOOGLECALENDAR_CREATE_EVENT", title="x")),
                                    ("mcp_browser_click", {"ref": "e1"}))
        self.assertEqual(cards, [], "reads, changes (allowed by default) and built-ins run as before")
        self.assertEqual(out, ["done"] * 3)
        cards, out = self.run_calls(("mcp_mailer_send_email", {"to": "sam@x.com", "body": "hi"}))
        self.assertEqual(len(cards), 1, "a send is asked about")
        self.assertEqual((cards[0]["kind"], cards[0]["title"]), ("action", "send this?"))
        self.assertIn("to: sam@x.com", cards[0]["command"])
        self.assertEqual(out, ["done"], "approved: it runs")

    def test_deny_never_always(self):
        self.approvals.answer = "deny"
        _, out = self.run_calls(("mcp_mailer_send_email", {"to": "sam@x.com", "body": "hi"}))
        self.assertTrue(out[0].startswith("This was NOT done"))
        self.assertEqual(self.ran, [])
        self.p.save("ann", change="never")
        _, out = self.run_calls(("mcp_Composio_COMPOSIO_MULTI_EXECUTE_TOOL", multi("NOTION_UPDATE_PAGE", page="p")))
        self.assertIn("Settings → Permissions", out[0])
        self.p.save("ann", change="allow")
        # "always allow this" remembers the action, not a shell rule
        self.p.install(self.agent, self.approvals)      # idempotent
        self.approvals.answer = "once"
        with mock.patch.object(self.approvals, "wait", lambda req: (self.approvals.resolve(req.id, "always_exact"), "once")[1]):
            pass
        self.p.remember("ann", ["mailer:send_email"])
        cards, out = self.run_calls(("mcp_mailer_send_email", {"to": "sam@x.com", "body": "hi"}))
        self.assertEqual(cards, [], "remembered")
        self.p.save("ann", send="never")
        _, out = self.run_calls(("mcp_mailer_send_email", {"to": "sam@x.com", "body": "hi"}))
        self.assertIn("NOT done", out[0], "Never beats always-allowed")

    def test_resolve_always(self):
        # the card's "always allow this" goes to the user's list, and on as "once"
        orig_wait = self.approvals.wait

        def wait(req):
            self.approvals.resolve(req.id, "always_exact")
            return orig_wait(req)
        self.approvals.wait = wait
        self.run_calls(("mcp_mailer_send_email", {"to": "sam@x.com", "body": "hi"}))
        self.assertIn("mailer:send_email", self.p.load("ann")["allowed"])

    def test_sensitive(self):
        _, out = self.run_calls(("mcp_mailer_send_email", {"to": "sam@x.com", "body": "card 4111 1111 1111 1111"}))
        self.assertIn("never sends", out[0])
        self.p.save("ann", send="allow")
        cards, _ = self.run_calls(("mcp_mailer_send_email", {"to": "sam@x.com", "body": "My diagnosis came back"}))
        self.assertEqual(len(cards), 1, "health details asked about even when sending is allowed")
        self.messages = [{"role": "user", "content": "tell Sam my diagnosis came back fine"}]
        cards, _ = self.run_calls(("mcp_mailer_send_email", {"to": "sam@x.com", "body": "My diagnosis came back"}))
        self.assertEqual(cards, [], "the person's own words this turn")

    def test_scheduled_runs_hold(self):
        self.approvals.interactive = False
        cards, out = self.run_calls(("mcp_mailer_send_email", {"to": "sam@x.com", "body": "hi"}))
        self.assertEqual(cards, [])
        self.assertIn("saved for them", out[0])
        held = self.held.items(self.users.user_dir("ann"))
        self.assertEqual([h["title"] for h in held], ["mailer: send email"])
        self.assertTrue(self.held.go_ahead_message(held).startswith(self.held.GO_AHEAD))
        # a shell command the rules would ask about
        self.agent.registry = {}
        self.p.install  # noqa: B018
        self.run_calls(("run_bash_command", {"command": "rm -rf build"}))
        self.assertIn("rm -rf build", self.approvals.denial_message("not_interactive"))
        self.assertEqual(self.approvals.denial_message("not_interactive"), "FreeClaw's own refusal", "once")

    def test_unanswered_card_waits(self):
        def ask(answer, here_after=True):
            def wait(req):
                self.approvals.interactive = here_after      # leaving makes the turn a background one
                return answer
            self.approvals.interactive, self.approvals.wait = True, wait
            cards, out = self.run_calls(("mcp_mailer_send_email", {"to": "sam@x.com", "body": "hi"}))
            self.assertEqual(len(cards), 1)
            waiting = self.held.items(self.users.user_dir("ann"))
            for h in waiting:
                self.held.dismiss(self.users.user_dir("ann"), h["id"]) if hasattr(self.held, "dismiss") else os.remove(
                    self.held._path(self.users.user_dir("ann")))
            return out[0], len(waiting)
        self.assertEqual(ask("abandoned", here_after=False)[1], 1, "they left the page")
        self.assertEqual(ask("timeout")[1], 1, "nobody answered in time")
        self.assertEqual(ask("abandoned")[1], 0, "Stop")
        out, waiting = ask("deny")
        self.assertEqual(waiting, 0)
        self.assertNotIn("saved for them", out)

    def test_empty_and_browser(self):
        _, out = self.run_calls(("mcp_mailer_send_email", {}))
        self.assertIn("none of its arguments (to, body)", out[0])
        self.registry["mcp_browser_navigate"] = {"server": BROWSER, "tool": "navigate"}
        _, out = self.run_calls(("mcp_Composio_COMPOSIO_MULTI_EXECUTE_TOOL", multi("BROWSER_TOOL_NAVIGATE", url="x")))
        self.assertIn("Use your own browser", out[0])


class TestRoutes(unittest.TestCase):
    def test_routes(self):
        try:
            from flask import Flask
            import src.app_permissions as p
            import src.held_actions as held
            import src.users as users
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import: {e}")
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        with mock.patch.object(users, "user_dir", lambda n: os.path.join(root, n) + os.sep):
            app = Flask("t")
            p.install_routes(app, lambda: True, lambda: "ann", lambda n: n == "bob")
            held.install_routes(app, lambda: True, lambda: "ann", lambda n: False, users.user_dir)
            c = app.test_client()
            self.assertEqual(c.get("/api/permissions").get_json()["send"], "ask")
            self.assertEqual(c.post("/api/permissions", json={"send": "allow"}).get_json()["send"], "allow")
            self.assertEqual(c.get("/api/permissions?user=bob").get_json()["send"], "ask", "per user")
            self.assertEqual(c.post("/api/permissions", json={"send": "sure"}).status_code, 400)
            os.makedirs(users.user_dir("ann"), exist_ok=True)
            held.add(users.user_dir("ann"), "action", "Gmail: send email", "to: sam")
            self.assertEqual(len(c.get("/api/held-actions").get_json()["items"]), 1)
            msg = c.post("/api/held-actions", json={"action": "go"}).get_json()["message"]
            self.assertIn("1. Gmail: send email: to: sam", msg)
            self.assertEqual(c.get("/api/held-actions").get_json()["items"], [])

    def test_pages(self):
        with open(os.path.join(ROOT, "Flask", "templates", "chat.html"), encoding="utf-8") as f:
            chat = f.read()
        self.assertIn("evt.kind === 'action' ? (evt.title", chat)
        self.assertIn('{% include "_held_actions.html" %}', chat)


if __name__ == "__main__":
    unittest.main()
