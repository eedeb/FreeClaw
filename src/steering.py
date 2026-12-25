"""Messages sent while the agent is working (steering).

The chat used to hide Send while a turn ran: the only way to say "no, the
other file" or "also cc Sam" was Stop, which threw the turn's work away. Now a
message typed mid-turn waits here, on the conversation's Session, and the
agent loop picks it up at its next checkpoint (src/agent.py: after a tool
result, before the model is asked to carry on), as a user message in the
conversation. It reads it with everything the turn has done so far, so it can
change course without starting over. A message that lands after the turn's
last request is still answered: the turn carries on with it (agent_stream's
end of turn), and one that arrives later still, while the turn is winding up,
is run by whoever is closing it (Flask's /chat: close()).

An emoji reaction (Flask/templates/_reactions.html) is a message too, but not
something to act on: it never starts a turn, interrupts one, or gets a reply
of its own. It's put in the conversation (when the turn ends, if one is
running), and the agent reads it just ahead of the person's next message
(turn_start). The exception never comes here: a reaction to a reply that ends
by offering something is the answer to it, and the chat sends it to /chat as a
message (`answer`).

Only while a turn is open to it: start() when one starts, close() when it
ends. add() refuses at any other time, so the caller sends the message as a
turn of its own instead and nothing is lost between the two.
"""

import re
import threading
from datetime import datetime

_lock = threading.Lock()

# How many messages can wait at once, and how long one can be: a page that
# keeps sending shouldn't grow a turn without bound.
MAX_WAITING = 10
MAX_CHARS = 8000

# What the page sends for a reaction (its RE).
_REACTION = re.compile(r"Reacted \S{1,8}(?: \((?:yes|no)\))? to (?:\u201c[\s\S]*\u201d|a message)\s*")


def is_reaction(text):
    return bool(_REACTION.fullmatch(str(text or "").strip()))


# A yes or no with nothing else in it, which means nothing without what it answers.
_BARE_ANSWER = re.compile(r"\W*(?:(?:yes|yep|yeah|yup|sure|ok|okay|no|nope|nah|please|do it|go ahead|go for it|send it|"
                          r"sounds good|perfect|thanks|thank you)\W*){1,3}", re.I)
_QUOTED = re.compile(r"to \u201c([\s\S]*)\u201d\s*$")


def _plain(text):
    return re.sub(r"\s+", " ", re.sub(r"[*_`#>\[\]()~|\u2026]", "", str(text or ""))).strip().lower()


def answered(messages, start):
    """The messages (by index, before `start`) that the turn starting at `start` answers:
    the one each reaction is on, and the last reply when the turn is a reaction or a bare
    "yes", each with the message it was a reply to. Without them the agent goes looking for
    the draft it was told to send, or for the email that draft answers."""
    turn = [str(m.get("content") or "") for m in messages[start:] if m.get("role") == "user"]
    replies = [i for i in range(start - 1, 0, -1) if messages[i].get("role") == "assistant"
               and isinstance(messages[i].get("content"), str) and messages[i]["content"].strip()]
    found = set()
    for text in turn:
        if is_reaction(text):
            quoted = _QUOTED.search(text.strip())
            want = _plain(quoted.group(1))[:40].strip() if quoted else ""
            hit = next((i for i in replies if want and want in _plain(messages[i]["content"])), None)
            found.update([hit] if hit is not None else replies[:1])
        elif _BARE_ANSWER.fullmatch(text.strip()):
            found.update(replies[:1])
    for i in list(found):
        asked = next((j for j in range(i - 1, 0, -1) if messages[j].get("role") == "user"), None)
        if asked is not None:
            found.add(asked)
    return found


def turn_start(messages):
    """Where the turn of the message at the end of `messages` starts: there,
    or at the reactions made since the reply before it."""
    i = len(messages) - 1
    while i > 1 and messages[i - 1].get("role") == "user" and is_reaction(messages[i - 1].get("content")):
        i -= 1
    return i


def start(sess):
    """A turn has started on `sess` and takes messages mid-turn."""
    with _lock:
        sess.steering_open = True
        sess.steering = []
        sess.steering_reactions = []


def add(sess, text, source="chat"):
    """Queue `text` for `sess`'s running turn. False when no turn is open to
    it (the caller sends it as a new message) or too many are waiting."""
    text = str(text or "").strip()[:MAX_CHARS]
    if not text or sess is None:
        return False
    with _lock:
        if not getattr(sess, "steering_open", False):
            return False
        kind = "steering_reactions" if is_reaction(text) else "steering"
        waiting = getattr(sess, kind, None)
        if waiting is None:
            waiting = []
            setattr(sess, kind, waiting)
        if len(waiting) >= MAX_WAITING:
            return False
        waiting.append({"text": text, "source": source,
                        "ts": datetime.now().strftime("%Y-%m-%d %H:%M")})
        return True


def take(sess):
    """Everything waiting for `sess`, oldest first, and the queue emptied."""
    with _lock:
        waiting = list(getattr(sess, "steering", None) or ())
        sess.steering = []
        return waiting


def pending(sess):
    with _lock:
        return bool(getattr(sess, "steering", None))


def close(sess):
    """End the turn's intake. If messages arrived after its last checkpoint,
    returns them and stays open (the caller runs them as the next part of the
    turn, then calls close() again); otherwise closes and returns []."""
    with _lock:
        waiting = list(getattr(sess, "steering", None) or ())
        sess.steering = []
        if not waiting:
            sess.steering_open = False
            _keep_reactions(sess)
        return waiting


def _keep_reactions(sess):
    """This turn's reactions, into the conversation. Under the lock."""
    sess.messages.extend(as_message(i) for i in getattr(sess, "steering_reactions", None) or ())
    sess.steering_reactions = []


def keep_reactions(sess):
    """For a turn that failed, before what it did is saved."""
    with _lock:
        _keep_reactions(sess)


def is_open(sess):
    with _lock:
        return bool(sess is not None and getattr(sess, "steering_open", False))


def as_message(item):
    """A queued message as it goes into the conversation."""
    return {"role": "user", "content": item["text"], "steered": True, "ts": item["ts"]}


def joined(items):
    """Several late messages as one request."""
    return "\n\n".join(i["text"] for i in items)


def shut(sess):
    """Close the intake whatever is waiting (a turn that failed); returns
    what was left so it isn't lost silently."""
    with _lock:
        waiting = list(getattr(sess, "steering", None) or ())
        sess.steering = []
        sess.steering_reactions = []
        sess.steering_open = False
        return waiting
