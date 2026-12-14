"""Thinking hard: reasoning effort that rises on the turns that need it.

The base model thinks at "low" effort (responses_api.REASONING_EFFORT): nearly
all of reasoning's benefit is in the first step up from none, and most turns are
everyday work. A turn moves to HARD_EFFORT, from the step about to be sent, when:

  * Jev, already reading the message to route it, says it wants the strongest
    model: writing, fixing or debugging code, building something with many
    interlocking parts, deep technical design, or redoing what the assistant
    already got wrong (one more question on the routing call it makes anyway,
    ~20 tokens, no extra wait: QUESTION, at or above THRESHOLD);
  * or the turn's steps keep failing: FAIL_ESCALATE failed tool results in one
    turn (an error, a non-zero exit, a timeout, a call held back as a loop).

Scheduled tasks and sub-agents nobody is watching move up only by the failure
rule. A turn goes up at most once and never back down inside it, and the next
message starts at low again: OpenAI caches a conversation per effort as it does
per model, so switching back and forth would throw the cache away; this way a
conversation's first hard step writes its prompt once into the high-effort
cache, and the next message reads the low one back untouched. The effort itself
is said as a configuration_update item (responses_api.EFFORT_KEY), the request's
own effort unchanged, so even that first step keeps the cached prefix.

From Talon (FreeClaw's hosted version), where it has run on every account since
2026-11-15. Only Responses-API providers have an effort to change; for the rest
nothing differs. FC_THINKING=off turns it off.
"""
import functools
import os
import re

from src.logging_setup import get_logger

logger = get_logger(__name__)

HARD_EFFORT = os.environ.get("FC_HARD_EFFORT", "high").strip() or "high"
THRESHOLD = 0.5          # Jev's share for "hard" at or above which a turn thinks hard
FAIL_ESCALATE = 2        # failed tool results in one turn that move it up
QUESTION = {
    "type": "choice",
    "instructions": "Which model should do the CURRENT REQUEST?",
    "criteria": {
        "everyday": "Everyday work: questions, explanations of ideas and concepts (even hard ones), writing and "
                    "editing text, research and browsing, email, calendar, posting, reminders, simple file edits, "
                    "and ordinary multi-step tool use.",
        "hard": "Needs the strongest model: writing, fixing or debugging code (scripts, apps, games, websites), "
                "building something with many interlocking parts, deep technical design or data analysis, or "
                "redoing a task that the assistant already got wrong or failed at in earlier messages.",
    },
}
QUESTION_KEY = "effort"

# A tool result that says the step failed. Generic signals only, never a
# particular site's or task's.
_FAILED = re.compile(r'^(?:\[[^\]]*\]\s*)?(?:Error\b|Tool reported an error|This was NOT done)'
                     r'|\bexit [1-9]\d* ·|\btimed out after \d|"successful":\s*false|\bwas NOT run\.')


def enabled():
    return os.environ.get("FC_THINKING", "on").strip().lower() not in ("0", "off", "false", "no")


def failed(result):
    """Whether a tool result says its step failed. A step held for the
    person's approval isn't a failure of the model's."""
    text = str(result or "")[:3000]
    if "approval" in text[:400] and "NOT done" in text[:400]:
        return False
    return bool(_FAILED.search(text))


def effort_for(sess, call_kwargs):
    """The effort to ask for on this request, or None for the usual one: the
    agent's own steps (they carry tools) on a turn thinking hard. A helper
    request made during one (a title, a summary) stays at the usual effort."""
    if enabled() and getattr(sess, "fc_hard", False) and call_kwargs.get("tools"):
        return HARD_EFFORT
    return None


def go_up(sess, why):
    if getattr(sess, "fc_hard", False):
        return False
    sess.fc_hard = True
    logger.info("Thinking hard: a turn moved to %s effort (%s)", HARD_EFFORT, why)
    return True


def install(agent, jev=None):
    """Wrap agent.agent_stream (marks each turn, counts failed steps) and
    jev.ask (the routing call asks QUESTION too). Idempotent."""
    if getattr(agent, "_fc_thinking", False):
        return
    agent._fc_thinking = True
    stream = agent.agent_stream

    @functools.wraps(stream)
    def agent_stream(*args, **kwargs):
        user_input = kwargs.get("user_input", args[0] if args else None)
        tool_input = kwargs.get("tool_input")
        sess = agent._sess()
        owner = user_input is not None          # a turn's start; its hops recurse inside
        if owner:
            nested = getattr(sess, "depth", 0) > 0
            sess.fc_think = "quiet" if (kwargs.get("ping") or nested) else "chat"
            sess.fc_fails = 0
            sess.fc_hard = False
        elif tool_input is not None and getattr(sess, "fc_think", None) and failed(tool_input):
            sess.fc_fails = getattr(sess, "fc_fails", 0) + 1
            if sess.fc_fails >= FAIL_ESCALATE:
                go_up(sess, "its steps were failing")
        try:
            yield from stream(*args, **kwargs)
        finally:
            if owner:
                sess.fc_think = None
                sess.fc_hard = False
    agent.agent_stream = agent_stream

    if jev is None or not callable(getattr(jev, "ask", None)):
        return
    ask = jev.ask

    @functools.wraps(ask)
    def jev_ask(state, questions, *args, **kwargs):
        sess = agent._sess()
        asking = (enabled() and getattr(sess, "fc_think", None) == "chat" and not getattr(sess, "fc_hard", False)
                  and isinstance(questions, dict) and "tag" in questions and QUESTION_KEY not in questions)
        if asking:
            questions = {**questions, QUESTION_KEY: QUESTION}
        answers = ask(state, questions, *args, **kwargs)
        if asking and isinstance(answers, dict):
            try:
                p = float(((answers.get(QUESTION_KEY) or {}).get("probabilities") or {}).get("hard") or 0)
            except (TypeError, ValueError, AttributeError):
                p = 0.0
            if p >= THRESHOLD:
                go_up(sess, "Jev chose it")
            answers = {k: v for k, v in answers.items() if k != QUESTION_KEY}
        return answers
    jev.ask = jev_ask
