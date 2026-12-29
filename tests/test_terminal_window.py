"""The Terminal window is the chat drawn again: what it reads and presses is all the
chat's own (Flask/templates/_terminal.html, _terminal_script.html, chat.html).

Run from the repo root:  python -m unittest discover -s tests
"""

import os
import re
import unittest

FOLDER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "Flask", "templates")


def read(name):
    with open(os.path.join(FOLDER, name), encoding="utf-8") as f:
        return f.read()


PAGE, WINDOW, SCRIPT = read("chat.html"), read("_terminal.html"), read("_terminal_script.html")


class TestTerminalWindow(unittest.TestCase):

    def test_it_asks_the_server_for_nothing_itself(self):
        for own in ("fetch(", "EventSource", "XMLHttpRequest", "WebSocket", "innerHTML", "insertAdjacentHTML"):
            self.assertNotIn(own, SCRIPT)
        self.assertIn("sendMessage();", SCRIPT)

    def test_the_window_is_there_before_the_windows_are_wired_up(self):
        self.assertLess(PAGE.index('{% include "_terminal.html" %}'), PAGE.index("document.querySelectorAll('.win').forEach"))
        self.assertGreater(PAGE.index('{% include "_terminal_script.html" %}'), PAGE.index("const agentBrowser"))
        for button in ("wl close", "wl min", "wl max", "win-bar", "win-resize"):
            self.assertIn(button, WINDOW)

    def test_every_message_and_step_says_when_it_was_made(self):
        self.assertEqual(len(re.findall(r"[^n] stamp\(|\(stamp\(", PAGE)), 4)
        self.assertIn("markToolLiveDone(activeToolIndicator, evt.name, evt.result)", PAGE)

    def test_a_turns_end_leaves_the_cursor_in_the_terminal(self):
        turn = PAGE[PAGE.index("async function streamTurn("):PAGE.index("async function watchLive(")]
        lines = re.findall(r".*inputEl\.focus\(\);", turn)
        self.assertEqual(len(lines), 2)
        for line in lines:
            self.assertIn("!agentTerminal.typing()", line)

    def test_commands_open_it_and_other_tools_dont(self):
        names = re.search(r"const isTerminal = n => /(.*?)/\.test", SCRIPT).group(1)
        for name in ("run", "start_job", "check_job", "computer"):
            self.assertRegex(name, names)
        for name in ("web_search", "browser_do", "mcp_browser_navigate", "run_routine"):
            self.assertNotRegex(name, names)

    def test_a_command_is_read_by_every_name_the_tool_takes(self):
        with open(os.path.join(FOLDER, "..", "..", "src", "dev_server.py"), encoding="utf-8") as f:
            names = re.search(r'_RUN_ALIASES = \{"command": \((.*?)\), "file": \((.*?)\)', f.read())
        for name in ["command", "file"] + re.findall(r'"(\w+)"', names.group(0)):
            self.assertIn("args." + name, SCRIPT)


if __name__ == "__main__":
    unittest.main()
