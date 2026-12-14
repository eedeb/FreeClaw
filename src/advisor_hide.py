"""Hide a reply the advisor replaced. (From Talon, FreeClaw's hosted version,
since 2026-12-08: "if the advisor fixes a message, it should hide it ... Jev can
hide it instead to save money".)

When the advisor looks at a reply and says "fix", the agent carries on in the
same turn and writes the answer again. If the reply it fixed was only the agent
asking permission for work the person already asked for ("I couldn't get a
forecast. Want me to check again?"), it just sits above the real answer.

Jev already reads every finished reply (src/jev.py follow_through) with a
couple of yes/no questions. One more goes on that same call, for free:
"is this reply only a request for permission, or a retry announced, that
tells the person nothing they need?" When the advisor's verdict is "fix" AND
Jev is at least HIDE_THRESHOLD sure of that AND the reply is plain text (no
tool calls), the reply is marked hidden: the live page takes it off the
screen when the advisor's note arrives, and a reloaded chat leaves it out.
Neither model is asked anything extra, so it costs nothing; the advisor itself
isn't asked to hide anything.

Hidden only on the page. It stays in the conversation the agent reads (it needs
to know what it said), and the mark lives in the reply's own `follow` record
(an internal key, never sent to a provider).

FC_ADVISOR_HIDE sets the threshold (0.6); 0 or "off" turns it off.
"""
import functools
import os

from src.logging_setup import get_logger

logger = get_logger(__name__)

KEY = "hide"
_raw = (os.environ.get("FC_ADVISOR_HIDE") or "0.6").strip().lower()
THRESHOLD = 0.0 if _raw in ("off", "0", "false", "no") else float(_raw)
QUESTION = {
    "type": "noul",
    "instructions": "Is the REPLY only a question asking permission to do, or an announcement that it will "
                    "retry, work the person already asked for (\"Want me to check again?\", \"Should I try "
                    "another source?\"), with no answer and nothing else the person needs to know, so that "
                    "they lose nothing by never seeing it?",
}

def install(agent, jev, advisor, log=None):
    """Returns what it couldn't find. Idempotent. (The page's part is in
    chat.html: the live reply comes off when the advisor's note says hide, and
    a reloaded chat leaves out a reply marked hidden.)"""
    log = log or logger.info
    if getattr(agent, "_fc_advisor_hide", False):
        return []
    missing = [n for mod, n in ((agent, "agent_stream"), (agent, "_sess"), (jev, "ask"), (jev, "_p"),
                                (advisor, "after_reply")) if mod is None or not hasattr(mod, n)]
    if missing:
        return missing
    if THRESHOLD <= 0:
        return []
    agent._fc_advisor_hide = True

    # Jev's extra question, on the reply check's own call.
    ask = jev.ask

    @functools.wraps(ask)
    def jev_ask(state, questions, *a, **k):
        asking = isinstance(questions, dict) and "status" in questions and "promise" in questions
        if not asking:
            return ask(state, questions, *a, **k)
        try:
            agent._sess().fc_hide_p = None
        except Exception:                                # noqa: BLE001
            pass
        answers = ask(state, {**questions, KEY: QUESTION}, *a, **k)
        if answers:
            try:
                agent._sess().fc_hide_p = jev._p(answers, KEY)
            except Exception:                            # noqa: BLE001
                pass
        return answers
    jev.ask = jev_ask

    # The advisor says "fix" on a reply that only asked permission: hide it.
    after = advisor.after_reply

    @functools.wraps(after)
    def after_reply(sess, user, messages, reply, follow):
        verdict = after(sess, user, messages, reply, follow)
        try:
            p = getattr(sess, "fc_hide_p", None)
            last = messages[-1] if messages else None
            if follow is not None and p is not None:
                follow["hide"] = round(p, 2)             # Jev's score, kept on every checked reply to tune the cutoff
            if (verdict and verdict.get("verdict") == "fix" and follow is not None and p is not None
                    and p >= THRESHOLD and isinstance(last, dict) and last.get("role") == "assistant"
                    and not last.get("tool_calls") and str(last.get("content") or "").strip()):
                follow["hidden"] = True                  # on the reply's own record (final_msg["follow"])
                sess.fc_hide_now = True
                log(f"advisor_hide: a reply the advisor replaced was hidden (Jev {round(p, 2)})")
        except Exception:                                # noqa: BLE001 — the reply just stays
            pass
        sess.fc_hide_p = None
        return verdict
    advisor.after_reply = after_reply

    # The page is told on the advisor's own event.
    stream = agent.agent_stream

    @functools.wraps(stream)
    def agent_stream(*args, **kwargs):
        for event in stream(*args, **kwargs):
            if isinstance(event, dict) and event.get("type") == "advisor" and event.get("resume"):
                try:
                    sess = agent._sess()
                    if getattr(sess, "fc_hide_now", False):
                        sess.fc_hide_now = False
                        event = {**event, "hide": True}
                except Exception:                        # noqa: BLE001
                    pass
            yield event
    agent.agent_stream = agent_stream
    return []
