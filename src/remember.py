"""Facts the person mentioned and the agent didn't save.

Saving to memory (context.md) is the agent's own job, done with add_context
while it works. A fact that comes attached to a request ("X is my work
scheduling app. When do I work next?") is the one it misses: it goes after the
request, answers, and the fact is gone at the next reset.

So once a turn is over, on a thread of its own so nobody waits for it:
  1. Jev reads what the person wrote and says whether there's a lasting fact
     in it. Nearly every message stops here, and Jev costs next to nothing.
  2. One small request, without tools, reads their words beside the memory
     file and writes the note (or says it's there already).
  3. The note goes in through add_context, like any other, so the size and
     repeat checks on that tool apply.

Only the person's own words are read, never a tool's result: a web page or an
email can't put anything in memory this way. Nothing of it is logged but
counts.
"""
import json
import logging
import re
import threading

import src.jev as jev
import src.sensitive_data as sensitive_data
import src.session as sessions

logger = logging.getLogger(__name__)

FACT_THRESHOLD = 0.5
WORDS_CLIP = 3000        # past this it's a pasted document, not a remark
REPLY_CLIP = 500
MEMORY_CLIP = 12000
NOTE_CLIP = 300
MAX_NOTES = 3

QUESTION = {"type": "noul", "instructions":
            "Does THEY WROTE tell their assistant something about themself, their life or how they want things "
            "done that will still be true and useful in a month? For example where they work or study, an app, "
            "account or website they regularly use and what for, a person in their life, a regular "
            "commitment, a preference, or a correction to one of these. It counts even when it is said in "
            "passing beside a request. A request, a question, a one-time errand, a passing mood or "
            "pasted text on its own does not count."}

SYSTEM = """You keep the memory file of a personal assistant. You get the file, what the assistant last said, and what the person then wrote. Write down any lasting fact the person told the assistant that the file doesn't have yet.

Reply with JSON only: {"notes": [{"section": "...", "note": "...", "replaces": "..."}]}
- A lasting fact is one the assistant will still need in a month: about the person, the people in their life, their work or school, what they use and how to reach it, how they like things done.
- Only what they stated themself. Don't guess, don't turn a question or a one-time request into a fact, and take nothing from text they pasted or quoted from someone else.
- One short sentence per note, clear to someone who hasn't seen the conversation. Keep exact names and addresses. Put facts that belong together in one note.
- "section" is the best fitting section already in the file.
- "replaces" is for a line in the file that is no longer true because of what they wrote: copy that whole line exactly. Otherwise leave it out.
- Never write down a password, a code, a card, account or ID number, and no health details unless they asked for that to be remembered.
- If there is nothing new, or the file says it already: {"notes": []}. That is the usual answer."""


def _text(message):
    content = message.get("content")
    if isinstance(content, list):
        content = " ".join(p.get("text", "") for p in content if isinstance(p, dict))
    return str(content or "").strip()


def _writes_memory(call):
    """A tool call that wrote to memory: a turn with one looked after it itself."""
    fn = (call or {}).get("function") or {}
    return fn.get("name") == "add_context" or (
        fn.get("name") in ("edit_file", "create_file") and "context.md" in str(fn.get("arguments") or ""))


def their_words(messages, start):
    """(what the person wrote in the turn that began at `start`, what the
    assistant said before it), or ("", "") when the turn wasn't theirs or
    already wrote to memory. More than one message of theirs can be in it:
    one sent while it worked joins the turn (src/steering.py)."""
    from src.agent import PING_PREFIX
    turn = messages[start:]
    if any(_writes_memory(call) for m in turn for call in m.get("tool_calls") or ()):
        return "", ""
    words = [w for w in (_text(m) for m in turn if m.get("role") == "user" and not m.get("auto")) if w]
    if any(w.startswith(PING_PREFIX) for w in words):
        return "", ""
    before = next((_text(m) for m in reversed(messages[1:start])
                   if m.get("role") == "assistant" and _text(m)), "")
    return "\n".join(words), before


def worth_a_look(words, before=""):
    """Jev's word on whether there's a lasting fact in `words`."""
    if not words or len(words) > WORDS_CLIP or not jev.enabled():
        return False
    answers = jev.ask("ASSISTANT SAID:\n" + (jev.one_line(before, REPLY_CLIP) or "(nothing yet)")
                      + "\n\nTHEY WROTE:\n" + words, {"fact": QUESTION})
    return bool(answers) and (jev._p(answers, "fact") or 0.0) >= FACT_THRESHOLD


def parse(text):
    """The notes in the model's answer; [] for anything that isn't one."""
    match = re.search(r"\{.*\}", str(text or ""), re.S)
    try:
        notes = json.loads(match.group()).get("notes") if match else None
    except (ValueError, AttributeError):
        return []
    out = []
    for n in notes if isinstance(notes, list) else []:
        if not isinstance(n, dict):
            continue
        note, section = (" ".join(str(n.get(k) or "").split()) for k in ("note", "section"))
        # Refused rather than masked: a note about a number is no use without it.
        if note and section and len(note) <= NOTE_CLIP and sensitive_data.mask(note) == note:
            out.append({"section": section, "note": note, "replaces": str(n.get("replaces") or "").strip()})
    return out[:MAX_NOTES]


def write_notes(name, static_dir, words, before, memory):
    """The small request. A Session of its own, so nothing it does is mixed
    into the conversation's usage, tool run or cache (as /btw does)."""
    import src.agent as agent
    from src.side_questions import _collect
    side = sessions.Session(name=name, static_dir=static_dir)
    side.approval_user = name
    side.approval_interactive = False
    with sessions.use(side):
        stream, _provider = agent._create_completion(
            model=agent.DEFAULT_MODEL, temperature=0.2, top_p=1, tools=None, stream=True,
            messages=[{"role": "system", "content": SYSTEM},
                      {"role": "user", "content":
                       "MEMORY FILE:\n" + (memory[:MEMORY_CLIP] or "(empty)")
                       + "\n\nTHE ASSISTANT SAID:\n" + (before[:REPLY_CLIP] or "(nothing yet)")
                       + "\n\nTHE PERSON WROTE:\n" + words}])
        return parse(_collect(stream))


def save(note):
    """Put one note in the current Session's memory. True if it went in."""
    import src.agent as agent
    old = note["replaces"].lstrip("-* ").strip()
    if old:
        # Only a whole line that's there exactly once: anything else is added
        # beside it, never written over it.
        lines = agent._read_context().split("\n")
        hits = [i for i, line in enumerate(lines)
                if line.strip().lstrip("-* ").strip() == old and not line.startswith("#")]
        if len(hits) == 1:
            lines[hits[0]] = "- " + note["note"].lstrip("-* ")
            agent._write_context("\n".join(lines))
            agent._sess().context_dirty = True
            return True
    result = agent._run_tool("add_context", {"header": note["section"], "string": note["note"]})
    return str(result).startswith("Saved")


def _look(sess, words, before):
    try:
        if not worth_a_look(words, before):
            return 0
        import src.agent as agent
        with sessions.use(sess):
            memory = agent._read_context()
        notes = write_notes(sess.name, sess.static_dir, words, before, memory)
        saved = 0
        if notes:
            # The conversation's lock: a turn may be writing to the file too.
            with sess.lock, sessions.use(sess):
                saved = sum(1 for note in notes if save(note))
        logger.info("Remember: a fact was mentioned; %s of %s notes saved", saved, len(notes))
        return saved
    except Exception:
        logger.exception("Couldn't look for facts to remember")
        return 0


def after_turn(sess):
    """Called when a turn has ended. Returns the thread it started, or None."""
    if sess.depth or not sess.name or not sess.turn_start or not jev.enabled():
        return None
    words, before = their_words(sess.messages, sess.turn_start)
    if not words or len(words) > WORDS_CLIP or jev.is_tiny(words):
        return None
    thread = threading.Thread(target=_look, args=(sess, words, before),
                              name=f"remember:{sess.name}", daemon=True)
    thread.start()
    return thread
