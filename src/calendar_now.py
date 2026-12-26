"""What a calendar read says about right now, worked out rather than left to the model.

A read of the person's calendar comes back as events with start and end times. Asked when
to leave for the next one, the agent did the sums itself: with a dentist appointment until
5:45 and a showing at 6:15 it said "leave now" at 5:40, or that 24 minutes of driving left
ten to spare (2 of 7 test weeks, 2026-12-25). So the answer carries the sums: what they're
in, when they're out of it, and how long there is until what comes next.

It says nothing of who may hear what's on it. A line about that here kept a dentist
appointment out of an email to a landlord, and out of what the person was told as well
(43 of 52 replies named it, then none of 46), so that belongs with the email instead.

Only reads through Composio (Google Calendar, Outlook), only events with times, and
anything unexpected leaves the answer as it came.
"""
import datetime
import functools
import json

RUN = "COMPOSIO_MULTI_EXECUTE_TOOL"
SOON = 12 * 3600                      # how far off "next" is still about now
SHOWN = 80                            # characters of an event's title
_WINDOWS = (("time_min", "time_max"), ("timeMin", "timeMax"), ("start_datetime", "end_datetime"),
            ("start_date_time", "end_date_time"))


def _when(value):
    """An aware datetime, or None: one without an offset can't be compared with now."""
    try:
        t = datetime.datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else None


def _reads(args):
    """The arguments of a call's calendar reads, or None when it does anything else."""
    found = []
    for t in (args.get("tools") if isinstance(args, dict) else None) or ():
        slug = str(t.get("tool_slug") or "").upper() if isinstance(t, dict) else ""
        words = slug.split("_")
        if "CALENDAR" in slug and "EVENT" in slug and {"LIST", "FIND", "GET", "SEARCH", "VIEW"} & set(words) \
                and not {"CREATE", "UPDATE", "PATCH", "DELETE", "ADD", "MOVE", "QUICK"} & set(words):
            found.append(t.get("arguments") if isinstance(t.get("arguments"), dict) else {})
    return found


def events(data):
    """[(start, end, title, where)] of every timed event in an answer, in order, once each."""
    out, seen = [], set()

    def walk(x):
        if isinstance(x, list):
            for y in x:
                walk(y)
        elif isinstance(x, dict):
            a, b = x.get("start"), x.get("end")
            if isinstance(a, dict) and isinstance(b, dict):
                start, end = _when(a.get("dateTime")), _when(b.get("dateTime"))
                title = " ".join(str(x.get("summary") or x.get("subject") or "").split())
                declined = any(isinstance(g, dict) and g.get("self") and g.get("responseStatus") == "declined"
                               for g in x.get("attendees") or ())
                if start and end and end > start and title and not declined \
                        and x.get("status") != "cancelled" and x.get("transparency") != "transparent":
                    key = (start, end, title)
                    if key not in seen:
                        seen.add(key)
                        out.append(key)
                return
            for y in x.values():
                walk(y)
    walk(data)
    return sorted(out)


def _clock(t):
    return t.strftime("%I:%M %p").lstrip("0")


def _long(seconds):
    m = int(seconds // 60)
    h, m = divmod(m, 60)
    parts = ([f"{h} hour{'s' if h != 1 else ''}"] if h else []) + ([f"{m} minute{'s' if m != 1 else ''}"] if m or not h else [])
    return " ".join(parts)


def _name(title):
    return '"' + (title if len(title) <= SHOWN else title[:SHOWN - 1] + "…") + '"'


def about_now(found, now):
    """The line about now, or "" when nothing is on or coming up. `now` is aware."""
    ahead = [e for e in found if e[1] > now]
    if not ahead:
        return ""
    local = now.astimezone(ahead[0][0].tzinfo)
    on = [e for e in ahead if e[0] <= now]
    out = now
    # Out of it when nothing overlaps or follows on at once.
    for start, end, _title in ahead:
        if start <= out:
            out = max(out, end)
    nxt = next((e for e in ahead if e[0] > now and e[0] >= out), None)
    if nxt and (nxt[0] - now).total_seconds() > SOON:
        nxt = None
    if not on and not nxt:
        return ""
    if on:
        text = (f"Now, {_clock(local)}: they're in {' and '.join(_name(e[2]) for e in on)}. The soonest they can "
                f"leave or start anything else is {_clock(out.astimezone(local.tzinfo))}, not now: that's "
                f"{_long((out - now).total_seconds())} away.")
    else:
        text = f"Now, {_clock(local)}: nothing on."
    if nxt:
        gap = (nxt[0] - (out if on else now)).total_seconds()
        text += (f" Next is {_name(nxt[2])} at {_clock(nxt[0].astimezone(local.tzinfo))}, "
                 f"{'at once' if gap < 60 else _long(gap) + (' after that' if on else ' from now')}.")
    return "[" + text + "]"


def note(args, result, now=None):
    """What to add to the answer of a call, or ""."""
    reads = _reads(args)
    if not reads:
        return ""
    try:
        found = events(json.loads(str(result)))
    except ValueError:
        return ""
    if not found:
        return ""
    # To the minute, like the times: 5:45 and some seconds to 6:15 is 30 minutes.
    now = (now or datetime.datetime.now(datetime.timezone.utc)).replace(second=0, microsecond=0)
    # A read that starts later than now can't say what they're in.
    covers = False
    for a in reads:
        low = next((a[lo] for lo, _hi in _WINDOWS if a.get(lo)), None)
        low = _when(low) if low else None
        covers = covers or (low is not None and low <= now)
    line = about_now(found, now) if covers else ""
    return "\n\n" + line if line else ""


def install(mcp_client, log=None):
    """Wrap mcp_client.call_tool. Idempotent."""
    if getattr(mcp_client, "_fc_calendar_now", False):
        return
    mcp_client._fc_calendar_now = True
    log = log or (lambda m: None)
    upstream = mcp_client.call_tool

    @functools.wraps(upstream)
    def call_tool(server, tool_name, arguments, *a, **kw):
        result = upstream(server, tool_name, arguments, *a, **kw)
        if not str(tool_name).endswith(RUN) or not isinstance(result, str):
            return result
        try:
            more = note(arguments, result)
        except Exception as e:                           # noqa: BLE001 — the calendar as it came
            log(f"left a calendar read as it was ({type(e).__name__})")
            return result
        if not more:
            return result
        return (result + more if type(result) is str
                else type(result)(str(result) + more, getattr(result, "images", ())))
    mcp_client.call_tool = call_tool
