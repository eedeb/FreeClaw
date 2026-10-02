"""The browser the human drives, so the agent can reach sites behind a login.

FreeClaw runs headless on a machine the user may never see the screen of — a
VPS, or a container on their Mac. The agent's browser therefore has no way to
show a login form to anybody, and any site requiring sign-in is simply a wall.

This module puts a second, *separate* Chromium behind FreeClaw's web UI. The
user opens /browser?user=…, sees the page rendered as a stream of screenshots,
clicks and types into it, and signs in. On "Done", the context's cookies and
localStorage are written to that user's storage_state (src/browser_profiles.py)
and the browser closes. The agent's next tool call spawns an MCP child that
loads them (src/browser_mcp_shim.py).

Two decisions worth knowing about:

**A screencast, not a remote desktop.** The obvious build is Xvfb + x11vnc +
noVNC, which is an unauthenticated remote desktop that must never be allowed
near a public interface. Instead Chromium's own CDP screencast hands this
thread a JPEG whenever the page actually repaints, and Flask streams those out
behind the same session check as every other route, on the port FreeClaw
already listens on — no second service, no new dependency. A page that isn't
changing sends nothing, which is what a screenshot polled on a timer couldn't
do: that paid a capture and a download several times a second to show the
same login form. Screenshots remain as the fallback if the screencast can't be
started.

**Headful under Xvfb.** Google and Microsoft sign-in refuse browsers they can
tell are automated, and that's the exact thing this feature exists to do. A
real (non-headless) Chromium on a virtual display gets past that where
`headless=True` does not. Where Xvfb isn't installed we fall back to headless
rather than failing outright — most sites are fine with it — and `status()`
says so, because "the password was right and it still wouldn't log in" is a
miserable thing to debug without the hint.

Playwright's **sync** API is used deliberately. Each session owns one thread,
that thread owns the browser, and Flask talks to it through a queue — so no
part of Flask ever touches a playwright object, which is what would otherwise
make this a threading problem. The sync API refuses to run inside a live
asyncio loop, and a plain worker thread has none.
"""

import base64
import os
import json
import queue
from urllib.parse import urlsplit
import shutil
import subprocess
import sys
import threading
import time

import src.browser_handoff as browser_handoff
import src.browser_profiles as profiles
from src.browser_mcp_shim import (OFFSCREEN_ANIMATION_PAUSE_JS, VIEWPORT, context_kwargs,
                                  launch_kwargs)
from src.logging_setup import get_logger

logger = get_logger(__name__)

# Sync playwright only delivers events — screencast frames included — while
# this thread is inside a playwright call, so the worker idles in a short
# `wait_for_timeout` rather than blocking on its queue. Also the most a
# queued click waits before it's applied.
PUMP_INTERVAL = 0.03
# Chromium sends the next screencast frame only once the last is acked, so the
# ack is the frame-rate cap: a spinner or a video would otherwise be encoded,
# decoded and shipped at the compositor's 60fps.
MIN_FRAME_GAP = 1 / 20
# How often the url/title in the status bar are refreshed. title() is a round
# trip to the renderer, so it isn't asked on every pump.
META_INTERVAL = 0.5

# Screenshot fallback, for a browser the screencast couldn't be started on.
# Fast enough that typing feels attached to the page, slow enough that an idle
# session isn't screenshotting a browser 30 times a second for no reason.
FRAME_INTERVAL = 0.35
# A command (click/type) makes the page change, so grab a frame promptly after
# one instead of waiting out the full interval.
POST_COMMAND_DELAY = 0.12
# The idle pump when a host caps the frame rate (FC_TAKEOVER_FPS). Several
# sign-in browsers share one Python process there, and at a frame a second
# there is nothing for a 30ms pump to catch that 80ms would miss — it still
# keeps the site-budget route handler flowing, which only runs while this
# thread is inside a playwright call.
CAPPED_PUMP_INTERVAL = 0.08

# Signing in involves reading email for a code, finding a phone, giving up and
# starting again. This is generous on purpose; the ceiling below is the real
# stop. Measured from the last thing the user did, not from the start.
IDLE_TIMEOUT = 15 * 60
# Nothing holds a browser open longer than this, however active it looks.
MAX_SESSION = 60 * 60
# How often a live session checkpoints its logins to disk. Every orderly exit
# saves, but a hard kill — a reboot, the OOM killer, `kill -9` — reaches none
# of those paths, and storage_state is written whole rather than merged, so
# without this a crash costs the whole sign-in. This bounds that loss instead.
AUTOSAVE_INTERVAL = int(os.environ.get("FC_TAKEOVER_AUTOSAVE_SECONDS", "60"))
# Total time shutdown_all will wait for every open browser to save, shared
# between them. Comfortably inside systemd's default 90s stop timeout.
SHUTDOWN_GRACE = int(os.environ.get("FC_TAKEOVER_SHUTDOWN_GRACE", "45"))

# JPEG rather than PNG: a screenshot of a text-heavy page is several hundred KB
# as PNG and a tenth of that as JPEG, and this is re-sent a few times a second.
FRAME_QUALITY = 60


def _frame_scale():
    """How large the frames sent to the page are, relative to the viewport.

    The page lays out and renders at full size whatever this is — the site sees
    an ordinary 1280x800 browser — and only the picture sent to the person is
    scaled, by Chromium before it encodes the JPEG; their browser scales it
    back up onto the canvas, and clicks map through the viewport, not the frame.
    Measured on walmart.com while scrolling: frames averaged 59KB at 1.0 and
    21KB at 0.5, which is the difference that matters on a phone connection.
    Softer text is the cost, so 1.0 (unchanged) unless FC_TAKEOVER_FRAME_SCALE
    says otherwise; clamped to 0.25-1."""
    try:
        scale = float((os.environ.get("FC_TAKEOVER_FRAME_SCALE") or "1").strip())
    except ValueError:
        return 1.0
    return min(max(scale, 0.25), 1.0)

# The virtual display we start when there isn't one. :99 by convention.
XVFB_DISPLAY = ":99"

_sessions = {}                    # FreeClaw user -> TakeoverSession
# Held only long enough to read or swap an entry — never across a blocking
# wait, because every request that touches a browser needs it (see start()).
_registry_lock = threading.Lock()
# Serialises start() against itself, which is the slow part: tearing an old
# session down and launching a Chromium. Separate from _registry_lock so a
# start in progress doesn't stall the frame and status polls.
_start_lock = threading.Lock()

_xvfb_proc = None
_xvfb_lock = threading.Lock()


# ── virtual display ──────────────────────────────────────────

def ensure_display():
    """Make a display available for a headful browser. Returns (ok, note).

    `ok` False means callers should launch headless and tell the user why.
    """
    if sys.platform == "darwin":
        # macOS has a real window server, and the menu bar app runs in the
        # user's own GUI session — so a headful browser has somewhere to draw.
        return True, ""
    if sys.platform == "win32":
        # Same reasoning as macOS, and the reason windows/tray.py is a tray app
        # rather than a Windows service: a service runs in session 0, which has
        # no desktop, while the tray runs in the interactive session the user is
        # signed into. So a headful Chromium has a real desktop to draw on and
        # there is no virtual display to arrange.
        #
        # Before this branch existed Windows fell through to the Linux path,
        # found no Xvfb — there is no such thing on Windows — and launched the
        # sign-in browser headless while advising the user to run
        # `sudo apt-get install xvfb`. Headless is the one mode this flow
        # cannot use: refusing automated browsers is exactly what Google and
        # Microsoft sign-in do.
        return True, ""
    if (os.environ.get("DISPLAY") or "").strip():
        return True, ""
    if not shutil.which("Xvfb"):
        # install.sh, update.sh and the container image all install this now,
        # so reaching here means an install that predates that and hasn't been
        # updated, or a distro whose package manager none of them knew — hence
        # both the update and the manual command.
        return False, (
            "Xvfb isn't installed, so the sign-in browser is running headless. "
            "Most sites are fine with that, but Google and Microsoft sign-in "
            "will refuse it. Run ./update.sh, or install it yourself with:  "
            "sudo apt-get install -y xvfb"
        )

    global _xvfb_proc
    with _xvfb_lock:
        if _xvfb_proc is not None and _xvfb_proc.poll() is None:
            os.environ["DISPLAY"] = XVFB_DISPLAY
            return True, ""
        try:
            _xvfb_proc = subprocess.Popen(
                ["Xvfb", XVFB_DISPLAY, "-screen", "0",
                 f"{VIEWPORT['width']}x{VIEWPORT['height']}x24", "-nolisten", "tcp"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except OSError as e:
            logger.exception("Couldn't start Xvfb")
            return False, f"Couldn't start the virtual display ({e}); running headless."
        # Xvfb takes a moment to create the socket, and a browser that launches
        # into a display that isn't listening yet fails with a confusing error.
        for _ in range(50):
            if _xvfb_proc.poll() is not None:
                return False, "The virtual display exited immediately; running headless."
            if os.path.exists(f"/tmp/.X11-unix/X{XVFB_DISPLAY.lstrip(':')}"):
                break
            time.sleep(0.1)
        os.environ["DISPLAY"] = XVFB_DISPLAY
        logger.info("Started Xvfb on %s for the sign-in browser", XVFB_DISPLAY)
        return True, ""


# ── one user's sign-in browser ───────────────────────────────

class TakeoverSession:
    """A headful browser owned by one worker thread, driven through a queue."""

    def __init__(self, user, url, cookies=None):
        self.user = user
        self.start_url = url
        self._start_cookies = cookies
        # Opened on a page the agent handed over (src/browser_handoff.py), so
        # a save also records where the user left it, for the agent to resume.
        self.handoff = cookies is not None
        self.started_at = time.time()
        self.touched_at = time.time()
        self._checkpointed_at = time.time()
        self._orphaned = False        # its profile was deleted under it

        self._policy = _policy()
        # A host's FC_TAKEOVER_FPS caps both ways a frame can arrive: the
        # screencast (by spacing out acks) and the screenshot fallback.
        fps = self._policy["fps"]
        self._frame_gap = (1.0 / fps) if fps else MIN_FRAME_GAP
        self._shot_interval = (1.0 / fps) if fps else FRAME_INTERVAL
        self._pump_interval = CAPPED_PUMP_INTERVAL if fps else PUMP_INTERVAL
        # Sites this session has been to. The one they asked for is allowed by
        # definition; the budget is what stops "sign in" turning into "browse".
        self._sites = set()
        self._blocked = 0
        self._commands = queue.Queue()
        self._frame = None            # latest JPEG bytes
        self._frame_seq = 0           # bumped per frame, so a stream can wait for the next
        self._meta = {"url": "", "title": ""}
        self._state_lock = threading.Lock()
        self._frame_ready = threading.Condition(self._state_lock)

        # Screencast state, touched only by the worker thread.
        self._cast_ok = True          # False once it's failed; screenshots from then on
        self._cast_page = None        # the page being cast
        self._cdp = None              # its CDP session
        self._pending_ack = None      # (cdp, sessionId) of the frame not yet acked
        self._last_ack_at = 0.0
        self._held_frame = None       # painted before the first page committed
        self._published_at = 0.0      # when the last frame, of either kind, went out

        self.status = "starting"      # starting | running | saving | closed | error
        self.error = ""
        self.note = ""                # e.g. the headless warning
        self.saved = False

        # A navigation blocks this session's worker thread until the page
        # loads, and no frame is captured while it does — so the UI shows a
        # frozen screenshot of the page being *left*, with nothing to say why.
        # These are what status() reports so it can say "Loading…" instead, and
        # name a load that failed rather than looking identical to one that is
        # merely slow.
        self.navigating = False
        self.nav_error = ""

        self._done = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name=f"takeover-{user}", daemon=True)
        self._thread.start()

    # ── what Flask calls ──

    def touch(self):
        self.touched_at = time.time()

    def send(self, command):
        """Queue one input command. Cheap and non-blocking: the worker applies
        it when it gets there, which keeps a slow page from blocking the HTTP
        request that delivered the click."""
        self.touch()
        self._commands.put(command)

    def frame(self):
        with self._state_lock:
            return self._frame

    def wait_frame(self, after_seq, timeout):
        """(seq, frame) for the first frame newer than `after_seq`, blocking up
        to `timeout` seconds for one. On a timeout, or once the session ends,
        returns the current pair as-is — the caller compares `seq` to tell."""
        with self._frame_ready:
            self._frame_ready.wait_for(
                lambda: self._frame_seq != after_seq or not self.alive(), timeout)
            return self._frame_seq, self._frame

    def meta(self):
        with self._state_lock:
            return dict(self._meta)

    def save(self):
        """Write the logins out and keep browsing.

        Separate from `finish` because this is a browser, not a wizard: someone
        signs into one site, saves so the agent has it, and carries on to the
        next. Blocks until the file is on disk — the caller's next move is to
        tell the user it's saved, and saying so early would be a lie the agent
        then acts on."""
        self.touch()
        done = threading.Event()
        self._commands.put({"kind": "save", "done": done})
        done.wait(timeout=30)
        return self.saved

    def request_finish(self):
        """Ask the session to save and shut down, without waiting for it. For
        shutting several down at once, where waiting on each in turn would add
        up past the stop timeout and get the rest killed unsaved."""
        self.touch()
        self._commands.put({"kind": "finish"})

    def wait_closed(self, timeout=30):
        return self._done.wait(timeout=timeout)

    def finish(self):
        """Save and shut down. Blocks, for the same reason as `save`."""
        self.request_finish()
        self._done.wait(timeout=30)
        return self.saved

    def cancel(self):
        """Shut down without saving."""
        self._commands.put({"kind": "cancel"})
        self._done.wait(timeout=15)

    def alive(self):
        return self.status in ("starting", "running", "saving")

    # ── the worker thread ──

    def _run(self):
        from playwright.sync_api import sync_playwright

        headful, note = ensure_display()
        self.note = note
        # The profile directory exists from here on, so _save can tell "not
        # created yet" from "deleted while this browser was open".
        profiles.ensure_dir(self.user)

        playwright = browser = context = None
        try:
            playwright = sync_playwright().start()
            browser = playwright.chromium.launch(**launch_kwargs(headless=not headful))

            # Start from whatever this user is already signed into, so adding a
            # second site doesn't silently drop the first — storage_state is
            # saved whole, not merged, so what we don't load we lose.
            existing = profiles.state_path(self.user)
            state = existing if existing and os.path.exists(existing) else None
            context = browser.new_context(**context_kwargs(browser, state))
            self._install_policy(context)
            context.add_init_script(OFFSCREEN_ANIMATION_PAUSE_JS)
            if self._start_cookies:
                self._add_cookies(context, self._start_cookies)

            page = context.new_page()
            self._active = page
            # An OAuth flow routinely opens a second window; without this the
            # user would be staring at the opener while the real form is on a
            # page they can't see or reach. Registered after `_active` is set,
            # so a popup arriving mid-setup isn't immediately overwritten.
            context.on("page", self._on_new_page)
            self._cast(page)

            # See _wait_until: with the screencast up, navigations return as
            # soon as the response starts, so the user watches the page load.
            self.navigating = True
            try:
                page.goto(self.start_url, wait_until=self._wait_until(), timeout=45000)
            finally:
                self.navigating = False
            self.status = "running"
            if self._held_frame is not None:
                self._publish(self._held_frame)
                self._held_frame = None
            self._loop(context)
        except Exception as e:                    # noqa: BLE001 — reported to the UI
            logger.exception("Sign-in browser failed for %r", self.user)
            self.status = "error"
            self.error = str(e)
        finally:
            # Ordered innermost-out. Each is best-effort: a browser that
            # already died makes close() raise, and that must not stop the
            # driver being stopped or the session being deregistered below.
            for target, method in ((context, "close"), (browser, "close"),
                                   (playwright, "stop")):
                if target is None:
                    continue
                try:
                    getattr(target, method)()
                except Exception:                 # noqa: BLE001 — teardown
                    pass
            if self.status != "error":
                self.status = "closed"
            # Wake any stream waiting on a frame, so it ends now rather than
            # at its next keepalive.
            with self._frame_ready:
                self._frame_ready.notify_all()
            self._done.set()
            with _registry_lock:
                if _sessions.get(self.user) is self:
                    _sessions.pop(self.user, None)

    def _install_policy(self, context):
        """Make the browser behave like a sign-in browser.

        Two routes, both cheap: media never loads, and a navigation to a site
        beyond the budget is refused. Refused rather than silently dropped —
        the person sees a message saying what this browser is for, which is
        more use than a page that mysteriously fails to load."""
        policy = self._policy
        if not policy["block_media"] and not policy["max_sites"]:
            return

        def handler(route, request):
            try:
                if policy["block_media"] and request.resource_type in ("media", "websocket"):
                    route.abort()
                    return
                if policy["max_sites"] and request.is_navigation_request() \
                        and request.frame.parent_frame is None:
                    site = registrable_domain(urlsplit(request.url).hostname or "")
                    if site and site not in self._sites:
                        if len(self._sites) >= policy["max_sites"]:
                            self._blocked += 1
                            self.note = (
                                "This browser is for signing in, not for browsing — "
                                f"it stops after {policy['max_sites']} sites. Save your "
                                "logins and close it, then open it again for another site.")
                            logger.info("Takeover for %r blocked a %s-th site: %s",
                                        self.user, policy["max_sites"] + 1, site)
                            route.abort()
                            return
                        self._sites.add(site)
                route.continue_()
            except Exception:                     # noqa: BLE001 — never break the page
                try:
                    route.continue_()
                except Exception:                 # noqa: BLE001
                    pass

        context.route("**/*", handler)

    def _on_new_page(self, page):
        """Follow popups. The newest page is almost always the one the user
        needs to interact with."""
        self._active = page

    def _current_page(self):
        """The page to screenshot and send input to, skipping any that closed
        under us (an OAuth popup closes itself on success)."""
        page = getattr(self, "_active", None)
        if page is not None:
            try:
                if not page.is_closed():
                    return page
            except Exception:                     # noqa: BLE001
                pass
        # Fall back to the last surviving page in the context.
        try:
            pages = [p for p in page.context.pages if not p.is_closed()] if page else []
        except Exception:                         # noqa: BLE001
            pages = []
        self._active = pages[-1] if pages else None
        return self._active

    def _loop(self, context):
        last_meta = last_shot = 0.0
        # When the user last did something the screencast hasn't answered yet;
        # 0 once it has. Starts armed so a page that never paints still shows.
        nudge_at = time.time()
        while True:
            if self._orphaned:
                return
            now = time.time()
            if (AUTOSAVE_INTERVAL > 0
                    and self.touched_at > self._checkpointed_at
                    and now - self._checkpointed_at > AUTOSAVE_INTERVAL):
                # Only when something has actually happened since the last one,
                # so an idle browser isn't rewriting the same file every minute.
                self._checkpointed_at = now
                # A checkpoint must not be able to end the session: _save marks
                # the session "error" on failure, and alive() treats that as
                # dead, so one bad write would drop a browser the person is
                # still using. Put the state back and let the next one try.
                was_status, was_error, was_saved = self.status, self.error, self.saved
                self._save(context, close=False)
                if self.status == "error":
                    logger.warning("Checkpoint for %r failed (%s); session continues",
                                   self.user, self.error)
                    self.status, self.error, self.saved = was_status, was_error, was_saved

            idle_cap = self._policy["idle_seconds"] or IDLE_TIMEOUT
            max_cap = self._policy["max_seconds"] or MAX_SESSION
            if now - self.touched_at > idle_cap:
                logger.info("Browser for %r idle; saving and closing", self.user)
                self._save(context, close=True)
                return
            if now - self.started_at > max_cap:
                logger.info("Browser for %r hit the time limit; saving", self.user)
                self._save(context, close=True)
                return

            # Follows a popup opening, or closing back to its opener.
            page = self._current_page()
            if self._cast_ok and page is not self._cast_page:
                self._cast(page)

            acted = False
            try:
                command = self._commands.get_nowait()
            except queue.Empty:
                command = None
                self._pump(page)

            if command is not None:
                kind = command.get("kind")
                if kind == "finish":
                    self._save(context, close=True)
                    return
                if kind == "cancel":
                    self.status = "closed"
                    return
                if kind == "save":
                    self._save(context, close=False)
                    # Always set, even when the save failed — the waiter reads
                    # `saved`/`error` for the outcome, and leaving it unset
                    # would hang the request until its timeout instead.
                    command["done"].set()
                    continue
                # Drain anything queued behind it — a burst of keystrokes
                # should replay in order without a frame between each.
                batch = [command]
                while True:
                    try:
                        extra = self._commands.get_nowait()
                    except queue.Empty:
                        break
                    # Anything with its own control flow or a waiter behind it
                    # goes back on the queue for the main loop to handle —
                    # passing a "save" to _apply would silently drop it and
                    # leave its caller blocked until the timeout.
                    if extra.get("kind") in ("finish", "cancel", "save"):
                        self._commands.put(extra)
                        break
                    batch.append(extra)
                for item in self._compact(batch):
                    self._apply(item)
                acted = True
                nudge_at = time.time()

            self._ack_if_due()
            now = time.time()
            if self._cast_ok and nudge_at and now - nudge_at > 1.0:
                # Safety net. A window Chromium decides is hidden can stop
                # repainting, and then the screencast has nothing to send —
                # while a screenshot forces a frame regardless. One per action,
                # and only if the screencast has stayed silent since it.
                if self._published_at < nudge_at:
                    self._capture()
                nudge_at = 0
            if not self._cast_ok and (acted or now - last_shot >= self._shot_interval):
                if acted:
                    time.sleep(POST_COMMAND_DELAY)
                self._capture()
                last_shot = last_meta = time.time()
            elif now - last_meta >= META_INTERVAL:
                self._update_meta(page)
                last_meta = now

    @staticmethod
    def _compact(batch):
        """Drop navigations that a later one in the same batch supersedes, and
        merge runs of scrolls into one.

        `nav` blocks this thread until the response starts, so someone who
        retyped an address — because the first attempt looked like it did
        nothing — would otherwise wait out every attempt in turn. Retrying made
        it strictly worse. Only the last address can be the one they want.

        A flick of a trackpad is dozens of wheel events; summed, it's one
        scroll to the same place and one repaint instead of dozens.

        `back`/`forward`/`reload` are deliberately left alone: two Backs mean
        go back twice, and collapsing them would swallow the second."""
        last_nav = -1
        for i, item in enumerate(batch):
            if item.get("kind") == "nav":
                last_nav = i
        out = []
        for i, item in enumerate(batch):
            kind = item.get("kind")
            if kind == "nav" and i != last_nav:
                continue
            if kind == "scroll" and out and out[-1].get("kind") == "scroll":
                try:
                    out[-1] = {"kind": "scroll",
                               "dy": float(out[-1].get("dy") or 0) + float(item.get("dy") or 0)}
                except (TypeError, ValueError):
                    out.append(item)
                continue
            out.append(item)
        return out

    # ── the screencast ──

    def _cast(self, page):
        """Point the screencast at `page`, stopping it on whatever page it was
        on. Any failure turns it off for the rest of the session and the loop
        falls back to screenshots — a picture that updates slowly beats none."""
        self._stop_cast()
        self._cast_page = page
        if page is None:
            return
        try:
            cdp = page.context.new_cdp_session(page)
            # Bound to this session: frames still in flight from the page
            # being left must not be acked against, or published over, the new
            # one.
            cdp.on("Page.screencastFrame",
                   lambda params, c=cdp: self._on_cast_frame(c, params))
            scale = _frame_scale()
            cdp.send("Page.startScreencast", {
                "format": "jpeg", "quality": FRAME_QUALITY,
                "maxWidth": round(VIEWPORT["width"] * scale),
                "maxHeight": round(VIEWPORT["height"] * scale),
            })
            self._cdp = cdp
        except Exception:                         # noqa: BLE001 — fall back, don't die
            self._cdp = None
            # A popup that closed itself while this attached isn't a reason to
            # give up on the screencast; the loop moves on to the next page.
            try:
                closed = page.is_closed()
            except Exception:                     # noqa: BLE001
                closed = True
            if not closed:
                logger.warning("Screencast unavailable for %r; using screenshots",
                               self.user, exc_info=True)
                self._cast_ok = False

    def _stop_cast(self):
        cdp, self._cdp, self._pending_ack = self._cdp, None, None
        if cdp is None:
            return
        # Both best-effort: the page may already be closed, taking the session
        # with it.
        for call in (lambda: cdp.send("Page.stopScreencast"), cdp.detach):
            try:
                call()
            except Exception:                     # noqa: BLE001
                pass

    def _on_cast_frame(self, cdp, params):
        """A repaint. Runs on this thread, from inside whatever playwright call
        it's in. Publishes the frame; the ack — which asks for the next one —
        waits for the loop, so it can be spaced out to MIN_FRAME_GAP."""
        if cdp is not self._cdp:
            return
        self._pending_ack = (cdp, params.get("sessionId"))
        try:
            frame = base64.b64decode(params.get("data") or "")
        except (ValueError, TypeError):
            return
        # Held back until the first page has actually started arriving: before
        # that the page is about:blank, and a white frame would take down the
        # page's "Loading" overlay to show the user nothing. Kept rather than
        # dropped, because a page that painted once and never again would
        # otherwise leave the overlay up for good (see _run).
        if self.status == "starting":
            self._held_frame = frame
            return
        self._publish(frame)
        # Straight away when the gap allows; waiting for the loop's next pass
        # instead roughly halved the frame rate an animating page got.
        self._ack_if_due()

    def _ack_if_due(self):
        if self._pending_ack is None or time.time() - self._last_ack_at < self._frame_gap:
            return
        cdp, session_id = self._pending_ack
        self._pending_ack = None
        self._last_ack_at = time.time()
        try:
            cdp.send("Page.screencastFrameAck", {"sessionId": session_id})
        except Exception:                         # noqa: BLE001 — page went away
            pass

    def _pump(self, page):
        """Idle for PUMP_INTERVAL inside playwright, which is what lets
        screencast events reach this thread at all. Shorter when an ack is
        waiting: sleeping past the moment it falls due is time the screencast
        sits stopped, and cost an animating page about half its frames."""
        wait = self._pump_interval
        if self._pending_ack is not None:
            due = self._last_ack_at + self._frame_gap - time.time()
            wait = min(wait, max(due, 0.005))
        if page is not None:
            try:
                page.wait_for_timeout(wait * 1000)
                return
            except Exception:                     # noqa: BLE001 — closed mid-wait
                pass
        time.sleep(wait)

    def _publish(self, frame):
        self._published_at = time.time()
        with self._frame_ready:
            self._frame = frame
            self._frame_seq += 1
            self._frame_ready.notify_all()

    def _update_meta(self, page):
        if page is None:
            return
        try:
            meta = {"url": page.url, "title": page.title()}
        except Exception:                         # noqa: BLE001 — mid-navigation
            return
        with self._state_lock:
            self._meta = meta

    def _wait_until(self):
        """How long a navigation blocks this thread. With the screencast up,
        only until the response starts: returning then is what lets the loop
        get back to pumping frames, so the user watches the page load instead
        of a frozen picture of the one being left — and a bad address still
        fails before commit. The screenshot fallback has no frames to pump, and
        a capture of a page that has only just committed is a blank one."""
        return "commit" if self._cast_ok else "domcontentloaded"

    def _apply(self, command):
        """One input command against the active page. Every failure here is
        swallowed: a click that lands while the page is navigating raises, and
        killing the whole sign-in session over it would be absurd.

        A failed *navigation* is swallowed too, but recorded in `nav_error`
        first. A typo'd or unreachable address is the one failure the user has
        to be told about — it used to go to the debug log and nowhere else,
        leaving a page that simply never changed and no way to tell that from
        one still loading."""
        page = self._current_page()
        if page is None:
            return
        kind = command.get("kind")
        moving = kind in ("nav", "handoff", "back", "forward", "reload")
        if moving:
            # Read by status() from a Flask thread while this one is blocked
            # in the goto below.
            self.navigating = True
            self.nav_error = ""
        try:
            if kind == "click":
                page.mouse.click(
                    float(command.get("x", 0)), float(command.get("y", 0)),
                    button=command.get("button") or "left",
                    click_count=int(command.get("clicks") or 1),
                )
            elif kind in ("down", "move", "up"):
                # A press held across commands, so "press and hold" checks and
                # slider CAPTCHAs see a real hold and a real drag: the button
                # stays down here until the page sends its "up".
                page.mouse.move(float(command.get("x", 0)), float(command.get("y", 0)))
                button = command.get("button")
                button = button if button in ("left", "middle", "right") else "left"
                clicks = int(command.get("clicks") or 1)
                if kind == "down":
                    page.mouse.down(button=button, click_count=clicks)
                elif kind == "up":
                    page.mouse.up(button=button, click_count=clicks)
            elif kind == "text":
                # `insert_text` rather than `type`: this is the browser's own
                # composed input, so accents and non-Latin scripts arrive
                # intact instead of as a stream of synthetic keydowns.
                page.keyboard.insert_text(command.get("text") or "")
            elif kind == "key":
                page.keyboard.press(command.get("key") or "")
            elif kind == "scroll":
                page.mouse.wheel(0, float(command.get("dy") or 0))
            elif kind == "nav":
                page.goto(command.get("url") or "", wait_until=self._wait_until(),
                          timeout=45000)
            elif kind == "handoff":
                self._add_cookies(page.context, command.get("cookies") or [])
                self.handoff = True
                page.goto(command.get("url") or "", wait_until=self._wait_until(),
                          timeout=45000)
            elif kind == "back":
                page.go_back(wait_until=self._wait_until(), timeout=30000)
            elif kind == "forward":
                page.go_forward(wait_until=self._wait_until(), timeout=30000)
            elif kind == "reload":
                page.reload(wait_until=self._wait_until(), timeout=30000)
        except Exception as e:                    # noqa: BLE001 — see docstring
            if moving:
                # Playwright's messages are several lines of stack-ish detail;
                # the first is the part that names what went wrong.
                lines = str(e).strip().splitlines()
                self.nav_error = lines[0] if lines else "The page wouldn't load."
            logger.debug("Sign-in input %r failed: %s", kind, e)
        finally:
            if moving:
                self.navigating = False

    def _add_cookies(self, context, cookies):
        """The agent's cookies, over whatever this browser already holds. Added
        rather than loaded as the context's storage_state, so the user's own
        saved logins survive — a save writes the context out whole."""
        try:
            context.add_cookies(cookies)
        except Exception:                         # noqa: BLE001 — the page may not need them
            logger.warning("Couldn't add the agent's cookies for %r", self.user, exc_info=True)

    def _capture(self):
        page = self._current_page()
        if page is None:
            return
        try:
            shot = page.screenshot(type="jpeg", quality=FRAME_QUALITY)
            meta = {"url": page.url, "title": page.title()}
        except Exception:                         # noqa: BLE001
            # Mid-navigation the page has no renderer to screenshot. Keeping
            # the previous frame is better than blanking the user's view.
            return
        with self._state_lock:
            self._meta = meta
        self._publish(shot)

    def _save(self, context, close):
        """Write storage_state out. `close` decides whether this was the end of
        the session or just a checkpoint in the middle of it.

        Never into a profile directory that has gone: that is the user having
        been deleted while this browser was open, and writing now would hand
        these logins to whoever is created under that name next. The session
        ends instead, unsaved."""
        state = profiles.state_path(self.user)
        if state and not os.path.isdir(os.path.dirname(state)):
            logger.warning("User %r was deleted; closing their sign-in browser unsaved",
                           self.user)
            self._orphaned = True
            self.status = "closed"
            return
        if close:
            _budget_spend(self.user, time.time() - self.started_at)
        was = self.status
        self.status = "saving"
        path = profiles.ensure_dir(self.user)
        if not path:
            self.status = "error"
            self.error = "Couldn't work out where to save this user's logins."
            return
        try:
            context.storage_state(path=path)
            os.chmod(path, 0o600)
            self.saved = True
            if self.handoff:
                try:
                    page = self._current_page()
                    if page is not None:
                        browser_handoff.write_resume(self.user, page.url)
                except Exception:                 # noqa: BLE001 — the logins did save
                    logger.warning("Couldn't record where %r left the handed-over page",
                                   self.user, exc_info=True)
            logger.info("Saved browser logins for %r (%s)", self.user,
                        ", ".join(profiles.domains(self.user)) or "no cookies")
        except OSError:
            logger.exception("Couldn't save browser logins for %r", self.user)
            self.status = "error"
            self.error = "Couldn't write the saved logins to disk."
            return
        except Exception as e:                    # noqa: BLE001 — reported to the UI
            logger.exception("Couldn't capture storage state for %r", self.user)
            self.status = "error"
            self.error = f"Couldn't capture the browser session: {e}"
            return
        self.status = "closed" if close else (was or "running")


# ── module-level API used by Flask ───────────────────────────

# What a sign-in browser actually takes, measured: the first costs ~400MB
# (Xvfb, the node driver and the whole Chromium binary come with it) and each
# one after that ~150MB, because the binary pages are then shared. The first
# number is the one to plan with — refusing a second browser we could have
# afforded is a worse failure than it sounds only until the box swaps.
TAKEOVER_COST_MB = int(os.environ.get("FC_TAKEOVER_COST_MB", "400"))
# Measured: the first sign-in browser costs ~400MB because Xvfb, the node
# driver and the whole Chromium binary come with it; each one after that is
# ~150MB, since those pages are then shared. Charging every session the full
# 400MB made the floor refuse a second sign-in on a box with plenty of room.
TAKEOVER_EXTRA_MB = int(os.environ.get("FC_TAKEOVER_EXTRA_MB", "150"))


# ── what this browser is for ─────────────────────────────────
#
# The sign-in browser exists so a person can type a password into a site the
# agent will then use. It is not a web browser we are hosting for them: it
# costs ~400MB of someone else's RAM, streams frames continuously, and browses
# from the server's address rather than theirs — which makes it attractive for
# exactly the things it isn't for.
#
# Signing in takes a minute or two, one or two sites, and no video. So the
# policy is shaped like signing in: short sessions, a handful of sites, a slow
# frame rate, no media, and a daily budget. None of it is on unless the host
# sets it — a self-hosted FreeClaw is the user's own machine and none of this
# is anybody's business.
def _limit(name, default=0):
    raw = (os.environ.get(name) or "").strip()
    return int(raw) if raw.isdigit() else default


def _policy():
    return {
        "max_seconds": _limit("FC_TAKEOVER_MAX_SECONDS"),      # 0 = the old hour
        "idle_seconds": _limit("FC_TAKEOVER_IDLE_SECONDS"),    # 0 = the old 15 min
        "max_sites": _limit("FC_TAKEOVER_MAX_SITES"),          # 0 = unlimited
        "fps": _limit("FC_TAKEOVER_FPS"),                      # 0 = up to 20, on repaint
        "daily_seconds": _limit("FC_TAKEOVER_DAILY_SECONDS"),  # 0 = unlimited
        "block_media": (os.environ.get("FC_TAKEOVER_BLOCK_MEDIA") or "").strip()
                        in ("1", "true", "yes", "on"),
    }


# Sites a sign-in flow legitimately bounces through. Counted against the site
# budget like any other, but named here so the common case — "sign into a site
# that uses Google" — is understood rather than merely tolerated.
_IDENTITY_HOSTS = (
    "accounts.google.com", "login.microsoftonline.com", "login.live.com",
    "appleid.apple.com", "github.com", "auth0.com", "okta.com", "duosecurity.com",
)

# Two-label public suffixes common enough to matter. Not a full PSL: getting
# "co.uk" wrong costs a legitimate redirect, and a real PSL is a dependency and
# a download for a rule that only has to be roughly right.
_TWO_LABEL_SUFFIXES = ("co.uk", "com.au", "co.jp", "co.nz", "com.br", "co.za",
                       "com.mx", "co.in", "com.sg", "org.uk", "net.au", "ac.uk")


def registrable_domain(host):
    """`accounts.google.com` -> `google.com`. What counts as "another site"."""
    host = (host or "").lower().strip(".")
    parts = host.split(".")
    if len(parts) <= 2:
        return host
    if ".".join(parts[-2:]) in _TWO_LABEL_SUFFIXES:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def _meminfo():
    out = {}
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                key, _, rest = line.partition(":")
                out[key] = int(rest.split()[0]) // 1024
    except (OSError, ValueError, IndexError):
        return {}
    return out


def _free_mb():
    """MemAvailable, or None where the kernel doesn't publish it."""
    return _meminfo().get("MemAvailable")


def _swap_thrashing():
    """Whether the box is paging hard right now.

    Sampled as a rate, not as occupancy: swap stays full of cold pages long
    after the pressure is over, so "half of swap is in use" refuses sign-ins on
    a machine that is doing nothing. ~2MB/s of swap traffic is the line; a box
    in trouble is far above it, and idle housekeeping far below."""
    def counters():
        out = 0
        try:
            with open("/proc/vmstat") as f:
                for line in f:
                    if line.startswith(("pswpin ", "pswpout ")):
                        out += int(line.split()[1])
        except (OSError, ValueError):
            return None
        return out

    first = counters()
    if first is None:
        return False
    time.sleep(0.3)
    second = counters()
    if (second - first) / 0.3 > 500:
        return True
    info = _meminfo()
    total, free = info.get("SwapTotal", 0), info.get("SwapFree", 0)
    return bool(total) and (total - free) / total > 0.9


def _budget_path(user):
    """Where this user's daily sign-in-browser usage is counted.

    Beside their saved logins: per user, outside `Flask/static/`, and removed
    with the account like everything else there."""
    directory = profiles.ensure_dir(user)
    if not directory:
        return None
    return os.path.join(os.path.dirname(directory), "takeover-usage.json")


def _budget_read(user):
    path = _budget_path(user)
    today = time.strftime("%Y-%m-%d")
    try:
        with open(path) as f:
            data = json.load(f)
        if data.get("date") == today:
            return path, today, int(data.get("seconds") or 0), int(data.get("sessions") or 0)
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return path, today, 0, 0


def budget_remaining(user):
    """Seconds of sign-in browser left today, or None when unlimited."""
    allowance = _policy()["daily_seconds"]
    if not allowance:
        return None
    _, _, used, _ = _budget_read(user)
    return max(allowance - used, 0)


def _budget_spend(user, seconds):
    """Add a finished session to today's total. Best effort: losing a write
    costs a few minutes of allowance, and raising here would kill a session
    that has already done its job."""
    path, today, used, sessions = _budget_read(user)
    if not path:
        return
    try:
        with open(path, "w") as f:
            json.dump({"date": today, "seconds": used + max(int(seconds), 0),
                       "sessions": sessions + 1}, f)
        os.chmod(path, 0o600)
    except OSError:
        pass


def start(user, url, cookies=None):
    """Open a sign-in browser for `user` at `url`, replacing any existing one.
    `cookies` are the agent's, from a handoff — see handoff().

    One session per user on purpose: two would race on the same storage_state
    file, and the second to save would quietly drop the first's login."""
    if not profiles.state_path(user):
        raise ValueError("That user name can't have a browser profile.")
    # A sign-in browser is headful Chromium with a display behind it — measured
    # at ~380MB. On a machine hosting several FreeClaws, a few people signing in
    # at once is an out-of-memory event for everybody, and nothing else caps it:
    # this is a *human-initiated* browser, so it never passes the instance
    # supervisor's memory floor. A host sets FC_TAKEOVER_MIN_FREE_MB; a
    # self-hosted install leaves it unset and nothing changes.
    #
    # `_start_lock` is what keeps one session per user, not `_registry_lock`.
    # cancel() blocks until the old worker notices — up to 15s if it is stuck
    # mid-navigation — and _registry_lock was previously held across that wait.
    # Every other browser route goes through get() for its session, so opening
    # a new address while the old browser was busy froze the whole page for as
    # long as the cancel took. Nothing reading the registry waits on this lock.
    #
    # The admission checks below sit *inside* that lock rather than before it:
    # two people opening a browser at the same moment would otherwise both read
    # the same free-memory figure, both decide there was room for one more, and
    # both start. Serialising the decision is the point of having it.
    with _start_lock:
        remaining = budget_remaining(user)
        if remaining is not None and remaining <= 0:
            allowance = _policy()["daily_seconds"] // 60
            raise RuntimeError(
                f"You've used today's {allowance} minutes of sign-in browser. It's "
                "there to sign into sites so your agent can use them, not for "
                "browsing — the allowance resets tomorrow.")

        floor = (os.environ.get("FC_TAKEOVER_MIN_FREE_MB") or "").strip()
        if floor.isdigit():
            floor = int(floor)
            free = _free_mb()
            # The floor is what must remain *after* this browser has taken its
            # share, not before. Checking it beforehand is why a fourth browser
            # was allowed onto a box with 540MB free and a 500MB floor, and why
            # that box then went 486MB into a 512MB swap.
            with _registry_lock:
                already = any(s.alive() for s in _sessions.values())
            cost = TAKEOVER_EXTRA_MB if already else TAKEOVER_COST_MB
            if free is not None and free - cost < floor:
                raise RuntimeError(
                    f"Not enough free memory on the server to open a sign-in browser "
                    f"right now ({free}MB free; one needs about {cost}MB "
                    f"and {floor}MB has to stay free). Try again in a few minutes — "
                    "browsers here close themselves when they go idle.")
            if _swap_thrashing():
                raise RuntimeError(
                    "The server is paging to disk right now, so a sign-in browser "
                    "would make it slower for everyone. Try again in a few minutes.")

        with _registry_lock:
            existing = _sessions.pop(user, None)
        if existing is not None and existing.alive():
            # finish(), not cancel(): the person is opening another address, not
            # throwing away what they just signed into. cancel() shuts down
            # *without saving*, so signing into one site and then opening the
            # browser again silently discarded the first login — and
            # storage_state is written whole, so what is not saved is lost.
            existing.finish()
        session = TakeoverSession(user, url, cookies)
        with _registry_lock:
            _sessions[user] = session
    return session


def handoff(user, url, cookies):
    """Open the page the agent handed over (src/browser_handoff.py) with its
    cookies: in the browser already open if there is one, so nothing the user
    hasn't saved there is lost, else in a new one."""
    session = get(user)
    if session is not None and session.alive():
        session.send({"kind": "handoff", "url": url, "cookies": cookies})
        return session
    return start(user, url, cookies or [])


def get(user):
    with _registry_lock:
        return _sessions.get(user)


def status(user):
    """What the page polls to decide what to render."""
    session = get(user)
    if session is None or not session.alive():
        return {
            "running": False,
            "saved_domains": profiles.domains(user),
        }
    meta = session.meta()
    return {
        "running": True,
        "status": session.status,
        "url": meta.get("url", ""),
        "title": meta.get("title", ""),
        "note": session.note,
        "error": session.error,
        "navigating": session.navigating,
        "nav_error": session.nav_error,
        "viewport": dict(VIEWPORT),
        "saved_domains": profiles.domains(user),
    }


def shutdown_all():
    """Close every open sign-in browser. Registered with atexit by Flask/main.py
    so a restart from Settings doesn't strand a Chromium holding a display."""
    with _registry_lock:
        sessions = list(_sessions.values())
        _sessions.clear()
    # A restart is not the person deciding to abandon a sign-in. This runs from
    # atexit on every deploy and every `systemctl restart`, and cancelling here
    # threw away logins somebody had just entered.
    #
    # Ask them all first and then wait, against one shared deadline: waiting on
    # each in turn would spend 30s a session, and systemd's default 90s stop
    # timeout would SIGKILL the rest before they ever wrote their file.
    for session in sessions:
        try:
            session.request_finish()
        except Exception:                         # noqa: BLE001 — shutdown
            pass
    deadline = time.time() + SHUTDOWN_GRACE
    for session in sessions:
        try:
            if not session.wait_closed(timeout=max(0.0, deadline - time.time())):
                logger.warning("Browser for %r didn't finish saving before the "
                               "shutdown deadline", session.user)
        except Exception:                         # noqa: BLE001 — shutdown
            pass
    global _xvfb_proc
    with _xvfb_lock:
        if _xvfb_proc is not None and _xvfb_proc.poll() is None:
            _xvfb_proc.terminate()
        _xvfb_proc = None
