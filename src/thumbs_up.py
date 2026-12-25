"""A 👍 on a message that shows something ready to send approves sending it.

Without this the 👍 tells the agent yes and then an approval card asks the same thing
again. src/app_permissions.py's gate asks approves() before it shows the card.

It counts only when all of this holds:
  * the 👍 was tapped in the chat by the signed-in person (heard(), from
    /chat): no email, bridge message or scheduled run can write itself one;
  * it's the last thing they said, and answers the reply just before it;
  * every part of what would be sent, who it goes to, the subject, the words, any
    file, was there to read in that reply. A greeting or a sign-off of a few
    words may differ (the draft says [Your name]). Anything else that wasn't
    shown, a changed word included, and the card comes up as ever;
  * nothing was sent on that 👍 already.
What's switched off in Settings, and sensitive details never
come here: the gate settles those itself.
"""
import re
import threading
import time

LASTS = 3600
_REACTED = re.compile(r"Reacted 👍[\U0001F3FB-\U0001F3FF\uFE0F]? \(yes\) to \u201c([\s\S]*)\u201d\s*")
# Arguments that say how, not what: never shown, and nothing the person would miss.
PLUMBING = {"user_id", "is_html", "thread_id", "message_id", "in_reply_to", "reply_to_id", "session_id", "sync_response_to_workbench",
            "thought", "current_step", "current_step_metric", "memory"}
# A greeting first, a sign-off and a name last: all that may differ from the draft.
_HELLO = re.compile(r"(?i:hi|hello|hey|dear|good (?:morning|afternoon|evening))(?: (?:(?i:there|all|team|everyone|folks|sir or madam)|"
                    r"[^\W\d_a-z][\w'\u2019-]*\.?(?: [^\W\d_a-z][\w'\u2019-]*\.?){0,2}))?[,!.]?")
_BYE = re.compile(r"(?:many thanks|thanks(?: again| so much)?|thank you(?: so much| again)?|(?:kind |best |warm )?regards|best(?: wishes)?|"
                  r"sincerely|cheers|yours(?: truly| sincerely)?|talk soon)[,.!]?", re.I)
_NAME = re.compile(r"[-\u2013\u2014 ]*(?:[^\W\d_a-z][\w'\u2019-]*\.?)(?: [^\W\d_a-z][\w'\u2019-]*\.?){0,2}")

_lock = threading.Lock()
_given = {}                      # profile -> when they tapped it


def tapped(user):
    with _lock:
        _given[user] = time.time()


def _open(user):
    with _lock:
        return time.time() - _given.get(user, 0) < LASTS


def spend(user):
    """The 👍 is used up; False if it already was."""
    with _lock:
        return time.time() - _given.pop(user, 0) < LASTS


def visible(markdown):
    """What a reader sees of a reply: a link's words, not where it goes."""
    t = re.sub(r"<!--[\s\S]*?(?:-->|$)", " ", str(markdown or ""))
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", t)
    t = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"(?m)^\s*\[[^\]]+\]:.*$", " ", t)
    return re.sub(r"<(?!https?://|[^\s<>]+@)[^>]*>", " ", t)


def _plain(text):
    """Words only, so a line break, a curly quote or bold doesn't matter; the
    marks that change what's meant (@ . $ - % /) stay inside words."""
    text = str(text or "").lower().replace("\u2019", "'").replace("\u2018", "'").replace("*", "").replace("`", "")
    text = re.sub(r"[^\w@.$%/:'+#&=?-]+", " ", text)
    return " ".join(w for w in (w.strip(".:'?-/_") for w in text.split()) if w)


def _has(shown, piece):
    p = _plain(piece)
    return not p or f" {p} " in f" {shown} "


def _leaves(value, key=""):
    if isinstance(value, dict):
        for k, v in value.items():
            if not str(k).startswith("__"):
                yield from _leaves(v, str(k))
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _leaves(v, key)
    elif value is not None and not isinstance(value, bool) and str(value).strip():
        yield key.lower(), str(value)


def shown_in(reply, arguments):
    """Whether `reply` showed the reader everything in `arguments`."""
    shown = _plain(visible(reply))
    seen = 0
    for key, value in _leaves(arguments):
        if key in PLUMBING:
            continue
        if re.search(r"<\s*[a-z!/][^>]*>", value, re.I) and not re.fullmatch(r"[^<>]*<[^<>\s]+@[^<>\s]+>\s*", value):
            return False                      # HTML can hold what nobody saw
        if _has(shown, value):
            seen += 1
            continue
        if key not in ("text", "body", "message", "content", "markdown_text", "message_body"):
            return False
        pieces = [p.strip() for p in re.split(r"\n+|(?<=[.!?])\s+", value) if p.strip()]
        for n, piece in enumerate(pieces):
            if _has(shown, piece):
                seen += 1
            elif not ((n == 0 and _HELLO.fullmatch(piece)) or (n >= len(pieces) - 2 and _BYE.fullmatch(piece))
                      or (n == len(pieces) - 1 and n and _NAME.fullmatch(piece)
                          and (_BYE.fullmatch(pieces[n - 1]) or "your name" in shown))):
                return False
    return seen > 0


def _text(message):
    c = message.get("content")
    if isinstance(c, list):
        c = " ".join(str(x.get("text") or "") for x in c if isinstance(x, dict))
    return str(c or "")


def answered(messages):
    """The reply the person's 👍 answers, when a 👍 is the last thing they said, or ""."""
    said = None
    for i in range(len(messages) - 1, -1, -1):
        m = messages[i]
        if m.get("role") == "user" and not m.get("auto"):
            said = i
            break
    if said is None:
        return ""
    got = _REACTED.fullmatch(_text(messages[said]).strip())
    if not got:
        return ""
    for m in reversed(messages[:said]):
        if m.get("role") == "user" and not m.get("auto"):
            return ""
        if m.get("role") == "assistant" and _text(m).strip():
            reply = _text(m)
            return reply if _has(_plain(visible(reply)), got.group(1).rstrip("\u2026")) else ""
    return ""


def approves(user, messages, tool, arguments):
    """Whether their 👍 approves this very call. Uses the 👍 up when it does."""
    if not user or not _open(user):
        return False
    reply = answered(messages or [])
    if not reply:
        return False
    calls = [arguments]
    if str(tool or "").upper() == "COMPOSIO_MULTI_EXECUTE_TOOL":
        calls = [t.get("arguments") for t in arguments.get("tools") or [] if isinstance(t, dict)]
        if len(calls) != 1:
            return False                      # one 👍, one thing
    if not all(isinstance(c, dict) and shown_in(reply, c) for c in calls):
        return False
    return spend(user)


def heard(user, message, answer):
    """The chat's own message from `user` (Flask/main.py /chat): a tapped 👍
    counts from now, and anything else they say ends one."""
    if not user:
        return
    if answer is True and _REACTED.fullmatch(str(message or "").strip()):
        tapped(user)
    else:
        with _lock:
            _given.pop(user, None)
