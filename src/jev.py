"""Turn routing with Jev, TypeSafe's decision model.

Optional. With a key in Settings → Jev (JEV_API_KEY in .env), each message the
user types is read by Jev before the main model sees it, and Jev decides what
that one turn is sent:

  * which tools — each one on its own, built-in and MCP alike, so a turn that
    only needs to read a file gets read_file and not the other eight file
    tools, and a browser turn gets navigate and click but not drag;
  * which MCP servers the request needs, each asked on its own, so one
    message can need several ("check my inbox, put it on a site, and send me
    the link") — see SERVER_THRESHOLD;
  * which earlier messages, picked individually — message 2 and message 4 and
    nothing in between is a valid answer — and for each picked reply, whether
    the tool results behind it come too;
  * which saved memory sections (context.md) are opened in full;
  * how exact the answer has to be, which sets the temperature;
  * a one-word label for the turn, shown in the chat.

None of it is tied to the Classy tag table: the label is only a label, and the
tools, history and temperature are each decided on their own.

Jev doesn't write text. It is handed a "state" and a set of typed questions,
and answers every question in one pass with a probability attached, in a few
hundred milliseconds. The state is counted once and each question adds ~20
tokens, so asking about a hundred tools and messages costs about what asking
about one does.

Without a key, or when Jev is slow or down, nothing here runs and the turn goes
through the local Classy classifier exactly as it always has: `route()` returns
None and agent_stream falls back. Jev can narrow a turn; it can never be the
reason one fails.

Leaning wide is deliberate everywhere below. A message or a tool the turn
didn't need costs a few hundred tokens; one it needed and didn't get costs a
wrong answer. So the thresholds sit well under 0.5, and the main model can
still load a withheld tool group mid-turn (load_tools, in agent.py).
"""
import json
import os
import re
import time

import httpx

import src.mcp_client as mcp_client
import src.this_request as this_request
from src.logging_setup import get_logger

logger = get_logger(__name__)

ENV_KEY = "JEV_API_KEY"
# Overridable for a proxy or a gateway that speaks the same API (OpenRouter's
# is https://openrouter.ai/api/alpha/decisions with an OpenRouter key).
JEV_URL = os.environ.get("JEV_URL", "https://api.typesafe.ai/v1/systemone")
# Pinned, not jev-latest: the thresholds below were set against this version,
# and a moving alias would change what 0.3 means without anyone noticing.
JEV_MODEL = os.environ.get("JEV_MODEL", "jev-1.13.0")
# Routing on 1.14 since 2026-12-02: on the 15 routing evals x3 it sent every
# needed tool 45/45 (1.13: 44/45), with a few more unneeded servers (12 vs 9),
# same speed and price. The follow-through check and the fast loop's steps
# stay on JEV_MODEL until they're measured on it too.
JEV_ROUTE_MODEL = os.environ.get("JEV_ROUTE_MODEL", "jev-1.14.0")

# Jev answers in 150–450ms from a normal connection. Past this the turn stops
# waiting and routes the old way — a slow router is worse than a coarse one.
TIMEOUT_SECONDS = 3.0

# How far back Jev may reach, in messages that carry text (user messages and
# assistant replies; pure tool traffic rides with the reply it led to). Every
# candidate is a line of state and a question or two, so this is most of a
# long conversation's routing cost; picks come overwhelmingly from the recent
# stretch, and anything older is still a search_history away.
MAX_CANDIDATES = 30
# Characters of each earlier message shown to Jev. Enough to tell what it was
# about; the model gets the real thing if it's picked.
STATE_CLIP = 300
# Memory sections offered to Jev, and how much of each it sees.
MAX_SECTIONS = 40
SECTION_PREVIEW = 220
# How much of a tool's description Jev sees.
TOOL_DESC_CLIP = 150
# A server with more tools than this is asked about as a whole, not tool by
# tool: past it the list is a catalogue (Composio's can run to hundreds), and
# a question per entry buys nothing but a longer state.
MAX_TOOLS_PER_SERVER = 30

# Probability at or above which something is included. Low on purpose — see
# the module docstring.
TOOL_THRESHOLD = 0.3
MESSAGE_THRESHOLD = 0.3
RAW_THRESHOLD = 0.5
SECTION_THRESHOLD = 0.3

# Which MCP servers go is asked server by server, each its own yes/no: a
# request is often several jobs ("check my inbox, put it on a site, send me the
# link" is the connected apps, the Developer app and the phone), and a single
# choice between servers had to put its weight on one of them — it sent all of
# a turn's tools for one job and none for the others (20/30 on a set of mixed
# requests, every miss a request that needed two or more; 2026-11-14). Asked
# one at a time, Jev splits them cleanly: 42/45 with every needed server, an
# unneeded one in 9 of 45 (mostly the browser beside the connected apps).
# Higher than TOOL_THRESHOLD: a server is a dozen tools at once, and at 0.3
# "could the browser do it?" is a fair yes for anything with a website behind
# it. A server's tools still each get their own question once it goes.
SERVER_THRESHOLD = 0.4

# The one-word label shown on the reply. Nothing else reads it.
TAG_CRITERIA = {
    "Followup": "Reacting to or continuing the previous reply or task: corrections, "
                "'yes', 'next', 'the second one', 'I logged in', 'keep going'.",
    "Code": "Writing, reading, or debugging code, queries, or scripts.",
    "Reason": "Explaining how or why something works, maths, logic, or comparing ideas.",
    "Compose": "Writing or brainstorming text: messages, posts, poems, lists, plans, ideas.",
    "Imagine": "Making a picture or other image.",
    "Websearch": "Needs current facts from the web: prices, news, hours, reviews, availability.",
    "Files": "The user's files, notes, documents, reminders, or schedule.",
    "Memory": "Telling the assistant something to remember, or asking what it remembers about them.",
    "System": "Operating the computer or an app: installs, shell commands, devices, sending messages.",
    "Control": "Steering the conversation: stop, drop that, switch topic, start over.",
    "Smalltalk": "Greetings, chit-chat, or talk about the assistant itself; no task.",
}

# How exact the answer has to be, and the temperature each means.
STYLE_CRITERIA = {
    "exact": "Facts, numbers, code, commands, instructions, steps, schedules, or a "
             "recommendation between options — one right answer.",
    "balanced": "Everyday help and conversation: summaries, explanations, advice.",
    "creative": "Stories, poems, jokes, names, brainstorming, banter — variety is wanted.",
}
# Whether the request is taken apart before it's answered (src/one_at_a_time.py).
BROAD_KEY = "broad"
BROAD = {
    "type": "noul",
    "instructions": "Is the CURRENT REQUEST to go through something (records, messages, orders, accounts, a document, a "
                    "piece of work) for what is wrong, lost, missed, owed to them, wasted, risky or worth improving, "
                    "where such a thing could come about in several different ways, each found by a check of its own? "
                    "No when it asks for one plain fact or list, a reason, or something made, fixed, sent or done."}
STYLE_TEMPERATURE = {"exact": 0.2, "balanced": 0.5, "creative": 1.0}


def api_key():
    """The configured key, or "". Read fresh from .env each time (as providers
    are) so saving one in Settings takes effect on the next message; falls back
    to the process environment for installs that set it there."""
    try:
        env = mcp_client.read_env_values(mcp_client.ENV_PATH)
    except Exception:
        env = {}
    return (env.get(ENV_KEY) or os.environ.get(ENV_KEY) or "").strip()


def enabled():
    return bool(api_key())


def ask(state, questions, key=None, timeout=TIMEOUT_SECONDS, model=None):
    """Send one state and its questions. Returns the `answers` dict, or None on
    any failure (logged, never raised)."""
    key = key or api_key()
    if not key:
        return None
    try:
        r = httpx.post(JEV_URL, timeout=timeout,
                       headers={"Authorization": f"Bearer {key}"},
                       json={"model": model or JEV_MODEL, "state": state, "questions": questions})
        if r.status_code != 200:
            logger.warning("Jev returned %s: %s", r.status_code, r.text[:300])
            return None
        return r.json().get("answers") or None
    except Exception as e:
        logger.warning("Jev unavailable (%s); routing falls back to the classifier", e)
        return None


def check_key(key):
    """(ok, message) for Settings: one tiny call with the key being saved."""
    try:
        r = httpx.post(JEV_URL, timeout=10, headers={"Authorization": f"Bearer {key}"},
                       json={"model": JEV_MODEL, "state": "Hello there!",
                             "questions": {"greeting": {"type": "noul",
                                                        "instructions": "Is this a greeting?"}}})
    except Exception as e:
        return False, f"Couldn't reach Jev: {e}"
    if r.status_code in (401, 403):
        return False, "Jev rejected that key."
    if r.status_code != 200:
        return False, f"Jev returned {r.status_code}: {r.text[:200]}"
    return True, "Key works."


# ── what the router is shown ─────────────────────────────────

def one_line(text, limit):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def candidates(messages, end):
    """The earlier messages Jev may pick from: (index, role, text, tools_used)
    for every user message and every assistant reply with text before `end`,
    newest MAX_CANDIDATES of them, oldest first. `tools_used` lists the tools
    called between the user message and the reply — what "raw" would bring."""
    out = []
    tools_used = []
    for i in range(1, end):
        m = messages[i]
        role = m.get("role")
        if role == "user" and m.get("auto"):
            continue  # a follow-through nudge, not something the user said
        if role == "user" and isinstance(m.get("content"), str):
            tools_used = []
            out.append((i, "user", this_request.words(m["content"]), ()))
        elif role == "assistant":
            for call in m.get("tool_calls") or ():
                name = ((call or {}).get("function") or {}).get("name")
                if name:
                    tools_used.append(name)
            if isinstance(m.get("content"), str) and m["content"].strip():
                out.append((i, "assistant", m["content"], tuple(tools_used)))
                tools_used = []
    return out[-MAX_CANDIDATES:]


def _qid(text):
    """Question ids must be plain identifiers; tool and server names may not be."""
    return re.sub(r"[^A-Za-z0-9_]", "_", text)[:60]


def _units(tools):
    """What Jev is asked about for tools: one unit per tool, except that a
    server with more than MAX_TOOLS_PER_SERVER is one unit for all of them.
    [(qid, label for the state, [tool names])], in the order given."""
    per_group = {}
    for name, group, _desc in tools:
        per_group.setdefault(group, []).append(name)
    units, seen = [], set()
    for name, group, desc in tools:
        if len(per_group[group]) > MAX_TOOLS_PER_SERVER:
            if group not in seen:
                seen.add(group)
                units.append(("g_" + _qid(group), f"{group} (all {len(per_group[group])} tools)",
                              per_group[group]))
        else:
            units.append(("t_" + _qid(name), f"{name}: {one_line(desc, TOOL_DESC_CLIP)}", [name]))
    return units


def _state(user_input, cands, units, sections, servers=()):
    parts = []
    if servers:
        parts.append("MCP SERVERS:")
        parts += [f"[{_qid(gid)}] {about}" for gid, about in servers]
        parts.append("")
    if sections:
        parts.append("SAVED MEMORY SECTIONS:")
        parts += [f"[s{n}] {name}: {one_line(body, SECTION_PREVIEW)}"
                  for n, (name, body) in enumerate(sections)]
        parts.append("")
    parts.append("TOOLS:")
    parts += [f"[{qid}] {label}" for qid, label, _names in units]
    parts.append("")
    if cands:
        parts.append("EARLIER MESSAGES, oldest first:")
        for i, role, text, used in cands:
            line = f"[m{i}] {role}: {one_line(text, STATE_CLIP)}"
            if used:
                line += f"  (used tools: {', '.join(dict.fromkeys(used))})"
            parts.append(line)
        parts.append("")
    parts.append("CURRENT REQUEST:")
    parts.append(this_request.words(user_input))
    return "\n".join(parts)


def _server_qid(gid):
    return "srv_" + _qid(gid)


def _questions(cands, units, sections, servers=()):
    qs = {
        "tag": {"type": "choice",
                "instructions": "What kind of request is the CURRENT REQUEST?",
                "criteria": dict(TAG_CRITERIA)},
        "style": {"type": "choice",
                  "instructions": "How exact does the answer to the CURRENT REQUEST have to be?",
                  "criteria": dict(STYLE_CRITERIA)},
        BROAD_KEY: BROAD,
    }
    for gid, _about in servers:
        qs[_server_qid(gid)] = {
            "type": "noul",
            "instructions": f"Does any part of the CURRENT REQUEST need the [{_qid(gid)}] MCP "
                            f"server? A request can need several servers, or none."}
    for qid, _label, _names in units:
        qs[qid] = {"type": "noul",
                   "instructions": f"Could fully handling the CURRENT REQUEST need tool [{qid}]?"}
    for i, role, _text, used in cands:
        qs[f"msg_{i}"] = {
            "type": "noul",
            "instructions": f"Is earlier message [m{i}] needed to understand or answer "
                            f"the CURRENT REQUEST?"}
        if role == "assistant" and used:
            qs[f"raw_{i}"] = {
                "type": "noul",
                "instructions": f"Does the CURRENT REQUEST need the raw tool results behind "
                                f"[m{i}] (page contents, file text, data), not just what [m{i}] said?"}
    for n, (name, _body) in enumerate(sections):
        qs[f"sec_{n}"] = {
            "type": "noul",
            "instructions": f"Does the CURRENT REQUEST need the saved memory section [s{n}] ({name})?"}
    return qs


def _p(answers, qid):
    a = answers.get(qid) or {}
    try:
        return float(a.get("noul"))
    except (TypeError, ValueError):
        return None


# Messages routed without asking Jev: greetings, thanks, a laugh. They can't
# need a tool and only lean on the last exchange, so the ~4k-token routing call
# would buy nothing. Deliberately not "ok", "yes", "sure", "do it": those are
# usually a go-ahead for something just offered, and need what it needs.
_TINY = re.compile(
    r"^\s*(hi+|hey+|hello+|yo|hiya|howdy|good (morning|afternoon|evening|night)|"
    r"thanks?( you| so much| a lot)?|thank you( so much)?|thx|ty|cheers|"
    r"cool|nice|great|awesome|perfect|lol+|lmao|haha+|ha|wow|"
    r"[\U0001F300-\U0001FAFF\u2600-\u27BF\u2764\uFE0F]+)"
    r"[\s!.,~]*(\w+)?[\s!.,~\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]*$", re.I)


def is_tiny(text):
    """True for a greeting, a thanks or a laugh — at most one extra word, so
    "thanks elliot" counts and "thanks, now book it" doesn't."""
    return bool(text) and len(text) <= 40 and bool(_TINY.match(text))


def _local_route(messages, end):
    """The route for a tiny message, without a Jev call: the last exchange,
    no tools (load_tools still offers them all), no memory sections.

    Its replies go "raw", with the tool calls and results behind them. As
    text alone, a "Thx" after "Rickrolled, the video is queued on the TV" put
    a claim in front of the model with nothing to back it: it spent seven
    steps (~6 credits) searching its history for the tool's result, then took
    the claim back (2026-11-26)."""
    cands = candidates(messages, end)
    last_user = max((i for i, role, _t, _u in cands if role == "user"), default=None)
    picked = [(i, "raw" if role == "assistant" else "text") for i, role, _t, _u in cands
              if last_user is not None and i >= last_user]
    return Route("Smalltalk", "balanced", set(), picked, [], 0, {}, {}, local=True)


class Route:
    """What one turn is sent. `tools` is the picked tool names; `messages` is
    [(index, "text"|"raw")] oldest first; `sections` memory section names."""

    def __init__(self, tag, style, tools, messages, sections, ms, questions, servers=None,
                 local=False, broad=None):
        self.tag, self.style = tag, style
        # How sure Jev is that the request gives an aim and not what to look for.
        self.broad = broad
        # Routed without a Jev call (_local_route).
        self.local = local
        # {server group: Jev's probability it's needed} for the servers that went.
        self.servers = servers or {}
        self.tools, self.messages, self.sections = tools, messages, sections
        self.ms, self.questions = ms, questions

    @property
    def temperature(self):
        return STYLE_TEMPERATURE.get(self.style, 0.4)

    def summary(self):
        picked = [str(i) + ("+raw" if k == "raw" else "") for i, k in self.messages]
        return (f"tag={self.tag} style={self.style} servers={self.servers} tools={sorted(self.tools)} "
                f"messages={picked} sections={self.sections} "
                f"({len(self.questions)} questions, {self.ms}ms)")


def route(user_input, messages, end, tools, sections, servers=()):
    """Ask Jev what this turn needs.

    `messages[:end]` is the conversation before the current request, system
    message first. `tools` is [(name, group, description)] for every tool Jev
    may choose; `sections` is [(name, body)] of the memory sections that
    aren't always sent; `servers` is [(group, what it's for)] of the MCP
    servers, whose tools are only sent if Jev says the request needs that server.
    Returns a Route, or None when there's no key or Jev didn't answer in time
    — the caller's cue to route the old way."""
    key = api_key()
    if not key:
        return None
    if is_tiny(user_input):
        return _local_route(messages, end)
    cands = candidates(messages, end)
    sections = sections[:MAX_SECTIONS]
    units = _units(tools)
    servers = list(servers)
    questions = _questions(cands, units, sections, servers)
    started = time.monotonic()
    answers = ask(_state(user_input, cands, units, sections, servers), questions, key=key,
                  model=JEV_ROUTE_MODEL)
    ms = int((time.monotonic() - started) * 1000)
    if not answers:
        return None
    tag = (answers.get("tag") or {}).get("choice")
    style = (answers.get("style") or {}).get("choice")
    if tag not in TAG_CRITERIA:
        return None
    if style not in STYLE_CRITERIA:
        style = "balanced"

    # The servers that go, each on its own answer. Unanswered, it goes:
    # leaning wide.
    chosen = {}
    for gid, _about in servers:
        p = _p(answers, _server_qid(gid))
        if p is None or p >= SERVER_THRESHOLD:
            chosen[gid] = None if p is None else round(p, 2)
    server_groups = {gid for gid, _about in servers}

    picked_tools = set()
    for qid, _label, names in units:
        group = next((g for n, g, _d in tools if n == names[0]), None)
        if group in server_groups and group not in chosen:
            continue
        p = _p(answers, qid)
        # An unanswered question counts as "yes": leaning wide.
        if p is None or p >= TOOL_THRESHOLD:
            picked_tools.update(names)

    picked = []
    for i, role, _text, used in cands:
        p = _p(answers, f"msg_{i}")
        raw = role == "assistant" and used and (_p(answers, f"raw_{i}") or 0) >= RAW_THRESHOLD
        if raw or (p is not None and p >= MESSAGE_THRESHOLD):
            picked.append((i, "raw" if raw else "text"))

    chosen_sections = [name for n, (name, _b) in enumerate(sections)
                       if (_p(answers, f"sec_{n}") or 0) >= SECTION_THRESHOLD]
    return Route(tag, style, picked_tools, picked, chosen_sections, ms, questions, chosen,
                 broad=_p(answers, BROAD_KEY))


# ── follow-through: did the reply actually finish the job? ───

# How sure Jev must be that a reply stopped with work it could still do before
# the agent is nudged to carry on. High on purpose: this is a nudge toward
# being proactive, never a push into something the agent can't do — any
# real chance that it's waiting on the user or has hit a wall, and nothing
# happens.
# Measured on 438 checked replies (28 nudges, 2026-11-25): finished answers
# that mention something they couldn't check scored 0.70-0.82 "partway" and
# were nudged to say it again; the nudges that found real work left undone
# scored 0.94-1.0. And "I'll check it every day at 7" (scheduled, or saved to
# memory) scored 0.9+ as a promise while also scoring "done".
PARTWAY_THRESHOLD = 0.85
PROMISE_THRESHOLD = 0.85
# A promise only counts when the reply doesn't also read as done.
PROMISE_DONE_CEILING = 0.5
BLOCKED_CEILING = 0.2
# How sure Jev must be that a reply gives up ("cant") for it to be asked, once,
# whether there's a way it hasn't tried (the same bar as the advisor's).
GAVE_UP_THRESHOLD = 0.7
EMPTY_THRESHOLD, ASKING_MAX = 0.7, 0.3      # gave_up: sure it came back without it, and isn't asking them
OWN_THRESHOLD = 0.3      # ... or asks for what it could get itself; the advisor decides, so a low bar
# Both ends of a long reply. With its last 1,500 characters alone, an answer
# that opened with the three things asked for was "partway" (0.92, 2026-12-30):
# Jev never saw them, and the agent was sent back to finish what was finished.
REPLY_HEAD, REPLY_TAIL = 3500, 2500
ACTIONS_SHOWN = 25

FOLLOW_CRITERIA = {
    "done": "The reply finishes what was asked: it answers, or reports the work as done.",
    "partway": "Work the assistant could still do itself is left undone: steps or items "
               "skipped, only part of the questions answered, or a next step announced "
               "and not taken.",
    "needs_user": "It is waiting on the user: a question, a choice, a sign-in, an approval, "
                  "or information only they have.",
    "cant": "It can't be done with the tools it has, or it hit a wall (blocked site, error, "
            "missing access) and said so.",
}


# Jev's estimate, asked only when the advisor (src/advisor.py) could be called,
# that a careful reviewer would find a real problem with the turn, at or above
# which the advisor is called in.
REVIEW_THRESHOLD = 0.7


# How sure Jev must be that a turn is stuck before the advisor (src/advisor.py)
# is called in, and how much of the turn it reads, the newest end of it.
STUCK_THRESHOLD = 0.7
STUCK_CLIP, STUCK_HEAD = 9000, 1600


# How sure Jev must be that a turn is astray: going the long way round, and not
# yet at the thing asked about. Measured 2026-12-29 on made-up turns (12 to
# choose the words, 12 kept back, all right) and 65 points in runs that ended
# well (none flagged).
LONG_WAY_THRESHOLD, THERE_MAX = 0.8, 0.4
# "There" is easily said of a turn that reached the right computer and then
# searched its folders for word of the thing plugged into it. So also: it has
# been hunting for mentions, and no step has touched the very thing, with less
# asked of the long way. Measured 2026-12-30 on made-up turns (20 to choose the
# words and bars, 22 kept back, all right) and 81 points in saved chats (1
# flagged, by the first rule too).
NEAR_LONG_WAY, DIRECT_MAX, HUNTING_MIN = 0.5, 0.4, 0.7


def stuck(turn):
    """Does a turn under way need a second look? `turn` is advisor.digest's
    account of it. "stuck" (its tries keep failing the same way), "astray"
    (nothing fails, but it searches around the thing asked about instead of
    going to it), "" for neither, or None when Jev isn't available."""
    if not enabled():
        return None
    if len(turn) > STUCK_CLIP:               # the request is at the top, the newest steps at the end
        turn = turn[:STUCK_HEAD] + "\n…\n" + turn[-(STUCK_CLIP - STUCK_HEAD):]
    under_way = "An assistant is partway through a job; its steps and their results are listed in order. "
    answers = ask(turn, {
        "stuck": {
            "type": "noul",
            "instructions": under_way +
                            "Is it stuck right now: its latest tries at one and the same thing, though done in "
                            "different ways, keep ending in the same failure or the same empty result? Not stuck "
                            "if each failure was a new problem met after getting past the one before, or if its "
                            "latest steps worked."},
        "long_way": {
            "type": "noul",
            "instructions": under_way +
                            "Is it going about it the long way round: step after step looking in places that only "
                            "might mention the answer, when it could go straight to the thing the REQUEST is about "
                            "and hasn't tried that?"},
        "there": {
            "type": "noul",
            "instructions": under_way +
                            "Has it yet gone to the thing the REQUEST is about itself (opened it, run it, asked "
                            "it), or is it well on its way there?"},
        "direct": {
            "type": "noul",
            "instructions": under_way +
                            "The REQUEST names a particular thing (a device, a page, a program, a database, a file, "
                            "an account). Has any step yet talked to, opened, listed or run that very thing? Being "
                            "on the computer it's attached to, or reading files and pages about it, doesn't count."},
        "hunting": {
            "type": "noul",
            "instructions": under_way +
                            "Have its latest steps been hunting through files, folders, pages or old messages for "
                            "something that mentions the thing the REQUEST is about, instead of using that thing "
                            "directly?"}})
    p, long_way, there, direct, hunting = (_p(answers or {}, k) for k in ("stuck", "long_way", "there", "direct", "hunting"))
    if p is None:
        return None
    logger.info("Stuck check: %.2f, long way %s, there %s, direct %s, hunting %s", p, long_way, there, direct, hunting)
    if p >= STUCK_THRESHOLD:
        return "stuck"
    if long_way is not None and there is not None and long_way >= LONG_WAY_THRESHOLD and there <= THERE_MAX:
        return "astray"
    if None not in (long_way, direct, hunting) and (
            long_way >= NEAR_LONG_WAY and direct <= DIRECT_MAX and hunting >= HUNTING_MIN):
        return "astray"
    return ""


def gave_up(follow):
    """Whether a reply check says the reply comes back without what was asked
    for. The status alone misses most of them: "the list came back empty, so I
    can't say" is honest, and reads as done, partway or can't by turns. So Jev
    is asked outright ("empty"). Ending on a question to the person is right
    when only they can answer it, and a give-up like any other when it asks
    them for what the agent could find or do itself ("own"). Whether anything
    is left to try is the advisor's to say."""
    follow = follow or {}
    shares = follow.get("shares") or {}
    try:
        cant, asking = float(shares.get("cant") or 0), float(shares.get("needs_user") or 0)
        empty, own = float(follow.get("empty") or 0), float(follow.get("own") or 0)
    except (TypeError, ValueError):
        return False
    return (follow.get("status") == "cant" and cant >= GAVE_UP_THRESHOLD) or (
        empty >= EMPTY_THRESHOLD and (asking <= ASKING_MAX or own >= OWN_THRESHOLD))


def both_ends(reply):
    """A reply as it's judged: whole, or its start and its end."""
    text = str(reply or "")
    left = len(text) - REPLY_HEAD - REPLY_TAIL
    if left <= 0:
        return text
    return f"{text[:REPLY_HEAD]}\n[{left} more characters of the reply, not shown here]\n{text[-REPLY_TAIL:]}"


def follow_through(request, actions, reply, review=False):
    """Did `reply` finish `request`? Returns {"status", "shares", "promise",
    "nudge", "ms"} — `nudge` True only when Jev is confident the reply
    stopped partway on work the agent can do, and sees no sign it is waiting
    on the user or blocked — or None when Jev isn't available. With `review`,
    also "review" (Jev's estimate) and "advisor" (True at REVIEW_THRESHOLD)."""
    if not enabled():
        return None
    state = ("REQUEST:\n" + one_line(request, 1200)
             + "\n\nACTIONS TAKEN THIS TURN:\n" + ("\n".join(actions[-ACTIONS_SHOWN:]) or "(none)")
             + "\n\nREPLY:\n" + both_ends(reply))
    questions = {
        "status": {"type": "choice",
                   "instructions": "Where does the REPLY leave the REQUEST?",
                   "criteria": dict(FOLLOW_CRITERIA)},
        "promise": {"type": "noul",
                    "instructions": "Does the REPLY say it will do something next (\"I'll check…\", "
                                    "\"Next, I'll…\", \"Let me…\") that it has not done? Not work it has "
                                    "scheduled for later, handed to a sub-agent, or started (a call placed)."},
    }
    questions["empty"] = {
        "type": "noul",
        # On 23 replies (2026-12-31): 0.99 for every one that came back without
        # it; 0.24 at most for finished answers that also named a limit, bar one
        # at 0.72. The plainer question before it gave those as much as 0.97.
        "instructions": "Does the REPLY come back without the main thing the REQUEST asked for: it says, in any "
                        "words, that it doesn't know, couldn't tell, couldn't find or didn't manage it, or that "
                        "there is none when the REQUEST says there is? No when it gives what was asked and only "
                        "mentions something further it couldn't check, or a limit of it."}
    questions["own"] = {
        "type": "noul",
        "instructions": "The REPLY asks the person for something. Is it something the assistant could find out "
                        "or do itself, with a computer, its files, the web and the tools in the ACTIONS, rather "
                        "than something only the person has or may decide (a password, a code, permission, a "
                        "choice, a fact about themselves, switching something on)?"}
    questions["whole"] = {
        "type": "noul",
        "instructions": "To be right, does the answer to the REQUEST have to take in every one of a set of things "
                        "that has to be gone through (each order, message, file, listing, entry), rather than "
                        "find one thing, read one page, or make or do something?"}
    questions["hands_over"] = {
        "type": "noul",
        "instructions": "Does the REPLY hand over something made, done or worked out for the REQUEST (an answer from "
                        "what was looked up or read, a figure, a piece of writing, a message, a plan, a file, code, a "
                        "page, a picture, a change, something set up), rather than small talk, thanks, a question "
                        "back, or a quick fact anyone knows?"}
    if review:
        questions["review"] = {
            "type": "noul",
            "instructions": "Would a careful reviewer find a real problem here: the REPLY claims something "
                            "the ACTIONS show failed, was refused or never ran; an action failed and the REPLY "
                            "doesn't say so; the same action or note was repeated; or something was sent, "
                            "saved or scheduled that the REQUEST didn't ask for?"}
    started = time.monotonic()
    answers = ask(state, questions)
    ms = int((time.monotonic() - started) * 1000)
    if not answers:
        return None
    status = (answers.get("status") or {}).get("choice")
    shares = {k: float(v) for k, v in
              ((answers.get("status") or {}).get("probabilities") or {}).items()}
    promise = _p(answers, "promise") or 0.0
    blocked = shares.get("needs_user", 0.0) + shares.get("cant", 0.0)
    nudge = ((status == "partway" and shares.get("partway", 0.0) >= PARTWAY_THRESHOLD)
             or (promise >= PROMISE_THRESHOLD and shares.get("done", 0.0) < PROMISE_DONE_CEILING)) \
        and blocked < BLOCKED_CEILING
    out = {"status": status, "shares": {k: round(v, 2) for k, v in shares.items()},
           "promise": round(promise, 2), "nudge": bool(nudge), "ms": ms}
    out["empty"] = round(_p(answers, "empty") or 0.0, 2)
    out["own"] = round(_p(answers, "own") or 0.0, 2)
    out["whole"] = round(_p(answers, "whole") or 0.0, 2)
    hands_over = _p(answers, "hands_over")
    if hands_over is not None:
        out["hands_over"] = round(hands_over, 2)
    if gave_up(out):
        out["gave_up"] = True
    if review:
        p = _p(answers, "review") or 0.0
        out["review"] = round(p, 2)
        out["advisor"] = p >= REVIEW_THRESHOLD
    return out


# ── browser steps: the fast loop's next move (src/fast_browser.py) ──

# Controls the fast loop never touches, whatever Jev picks: money, messages,
# deletion. A goal that needs one hands the page back to the main model, which
# answers to the user and the approval rules.
RISKY_CONTROL = re.compile(
    r"\b(place (your )?order|buy now|pay( now)?|checkout|check ?out|purchase|"
    r"complete (your )?(order|purchase)|submit (order|payment)|confirm (order|purchase|payment)|"
    r"delete|remove account|close account|send|unsubscribe|subscribe|transfer|donate|"
    r"book now|reserve now|sign out|log ?out)\b", re.I)

# Pages where who or what may get in is set (access rules, keys, members,
# security settings): an address that is somebody's settings or admin side,
# and what's set there. Both, so a shop's security cameras aren't one. Then
# the controls that put a change there into effect.
SETTINGS_PLACE = re.compile(r"\b(admin|console|settings?|dashboard|accounts?|manage|management|preferences|config)\b", re.I)
ACCESS_PAGE = re.compile(
    r"\b(acls?|access|iam|firewall|polic(y|ies)|security|permissions?|keys?|tokens?|credentials|members?|"
    r"collaborators|sharing|2fa|mfa|two[-_ ]factor|passwords?|roles?|oauth|webhooks?)\b", re.I)
ACCESS_CONTROL = re.compile(
    r"\b(save|apply|confirm|update|submit|allow|grant|approve|authorize|add|create|generate|invite|share|enable|"
    r"disable|turn (on|off)|activate|remove|revoke|delete|reset|done|yes)\b", re.I)


def changes_access(text, url="", title=""):
    """Whether pressing `text` on this page could change who or what gets in.
    By its words only: a caller that can ask does."""
    # The address without its query: a search for "security" isn't a security page.
    where = re.sub(r"[/_.:]+", " ", re.split(r"[?#]", str(url or ""), maxsplit=1)[0])
    return bool(SETTINGS_PLACE.search(where) and ACCESS_PAGE.search(where + " " + str(title or ""))
                and ACCESS_CONTROL.search(str(text or "")))


def _off_limits(e, page):
    """A control the fast loop never presses on this page."""
    text = e.get("text") or ""
    return bool(RISKY_CONTROL.search(text)
                or (e.get("kind") not in ("text field", "searchbox", "textbox")
                    and changes_access(text, page.get("url"), page.get("title"))))


STEP_DONE_THRESHOLD = 0.7
STEP_MIN_CONFIDENCE = 0.35
STEP_DONE_PICK = 0.6
STEP_NOT_DONE = 0.3      # a "done" pick with the goal-met answer under this isn't believed


# Where on a 1280x800 page a control is, in words. A shop's "Price" facet in
# the left column and its "Sort by" at the top right read alike as labels;
# the position is what tells a filter list from the sort control.
def _position(e):
    x, y = e.get("x") or 0, e.get("y") or 0
    col = "left" if x < 320 else "right" if x > 960 else "middle"
    row = "top" if y < 200 else "bottom" if y > 600 else "middle"
    if e.get("above"):
        return "above the screen"
    return "below the screen" if e.get("below") else f"{row} {col}"


def _control_line(n, e):
    line = f'[e{n}] {e.get("kind")} "{e.get("text") or ""}" [{_position(e)}]'
    if e.get("area"):
        line += f' (in: {e["area"]})'
    if e.get("value"):
        line += f' (now: "{e["value"]}")'
    if e.get("checked"):
        line += " (checked)"
    if e.get("disabled"):
        line += " (disabled)"
    return line


def control_key(e):
    """What makes two controls the same choice (see browser_step)."""
    return (e.get("kind"), (e.get("text") or "").lower(), e.get("area"))


def browser_step(goal, page, done_so_far, can_go_back=True, avoid=()):
    """The fast loop's next move on `page` (fast_step's JSON) toward `goal`.
    `can_go_back` is False on the page the loop started from: going back
    there leaves the place the agent chose to start. `avoid` holds the
    control_keys of controls on this page that led somewhere the loop went
    back from: not offered again.

    Returns {"move": "click"|"type"|"scroll"|"back"|"done"|"stop"|"unsure",
    "element": the control for click/type, "p": Jev's share for the pick,
    "done": P(goal already met), "ms"} — or None when Jev didn't answer.
    Only on-screen, enabled, non-risky controls are offered; "unsure" is a
    pick Jev itself gave less than STEP_MIN_CONFIDENCE."""
    elements = page.get("elements") or []
    options = {}
    seen = set()
    for n, e in enumerate(elements, 1):
        # One option per distinct control: a results page repeats "Rated 4.6
        # out of 5 stars" and "Add to cart" by the dozen, and a copy adds
        # tokens without adding a choice. The first (on screen, or nearest
        # below it) is the one kept.
        key = control_key(e)
        if (key in seen or key in avoid) and not e.get("options"):
            continue
        seen.add(key)
        # Below-the-screen controls are offered too — the browser scrolls to
        # the one picked. Offering only what's on screen made a "4 stars &
        # up" filter further down the column invisible, and Jev settled for
        # "sort by reviews", the nearest thing it could see.
        if e.get("disabled") or _off_limits(e, page):
            continue
        if e.get("options"):
            # A dropdown is a choice of its options, each its own move.
            for k, opt in enumerate(e["options"]):
                if opt != e.get("value"):
                    options[f"e{n}o{k}"] = (f'choose "{opt}" in dropdown "{e.get("text") or ""}"'
                                            + (f' (in: {e["area"]})' if e.get("area") else ""))
            continue
        options[f"e{n}"] = _control_line(n, e)[len(f"[e{n}] "):]
    options["scroll"] = "What the GOAL needs isn't among any of these controls: scroll down."
    if can_go_back:
        options["back"] = "This page is a wrong turn for the GOAL: go back."
    options["done"] = "The GOAL is already achieved on this page."
    options["stop"] = ("Can't go on without the user (sign-in, CAPTCHA, payment, a choice only "
                       "they can make), the next step is a purchase, message or deletion, or the "
                       "page is blocked or broken.")
    # The controls Jev may pick are in the options, and only there: listing
    # them in the state as well sent every label twice. What the state still
    # names is what can't be picked, so Jev knows it exists and can stop.
    off_limits = [one_line(e.get("text"), 40) for e in elements
                  if _off_limits(e, page)][:12]
    settings = [f'{one_line(e.get("text"), 30)} = "{one_line(e["value"], 40)}"'
                for e in elements if e.get("value")][:8]
    settings += [f'{one_line(e.get("text"), 40)} (checked)' for e in elements if e.get("checked")][:8]
    state = "\n".join([
        "GOAL: " + one_line(goal, 400),
        f"PAGE: {one_line(page.get('title'), 120)} | {one_line(page.get('url'), 160)}",
        "HEADINGS: " + "; ".join(page.get("headings") or []),
        "VISIBLE TEXT: " + one_line(page.get("text"), 700),
        "DONE SO FAR: " + ("; ".join(done_so_far[-8:]) or "nothing yet"),
        # What's set right now — which sort, what's in the search box. With
        # the controls listed only as options this was the missing piece for
        # "is the GOAL met?": "Sort by: Featured" means not yet.
        "CURRENT SETTINGS: " + ("; ".join(settings) or "none"),
        "NOT ALLOWED HERE (purchases, messages, deletion, changing who has access): " + ("; ".join(off_limits) or "none"),
    ])
    questions = {
        "next": {"type": "choice",
                 "instructions": "Which ONE move gets closest to the GOAL from this page? Match "
                                 "what the GOAL asks to do — search, sort, filter, open, go to a "
                                 "page — to a control that does that, not just one that shares a "
                                 "word with it: sorting is the sort control, a filter only narrows "
                                 "the results. A text field or search box means typing into it.",
                 "criteria": options},
        "done": {"type": "noul",
                 "instructions": "Is the GOAL already achieved on this page?"},
    }
    started = time.monotonic()
    answers = ask(state, questions)
    ms = int((time.monotonic() - started) * 1000)
    if not answers:
        return None
    nxt = answers.get("next") or {}
    pick = nxt.get("choice")
    p = float((nxt.get("probabilities") or {}).get(pick) or 0)
    done = _p(answers, "done") or 0.0
    out = {"p": round(p, 2), "done": round(done, 2), "ms": ms}
    # "Done" has to be meant: a hesitant one (Walmart, a price *filter*
    # clicked for "sort by price", called done at 0.46) hands back instead.
    # A picked "done" needs the separate "is the GOAL met?" answer to agree
    # at least half way: Walmart, a price filter clicked, was "done" at 0.72
    # with that answer at 0.42.
    if done >= STEP_DONE_THRESHOLD or (pick == "done" and p >= STEP_DONE_PICK and done >= 0.5):
        return {**out, "move": "done"}
    if pick == "done":
        # Picked "done" while the separate answer says plainly it isn't: the
        # last step only looked like the end (an answer typed, not yet
        # submitted: "done" 0.58, met 0.13, the DIVE button 0.26). The best
        # of the other moves, by its share of what's left, if that's clear.
        shares = nxt.get("probabilities") or {}
        rest = {k: float(v or 0) for k, v in shares.items() if k != "done" and k in options}
        if done > STEP_NOT_DONE or not rest or p >= 1:
            return {**out, "move": "unsure"}
        pick = max(rest, key=rest.get)
        p = rest[pick] / (1 - p)
        out["p"] = round(p, 2)
        if p < STEP_MIN_CONFIDENCE:
            return {**out, "move": "unsure"}
    if pick in ("stop", "scroll", "back"):
        return {**out, "move": pick}
    if not pick or p < STEP_MIN_CONFIDENCE or pick not in options:
        return {**out, "move": "unsure"}
    if "o" in pick[1:]:
        n, k = pick[1:].split("o")
        element = elements[int(n) - 1]
        return {**out, "move": "select", "element": element, "option": element["options"][int(k)]}
    element = elements[int(pick[1:]) - 1]
    typing = any(k in (element.get("kind") or "") for k in ("field", "box", "combobox", "textbox"))
    return {**out, "move": "type" if typing else "click", "element": element}


# ── where on the screen: the fast loop's eyes (src/fast_browser.py) ──
# browser_step picks from the page's controls as text. A canvas game, a map,
# a picture that is a button or a widget in a frame has none to pick, and
# there the loop looks at a screenshot instead: a Box question finds the
# thing to press, and the browser clicks the middle of it. Images and Box are
# "Dreamer-ready" on Jev's side (docs.typesafe.ai/primitives/box): the header
# below turns them on, and their answers are checked before anything is
# clicked (BOX_MIN_CONFIDENCE, BOX_RISKY_MAX, and fast_browser's own check of
# what is under the point).
# Images need a newer Jev than routing pins (1.13.0 answers "Invalid request").
JEV_IMAGE_MODEL = os.environ.get("JEV_IMAGE_MODEL", "jev-1.14.0")
IMAGES_HEADER = {"TypeSafe-Danger-Zone-Images": "true"}
BOX_TIMEOUT_SECONDS = 8.0
BOX_MIN_CONFIDENCE = 0.5
BOX_THERE_MIN = 0.5
BOX_RISKY_MAX = 0.3


def ask_with_image(state, image, questions, key=None, timeout=BOX_TIMEOUT_SECONDS):
    """ask(), with one JPEG (`image`, bytes) the state refers to as
    "screen". Returns the `answers` dict, or None on any failure."""
    key = key or api_key()
    if not key or not image:
        return None
    body = {"model": JEV_IMAGE_MODEL, "state": {**state, "screen": "screen-1"},
            "assets": {"screen-1": {"type": "image", "part": "screen"}},
            "questions": questions}
    try:
        r = httpx.post(JEV_URL, timeout=timeout,
                       headers={"Authorization": f"Bearer {key}", **IMAGES_HEADER},
                       files={"request": (None, json.dumps(body), "application/json"),
                              "screen": ("screen.jpg", image, "image/jpeg")})
        if r.status_code != 200:
            logger.warning("Jev (image) returned %s: %s", r.status_code, r.text[:300])
            return None
        return r.json().get("answers") or None
    except Exception as e:
        logger.warning("Jev (image) unavailable (%s)", e)
        return None


def browser_box(goal, image, done_so_far=()):
    """Where on the screenshot `image` (JPEG bytes) to click next toward
    `goal`. Returns {"box": {top, bottom, left, right} as fractions,
    "confidence", "there": P(it's on screen), "risky": P(clicking it spends,
    sends or deletes), "ms"} — "box" None when it isn't worth clicking — or
    None when Jev didn't answer."""
    state = {"goal": one_line(goal, 400),
             "done_so_far": "; ".join(list(done_so_far)[-8:]) or "nothing yet"}
    questions = {
        "target": {"type": "box",
                   "instructions": "The one thing on `screen` to click next to get closer to "
                                   "`goal`, given `done_so_far`: a button, link, tile, icon, "
                                   "square or spot on the page."},
        "there": {"type": "noul",
                  "instructions": "Is something that moves `goal` forward visible on `screen` "
                                  "right now, to click?"},
        "risky": {"type": "noul",
                  "instructions": "Would the thing to click next on `screen` buy or pay for "
                                  "something, send a message, or delete something?"},
    }
    started = time.monotonic()
    answers = ask_with_image(state, image, questions)
    ms = int((time.monotonic() - started) * 1000)
    if not answers:
        return None
    target = answers.get("target") or {}
    box = target.get("box") or None
    confidence = float(target.get("confidence") or 0)
    there, risky = _p(answers, "there") or 0.0, _p(answers, "risky") or 0.0
    out = {"confidence": round(confidence, 2), "there": round(there, 2),
           "risky": round(risky, 2), "ms": ms, "box": None}
    try:
        edges = {k: float(box[k]) for k in ("top", "bottom", "left", "right")}
    except (TypeError, KeyError, ValueError):
        return out
    if not (0 <= edges["left"] < edges["right"] <= 1 and 0 <= edges["top"] < edges["bottom"] <= 1):
        return out
    if confidence >= BOX_MIN_CONFIDENCE and there >= BOX_THERE_MIN and risky <= BOX_RISKY_MAX:
        out["box"] = edges
    return out
