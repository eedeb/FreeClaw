"""One question at a time: a broad request is taken apart before it's answered.

"Find where I'm losing money" is eight questions in one. Asked all at once, the
model thinks of some, checks them unevenly, and answers with whatever turned
up: over four runs on the same records it named a $17,125 unpaid invoice twice.
One of the misses never held the invoices against the bank at all; the other
listed nine with no payment, that one first, and moved on. Asked only "who is
past due?", the same model had it four times out of four (2026-12-31).

So when Jev reads a request as giving an aim and not what to look for (src/jev.py
"broad"), the turn goes in parts, all in the one conversation, so each step
reads the ones before it from the cache:

  1. the agent opens what it was given, and says what is there;
  2. a request of its own, with that in view, writes down the separate
     questions (QUESTIONS_PROMPT), so which ones get asked doesn't hang on what
     the agent happens to think of while it's working one of them out;
  3. each is put to the agent alone, and it accounts for every entry that is
     left over, as an answer or ruled out;
  4. it answers what they asked, from all of it.

The answers in between are kept with the turn's steps, not shown as replies, and
the last look (src/last_look.py) holds the final one against them. Nothing here
knows what kind of records or work it is. Any other message goes as it always
did. FC_ONE_AT_A_TIME=0 turns it off.
"""
import json
import os
import re

import src.advisor as advisor
import src.this_request as this_request
from src.logging_setup import get_logger

logger = get_logger(__name__)

ENV = "FC_ONE_AT_A_TIME"
KIND = "part"                    # auto_kind of the notes, and the event's kind
PREFIX = "[One question at a time, not typed by the user]"
# How sure Jev is that a request is broad. On 69 requests (2026-12-31) the broad
# ones scored 0.96 or more, and all but one of the rest 0.81 or less.
THRESHOLD = 0.9
MOST = 8                        # questions
STEPS = 75                       # requests in a turn, past which it's time to answer
SHORT = 60
ANSWER_CLIP, ANSWERS_TOTAL = 3000, 20000

LOOK_ROUND = (
    "They gave an aim and left open what to look for, so this goes in parts: what there is, then one question at a "
    "time, then your answer. First, only what there is. Open every source they gave you or that could bear on this "
    "(each file, each connected app's messages or entries), far enough to know what it holds: its columns or kinds of "
    "entry with a few real ones, how many, the dates, and any notes or rules in it, read whole. Don't work anything "
    "out yet. Do all of this yourself, with no sub-agents: the parts already divide the work, and a helper would only "
    "go over the same things again. Then reply with a line for each: its name, where it is, what it holds.")

ASK = (
    "Question {n} of {of}: {question}\n\nAnswer just this one, as if it were all they had asked, yourself, with no sub-agents. Go over every entry: "
    "files with a program, and messages and pages in what they returned above, which is still there, so open again only "
    "what came back cut short or was never opened. An entry that is out of line, or left without its match, is either "
    "part of the answer or ruled out by something you can point to: take them one by one. The same thing can be under "
    "another name, on another date, in parts, or together with something else. Then reply with everything you found, "
    "each with its figure and where it's from, and what looked wrong but isn't, and why, a few words each. Entries in "
    "order need no mention. Add anything else you came across that matters to what they asked.")

ANSWER = (
    "{done}Now answer what they asked, from all of it. They have seen none of these answers and don't know about the "
    "questions, so the reply has to stand by itself, and be short enough to read in two minutes: about 500 words, unless "
    "they asked for more. Only what is wrong or needs doing goes in, the most important first. The main ones get their "
    "proof in a sentence. The others get one line for each kind, with every name and amount in it, so none is left out. "
    "Leave out what was ruled out, settled or found to be right, and how you checked. Something two questions both turned "
    "up counts once. Where two answers disagree, check which is right. Keep to any form or limit they asked for."
    "\n\nWhat they asked: {asked}")

QUESTIONS_PROMPT = """An AI agent was given a broad request: an aim, and not what to look for. It has looked at what there is. You write down the separate questions that, answered one by one from what is there, cover the request. The agent then answers each alone, so a question you leave out is one nobody asks.

Find them like this, going through what the agent saw:
1. Each source in turn, and each kind of entry and column in it: what could it show that bears on the aim? One that no question uses yet is a question you may be missing.
2. Each kind of thing that moves through stages, from its start to its end: which stages should it reach, and which source shows that it did? Every stage where one could be stuck, skipped or forgotten is a question.
3. Sources that should agree with each other, or with a rule, a price or a promise written down somewhere: does every entry?
4. The people in it: who is waiting on an answer, who said something that changes what should be done, what goes the other way (they owe, not are owed)?

Each question asks for one thing, and for every case of it. It says which sources to hold against each other. It can be answered from what is there: nothing that needs a source they haven't got. No two ask for the same thing. Join two that go over the same entries for the same reason. Ask only what bears on the aim: a narrow aim may need two questions, a wide one eight, never more. The ones that matter most first.

If there is nothing to go through (no records, no access, or the agent needs something from them first), give none.

Answer with JSON only:
{"questions": [{"ask": "the whole question, naming its sources", "short": "what it is about, two to five words"}, …]}"""


def enabled():
    return os.environ.get(ENV, "1").strip().lower() not in ("0", "off", "false", "no")


def steps_most(sess):
    """The requests this turn may make before it answers with what it has. A
    host with a lower limit of its own on a turn sets this to fit under it."""
    return STEPS


def allowed(sess):
    """Whether this turn may be taken apart. A host says no for a model that sees
    a broad request through whole, and costs too much to go over it ten times."""
    return True


def state(sess):
    """This turn's parts, or None. Tied to the turn's tool record, as the
    advisor's are, so a new turn starts without them."""
    held = getattr(sess, "_one_at_a_time", None)
    return held[1] if held and held[0] is getattr(sess, "turn_tool_names", None) else None


def begin(sess, route):
    """The note that starts a broad request off in parts, or None for any other."""
    broad = getattr(route, "broad", None)
    if (not enabled() or broad is None or broad < THRESHOLD or getattr(sess, "depth", 0) or advisor.spoken(sess)
            or not allowed(sess)):
        return None
    sess._one_at_a_time = (sess.turn_tool_names, {"at": "round", "questions": [], "answers": [],
                                                 "start": len(sess.messages) - 1})
    logger.info("A broad request (%s): one question at a time", broad)
    return f"{PREFIX} {LOOK_ROUND}"


def working(sess):
    """Whether the reply being written is one of the parts, not the answer."""
    s = state(sess)
    return bool(s and s["at"] in ("round", "asking"))


def split(sess):
    """Whether this turn's request was taken apart into questions and answered."""
    s = state(sess)
    return bool(s and s["answers"])


def parse(text):
    """The questions, [] for none, None for an answer that can't be read."""
    m = re.search(r"\{.*\}", str(text or ""), re.S)
    try:
        got = json.loads(m.group(0))["questions"] if m else None
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(got, list):
        return None
    out = []
    for q in got:
        ask = " ".join(str((q.get("ask") if isinstance(q, dict) else q) or "").split())
        short = " ".join(str((q.get("short") if isinstance(q, dict) else "") or "").split())
        if ask:
            out.append({"ask": ask[:900], "short": (short or ask)[:SHORT].rstrip()})
    return out[:MOST]


def questions(sess, messages, reply, start):
    """The separate questions, written with what the agent saw since `start` in view."""
    import src.last_look as last_look
    text = "\n\n".join(p for p in (
        ("EARLIER IN THE CONVERSATION:\n" + last_look.earlier(messages, start)) if start > 1 else "",
        "THEY ASKED:\n" + this_request.request(messages, start),
        "WHAT THE AGENT OPENED, AND WHAT IT SAW:\n" + last_look.steps(messages, start),
        "WHAT IT SAYS IS THERE:\n" + str(reply or "")[:last_look.REPLY_CLIP]) if p)
    return parse(last_look._ask(sess, text, (), True, QUESTIONS_PROMPT))


def _asked(messages):
    """What they asked, and anything they've added since."""
    start = this_request.start_of_turn(messages)
    return " ".join(this_request.request(messages, start).split())[:900] if start else ""


def _finish(s, messages, done):
    s["at"] = "answering"
    left = [q["ask"] for q in s["questions"][len(s["answers"]):]]
    if left:
        done += ("Not looked at: " + " / ".join(left) + "\nDon't start on these; say in the reply, in a line, "
                 "what wasn't checked.\n\n")
    return ANSWER.format(done=done, asked=_asked(messages)), "Putting it together"


def after_reply(sess, messages, reply):
    """What comes after a reply that was one of the parts: {"note", "title",
    "part"}, or None when it is the answer itself. Never raises."""
    s = state(sess)
    if not s or s["at"] not in ("round", "asking"):
        return None
    requests = (getattr(sess, "turn_usage", None) or {}).get("requests", 0)
    if s["at"] == "round":
        part = "What there is to go through"
        try:
            s["questions"] = questions(sess, messages, reply, s["start"]) or []
        except Exception:
            logger.exception("The questions couldn't be had; answering as it is")
            s["questions"] = []
        logger.info("One at a time: %s questions", len(s["questions"]))
        s["at"] = "asking"
    else:
        part = s["questions"][len(s["answers"])]["short"]
        s["answers"].append(str(reply or "").strip())
    n = len(s["answers"])
    # What they said meanwhile comes before the questions that are left.
    added = any(m.get("steered") for m in messages[s.get("seen", len(messages)):])
    s["seen"] = len(messages)
    if n >= len(s["questions"]) or added or requests >= steps_most(sess):
        note, title = _finish(s, messages, "That was the last question. " if n else "")
    else:
        q = s["questions"][n]
        note, title = ASK.format(n=n + 1, of=len(s["questions"]), question=q["ask"]), f"{n + 1} of {len(s['questions'])}: {q['short']}"
    return {"note": f"{PREFIX} {note}", "title": title, "part": part}


def found(sess):
    """What each question turned up, for the last look, or ""."""
    s = state(sess)
    if not s or not s["answers"]:
        return ""
    out, left = [], ANSWERS_TOTAL
    for q, a in zip(s["questions"], s["answers"]):
        a = a[:min(ANSWER_CLIP, max(left, 300))]
        left -= len(a)
        out.append(f"Q: {q['ask']}\nA: {a}")
    return "\n\n".join(out)
