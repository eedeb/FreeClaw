"""OpenAI's web-search citation markers out of the agent's replies (from Talon, 2026-12-11).

After a web search the model sometimes writes its own citation markers into the reply,
private-use characters around words: U+E200 "cite" U+E202 "turn0search1" ... U+E201. They're
meant for a client that turns them into links; ours showed them as boxes and "turn0search1"
(a reply on the owner's alt account ended "cite turn0search1 turn0search2 turn0search3"). The
saved reply is cleaned when the turn ends.
"""
import functools
import re

from src.logging_setup import get_logger

logger = get_logger(__name__)

_MARK = re.compile(r"[ \t]?[^]{0,400}")
_STRAY = re.compile(r"[-]")


def strip(text):
    if not isinstance(text, str) or ("" not in text and "" not in text and "" not in text):
        return text
    return _STRAY.sub("", _MARK.sub("", text))


def install(agent, log=None):
    """Clean each turn's replies when it ends. Idempotent."""
    log = log or logger.info
    if getattr(agent, "_fc_citation_marks", False):
        return []
    upstream = getattr(agent, "agent_stream", None)
    if upstream is None or not hasattr(agent, "get_messages"):
        return ["agent.agent_stream / get_messages"]
    agent._fc_citation_marks = True

    @functools.wraps(upstream)
    def agent_stream(*args, **kwargs):
        try:
            before = len(agent.get_messages() or [])
        except Exception:                                # noqa: BLE001
            before = None
        yield from upstream(*args, **kwargs)
        if before is None:
            return
        try:
            for m in agent.get_messages()[before:]:
                if m.get("role") == "assistant" and isinstance(m.get("content"), str):
                    m["content"] = strip(m["content"])
        except Exception as e:                           # noqa: BLE001 — the reply as it was
            log(f"citation_marks: not cleaned ({type(e).__name__})")
    agent.agent_stream = agent_stream
    return []
