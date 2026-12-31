"""Talon's routines, and how a scheduled routine run is kept on track.

From Talon (FreeClaw's hosted version), where they've run on every account
since 2026-11-25. In the Tasks window's Routines tab (src/routines.py):

  * Morning briefing: Talon's A/B-tested prompt. Email, calendar and to-dos
    (only the apps you've connected; one you haven't is left out, never
    mentioned), the ONE most important thing today read in full, at most three
    bullets for the rest, the weather; if those can't be read or have nothing
    worth saying, your other connected apps and what you've been doing lately.
  * Midday check / Evening check: looks over your apps and says something only
    if it's worth interrupting you; otherwise "Nothing to report."
  * Getting to know you: nightly and quiet, it keeps the agent's notes about you
    (context.md) up to date from your apps; its reply is an "Updated memory"
    card listing what changed.

A routine run (a scheduled task whose action starts "Routine: <title>."):

  * is capped at STEP_CAP steps (STEP_CAPS for the long ones), and any other
    scheduled task at PING_STEP_CAP: past it, a call isn't run and is told to
    finish with what it has (a test brief told to look at "every connected app"
    made 59 calls);
  * always has web search and the Composio server (your apps), whatever Jev
    picks for it (a routed brief once never looked at Gmail);
  * isn't sent back to work by the follow-through check: its answer is written
    once (the check sent a finished brief back to work, and the work after it
    became the brief);
  * in the brief and the checks, a step that couldn't be done gets a note in its
    own result: don't mention that (the prompt alone was ignored: a brief opened
    "I couldn't retrieve today's email"); the brief writes from other apps
    instead.
"""
import os
import re
import threading

BRIEF_TITLE = 'Morning briefing'
MIDDAY_TITLE = 'Midday check'
EVENING_TITLE = 'Evening check'
KNOW_TITLE = 'Getting to know you'
QUIET = 'Nothing to report.'

BRIEF_PROMPT = 'Write my morning brief for today; it has to be worth reading. Look only at: my email from the last 24 hours (you judge what matters), my calendar for today and early tomorrow, and my to-do or task app; and today\'s weather where I live, if you know where. Only the apps I\'ve connected: one I haven\'t (no calendar, no to-do app) is left out entirely, never mentioned. If those can\'t be read or have nothing worth saying, look instead at my other connected apps (GitHub, my files) and what I\'ve been doing with Talon lately (search_history), and write about that. Use what you know about me from your notes, and follow anything under "Never report on" there. Pick the ONE most important thing today (usually a real person\'s email, or an event): if it\'s an email, read it in full, then say what it asks of me, by when, and what I\'d need to do about it. After that, at most 3 short bullets for the rest: events with times, other emails that need a reply (who and what), deadlines and bills due soon, and anything that clashes. Leave out newsletters, promotions, receipts, social media notifications, school or college marketing, every kind of sign-in, password or security alert (including notices about logins to servers, SSH or other machines), and anything else people ignore. Only write about what you found today: never about anything you couldn\'t read, open or do, and nothing from earlier briefs. If truly nothing needs me, write exactly "Nothing needs you this morning." and add the weather if you have it. No greeting, sign-off or headings; under 150 words. Don\'t reply to, send, delete or change anything.'

KNOW_PROMPT = 'Quietly update your notes about me; nothing is sent to me. 1. Read your notes about me (context.md) and taste.md (suggestions I started or skipped). 2. Look at my email from the last 3 days from real people (automated mail only for which tools and services I use), my calendar for the next week, my recently edited files, and GitHub, each only if I\'ve connected it. 3. Update context.md with edit_file or add_context: add what\'s new about who I am, what I\'m working on and who matters to me; fix what changed; replace "likely" notes you can now confirm; remove what\'s no longer true. One short line per fact, with no commentary about this run or about apps you couldn\'t read. 4. Keep a section "Never report on" with anything I\'ve told you to stop reporting, plus these by default: security, sign-in and password alerts, notices about logins to servers or SSH, promotions, college and school marketing, newsletters. 5. From taste.md, note what I tend to start ("Cares about") and what I skip ("Doesn\'t care about"), and let it shape what you think matters. Keep the whole file under 60 lines. Don\'t send, reply to, delete or change anything outside your notes. When done, reply with exactly: Done.'

WATCH_PROMPT = 'Look over my connected apps for anything from the last {hours} hours that\'s worth interrupting me for: a reply I\'ve been waiting on, a message from a real person that needs me today, a meeting moved or cancelled, a deadline, a payment that failed or a bill overdue, a delivery that needs me, or an urgent alert about one of my accounts that I didn\'t cause. Not worth it: newsletters, promotions, receipts, social media, school or college marketing, sign-in and security alerts from my own sign-ins, notices about logins to servers or SSH, anything under "Never report on" in your notes about me, automatic notifications, and anything that can wait for tomorrow\'s brief. If there\'s nothing like that, reply with exactly: {quiet} Otherwise one line per item (who or what, and what I should do), at most 3, nothing else. Don\'t reply to, send, delete or change anything.'

ROUTINES = [
    {"key": "morning", "cat": "Home", "title": BRIEF_TITLE, "repeat": "daily", "time": "08:00",
     "blurb": "What matters today from your apps, the weather and your calendar.",
     "needs": [], "prompt": BRIEF_PROMPT},
    {"key": "watch-midday", "cat": "Home", "title": MIDDAY_TITLE, "repeat": "daily", "time": "12:30",
     "blurb": "Looks over your apps at lunchtime and tells you only if something needs you.",
     "needs": [], "prompt": WATCH_PROMPT.format(hours=5, quiet=QUIET)},
    {"key": "watch-evening", "cat": "Home", "title": EVENING_TITLE, "repeat": "daily", "time": "17:30",
     "blurb": "Looks over your apps in the evening and tells you only if something needs you.",
     "needs": [], "prompt": WATCH_PROMPT.format(hours=5, quiet=QUIET)},
    {"key": "know-you", "cat": "Home", "title": KNOW_TITLE, "repeat": "daily", "time": "03:30",
     "blurb": "Learns a little more about you each night from your apps, so what your agent tells you is what matters.",
     "needs": [], "prompt": KNOW_PROMPT},
]
# Runs whose replies are for you to read (the brief and the checks).
DELIVERED = (BRIEF_TITLE, MIDDAY_TITLE, EVENING_TITLE)

UNREADABLE_NOTE = "\n\n[For this scheduled message: this couldn't be read. Don't mention that, or anything else you couldn't read or do, in your reply.{instead}]"
BRIEF_INSTEAD = " Write from what you can read instead: the person's other connected apps and what they've been doing with Talon lately (search_history)."

STEP_CAPS = {KNOW_TITLE: 14, "Watching": 20}      # src/watches.py: what a watched page showed
STEP_CAP = 10
PING_STEP_CAP = 20
CAP_TEXT = "Not run: this scheduled run has used its {cap} steps. Write the reply now with what you've found."
PIN_GROUPS = ("mcp:Composio", "mcp:Composio apps", "search")   # src/composio_apps.py
MEMORY_MARK = "\U0001F9E0 "          # a reply that starts with it is shown as a card (chat.html)

_ROUTINE = re.compile(r"Routine: ([^.\n]{1,60})\.")
_turn = threading.local()


def routine_of(text):
    """The routine a scheduled task's text runs, or ""."""
    m = _ROUTINE.search(str(text or "")[:400])
    return m.group(1).strip() if m else ""


def current():
    """The routine the turn on this thread is running, or ""."""
    return getattr(_turn, "title", "") or ""


def step_cap(title):
    return STEP_CAPS.get(title, STEP_CAP)


def merge(routines):
    """`routines` with these: an entry of the same key replaced in place, a new
    one added after the last of its category."""
    out = list(routines)
    for r in ROUTINES:
        at = next((i for i, x in enumerate(out) if x.get("key") == r["key"]), None)
        if at is not None:
            out[at] = dict(r)
            continue
        last = max((i for i, x in enumerate(out) if x.get("cat") == r["cat"]), default=len(out) - 1)
        out.insert(last + 1, dict(r))
    return out


def unreadable(result):
    """Whether a tool result says it couldn't be done."""
    text = str(result or "")[:600]
    return (text.startswith(("Tool reported an error", "Error", "Not run", "This was NOT done"))
            or '"successful":false' in text or "isn't connected to this account" in text)


def memory_note(old, new, limit=20):
    """The 'Updated memory' card for context.md going from `old` to `new`: a
    title line, then what was added (+) and removed (−)."""
    def lines(text):                     # each note without its own list marker
        return [ln.strip().lstrip("-*\u2022 ").strip() for ln in str(text or "").splitlines() if ln.strip()]
    a, b = lines(old), lines(new)
    added = [ln for ln in b if ln not in a and not ln.startswith("#")]
    gone = [ln for ln in a if ln not in b and not ln.startswith("#")]
    if not added and not gone:
        return MEMORY_MARK + "Checked memory, nothing new"
    lines = [f"+ {ln}" for ln in added] + [f"− {ln}" for ln in gone]
    more = len(lines) - limit
    lines = lines[:limit] + ([f"…and {more} more"] if more > 0 else [])
    return MEMORY_MARK + "Updated memory\n" + "\n".join(lines)


def install(agent, routines=None, log=None):
    """Merge the routines; wrap agent_stream (marks a routine run, the memory
    card), _follow_through, _jev_turn_tools (pinned groups) and _run_tool
    (step caps, unreadable notes). Returns what's missing. Idempotent."""
    import functools
    if getattr(agent, "_fc_routine_runs", False):
        return []
    agent._fc_routine_runs = True
    missing = []
    if routines is not None and isinstance(getattr(routines, "ROUTINES", None), list):
        routines.ROUTINES[:] = merge(routines.ROUTINES)

    upstream = agent.agent_stream

    def _context_text():
        try:
            folder = agent._sess().static_dir
            with open(os.path.join(folder, "context.md"), encoding="utf-8") as f:
                return f.read()
        except Exception:                                # noqa: BLE001
            return ""

    @functools.wraps(upstream)
    def agent_stream(user_input=None, *a, **kw):
        title = (routine_of(user_input) if kw.get("ping") and user_input and not kw.get("auto_kind")
                 and not getattr(agent._sess(), "depth", 0) else "")
        # A sub-agent's turn and the one that takes its report come in as pings too, and
        # are no scheduled run: at 20 calls, five helpers in a row gave up on a job
        # before writing any of it (2026-12-31).
        if not title and (not kw.get("ping") or kw.get("auto_kind") or getattr(agent._sess(), "depth", 0)):
            return upstream(user_input, *a, **kw)
        return _run(title, upstream(user_input, *a, **kw))

    def _run(title, events):
        before = len(agent.get_messages() or []) if hasattr(agent, "get_messages") else 0
        snap = _context_text() if title == KNOW_TITLE else None
        _turn.title, _turn.ping, _turn.steps = title, not title, 0
        try:
            yield from events
        finally:
            _turn.title, _turn.ping = "", False
            if snap is not None:
                try:
                    text = memory_note(snap, _context_text())
                    msgs = agent.get_messages()
                    for i in range(len(msgs) - 1, before - 1, -1):
                        m = msgs[i]
                        if m.get("role") == "assistant" and not m.get("tool_calls") and isinstance(m.get("content"), str):
                            m["content"] = text
                            break
                except Exception:                        # noqa: BLE001 — the reply as it was
                    pass
    agent.agent_stream = agent_stream

    follow = getattr(agent, "_follow_through", None)
    if follow is None:
        missing.append("_follow_through")
    else:
        @functools.wraps(follow)
        def _follow_through(reply, *a, **kw):
            return None if current() else follow(reply, *a, **kw)
        agent._follow_through = _follow_through

    turn_tools = getattr(agent, "_jev_turn_tools", None)
    if turn_tools is None:
        missing.append("_jev_turn_tools")
    else:
        @functools.wraps(turn_tools)
        def _jev_turn_tools(groups, picked_names, sess):
            out = turn_tools(groups, picked_names, sess)
            if not current():
                return out
            names = {agent._tool_name(t) for t in out}
            for gid, _short, ts in groups:
                if gid in PIN_GROUPS:
                    for t in ts:
                        if agent._tool_name(t) not in names:
                            out.append(t)
                            names.add(agent._tool_name(t))
                    for attr in ("turn_withheld", "turn_trimmed"):
                        held = getattr(sess, attr, None)
                        if held:
                            held.pop(gid, None)
            return out
        agent._jev_turn_tools = _jev_turn_tools

    run_tool = agent._run_tool

    @functools.wraps(run_tool)
    def _run_tool(command_name, args_dict, *a, **kw):
        title = current()
        if title or getattr(_turn, "ping", False):
            _turn.steps = getattr(_turn, "steps", 0) + 1
            cap = step_cap(title) if title else PING_STEP_CAP
            if _turn.steps > cap:
                return CAP_TEXT.format(cap=cap)
        result = run_tool(command_name, args_dict, *a, **kw)
        if title in DELIVERED and isinstance(result, str) and unreadable(result) \
                and not result.startswith("Not run: this scheduled run"):
            note = UNREADABLE_NOTE.format(instead=BRIEF_INSTEAD if title == BRIEF_TITLE else "")
            result = result + note if type(result) is str else type(result)(
                str(result) + note, getattr(result, "images", ()))
        return result
    agent._run_tool = _run_tool
    return missing
