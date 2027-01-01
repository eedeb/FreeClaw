"""The last look: whatever the agent hands over is checked before it goes out.

This is the one check on a finished answer: is it all there, and is it right.
(The advisor, src/advisor.py, is for a turn that is stuck or gives up.) A model that has
just made something reads its own work as done: a 3D room built as a mirror
image of the photos passed "is it finished?" and "does it load without
errors?", and the same model, shown the same pictures afresh and told to hold
one against the other, saw it three times out of three (2026-12-30).

So a reply that hands something over, of any kind (an answer worked out from
what was read, a figure, a message, a plan, code, a page, a picture), gets one
request of its own to the agent's own model, which had no part in making it:
what was asked, what they gave, what the agent found, and the work as it is
now, files and pictures included. What it finds goes back to the agent as a
note, the agent fixes it with its own tools, and they get that answer. The
fixed work is looked at once more, LOOKS a turn at most.

Small talk isn't checked (Jev says whether a reply hands anything over), nor
what's said aloud on a call, which can't be taken back, unless it stopped early. A look that can't be
had never holds a reply up. FC_LAST_LOOK=0 turns it off.
"""
import json
import os
import re
import time

import src.advisor as advisor
import src.dev_server as dev_server
import src.jev as jev
import src.one_at_a_time as one_at_a_time
import src.session as sessions
import src.this_request as this_request
from src.logging_setup import get_logger

logger = get_logger(__name__)

ENV = "FC_LAST_LOOK"
KIND = "last_look"
PREFIX = "[A last look at your work, not typed by the user]"
LOOKS = 2                  # a turn: the work, and the work once it's been fixed
HANDS_OVER = 0.5           # how sure Jev is that the reply hands something over
LONG_REPLY = 600           # without Jev, a reply this long does, tools or not

REQUEST_CLIP = 4000
REPLY_CLIP = 8000
MEMORY_CLIP = 3000
EARLIER, EARLIER_CLIP = 6, 500
BEFORE, BEFORE_CLIP = 25, 160
# The newest results in full first, older ones by their start. At 2,500 each
# the look saw a fifth of the tables an answer was worked out from, and passed
# one that had left an overdue invoice out (2026-12-31).
RESULT_CLIP, RESULTS_TOTAL = 13000, 45000
RESULT_START = 200
ARG_CLIP = 300
# What a step was given is often the work itself (the emails it wrote, the
# events it made). Cut at 300 characters, twelve drafts showed as one, and the
# look "found" drafts to people who had none (2026-12-30).
ARGS_CLIP, ARGS_TOTAL = 8000, 16000
STEPS_SHOWN = 40
UNREAD = 4
FILES, FILE_CLIP, FILES_TOTAL = 5, 5000, 12000
SENT, GOT = 6, 6           # pictures: the person's, and the last of the work
SIDE = 1024
REPORT_CLIP = 2500         # of a sub-agent's report
WHOLE = 0.6                # how sure Jev is that the answer takes in a whole set

SYSTEM_PROMPT = """You are the last look before an AI agent hands its work to the person who asked for it. You had no part in making it. You see what they asked, what they gave, what the agent found and did, and what it is about to hand over: its reply, the files it made, pictures of them. Find what is wrong with it for them.

Go through it in this order:
1. What did they ask for, in all its parts, including limits they set (a length, a number, a format, a date, a tone, something to leave out)? Is each one there? Stopping with a part undone that it could do itself, saying it will do something next and not doing it, or saying it can't be done with another way untried is a problem: say what to do. Waiting for something only the person has or may decide is not.
2. Hold each thing handed over against what it came from. A picture of the work against the picture or description it was made from, one matching pair at a time: what is at its left, right, top and bottom, which way round, how many, what the writing says. A figure, name, date, price or quote against the source it was taken from. Work every sum and each step of a solution out for yourself, and write down what you got. A claim about what was done or tested against the step that did it.
   When it answers for a whole set, go down the set in the results yourself: every entry that belongs is there, and none that another result rules out. An entry it only saw in a list, or in a part that was cut out, and that could change the answer: say which to open.
3. Look at it as they will first meet it: the first screen, the opening line, the file as it opens. Is anything hidden, cut off, broken, empty, backwards, repeated or left as a placeholder?
4. Was it tried at all? A page, program, picture or document built for them that no step opened, ran or pictured needs that first: say what to open. A step that ran it and reported a sensible result has tried it, and a few lines shown in the reply can be checked by reading them.

"fix" when, told of it, they would want it done over: it is wrong, missing, broken, or would lead them to do the wrong thing. "ok" for everything else: your own taste, a loose word for the right thing, wording that could be nicer, extra things nobody asked for, small detail lost in the copies you see, a limit the reply already tells them about plainly. Making it again costs them money and time, so good enough work passes. Don't guess: name only a fault you can point to here. You see part of the work: a file only named, a result cut short ("[cut: …]"), or one you'd have liked to see isn't a fault, and the agent saw more. It also knows this person from its memory and earlier talk, shown in part: a detail from there isn't made up.

For each problem say what is wrong, where, and the smallest change that puts it right, so the agent can fix it without asking. Something they should have been told is put right by telling them, in the reply, never by taking away or undoing work they asked for. Worst first, five at most, a line each.

When the work has been looked at before, you are told what was found then. Check that those are put right, and that nothing broke in doing it; raise something new only if it is serious.

Answer with JSON only:
{"compared": ["what against what: same, or how it differs", …], "verdict": "ok" | "fix", "problems": ["…"]}
"compared" is your working from steps 1 to 4, a few words each. A difference that matters goes in "problems"."""

NOTE = ("Someone who had no part in the work looked over what you are about to hand over, against what was asked and "
        "what it came from, and found this:\n{problems}\n\nCheck each against the work itself. Fix the ones that are "
        "right, at their cause, with the smallest change that does it: something they weren't told goes in the "
        "answer, and what they asked for stays. Then look at the result the way they will before you answer. Leave "
        "what's right alone, and don't do again anything already sent, bought, booked or posted. One you can't fix, say plainly.")


def enabled():
    return os.environ.get(ENV, "1").strip().lower() not in ("0", "off", "false", "no")


def _state(sess):
    """This turn's looks. Tied to the turn's tool record, as the advisor's are."""
    record = getattr(sess, "turn_tool_names", None)
    held = getattr(sess, "_last_look", None)
    if held is None or held[0] is not record:
        held = (record, {"looks": 0, "found": []})
        sess._last_look = held
    return held[1]


def unfinished(follow):
    """Whether the reply check says it stopped early, or gives up (and the
    advisor, which has the first word on that, hasn't had it: agent._reply_verdict)."""
    return bool(follow and (follow.get("nudge") or follow.get("gave_up")))


def _may(sess, early=False):
    return (enabled() and not getattr(sess, "depth", 0) and _state(sess)["looks"] < LOOKS
            and (early or not advisor.spoken(sess)))


def _worked(sess):
    """Whether this turn used a tool."""
    return any(m.get("role") == "tool" for m in sess.messages[this_request.start_of_turn(sess.messages):])


def holds_reply(sess):
    """Whether a reply about to be written waits for its look: after tool use,
    as for the advisor's. One written straight off is seen as it's written."""
    return bool(_may(sess) and _worked(sess))


def due(sess, reply, follow):
    """Whether this reply stopped early, or hands something over, and hasn't had its looks.
    `follow` is the reply check's verdict (src/jev.py), or None."""
    text = str(reply or "").strip()
    early = unfinished(follow)
    if not text or not _may(sess, early) or text.startswith("(No response"):
        return False
    if early:
        return True
    if follow and follow.get("hands_over") is not None:
        return follow["hands_over"] >= HANDS_OVER
    return _worked(sess) or len(text) >= LONG_REPLY


# ── what it's shown ─────────────────────────────────────────

# Files written this turn, by the names the agent's tools take them under.
_WRITES = ("create_file", "create_page", "edit_file")
_PATCHED = re.compile(r"^\*\*\* (?:Add|Update) File: (.+?)\s*$|^\*\*\* Move to: (.+?)\s*$", re.M)
_NAMED = re.compile(r"(?<![\w/.:-])((?:[\w-][\w.-]*/)*[\w-][\w.-]*\.(?:png|jpe?g|webp|gif|pdf|csv|tsv|md|txt|html?|svg|"
                    r"py|js|ts|css|json|docx|xlsx|pptx))(?![\w/])", re.I)


def _args(call):
    try:
        args = json.loads((call.get("function") or {}).get("arguments") or "{}")
    except ValueError:
        return {}
    return args if isinstance(args, dict) else {}


def made(messages, start, reply):
    """The files handed over: what the reply names, then what the turn wrote,
    newest first."""
    names = [m.group(1) for m in _NAMED.finditer(str(reply or ""))]
    for m in reversed(messages[start:]):
        for call in reversed(m.get("tool_calls") or ()):
            tool, args = (call.get("function") or {}).get("name"), _args(call)
            if tool in _WRITES and isinstance(args.get("filename"), str):
                names.append(args["filename"])
            elif tool == "apply_patch":
                text = next((v for v in args.values() if isinstance(v, str) and "*** " in v), "")
                names += [a or b for a, b in _PATCHED.findall(text)]
    # "index.html" in the reply and "site/index.html" in a call are one file.
    out = []
    for n in names:
        if n and n not in out:
            out.append(n)
    return [n for n in out if not any(o != n and o.endswith("/" + n) for o in out)]


def _read(name):
    """(text, pictures) of one of the agent's files as it is now, or None."""
    import src.agent as agent
    try:
        got = agent._run_tool("read_file", {"filename": name})
    except Exception:                                    # noqa: BLE001: not there, or not readable
        return None
    if advisor.failed(got) or re.match(r"(?i)\W*(no such|there'?s no|couldn'?t|can'?t|file not found|not found)", str(got)):
        return None
    return str(got), list(getattr(got, "images", ()) or ())


def files(sess, messages, start, reply):
    """([text of each file], [(where, picture)])."""
    kept = list(sess.turn_tool_names)
    texts, shown, left = [], [], FILES_TOTAL
    try:
        for name in made(messages, start, reply)[:FILES]:
            got = _read(name)
            if not got:
                continue
            text, images = got
            shown += [(f"{name}, as it is now:", url) for url in images]
            if images or left < 200:
                texts.append(f"{name} ({'a picture, shown below' if images else 'not shown here'})")
                continue
            part = text[:min(FILE_CLIP, left)]
            left -= len(part)
            more = f"\n[cut: {len(text) - len(part)} more characters]" if len(text) > len(part) else ""
            texts.append(f"--- {name}\n{part}{more}")
    finally:
        sess.turn_tool_names[:] = kept                   # these reads aren't the turn's
    return texts, shown


_CUT = re.compile(r"\[… ([\d,]+ " + re.escape(dev_server.CUT_MARK) + r", [\d,]+ lines)")


def unread(messages, start):
    """A line on each result the agent was given with its middle cut out, which
    it can't be expected to notice it never saw."""
    calls = {c.get("id"): c.get("function") or {} for m in messages[start:] for c in m.get("tool_calls") or ()}
    out = []
    for m in messages[start:]:
        found = _CUT.search(advisor._content(m)) if m.get("role") == "tool" else None
        if found:
            fn = calls.get(m.get("tool_call_id"), {})
            out.append(f"- {fn.get('name')}({advisor._clip(fn.get('arguments'), BEFORE_CLIP)}): {found.group(1)}")
    return out[-UNREAD:]


def steps(messages, start):
    """What the turn did and what came back: the newest results at length."""
    results = {m.get("tool_call_id"): advisor._content(m) for m in messages[start:] if m.get("role") == "tool"}
    lines, left, args_left = [], RESULTS_TOTAL, ARGS_TOTAL
    calls = [c for m in messages[start:] for c in m.get("tool_calls") or ()]
    for call in reversed(calls[-STEPS_SHOWN:]):
        fn = call.get("function") or {}
        size = min(RESULT_CLIP, left) if left > RESULT_START else RESULT_START
        result = advisor._cut(results.get(call.get("id"), ""), size)
        left -= len(result)
        # A file's words are shown with the files.
        wrote = fn.get("name") in (*_WRITES, "apply_patch")
        given = advisor._cut(fn.get("arguments"), ARG_CLIP if wrote else max(ARG_CLIP, min(ARGS_CLIP, args_left)))
        args_left -= len(given)
        lines.append(f"{fn.get('name')}({given})\n  -> {result}")
    if len(calls) > STEPS_SHOWN:
        lines.append(f"({len(calls) - STEPS_SHOWN} earlier steps not shown)")
    return "\n".join(reversed(lines)) or "(no tool calls)"


def before(messages, start):
    """The steps of the messages before this one, by name: what they turned up
    is still in the agent's view, and not in this one."""
    calls = [c.get("function") or {} for m in messages[1:start] for c in m.get("tool_calls") or ()]
    return "\n".join(f"{fn.get('name')}({advisor._clip(fn.get('arguments'), BEFORE_CLIP)})" for fn in calls[-BEFORE:])


def earlier(messages, start):
    """The talk that led up to the request, a line each."""
    said = [(m["role"], advisor._content(m)) for m in messages[1:start]
            if m.get("role") in ("user", "assistant") and not m.get("auto") and advisor._content(m).strip()
            and not (m.get("follow") or {}).get("hidden")]
    return "\n".join(f"{'They' if role == 'user' else 'The agent'}: {advisor._clip(this_request.words(text), EARLIER_CLIP)}"
                     for role, text in said[-EARLIER:])


def told(messages, start, reply):
    """What they were already told this turn, before the reply going out now: a
    reply that got a nudge stays on their screen, and the one after it may only
    add to it."""
    said = [advisor._content(m) for m in messages[start + 1:]
            if m.get("role") == "assistant" and not m.get("tool_calls") and not (m.get("follow") or {}).get("hidden")]
    if said and said[-1].strip() == str(reply or "").strip():
        said.pop()
    return "\n\n".join(s for s in said if s.strip())[-REPLY_CLIP:]


def pictures(messages, start, more=()):
    """What the person sent and what the work looks like, as message parts. A
    follow-up ("no, build them out") is about pictures sent before it, so the
    last ones they sent count, whichever message that was."""
    theirs = next((m["images"] for m in reversed(messages[:start + 1])
                   if m.get("role") == "user" and not m.get("auto") and m.get("images")), ())
    calls = {c.get("id"): c.get("function") or {} for m in messages[start:] for c in m.get("tool_calls") or ()}
    got = []
    for m in messages[start + 1:]:
        if m.get("role") == "tool":
            fn = calls.get(m.get("tool_call_id"), {})
            where = f"{fn.get('name') or 'A tool'}({advisor._clip(fn.get('arguments'), ARG_CLIP)}) returned this:"
            got += [(where, url) for url in m.get("images") or ()]
    parts = []
    for where, url in [("The person sent this:", u) for u in theirs[:SENT]] + [*got, *more][-GOT:]:
        small = advisor._small(url, SIDE) if isinstance(url, str) and url.startswith("data:") else None
        if small:
            parts += [{"type": "text", "text": "\n" + where}, {"type": "image_url", "image_url": {"url": small}}]
    return parts


def brief(sess, messages, reply, found=()):
    """(text, pictures, whether there's more to it than words)."""
    import src.agent as agent
    start = this_request.start_of_turn(messages)
    texts, shown = files(sess, messages, start, reply)
    try:
        memory = agent._read_context()[:MEMORY_CLIP]
    except Exception:                                    # noqa: BLE001
        memory = ""
    asked = this_request.words(advisor._content(messages[start])) if start else ""
    reports = [advisor._content(m)[:REPORT_CLIP] for m in messages[start + 1:]
               if m.get("role") == "user" and m.get("auto_kind") and not m.get("auto")]
    parts = [f"TODAY: {time.strftime('%A, %B %d, %Y')}"]
    if memory.strip():
        parts.append("WHAT THE AGENT REMEMBERS ABOUT THEM:\n" + memory)
    talk = earlier(messages, start)
    if talk:
        parts.append("EARLIER IN THE CONVERSATION:\n" + talk)
    done = before(messages, start)
    if done:
        parts.append("STEPS IT TOOK FOR THOSE EARLIER MESSAGES (it still has what they returned; you don't, so work "
                     "that rests on them isn't unchecked):\n" + done)
    parts += ["THEY ASKED:\n" + (asked[:REQUEST_CLIP] or "(nothing)"),
              "WHAT THE AGENT DID:\n" + steps(messages, start),
              "FILES HANDED OVER OR MADE, AS THEY ARE NOW:\n" + ("\n".join(texts) or "(none)")]
    if reports:
        parts.append("REPORTS FROM HELPERS IT GAVE PART OF THIS TO (their word, not yet a check of it):\n"
                     + "\n\n".join(reports[-3:]))
    cut = unread(messages, start)
    if cut:
        parts.append("RESULTS THE AGENT ITSELF GOT WITH THE MIDDLE CUT OUT (unless a later step read that part, it has "
                     "never seen those entries):\n" + "\n".join(cut))
    if found:
        parts.append("WHAT THE LAST LOOK FOUND, SINCE WORKED ON:\n" + "\n".join("- " + f for f in found))
    already = told(messages, start, reply)
    if already:
        parts.append("ALREADY TOLD THEM THIS TURN, AND ON THEIR SCREEN (the reply only adds to it):\n" + already)
    answers = one_at_a_time.found(sess)
    if answers:
        parts.append("WHAT IT FOUND, ONE QUESTION AT A TIME (they haven't seen this: something here that matters to "
                     "what they asked and isn't in the reply is missing from it):\n" + answers)
    text = str(reply or "")
    parts.append("ITS REPLY, ABOUT TO GO OUT:\n" + text[:REPLY_CLIP]
                 + (f"\n[cut: {len(text) - REPLY_CLIP} more characters]" if len(text) > REPLY_CLIP else ""))
    pics = pictures(messages, start, shown)
    return "\n\n".join(parts), pics, bool(pics or texts)


# ── the look ────────────────────────────────────────────────

def parse(text):
    """The problems found: [] for none, None for an answer that can't be read."""
    m = re.search(r"\{.*\}", str(text or ""), re.S)
    try:
        data = json.loads(m.group(0)) if m else None
    except ValueError:
        data = None
    if not isinstance(data, dict) or data.get("verdict") not in ("ok", "fix"):
        return None
    if data["verdict"] == "ok":
        return []
    problems = data.get("problems")
    return [" ".join(str(p).split())[:600] for p in (problems if isinstance(problems, list) else [problems])
            if str(p or "").strip()][:5]


def _ask(sess, text, pics, hard, system=SYSTEM_PROMPT):
    """The request, from a Session of its own (as src/remember.py's is), so it
    has none of the conversation, its cache or its settings."""
    import src.agent as agent
    import src.responses_api as responses_api
    from src.side_questions import _collect
    side = sessions.Session(name=sess.name, static_dir=sess.static_dir)
    side.approval_user = sess.approval_user or sess.name
    side.approval_interactive = False
    with sessions.use(side):
        stream, _provider = agent._create_completion(
            model=agent.DEFAULT_MODEL, temperature=0, top_p=1, tools=None, stream=True,
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": [{"type": "text", "text": text}, *pics] if pics else text}],
            **({responses_api.EFFORT_KEY: "high"} if hard else {}))
        return _collect(stream)


def after_reply(sess, messages, reply, follow):
    """The look at a finished reply: a verdict shaped like the advisor's when
    there's something to fix, else None. Never raises."""
    if not due(sess, reply, follow):
        return None
    state = _state(sess)
    state["looks"] += 1
    started = time.monotonic()
    try:
        text, pics, hard = brief(sess, messages, reply, state["found"])
        # Going down a whole set for what was left out takes thinking.
        hard = hard or float((follow or {}).get("whole") or 0) >= WHOLE
        try:
            problems = parse(_ask(sess, text, pics, hard))
        except Exception:                                # noqa: BLE001
            if not pics:
                raise
            logger.warning("The last look couldn't be had with pictures; looking without")
            problems = parse(_ask(sess, text, (), hard))
    except Exception:
        logger.exception("The last look couldn't be had")
        return None
    logger.info("Last look %s: %s in %sms", state["looks"],
                "unreadable" if problems is None else f"{len(problems)} to fix",
                int((time.monotonic() - started) * 1000))
    if not problems:
        return None
    state["found"] = problems
    listed = "\n".join("- " + p for p in problems)
    return {"verdict": "fix", "kind": KIND, "advice": NOTE.format(problems=listed), "shown": listed}
