"""take_picture: on a video call, the agent looks through the caller's camera.
From Talon (FreeClaw's hosted version).

"What is this?" on a call: the agent calls take_picture, the call screen
(/call, src/video_calls.py) sees that tool call in the
reply's stream, grabs the frame its camera shows right then and posts it to
POST /api/call/picture; the tool hands it to the model as an image.

Only on a call. The model may call it on a turn whose latest message from
the person was said on a call (starts with 📞, src/video_calls.py), and it
refuses to run on any other, so ordinary chat can't use it. It still sits in
the full tool list every request carries, so switching between chat and a
call never changes the cached prompt (see install). The picture is held in memory just long enough to give the
model, never saved: it lives on in the conversation's history as any image
the person sent would (agent._prune_history_images keeps only recent ones).

    POST /api/call/picture   {image: "data:image/jpeg;base64,..."} or {off: "why"}
    POST /api/call/camera    {on}: the call screen's camera was turned on or off

Whether the camera is on goes with what was said (SPOKEN below), so the
agent knows, rather than guesses, that it can look.
"""
import base64
import re
import threading
import time

from flask import jsonify, request

NAME = "take_picture"
TOOL = {"type": "function", "function": {
    "name": NAME,
    "description": ("Take a picture with the camera of the person on this video call, and see it: "
                    "what their camera shows right now. For anything about what they're showing, holding, "
                    "pointing at or where they are (\"what is this?\"). If their camera is off, it says so."),
    "parameters": {"type": "object", "properties": {}, "required": []}}}

CALL_MARK = "📞"
WAIT = 12                    # seconds for the call screen to send the frame
EARLY = 3                    # a frame posted this long before the tool ran still counts
MAX_BYTES = 2 * 2**20        # the posted data URL
_DATA_URL = re.compile(r"^data:image/(jpeg|png|webp);base64,([A-Za-z0-9+/=\s]+)$")

_cond = threading.Condition()
_posted = {}                 # user -> (time, image data URL or None, why not)
_camera = {}                 # user -> (time, on): the call screen's camera
CAMERA_KEEP = 3 * 3600       # an older answer isn't this call's


def on_call(messages):
    """Whether the latest thing the person said came from a call."""
    for m in reversed(messages or ()):
        if m.get("role") != "user":
            continue
        content = m.get("content")
        if isinstance(content, list):
            content = " ".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
        return str(content or "").lstrip().startswith(CALL_MARK)
    return False


def post(user, image=None, off=None):
    """The call screen's answer for `user`: a picture, or why there isn't one."""
    with _cond:
        _posted[user] = (time.time(), image, off)
        _cond.notify_all()


def wait(user, since, timeout=WAIT):
    """(image, why not) posted for `user` at or after `since`, or (None, None)."""
    end = time.time() + timeout
    with _cond:
        while True:
            got = _posted.get(user)
            if got and got[0] >= since:
                _posted.pop(user, None)
                return got[1], got[2]
            left = end - time.time()
            if left <= 0:
                return None, None
            _cond.wait(left)


def check_image(value):
    """The posted data URL if it's a real, small enough picture, else None."""
    value = str(value or "")
    if len(value) > MAX_BYTES:
        return None
    m = _DATA_URL.match(value)
    if not m:
        return None
    try:
        raw = base64.b64decode(m.group(2), validate=False)
    except (ValueError, TypeError):
        return None
    magic = {"jpeg": b"\xff\xd8\xff", "png": b"\x89PNG", "webp": b"RIFF"}[m.group(1)]
    return value if raw.startswith(magic) and len(raw) > 200 else None


def run(user, sees_images=True, timeout=WAIT):
    """The tool's result for `user`: the picture (as ToolText), or why not."""
    from src.mcp_client import ToolText
    if not sees_images:
        return "No picture taken: the model answering right now can't see images."
    image, off = wait(user, time.time() - EARLY, timeout)
    if image:
        return ToolText("Picture taken just now from their call camera (below).", [image])
    if off:
        return f"No picture taken: {off}."
    return "No picture taken: their call screen didn't send one."


# What a call turn's request adds to the latest thing said, every request of
# the turn (so the turn's own rounds still share a cached prefix), never the
# saved history: the standing call rule (tenant_launch _CALL_RULE) is far up
# in the instructions, and after a few tool results the answer would come
# out written for the chat. Near the end, it's said where it counts.
SPOKEN = ("\n\n[Said out loud on the call. Your reply is read aloud: answer in one or two short "
          "spoken sentences of plain words, no lists, headings, bold or links.]")
CAMERA_ON = " [Their camera is on.]"
CAMERA_OFF = " [Their camera is off.]"


def set_camera(user, on):
    _camera[user] = (time.time(), bool(on))


def camera_on(user):
    """True or False as the call screen last said, None when it hasn't lately."""
    got = _camera.get(user)
    return got[1] if got and time.time() - got[0] < CAMERA_KEEP else None


def spoken(messages, camera=None):
    """`messages` with SPOKEN (and whether the camera's on, when known)
    after the latest user message (a copy; the conversation's own list and
    messages are left alone)."""
    note = SPOKEN + ("" if camera is None else CAMERA_ON if camera else CAMERA_OFF)
    out = list(messages or ())
    for i in range(len(out) - 1, -1, -1):
        m = out[i]
        if not isinstance(m, dict) or m.get("role") != "user":
            continue
        content = m.get("content")
        if isinstance(content, str):
            out[i] = {**m, "content": content + note}
        elif isinstance(content, list):
            out[i] = {**m, "content": list(content) + [{"type": "text", "text": note.strip()}]}
        break
    return out


def turn_tools(tools, calling):
    """The tools a request may call (its `tools`): take_picture added on a
    call, taken out otherwise. Only when the request has tools at all: one
    sent with none (a summary, "say it in words now") stays that way."""
    if not tools:
        return tools
    rest = [t for t in tools if _name(t) != NAME]
    return rest + [TOOL] if calling else rest


def _name(t):
    return ((t or {}).get("function") or {}).get("name") or (t or {}).get("name") or ""


def install(app, agent, logged_in, current_user, log=None):
    """take_picture on call turns, and its route.

    Prompt caching: the tool is in the conversation's full tool list (the
    catalogue, agent._tool_universe) all the time, in chat and on calls alike,
    because that whole list is sent on every request and is the start of the
    cached prefix: a tool appearing and disappearing there between a call and
    a typed message would throw the cache away each time. What changes is only
    which tools a request may *call* (its `tools`, sent to OpenAI as the
    allowed_tools choice, which isn't part of the cached prefix): take_picture
    is allowed on a call and nowhere else. Jev is never asked about it (its
    tool groups leave it out), so a routed call turn gets it whatever Jev
    picked, and a typed turn can't load it with load_tools."""
    import functools
    if getattr(agent, "_fc_call_camera", False):
        return []
    agent._fc_call_camera = True
    log = log or (lambda m: None)
    build = getattr(agent, "build_file_tools", None)
    run_tool = getattr(agent, "_run_tool", None)
    create = getattr(agent, "_create_completion", None)
    groups = getattr(agent, "_jev_tool_groups", None)
    missing = [n for n, f in (("agent.build_file_tools", build), ("agent._run_tool", run_tool),
                              ("agent._create_completion", create)) if f is None]
    if missing:
        return missing

    def calling():
        try:
            return on_call(agent._sess().messages)
        except Exception:                                # noqa: BLE001
            return False

    def user():
        try:
            return agent._tools_user() or agent._sess().name
        except Exception:                                # noqa: BLE001
            return None

    @functools.wraps(build)
    def build_file_tools(*a, **kw):
        tools = build(*a, **kw)
        if not any(_name(t) == NAME for t in tools):
            tools = list(tools) + [TOOL]
        return tools

    @functools.wraps(create)
    def _create_completion(*a, **kw):
        on = calling()
        if "tools" in kw:
            kw["tools"] = turn_tools(kw["tools"], on)
        # The turn's own requests only (they carry a tool list, maybe empty):
        # not the advisor's check or a side question asked during a call.
        if on and kw.get("messages") and kw.get("tools") is not None \
                and not any("advisor" in str(k).lower() for k in kw):
            kw["messages"] = spoken(kw["messages"], camera_on(user()))
        return create(*a, **kw)

    def _jev_tool_groups(*a, **kw):
        got = groups(*a, **kw)
        try:
            listed, about = got
            return [(gid, short, [t for t in ts if _name(t) != NAME]) for gid, short, ts in listed], about
        except (TypeError, ValueError):
            return got

    @functools.wraps(run_tool)
    def _run_tool(command_name, args_dict, *a, **kw):
        if command_name != NAME:
            return run_tool(command_name, args_dict, *a, **kw)
        who = user()
        if not calling() or not who:
            return "No picture taken: take_picture works only on a video call."
        sees = getattr(agent, "_sees_images", lambda: True)
        try:
            sees = bool(sees())
        except Exception:                                # noqa: BLE001
            sees = True
        return run(who, sees)

    agent.build_file_tools = build_file_tools
    agent._run_tool = _run_tool
    agent._create_completion = _create_completion
    if groups is not None:
        agent._jev_tool_groups = _jev_tool_groups
    try:
        agent.invalidate_tools()                         # a catalogue built before this lacks it
    except Exception:                                    # noqa: BLE001
        pass

    @app.route("/api/call/picture", methods=["POST"], endpoint="_call_picture")
    def _call_picture():
        if not logged_in() or not current_user():
            return jsonify({"error": "Unauthorized"}), 401
        body = request.get_json(silent=True) or {}
        who = current_user()
        if body.get("off"):
            if "off" in str(body["off"]).lower():
                set_camera(who, False)
            post(who, off=" ".join(str(body["off"]).split())[:120])
            return jsonify({"ok": True})
        image = check_image(body.get("image"))
        if not image:
            return jsonify({"error": "Not a picture."}), 400
        set_camera(who, True)
        post(who, image=image)
        return jsonify({"ok": True})

    @app.route("/api/call/camera", methods=["POST"], endpoint="_call_camera_state")
    def _call_camera_state():
        if not logged_in() or not current_user():
            return jsonify({"error": "Unauthorized"}), 401
        on = bool((request.get_json(silent=True) or {}).get("on"))
        set_camera(current_user(), on)
        return jsonify({"on": on})

    return []
