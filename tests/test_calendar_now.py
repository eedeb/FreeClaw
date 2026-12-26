"""What a calendar read says about now, and what an approval shows of a message.

    python tests/test_calendar_now.py
"""
import datetime
import json
import os
import sys
import tempfile
import types

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from src import app_permissions, calendar_now as c, held_actions as h   # noqa: E402

fails, count = [], 0


def check(name, ok, got=""):
    global count
    count += 1
    if not ok:
        fails.append(name)
        print("  FAIL", name, repr(got)[:400])


def ev(title, start, end, **more):
    day = "2027-01-14T"
    return {"calendar_id": "primary", "event": {"id": title, "summary": title, "status": "confirmed",
            "start": {"dateTime": day + start + ":00-05:00"}, "end": {"dateTime": day + end + ":00-05:00"}, **more}}


def answer(*found):
    return json.dumps({"data": {"results": [{"response": {"successful": True, "data": {"events": list(found)}}}]}})


def call(slug="GOOGLECALENDAR_EVENTS_LIST_ALL_CALENDARS", lo="2027-01-14T16:00:00-05:00"):
    return {"tools": [{"tool_slug": slug, "arguments": {"time_min": lo, "time_max": "2027-01-14T21:00:00-05:00"}}]}


def at(hhmm):
    return datetime.datetime.fromisoformat(f"2027-01-14T{hhmm}:00-05:00").astimezone(datetime.timezone.utc)


dentist, showing = ev("Dentist", "17:00", "17:45"), ev("Showing", "18:15", "18:45")
n = c.note(call(), answer(showing, dentist), at("17:40"))
check("in one, then the next", 'Now, 5:40 PM: they\'re in "Dentist". The soonest they can leave or start anything else is 5:45 PM, not now: that\'s 5 minutes away. '
      'Next is "Showing" at 6:15 PM, 30 minutes after that.' in n, n)
n = c.note(call(), answer(dentist, showing), at("16:20"))
check("nothing on", 'nothing on. Next is "Dentist" at 5:00 PM, 40 minutes from now.' in n, n)
n = c.note(call(), answer(dentist, ev("Pick up", "17:45", "18:00"), showing), at("17:40"))
check("one straight after another", "anything else is 6:00 PM" in n and "15 minutes after that" in n, n)
n = c.note(call(), answer(dentist, ev("Call", "17:30", "18:30"), showing), at("17:40"))
check("overlapping ones", "anything else is 6:45 PM" in n and "Next" not in n, n)
n = c.note(call(), answer(showing), at("17:45") + datetime.timedelta(seconds=40))
check("seconds don't cost a minute", "5:45 PM: nothing on" in n and "30 minutes from now" in n, n)
n = c.note(call(), answer(dentist), at("19:00"))
check("all over", n == "", n)
n = c.note(call(lo="2027-01-14T18:00:00-05:00"), answer(showing), at("17:40"))
check("a read that starts later says nothing about now", n == "", n)
n = c.note(call(), answer(dentist, showing), at("17:40") - datetime.timedelta(days=1))
check("tomorrow's isn't now", "Now," not in n, n)
n = c.note(call(), answer(ev("Off", "17:00", "17:45", status="cancelled"), ev("Free", "17:00", "17:45", transparency="transparent"),
           ev("No", "17:00", "17:45", attendees=[{"self": True, "responseStatus": "declined"}])), at("17:40"))
check("cancelled, free and declined don't count", n == "", n)
check("all-day only", c.note(call(), answer({"event": {"summary": "Trip", "start": {"date": "2027-01-14"}, "end": {"date": "2027-01-15"}}}), at("17:40")) == "")
check("making an event isn't a read", c.note(call("GOOGLECALENDAR_CREATE_EVENT"), answer(dentist), at("17:40")) == "")
check("not a calendar", c.note(call("GMAIL_FETCH_EMAILS"), answer(dentist), at("17:40")) == "")
check("not JSON", c.note(call(), "Error: nope", at("17:40")) == "")
utc = json.loads(answer(dentist).replace("T17:00:00-05:00", "T22:00:00Z").replace("T17:45:00-05:00", "T22:45:00+00:00"))
check("other offsets", "anything else is 10:45 PM" in c.note(call(), json.dumps(utc), at("17:40")))


class Text(str):
    def __new__(cls, text, images=()):
        o = super().__new__(cls, text)
        o.images = images
        return o


soon = datetime.datetime.now(datetime.timezone.utc)
on_now = {"event": {"summary": "Standup", "start": {"dateTime": (soon - datetime.timedelta(minutes=5)).isoformat()},
                    "end": {"dateTime": (soon + datetime.timedelta(minutes=30)).isoformat()}}}
now_call = call(lo=(soon - datetime.timedelta(hours=1)).isoformat())
m = types.SimpleNamespace(call_tool=lambda s, t, a: Text(answer(on_now), ("i",)))
c.install(m)
c.install(m)
got = m.call_tool(None, "COMPOSIO_MULTI_EXECUTE_TOOL", now_call)
check("wrapped once, pictures kept", str(got).count("[Now, ") == 1 and got.images == ("i",), got)
check("other tools untouched", str(m.call_tool(None, "other", now_call)) == answer(on_now))

# An approval shows a message whole.
body = "Hi Dana,\n\nTo: be clear, " + "word " * 60 + "\nSubject: to change\n\nBest,\nTalon"
s = app_permissions._summary({"text": body, "subject": "Showing", "to": "dana@x.com"})
check("all the words", "word\nSubject" not in s and s.endswith("\n  Best,\n  Talon") and s.count("word") == 60, s)
check("three fields", [f.split(":")[0] for f in h._fields(s)] == ["to", "subject", "text"], h._fields(s))
s7 = app_permissions._summary({**{k: "x" for k in ("to", "cc", "bcc", "subject", "title", "channel", "email")}, "body": "the words"})
check("the words even after many fields", "body: the words" in s7, s7)
check("other fields still short", app_permissions._summary({"file": "x" * 500}).endswith("…"))
with tempfile.TemporaryDirectory() as d:
    h.add(d, "action", "mail: send email", s)
    h.add(d, "action", "mail: send email", app_permissions._summary({"text": "A new\n\nversion", "subject": "Showing", "to": "dana@x.com"}))
    check("a longer rewrite replaces the first", len(h.items(d)) == 1 and "A new" in h.items(d)[0]["detail"], h.items(d))
    h.add(d, "action", "mail: send email", app_permissions._summary({"text": "Other", "subject": "Other", "to": "sam@x.com"}))
    check("another email is kept", len(h.items(d)) == 2)
check("go ahead hands back every word", "Best,\n  Talon" in h.go_ahead_message([{"title": "mail: send email", "detail": s}]))
check("held: the report has the words", "every word of it" in h.held_text("mail: send email"))
print(f"{count - len(fails)}/{count} checks passed")
sys.exit(1 if fails else 0)
