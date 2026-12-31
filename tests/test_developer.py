"""Tests for the Developer app: the tool server (src/dev_server.py), the
approval gate around its run tool (src/agent.py), and the off switch.

Run from the repo root:  python -m unittest discover -s tests

The tool-server tests need nothing but the standard library. The gate and
off-switch tests import FreeClaw itself, so they need its requirements
installed, and are skipped with a note where they aren't.
"""

import io
import types
import json
import os
import shutil
import sys
import tempfile
import unittest
import urllib.request
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import src.dev_server as dev  # noqa: E402


class Workspace(unittest.TestCase):
    """A fresh workspace per test, with FC_DEV_WORKSPACE pointing at it."""

    def setUp(self):
        self.base = tempfile.mkdtemp()
        self.root = os.path.realpath(os.path.join(self.base, "projects"))
        env = mock.patch.dict(os.environ, {"FC_DEV_WORKSPACE": self.root})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(shutil.rmtree, self.base, True)
        self.tools = dev.Tools()
        self.addCleanup(self.tools.preview.stop)

    def put(self, rel, text):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def call(self, name, **args):
        return self.tools.call(name, args)

    def error(self, name, **args):
        with self.assertRaises(dev.ToolError) as ctx:
            self.call(name, **args)
        return str(ctx.exception)


class TestPaths(Workspace):
    def test_workspace_created(self):
        self.call("ls")
        self.assertTrue(os.path.isdir(self.root))

    def test_one_path_for_a_file(self):
        # A path is shown the way the person's files name it, and a path the
        # tools showed can be handed back to any of them.
        out = self.call("write", path="drafts/a.txt", content="hi\n")
        self.assertEqual(out, "Created projects/drafts/a.txt (1 lines)")
        self.assertIn("hi", self.call("read", path="projects/drafts/a.txt"))
        self.assertIn("hi", self.call("read", path="drafts/a.txt"))
        self.assertIn("hi", self.call("read", path="files/projects/drafts/a.txt"))
        self.call("write", path="projects/drafts/b.txt", content="b\n")
        self.assertTrue(os.path.isfile(os.path.join(self.root, "drafts", "b.txt")))
        self.assertFalse(os.path.exists(os.path.join(self.root, "projects")))
        self.assertTrue(self.call("ls", path="projects").startswith("projects/\n"))
        self.assertTrue(self.call("ls", path="drafts").startswith("projects/drafts/\n"))

    def test_a_folder_named_projects_has_its_shown_path(self):
        self.put("projects/old.txt", "kept\n")
        self.assertIn("kept", self.call("read", path="projects/projects/old.txt"))
        self.assertIn("projects/projects/old.txt", self.call("search", pattern="kept"))

    def test_not_found_names_the_path_given(self):
        self.assertIn("projects/nope.txt: not found", self.error("read", path="projects/nope.txt"))


class TestRunFiles(Workspace):
    def test_run_says_where_it_ran_and_what_it_wrote(self):
        self.put("drafts/r/make.py", "open('projects/drafts/r/out.mp4', 'w').write('x' * 2048)\n")
        out = self.call("run", file="projects/drafts/r/make.py")
        self.assertTrue(out.startswith("exit 0 · "), out)
        self.assertIn("ran at the top of their files", out.splitlines()[0])
        # A path in the command is the path every tool shows, and the file it
        # wrote is named the same way.
        self.assertIn("Files it wrote:\n  projects/drafts/r/out.mp4 · 2.0 KB", out)
        self.assertIn("x", self.call("read", path="projects/drafts/r/out.mp4"))

    def test_run_in_a_folder_says_so(self):
        self.put("drafts/r/make.py", "open('out.txt', 'w').write('x')\n")
        out = self.call("run", command="python3 make.py", path="projects/drafts/r")
        self.assertIn("ran in projects/drafts/r/", out.splitlines()[0])
        self.assertIn("projects/drafts/r/out.txt", out)

    def test_run_names_paths_the_way_the_tools_do(self):
        self.assertEqual(dev.command_line({"file": "projects/drafts/s.py"}), ("python projects/drafts/s.py", None))
        self.assertEqual(dev.command_line({"file": "drafts/s.py"}), ("python projects/drafts/s.py", None))
        self.assertEqual(dev.command_line({"command": "ls", "path": "projects/drafts"}),
                         ("cd projects/drafts && ls", None))
        self.assertEqual(dev.command_line({"command": "ls", "path": "projects"}), ("cd projects && ls", None))
        self.put("drafts/s.py", "print('ran')\n")
        self.assertIn("ran", self.call("run", file="projects/drafts/s.py"))
        # mkdir -p projects/drafts/x from the top is the workspace's drafts/x:
        # no projects/ inside projects/.
        out = self.call("run", command="mkdir -p projects/drafts/x && echo n > projects/drafts/x/n.txt")
        self.assertTrue(os.path.isfile(os.path.join(self.root, "drafts", "x", "n.txt")), out)
        self.assertFalse(os.path.exists(os.path.join(self.root, "projects")))
        self.assertIn("projects/drafts/x/n.txt", out)

    def test_run_groups_a_folder_of_frames(self):
        self.put("gen.py", "import os\nos.makedirs('projects/d/frames', exist_ok=True)\n"
                           "[open(f'projects/d/frames/{i}.jpg', 'w').write('x') for i in range(30)]\n"
                           "open('projects/d/reel.mp4', 'w').write('v')\n")
        out = self.call("run", file="gen.py")
        self.assertIn("projects/d/frames/ · 30 files", out)
        self.assertIn("projects/d/reel.mp4", out)
        self.assertNotIn("frames/7.jpg", out)

    def test_run_that_writes_nothing_says_nothing_more(self):
        self.put("q.py", "print('hi')\n")
        out = self.call("run", file="q.py")
        self.assertIn("hi", out)
        self.assertNotIn("Files it wrote", out)


class TestLs(Workspace):
    def test_tree_and_skips(self):
        self.put("app.py", "")
        self.put("src/lib.py", "")
        self.put("node_modules/x/index.js", "")
        self.put(".git/HEAD", "")
        out = self.call("ls")
        self.assertIn("src/", out)
        self.assertIn("  lib.py", out)
        self.assertIn("node_modules/ (skipped)", out)
        self.assertNotIn("index.js", out)
        self.assertNotIn("HEAD", out)

    def test_entry_cap(self):
        for i in range(dev.LS_MAX_ENTRIES + 25):
            self.put(f"f{i:04}.txt", "")
        out = self.call("ls", all=True)
        # The folder it listed, the entries, and the note about the rest.
        self.assertEqual(len(out.splitlines()), dev.LS_MAX_ENTRIES + 2)
        self.assertIn("25+ more entries", out)

    def test_a_folder_of_many_files_is_listed_by_kind(self):
        for i in range(480):
            self.put(f"reel/frames/{i:04}.jpg", "")
        self.put("reel/frames/notes.txt", "")
        self.put("reel/make.py", "")
        out = self.call("ls", path="reel")
        self.assertIn("frames/", out)
        self.assertIn("480 .jpg files: 0000.jpg … 0479.jpg", out)
        self.assertIn("notes.txt", out)
        self.assertIn("make.py", out)
        self.assertNotIn("0001.jpg", out)
        self.assertLess(len(out.splitlines()), 10)
        # all: each one by name.
        self.assertIn("0001.jpg", self.call("ls", path="reel/frames", all=True))

    def test_a_few_files_are_still_named(self):
        for i in range(dev.LS_GROUP_OVER):
            self.put(f"s/{i:02}.png", "")
        for i in range(10):
            self.put(f"s/{i}.txt", "")
        out = self.call("ls", path="s")
        self.assertIn("00.png", out)
        self.assertIn("19.png", out)
        self.assertNotIn("files:", out)

    def test_grouped_line_keeps_name_order(self):
        self.put("r/a.py", "")
        for i in range(30):
            self.put(f"r/b{i:02}.jpg", "")
        self.put("r/z.txt", "")
        lines = [l.strip() for l in self.call("ls", path="r").splitlines()[1:]]
        self.assertEqual(lines, ["a.py", "30 .jpg files: b00.jpg … b29.jpg", "z.txt"])


class TestRead(Workspace):
    def setUp(self):
        super().setUp()
        self.put("big.py", "".join(f"line {n}\n" for n in range(1, 1001)))

    def test_default_slice_states_total(self):
        out = self.call("read", path="big.py")
        head, *lines = out.splitlines()
        self.assertEqual(head, f"projects/big.py · lines 1-{dev.READ_DEFAULT_LINES} of 1000 "
                               f"(next: start={dev.READ_DEFAULT_LINES + 1})")
        self.assertEqual(len(lines), dev.READ_DEFAULT_LINES)
        self.assertEqual(lines[0], "  1\tline 1")

    def test_range_and_numbers(self):
        out = self.call("read", path="big.py", start=995, lines=10)
        head, *lines = out.splitlines()
        self.assertEqual(head, "projects/big.py · lines 995-1000 of 1000")
        self.assertEqual(lines[0], " 995\tline 995")   # numbers right-aligned to the widest
        self.assertEqual(lines[-1], "1000\tline 1000")

    def test_hard_cap(self):
        out = self.call("read", path="big.py", lines=5000)
        self.assertEqual(len(out.splitlines()) - 1, dev.READ_MAX_LINES)

    def test_past_the_end(self):
        self.assertIn("1000 lines", self.error("read", path="big.py", start=2000))

    def test_long_line_cut(self):
        self.put("min.js", "x" * 5000)
        out = self.call("read", path="min.js")
        self.assertLess(len(out), dev.READ_LINE_CHARS + 100)
        self.assertIn("chars]", out)

    def test_binary_refused(self):
        with open(os.path.join(self.root, "b.bin"), "wb") as f:
            f.write(b"\x00\x01\x02")
        self.assertIn("not a text file", self.error("read", path="b.bin"))

    def test_read_an_image(self):
        png = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00"
               b"\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\xff\xff?\x00\x05\xfe\x02\xfe\xa7"
               b"\x35\x81\x84\x00\x00\x00\x00IEND\xaeB`\x82")
        with open(os.path.join(self.root, "pic.png"), "wb") as f:
            f.write(png)
        text, image, mime = self.call("read", path="pic.png")
        self.assertEqual((image, mime), (png, "image/png"))
        self.assertIn("pic.png · 1x1", text)
        # A big one is shrunk to fit, keeping its shape.
        try:
            from PIL import Image
        except ImportError:
            return
        Image.new("RGB", (4000, 2000), "red").save(os.path.join(self.root, "big.jpg"))
        text, image, mime = self.call("read", path="big.jpg")
        import io
        with Image.open(io.BytesIO(image)) as im:
            self.assertEqual(im.size, (dev.VIEW_MAX_EDGE, dev.VIEW_MAX_EDGE // 2))
        self.assertIn("4000x2000 (shown at 1600x800)", text)
        with open(os.path.join(self.root, "broken.png"), "wb") as f:
            f.write(b"not a png")
        self.assertIn("couldn't be opened", self.error("read", path="broken.png"))


class TestWriteEdit(Workspace):
    def test_write_creates_folders_and_reports_briefly(self):
        out = self.call("write", path="pkg/mod.py", content="a\nb\n")
        self.assertEqual(out, "Created projects/pkg/mod.py (2 lines)")
        self.assertEqual(self.call("write", path="pkg/mod.py", content="c"), "Overwrote projects/pkg/mod.py (1 lines)")

    def test_write_size_cap(self):
        self.assertIn("Too big", self.error("write", path="x", content="a" * (dev.WRITE_MAX_BYTES + 1)))

    def test_edit_unique(self):
        path = self.put("m.py", "a = 1\nb = 2\n")
        out = self.call("edit", path="m.py", old="b = 2", new="b = 3")
        self.assertEqual(out, "Edited projects/m.py: 1 replacement, first at line 2")
        self.assertEqual(open(path).read(), "a = 1\nb = 3\n")

    def test_edit_not_found(self):
        self.put("m.py", "a = 1\n")
        self.assertIn("old not found", self.error("edit", path="m.py", old="zzz", new=""))

    def test_edit_whitespace_hint(self):
        self.put("m.py", "    a = 1\n")
        self.assertIn("whitespace", self.error("edit", path="m.py", old="  a = 1\n  ", new=""))

    def test_edit_ambiguous_needs_all(self):
        path = self.put("m.py", "x\nx\nx\n")
        msg = self.error("edit", path="m.py", old="x", new="y")
        self.assertIn("matches 3 times", msg)
        self.assertIn("all: true", msg)
        self.assertEqual(open(path).read(), "x\nx\nx\n")
        self.assertIn("3 replacements", self.call("edit", path="m.py", old="x", new="y", all=True))
        self.assertEqual(open(path).read(), "y\ny\ny\n")

    def test_edit_empty_old(self):
        self.put("m.py", "x")
        self.assertIn("use create_file", self.error("edit", path="m.py", old="", new="y"))

    def test_edit_keeps_crlf(self):
        path = self.put("w.txt", "")
        with open(path, "wb") as f:
            f.write(b"one\r\ntwo\r\n")
        self.call("edit", path="w.txt", old="two", new="2")
        self.assertEqual(open(path, "rb").read(), b"one\r\n2\r\n")


class TestSearch(Workspace):
    def test_hits_format(self):
        self.put("a.py", "import os\nx = 1\n")
        self.put("b.txt", "import os\n")
        self.assertEqual(self.call("search", pattern=r"^import"), "projects/a.py:1: import os\nprojects/b.txt:1: import os")
        self.assertEqual(self.call("search", pattern="import", glob="*.py"), "projects/a.py:1: import os")
        self.assertEqual(self.call("search", pattern="IMPORT", ignore_case=True, path="b.txt"),
                         "projects/b.txt:1: import os")

    def test_cap(self):
        self.put("many.txt", "hit\n" * (dev.SEARCH_MAX_HITS + 30))
        out = self.call("search", pattern="hit").splitlines()
        self.assertEqual(len(out), dev.SEARCH_MAX_HITS + 1)
        self.assertIn("30 more hits", out[-1])

    def test_skips_dependencies_and_bad_regex(self):
        self.put("node_modules/x.js", "needle")
        self.assertEqual(self.call("search", pattern="needle"), "No matches.")
        self.assertIn("Bad regex", self.error("search", pattern="("))


class TestRun(Workspace):
    def test_command_line(self):
        # The agent's runs start at the top of their files, so a file is named
        # the way every tool shows it.
        self.assertEqual(dev.command_line({"file": "app.py", "args": ["a b", "c"]}),
                         ("python projects/app.py 'a b' c", None))
        self.assertEqual(dev.command_line({"file": "go.sh"}), ("bash projects/go.sh", None))
        # The Developer app's Run button runs from the workspace.
        self.assertEqual(dev.command_line({"file": "app.py"}, files=False), ("python app.py", None))
        self.assertEqual(dev.command_line({"command": " ls -la "}), ("ls -la", None))
        for bad in ({}, {"command": "ls", "file": "a.py"}, {"file": "a.rb"},
                    {"file": "a.py", "args": "x"}, {"command": "ls", "args": ["x"]},
                    {"file": "a.py", "env": {"X": "1"}}):
            with self.subTest(args=bad):
                self.assertIsNone(dev.command_line(bad)[0])
        # A folder to run in is allowed only as part of the shown command, so
        # what's approved (and what a saved rule matches) is what runs.
        self.assertEqual(dev.command_line({"file": "a.py", "cwd": "other"}),
                         ("cd projects/other && python a.py", None))

    def test_python_file_with_args(self):
        self.put("hello.py", "import sys\nprint('hi', *sys.argv[1:])\n")
        out = self.call("run", file="hello.py", args=["there"])
        self.assertTrue(out.startswith("exit 0 · "), out)
        self.assertIn("hi there", out)

    def test_bash_command_runs_at_the_top_of_their_files(self):
        self.put("marker.txt", "")
        out = self.call("run", command="ls projects; echo oops >&2; exit 3")
        self.assertTrue(out.startswith("exit 3"), out)
        self.assertIn("ran at the top of their files", out.splitlines()[0])
        self.assertIn("marker.txt", out)
        self.assertIn("oops", out)

    def test_output_trimmed(self):
        self.put("loud.py", "for i in range(20000): print('line', i)\n")
        out = self.call("run", file="loud.py")
        self.assertLess(len(out), dev.OUTPUT_HEAD + dev.OUTPUT_TAIL + 200)
        self.assertIn("line 0\n", out)
        self.assertIn("line 19999", out)
        self.assertRegex(out, r"\[… [\d,]+ characters cut from the middle, [\d,]+ lines")

    def test_timeout(self):
        out = self.call("run", command="sleep 5", timeout=1)
        self.assertTrue(out.startswith("timed out after 1s"), out)

    def test_run_file_must_be_inside(self):
        self.error("run", file="../x.py")

    def test_trimmer_streaming_matches_text(self):
        t = dev.Trimmer(head=5, tail=4)
        live = "".join(t.feed(c) for c in ("abc", "defgh", "ijklmnop"))
        self.assertEqual(live, "abcde")
        self.assertEqual(t.text(), "abcde\n[… 7 characters cut from the middle, 0 lines: not shown here. "
                                   "To see them, print that part by itself …]\nmnop")
        short = dev.Trimmer(head=10, tail=10)
        short.feed("hello")
        self.assertEqual(short.text(), "hello")


class TestArgumentNames(Workspace):
    """The names a model reaches for when it doesn't recall the schema."""

    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(self.root, "app"), exist_ok=True)
        with open(os.path.join(self.root, "app", "x.py"), "w") as f:
            f.write("print('ok')\n" + "\n".join(f"# {i}" for i in range(300)) + "\n")

    def test_edit_and_read_aliases(self):
        self.call("edit", filename="app/x.py", old_string="print('ok')", new_string="print('yes')")
        out = self.call("read", file_path="app/x.py", offset=1, limit=1)
        self.assertIn("print('yes')", out)

    def test_read_defaults_to_120_lines(self):
        out = self.call("read", path="app/x.py")
        self.assertIn("120", out)
        self.assertNotIn("# 150", out)

    def test_run_in_a_folder(self):
        self.assertEqual(dev.command_line({"command": "python3 x.py", "path": "app"}),
                         ("cd projects/app && python3 x.py", None))
        self.assertEqual(dev.command_line({"file": "x.py", "cwd": "app/"}), ("cd projects/app && python x.py", None))
        self.assertIn("ok", self.call("run", command="python3 x.py", path="app"))

    def test_run_folder_stays_inside(self):
        for bad in ("../", "/etc", "a/../../b"):
            with self.subTest(where=bad):
                shown, err = dev.command_line({"command": "ls", "path": bad})
                self.assertIsNone(shown)
                self.assertIn("inside the workspace", err)

    def test_git_tools_take_path_for_repo(self):
        self.assertEqual(dev.normalize("git_status", {"path": "app"}), {"repo": "app"})

    def test_unknown_still_refused(self):
        self.assertIn("Unknown argument", dev.command_line({"command": "ls", "bogus": 1})[1])


class TestProjectsKnown(unittest.TestCase):
    """The agent (and Jev) are told which projects exist, so "my minecraft
    game" means the code in the workspace, not the real game."""

    def setUp(self):
        import src.mcp_client as mc
        self.mc = mc
        self.static = tempfile.mkdtemp(prefix="fc-proj-")
        ws = os.path.join(self.static, "alice", "files", "projects")
        for d in ("minecraft", "Home-web", ".hidden"):
            os.makedirs(os.path.join(ws, d))
        open(os.path.join(ws, "notes.txt"), "w").close()
        p = mock.patch.object(mc, "STATIC_ROOT", self.static)
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        shutil.rmtree(self.static, ignore_errors=True)

    def test_project_list(self):
        self.assertEqual(self.mc.developer_projects("alice"), ["Home-web", "minecraft"])
        self.assertEqual(self.mc.developer_projects("nobody"), [])
        self.assertEqual(self.mc.developer_projects("../x"), [])

    def test_in_instructions_and_routing(self):
        import src.agent as agent
        with mock.patch.object(agent, "_tools_user", lambda: "alice"):
            self.assertIn("[their projects: Home-web, minecraft]", agent._projects_hint("mcp:developer"))
            self.assertEqual(agent._projects_hint("mcp:browser"), "")
            line = agent._jev_server_about({"name": "developer", "workspace": True, "description": "Code."},
                                           [], None)
            self.assertIn("The user's own projects here: Home-web, minecraft.", line)
        self.assertNotIn("Their projects", agent._instructions(coding=True))
        sess = types.SimpleNamespace(name="alice", depth=0)
        with mock.patch.object(agent, "_sess", lambda: sess), \
                mock.patch.object(agent.approvals, "current_user", lambda: "alice"), \
                mock.patch.object(agent, "_developer_on", lambda u: True):
            self.assertIn("Their projects in the Developer workspace: Home-web, minecraft.",
                          agent._projects_block())
            # A new project changes the live tail, never the cached instructions.
            before = agent._instructions(coding=True)
            os.makedirs(os.path.join(self.static, "alice", "files", "projects", "platformer"))
            self.assertIn("platformer", agent._projects_block())
            self.assertEqual(before, agent._instructions(coding=True))
        with mock.patch.object(agent, "_sess", lambda: sess), \
                mock.patch.object(agent.approvals, "current_user", lambda: "alice"), \
                mock.patch.object(agent, "_developer_on", lambda u: False):
            self.assertEqual(agent._projects_block(), "")


class TestSubagentWorkspace(TestProjectsKnown):
    """A sub-agent works in its main agent's projects folder, the one its file
    tools use, so the project it was sent to look at is there."""

    def info(self, parents):
        import src.subagents as subagents
        return mock.patch.object(subagents, "info", lambda n: {"parent": parents[n]} if n in parents else None)

    def test_child_sees_the_parent_projects(self):
        with self.info({"alice-subagent-1": "alice"}):
            self.assertEqual(self.mc.developer_projects("alice-subagent-1"), ["Home-web", "minecraft"])
            env = self.mc._with_workspace({"workspace": True}, "alice-subagent-1")["env"]
        self.assertEqual(env["FC_DEV_WORKSPACE"], os.path.join(self.static, "alice", "files", "projects"))
        self.assertEqual(env["FC_DEV_USER"], "alice-subagent-1")

    def test_only_a_parent_its_name_came_from(self):
        with self.info({"mallory-subagent-1": "alice", "alice-subagent-2": "../x", "bob": "alice"}):
            for name in ("mallory-subagent-1", "alice-subagent-2", "bob"):
                self.assertEqual(self.mc.developer_projects(name), [], name)
        self.assertEqual(self.mc.developer_projects("alice"), ["Home-web", "minecraft"])


class TestPreview(Workspace):
    def test_serves_workspace_only(self):
        self.put("site/index.html", "<h1>hi</h1>")
        with open(os.path.join(self.base, "secret.txt"), "w") as f:
            f.write("secret")
        os.symlink(os.path.join(self.base, "secret.txt"), os.path.join(self.root, "site", "s.txt"))
        out = self.call("preview", path="site")
        url = out.split(" at ")[1].split()[0].rstrip(".")
        self.assertTrue(url.startswith("http://127.0.0.1:"))
        self.assertIn(b"<h1>hi</h1>", urllib.request.urlopen(url, timeout=5).read())
        with self.assertRaises(Exception):
            urllib.request.urlopen(url + "s.txt", timeout=5)
        # Same folder again: the same server.
        self.assertIn(url, self.call("preview", path="site"))


class TestProtocol(Workspace):
    def test_list_and_call(self):
        self.put("a.txt", "x\n")
        lines = [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                        "params": {"protocolVersion": "2025-06-18"}}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            "not json",
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                        "params": {"name": "read", "arguments": {"path": "a.txt"}}}),
            json.dumps({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                        "params": {"name": "read", "arguments": {"path": "../a"}}}),
        ]
        out = io.BytesIO()
        dev.Server(out=out).serve(stdin=[(l + "\n").encode() for l in lines])
        replies = [json.loads(l) for l in out.getvalue().decode().splitlines()]
        self.assertEqual([r["id"] for r in replies], [1, 2, 3, 4])
        self.assertEqual(replies[0]["result"]["protocolVersion"], "2025-06-18")
        names = [t["name"] for t in replies[1]["result"]["tools"]]
        self.assertEqual(names, ["ls", "read", "write", "patch", "edit", "overview", "outline", "find", "search", "run", "start_job", "check_job", "stop_job", "git_clone", "git_status", "git_diff", "git_commit", "git_push", "git_pull_request", "git_fetch", "git_pull", "git_branch", "preview", "check"])
        self.assertIn("1\tx", replies[2]["result"]["content"][0]["text"])
        self.assertTrue(replies[3]["result"]["isError"])

    def test_descriptions_stay_short(self):
        for tool in dev.TOOLS:
            with self.subTest(tool=tool["name"]):
                self.assertLessEqual(len(tool["description"]), 140)


class TestNotes(Workspace):
    """write and edit say straight away what's wrong with what they wrote."""

    def test_syntax(self):
        self.assertIn("SyntaxError", self.call("write", path="a.py", content="def f(:\n    pass\n"))
        self.assertNotIn("Error", self.call("write", path="b.py", content="x = 1\n"))
        self.assertIn("Invalid JSON", self.call("write", path="c.json", content="{1}"))
        self.put("d.py", "x = 1\n")
        self.assertIn("at line 1", self.call("edit", path="d.py", old="x = 1", new="x = = 1"))

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_page_scripts(self):
        out = self.call("write", path="p.html", content="<p>hi</p>\n<script>\nlet x = ;\n</script>")
        self.assertIn("at line 3", out, "the page's own line number")
        self.assertNotIn("Error", self.call("write", path="q.html", content="<script>let x = 1;</script>"))

    def test_long_lines(self):
        self.assertIn("over", self.call("write", path="m.js", content="var a=1;" * 100))
        self.assertNotIn("over", self.call("write", path="n.txt", content="short\n"))


def _chromium():
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            pw.chromium.launch(headless=True).close()
        return True
    except Exception:                                    # noqa: BLE001
        return False


@unittest.skipUnless(_chromium(), "needs playwright and Chromium")
class TestCheck(Workspace):
    def test_errors_steps_eval(self):
        self.put("game/index.html", "<title>G</title><h1>Hi</h1><script src='gone.js'></script>\n<script>\n"
                 "window.score = 0;\naddEventListener('keydown', e => { if (e.key === ' ') score++; });\n"
                 "console.log('ready'); console.log('ready');\n"
                 "setTimeout(() => { null.boom }, 50);\n</script>")
        out = self.call("check", path="game", steps=["press Space", "hold Space 100", "wait 50"],
                        eval="score", wait=200)
        self.assertIn("1 error", out)
        self.assertIn("game/index.html:6:", out)
        self.assertIn("near: `setTimeout", out)
        self.assertIn("[log] ready (×2)", out)
        self.assertIn("404 /gone.js", out)
        self.assertIn("Text: Hi", out)
        self.assertRegex(out, r"score → [1-9]")

    def test_playing_a_pointer_lock_game(self):
        # Keys count only while the mouse is locked, as in most first-person
        # games; looking is movementX; right-click and the mouse button too.
        self.put("fps/index.html", "<canvas id=c width=200 height=200></canvas><button>▶ Play</button><script>\n"
                 "window.s = {x: 0, yaw: 0, right: 0, mining: false, locked: false};\n"
                 "document.querySelector('button').onclick = () => c.requestPointerLock();\n"
                 "document.addEventListener('pointerlockchange', () => s.locked = document.pointerLockElement === c);\n"
                 "addEventListener('keydown', e => { if (s.locked && e.code === 'KeyW') s.x += e.shiftKey ? 2 : 1; });\n"
                 "addEventListener('mousemove', e => { if (s.locked) s.yaw += e.movementX; });\n"
                 "addEventListener('mousedown', e => { if (e.button === 2) s.right++; if (e.button === 0) s.mining = true; });\n"
                 "addEventListener('contextmenu', e => e.preventDefault());\n</script>")
        out = self.call("check", path="fps", wait=100, eval="JSON.stringify(s)", steps=[
            "click ▶ Play", "wait 50", "js s.locked", "hold ShiftLeft+KeyW 300", "move 120 0",
            "rightclick 100 100", "mousedown", "js s.mining", "mouseup"])
        self.assertIn("s.locked → true", out)
        self.assertIn("s.mining → true", out)
        state = json.loads(out.split("JSON.stringify(s) → ")[1].splitlines()[0])
        self.assertTrue(state["locked"])
        self.assertGreater(state["x"], 0)
        self.assertGreater(state["yaw"], 0)
        self.assertEqual(state["right"], 1)

    def test_no_local_network(self):
        self.put("site/index.html", "<script>fetch('http://127.0.0.1:1/x').catch(() => {});</script>")
        self.assertIn("blocked http://127.0.0.1:1/x", self.call("check", path="site", wait=100))

    def test_stays_in_its_folder(self):
        self.put("secret.txt", "s")
        self.put("site/index.html", "<script>fetch('/../secret.txt').then(r => console.log(r.status));</script>")
        self.assertNotIn("200", self.call("check", path="site", wait=200))

    def test_screenshot_and_bad_steps(self):
        self.put("index.html", "<h1>x</h1>")
        text, png = self.call("check", path="index.html", screenshot=True)
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertIn("Unknown step", self.error("check", path="index.html", steps=["dance"]))
        self.assertIn("nothing visible", self.error("check", path="index.html", steps=["click Nope"]))

    def test_save_as_image(self):
        self.put("post/index.html", "<style>body{margin:0;background:#123}</style><h1>Post</h1>")
        text, image, mime = self.call("check", path="post", size="300x200", save="post/out.jpg")
        self.assertIn("Saved projects/post/out.jpg (300×200", text)
        with open(os.path.join(self.root, "post", "out.jpg"), "rb") as f:
            data = f.read()
        self.assertTrue(data.startswith(b"\xff\xd8"), "a JPEG")
        # The finished image comes back, to be looked over: the saved file itself.
        self.assertEqual((image, mime), (data, "image/jpeg"))
        self.assertIn("attached", text)
        text, image, mime = self.call("check", path="post", save="renders/out.png")
        self.assertIn("Saved projects/renders/out.png (960×640", text)
        self.assertTrue(image.startswith(b"\x89PNG") and mime == "image/png")
        self.assertIn("save must end", self.error("check", path="post", save="post/out.gif"))
        self.assertIn("size is WIDTHxHEIGHT", self.error("check", path="post", size="9999x10", save="a.png"))


class TestOffSwitch(unittest.TestCase):
    def test_disabled(self):
        with mock.patch.dict(os.environ, {"FC_DISABLE_DEVELOPER": "", "FC_DISABLE_BASH": ""}):
            self.assertFalse(dev.disabled())
        with mock.patch.dict(os.environ, {"FC_DISABLE_DEVELOPER": "1"}):
            self.assertTrue(dev.disabled())
        with mock.patch.dict(os.environ, {"FC_DISABLE_DEVELOPER": "", "FC_DISABLE_BASH": "true"}):
            self.assertTrue(dev.disabled())


def _import_freeclaw():
    """FreeClaw's own modules, or a reason to skip."""
    try:
        import src.mcp_client as mcp_client
        import src.agent as agent
        return mcp_client, agent
    except ImportError as e:                                 # pragma: no cover
        raise unittest.SkipTest(f"FreeClaw's requirements aren't installed: {e}")


class TestServerList(unittest.TestCase):
    def setUp(self):
        self.mcp_client, _ = _import_freeclaw()

    def test_on_by_default_and_off_with_switch(self):
        with mock.patch.dict(os.environ, {"FC_DISABLE_DEVELOPER": "", "FC_DISABLE_BASH": ""}):
            dev_entry = [s for s in self.mcp_client._merge_builtins([]) if s["name"] == "developer"]
            self.assertEqual(len(dev_entry), 1)
            self.assertTrue(dev_entry[0]["enabled"])
            browser = [s for s in self.mcp_client._merge_builtins([]) if s["name"] == "browser"][0]
            self.assertFalse(browser["enabled"])
        with mock.patch.dict(os.environ, {"FC_DISABLE_DEVELOPER": "1"}):
            names = [s["name"] for s in self.mcp_client._merge_builtins([])]
            self.assertNotIn("developer", names)
            self.assertIn("browser", names)
            self.assertTrue(self.mcp_client.is_builtin("developer"))

    def test_for_user_binds_workspace(self):
        spec = next(s for s in self.mcp_client.BUILTIN_SERVERS if s["name"] == "developer")
        alice = self.mcp_client.for_user(spec, "alice")
        bob = self.mcp_client.for_user(spec, "bob")
        self.assertTrue(alice["env"]["FC_DEV_WORKSPACE"].endswith(
            os.path.join("Flask", "static", "alice", "files", "projects")))
        self.assertNotEqual(self.mcp_client._sig(alice), self.mcp_client._sig(bob))
        self.assertNotIn("env", self.mcp_client.for_user(spec, "../x"))


class TestApprovalGate(unittest.TestCase):
    """mcp_developer_run must go through the same gate as run_bash_command."""

    def setUp(self):
        self.mcp_client, self.agent = _import_freeclaw()
        spec = next(s for s in self.mcp_client.BUILTIN_SERVERS if s["name"] == "developer")
        self.registry = {
            "mcp_developer_run": {"server": spec, "tool": "run"},
            "mcp_developer_read": {"server": spec, "tool": "read"},
        }
        patcher = mock.patch.object(self.agent, "registry_for", return_value=self.registry)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_run_is_gated_other_tools_are_not(self):
        self.assertTrue(self.agent._is_developer_run("mcp_developer_run"))
        self.assertFalse(self.agent._is_developer_run("mcp_developer_read"))
        self.assertFalse(self.agent._is_developer_run("run_bash_command"))

    def test_gate_branch_names_developer_run(self):
        import inspect
        src = inspect.getsource(self.agent.agent_stream)
        self.assertIn("command_name == 'run_bash_command' or _is_developer_run(command_name)", src)

    def test_dispatch_refuses_unapproved_run(self):
        with mock.patch.object(self.mcp_client, "call_tool", return_value="ran") as call:
            out = self.agent._run_tool("mcp_developer_run", {"command": "ls"}, bash_approved=False)
            self.assertIn("NOT run", out)
            call.assert_not_called()
            self.assertEqual(self.agent._run_tool("mcp_developer_run", {"command": "ls"},
                                                  bash_approved=True), "ran")
            # Reading needs no approval.
            self.assertEqual(self.agent._run_tool("mcp_developer_read", {"path": "a"}), "ran")

    def test_instructions_mention_developer_only_when_on(self):
        self.assertIn("Change code with apply_patch", self.agent._instructions(coding=True))
        self.assertNotIn("Developer workspace", self.agent._instructions())


class TestRoutes(unittest.TestCase):
    """The Flask side of the off switch: the page, the routes and the sidebar
    entry all go away together."""

    @classmethod
    def setUpClass(cls):
        _import_freeclaw()
        sys.path.insert(0, os.path.join(ROOT, "Flask"))
        try:
            import main
        except Exception as e:                               # pragma: no cover
            raise unittest.SkipTest(f"Couldn't import Flask/main.py: {e}")
        cls.main = main

    def setUp(self):
        self.user = "devtest-" + os.urandom(3).hex()
        os.makedirs(os.path.join(self.main.STATIC_DIR, self.user, "files"), exist_ok=True)
        self.addCleanup(shutil.rmtree, os.path.join(self.main.STATIC_DIR, self.user), True)
        self.client = self.main.app.test_client()
        with self.client.session_transaction() as s:
            s["authenticated"] = True
            s["current_user"] = self.user

    def test_on(self):
        with mock.patch.dict(os.environ, {"FC_DISABLE_DEVELOPER": "", "FC_DISABLE_BASH": ""}):
            r = self.client.put("/api/dev/file", json={"user": self.user, "path": "a/hi.py",
                                                       "content": "print('hi')\n", "create": True})
            self.assertEqual(r.status_code, 200, r.get_json())
            tree = self.client.get(f"/api/dev/tree?user={self.user}").get_json()
            self.assertEqual([f["path"] for f in tree["files"]], ["a/hi.py"])
            self.assertEqual(self.client.put("/api/dev/file", json={
                "user": self.user, "path": "a/hi.py", "content": "", "create": True}).status_code, 409)
            self.assertEqual(self.client.get(f"/api/dev/file?user={self.user}&path=../../x").status_code, 400)
            body = self.client.post("/api/dev/run", json={"user": self.user, "path": "a/hi.py"}).get_data(as_text=True)
            events = [json.loads(l[6:]) for l in body.split("\n\n") if l.startswith("data: ")]
            self.assertEqual(events[0], {"type": "start", "command": "python a/hi.py"})
            self.assertEqual(events[-1]["type"], "end")
            self.assertEqual(events[-1]["code"], 0)
            self.assertIn("hi", "".join(e.get("text", "") for e in events))
            r = self.client.post("/api/dev/rename", json={"user": self.user, "from": "a/hi.py", "to": "b.py"})
            self.assertEqual(r.get_json()["path"], "b.py")
            self.assertEqual(self.client.delete(f"/api/dev/file?user={self.user}&path=b.py").status_code, 200)
            self.assertIn(b'id="icon-developer"', self.client.get("/chat").data)
            self.assertEqual(self.client.get("/developer").status_code, 200)

    def test_delete_folder(self):
        with mock.patch.dict(os.environ, {"FC_DISABLE_DEVELOPER": "", "FC_DISABLE_BASH": ""}):
            for path in ("proj/a.py", "proj/sub/b.txt"):
                self.client.put("/api/dev/file", json={"user": self.user, "path": path, "content": "x",
                                                       "create": True})
            outside = os.path.join(self.main.STATIC_DIR, self.user, "files", "keep.txt")
            with open(outside, "w") as f:
                f.write("keep")
            root = self.main.mcp_client.developer_workspace(self.user)
            os.symlink(outside, os.path.join(root, "proj", "link.txt"))
            r = self.client.delete(f"/api/dev/file?user={self.user}&path=proj")
            self.assertEqual(r.status_code, 400, "not without recursive")
            r = self.client.delete(f"/api/dev/file?user={self.user}&path=proj&recursive=1")
            self.assertEqual(r.status_code, 200, r.get_json())
            self.assertFalse(os.path.exists(os.path.join(root, "proj")))
            self.assertTrue(os.path.exists(outside), "a link inside is removed, not followed")
            r = self.client.delete(f"/api/dev/file?user={self.user}&path=.&recursive=1")
            self.assertNotEqual(r.status_code, 200, "never the workspace itself")
            self.assertTrue(os.path.isdir(root))

    def test_delete_folder_with_only_hidden(self):
        """A repo whose files are gone still holds .git, which the tree hides:
        the refusal says so, and recursive removes it."""
        with mock.patch.dict(os.environ, {"FC_DISABLE_DEVELOPER": "", "FC_DISABLE_BASH": ""}):
            root = self.main.mcp_client.developer_workspace(self.user)
            os.makedirs(os.path.join(root, "web", ".git", "objects"))
            tree = self.client.get(f"/api/dev/tree?user={self.user}").get_json()
            self.assertIn("web", tree["folders"])
            self.assertFalse([f for f in tree["files"] if f["path"].startswith("web/")], "looks empty")
            r = self.client.delete(f"/api/dev/file?user={self.user}&path=web")
            self.assertEqual(r.status_code, 400)
            self.assertIn(".git", r.get_json()["error"])
            r = self.client.delete(f"/api/dev/file?user={self.user}&path=web&recursive=1")
            self.assertEqual(r.status_code, 200, r.get_json())
            self.assertFalse(os.path.exists(os.path.join(root, "web")))

    def test_off(self):
        with mock.patch.dict(os.environ, {"FC_DISABLE_DEVELOPER": "1"}):
            self.assertEqual(self.client.get("/developer").status_code, 404)
            for method, url in (("get", f"/api/dev/tree?user={self.user}"),
                                ("get", f"/api/dev/file?user={self.user}&path=a.py"),
                                ("put", "/api/dev/file"), ("post", "/api/dev/run"),
                                ("post", "/api/dev/rename"), ("post", "/api/dev/stop")):
                with self.subTest(url=url):
                    r = getattr(self.client, method)(url, json={"user": self.user, "path": "a.py"})
                    self.assertEqual(r.status_code, 404)
            chat = self.client.get("/chat").data
            self.assertNotIn(b'id="icon-developer"', chat)
            self.assertNotIn(b'id="win-developer"', chat)


if __name__ == "__main__":
    unittest.main()


class TestCheckInputSwitch(unittest.TestCase):
    """FC_CHECK_INPUT=off: the new steps aren't offered or taken (a host deciding who has them)."""

    def test_off(self):
        import importlib
        import src.dev_check as dc
        with mock.patch.dict(os.environ, {"FC_CHECK_INPUT": "off"}):
            off = importlib.reload(dc)
            self.assertFalse(off.INPUT_STEPS)
            self.assertNotIn("rightclick", off.STEPS_HELP)
            with self.assertRaises(off.CheckError):
                off._step(None, "rightclick 1 1")
        on = importlib.reload(dc)
        self.assertTrue(on.INPUT_STEPS)
        self.assertIn("rightclick", on.STEPS_HELP)
