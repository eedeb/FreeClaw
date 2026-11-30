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

Only while a turn is open to it: start() when one starts, close() when it
ends. add() refuses at any other time, so the caller sends the message as a
turn of its own instead and nothing is lost between the two.
"""

import threading
from datetime import datetime

_lock = threading.Lock()

# How many messages can wait at once, and how long one can be: a page that
# keeps sending shouldn't grow a turn without bound.
MAX_WAITING = 10
MAX_CHARS = 8000


def start(sess):
    """A turn has started on `sess` and takes messages mid-turn."""
    with _lock:
        sess.steering_open = True
        sess.steering = []


def add(sess, text, source="chat"):
    """Queue `text` for `sess`'s running turn. False when no turn is open to
    it (the caller sends it as a new message) or too many are waiting."""
    text = str(text or "").strip()[:MAX_CHARS]
    if not text or sess is None:
        return False
    with _lock:
        if not getattr(sess, "steering_open", False):
            return False
        waiting = getattr(sess, "steering", None)
        if waiting is None:
            waiting = sess.steering = []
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
        return waiting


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
        sess.steering_open = False
        return waiting
