"""Which MCP servers a conversation carries: Jev decides on its first
message, and the set only ever grows. (From Talon, where it has run since
2026-12-08; the numbers below are Talon's measurements.)

Every request sends the conversation's whole tool list, in one stable order,
and names the ones the turn may call in tool_choice (FreeClaw's
responses_api allowed_tools note): the cached prefix never changes with the
turn's own choice. But the list is every server the agent has on, so a
request carries ~13k tokens of tools (the smart-home server alone is ~7k)
whether or not the chat will ever touch them.

Measured 2026-12-08 against gpt-6-luna: the tool list is the first thing in the
cached prefix, and ANY change to it (a tool added at the end, in the middle,
one more server) reads 0 tokens from the cache for that request; changing it
back reads the old cache again. allowed_tools is the only thing that moves
for free. (tool_search with deferred tools does add tools mid-conversation
without a miss, but it can't be combined with allowed_tools: see the notes in
the session that wrote this, and the owner's decision.)

So, the rule the owner asked for:

  * The first message of a conversation, before any cache exists, is the only
    time a server may be taken out. Jev already answers "does this request need
    <server>?" for each one (src/jev.py); a server it gives at least
    FIRST_THRESHOLD (leaning wide, as shrinking is only possible now) stays in
    the conversation's tool list, with every server it chose for the message.
    The rest are left out of it.
  * After that a server is only ever added: when Jev picks one the
    conversation doesn't carry for a later message, or the agent asks for one
    with load_tools. That costs one cache miss (the whole prompt written
    once), and nothing is ever taken out again, which would cost another.
  * A greeting ("hey") says nothing about the conversation: the decision waits
    for the first message that does (the cache the greeting built is spent
    once).

It's per conversation, never the agent's own switches (Flask/static/<user>/
.mcp_enabled.json is read, never written): those are what scheduled tasks, the
brief and every other chat use, and a server the person switched off never
comes back on. The choice is kept beside the conversation
(<user>/.tool_universe.json) so a restart keeps the same list, and a new chat
(only the system message) decides afresh. A conversation that was already long
when this shipped has no choice recorded and carries everything, as before.

The switches on the left of the chat show it (the owner, 2026-12-08): a server
left out for this chat shows switched off, and switching it on adds it. That is
the display of this chat's list only: the saved switch (what other chats and
scheduled tasks use) isn't changed by Jev; /api/mcp and /api/connected-apps
report the chat's state to the chat page (install_ui), and the page refreshes
its switches when the first message decides or something is added.

A new conversation forgets it (the owner, 2026-12-08: "it should show the apps that
you have toggled when you press new conversation"): resetting a conversation
removes its choice, so the sidebar goes back to the person's own saved
switches (the only options before a chat starts), and the first message of
the new chat decides again. A conversation restored from the archive has no
choice recorded and carries everything, like one from before this existed.

Not applied to: sub-agents (their own conversation), or anything that isn't a
message the person typed (those never decide or grow the set). Needs Jev (with
no key, routing is the built-in classifier's and every server is sent, as
before). FC_TOOL_UNIVERSE=off turns it off.
"""
import functools
import json
import os
import threading
import time

from src.logging_setup import get_logger

logger = get_logger(__name__)

FILE = ".tool_universe.json"
# Jev's yes-probability at or above which a server stays on the first message.
# The route sends a server for the message at 0.4 (jev.SERVER_THRESHOLD); this
# is lower on purpose: taking one out is only possible now, and putting it back
# later costs a cache rewrite.
FIRST_THRESHOLD = float(os.environ.get("FC_TOOL_UNIVERSE_FIRST", "0.2"))

_lock = threading.Lock()


def mode():
    return (os.environ.get("FC_TOOL_UNIVERSE") or "on").strip().lower()


def enabled():
    return mode() not in ("off", "0", "false", "no", "")


# ── what's kept beside the conversation ──────────────────────

def _path(sess):
    base = getattr(sess, "static_dir", None)
    if not base:
        return None
    return os.path.join(os.path.dirname(os.path.normpath(base)), FILE)


def _load(path):
    """The choice recorded at `path`: {"servers": [...], "dropped": [...]} once
    decided, {"pending": True} while a greeting is all there's been, else None."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if isinstance(data, dict) and (isinstance(data.get("servers"), list) or data.get("pending")):
        return data
    return None


def _store(path, state):
    with _lock:
        try:
            tmp = f"{path}.tmp-{os.getpid()}"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(state, f)
            os.replace(tmp, path)
        except OSError:
            pass


def _read(sess):
    """The recorded choice, or None: {"servers": [...], ...} once decided,
    {"pending": True} while a greeting is all there's been."""
    path = _path(sess)
    mtime = None
    if path:
        try:
            mtime = os.stat(path).st_mtime_ns
        except OSError:
            mtime = None
    cached = getattr(sess, "fc_tu", None)
    if cached is not None and cached[0] == mtime:
        return cached[1]
    state = _load(path) if path and mtime is not None else None
    try:
        sess.fc_tu = (mtime, state)
    except Exception:                                    # noqa: BLE001
        pass
    return state


def _forget(sess):
    """The conversation was reset: nothing is decided for the new one."""
    path = _path(sess)
    if path:
        try:
            os.remove(path)
        except OSError:
            pass
    try:
        sess.fc_tu = (None, None)
    except Exception:                                    # noqa: BLE001
        pass


def _write(sess, state):
    path = _path(sess)
    if path:
        _store(path, state)                              # else kept in memory below
    mtime = None
    if path:
        try:
            mtime = os.stat(path).st_mtime_ns
        except OSError:
            mtime = None
    try:
        sess.fc_tu = (mtime, state)
    except Exception:                                    # noqa: BLE001
        pass


# ── the hook ─────────────────────────────────────────────────

def install(agent, jev, log=None):
    """Wrap the agent's routing, load_tools and tool list. Returns what it
    couldn't find. Idempotent."""
    if getattr(agent, "_fc_tool_universe", False):
        return []
    log = log or logger.info
    need = ("_tool_universe", "_jev_route", "_load_tools", "_jev_route_details", "registry_for",
            "mcp_tools_for", "_tool_name", "_tools_user", "_sess", "agent_stream")
    missing = [n for n in need if not hasattr(agent, n)]
    if jev is None or not all(hasattr(jev, n) for n in ("ask", "_p", "_server_qid")):
        missing.append("src.jev")
    if missing:
        return missing
    agent._fc_tool_universe = True

    def servers_of(user):
        """{"mcp:<server>": {tool names}} for the servers the person has on:
        the grouping Jev is asked about (agent._jev_tool_groups)."""
        registry = agent.registry_for(user)
        browser = next((e["server"] for e in registry.values() if e["server"].get("needs_browser")), None)
        out = {}
        for t in agent.mcp_tools_for(user):
            name = agent._tool_name(t)
            entry = registry.get(name)
            server = entry["server"] if entry else browser
            if server is None:
                continue
            out.setdefault("mcp:" + (server.get("name") or "mcp"), set()).add(name)
        return out

    ping_prefix = getattr(agent, "PING_PREFIX", None)

    def typed(m):
        """A message the person typed: a user message that was sent (it has a
        ts, which an image a tool returned doesn't), not a scheduled task's or
        one of the agent's own check-ups."""
        if not isinstance(m, dict) or m.get("role") != "user" or not m.get("ts"):
            return False
        if m.get("auto") or m.get("auto_kind"):
            return False
        return not (ping_prefix and str(m.get("content") or "").startswith(ping_prefix))

    def applies(sess):
        """Whether this conversation's tool list is Jev's to narrow: the main
        conversation (not a sub-agent's), with Jev on."""
        if getattr(sess, "depth", 0):
            return False
        return enabled() and bool(jev.api_key())

    # A new conversation starts with nothing decided.
    reset = agent.reset if hasattr(agent, "reset") else None
    if callable(reset):
        @functools.wraps(reset)
        def _reset(*a, **k):
            out = reset(*a, **k)
            try:
                sess = agent._sess()
                if not getattr(sess, "depth", 0) and not k.get("subagent"):
                    _forget(sess)
            except Exception:                            # noqa: BLE001
                pass
            return out
        agent.reset = _reset

    # Which turns are the person's own typed messages (the only ones that
    # decide or grow the set).
    stream = agent.agent_stream

    @functools.wraps(stream)
    def agent_stream(*args, **kwargs):
        user_input = kwargs.get("user_input", args[0] if args else None)
        sess = agent._sess()
        owner = user_input is not None
        if owner:
            sess.fc_tu_chat = not kwargs.get("ping") and not getattr(sess, "depth", 0)
        try:
            yield from stream(*args, **kwargs)
        finally:
            if owner:
                sess.fc_tu_chat = False
    agent.agent_stream = agent_stream

    # Jev's answer for each server, kept for the route that's being made.
    ask = jev.ask

    @functools.wraps(ask)
    def jev_ask(state, questions, *a, **k):
        answers = ask(state, questions, *a, **k)
        if isinstance(questions, dict) and "tag" in questions and "style" in questions:
            try:
                agent._sess().fc_tu_answers = answers
            except Exception:                            # noqa: BLE001
                pass
        return answers
    jev.ask = jev_ask

    route = agent._jev_route

    def _jev_route(user_input, sess):
        if not getattr(sess, "fc_tu_chat", False) or not applies(sess):
            return route(user_input, sess)
        state = _read(sess)
        # A new chat: nothing the person typed yet (a scheduled task may have
        # run first; those run on the flex tier, a cache of their own).
        first = not any(typed(m) for m in sess.messages[1:])
        if state is None and not first:
            return route(user_input, sess)       # a long conversation from before: everything
        sess.fc_tu_answers = None
        routed = route(user_input, sess)
        sess.fc_tu_added = []
        sess.fc_tu_first = False
        if routed is None:                       # Jev didn't answer: decide on the next one
            if first:
                _write(sess, {"pending": True})
            return routed
        r = routed[0]
        user = agent._tools_user()
        try:
            every = servers_of(user)
        except Exception:                        # noqa: BLE001 — nothing narrowed when unsure
            return routed
        candidates = set(every)
        if first or (state or {}).get("pending"):
            if getattr(r, "local", False):       # a greeting: wait for one that says something
                _write(sess, {"pending": True})
                return routed
            answers = getattr(sess, "fc_tu_answers", None) or {}
            p = {}
            for gid in candidates:
                try:
                    p[gid] = jev._p(answers, jev._server_qid(gid))
                except Exception:                # noqa: BLE001
                    p[gid] = None
            chosen = set(getattr(r, "servers", None) or {})
            kept = {g for g in candidates if g in chosen or p[g] is None or p[g] >= FIRST_THRESHOLD}
            dropped = sorted(candidates - kept)
            _write(sess, {"servers": sorted(kept), "dropped": dropped, "at": int(time.time()),
                          "p": {g: (None if v is None else round(v, 2)) for g, v in p.items()}})
            sess.fc_tu_first = True
            log(f"tool universe: first message kept {sorted(kept)}, left out {dropped}")
            return routed
        kept = set(state["servers"])
        # Only a server recorded as left out can join: one the person switched on
        # after the first message was never left out.
        add = sorted((set(getattr(r, "servers", None) or {}) & candidates) & set(state.get("dropped") or ()))
        if add:
            _write(sess, {**state, "servers": sorted(kept | set(add)),
                          "dropped": [g for g in state.get("dropped", []) if g not in add]})
            sess.fc_tu_added = add
            log(f"tool universe: Jev added {add} (one cache rewrite)")
        return routed
    agent._jev_route = _jev_route

    # The agent asked for a group it doesn't carry: it joins for good.
    load = agent._load_tools

    def _load_tools(args_dict):
        sess = agent._sess()
        before = set(getattr(sess, "turn_withheld", None) or {})
        out = load(args_dict)
        try:
            state = _read(sess) if applies(sess) else None
            if state and state.get("servers") is not None:
                got = before - set(getattr(sess, "turn_withheld", None) or {})
                add = sorted(g for g in got if g in (state.get("dropped") or ()))
                if add:
                    _write(sess, {**state, "servers": sorted(set(state["servers"]) | set(add)),
                                  "dropped": [g for g in state.get("dropped", []) if g not in add]})
                    sess.fc_tu_added = list(getattr(sess, "fc_tu_added", None) or []) + add
                    log(f"tool universe: load_tools added {add} (one cache rewrite)")
        except Exception:                        # noqa: BLE001 — the load itself already worked
            pass
        return out
    agent._load_tools = _load_tools

    # The list every request of the conversation sends, less what it left out.
    universe = agent._tool_universe

    def _tool_universe(sess):
        tools = universe(sess)
        try:
            if not applies(sess):
                return tools
            state = _read(sess)
            if not state or state.get("servers") is None:
                return tools
            gone = set(state.get("dropped") or ())
            if not gone:
                return tools
            drop = {name for gid, names in servers_of(agent._tools_user()).items()
                    if gid in gone for name in names}
        except Exception:                        # noqa: BLE001 — everything when unsure
            return tools
        return [t for t in tools if agent._tool_name(t) not in drop] if drop else tools
    agent._tool_universe = _tool_universe

    # What the chat's route panel shows for the turn.
    details = agent._jev_route_details

    def _jev_route_details(*args, **kwargs):
        out = details(*args, **kwargs)
        try:
            sess = args[-1] if args else None
            state = _read(sess) if sess is not None and applies(sess) else None
            if isinstance(out, dict) and state and state.get("servers") is not None:
                left = list(state.get("dropped", []))
                out["universe"] = {"servers": state["servers"], "left_out": left,
                                   "first": bool(getattr(sess, "fc_tu_first", False)),
                                   "added": list(getattr(sess, "fc_tu_added", None) or [])}
        except Exception:                        # noqa: BLE001
            pass
        return out
    agent._jev_route_details = _jev_route_details
    return []


# ── the switches on the left ─────────────────────────────────

def install_ui(app, static_root, current_user, logged_in, log=None):
    """The chat page's switches (GET /api/mcp) report the conversation's list:
    a server Jev left out shows off, with `chat_off`; switching one on adds it.
    Only for the chat page itself (its Referer): Settings and the App Store keep
    showing the saved switches."""
    from urllib.parse import urlsplit
    from flask import request
    log = log or logger.info
    if not static_root:
        return

    def user_now():
        try:
            return current_user()
        except Exception:                    # noqa: BLE001
            return None

    def file_of(user):
        return os.path.join(static_root, user, FILE) if user and os.sep not in user and user not in (".", "..") else None

    def from_chat():
        path = urlsplit(request.headers.get("Referer") or "").path.rstrip("/")
        return path.endswith("/chat")

    def add(user, gid):
        """`gid` was switched on by the person: it's in the chat's list."""
        path = file_of(user)
        state = _load(path) if path else None
        if state and gid in (state.get("dropped") or ()):
            _store(path, {**state, "servers": sorted(set(state["servers"]) | {gid}),
                          "dropped": [g for g in state["dropped"] if g != gid]})
            log(f"tool universe: {gid} switched on in the sidebar (one cache rewrite)")

    def _chat_switches(resp):
        try:
            if resp.status_code != 200 or not resp.is_json or not logged_in():
                return resp
            path, method = request.path.rstrip("/"), request.method
            mcp_list = (path == "/api/mcp" and method == "GET" and not request.args.get("user")) or (
                path.startswith("/api/mcp/") and method == "PATCH")
            if not mcp_list:
                return resp
            user = user_now()
            if method == "PATCH" and (request.get_json(silent=True) or {}).get("enabled") is True:
                add(user, "mcp:" + path[len("/api/mcp/"):])
            if not from_chat():
                return resp
            state = _load(file_of(user)) if file_of(user) else None
            gone = set((state or {}).get("dropped") or ())
            body = resp.get_json()
            if not isinstance(body, dict):
                return resp
            if not gone:
                return resp
            for sv in body.get("servers") or []:
                if isinstance(sv, dict) and sv.get("enabled") is not False and "mcp:" + str(sv.get("name")) in gone:
                    sv["enabled"] = False
                    sv["chat_off"] = True
            resp.set_data(json.dumps(body))
        except Exception:                    # noqa: BLE001 — the page shows the saved switches
            pass
        return resp

    # Flask runs after_request hooks last-registered first: this one runs last,
    # after anything else that rewrites the same list.
    app.after_request_funcs.setdefault(None, []).insert(0, _chat_switches)
