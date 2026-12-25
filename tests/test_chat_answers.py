"""What the chat page makes of a 👍 and of messages that wake the agent by themselves:
the page's own functions, run in node."""
import json
import os
import shutil
import subprocess
import unittest

PAGE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "Flask", "templates", "chat.html")

YES_OR_NO = ["Should I send it?", "Want me to send this email?", "Does that time work for you?",
             "Here it is. OK to send?", "Send it?", "Should I tell you when it changes?", "¿Lo envío?",
             "That clashes with your dentist. Can I ask for 6:15?"]
OPEN = ["What time works for you?", "It is free. When would you like to go?", "If so, which day?", "Sent.",
        "Done, I will check Friday.", "How about 6?", "Free Thursday, but when?", ""]
WATCH = ("PING [due 2027-01-13 02:14]: Routine: Watching. The page you're watching for me has something new: "
         "Dog-friendly 1-bed, https://homes.example/ . I'm waiting for: a flat")
PING = "PING [due 2027-01-14 17:30]: Check traffic to the showing"
BRIEF = "PING [due 2027-01-14 07:50]: Routine: Morning briefing. Write my brief"
MAIL = ('[A reply to your email, to a@mail.example, from Dana Whitlock <dana@homes.example>: you asked to be told when '
        'they wrote back to "Showing". It came Wednesday.]\nSubject: Re: Showing\n\nThursday at 5:30 works.\n\n'
        '[Take it as far as you can before you ask. Nothing is sent back automatically.]')


@unittest.skipUnless(shutil.which("node"), "needs node")
class TestChatAnswers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(PAGE, encoding="utf-8") as f:
            page = f.read()

        def cut(start, end):
            i = page.index(start)
            return page[i:page.index(end, i)]
        js = "\n".join((
            "const ADVISOR_NOTE='',ADVISOR_CHECKUP_NOTE='',REDO_NOTE='~',UNDO_NOTE='',FOLLOW_NOTE='';",
            cut("  const WAKE_PING", "  // ── Undo a turn's file changes"),
            cut("  const ROUTINE_RUN", "  function addRoutineCard"),
            cut("  const OPEN_QUESTION", "  // `text` is the message as it reads"),
            f"const Q={json.dumps(YES_OR_NO + OPEN)}, T={json.dumps([WATCH, PING, BRIEF, MAIL, 'hello'])};",
            "console.log(JSON.stringify({q:Q.map(yesOrNo), t:T.map(t=>{const k=autoKindOf({},t);"
            " return [k, k?autoNote(k,t):null];})}));"))
        done = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        assert done.returncode == 0, done.stderr
        cls.out = json.loads(done.stdout)

    def test_a_thumb_answers_any_yes_or_no_question(self):
        self.assertEqual(self.out["q"], [True] * len(YES_OR_NO) + [False] * len(OPEN))

    def test_wake_messages_are_notes(self):
        watch, ping, brief, mail, person = self.out["t"]
        self.assertEqual((watch[0], watch[1][0]), ("ping", "👀 Something new: Dog-friendly 1-bed"))
        self.assertEqual((ping[0], ping[1][0]), ("ping", "⏰ Check traffic to the showing"))
        self.assertFalse(brief[0], "the brief has its own card")
        self.assertEqual((mail[0], mail[1][0]), ("email", "✉️ Dana Whitlock wrote back: Re: Showing"))
        self.assertEqual(mail[1][1].strip(), "Thursday at 5:30 works.", "the note to the agent isn't shown")
        self.assertFalse(person[0])


if __name__ == "__main__":
    unittest.main()
