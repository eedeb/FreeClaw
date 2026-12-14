"""Claude (Anthropic's Messages API), translated to and from chat completions.

FreeClaw speaks OpenAI chat completions internally (see src/responses_api.py
for why, and for the other translation). A provider with `api: "anthropic"`
gets its request translated on the way out and its stream translated back on
the way in, through the official `anthropic` SDK, so nothing upstream of
_create_completion learns the difference: same kwargs in, same chunk shapes
out, same exceptions on failure, so the fallback chain, the cooldowns and the
token accounting all keep working.

What's specific to Claude:

  * Thinking. Current Claude models always think (adaptive thinking). The
    summary streams to the UI's reasoning block; the blocks themselves (with
    their signatures) are parked on the assistant message as `reasoning_items`
    and replayed, unchanged, on the next request *of the same turn*, so the
    model doesn't re-derive its plan at every tool hop. Blocks from earlier
    turns are left out: FreeClaw windows and repairs its own history, and a
    thinking block is only valid in the exact conversation that produced it.
    Dropping every block before the current turn removes a leading run of
    them, which the API allows; within the turn the history is append-only.
    As a safety net each request asks the API to drop, not refuse, a block
    whose history changed (BLOCK_BINDING_BETA, prefix_mismatch_behavior).
  * Effort. The base effort is low (responses_api.REASONING_EFFORT); a turn
    that's thinking hard (src/thinking.py) asks for more, as output_config
    effort, the same key the Responses translation reads.
  * Caching. Automatic prompt caching on every request (top-level
    cache_control): the tools and system prompt, and the conversation up to the
    last message, are reused by the next step. FC_ANTHROPIC_CACHE_TTL can ask
    for "1h" instead of the default five minutes.
  * Refusals. With FALLBACKS (server-side fallback, the "default" routing) a
    request a model declines is re-run on the fallback model the API picks, in
    the same call; a stop_reason of "refusal" otherwise ends the reply.
  * Anything the API won't take of what this adds (a beta it doesn't know, the
    fallbacks field) is dropped and the request sent once more without it.

Mid-conversation system messages become user notes (the API's placement rules
for them are strict, and FreeClaw's notes come from the app, not the person).
"""
import json
import os
import re
from types import SimpleNamespace

from src.logging_setup import get_logger

logger = get_logger(__name__)

API = "anthropic"
DEFAULT_URL = "https://api.anthropic.com"
MAX_TOKENS = int(os.environ.get("FC_ANTHROPIC_MAX_TOKENS", "32000") or 32000)
CACHE_TTL = os.environ.get("FC_ANTHROPIC_CACHE_TTL", "").strip()          # "" (5 min) or "1h"
FALLBACKS = os.environ.get("FC_ANTHROPIC_FALLBACKS", "default").strip()   # "" to not ask
FALLBACK_BETA = "server-side-fallback-2026-07-01"
BLOCK_BINDING_BETA = "thinking-binding-controls-2026-08-01"
THINKING_TYPES = ("thinking", "redacted_thinking")

_ID_RE = re.compile(r"[^A-Za-z0-9_-]")


class Unsupported(Exception):
    """Raised inside create() when the API refused an extra this adds."""


def _safe_id(call_id):
    return _ID_RE.sub("_", str(call_id or "call"))[:64] or "call"


def _text(content):
    """Plain text out of a chat-completions content value."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return str(content)


def _image_block(part):
    url = ((part.get("image_url") or {}).get("url") if isinstance(part.get("image_url"), dict)
           else part.get("image_url")) or ""
    m = re.match(r"data:([^;]+);base64,(.*)", url, re.S)
    if m:
        return {"type": "image", "source": {"type": "base64", "media_type": m.group(1), "data": m.group(2)}}
    if url.startswith(("http://", "https://")):
        return {"type": "image", "source": {"type": "url", "url": url}}
    return None


def _user_blocks(content):
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    blocks = []
    for part in content or []:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "text" and part.get("text"):
            blocks.append({"type": "text", "text": part["text"]})
        elif part.get("type") == "image_url":
            img = _image_block(part)
            if img:
                blocks.append(img)
    return blocks


def _tool_input(arguments):
    try:
        value = json.loads(arguments or "{}")
    except (ValueError, TypeError):
        return {"_raw": str(arguments or "")}
    return value if isinstance(value, dict) else {"value": value}


def _turn_start(messages):
    """Index of the message that started this turn (the newest user message
    sent with a `ts`), or None."""
    for i in range(len(messages) - 1, -1, -1):
        m = messages[i]
        if m.get("role") == "user" and m.get("ts"):
            return i
    return None


def to_messages(messages):
    """(system, messages) for the Messages API from a chat-completions list."""
    system_parts, out = [], []
    start = _turn_start(messages)
    seen_other = False

    def add(role, blocks):
        if not blocks:
            return
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": role, "content": list(blocks)})

    for i, m in enumerate(messages):
        role = m.get("role")
        if role == "system":
            text = _text(m.get("content"))
            if not text:
                continue
            if not seen_other:
                system_parts.append(text)            # the leading system prompt
            else:
                add("user", [{"type": "text", "text": f"[Note from the app]\n{text}"}])
            continue
        seen_other = True
        if role == "tool":
            add("user", [{"type": "tool_result", "tool_use_id": _safe_id(m.get("tool_call_id")),
                          "content": _text(m.get("content")) or "(no output)"}])
            continue
        if role == "assistant":
            blocks = []
            if start is not None and i > start:
                # This turn's own thinking, replayed unchanged (see the docstring).
                blocks.extend(dict(b) for b in m.get("reasoning_items") or []
                              if isinstance(b, dict) and b.get("type") in THINKING_TYPES)
            text = _text(m.get("content"))
            if text.strip():
                blocks.append({"type": "text", "text": text})
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                blocks.append({"type": "tool_use", "id": _safe_id(tc.get("id")),
                               "name": fn.get("name") or "tool", "input": _tool_input(fn.get("arguments"))})
            if blocks:
                add("assistant", blocks)
            continue
        add("user", _user_blocks(m.get("content")))
    # The API wants the conversation to open with the person.
    if out and out[0]["role"] != "user":
        out.insert(0, {"role": "user", "content": [{"type": "text", "text": "(conversation continues)"}]})
    return "\n\n".join(system_parts), out


def to_tools(tools):
    out = []
    for t in tools or []:
        fn = (t or {}).get("function") if isinstance(t, dict) else None
        if not fn or not fn.get("name"):
            continue
        schema = fn.get("parameters") or {}
        if not isinstance(schema, dict) or schema.get("type") != "object":
            schema = {"type": "object", "properties": {}}
        out.append({"name": fn["name"], "description": (fn.get("description") or "")[:10000],
                    "input_schema": schema})
    return out


def build_request(call_kwargs, effort_key="reasoning_effort", base_effort="low", extras=True):
    """The Messages API request (as kwargs for client.beta.messages.create)."""
    system, messages = to_messages(call_kwargs.get("messages") or [])
    effort = call_kwargs.get(effort_key) or base_effort
    thinking = {"type": "adaptive", "display": "summarized"}
    betas = []
    if extras:
        thinking["block_binding"] = {"prefix_mismatch_behavior": "drop_block"}
        betas.append(BLOCK_BINDING_BETA)
    cache = {"type": "ephemeral"}
    if CACHE_TTL:
        cache["ttl"] = CACHE_TTL
    request = {
        "model": call_kwargs.get("model"),
        "max_tokens": int(call_kwargs.get("max_tokens") or MAX_TOKENS),
        "messages": messages,
        "thinking": thinking,
        "output_config": {"effort": effort},
        "cache_control": cache,
        "stream": True,
    }
    if system:
        request["system"] = system
    tools = to_tools(call_kwargs.get("tools"))
    if tools:
        request["tools"] = tools
        request["tool_choice"] = {"type": "auto"}
    if extras and FALLBACKS:
        betas.append(FALLBACK_BETA)
        request["extra_body"] = {"fallbacks": FALLBACKS}
    if betas:
        request["betas"] = betas
    return request


# ── the stream back ──────────────────────────────────────────

def _chunk(content=None, reasoning=None, tool_calls=None):
    delta = SimpleNamespace(content=content, reasoning=reasoning, tool_calls=tool_calls)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)], usage=None)


def _tool_delta(index, call_id=None, name=None, arguments=None):
    return SimpleNamespace(index=index, id=call_id, function=SimpleNamespace(name=name, arguments=arguments))


def _get(obj, name, default=None):
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def translate_stream(events):
    """Messages API stream events as chat-completions chunks. The last chunk
    has no choices and carries usage and the turn's thinking blocks
    (`reasoning_items`), as the Responses translation's does."""
    try:
        yield from _translate(events)
    finally:
        close = getattr(events, "close", None)
        if close:
            close()


def _translate(events):
    blocks = {}            # index -> the block being built (thinking / tool_use)
    tool_index = {}        # content index -> tool call index
    usage = {"input": 0, "cache_read": 0, "cache_write": 0, "output": 0}
    for event in events:
        etype = _get(event, "type", "")
        if etype == "message_start":
            u = _get(_get(event, "message"), "usage")
            if u is not None:
                usage["input"] = _get(u, "input_tokens", 0) or 0
                usage["cache_read"] = _get(u, "cache_read_input_tokens", 0) or 0
                usage["cache_write"] = _get(u, "cache_creation_input_tokens", 0) or 0
                usage["output"] = _get(u, "output_tokens", 0) or 0
        elif etype == "content_block_start":
            index = _get(event, "index", 0)
            block = _get(event, "content_block")
            btype = _get(block, "type")
            if btype == "thinking":
                blocks[index] = {"type": "thinking", "thinking": _get(block, "thinking", "") or "",
                                 "signature": _get(block, "signature", "") or ""}
            elif btype == "redacted_thinking":
                blocks[index] = {"type": "redacted_thinking", "data": _get(block, "data", "")}
            elif btype == "tool_use":
                n = len(tool_index)
                tool_index[index] = n
                yield _chunk(tool_calls=[_tool_delta(n, call_id=_get(block, "id"), name=_get(block, "name"))])
            elif btype == "text" and _get(block, "text"):
                yield _chunk(content=_get(block, "text"))
        elif etype == "content_block_delta":
            index = _get(event, "index", 0)
            delta = _get(event, "delta")
            dtype = _get(delta, "type")
            if dtype == "text_delta":
                yield _chunk(content=_get(delta, "text", "") or "")
            elif dtype == "thinking_delta":
                piece = _get(delta, "thinking", "") or ""
                if index in blocks:
                    blocks[index]["thinking"] += piece
                if piece:
                    yield _chunk(reasoning=piece)
            elif dtype == "signature_delta":
                if index in blocks:
                    blocks[index]["signature"] = blocks[index].get("signature", "") + (_get(delta, "signature", "") or "")
            elif dtype == "input_json_delta" and index in tool_index:
                yield _chunk(tool_calls=[_tool_delta(tool_index[index], arguments=_get(delta, "partial_json", "") or "")])
        elif etype == "message_delta":
            u = _get(event, "usage")
            if u is not None and _get(u, "output_tokens") is not None:
                usage["output"] = _get(u, "output_tokens", 0) or 0
            if _get(_get(event, "delta"), "stop_reason") == "refusal":
                yield _chunk(content="\n\n(The model declined to continue with this.)")
        elif etype == "error":
            err = _get(event, "error")
            raise RuntimeError(f"Claude stream failed: {_get(err, 'message', None) or err}")
    items = [b for _, b in sorted(blocks.items())
             if b["type"] == "redacted_thinking" or b.get("signature")]
    yield SimpleNamespace(
        choices=[],
        usage={"prompt_tokens": usage["input"] + usage["cache_read"] + usage["cache_write"],
               "completion_tokens": usage["output"],
               "prompt_tokens_details": {"cached_tokens": usage["cache_read"]}},
        reasoning_items=items,
    )


# ── calls ────────────────────────────────────────────────────

def client_for(key, base_url, timeout, max_retries=0):
    import anthropic
    url = (base_url or DEFAULT_URL).rstrip("/")
    if url.endswith("/v1"):
        url = url[:-3]                       # the SDK adds /v1 itself
    return anthropic.Anthropic(api_key=key, base_url=url, timeout=timeout, max_retries=max_retries)


def _refused_extra(e):
    """Whether an API error is about something build_request added (a beta, a
    field), so the plain request is worth one more try."""
    status = getattr(e, "status_code", None)
    text = str(e).lower()
    return status == 400 and any(w in text for w in ("beta", "fallbacks", "block_binding", "extra inputs"))


def create(client, call_kwargs, effort_key="reasoning_effort", base_effort="low"):
    """Run a chat-completions-shaped request against Claude and return a
    chat-completions-shaped stream. Issued now (not lazily), so a failure is
    caught by the provider chain and the next provider is tried."""
    if not call_kwargs.get("stream"):
        raise ValueError("The Claude translation supports streaming calls only.")
    request = build_request(call_kwargs, effort_key, base_effort)
    logger.info("Claude request: model=%s messages=%d tools=%d effort=%s", request.get("model"),
                len(request["messages"]), len(request.get("tools") or []), request["output_config"]["effort"])
    try:
        events = client.beta.messages.create(**request)
    except Exception as e:                       # noqa: BLE001 — re-raised unless it's one of ours
        if not _refused_extra(e):
            raise
        logger.info("Claude refused an extra (%s); sending the plain request", type(e).__name__)
        events = client.beta.messages.create(**build_request(call_kwargs, effort_key, base_effort, extras=False))
    return translate_stream(events)


def describe_image(client, model, system, mime_type, data_b64, prompt="Describe this image."):
    """One image described, for get_image_description."""
    response = client.messages.create(
        model=model, max_tokens=4000, system=system,
        output_config={"effort": "low"},
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": mime_type, "data": data_b64}},
            {"type": "text", "text": prompt}]}])
    if getattr(response, "stop_reason", None) == "refusal":
        return "The vision model declined to describe this image."
    return "".join(getattr(b, "text", "") for b in response.content if getattr(b, "type", None) == "text")


def check_key(key, client=None):
    """(ok, message): the key tried on the models list. Refused (401/403):
    wrong key; anything else (the network) lets it through, since the first
    message says so plainly if it really doesn't work."""
    import anthropic
    try:
        (client or client_for(key, None, timeout=10)).models.list(limit=1)
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError):
        return False, "Anthropic didn't accept that key."
    except Exception as e:                       # noqa: BLE001 — unchecked, not refused
        logger.warning("Couldn't check the Claude key (%s)", type(e).__name__)
    return True, ""
