"""What the turn in flight was asked, for the checks that judge it.

They used to be given the person's last message and nothing else. In a
conversation that is often "ran it", "yes" or "the second one", and the job is
a message or two further up: asked whether a turn had strayed from "ran it",
the stuck check had nothing to hold it to, and it wandered for five minutes
(2026-12-30). So a short message comes with what it may be carrying on from.
"""
SHORT = 80            # a message this long or less may lean on what came before it
BACK = 4              # how many of the person's messages to look back over for the job
ASKED_CLIP = 600
SAID_CLIP = 300


def _text(m):
    c = m.get("content")
    if isinstance(c, list):
        c = " ".join(p.get("text", "") for p in c if isinstance(p, dict))
    return str(c or "")


def _line(text, n):
    text = " ".join(text.split())
    return text if len(text) <= n else text[:n - 1] + "…"


def _theirs(m):
    return m.get("role") == "user" and not m.get("auto")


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
