"""Side questions (/btw): a quick answer that doesn't touch the conversation.

"What was that address again?" while the agent is halfway through a long job
used to wait for the job (or stop it). /btw asks it on the side: one request,
no tools, with the conversation so far and the agent's memory as context. The
answer is shown beside the chat and never saved into it, so the running turn,
its pinned prefix and the provider's cache of the conversation are untouched,
and the next message starts from exactly where it would have.

It runs on its own Session, so nothing it does is counted against or mixed
into the turn in flight: not its usage, its tool run, its approvals.
"""

import logging
import os

import src.this_request as this_request
import src.session as sessions

logger = logging.getLogger(__name__)

PREFIX = "/btw"
# What the side request sees: the latest part of the conversation, each
# message cut down, and as much memory as the main prompt would inline.
RECENT_MESSAGES = 40
MESSAGE_CLIP = 1200
RESULT_CLIP = 400
MEMORY_CLIP = 6000
QUESTION_CLIP = 2000

SYSTEM_PROMPT = """You are {agent}, an AI assistant, answering a quick side question from the person you work for. It's separate from whatever you're doing in the conversation, which may still be in progress: you can't use tools or take actions here, and nothing you say here goes into that conversation.

Answer briefly and directly from the conversation below and your memory of them. If the answer isn't there, say so in one line and suggest they ask it as a normal message, where you can look it up. Don't start, promise or plan work here."""


def is_side_question(text):
    t = str(text or "").lstrip()
    return t[:len(PREFIX)].lower() == PREFIX and (len(t) == len(PREFIX) or t[len(PREFIX)].isspace())


def question_of(text):
    return str(text or "").lstrip()[len(PREFIX):].strip()


def _clip(text, n):
    text = str(text or "").strip()
    return text if len(text) <= n else text[:n - 1] + "…"


def _text(m):
    c = m.get("content")
    if isinstance(c, list):
        c = " ".join(p.get("text", "") for p in c if isinstance(p, dict))
    return this_request.words(str(c or ""))


def transcript(messages):
    """The conversation as the side request reads it: who said what, and
    what each tool returned, newest last."""
    results = {m.get("tool_call_id"): _text(m) for m in messages if m.get("role") == "tool"}
    lines = []
    for m in messages[1:] if messages and messages[0].get("role") == "system" else messages:
        role = m.get("role")
        if role == "user":
            lines.append(("Note to you: " if m.get("auto") else "Them: ") + _clip(_text(m), MESSAGE_CLIP))
        elif role == "assistant":
            if _text(m).strip():
                lines.append("You: " + _clip(_text(m), MESSAGE_CLIP))
            for call in m.get("tool_calls") or ():
                fn = call.get("function") or {}
                lines.append(f"(you ran {fn.get('name')}: "
                             f"{_clip(results.get(call.get('id'), 'still running'), RESULT_CLIP)})")
    return "\n".join(lines[-RECENT_MESSAGES:])


def build_messages(question, messages, memory, agent_name="the assistant"):
    context = "THE CONVERSATION SO FAR:\n" + (transcript(messages) or "(nothing yet)")
    if memory.strip():
        context = "YOUR MEMORY OF THEM:\n" + _clip(memory, MEMORY_CLIP) + "\n\n" + context
    return [
        {"role": "system", "content": SYSTEM_PROMPT.format(agent=agent_name or "the assistant")},
        {"role": "user", "content": context + "\n\nTHEIR SIDE QUESTION:\n" + _clip(question, QUESTION_CLIP)},
    ]


def _collect(stream):
    text = ""
    for chunk in stream:
        if not getattr(chunk, "choices", None):
            continue
        delta = chunk.choices[0].delta
        if delta is not None and getattr(delta, "content", None):
            text += delta.content
    return text.strip()


def answer(name, question, messages, static_dir, agent_name=None):
    """{"answer": text} or {"error": text}. Never raises."""
    import src.agent as agent
    question = str(question or "").strip()
    if not question:
        return {"error": "Ask something after /btw."}
    try:
        with open(os.path.join(static_dir, "context.md"), "r", encoding="utf-8") as f:
            memory = f.read()
    except OSError:
        memory = ""
    side = sessions.Session(name=name, static_dir=static_dir)
    side.approval_user = name
    side.approval_interactive = False
    try:
        with sessions.use(side):
            stream, _provider = agent._create_completion(
                model=agent.DEFAULT_MODEL, messages=build_messages(question, messages, memory, agent_name),
                temperature=0.3, top_p=1, tools=None, stream=True)
            text = _collect(stream)
    except Exception as e:                                   # noqa: BLE001
        logger.exception("Side question failed for user=%s", name)
        return {"error": f"Couldn't answer that on the side: {e}"}
    return {"answer": text or "(no answer)"}
