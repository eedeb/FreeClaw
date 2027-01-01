"""One guard against a turn going round in circles.

The agent loop ends only when the model stops asking for tools, so a model that
keeps asking runs on. What breaks the pattern isn't a reminder (a real run
listed its own previous sends each round and sent again anyway), it's a step
where the tool does not run. So, for the length of a turn:

  * a call that has given the same answer twice running, with the same
    arguments, isn't run again: it would answer the same. Its answer comes back
    with the note. (Looks at a page get one more, LOOK_SAME.)
  * the same call IN_A_ROW times in a row isn't run again, whatever it answers.
  * a few tools have a most for one turn (MOST): notes saved, searches, emails
    to one address.
  * a tool held OFF_AFTER times on the same call is off for the rest of the turn.

Different arguments are different work, however many there are in a row: reading
ten files or clicking through a page is never held. Browser steps whose repeat
is progress (scroll, Tab, "next") and waiting on a job are left alone.

This took the place of four rules in src/agent.py (the same tool three times in
a row, the same call three times, the same answer, and a host's own "stuck"
count) and separate limits on notes, searches and emails, each with a note of
its own (January 2027).
"""
import hashlib
import json

SAME_ANSWER = 2
LOOK_SAME = 3
IN_A_ROW = 6
OFF_AFTER = 2
SHOWN = 1500

# The most of a tool one turn gets: how many, and the argument it's counted by,
# if any. Only calls that worked count.
MOST = {"add_context": (12, None), "web_search": (8, None), "send_email": (3, "to")}
MOST_NEXT = {
    "web_search": "If the answer isn't in what you found, open the likeliest pages yourself, with the browser or run; "
                  "if that can't find it either, say so plainly: don't fill the gap from your weights, and don't "
                  "name a source you didn't open.",
}

# The browser's steps whose identical repeat is progress: scrolling on, a
# carousel's "next" at the same place, Tab through a form.
_PROGRESS = frozenset(f"mcp_browser_{t}" for t in ("click", "scroll", "key", "back", "drag"))
# The ones that only look: asking again is how a page that changes is followed.
_LOOKS = frozenset(f"mcp_browser_{t}" for t in ("screenshot", "read_text", "find"))

SAME_NOTE = ("'{name}' was NOT run: the same call has already given the same result {n} times this turn, so it would "
             "again. That result:\n{result}")
ROW_NOTE = ("'{name}' was NOT run. You have made this same call {n} times in a row, so it was held back automatically. "
            "That is about this one call, not the request: if the request is done, answer the user now; if it isn't, "
            "carry on another way (a different tool, other arguments, another source, a small program of your own).")
MOST_NOTE = "'{name}' was NOT run: this turn has already used it {n} times{by}, the most one turn can. {next}"
OFF_NOTE = "'{name}' was NOT run: it is off for the rest of this turn. Carry on another way, or answer with what you have."


def signature(args):
    """A short fingerprint of a call's arguments."""
    try:
        text = json.dumps(args or {}, sort_keys=True, default=str)
    except Exception:                                    # noqa: BLE001: compared as it prints, then
        text = repr(args)
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()


def digest(result):
    """What makes two results the same: the text and any pictures with it. A
    screenshot's text is only the page's title and address, the same however
    much the page has changed; words that come with a page are left out the
    second time in a row (browser_server._new_words), and the picture says the same."""
    d = hashlib.sha1(str(result).split("\n\nText in view:\n", 1)[0].encode("utf-8", "replace"))
    for image in getattr(result, "images", None) or ():
        d.update(b"\0" + str(image).encode("utf-8", "replace"))
    return d.hexdigest()


def _state(sess):
    """This turn's counts, tied to the turn's tool record, as the advisor's are."""
    record = getattr(sess, "turn_tool_names", None)
    held = getattr(sess, "_repeat_guard", None)
    if held is None or held[0] is not record:
        held = (record, {"answers": {}, "used": {}, "held": {}, "off": set(), "last": None, "row": 0})
        sess._repeat_guard = held
    return held[1]


def reset(sess):
    """Start over: they wrote something new into the turn."""
    sess._repeat_guard = None


def _most(name, args):
    """(the key it's counted under, how many, the argument) for a tool with a most."""
    name = "web_search" if name == "search" else name         # its old name
    short = next((t for t in MOST if name == t or (name.startswith("mcp_") and name.endswith("_" + t))), None)
    if not short:
        return None
    n, by = MOST[short]
    return (short, str((args or {}).get(by) or "").strip().lower() if by else ""), n, by


def _exempt(name):
    return name in _PROGRESS or name.endswith("check_job")


def check(sess, name, args):
    """None to run this call, or (why, the note that stands in for its result).
    `why` is "same_call", "same_answer", "most" or "off"."""
    state, key = _state(sess), (name, signature(args))
    if name in state["off"]:
        return "off", OFF_NOTE.format(name=name)
    state["row"] = state["row"] + 1 if state["last"] == key else 1
    state["last"] = key
    most = _most(name, args)
    if most and state["used"].get(most[0], 0) >= most[1]:
        return "most", MOST_NOTE.format(name=name, n=most[1], by=f" for that '{most[2]}'" if most[2] else "",
                                        next=MOST_NEXT.get(most[0][0], "Say what's left in your answer."))
    if _exempt(name):
        return None
    seen = state["answers"].get(key)
    if seen and seen[1] >= (LOOK_SAME if name in _LOOKS else SAME_ANSWER):
        held = "same_answer", SAME_NOTE.format(name=name, n=seen[1], result=seen[2][:SHOWN])
    elif state["row"] > IN_A_ROW:
        held = "same_call", ROW_NOTE.format(name=name, n=IN_A_ROW)
    else:
        return None
    state["held"][key] = state["held"].get(key, 0) + 1
    if state["held"][key] >= OFF_AFTER:
        state["off"].add(name)
    return held


def note(sess, name, args, result, worked=True):
    """A call ran and answered `result`."""
    state, key, d = _state(sess), (name, signature(args)), digest(result)
    most = _most(name, args)
    if most and worked:
        state["used"][most[0]] = state["used"].get(most[0], 0) + 1
    seen = state["answers"].get(key)
    if seen and seen[0] == d:
        seen[1] += 1
    else:
        state["answers"][key] = [d, 1, str(result)]


def left(sess, tools):
    """`tools` without the ones that are off for the rest of the turn."""
    off = _state(sess)["off"]
    if not off or not tools:
        return tools
    return [t for t in tools if (t.get("name") or (t.get("function") or {}).get("name")) not in off]
