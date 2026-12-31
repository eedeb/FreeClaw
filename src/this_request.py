"""What the turn in flight was asked, for the checks that judge it.

They used to be given the person's last message and nothing else. In a
conversation that is often "ran it", "yes" or "the second one", and the job is
a message or two further up: asked whether a turn had strayed from "ran it",
the stuck check had nothing to hold it to, and it wandered for five minutes
(2026-12-30). So a short message comes with what it may be carrying on from.
"""
import re

SHORT = 80            # a message this long or less may lean on what came before it
BACK = 4              # how many of the person's messages to look back over for the job
ASKED_CLIP = 600
SAID_CLIP = 300


# The lines the chat page and the iPhone app put at the start of a message sent
# with files, one a file (Flask/templates/chat.html: FILE_TAG_RE).
_UPLOAD_TAG = re.compile(r'\s*\[File uploaded: "(.*?)" → (.*?)\]')
NAMES_SHOWN = 3


def uploads(text):
    """([(name, path), ...], the words after them) of a message sent with files."""
    text, at, files = str(text or ""), 0, []
    while m := _UPLOAD_TAG.match(text, at):
        files.append((m.group(1), m.group(2)))
        at = m.end()
    return files, text[at:].strip() if files else text


def words(text):
    """A message as a check that only sees the start of it should read it: ten
    files sent at once are a thousand characters before the first word, so
    several are said in one short line. One file is left as it is."""
    files, rest = uploads(text)
    if len(files) < 2:
        return text
    names = ", ".join(_line(n, 40) for n, _path in files[:NAMES_SHOWN])
    more = len(files) - NAMES_SHOWN
    return f"[{len(files)} files sent: {names}{f' and {more} more' if more > 0 else ''}] {rest}".rstrip()


def _text(m):
    c = m.get("content")
    if isinstance(c, list):
        c = " ".join(p.get("text", "") for p in c if isinstance(p, dict))
    return words(str(c or ""))


def _line(text, n):
    text = " ".join(text.split())
    return text if len(text) <= n else text[:n - 1] + "…"


def _theirs(m):
    """Not one FreeClaw wrote: a note, or a sub-agent's report (auto_kind). A
    turn that takes a report is still about what the person asked; held to the
    sub-agent's own task instead, a finished job was sent back to do that task
    again (2026-12-31)."""
    return m.get("role") == "user" and not m.get("auto") and not m.get("auto_kind")


def start_of_turn(messages):
    """Where the person's last message is, or 0."""
    return next((i for i in range(len(messages) - 1, 0, -1) if _theirs(messages[i])), 0)


def request(messages, start=None):
    """The person's last message; with a short one, what led up to it."""
    start = start_of_turn(messages) if start is None else start
    if not start:
        return ""
    last = _text(messages[start])
    if len(last.strip()) > SHORT:
        return last
    asked, said = [], ""
    for m in reversed(messages[1:start]):
        if m.get("role") == "assistant" and not asked and not said:
            said = _text(m).strip()
        elif _theirs(m) and _text(m).strip():
            asked.append(_text(m))
            if len(asked[-1].strip()) > SHORT or len(asked) == BACK:
                break
    if not asked:
        return last
    before = " / ".join(_line(a, ASKED_CLIP) for a in reversed(asked))
    return (last + "\n\n[Earlier in this conversation. If the message above carries on from it, that job is what is "
            "being asked for; if it starts something else, leave this out. They had written: " + before
            + (". The assistant's last answer ended: …" + " ".join(said.split())[-SAID_CLIP:] if said else "") + "]")
