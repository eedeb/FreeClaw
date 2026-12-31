"""The advisor: a second model that checks the agent's work.

The agent's own model is chosen to be cheap enough to run every step. Now and
then it goes wrong in a way it can't see from the inside: it loops on a tool,
says it did something a tool refused, saves the same note over and over, or
writes a mistake into its memory. The advisor is a stronger model, called only
when something looks off, that reads a short account of the turn and says what
to fix. It never acts. The agent reads the advice and does the fixing with its
own tools, under the same approvals as everything else it does.

It is called:

  * **in trouble, mid-turn** (`note_tool()`): a call held back as a loop, or
    the turn being stuck. From the third failed tool result, and every
    STEP_EVERY calls of a long turn, Jev is asked whether it is (jev.stuck):
    different tries at one thing ending the same way. Failures it's getting
    past, each a new one, are ordinary work and bring nobody. From call
    LOOK_FIRST, every LOOK_EVERY, it's asked with nothing wrong to see: a turn
    can be busy, fail at nothing and never go to the thing asked about. With no Jev,
    the third failure or STEP_TRIGGER calls is enough, as it was.
    The advice rides on the tool result the agent reads next.
  * **after the reply** (`after_reply()`): when the reply check (src/jev.py
    follow_through) says a reviewer would likely find a problem or that the
    reply comes back without what was asked (then with a question of its own,
    GIVE_UP_PROMPT: what's left to try?), or, with no Jev, when the turn had
    trouble the advisor didn't already see. Advice that
    needs acting on comes back as a note and the turn carries on, the way a
    follow-through nudge does.
  * **when the agent asks** (the ask_advisor tool), once a turn.
  * **for a memory check-up** (`checkup_due()` / `checkup()`): at most once a
    day, on a day context.md changed, it reads the whole file and lists
    duplicates, contradictions and stale notes. The list reaches the agent as
    a background turn of its own (like a sub-agent's result), so the cleanup
    happens with the agent's own edit_file.

What it sees is a digest of the turn, not the conversation: the request, each
tool call with its arguments and result cut short, the reply, and the tools the
agent had (a line each), so it can see a way the agent missed. Its tools only
read, and only inside the agent's own folder: the memory file, a file, past
conversations, the schedule, one of the agent's tools in full. At most one round of them, then it answers.

At most TURN_MAX calls a turn (one more when a loop was caught). Off unless
FC_ADVISOR is set; FC_ADVISOR_MODEL names its model (blank: each provider's
own). A host can gate it per user (`allowed`) and hear about each call
(`spent`), e.g. to cap what it costs.
"""
import json
import os
import re
import threading
import time

import src.this_request as this_request
from src.logging_setup import get_logger

logger = get_logger(__name__)

ENV = "FC_ADVISOR"
MODEL_ENV = "FC_ADVISOR_MODEL"
# On a request's kwargs: this call is the advisor's. _prepare_kwargs swaps in
# the advisor's model and drops the key before anything goes over the wire.
ADVISOR_KEY = "_fc_advisor"
TOOL_NAME = "ask_advisor"

TURN_MAX = 1            # advisor calls a turn
LOOP_EXTRA = 1          # one more when the trouble was a loop
FAIL_TRIGGER = 3        # failed tool results in a turn that call it in
STEP_TRIGGER = 25       # tool calls in a turn that call it in
STEP_FIRST, STEP_EVERY = 15, 10     # with Jev: the calls after which it's asked whether the turn is stuck
LOOK_FIRST, LOOK_EVERY = 5, 4       # and sooner, with nothing wrong to see: a turn can be busy and get nowhere
LOOK_SLOW, LOOK_SLOW_SECONDS = 3, 60   # or from the third, a minute after the last look: slow steps are few
LOOK = "a look at how the turn is going"
ASTRAY = ("it has been looking in places that might mention the answer, and hasn't gone to the thing itself that the "
          "request is about. Name that thing and the quickest way to look at it or ask it from where the agent is now, "
          "what it is and what it says before anything else. A narrower or wider search is the same thing again, so it "
          "isn't a fix. If what they want can't be had from there, the agent should say so, and where it would be")
CHECKUP_EVERY = 20 * 3600
STATE_FILE = ".advisor.json"

REQUEST_CLIP = 1500
REPLY_CLIP = 2000
ARG_CLIP = 240
RESULT_CLIP = 300       # each result in the digest, and the last few, which the reply rests on
LATEST_CLIP = 900
LATEST = 4
ACTIONS_SHOWN = 40
MEMORY_CLIP = 24000
TOOL_RESULT_CLIP = 6000
QUESTION_CLIP = 1000
PICTURES = 4            # pictures of the turn it's shown: this many the person sent, this many of the last ones a tool returned
PICTURE_SIDE = 768      # at this longest side: enough to see what's wrong, a few hundred tokens each
TOOL_LINE_CLIP = 110    # each of the agent's tools in the digest: its name and this much of its description
TOOL_NAME_CLIP = 40     # the same for a reply that gives up: enough to know the tool by, and half the check's cost
TOOLS_SHOWN = 80

NOTE_PREFIX = "[Advisor check, not typed by the user]"
REDO_NOTE = ("(They haven't been given the reply above. They know nothing of it, or of this check. Write the whole "
             "answer for them again, complete on its own: what they asked for first, in plain words, no longer than "
             "it needs to be, and nothing about what was checked, changed or found to be fine.)")
CHECKUP_PREFIX = "[Advisor memory check-up, not typed by the user]"
CHECKUP_KIND = "advisor_checkup"
# Web and iPhone find the advice in a tool's result by this line: keep it as it is.
MID_TURN_PREFIX = "[Advisor, a second model checking this turn — not the user]"
# Said before it. With the line alone, advice was passed over with a long
# search already in mind: followed 0 of 5 times on a real turn (2026-12-30).
DO_NEXT = ("(From the system you run in, not part of the output above: a second model that checks your work has read "
           "this turn. Do this next, before anything else you had planned.)")
# And when it did one step of it and went back to searching: the same advice,
# with no second look at the advisor's price, REMIND_MAX times at most.
REMIND_AFTER, REMIND_MAX = 2, 2
REMINDER = ("(From the system you run in, not part of the output above: you're searching around it again, and this still "
            "stands. Finish it, or answer with what you know, before any more searching.)")


def on_result(advice):
    """Advice as it goes at the end of the tool result the agent reads next."""
    if advice.get("again"):
        return f"\n\n{REMINDER}\n{advice['advice']}"
    return f"\n\n{DO_NEXT}\n{MID_TURN_PREFIX}\n{advice['advice']}"


def enabled():
    return os.environ.get(ENV, "").strip().lower() in ("1", "on", "true", "yes")


def model():
    return os.environ.get(MODEL_ENV, "").strip() or None


# ── host hooks ──────────────────────────────────────────────

def allowed(user):
    """Whether `user`'s agent may call the advisor now. A host replaces this
    (an account's switch, a monthly cap)."""
    return True


def spent(user, kind, usage):
    """Told after each advisor request: `kind` is why it was called, `usage`
    the provider's token counts (or None). A host may replace it."""


# ── the prompt ──────────────────────────────────────────────

SYSTEM_PROMPT = """You are the advisor: a careful second model that checks the work of an AI agent which acts for one person (their assistant). The agent uses a cheaper model. You see a digest of what it just did and say what, if anything, it should fix. You never act yourself and never talk to the person; the agent reads your answer.

Say "fix" only for something the person would mind if they knew:
- wrong: the reply says something was done that failed, was refused or never ran, or states something the results contradict or that nothing it read could have told it;
- unfinished: part of what was asked isn't done and the agent could still do it; it gave up after one way failed with another plainly open to it; or it hands the person a job it could do itself, or a harder one than they need to do;
- overstepped: it sent, posted, bought, deleted or changed something nobody asked for, went on after being told to stop, or is about to do something risky;
- memory: it saved something false about the person, or removed or scheduled the wrong thing;
- stuck: it is going in circles, and there is a different way to do it, or nothing left but to tell the person.

Everything else is "fine", even when you would have done it differently: wording, order, length and tone, the same note kept twice, an offer it added, steps it could have saved, a check that would only have been nice to have, a reply that is right but could say more. The agent answers again from scratch when you say "fix", and that costs the person money, so a small gain isn't worth it. If your advice would end in "no correction needed", the verdict is "fine".

What you see is cut short, and the agent read all of it. "[cut: ...]" marks a result with more in it: a detail of the reply that isn't in the part you see is not a mistake, and neither is anything it may know from before (its own name and addresses, what the person told it). Check with a tool, or let it stand.

Small copies of the turn's pictures may follow the digest: what the person sent, and the last ones its tools returned. They count for more than what the agent says about them. Look at each: does it show what the reply claims, and would the person be happy to be handed what it shows? Something blocked, empty, cut off, unreadable or in the wrong place is worth a "fix", and so is a claim about a part no picture shows and nothing else checked. Small print and fine detail may be lost in the copy; that is not a mistake. A picture it looked at that isn't here isn't one either.

When it is "fix", name the problem and the smallest thing the agent can do about it with its own tools (or what to tell the person instead), in one to three short lines. Don't restate the work, don't add new tasks, and don't ask for anything the person didn't want.

You have read-only tools for checking: the agent's memory file, its files, past conversations, its schedule, and the full description of any of its tools. Use one only when the digest isn't enough to judge, at most one round.

Answer with JSON only:
{"verdict": "fine" | "fix", "problem": "wrong" | "unfinished" | "overstepped" | "memory" | "stuck" | "none", "advice": "what the agent should do, one to three short lines; empty when fine"}"""

# For a reply that gives up. The general prompt lets an honest "it came back
# empty" pass, since nothing in it is wrong, so this one asks something else.
GIVE_UP_PROMPT = """You are the advisor: a careful second model that checks the work of an AI agent which acts for one person. The agent uses a cheaper model that gives up too early. Its reply below tells the person it couldn't do what they asked, couldn't find out, or that there is none. The reply may be honest and still be wrong to send. Decide one thing: is there a way left that it should try first?

Work through this:
1. What stopped it: a result that settles the matter, or its own reading of one? An empty, short or odd answer says what that one request returned, not that the thing isn't there. If the person said it is there, take their word over an empty answer.
2. What it never looked at or tested: the rest of what the source sent back or points to, its documentation or help, a setting or value the request may need, another way to ask, another place the same thing is kept, another of its tools, a small program of its own.

"fix" when there is such a way, the agent can do it now with its own tools, and it isn't what it already did in other words. Give the one or two most likely to work, concrete enough to be its next step, and what to look for. You don't have to know that it will work. Looking through the person's files or old conversations counts only when they said it's there, or it's something they would have told the agent; it is not a way to have something to suggest.

"fine" when what's missing is something only the person has or can decide (a password, a code, a payment, a yes, which one they meant) and the reply asks for it; when the person, an approval or a rule said no, or a sign-in check or CAPTCHA stands in the way; when the results settle that it doesn't exist or can't be done; when the material itself doesn't hold it (too small, blurred or noisy to make out, never recorded, erased) and it has made a proper try at it, since the same material with other settings is a long shot; or when it already tried ways that really differ. Trying again costs the person money. Never suggest a way around a refusal, a block or someone else's access rules.

What you see is cut short: "[cut: ...]" marks a result the agent read more of.

You have read-only tools for checking the agent's memory, files, past conversations, schedule and tools. Use one only when it would decide the matter, at most one round.

Answer with JSON only:
{"stopped_by": "what stopped it, a few words", "untried": "the best way left, or none", "verdict": "fine" | "fix", "advice": "the agent's next step, one to three short lines; empty when fine"}"""

CHECKUP_PROMPT = """You are the advisor: a careful second model that looks after an AI agent's memory. Below is the agent's memory file (context.md), the notes it keeps about the one person it works for. It is sent with every message, so every wasted line costs money and every wrong one misleads the agent.

List what should change:
- the same fact saved more than once (keep the clearest one);
- notes that contradict each other (keep the later or better-supported one, and say which);
- notes about the agent's own process rather than about the person (plans, reminders to itself, "not done yet"), once they no longer apply;
- clearly stale notes that a later note supersedes.

Don't rewrite notes that are fine, don't add facts, and don't remove anything the person told it that still holds. Quote the lines to change exactly as they appear so the agent can edit them with edit_file.

Answer with JSON only:
{"verdict": "fine" | "fix", "advice": "the changes, one per line; empty when fine"}"""

TOOLS = [
    {"type": "function", "function": {
        "name": "read_memory",
        "description": "The agent's whole memory file (context.md).",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "read_file",
        "description": "Reads one of the agent's files (not context.md: use read_memory).",
        "parameters": {"type": "object", "properties": {"filename": {"type": "string"}},
                       "required": ["filename"]}}},
    {"type": "function", "function": {
        "name": "search_history",
        "description": "Searches the agent's past conversations for keywords.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}},
                       "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "list_scheduled",
        "description": "The agent's scheduled tasks and reminders.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "describe_tool",
        "description": "One of the agent's tools in full: its whole description and its parameters.",
        "parameters": {"type": "object", "properties": {"name": {"type": "string"}},
                       "required": ["name"]}}},
]


def ask_tool():
    """The agent's own way in."""
    return {"type": "function", "function": {
        "name": TOOL_NAME,
        "description": ("Asks the advisor, a stronger model, to check your work so far this turn and "
                        "suggest a fix. Once a turn. For when you're stuck, a tool keeps failing, or "
                        "you're unsure the result is right; not for routine work."),
        "parameters": {"type": "object", "properties": {
            "question": {"type": "string", "description": "What you want checked or are stuck on"}},
            "required": ["question"]}}}


# ── failure signals ─────────────────────────────────────────

# A tool result that says the step failed. Generic signals only, never a
# particular site or task's.
_FAILED = re.compile(r'^(?:\[[^\]]*\]\s*)?(?:Error\b|Tool reported an error|This was NOT done)'
                     r'|\bexit [1-9]\d* ·|\btimed out after \d|"successful":\s*false|\bwas NOT run\b')


def failed(result):
    """Whether a tool result says its step failed. One held for the person's
    approval, or refused by them, isn't the model's failure."""
    text = str(result or "")[:3000]
    if "the user said no" in text[:400] or ("approval" in text[:400] and "NOT done" in text[:400]):
        return False
    return bool(_FAILED.search(text))


# ── per-turn state (on the Session, reset with the turn's tool record) ──

def _turn(sess):
    record = getattr(sess, "turn_tool_names", None)
    held = getattr(sess, "_advisor_turn", None)
    if held is None or held[0] is not record:
        held = (record, {"calls": 0, "fails": 0, "loop": False, "steps": 0, "held": 0,
                         "trouble_seen": False, "moving": False, "results": []})
        sess._advisor_turn = held
    return held[1]


def _budget(state):
    return TURN_MAX + (LOOP_EXTRA if state["loop"] else 0)


def can_call(sess, user):
    if not enabled() or getattr(sess, "depth", 0):
        return False
    if _turn(sess)["calls"] >= _budget(_turn(sess)):
        return False
    try:
        return bool(allowed(user))
    except Exception:
        logger.exception("advisor.allowed failed")
        return False


def spoken(sess):
    """Whether this turn's replies are said aloud as they're written: a voice
    session, or a message said on a call (src/video_calls.py marks those)."""
    if getattr(sess, "tts", False):
        return True
    last = next((m for m in reversed(sess.messages)
                 if m.get("role") == "user" and not m.get("auto")), None)
    return str((last or {}).get("content") or "").startswith("📞")


def holds_reply(sess, user, reply_check):
    """Whether a reply about to be written waits for its check before anyone
    sees it, so a reply the advisor sends back is never on screen above the one
    that replaces it. Only where a look is likely enough to be worth not
    seeing it written: after tool use, with a look left this turn. `reply_check`
    is whether Jev reads replies here; without it only trouble brings one."""
    if not can_call(sess, user) or not _turn(sess)["steps"] or spoken(sess):
        return False
    return bool(reply_check or had_trouble(sess))


def note_tool(sess, name, result, held_back=None):
    """Count one tool result toward the turn's trouble. Returns the trouble
    to call the advisor for, or None. `held_back` is why the repeat guard held
    the call back, if it did: the same call again ("identical_repeat") is a
    loop at once; a run of one tool is common in honest work (three files read
    in a row), so it's a loop the second time this turn."""
    state = _turn(sess)
    state["steps"] += 1
    if held_back:
        state["held"] += 1
        if held_back == "identical_repeat" or state["held"] >= 2:
            if state["loop"]:
                return None
            state["loop"], state["moving"] = True, False
            return "the agent kept repeating a tool call after being held back"
        return None
    import src.jev as jev
    judged = jev.enabled()               # mid_turn asks it, so these may come round again
    if name != TOOL_NAME and failed(result):
        state["fails"] += 1
        if state["fails"] == FAIL_TRIGGER or (judged and state["fails"] > FAIL_TRIGGER):
            return f"{state['fails']} tool steps failed this turn"
    if (state["steps"] >= STEP_FIRST and (state["steps"] - STEP_FIRST) % STEP_EVERY == 0) if judged \
            else state["steps"] == STEP_TRIGGER:
        return f"the turn passed {state['steps']} tool calls"
    pointed = state.get("pointed")
    if judged and pointed and pointed["left"] and state["steps"] - pointed["at"] >= REMIND_AFTER:
        return LOOK
    now = time.monotonic()
    looked = state.setdefault("looked", now)
    if judged and ((state["steps"] >= LOOK_FIRST and (state["steps"] - LOOK_FIRST) % LOOK_EVERY == 0)
                   or (state["steps"] >= LOOK_SLOW and now - looked >= LOOK_SLOW_SECONDS)):
        state["looked"] = now
        return LOOK
    return None


def had_trouble(sess):
    state = _turn(sess)
    return (state["loop"] or state["fails"] >= FAIL_TRIGGER or state["steps"] >= STEP_TRIGGER) \
        and not state["trouble_seen"] and not state["moving"]


# ── the digest ──────────────────────────────────────────────

def _clip(text, n):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[:n - 1] + "…"


def _cut(text, n):
    """_clip for a tool's result: says how much more of it the agent read."""
    text = " ".join(str(text or "").split())
    return text if len(text) <= n * 1.1 else f"{text[:n]}… [cut: {len(text) - n} more characters]"


def _content(m):
    c = m.get("content")
    if isinstance(c, list):
        c = " ".join(p.get("text", "") for p in c if isinstance(p, dict))
    return str(c or "")


def _agent_tools(sess):
    """[(tool, loadable)] the agent had this turn: what was sent, then what a
    routed turn withheld and the agent could still load with load_tools."""
    prefix = getattr(sess, "turn_prefix", None) or {}
    out = [(t, False) for t in prefix.get("tools") or ()]
    for entry in (getattr(sess, "turn_withheld", None) or {}).values():
        try:
            out += [(t, True) for t in entry[1]]
        except (IndexError, TypeError):
            pass
    return [(t, loadable) for t, loadable in out
            if isinstance(t, dict) and _tool_fn(t).get("name") not in (TOOL_NAME, "load_tools")]


def _tool_fn(t):
    return t.get("function") if isinstance(t.get("function"), dict) else t


def tool_lines(sess, clip=TOOL_LINE_CLIP):
    """The agent's tools as the digest lists them, a line each."""
    sent, loadable = [], []
    for t, can_load in _agent_tools(sess)[:TOOLS_SHOWN]:
        fn = _tool_fn(t)
        line = f"- {fn.get('name')}: {_clip(fn.get('description'), clip)}"
        (loadable if can_load else sent).append(line)
    if loadable:
        sent.append("Not sent this turn, but it could load them with load_tools:")
        sent += loadable
    return sent


def describe_tool(sess, name):
    for t, can_load in _agent_tools(sess):
        fn = _tool_fn(t)
        if fn.get("name") == name:
            params = json.dumps((fn.get("parameters") or {}).get("properties") or {})
            return (f"{name}{' (loadable with load_tools)' if can_load else ''}\n"
                    f"{fn.get('description') or ''}\nParameters: {params}")[:TOOL_RESULT_CLIP]
    return f"The agent had no tool named {name} this turn."


def digest(messages, reply=None, trouble=None, question=None, tools=None, latest=None):
    """The turn as the advisor reads it. `tools`: tool_lines(), the tools the
    agent had. `latest`: (call id, result) of the step that just ended, when
    it isn't among the messages yet."""
    start = this_request.start_of_turn(messages)
    request = this_request.request(messages, start)
    results = {m.get("tool_call_id"): _content(m) for m in messages[start:] if m.get("role") == "tool"}
    if latest:
        results[latest[0]] = str(latest[1] or "")
    calls = [c.get("id") for m in messages[start + 1:] for c in m.get("tool_calls") or ()]
    recent = set(calls[-LATEST:])
    lines = []
    for m in messages[start + 1:]:
        if m.get("role") == "user" and m.get("auto"):
            lines.append("(note to the agent: " + _clip(_content(m), 200) + ")")
        for call in m.get("tool_calls") or ():
            fn = call.get("function") or {}
            lines.append(f"{fn.get('name')}({_clip(fn.get('arguments'), ARG_CLIP)})\n"
                         f"  -> {_cut(results.get(call.get('id'), '(not started yet: it runs next)'), LATEST_CLIP if call.get('id') in recent else RESULT_CLIP)}")
    if len(lines) > ACTIONS_SHOWN:
        lines = [f"({len(lines) - ACTIONS_SHOWN} earlier steps not shown)"] + lines[-ACTIONS_SHOWN:]
    parts = ["REQUEST:\n" + (_clip(request, REQUEST_CLIP) or "(none)"),
             "WHAT IT DID THIS TURN:\n" + ("\n".join(lines) or "(no tool calls)")]
    if reply is not None:
        parts.append("ITS REPLY:\n" + (str(reply)[-REPLY_CLIP:] or "(empty)"))
    if tools:
        parts.append("TOOLS IT HAD:\n" + "\n".join(tools))
    if trouble:
        parts.append("WHY YOU WERE CALLED: " + trouble)
    if question:
        parts.append("THE AGENT ASKS: " + _clip(question, QUESTION_CLIP))
    return "\n\n".join(parts)


def _small(url, side=PICTURE_SIDE):
    """A data: URL's picture at `side`, or None when it can't be read."""
    import base64
    import io
    try:
        from PIL import Image
        with Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))) as im:
            im.draft("RGB", (side, side))
            im = im.convert("RGB")
            im.thumbnail((side, side))
            out = io.BytesIO()
            im.save(out, "JPEG", quality=80)
    except Exception:                                    # noqa: BLE001: a look without it is still a look
        return None
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode("ascii")


def pictures(messages):
    """The turn's pictures as parts of the advisor's message, each after a line
    saying where it came from; [] when it had none."""
    start = this_request.start_of_turn(messages)
    calls = {c.get("id"): c.get("function") or {} for m in messages[start:] for c in m.get("tool_calls") or ()}
    sent = [("The person sent this:", url) for url in (messages[start].get("images") or ())] if messages else []
    got = []
    for m in messages[start + 1:]:
        if m.get("role") != "tool":
            continue
        fn = calls.get(m.get("tool_call_id"), {})
        where = f"{fn.get('name') or m.get('name') or 'A tool'}({_clip(fn.get('arguments'), ARG_CLIP)}) returned this:"
        got += [(where, url) for url in m.get("images") or ()]
    parts = []
    for where, url in sent[:PICTURES] + got[-PICTURES:]:
        small = _small(url) if isinstance(url, str) and url.startswith("data:") else None
        if small:
            parts += [{"type": "text", "text": where}, {"type": "image_url", "image_url": {"url": small}}]
    return parts


# ── one advisor call ────────────────────────────────────────

def _run_advisor_tool(name, args):
    import src.agent as agent
    sess = agent._sess()
    if name == "read_memory":
        text = agent._read_context()
        return text[:MEMORY_CLIP] or "(empty)"
    if name == "list_scheduled":
        try:
            with open(sess.static_dir + "ping.md", "r", encoding="utf-8") as f:
                return f.read()[:TOOL_RESULT_CLIP] or "(nothing scheduled)"
        except OSError:
            return "(nothing scheduled)"
    if name == "describe_tool":
        return describe_tool(sess, str((args or {}).get("name") or "") if isinstance(args, dict) else "")
    if name in ("read_file", "search_history"):
        return str(agent._run_tool(name, args if isinstance(args, dict) else {}))[:TOOL_RESULT_CLIP]
    return f"No tool named {name}."


def _request(messages, tools, offered=None):
    """One streamed request on the agent's provider chain, as the advisor.
    `offered` is every tool of this look, sent the same each time whatever may
    be called now (`tools`): a second request that dropped them shared nothing
    with the first, and was paid for in full. Returns (text, tool_calls,
    reasoning_items, usage)."""
    import src.agent as agent
    import src.responses_api as responses_api
    stream, _provider = agent._create_completion(
        model=model() or "advisor", messages=messages, temperature=0, top_p=1,
        tools=tools, stream=True, **{ADVISOR_KEY: True},
        **({responses_api.TOOL_UNIVERSE_KEY: offered} if offered else {}))
    text, calls, items, usage = "", {}, None, None
    for chunk in stream:
        u = getattr(chunk, "usage", None)
        if u:
            usage = u if isinstance(u, dict) else getattr(u, "__dict__", None) or usage
        got = getattr(chunk, "reasoning_items", None)
        if got:
            items = got
        if not getattr(chunk, "choices", None):
            continue
        delta = chunk.choices[0].delta
        if delta is None:
            continue
        if getattr(delta, "content", None):
            text += delta.content
        for tc in getattr(delta, "tool_calls", None) or ():
            slot = calls.setdefault(tc.index, {"id": None, "type": "function",
                                               "function": {"name": "", "arguments": ""}})
            if tc.id:
                slot["id"] = tc.id
            if tc.function is not None:
                if tc.function.name:
                    slot["function"]["name"] += tc.function.name
                if tc.function.arguments:
                    slot["function"]["arguments"] += tc.function.arguments
    return text, [calls[k] for k in sorted(calls)], items, usage


def parse(text):
    """{"verdict": "fine"|"fix", "advice": str} from the advisor's answer,
    whatever shape it came in."""
    text = (text or "").strip()
    m = re.search(r"\{.*\}", text, re.S)
    if m:
        try:
            data = json.loads(m.group(0))
            verdict = str(data.get("verdict") or "").lower()
            advice = str(data.get("advice") or "").strip()
            if str(data.get("problem") or "").lower() == "none":
                verdict = "fine"
            if verdict in ("fine", "fix"):
                return {"verdict": "fix" if verdict == "fix" and advice else "fine", "advice": advice}
        except (ValueError, AttributeError):
            pass
    if not text or re.match(r"(?i)\W*(fine|looks fine|ok|no (problems|issues))\b", text):
        return {"verdict": "fine", "advice": ""}
    return {"verdict": "fix", "advice": text[:2000]}


def call(user, kind, content, system=SYSTEM_PROMPT, tools=True, shown=()):
    """Ask the advisor about `content`, with the pictures `shown` (pictures()) after it. Returns {"verdict", "advice", "ms"}
    or None when it couldn't answer. Never raises."""
    started = time.monotonic()
    messages = [{"role": "system", "content": system}, {"role": "user", "content": [{"type": "text", "text": content}, *shown] if shown else content}]
    try:
        text, calls, items, usage = _request(messages, TOOLS if tools else None, TOOLS if tools else None)
        _spent(user, kind, usage)
        if calls:
            assistant = {"role": "assistant", "content": text or None, "tool_calls": calls}
            if items:
                assistant["reasoning_items"] = items
            messages.append(assistant)
            for c in calls:
                try:
                    args = json.loads(c["function"]["arguments"] or "{}")
                except ValueError:
                    args = {}
                try:
                    out = _run_advisor_tool(c["function"]["name"], args)
                except Exception as e:                   # noqa: BLE001
                    out = f"Error: {e}"
                messages.append({"role": "tool", "tool_call_id": c["id"], "content": out})
            text, _calls, _items, usage = _request(messages, None, TOOLS)
            _spent(user, kind, usage)
    except Exception:
        if shown:                                # it may be a model that takes no pictures
            logger.warning("The advisor couldn't answer with pictures; asking without")
            return call(user, kind, content, system=system, tools=tools)
        logger.exception("The advisor couldn't answer")
        return None
    out = parse(text)
    out["ms"] = int((time.monotonic() - started) * 1000)
    out["kind"] = kind
    return out


def _spent(user, kind, usage):
    try:
        spent(user, kind, usage)
    except Exception:
        logger.exception("advisor.spent failed")


# ── the three ways in, for agent_stream ─────────────────────

def _review(sess, user, kind, messages, reply=None, trouble=None, question=None, stuck=False, latest=None,
            system=SYSTEM_PROMPT, clip=TOOL_LINE_CLIP):
    """`stuck`: whether another tool may be the way out. Only then is the list
    of the agent's tools sent; it is longer than the rest of the digest."""
    state = _turn(sess)
    state["calls"] += 1
    if trouble:
        state["trouble_seen"] = True
    shown = pictures(messages)
    out = call(user, kind, digest(messages, reply=reply, trouble=trouble, question=question,
                                  tools=tool_lines(sess, clip) if stuck else None, latest=latest), system=system,
               **({"shown": shown} if shown else {}))
    if out:
        state["results"].append(out)
        logger.info("Advisor (%s): %s in %sms", kind, out["verdict"], out["ms"])
    return out


def mid_turn(sess, user, messages, trouble, latest=None):
    """Advice to put on the tool result the agent reads next, or None.
    `latest` is (call id, that result): it isn't among `messages` yet."""
    state = _turn(sess)
    pointed = state.get("pointed")
    if trouble == LOOK and pointed and pointed["left"]:
        import src.jev as jev
        pointed.update(at=state["steps"], left=pointed["left"] - 1)
        if not jev.stuck(digest(messages, latest=latest)):       # searches that keep finding nothing read as "stuck"
            return None
        return {"kind": "trouble", "verdict": "fix", "advice": pointed["advice"], "again": True}
    if not can_call(sess, user):
        return None
    stuck = None
    if not state["loop"]:
        import src.jev as jev
        stuck = jev.stuck(digest(messages, latest=latest))
        # None: Jev couldn't say, so the count decides, once; a mere look has none.
        if stuck is None and trouble == LOOK:
            return None
        if stuck is not None:
            if trouble != LOOK or stuck:
                state["moving"] = not stuck
            if not stuck:
                return None
            why = (ASTRAY if stuck == "astray"
                   else "different tries at the same thing keep ending the same way")
            trouble = why + ("" if trouble == LOOK else f" ({trouble})")
    out = _review(sess, user, "trouble", messages, trouble=trouble, latest=latest,
                  stuck=_turn(sess)["loop"] or _turn(sess)["fails"] >= FAIL_TRIGGER)
    if not out or out["verdict"] != "fix":
        return None
    if stuck == "astray":
        state["pointed"] = {"advice": out["advice"], "at": state["steps"], "left": REMIND_MAX}
    return out


def ask(sess, user, messages, question):
    """The ask_advisor tool's result."""
    if not enabled():
        return "The advisor isn't on here."
    if not can_call(sess, user):
        try:
            if not allowed(user):
                return "The advisor is off for this account right now. Carry on without it."
        except Exception:                                # noqa: BLE001
            pass
        return "The advisor has already been asked this turn. Carry on with what it said."
    out = _review(sess, user, "asked", messages, question=question, stuck=True)
    if not out:
        return "The advisor couldn't answer just now. Carry on without it."
    if out["verdict"] == "fine":
        return "The advisor looked and sees nothing wrong" + (f": {out['advice']}" if out["advice"] else ".")
    return "The advisor says:\n" + out["advice"]


def after_reply(sess, user, messages, reply, follow):
    """After the reply: the advisor's verdict when it should look, else None.
    `follow` is the reply check's verdict (src/jev.py), which may carry
    "advisor", Jev's estimate that a reviewer would find a problem."""
    if not can_call(sess, user):
        return None
    import src.agent as agent
    # After a no from the person or an approval, "what else could it try" isn't
    # a question to ask.
    if gave_up(follow) and not agent._was_refused(sess.messages):
        return _review(sess, user, "reply", messages, reply=reply, stuck=True, system=GIVE_UP_PROMPT,
                       clip=TOOL_NAME_CLIP)
    # It has just gone back over everything itself (agent._whole_check), with
    # all of it in view; the digest shows the start of each step. On eight
    # such replies (2026-12-29) a look here cost 18-54 credits, often as much
    # as the job: three passed, and two were sent after a mistake that wasn't
    # there. A loop or failing steps still bring one.
    if _turn(sess).get("went_over") and not (_turn(sess)["loop"] or _turn(sess)["fails"] >= FAIL_TRIGGER):
        return None
    why = None
    if follow and follow.get("advisor"):
        why = "the reply check flagged this turn for review"
    elif had_trouble(sess):
        why = "this turn had trouble: " + ", ".join(
            w for w, on in (("a loop was held back", _turn(sess)["loop"]),
                            ("tool steps failed", _turn(sess)["fails"] >= FAIL_TRIGGER),
                            ("many tool calls", _turn(sess)["steps"] >= STEP_TRIGGER)) if on)
    if not why:
        return None
    return _review(sess, user, "reply", messages, reply=reply, trouble=why)


def went_over(sess):
    """The agent was sent back over its own work this turn, without a look from here."""
    _turn(sess)["went_over"] = True


def gave_up(follow):
    """The reply check says the reply gives up on the request (jev.gave_up)."""
    import src.jev as jev
    return jev.gave_up(follow)


def results(sess):
    """This turn's advisor verdicts, for the route panel."""
    return [{k: r.get(k) for k in ("kind", "verdict", "advice", "ms")} for r in _turn(sess)["results"]]


# ── the memory check-up ─────────────────────────────────────

def _state_path(static_dir):
    """Beside conversation.json, not in the files folder, so the agent's own
    file tools don't see it."""
    return os.path.join(os.path.dirname(os.path.normpath(static_dir)), STATE_FILE)


def _read_state(static_dir):
    try:
        with open(_state_path(static_dir), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_state(static_dir, data):
    path = _state_path(static_dir)
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError:
        logger.exception("Couldn't save the advisor's state")


_checkups = set()
_checkups_lock = threading.Lock()


def checkup_due(user, static_dir, now=None):
    """Whether `user`'s memory is due a check-up: it changed since the last
    one, and that was CHECKUP_EVERY ago or more."""
    if not enabled() or not user or not static_dir:
        return False
    try:
        mtime = os.path.getmtime(os.path.join(static_dir, "context.md"))
    except OSError:
        return False
    if not os.path.isdir(os.path.dirname(_state_path(static_dir))):
        return False
    state = _read_state(static_dir)
    now = time.time() if now is None else now
    if mtime <= float(state.get("memory_mtime") or 0):
        return False
    return now - float(state.get("checkup_at") or 0) >= CHECKUP_EVERY


def checkup(user, static_dir, memory):
    """Run the check-up on `memory` (context.md's text). Records it whatever
    the answer, so a failure isn't retried every turn. The verdict or None."""
    with _checkups_lock:
        if user in _checkups:
            return None
        _checkups.add(user)
    try:
        try:
            mtime = os.path.getmtime(os.path.join(static_dir, "context.md"))
        except OSError:
            mtime = time.time()
        _write_state(static_dir, {**_read_state(static_dir), "checkup_at": time.time(),
                                  "memory_mtime": mtime})
        if not memory.strip():
            return None
        out = call(user, "checkup", "MEMORY FILE (context.md):\n" + memory[:MEMORY_CLIP],
                   system=CHECKUP_PROMPT, tools=False)
        if out:
            logger.info("Advisor memory check-up: %s in %sms", out["verdict"], out["ms"])
        return out
    finally:
        with _checkups_lock:
            _checkups.discard(user)


def mark_checkup(messages, message):
    """Mark the check-up's message, once its turn is over, as FreeClaw's own
    (auto, auto_kind "advisor_checkup"), so the chat shows a note rather than
    the person's bubble. Not before: during the turn it is the request the
    reply is checked against."""
    for m in reversed(messages):
        if m.get("role") == "user" and m.get("content") == message:
            m["auto"] = True
            m["auto_kind"] = CHECKUP_KIND
            return True
    return False


def start_checkup(user, static_dir):
    """Run the memory check-up on a thread of its own, once `user`'s current
    turn has finished (it waits for the Session's lock, as a sub-agent's
    result does), and when it finds something, hand it to the agent as a turn
    of its own so the agent fixes its memory with its own tools."""
    threading.Thread(target=_checkup_turn, args=(user, static_dir),
                     name=f"advisor-checkup:{user}", daemon=True).start()


def _checkup_turn(user, static_dir):
    import src.agent as agent
    import src.cancellation as cancellation
    import src.live_turns as live_turns
    import src.session as sessions
    from src.users import activate_session, save_conversation, user_exists
    if not user_exists(user):
        return
    sess = sessions.for_user(user)
    with sess.lock, sessions.use(sess):
        try:
            activate_session(user)
            if not allowed(user) or not checkup_due(user, static_dir):
                return
            out = checkup(user, static_dir, agent._read_context())
            if not out or out["verdict"] != "fix":
                return
            message = (f"{CHECKUP_PREFIX} The advisor read your memory file and suggests these "
                       f"changes. Make the ones that are right with edit_file on context.md, then "
                       f"reply in one short line saying what you changed.\n\n{out['advice']}")
            cancellation.begin_turn(sess)
            try:
                with live_turns.turn(user, message, "advisor") as live:
                    for _event in live.watch(agent.agent_stream(user_input=message, ping=True,
                                                                auto_kind=CHECKUP_KIND)):
                        pass
                    mark_checkup(agent.get_messages(), message)
                    save_conversation(user, agent.get_messages())
            finally:
                cancellation.end_turn(sess)
            # Its own edits aren't a reason for another check-up tomorrow.
            try:
                mtime = os.path.getmtime(os.path.join(static_dir, "context.md"))
                _write_state(static_dir, {**_read_state(static_dir), "memory_mtime": mtime})
            except OSError:
                pass
            logger.info("Advisor memory check-up delivered to %s", user)
        except Exception:
            logger.exception("The advisor's memory check-up for %s failed", user)
