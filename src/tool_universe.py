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
no key every server is sent). FC_TOOL_UNIVERSE=off turns it off.
"""
import json
import os
import threading
import time

import src.jev as jev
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


def forget(sess):
    """The conversation was reset: nothing is decided for the new one."""
    path = _path(sess)
    if path:
        try:
            os.remove(path)
        except OSError:
            pass
    try:
        sess.fc_tu, sess.rare_tools = (None, None), False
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


# ── a host's own part ────────────────────────────────────────

class Host:
    """What a host adds to the choice (Talon: its connected apps, the Video app)."""

    def allows(self, sess):
        """Whether this conversation's list is Jev's to narrow."""
        return True

    def servers(self, user, servers, choosing):
        """The [(group, what it's for)] Jev is asked about."""
        return servers

    def settled(self, user, route, every):
        """After Jev's answer: what else goes with what it chose."""

    def needs(self, gids):
        """The groups these can't do without."""
        return set()

    def drops(self, gone):
        """Tool names that go with the servers left out."""
        return set()

    def left(self, left):
        return left


host = Host()


# ── the choice, made with the route (agent._jev_route) ───────

def _agent():
    import src.agent as agent
    return agent


def servers_of(user):
    """{"mcp:<server>": {tool names}} for the servers the person has on: the
    grouping Jev is asked about (agent._jev_tool_groups)."""
    agent = _agent()
    registry = agent.registry_for(user)
    browser = next((e["server"] for e in registry.values() if e["server"].get("needs_browser")), None)
    out = {}
    for t in agent.mcp_tools_for(user):
        name = agent._tool_name(t)
        entry = registry.get(name)
        server = entry["server"] if entry else browser
        if server is not None:
            out.setdefault("mcp:" + (server.get("name") or "mcp"), set()).add(name)
    return out


def _typed(m):
    """A message the person typed: a user message that was sent (it has a ts,
    which an image a tool returned doesn't), not a scheduled task's or one of
    the agent's own check-ups."""
    return bool(isinstance(m, dict) and m.get("role") == "user" and m.get("ts") and not m.get("auto")
                and not m.get("auto_kind") and not str(m.get("content") or "").startswith(_agent().PING_PREFIX))


def applies(sess):
    """Whether this conversation's tool list is Jev's to narrow: the main
    conversation (not a sub-agent's), with Jev on."""
    return not getattr(sess, "depth", 0) and enabled() and jev.enabled() and host.allows(sess)


def _first(sess):
    """Nothing the person typed yet (a scheduled task may have run first)."""
    return not any(_typed(m) for m in sess.messages[1:])


def choosing(sess):
    """Whether this typed message decides or adds to the set. Not in a long
    conversation from before there was one: that carries everything."""
    return applies(sess) and (_read(sess) is not None or _first(sess))


def settle(sess, route):
    """Record what Jev's `route` for a typed message decides or adds (None: no
    answer, so the next message decides)."""
    state, first = _read(sess), _first(sess)
    sess.fc_tu_added, sess.fc_tu_first = [], False
    if route is None:
        if first:
            _write(sess, {"pending": True})
        return
    user = _agent()._tools_user()
    every = servers_of(user)
    candidates = set(every) | set(route.chances)
    chosen = route.servers
    if first or (state or {}).get("pending"):
        if route.local:                          # a greeting: wait for one that says something
            _write(sess, {"pending": True})
            return
        p = {gid: route.chances.get(gid) for gid in candidates}
        host.settled(user, route, every)
        kept = {g for g in candidates if g in chosen or p[g] is None or p[g] >= FIRST_THRESHOLD}
        kept |= host.needs(kept) & candidates
        dropped = sorted(candidates - kept)
        _write(sess, {"servers": sorted(kept), "dropped": dropped, "at": int(time.time()),
                      "p": {g: (None if v is None else round(v, 2)) for g, v in p.items()}})
        sess.fc_tu_first = True
        logger.info("Tool universe: first message kept %s, left out %s", sorted(kept), dropped)
        return
    host.settled(user, route, every)
    # Only a server recorded as left out can join: one the person switched on
    # after the first message was never left out.
    add = set(chosen) & candidates & set(state.get("dropped") or ())
    if add:
        join(sess, add | host.needs(add), "Jev added")


def join(sess, gids, why):
    """Groups left out of the conversation that it carries from now on."""
    state = _read(sess) if applies(sess) else None
    add = sorted(g for g in gids if g in ((state or {}).get("dropped") or ()))
    if not add:
        return
    _write(sess, {**state, "servers": sorted(set(state["servers"]) | set(add)),
                  "dropped": [g for g in state["dropped"] if g not in add]})
    sess.fc_tu_added = list(getattr(sess, "fc_tu_added", None) or []) + add
    logger.info("Tool universe: %s %s (one cache rewrite)", why, add)


def rare_on(sess):
    """Whether this conversation has asked for the rarely used tools (agent.RARE_TOOLS)."""
    return bool(getattr(sess, "rare_tools", False) or (_read(sess) or {}).get("rare"))


def rare_for_good(sess):
    sess.rare_tools = True
    state = _read(sess)
    if state and not state.get("pending"):
        _write(sess, {**state, "rare": True})


def narrow(sess, tools):
    """The list every request of the conversation sends, less what it left out."""
    try:
        state = _read(sess) if applies(sess) else None
        gone = set((state or {}).get("dropped") or ())
        if not gone or state.get("servers") is None:
            return tools
        drop = {name for gid, names in servers_of(_agent()._tools_user()).items() if gid in gone for name in names}
        drop |= host.drops(gone)
    except Exception:                            # noqa: BLE001: everything when unsure
        return tools
    return [t for t in tools if _agent()._tool_name(t) not in drop] if drop else tools


def shown(sess):
    """{"universe": …} for the chat's route panel, or {}."""
    state = _read(sess) if applies(sess) else None
    if not state or state.get("servers") is None:
        return {}
    return {"universe": {"servers": state["servers"], "left_out": host.left(list(state.get("dropped") or [])),
                         "first": bool(getattr(sess, "fc_tu_first", False)),
                         "added": list(getattr(sess, "fc_tu_added", None) or [])}}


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
