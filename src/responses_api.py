"""OpenAI Responses API, translated to and from chat completions.

FreeClaw speaks one dialect internally: OpenAI chat completions. The provider
chain, the saved conversations, the tool loop, and the frontend all assume it,
and every provider in Settings → Providers accepts it.

OpenAI is the exception, in one specific way: it refuses function tools
combined with reasoning on /v1/chat/completions. Tools or thinking, not both —
unless the request goes to /v1/responses instead. Since FreeClaw sends tools on
every call, that would mean running a reasoning model with its reasoning turned
off, which is the worst point on the effort curve. Hence this module.

A provider with `api: "responses"` gets its request translated on the way out
and its stream translated back on the way in. Nothing upstream of
_create_completion learns the difference — same kwargs in, same chunk shapes
out, same exceptions on failure, so the fallback chain, the cooldown tracking
and the token accounting all keep working unchanged. In particular:

  * The conversation stays ours. `store=False` and no `previous_response_id`,
    because FreeClaw windows its own history, repairs orphaned tool pairings,
    and can hand the very next request to a different provider — all of which
    are edits to a history OpenAI would otherwise think it owned.
  * The tools stay ours. Only the function tools FreeClaw already declares get
    sent, never the server-side hosted ones (web search, code interpreter,
    file search), so every call still goes through the approval layer.
  * The thinking rides along. Reasoning comes back encrypted, is parked on the
    assistant message, and is replayed on the next request of the same turn.
    Without that the model re-derives its plan on every tool hop, and a tool
    loop is mostly tool hops.
"""

import json
from types import SimpleNamespace

from src.logging_setup import get_logger

logger = get_logger(__name__)


# How hard a `responses` provider is asked to think. "low" rather than the
# API's default because nearly all of the benefit is in the first step: on
# published effort curves none→low is worth tens of points and low→medium a
# handful, while cost and latency keep climbing. Raise it here if a model is
# being asked to do something genuinely hard — it's a constant rather than a
# per-provider setting because the answer is the same for every model that
# reaches this path.
REASONING_EFFORT = "low"

# Ask for a readable summary of the thinking alongside the encrypted blob. The
# blob is opaque by design — it exists to be handed back, not read — so without
# this the reasoning block in the UI would have nothing to put in it.
REASONING_SUMMARY = "auto"

# ── trained shapes (OpenAI's own harness, Codex) ─────────────
#
# `phase` on an assistant message: "commentary" for words said on the way
# (alongside tool calls), "final_answer" for the reply that ended the turn.
# OpenAI: without it, a model can read its own progress notes as finished
# answers. Ours to infer: a message with tool calls is commentary.
PHASE = True
PHASE_KEY = "_fc_phase"          # per call, overriding PHASE (a host trying it out)

# A different reasoning effort for one request, said as an input item
# (configuration_update) rather than by changing the request's own
# reasoning.effort: the effort is part of what a cached prefix matches on, so
# switching it threw the conversation's cache away. Set this key on the call to
# the effort wanted; the request itself stays at REASONING_EFFORT.
EFFORT_KEY = "reasoning_effort"
# The update stays where it was said once the turn is over: the message that
# started a turn is marked with the effort it was sent at (agent.mark_turn_effort),
# and every later request says it again in the same place, and the usual effort
# before the next turn's message. Said only while its turn lasted, it went missing
# from the next request, which then read nothing of the hard turn from the cache:
# 5,197 tokens of 13,096 where it's now 12,875 (gpt-6-luna, 2026-12-30).
EFFORT_MARK = "effort"
KEEPS_EFFORT = True              # for a host: a hard turn leaves the next one's cache warm

# Prompt caching on OpenAI's own endpoint (set by agent._send, which knows the
# provider): `prompt_cache_key` keeps one agent's requests on the machines that
# hold its conversation (every agent's requests start with the same tools and
# instructions, so without it they all landed in one place and spilled; Talon
# measured 70% of a chat's cost paid on prefixes it had already cached), and
# `prompt_cache_retention` keeps that cache for a day instead of minutes (GPT-6
# models only accept "24h"). Both ride on the call under these keys, which
# build_request copies; nothing else sends them.
CACHE_KEY_KWARG = "_fc_cache_key"
CACHE_RETENTION_KWARG = "_fc_cache_retention"

# The Developer app's patch as a freeform tool: the patch text itself, not a
# JSON string holding it, under the grammar OpenAI's models are trained to
# write (Codex sends apply_patch this way to gpt-6-luna, gpt-6.1-terra and
# gpt-6.1-sol). Off unless asked: a host tries it first (FREEFORM_KEY).
FREEFORM = False
FREEFORM_KEY = "_fc_freeform"
PATCH_GRAMMAR = r"""start: begin_patch hunk+ end_patch
begin_patch: "*** Begin Patch" LF
end_patch: "*** End Patch" LF?

hunk: add_hunk | delete_hunk | update_hunk
add_hunk: "*** Add File: " filename LF add_line+
delete_hunk: "*** Delete File: " filename LF
update_hunk: "*** Update File: " filename LF change_move? change?

filename: /(.+)/
add_line: "+" /(.*)/ LF -> line

change_move: "*** Move to: " filename LF
change: (change_context | change_line)+ eof_line?
change_context: ("@@" | "@@ " /(.+)/) LF
change_line: ("+" | "-" | " ") /(.*)/ LF
eof_line: "*** End of File" LF

%import common.LF
"""
PATCH_DESCRIPTION = ("Use the `apply_patch` tool to edit files. This is a FREEFORM tool, so do not "
                     "wrap the patch in JSON.")
# Sent under the name it's trained on: described as `apply_patch` but named
# mcp_developer_patch, the model looked for apply_patch, didn't find it and
# said it had no patch tool (2026-11-23). Mapped back on the way in.
FREEFORM_NAME = "apply_patch"
_NAMES_KEY = "_fc_freeform_names"     # on a built request: sent name -> FreeClaw's; popped before it goes


# The Developer app's run and start_job under the argument names of the
# terminal tool OpenAI's models are trained with (Codex's exec_command: `cmd`,
# `workdir`). dev_server takes both names (_RUN_ALIASES). Off unless asked.
SHELL_NAMES = False
SHELL_NAMES_KEY = "_fc_shell_names"
_SHELL_RENAME = {"command": "cmd", "path": "workdir"}


def _shell_named(fn):
    """`fn`'s parameters with the trained names, if it's run or start_job."""
    name = str(fn.get("name") or "")
    params = fn.get("parameters") or {}
    props = params.get("properties") or {}
    if not ((name in ("run", "start_job") or name.endswith(("_run", "_start_job"))) and "command" in props):
        return params
    renamed = {_SHELL_RENAME.get(k, k): v for k, v in props.items()}
    if "cmd" in renamed:
        renamed["cmd"] = {**renamed["cmd"], "description": "Shell command to execute."}
    if "workdir" in renamed:
        renamed["workdir"] = {**renamed["workdir"], "description": "Working directory for the command."}
    required = [_SHELL_RENAME.get(k, k) for k in params.get("required") or []]
    return {**params, "properties": renamed, **({"required": required} if required else {})}


def freeform_param(fn):
    """The one string argument a function tool is sent freeform as, or None:
    the Developer app's patch (a tool named ..._patch taking only `patch`)."""
    props = ((fn or {}).get("parameters") or {}).get("properties") or {}
    if str((fn or {}).get("name") or "").endswith("patch") and list(props) == ["patch"]:
        return "patch"
    return None


def _content_text(content):
    """A message's content as plain text, dropping anything that isn't.

    Used where Responses takes a bare string and nothing else: an assistant
    message being replayed, and a function_call_output. Neither can carry an
    image in this API any more than it can in chat completions — see
    _content_parts for the one place that can."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("text"):
                parts.append(block["text"])
        return "\n".join(parts)
    return ""


def _image_url(block):
    """The URL out of a chat-completions image block, or None.

    The shape is `{"image_url": {"url": ...}}`, but a bare string is common
    enough in hand-written content that it is worth accepting too."""
    value = block.get("image_url")
    if isinstance(value, dict):
        url = value.get("url")
    else:
        url = value
    return url if isinstance(url, str) and url else None


def _content_parts(content):
    """A user message's content in the shape Responses wants.

    Returns a plain string when there is nothing but text, which is almost
    always — the wire format then stays exactly what it was, and only a
    request that really carries an image pays for the list form.

    Chat completions names these blocks `text` and `image_url`; Responses
    names the same things `input_text` and `input_image`, and takes the URL
    unwrapped. Translating rather than dropping them is what lets a tool
    hand this model a screenshot: an image cannot ride on a tool result in
    either API, so agent.py follows the result with a user message carrying
    the image, and this is the end of that path."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""

    parts, has_image = [], False
    for block in content:
        if isinstance(block, str):
            if block:
                parts.append({"type": "input_text", "text": block})
            continue
        if not isinstance(block, dict):
            continue
        url = _image_url(block)
        if url:
            parts.append({"type": "input_image", "image_url": url})
            has_image = True
        elif block.get("text"):
            parts.append({"type": "input_text", "text": block["text"]})

    if not has_image:
        return "\n".join(p["text"] for p in parts)
    return parts


def _tools_to_responses(tools, freeform=False, shell_names=False):
    """Chat-completions tool schemas flattened into Responses' shape.

    Chat completions nests the definition under a "function" key; Responses
    puts the same fields at the top level. strict=False is explicit because
    Responses otherwise defaults function tools to strict mode, which demands
    every schema set additionalProperties:false and mark every property
    required. FreeClaw's schemas don't, and the mismatch is a 400."""
    out = []
    for t in tools or []:
        fn = t.get("function") if isinstance(t, dict) else None
        if not fn:
            continue
        if freeform and freeform_param(fn):
            out.append({
                "type": "custom",
                "name": FREEFORM_NAME,
                "description": PATCH_DESCRIPTION,
                "format": {"type": "grammar", "syntax": "lark", "definition": PATCH_GRAMMAR},
            })
            continue
        out.append({
            "type": "function",
            "name": fn.get("name"),
            "description": fn.get("description") or "",
            "parameters": ((_shell_named(fn) if shell_names else fn.get("parameters"))
                           or {"type": "object", "properties": {}}),
            "strict": False,
        })
    return out


# ── one tool list for the whole conversation ─────────────────
#
# A provider caches a request from its first token, and the tool definitions
# sit at the front of it. A turn that sends only the tools it was routed to
# therefore starts with a different list from the turn before, and nothing
# after the change can be read from the cache: measured on gpt-6-luna, 42 of
# 49 new messages read 0 tokens from it, and every load_tools mid-turn threw
# the whole prefix away again (38% of one long conversation's uncached input).
#
# OpenAI's allowed_tools fixes it: send every tool, in one stable order, and
# name the ones this request may call in tool_choice. tool_choice isn't part of
# the cached prefix, so the allowed set can change from turn to turn — and step
# to step — and the whole prefix still matches (measured: 14,395 of 14,398
# tokens read from cache after the allowed set changed; the model only ever
# called allowed tools). A turn with no tools sends tool_choice "none", which
# keeps the prefix just the same.
#
# The caller passes the full list under TOOL_UNIVERSE_KEY (agent.py does,
# only to providers speaking Responses — and drops it for one that refuses it).

TOOL_UNIVERSE_KEY = "tool_universe"
# Past this many, the full list goes unused and the turn's own tools are sent
# instead: 300 were accepted in testing, and a list that long is mostly cost.
MAX_UNIVERSE_TOOLS = 256


def _allowed_tools_universe(universe, tools, freeform=False, shell_names=False):
    """The full tool list to send with an allowed_tools choice, or None to
    send just `tools` the old way.

    Sorted by name so the same set always serializes the same, whatever order
    a catalogue was rebuilt in. None when there's no list, when it's too long,
    or when the turn has a tool the list lacks (a caller added one of its own):
    allowing a tool the request doesn't define would be a 400."""
    if not universe:
        return None
    full = {t["name"]: t for t in _tools_to_responses(universe, freeform, shell_names)}
    if len(full) > MAX_UNIVERSE_TOOLS or any(t["name"] not in full for t in tools):
        return None
    return [full[name] for name in sorted(full)]


def _messages_to_input(messages, phase=True, freeform=(), efforts=None):
    """The conversation as a flat Responses `input` list.

    Responses has no `messages` array and no `tool` role. A turn is a sequence
    of items where a tool call and its result are two separate entries linked
    by call_id, and the reasoning that led to them is a third. Order matters:
    the reasoning has to precede the calls it produced, or the model gets its
    own conclusions without the thinking that reached them.

    `efforts` is {index of a message: the effort said just before it}."""
    items = []
    custom_calls = set()            # call ids sent as custom_tool_call: their outputs match
    for i, m in enumerate(messages):
        role = m.get("role")
        if efforts and i in efforts:
            items.append({"type": "configuration_update", "reasoning": {"effort": efforts[i]}})

        if role == "tool":
            items.append({
                "type": ("custom_tool_call_output" if m.get("tool_call_id") in custom_calls
                         else "function_call_output"),
                "call_id": m.get("tool_call_id"),
                "output": m.get("content") or "",
            })
            continue

        if role == "assistant":
            # Encrypted reasoning from the request that produced this message,
            # replayed exactly as it was issued. Opaque to us on purpose.
            for item in m.get("reasoning_items") or []:
                # Only OpenAI's own: a turn that fell back from Claude carries
                # Claude's thinking blocks here, which this API can't take.
                if isinstance(item, dict) and item.get("type") == "reasoning":
                    items.append(item)
            text = _content_text(m.get("content"))
            if text:
                item = {"role": "assistant", "content": text}
                if phase:
                    item = {"type": "message", **item,
                            "phase": "commentary" if m.get("tool_calls") else "final_answer"}
                items.append(item)
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") or {}
                if fn.get("name") in freeform:
                    try:
                        raw = json.loads(fn.get("arguments") or "{}").get(freeform[fn.get("name")])
                    except (ValueError, AttributeError):
                        raw = None
                    if isinstance(raw, str):
                        custom_calls.add(tc.get("id"))
                        items.append({"type": "custom_tool_call", "call_id": tc.get("id"),
                                      "name": FREEFORM_NAME, "input": raw})
                        continue
                items.append({
                    "type": "function_call",
                    "call_id": tc.get("id"),
                    "name": fn.get("name"),
                    "arguments": fn.get("arguments") or "{}",
                })
            continue

        # A system message is text by definition; a user message may be
        # carrying an image a tool returned (see _content_parts).
        if role == "system":
            text = _content_text(m.get("content"))
            if text:
                items.append({"role": "system", "content": text})
            continue

        content = _content_parts(m.get("content"))
        if content:
            items.append({"role": "user", "content": content})
    return items


def build_request(call_kwargs):
    """A chat-completions request rebuilt as a Responses one.

    Assembled key by key from what we recognise rather than copied and patched,
    so nothing chat-only can leak through — not stream_options, and not the
    internal bookkeeping keys (provider, usage, reasoning) that hang off our
    own messages and that no provider should ever see."""
    phase = call_kwargs.get(PHASE_KEY, PHASE)
    freeform_on = bool(call_kwargs.get(FREEFORM_KEY, FREEFORM))
    freeform = {}
    if freeform_on:
        for t in (call_kwargs.get(TOOL_UNIVERSE_KEY) or []) + (call_kwargs.get("tools") or []):
            fn = t.get("function") if isinstance(t, dict) else None
            if fn and freeform_param(fn):
                freeform[fn.get("name")] = freeform_param(fn)
    messages, effort = call_kwargs.get("messages") or [], call_kwargs.get(EFFORT_KEY)
    request = {
        "model": call_kwargs.get("model"),
        "input": _messages_to_input(messages, phase, freeform, _effort_changes(messages, effort)),
        "stream": True,
        # Ours to keep — see the module docstring.
        "store": False,
        "include": ["reasoning.encrypted_content"],
        "reasoning": {"effort": REASONING_EFFORT, "summary": REASONING_SUMMARY},
    }
    shell_names = bool(call_kwargs.get(SHELL_NAMES_KEY, SHELL_NAMES))
    tools = _tools_to_responses(call_kwargs.get("tools"), freeform_on, shell_names)
    universe = _allowed_tools_universe(call_kwargs.get(TOOL_UNIVERSE_KEY), tools, freeform_on, shell_names)
    if universe is not None:
        request["tools"] = universe
        request["tool_choice"] = ({"type": "allowed_tools", "mode": "auto",
                                   "tools": [{"type": t["type"], "name": t["name"]} for t in tools]}
                                  if tools else "none")
    elif tools:
        request["tools"] = tools
    if call_kwargs.get("max_tokens"):
        request["max_output_tokens"] = call_kwargs["max_tokens"]
    if call_kwargs.get(CACHE_KEY_KWARG):
        request["prompt_cache_key"] = str(call_kwargs[CACHE_KEY_KWARG])
    if call_kwargs.get(CACHE_RETENTION_KWARG):
        request["prompt_cache_retention"] = str(call_kwargs[CACHE_RETENTION_KWARG])
    if freeform and any(t.get("type") == "custom" for t in request.get("tools") or []):
        # One patch tool a conversation (the Developer app's): its name back.
        request[_NAMES_KEY] = {FREEFORM_NAME: next(iter(freeform))}
    if effort and effort != REASONING_EFFORT and _turn_start(messages) is None:
        _insert_effort(request["input"], effort)
    # temperature and top_p are dropped deliberately: reasoning models reject
    # them outright, and the chain only ever sends them at their defaults.
    return request


def _turn_start(messages):
    """Index of the message that started this turn: the newest user message
    that was sent (it has a `ts`). Not an image a tool returned, which also
    goes as a user message (agent._with_tool_images): put before one of those,
    the update moved to a new place each time a screenshot came back, and
    everything after the system message missed the cache (2026-11-23, 7
    requests, ~180 credits on one Terra turn). None if no message says."""
    for i in range(len(messages) - 1, -1, -1):
        m = messages[i]
        if m.get("role") == "user" and m.get("ts"):
            return i
    return None


def _effort_changes(messages, effort=None):
    """{index of a user message: the effort to say just before it}, wherever it
    changes. A turn runs at the effort its message is marked with, or the usual
    one; the newest at `effort`, when the call asks for one. A message sent into
    a turn already running (steering) goes on at that turn's."""
    start, now, changes = _turn_start(messages), REASONING_EFFORT, {}
    for i, m in enumerate(messages):
        if m.get("role") != "user":
            continue
        level = m.get(EFFORT_MARK) or (REASONING_EFFORT if m.get("ts") and not m.get("steered") else None)
        if i == start and effort:
            level = effort
        if level and level != now:
            changes[i] = now = level
    return changes


def _insert_effort(items, effort):
    """A configuration_update for `effort` just before the newest user
    message: the request's own reasoning.effort stays as it was, so the cached
    prefix up to there still matches."""
    at = next((i for i in range(len(items) - 1, -1, -1) if items[i].get("role") == "user"), len(items))
    items.insert(at, {"type": "configuration_update", "reasoning": {"effort": effort}})


def _chunk(content=None, reasoning=None, tool_calls=None):
    """One chat-completions-shaped stream chunk.

    Only the fields agent_stream actually reads off a chunk are present; it
    reaches everything through getattr with a default, so there's no need to
    reproduce the SDK's full model."""
    delta = SimpleNamespace(content=content, reasoning=reasoning,
                            tool_calls=tool_calls)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta)], usage=None)


def _tool_call_delta(index, call_id=None, name=None, arguments=None):
    return SimpleNamespace(
        index=index, id=call_id,
        function=SimpleNamespace(name=name, arguments=arguments),
    )


def _usage_dict(usage):
    """Responses usage under the chat-completions spelling.

    prompt/completion are already read under both names upstream; the cache
    figure is the one that would otherwise be lost, since Responses nests it
    under input_tokens_details rather than prompt_tokens_details."""
    if usage is None:
        return None
    details = getattr(usage, "input_tokens_details", None)
    cached = getattr(details, "cached_tokens", None)
    if cached is None and isinstance(details, dict):
        cached = details.get("cached_tokens")
    return {
        "prompt_tokens": getattr(usage, "input_tokens", 0) or 0,
        "completion_tokens": getattr(usage, "output_tokens", 0) or 0,
        "prompt_tokens_details": {"cached_tokens": cached or 0},
    }


def _reasoning_items(response):
    """The encrypted reasoning items from a finished response, as plain dicts
    ready to be replayed in a later request's input.

    Kept whole rather than picked apart: the encrypted payload means nothing to
    us and the API wants the item back exactly as it was issued. An item with
    nothing encrypted on it is only the summary already streamed to the UI, so
    replaying it would buy nothing and cost tokens."""
    items = []
    for item in getattr(response, "output", None) or []:
        if getattr(item, "type", None) != "reasoning":
            continue
        as_dict = (item.model_dump(exclude_none=True)
                   if hasattr(item, "model_dump") else dict(item))
        if as_dict.get("encrypted_content"):
            items.append(as_dict)
    return items


def translate_stream(events, names=None):
    """Responses stream events rewritten as chat-completions chunks."""
    # Responses numbers every output item — reasoning, text, each function
    # call — in one sequence, while the chat side indexes tool calls from zero
    # among themselves. Map between the two rather than passing output_index
    # straight through, or the first tool call of a response that opened with
    # reasoning arrives as index 1 and desyncs the accumulator.
    tool_index = {}
    try:
        yield from _translate(events, tool_index, names or {})
    finally:
        # Closing this generator early (Stop, or a runaway stream) has to
        # close the connection under it too, or OpenAI keeps generating — and
        # billing — the rest of a response nobody will read.
        close = getattr(events, "close", None)
        if close:
            close()


def _translate(events, tool_index, names=None):
    names = names or {}
    for event in events:
        etype = getattr(event, "type", "")

        if etype == "response.output_text.delta":
            yield _chunk(content=getattr(event, "delta", "") or "")

        elif etype == "response.reasoning_summary_text.delta":
            yield _chunk(reasoning=getattr(event, "delta", "") or "")

        elif etype == "response.output_item.added":
            item = getattr(event, "item", None)
            if getattr(item, "type", None) == "custom_tool_call":
                # A freeform call: its raw text is handed on as the JSON
                # arguments the rest of FreeClaw reads, {"patch": "<text>"},
                # escaped piece by piece as it streams.
                index = len(tool_index)
                tool_index[getattr(event, "output_index", index)] = index
                name = getattr(item, "name", None)
                yield _chunk(tool_calls=[_tool_call_delta(
                    index, call_id=getattr(item, "call_id", None), name=names.get(name, name),
                    arguments='{"patch": "')])
            elif getattr(item, "type", None) == "function_call":
                index = len(tool_index)
                tool_index[getattr(event, "output_index", index)] = index
                # Name and id arrive once, here; the arguments stream in
                # separately below and are appended by the caller.
                yield _chunk(tool_calls=[_tool_call_delta(
                    index,
                    call_id=getattr(item, "call_id", None),
                    name=getattr(item, "name", None),
                )])

        elif etype == "response.custom_tool_call_input.delta":
            index = tool_index.get(getattr(event, "output_index", None))
            if index is not None:
                yield _chunk(tool_calls=[_tool_call_delta(
                    index, arguments=json.dumps(getattr(event, "delta", "") or "")[1:-1])])

        elif etype == "response.output_item.done":
            item = getattr(event, "item", None)
            index = tool_index.get(getattr(event, "output_index", None))
            if getattr(item, "type", None) == "custom_tool_call" and index is not None:
                yield _chunk(tool_calls=[_tool_call_delta(index, arguments='"}')])

        elif etype == "response.function_call_arguments.delta":
            index = tool_index.get(getattr(event, "output_index", None))
            if index is not None:
                yield _chunk(tool_calls=[_tool_call_delta(
                    index, arguments=getattr(event, "delta", "") or "")])

        elif etype in ("response.completed", "response.incomplete"):
            # Both carry a finished response object. `incomplete` means the
            # output was cut short (usually max_output_tokens) — whatever
            # streamed before it is still real, so it's collected the same way
            # rather than discarded.
            response = getattr(event, "response", None)
            # No choices, so the caller's `if not chunk.choices: continue`
            # skips it after reading usage — exactly how a chat-completions
            # usage chunk behaves. reasoning_items rides along on the same
            # chunk because there's nowhere else for it to go.
            yield SimpleNamespace(
                choices=[],
                usage=_usage_dict(getattr(response, "usage", None)),
                reasoning_items=_reasoning_items(response),
            )

        elif etype == "response.failed":
            response = getattr(event, "response", None)
            error = getattr(response, "error", None)
            raise RuntimeError(
                f"Responses stream failed: {getattr(error, 'message', None) or error}")


def create(client, call_kwargs):
    """Run a chat-completions-shaped request against the Responses API and
    return something the caller can consume as if it were a chat-completions
    stream.

    Deliberately not a generator: the request has to be issued now, inside
    _create_completion's try, so a failure is caught there and the next
    provider gets tried. A generator would defer it until the first chunk was
    pulled — long after the fallback chain had moved on."""
    if not call_kwargs.get("stream"):
        # The chain only ever streams (see agent_stream); a non-streaming
        # caller would need a different translation and doesn't exist.
        raise ValueError("The Responses translation supports streaming calls only.")
    request = build_request(call_kwargs)
    names = request.pop(_NAMES_KEY, None) if isinstance(request, dict) else None
    logger.info(
        "Responses request: model=%s items=%d tools=%d effort=%s",
        request.get("model"), len(request["input"]),
        len(request.get("tools") or []), REASONING_EFFORT,
    )
    return translate_stream(client.responses.create(**request), names)
