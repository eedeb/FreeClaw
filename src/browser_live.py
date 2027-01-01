"""The agent's browser, live, for the Browser app to show.

Each FreeClaw user's browser child (src/browser_server.py) sends what it's
doing up the stdio pipe as notifications — screencast frames, where its cursor
is going, which page it's on — and src/mcp_client.py hands them here. This
module keeps the latest of each per user and lets the Browser app's stream
(Flask/main.py: /api/browser/agent/stream) wait for the next.

Frames are only sent while somebody is watching: a viewer holds a *lease*
(`watch`), which this renews on the child every few seconds and lets lapse when
the viewer goes. A viewer can be open before the agent has started browsing;
the child says hello when it starts, and is put under watch then, so the
person sees the first page load rather than joining part way.

The person can also take the wheel (`take` / `release`): their Browser app
holds a control lease the same way, what they do is forwarded (`send_input`),
and the agent's tool calls wait until they hand it back. When they do, the
child dumps its logins and they're filed in the user's profile here.

Nothing here touches playwright, so it's cheap to import from Flask and holds
no browser state of its own: when the child goes, so does its feed.

What goes down to a child goes through its _Outbox: queued under _lock,
written by a thread of the outbox's own, never by the caller. A write to the
child's stdin blocks once the pipe is full (the child busy loading a page,
say), and it used to happen with _lock held: every request that touched this
module (the person's next keystrokes, the status and control polls, and the
thread passing the child's frames up, for every user) waited behind it, each
on a thread of its own, and the child, its frames not being read, stopped
reading its input. The threads piled up until none could be made
(2026-11-10, "can't start new thread", the Browser app hung).
"""

import collections
import math
import threading
import time

# What a viewer's lease asks of the child, and how often it's renewed. The
# child stops sending frames once a lease runs out unrenewed, so a FreeClaw
# that stopped (or a viewer that closed) costs at most this long of frames.
LEASE = 15.0
RENEW_EVERY = 5.0

# A viewer counts as watching for this long after it last asked.
VIEWER_TIMEOUT = 12.0

# Control works the same way: the Browser app renews it while the person has
# the wheel, and a closed tab hands the browser back within this long.
CONTROL_LEASE = 20.0
# The lease while the Browser app says the person has stepped away from it
# with control (its tab hidden, the phone on another app). A browser stops a
# hidden page's timers, on a phone at once, so the 20-second lease lapsed
# while they fetched a password or a sign-in code, and the agent took its
# browser back in the middle of their login. Long enough for that trip; a
# tab that is closed still hands back at once (it says so as it goes).
AWAY_LEASE = 180.0
# How long `release` waits for the child to save the logins and say so.
RELEASE_WAIT = 35.0

# The live items a slow viewer can still catch up on. Frames are only ever
# shown newest-first, so these are mostly cursor moves.
BACKLOG = 64

# At most this many messages wait for one child; past it, input is refused
# (a child that far behind isn't reading). Mouse moves don't pile up: a move
# behind another move replaces it, and a scroll behind a scroll adds to it.
OUTBOX_MAX = 500
INPUT = "notifications/freeclaw/input"

_lock = threading.Lock()
_feeds = {}                       # FreeClaw user -> _Feed
_outboxes = {}                    # child -> _Outbox


def _dy(params):
    try:
        dy = float(params.get("dy") or 0)
    except (TypeError, ValueError):
        return 0.0
    return dy if math.isfinite(dy) else 0.0


class _Outbox:
    """Messages for one child, in order, written by a thread of its own."""

    def __init__(self, proc):
        self.proc = proc
        self.items = collections.deque()
        self.cond = threading.Condition(threading.Lock())
        self.closed = False
        threading.Thread(target=self._run, daemon=True, name="browser-live-out").start()

    def put(self, method, params):
        """Queue one message; False if the child is gone or too far behind."""
        with self.cond:
            if self.closed:
                return False
            last = self.items[-1] if self.items else None
            kind = params.get("kind") if method == INPUT and isinstance(params, dict) else None
            behind = last[1].get("kind") if last is not None and last[0] == INPUT else None
            if kind == "move" and behind == "move":
                self.items[-1] = (method, params)
            elif kind == "scroll" and behind == "scroll":
                # Wheel ticks waiting behind each other go as one scroll.
                self.items[-1] = (method, {**last[1], "dy": _dy(last[1]) + _dy(params)})
            elif len(self.items) >= OUTBOX_MAX:
                return False
            else:
                self.items.append((method, params))
            self.cond.notify()
            return True

    def close(self):
        with self.cond:
            self.closed = True
            self.items.clear()
            self.cond.notify()

    def backlog(self):
        with self.cond:
            return len(self.items)

    def _run(self):
        while True:
            with self.cond:
                while not self.items and not self.closed:
                    self.cond.wait(30)
                    alive = getattr(self.proc, "alive", None)
                    if not self.items and callable(alive) and not alive():
                        self.closed = True
                if self.closed:
                    return
                method, params = self.items.popleft()
            if not self.proc.notify(method, params):
                self.close()
                return


def _outbox(proc):
    """Called with _lock held."""
    box = _outboxes.get(proc)
    if box is None or box.closed:
        box = _outboxes[proc] = _Outbox(proc)
    return box


def _drop_outbox(proc):
    """Called with _lock held."""
    box = _outboxes.pop(proc, None)
    if box is not None:
        box.close()


class _Feed:
    def __init__(self):
        self.proc = None              # the child sending it; None once gone
        self.seq = 0
        self.items = collections.deque(maxlen=BACKLOG)   # (seq, kind, payload)
        self.frame = None             # newest frame, for a viewer joining now
        self.meta = {}                # url, title, action, busy
        self.viewers = 0.0            # when a viewer last asked (monotonic)
        self.lease_sent = 0.0
        self.ready = threading.Condition(_lock)
        # The person driving it: what the child last said, and when control
        # was last asked for (the child's answer is a moment behind).
        self.control = {"held": False}
        self.asked = 0.0
        self.handbacks = 0
        # The viewer sends its inputs without waiting for the last request to
        # finish, numbered; they're forwarded in that order (send_input).
        self.in_stream = None
        self.in_next = 0


def _feed(user):
    feed = _feeds.get(user)
    if feed is None:
        feed = _feeds[user] = _Feed()
    return feed


def _add(feed, kind, payload):
    feed.seq += 1
    feed.items.append((feed.seq, kind, payload))
    feed.ready.notify_all()


def _watching(feed):
    return time.monotonic() - feed.viewers < VIEWER_TIMEOUT


def _send_lease(feed):
    """Called with _lock held; queued, never written here (_Outbox)."""
    proc = feed.proc
    if proc is None:
        return
    feed.lease_sent = time.monotonic()
    _outbox(proc).put("notifications/freeclaw/watch", {"seconds": LEASE})


# ── what mcp_client calls ────────────────────────────────────

def publish(user, proc, kind, params):
    """One notification from `user`'s browser child."""
    with _lock:
        feed = _feed(user)
        if feed.proc is not proc:
            # A new child for this user (the last one was dropped after a
            # login was saved, or crashed): what it shows starts fresh.
            if feed.proc is not None:
                _drop_outbox(feed.proc)
            feed.proc = proc
            feed.frame = None
            feed.meta = {}
            feed.lease_sent = 0.0
            feed.control = {"held": False}
        if kind == "control" and not params.get("held"):
            # Handed back. Filed outside the lock: it's file I/O, and the
            # Browser app waiting in release() wants the result, not a stall.
            _lock.release()
            try:
                result = _file_logins(user, params)
            finally:
                _lock.acquire()
            feed.control = result
            feed.asked = 0.0
            feed.handbacks += 1
            _add(feed, "control", dict(result))
        elif kind == "logins":
            # The agent's browser cleared a site's bot check by itself; its jar
            # is saved the way a hand-back's is.
            _lock.release()
            try:
                _file_logins(user, params)
            finally:
                _lock.acquire()
        elif kind == "control" and "stuck" in params:
            # A site's human check has kept the person out a while ("" once
            # it's gone): for the window's offer to clear it, not the state.
            _add(feed, "control", {"held": True, "stuck": str(params.get("stuck") or "")[:100]})
        elif kind == "control":
            feed.control = {"held": True, "error": str(params.get("error") or "")}
            # Said once, to whoever is watching: not part of the state.
            _add(feed, "control", {**feed.control, "notice": str(params.get("notice") or "")})
        if kind == "frame":
            data = params.get("data")
            if isinstance(data, str) and data:
                feed.frame = data
                _add(feed, "frame", data)
        elif kind == "cursor":
            _add(feed, "cursor", {k: params.get(k) for k in ("x", "y", "kind", "ms")})
        elif kind == "fields":
            # Where the field they're in, the sign-in form and a check are.
            _add(feed, "fields", {k: params.get(k) for k in ("focus", "form", "check")})
        elif kind == "live":
            meta = {k: params[k] for k in ("url", "title", "action", "busy") if k in params}
            feed.meta.update(meta)
            _add(feed, "live", dict(feed.meta))
        if _watching(feed) and time.monotonic() - feed.lease_sent > RENEW_EVERY:
            # Covers a child that has just started under an open viewer: its
            # hello is the first chance to put it under watch.
            _send_lease(feed)


def gone(user, proc):
    """`user`'s browser child exited."""
    with _lock:
        feed = _feeds.get(user)
        if feed is None or feed.proc is not proc:
            return
        _drop_outbox(proc)
        feed.proc = None
        feed.frame = None
        feed.meta = {}
        if feed.control.get("held") or feed.asked:
            feed.handbacks += 1               # nobody is left to hand it back
        feed.control = {"held": False}
        feed.asked = 0.0
        _add(feed, "gone", {})


# ── what Flask calls ─────────────────────────────────────────

def watch(user):
    """A viewer is open on `user`'s agent browser. Call every few seconds for
    as long as it stays open."""
    with _lock:
        feed = _feed(user)
        feed.viewers = time.monotonic()
        if feed.proc is not None and time.monotonic() - feed.lease_sent > RENEW_EVERY:
            _send_lease(feed)


def status(user):
    """{live, url, title, action, busy} — whether `user`'s agent has a browser
    open, and what it's on."""
    with _lock:
        feed = _feeds.get(user)
        if feed is None or feed.proc is None:
            return {"live": False}
        return {"live": True, **feed.meta, "control": _holding(feed)}


def snapshot(user):
    """(seq, frame, meta, live) for a viewer starting now."""
    with _lock:
        feed = _feed(user)
        return feed.seq, feed.frame, dict(feed.meta), feed.proc is not None


def wait(user, after, timeout):
    """(seq, items) — everything published after `after`, waiting up to
    `timeout` seconds for something. Of the frames, only the newest is
    returned: a viewer that fell behind skips to now rather than replaying."""
    with _lock:
        feed = _feed(user)
        feed.ready.wait_for(lambda: feed.seq != after, timeout)
        items = [item for item in feed.items if item[0] > after]
        seq = feed.seq
    newest_frame = max((s for s, kind, _ in items if kind == "frame"), default=None)
    return seq, [(kind, payload) for s, kind, payload in items
                 if kind != "frame" or s == newest_frame]


# ── the person taking control ────────────────────────────────

def _holding(feed):
    return feed.proc is not None and bool(
        feed.control.get("held") or time.monotonic() - feed.asked < CONTROL_LEASE)


def _file_logins(user, params):
    """What a hand-back left: the child's dump of its logins, made `user`'s
    saved logins. {held, saved, url, error}."""
    import src.browser_handoff as browser_handoff
    import src.browser_profiles as browser_profiles

    result = {"held": False, "saved": False, "url": str(params.get("url") or ""),
              "error": str(params.get("error") or "")}
    if not params.get("state_file"):
        return result
    state, problem = browser_handoff.read_state_file(params.get("state_file"))
    if problem:
        result["error"] = "Couldn't read the logins from this session."
    elif params.get("renewed"):
        result["saved"] = browser_profiles.renew(user, state.get("cookies"))
    elif browser_profiles.write_state(user, state):
        result["saved"] = True
    else:
        result["error"] = "Couldn't save the logins from this session."
    return result


def take(user, away=False):
    """The person takes (or keeps) control of `user`'s agent browser. Call
    every few seconds for as long as they have it. False if there's no
    browser to take. `away`: their Browser app is about to stop being able to
    call (see AWAY_LEASE), so this one has to last."""
    with _lock:
        feed = _feeds.get(user)
        if feed is None or feed.proc is None:
            return False
        now = time.monotonic()
        seconds = AWAY_LEASE if away else CONTROL_LEASE
        # _holding measures CONTROL_LEASE from `asked`: put it that far ahead.
        feed.asked = now + (seconds - CONTROL_LEASE)
        feed.viewers = now
        _outbox(feed.proc).put("notifications/freeclaw/control", {"seconds": seconds})
        _send_lease(feed)
        return True


def holding(user):
    """Whether the person has control of `user`'s agent browser."""
    with _lock:
        feed = _feeds.get(user)
        return feed is not None and _holding(feed)


# A numbered batch waits at most this long for the ones before it, which may
# still be on their way (or lost: then it goes anyway).
ORDER_WAIT = 1.0


def send_input(user, commands, stream=None, seq=None):
    """Forward what the person did, in order. False if they don't have
    control (any more).

    `stream` and `seq`: the viewer numbers its requests (seq from 0, per page
    load `stream`) so it can send the next before the last is answered; a
    request handled ahead of an earlier one waits for it here."""
    with _lock:
        feed = _feeds.get(user)
        if feed is None or not _holding(feed):
            return False
        if stream is not None and isinstance(seq, int):
            if feed.in_stream != stream:
                feed.in_stream, feed.in_next = stream, 0
            deadline = time.monotonic() + ORDER_WAIT
            while feed.in_stream == stream and seq > feed.in_next:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                feed.ready.wait(left)
            if feed.in_stream == stream:
                feed.in_next = max(feed.in_next, seq + 1)
            feed.ready.notify_all()
            if not _holding(feed) or feed.proc is None:
                return False
        box = _outbox(feed.proc)
        for command in commands:
            if not box.put(INPUT, command):
                return False
        return True


def release(user, timeout=RELEASE_WAIT):
    """Hand `user`'s agent browser back, and wait for its logins to be saved.
    The hand-back's {held, saved, url, error}, or None if it wasn't held or
    didn't answer in time."""
    with _lock:
        feed = _feeds.get(user)
        if feed is None or not _holding(feed):
            return None
        before = feed.handbacks
        feed.asked = 0.0
        _outbox(feed.proc).put("notifications/freeclaw/control", {"seconds": 0})
        if not feed.ready.wait_for(lambda: feed.handbacks != before, timeout):
            return None
        return dict(feed.control)
