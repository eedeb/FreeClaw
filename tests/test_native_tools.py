"""The Developer server's tools as the agent's own (src/native_tools.py), and
what keeps a turn going: the repeat guard, the search limit and the follow-up
checks.

    python -m unittest tests.test_native_tools
"""
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src import agent, dev_server, jev, mcp_client, native_tools, responses_api  # noqa: E402

DEV = {"name": "developer", "workspace": True, "builtin": True}
MAIL = {"name": "mail"}


def fn(name, props=("path",)):
    return {"type": "function", "function": {"name": name, "description": name,
                                             "parameters": {"type": "object", "properties": {p: {} for p in props}}}}


def catalogue(git=True):
    """(tools, registry) as load_mcp_tools gives them for the real Developer server and a mail one."""
    tools, registry = [], {}
    for t in dev_server.TOOLS:
        if t["name"].startswith("git_") and not git:
            continue
        name = f"mcp_developer_{t['name']}"
        tools.append(fn(name))
        registry[name] = {"server": DEV, "tool": t["name"]}
    tools.append(fn("mcp_mail_send_email"))
    registry["mcp_mail_send_email"] = {"server": MAIL, "tool": "send_email"}
    return tools, registry


def names(tools):
    return {agent._tool_name(t) for t in tools}


class TestSplit(unittest.TestCase):
    def test_every_developer_tool_is_native_merged_or_github(self):
        for t in dev_server.TOOLS:
            self.assertTrue(t["name"] in native_tools.NAMES or t["name"] in native_tools.MERGED
                            or t["name"].startswith("git_"), t["name"])

    def test_names(self):
        tools, registry = catalogue()
        native, rest = native_tools.split(tools, registry)
        self.assertEqual(names(native), set(native_tools.NATIVE))
        self.assertIn("mcp_mail_send_email", names(rest))
        self.assertIn("mcp_developer_git_push", names(rest))
        self.assertFalse(names(rest) & {"mcp_developer_run", "mcp_developer_read"})
        # The same server and tool behind both names: the gate and undo go by those.
        self.assertIs(registry["run"], registry["mcp_developer_run"])

    def test_no_clash_with_freeclaws_own_tools(self):
        own = names(agent.build_file_tools() + agent.build_context_tools() + agent.build_search_tools()
                    + agent.build_utility_tools() + agent.build_time_tools())
        self.assertFalse(own & native_tools.NATIVE)
        self.assertFalse(set(agent._WEB_SEARCH_NAMES) & native_tools.NATIVE)
        self.assertTrue(set(native_tools.MERGED.values()) <= own)

    def test_someone_elses_server_called_developer_isnt_native(self):
        registry = {"mcp_developer_run": {"server": {"name": "developer"}, "tool": "run"}}
        native, rest = native_tools.split([fn("mcp_developer_run")], registry)
        self.assertEqual((native, names(rest)), ([], {"mcp_developer_run"}))

    def test_openai_shell_and_patch_shapes_still_apply(self):
        run = fn("run", ["command", "path"])["function"]
        self.assertEqual(set(responses_api._shell_named(run)["properties"]), {"cmd", "workdir"})
        self.assertEqual(responses_api.freeform_param(fn("apply_patch", ["patch"])["function"]), "patch")


class WithCatalogue(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.static = os.path.join(self.tmp.name, "files") + os.sep
        os.makedirs(self.static + "projects/app")
        tools, registry = catalogue()
        self.native, rest = native_tools.split(tools, registry)
        self.registry = registry
        self.sess = agent.sessions.Session(name="native") if hasattr(agent, "sessions") else None
        self.sess.static_dir = self.static
        self.calls = []

        def call_tool(server, tool, args, *a, **k):
            self.calls.append((tool, args))
            return "ran"
        for p in (mock.patch.object(agent, "_sess", lambda: self.sess),
                  mock.patch.object(agent, "_tools_user", lambda: "native"),
                  mock.patch.object(agent, "registry_for", lambda u: registry),
                  mock.patch.object(agent, "native_tools_for", lambda u: self.native),
                  mock.patch.object(agent, "mcp_tools_for", lambda u: rest),
                  mock.patch.object(mcp_client, "for_user", lambda s, u: s),
                  mock.patch.object(mcp_client, "call_tool", call_tool)):
            p.start()
            self.addCleanup(p.stop)


class TestRouting(WithCatalogue):
    def test_every_routed_turn_has_them_and_jev_isnt_asked(self):
        with mock.patch.object(agent, "_jev_server_usage", lambda: {}), \
                mock.patch.object(mcp_client, "developer_projects", lambda u: []):
            groups, servers = agent._jev_tool_groups("native")
        self.assertFalse({n for n, _g, _d in agent._jev_tool_choices(groups)} & native_tools.NATIVE)
        self.assertIn("mcp:developer", dict(servers))            # GitHub's tools are still Jev's to pick
        out = names(agent._jev_turn_tools(groups, set(), self.sess))
        self.assertTrue(native_tools.NATIVE <= out)
        self.assertNotIn(native_tools.GROUP, self.sess.turn_withheld)
        self.assertIn("mcp:developer", self.sess.turn_withheld)


class TestGate(WithCatalogue):
    def test_run_still_asks_under_either_name(self):
        for name in ("run", "start_job", "mcp_developer_run", "mcp_developer_git_push"):
            self.assertTrue(agent._is_developer_run(name), name)
            agent._run_tool(name, {"command": "ls"})
        self.assertEqual(self.calls, [])
        agent._run_tool("run", {"command": "ls"}, bash_approved=True)
        self.assertEqual(self.calls, [("run", {"command": "ls"})])

    def test_the_rest_dont(self):
        for name in ("search_files", "apply_patch", "check_job", "read_file"):
            self.assertFalse(agent._is_developer_run(name), name)

    def test_undo_keeps_what_a_patch_changes(self):
        patch = "*** Begin Patch\n*** Update File: projects/app/a.py\n@@\n-a\n+b\n*** End Patch"
        self.assertEqual([os.path.basename(p) for p in agent._undo_paths("apply_patch", {"patch": patch})], ["a.py"])


class TestFileTools(WithCatalogue):
    def test_code_goes_to_the_developer_server(self):
        agent._run_tool("read_file", {"filename": "projects/app/a.py", "start": 5, "lines": 10})
        agent._run_tool("edit_file", {"filename": "files/projects/app/a.py", "old_str": "a", "new_str": "b"})
        agent._run_tool("create_file", {"filename": "projects/app/b.py", "contents": "x"})
        self.assertEqual(self.calls, [
            ("read", {"path": "projects/app/a.py", "start": 5, "lines": 10}),
            ("edit", {"path": "projects/app/a.py", "old": "a", "new": "b"}),
            ("write", {"path": "projects/app/b.py", "content": "x"})])

    def test_everything_else_stays_here(self):
        self.assertIn("can open it at", agent._run_tool("create_file", {"filename": "notes.md", "contents": "1\n2\n3\n4\n"}))
        self.assertEqual(agent._run_tool("read_file", {"filename": "notes.md"}), "1\n2\n3\n4\n")
        self.assertEqual(agent._run_tool("read_file", {"filename": "notes.md", "start": 2, "lines": 2}),
                         "2\n3\n[of 4 lines]")
        self.assertIn("4 lines", agent._run_tool("read_file", {"filename": "notes.md", "start": 9}))
        self.assertEqual(self.calls, [])

    def test_without_the_developer_server(self):
        with mock.patch.object(agent, "registry_for", lambda u: {}):
            agent._run_tool("create_file", {"filename": "projects/app/c.py", "contents": "x = 1\n"})
            self.assertEqual(agent._run_tool("read_file", {"filename": "projects/app/c.py"}), "x = 1\n")
        self.assertEqual(self.calls, [])

    def test_a_projects_agents_md_comes_with_its_files(self):
        with open(self.static + "projects/app/AGENTS.md", "w") as f:
            f.write("Use tabs.")
        self.sess.messages = []
        self.assertIn("Use tabs.", agent._agents_md_for("read_file", {"filename": "projects/app/a.py"}, "text"))
        self.assertEqual(agent._agents_md_for("read_file", {"filename": "notes.md"}, "text"), "")


class TestRepeatGuard(WithCatalogue):
    def held(self, name, calls):
        self.sess.reset_tool_run()
        return [agent._throttle_tool_call(name, a) for a in calls]

    def test_different_calls_in_a_row_are_work(self):
        self.assertEqual(self.held("run", [{"command": c} for c in "abcde"]), [None] * 5)
        self.assertEqual(self.held("read_file", [{"filename": c} for c in "abcde"]), [None] * 5)
        self.assertEqual(self.held("web_search", [{"query": c} for c in "abcde"]), [None] * 5)

    def test_the_same_call_is_still_held(self):
        for name in ("run", "read_file", "web_search"):
            self.assertEqual(self.held(name, [{"q": 1}] * 3)[2], agent.IDENTICAL_REPEAT, name)

    def test_other_tools_as_before(self):
        self.assertEqual(self.held("search_history", [{"query": c} for c in "abc"])[2], agent.SAME_TOOL_RUN)


class TestKeepsGoing(unittest.TestCase):
    def setUp(self):
        self.follow = {"status": "partway", "nudge": True}
        self.can_call = False
        self.sess = types.SimpleNamespace(
            turn_route=None, turn_tool_names=[], turn_prefix="x", turn_follow_ups=0, follow_up_at=0,
            gave_up_nudged=False, depth=0,
            messages=[{"role": "system", "content": "s"}, {"role": "user", "content": "Find it"}])
        for p in (mock.patch.object(agent, "_sess", lambda: self.sess),
                  mock.patch.object(agent, "_tools_user", lambda: "u"),
                  mock.patch.object(agent.cancellation, "is_stopped", lambda: False),
                  mock.patch.object(agent.jev, "enabled", lambda: True),
                  mock.patch.object(agent.advisor, "can_call", lambda s, u: self.can_call),
                  mock.patch.object(agent.jev, "follow_through", lambda *a, **k: dict(self.follow))):
            p.start()
            self.addCleanup(p.stop)

    def nudged(self):
        out = agent._follow_through("Some of it.")
        return bool(out and out["nudge"])

    def test_again_only_after_more_work_and_three_at_most(self):
        self.assertTrue(self.nudged())
        self.sess.turn_follow_ups, self.sess.follow_up_at = 1, 0
        self.assertFalse(self.nudged())
        self.sess.turn_tool_names = ["run"]
        self.assertTrue(self.nudged())
        self.sess.turn_follow_ups = agent.FOLLOW_THROUGH_MAX
        self.assertFalse(self.nudged())

    def test_giving_up_is_asked_about_once(self):
        self.follow = {"status": "cant", "nudge": False, "gave_up": True}
        self.assertEqual(agent._follow_through("I can't.").get("kind"), "gave_up")
        self.sess.gave_up_nudged = True
        self.assertFalse(self.nudged())

    def test_not_when_the_advisor_looks_at_it(self):
        self.follow, self.can_call = {"status": "cant", "nudge": False, "gave_up": True}, True
        self.assertFalse(self.nudged())

    def test_never_after_a_no(self):
        self.follow = {"status": "cant", "nudge": False, "gave_up": True}
        for decision in (agent.approvals.DECISION_DENY, "not_interactive"):
            self.sess.messages = self.sess.messages[:2] + [
                {"role": "tool", "content": agent.approvals.denial_message(decision)}]
            self.assertFalse(self.nudged(), decision)

    def test_jevs_bar(self):
        def gave_up(share):
            answers = {"status": {"choice": "cant", "probabilities": {"cant": share}}, "promise": {"noul": 0}}
            with mock.patch.object(jev, "ask", lambda state, q: answers):
                return bool(self.real(  "r", [], "reply").get("gave_up"))
        self.assertTrue(gave_up(0.8))
        self.assertFalse(gave_up(0.6))

    real = staticmethod(jev.follow_through)


if __name__ == "__main__":
    unittest.main()
