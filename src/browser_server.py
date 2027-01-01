"""FreeClaw's own browser, as an MCP server the agent drives by screenshot.

Run as `python -m src.browser_server` (src/mcp_client.py: BUILTIN_SERVERS). It
owns one Chromium per FreeClaw user and gives the model a computer-use style
toolset: every action replies with a screenshot of the page, and the model
points at what it wants by its x,y in that picture. Seeing the page as a
person does is what lets it cope with canvases, custom widgets and layouts an
element list describes badly — and what lets a person watch it work.

**Watching.** The Browser app (Flask/templates/browser.html) shows this
browser live, cursor and all. Nothing new listens for that: the frames ride
back to FreeClaw on the stdio pipe it already reads, as MCP notifications
(`notifications/freeclaw/*`), and FreeClaw relays them to the page behind its
own login (src/browser_live.py). The pipe is private to the two processes, so
there is no debugging port for anything else on the machine to drive. They
cost nothing unwatched: frames are only sent, and the cursor only glides
rather than jumps, while FreeClaw holds a watch lease on this process.

**Why not the `mcp` package.** The protocol this needs is four methods and a
notification each way, and the SDK's server hides the one thing that matters
here — custom notifications in both directions while a tool call is running.
So this speaks newline-delimited JSON-RPC itself, and has no dependency beyond
playwright.

Nothing here may write to stdout except protocol messages: that's the
JSON-RPC channel. Diagnostics go to stderr, which FreeClaw drains separately.
Playwright is only imported once a browser is actually needed.

**Seen by sites as a real browser.** It is also the browser a person signs in
with — the Browser app hands it to them (take control) — and Google and
Microsoft sign-in refuse a headless one ("This browser or app may not be
secure"). So on Linux it runs headful on a virtual display of its own (Xvfb,
`_virtual_display`), and on macOS and Windows headful with its window off the
screen. Only where neither is possible does it fall back to headless, and says
so in its log.
"""

import asyncio
import base64
import json
import math
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from urllib.parse import unquote, urlsplit

# The viewport the agent browses at, and the size of every screenshot it is
# shown — so an x,y the model reads off a screenshot is exactly the point it
# clicks. It is also the size the person sees and signs in at when they take
# the browser over: a few sites serve a different DOM to a different viewport,
# and a login made against the mobile layout can land the agent somewhere it
# can't navigate.
VIEWPORT = {"width": 1280, "height": 800}

LOCALE = "en-US"

# Playwright launches Chromium with --enable-automation, which is what sets
# navigator.webdriver = true — the first thing a sign-in page checks, and
# the reason Google answers "This browser or app may not be secure". Dropping
# the flag and the matching Blink feature makes it read false again.
IGNORE_DEFAULT_ARGS = ["--enable-automation"]
LAUNCH_ARGS = ["--disable-blink-features=AutomationControlled",
               # One renderer process where Chromium would otherwise keep
               # several — a spare warmed up for the next navigation, and the
               # last site's lingering while the next loads. Measured over
               # walmart, amazon, espn, cnn and target: 670MB -> 565MB on
               # average, 920MB -> 770MB at the peak. A soft limit: forced
               # site isolation still gets a cross-site frame its own process
               # (and headless Chromium doesn't isolate sites by default, so
               # nothing that was separate is merged).
               "--renderer-process-limit=1"]


# Run in every page (context.add_init_script): pause looping
# animations while their element is off-screen, and play them again when it
# scrolls into view.
#
# A server has no GPU, so Chromium paints in software, and a page's looping
# animations cost CPU whether or not anybody can see them. walmart.com's home
# page runs 81 copies of an infinite loading shimmer, all off-screen; with them
# running, Chromium alone held one core at 63-82% while the page sat idle, and
# a click took seconds to show. Paused, 20-41%. Nothing visible changes: only
# infinite animations are touched, only ones this script paused are resumed,
# and an animation is only paused while nothing of its element is on screen.
OFFSCREEN_ANIMATION_PAUSE_JS = r"""
(() => {
  if (window.__fcAnimationPause || typeof document.getAnimations !== "function") return;
  window.__fcAnimationPause = true;
  const paused = new Set();
  const onScreen = (target) => {
    const el = target && (target.element || target);   // a pseudo-element's host
    if (!el || !el.isConnected || !el.getBoundingClientRect) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0
        && r.top < innerHeight && r.left < innerWidth;
  };
  const sweep = () => {
    for (const a of document.getAnimations()) {
      const timing = a.effect && a.effect.getTiming ? a.effect.getTiming() : null;
      if (!timing || timing.iterations !== Infinity) continue;
      const visible = onScreen(a.effect.target);
      if (a.playState === "running" && !visible) { a.pause(); paused.add(a); }
      else if (paused.has(a) && visible) { a.play(); paused.delete(a); }
    }
    for (const a of paused) if (a.playState !== "paused") paused.delete(a);
  };
  let queued = false;
  const soon = () => { if (!queued) { queued = true; requestAnimationFrame(() => { queued = false; sweep(); }); } };
  addEventListener("scroll", soon, { passive: true, capture: true });
  addEventListener("resize", soon, { passive: true });
  setInterval(sweep, 1000);
})();
"""


# Run in every page too: this browser has no passkeys, so say so up front.
#
# A site that asks for one (Amazon does, right after the email) gets Chromium's
# own "No passkeys available" dialog. That's browser UI, not page, so the live
# view never shows it, the agent's screenshots don't either, and no click or
# key sent to the page reaches it: the sign-in just looks frozen. Told there
# are no passkeys, sites offer the password instead; a passkey request made
# anyway is turned down at once, the way pressing Cancel would, rather than
# opening the dialog. Other credential requests (saved passwords, federated
# sign-in) are left alone.
NO_PASSKEYS_JS = r"""(() => {
  try {
    const C = window.PublicKeyCredential;
    if (C) {
      C.isConditionalMediationAvailable = () => Promise.resolve(false);
      C.isUserVerifyingPlatformAuthenticatorAvailable = () => Promise.resolve(false);
      if (C.getClientCapabilities) C.getClientCapabilities = () => Promise.resolve({});
    }
    const creds = navigator.credentials;
    if (creds) {
      const no = () => Promise.reject(new DOMException(
        'Passkeys are not available in this browser.', 'NotAllowedError'));
      for (const name of ['get', 'create']) {
        const upstream = creds[name] && creds[name].bind(creds);
        if (upstream) creds[name] = (options) => options && options.publicKey ? no() : upstream(options);
      }
    }
  } catch (e) {}
})();"""


def launch_kwargs(headless, channel=None):
    """The `chromium.launch()` arguments."""
    kwargs = {"headless": headless, "ignore_default_args": list(IGNORE_DEFAULT_ARGS),
              "args": list(LAUNCH_ARGS)}
    if channel:
        kwargs["channel"] = channel
    return kwargs


# The virtual display this process's Chromium draws on, on Linux: Xvfb picks a
# free display number itself (-displayfd), so every user's browser process can
# have its own. Started with the browser and stopped with it.
_xvfb = None
# Off the edge of a real screen, for the platforms that have one: headful, so
# sites see a real browser, without a window appearing on the user's desktop.
_OFFSCREEN_ARGS = ["--window-position=-32000,-32000"]


def _die_with_parent():
    """In the Xvfb child, before exec: ask the kernel to end it when this
    process ends. FreeClaw stops a browser by ending its process, which skips
    any cleanup here — without this, every stopped browser left an Xvfb."""
    try:
        import ctypes
        import signal
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGTERM)   # PR_SET_PDEATHSIG
    except Exception:                                        # noqa: BLE001 — best effort
        pass


def _start_xvfb():
    """A display string (":N") for a new Xvfb, or None if there's no Xvfb or
    it didn't come up."""
    global _xvfb
    if _xvfb is not None and _xvfb[0].poll() is None:
        return _xvfb[1]
    if not shutil.which("Xvfb"):
        return None
    import select

    read_end, write_end = os.pipe()
    try:
        proc = subprocess.Popen(
            ["Xvfb", "-displayfd", str(write_end), "-screen", "0",
             f"{VIEWPORT['width']}x{VIEWPORT['height']}x24", "-nolisten", "tcp"],
            pass_fds=(write_end,), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            preexec_fn=_die_with_parent)
    except OSError as e:
        os.close(read_end)
        os.close(write_end)
        _log(f"couldn't start Xvfb ({e})")
        return None
    os.close(write_end)
    number = b""
    try:
        # It writes the display number once it's listening, so a browser
        # launched after this never meets a display that isn't there yet.
        deadline = time.monotonic() + 10
        while not number.endswith(b"\n") and time.monotonic() < deadline:
            ready, _, _ = select.select([read_end], [], [], 0.2)
            if ready:
                chunk = os.read(read_end, 16)
                if not chunk:
                    break
                number += chunk
    finally:
        os.close(read_end)
    number = number.strip().decode("ascii", "replace")
    if not number.isdigit() or proc.poll() is not None:
        _stop_xvfb(proc)
        _log("Xvfb didn't start")
        return None
    _xvfb = (proc, ":" + number)
    return _xvfb[1]


def _stop_xvfb(proc=None):
    global _xvfb
    if proc is None:
        proc = _xvfb[0] if _xvfb else None
        _xvfb = None
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def headful_launch():
    """`chromium.launch()` arguments for this machine: headful wherever it can
    be. On Linux, on a virtual display of its own; on macOS and Windows (and a
    Linux desktop with no Xvfb), on the real screen with the window off its
    edge. Headless only when there's nowhere to draw — then Google and
    Microsoft sign-in will refuse it, and the log says how to fix that."""
    if sys.platform in ("darwin", "win32"):
        kwargs = launch_kwargs(headless=False)
        kwargs["args"] += _OFFSCREEN_ARGS
        return kwargs
    display = _start_xvfb()
    if display:
        kwargs = launch_kwargs(headless=False)
        kwargs["env"] = {**os.environ, "DISPLAY": display}
        return kwargs
    if (os.environ.get("DISPLAY") or "").strip():
        kwargs = launch_kwargs(headless=False)
        kwargs["args"] += _OFFSCREEN_ARGS
        return kwargs
    _log("no Xvfb: chromium runs headless, and Google and Microsoft sign-in will refuse it. "
         "Install it with: sudo apt-get install -y xvfb")
    return launch_kwargs(headless=True)


def chrome_user_agent(browser):
    """A plain-Chrome UA string matching `browser`'s actual version.

    Playwright's headless Chromium advertises itself as `HeadlessChrome`, which
    is exactly the token sign-in pages look at when they decide to refuse —
    and where this browser has to fall back to headless, a login made in it
    should still look like the same browser coming back.

    Derived from `browser.version` rather than hardcoded so it ages with
    whatever Chromium playwright installed."""
    version = ""
    try:
        version = (browser.version or "").strip()
    except Exception:                             # noqa: BLE001 — cosmetic
        pass
    major = version.split(".")[0] if version else ""
    if not major.isdigit():
        # No version to work from: let playwright's default stand rather than
        # invent a number.
        return None
    return (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
        f"Chrome/{major}.0.0.0 Safari/537.36"
    )


def context_kwargs(browser, storage_state=None):
    """The `new_context()` arguments: the locale, the viewport, a plain-Chrome
    user agent, and the saved logins if there are any."""
    # accept_downloads: the download tool saves what a click or a link starts; any
    # download nothing asked for is deleted the moment it arrives (Browser._on_download).
    kwargs = {"locale": LOCALE, "viewport": dict(VIEWPORT), "accept_downloads": True}
    user_agent = chrome_user_agent(browser)
    if user_agent:
        kwargs["user_agent"] = user_agent
    if storage_state:
        kwargs["storage_state"] = storage_state
    return kwargs


# ── protocol ─────────────────────────────────────────────────

SERVER_INFO = {"name": "freeclaw-browser", "version": "1.0"}
# Newest first; an initialize asking for one of these gets it back.
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")

# Everything FreeClaw-specific on the pipe is under this prefix, both ways. A
# client that isn't FreeClaw ignores notifications it doesn't know, as the
# spec has it, and never sends `watch`, so to it this is a plain MCP server.
LIVE_PREFIX = "notifications/freeclaw/"

# What the model is shown. JPEG because a screenshot rides along on every
# request until the history prunes it (agent.py: _prune_history_images), and a
# text-heavy 1280x800 page is ~100KB this way against ~600KB as PNG.
SHOT_QUALITY = 70
# The size the model sees the page at: the 1280x800 viewport scaled to this
# width. A screenshot is most of what each browsing step costs, and image
# tokens go by size — with OpenAI-style 512px tiles 1280x800 is 6 tiles
# (after the 768px short-side scaling) and 1024x640 is 4. Every x,y the model
# sends is in these pixels and scaled to the page's on the way in
# (Tools._model_xy), and every x,y it's told is scaled the other way. The
# page itself stays 1280 wide, so sites lay out as before. Set to the
# viewport's width for full-size shots.
SHOT_WIDTH = max(320, min(int(os.environ.get("FC_BROWSER_SHOT_WIDTH") or 1024), VIEWPORT["width"]))
SHOT_SCALE = SHOT_WIDTH / VIEWPORT["width"]
SHOT = {"width": SHOT_WIDTH, "height": round(VIEWPORT["height"] * SHOT_SCALE)}

# The live view. A watcher on a phone connection is the constraint, so these
# are cheaper than the model's screenshots and capped well under the
# compositor's 60fps.
LIVE_QUALITY = 45
LIVE_MIN_FRAME_GAP = 1 / 12
# Frames are sent at most this wide; the viewer scales them to fit, and
# clicks map through VIEWPORT, not the frame. 1024px at quality 45 is ~40%
# smaller a frame than full-size at 55 (amazon 38KB -> 24KB, espn 56KB -> 34KB)
# and still reads fine for watching and for typing a login.
LIVE_MAX_WIDTH = 1024
# While the person has control they're using it, not watching it: frames at
# the page's own size, sharper, and twice as often, so typing, clicking and
# scrolling look like a browser of their own. Back to the above on hand-back.
# Moving frames are lighter (a page scrolling past isn't read), and once the
# page has been still for LIVE_SHARP_AFTER one sharp frame replaces the last:
# what remote desktops do, so text is crisp without every frame costing that.
LIVE_HD_QUALITY = int(os.environ.get("FC_LIVE_HD_QUALITY") or 55)
LIVE_SHARP_QUALITY = int(os.environ.get("FC_LIVE_SHARP_QUALITY") or 85)
LIVE_SHARP_AFTER = 0.25
LIVE_HD_MIN_FRAME_GAP = 1 / max(1, int(os.environ.get("FC_LIVE_HD_FPS") or 24))
LIVE_HD_MAX_WIDTH = VIEWPORT["width"]
# How long the watched cursor takes to reach a target before the click lands,
# so the person sees where it's going rather than a click appearing from
# nowhere. Matched by the viewer's own animation.
CURSOR_GLIDE = 0.15
# FreeClaw renews the lease every few seconds while a viewer is open; this is
# the most it can ask for, so a FreeClaw that went away stops the frames soon.
MAX_WATCH_LEASE = 30.0

# Tabs kept open. Sites open links in new tabs (walmart, amazon) and each is a
# page held in memory — 150-300MB on a shopping site — that the agent, which
# only ever works in the newest, never goes back to. Past this, the oldest are
# closed. Three, not one: a sign-in popup needs the page that opened it.
MAX_TABS = 3
# Once the browser has sat unused this long — the model thinking, a turn over
# — Chromium is told memory is critically short, which makes it drop its
# caches and collect garbage in every page. Measured ~15MB on average and
# ~50MB at the peak; done between steps, because in a step it costs ~2s.
PURGE_AFTER_IDLE = 10.0
# Browser.look: the longest one page is given, and the most of its text kept.
LOOK_SECONDS = 25.0
LOOK_TEXT = 300_000
# Sites renew their login cookies as the agent browses. Once it has done
# nothing for this long, the ones that changed are saved; before, they went
# with the browser, and the next one started from the old ones, which many
# sites answer by signing the person out.
SAVE_LOGINS_AFTER_IDLE = 5.0
# The same look asked for twice with nothing done in between is someone waiting
# for the page: when it would answer the same, the second waits up to this long
# for the page to change (a score being counted, results coming in).
LOOK_TOOLS = frozenset(("screenshot", "read_text", "find"))
LOOK_WAIT_SECONDS = 3.0
LOOK_POLL_SECONDS = 0.2

# The person taking the wheel (notifications/freeclaw/control): FreeClaw
# renews this lease while their Browser app holds control, so a closed tab
# hands the browser back by itself.
MAX_CONTROL_LEASE = 300.0
# The longest one thing the person does may take (a navigation allows itself 30).
INPUT_SECONDS = 40.0
# How long an agent tool call waits for the person to hand the browser back
# before it gives up and says so. Under mcp_client's CALL_READ_TIMEOUT (60s),
# with room for the screenshot after: a call that outlasts that is treated
# as a hung child and the browser — the person's sign-in with it — restarted.
CONTROL_WAIT = 40.0
# What a person driving the browser can send (Flask/main.py checks the same).
INPUT_KINDS = frozenset(("click", "down", "move", "up", "text", "key", "scroll",
                         "nav", "back", "forward", "reload", "clear_checks",
                         "keydown", "keyup", "type"))
# Someone controlling the browser is a person at a remote screen, and the page
# should see what a person's keyboard and mouse make: each key pressed and let
# go (not text dropped into the field), at the pace they did it. Their page
# stamps each input with when it happened (`t`, ms); the inputs are played
# with the same gaps, up to this long each, so a batch that arrived together
# isn't a burst no hand could type.
# Someone driving who has faced the same site's human check this long is told
# they can clear it and try again; looked at every STUCK_EVERY seconds. A check
# that goes for less than STUCK_GAP (a failed try reloading) is the same one.
STUCK_AFTER = float(os.environ.get("FC_STUCK_CHECK_SECONDS", "30"))
STUCK_EVERY = 3.0
# How often the person's window is told what on the page they came for
# (what_matters): this long after something they did, and this often anyway.
FIELDS_SETTLE = 0.25
FIELDS_EVERY = 1.5
FIELDS_AGAIN = 6.0
FRAME_SECONDS = 0.6
STUCK_GAP = 10.0
INPUT_GAP_MAX = 1.0

# Cookies a site's bot protection leaves to say "this browser passed": AWS WAF,
# Cloudflare, Akamai, Imperva, DataDome, HUMAN (PerimeterX) and Kasada. One
# that has gone bad keeps the browser locked out — ESPN's "Max challenge
# attempts exceeded" — and only a fresh check clears it, which a stale cookie
# prevents. None of them is a login, so dropping them signs nobody out.
CHECK_COOKIES = frozenset(("aws-waf-token", "cf_clearance", "__cf_bm", "_cfuvid", "_abck",
                           "bm_sz", "bm_sv", "bm_mi", "bm_so", "bm_ss", "bm_s", "bm_lso",
                           "ak_bmsc", "reese84", "datadome", "_px", "_px2", "_px3",
                           "_pxhd", "_pxvid", "_pxde", "pxcts", "KP_UIDz", "KP_UIDz-ssn"))
CHECK_COOKIE_PREFIXES = ("incap_ses_", "visid_incap_", "nlbi_")


def is_check_cookie(name):
    return name in CHECK_COOKIES or name.startswith(CHECK_COOKIE_PREFIXES)


# The page a site's bot protection shows once it has locked a browser out — a
# refusal, not a puzzle for the person — after which the agent's browser
# clears that site's check by itself (Tools._unlock), as the Browser app's
# "Clear this site's bot check" does. ESPN's (AWS WAF) is the one seen for
# real; the others are those services' standard block pages.
LOCKOUT_PATTERNS = (
    re.compile(r"max challenge attempts exceeded", re.I),                  # AWS WAF
    re.compile(r"sorry, you have been blocked", re.I),                     # Cloudflare
    re.compile(r"access denied.{0,400}reference\s*#\s*\d", re.I | re.S),   # Akamai
    re.compile(r"request unsuccessful\.\s*incapsula incident id", re.I),   # Imperva
)
# Block pages are a line or two. A page with more text than this is real
# content that merely mentions one of the phrases.
LOCKOUT_TEXT_LIMIT = 3000
LOCKOUT_JS = ("() => [document.title || '', (document.body ? document.body.innerText : '')"
              f".slice(0, {LOCKOUT_TEXT_LIMIT + 1})]")
# One automatic clear per site per this long. A lockout that's back sooner
# isn't a stale check — most likely the site refusing the server's address —
# and clearing on every step would only look more like a bot.
AUTO_CLEAR_EVERY = 600
# The other sign of a lockout: the page itself loaded, but the site's bot
# protection is refusing its own scripts and data. Cloudflare marks those
# refusals "cf-mitigated: challenge"; it does that when the browser carries a
# clearance cookie earned on another address (regmovies.com: the page drew its
# header and nothing else, Login and Sign Up never appeared). The same cure as
# a block page: the site's check cookies out, the page reopened.
CHALLENGED_TYPES = frozenset(("script", "fetch", "xhr", "stylesheet"))

# read_text hands back this much at a time, then says where to carry on.
TEXT_CHUNK = 8000

# The words in view, sent beside each screenshot. A screenshot alone is a
# poor record: small rows of a long table are misread, and the agent keeps
# only its last few pictures (agent._prune_history_images), so a job across a
# dozen pages went round the same ones again and again, or answered from
# whichever were left (2026-12-29). The words stay in the conversation, at
# about a quarter of the picture's cost. 0 turns them off.
WORDS_MAX = int(os.environ.get("FC_BROWSER_WORDS", "2500") or 0)
# The same words again within this long are left out: they're just above.
WORDS_REPEAT_SECONDS = 60

# Typing paced for a watcher still has to finish: a long text types in chunks
# rather than taking minutes.
TYPE_DELAY_MS = 35
TYPE_BUDGET_MS = 2500

_SCHEMES = ("http://", "https://")


def _log(message):
    """Stderr, never stdout — see the module docstring."""
    print(f"[browser-server] {message}", file=sys.stderr, flush=True)


def extent_line(y, vh, h):
    """A page's scroll position in screens: "" when it all fits in one."""
    try:
        y, vh, h = float(y or 0), float(vh or 0), float(h or 0)
    except (TypeError, ValueError):
        return ""
    if vh <= 0 or h <= vh * 1.05:
        return ""
    above = max(0.0, y / vh)
    below = max(0.0, (h - y - vh) / vh)

    def screens(n):
        if n < 0.75:
            return "a little more"
        k = max(1, round(n))
        return f"about {k} more screen{'s' if k != 1 else ''}"
    if below < 0.05:
        return "This is the bottom of the page."
    if above < 0.05:
        return f"This is the top of the page; it goes on for {screens(below)} below."
    return f"Scrolled partway down the page; it goes on for {screens(below)} below."


def _number(value, name):
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ToolError(f"{name} must be a number.")


class ToolError(Exception):
    """A mistake the model can fix — reported to it, not logged as a crash."""


# Kept short on purpose: every description is resent with every request.
_XY = {"x": {"type": "number"}, "y": {"type": "number"}}

TOOLS = [
    {"name": "navigate",
     "description": (
         "Open a URL in your web browser: the user's real Chromium, with the logins they saved "
         "in the Browser app. Use it whenever they say \"browser\" or a task needs a website, "
         "not another service's cloud browser. Every browser tool shows you the page as a "
         f"{SHOT['width']}x{SHOT['height']} screenshot; x,y are pixels in it. \"Access Denied\" "
         "means the site blocks "
         "automation: say so, don't retry."),
     "inputSchema": {"type": "object", "properties": {"url": {"type": "string"}},
                     "required": ["url"]}},
    {"name": "click",
     "description": "Click at x,y, or give text instead: the exact words on the button, link or "
                    "field. If it opens a new page it worked: don't repeat it.",
     "inputSchema": {"type": "object", "properties": {
         **_XY, "text": {"type": "string"}, "double": {"type": "boolean"},
         "button": {"type": "string", "enum": ["left", "right", "middle"]}}}},
    {"name": "type",
     "description": "Type text into the field at x,y (clicks it first; replaces what a one-line "
                    "field holds), or without x,y where focus is. enter=true presses Enter after.",
     "inputSchema": {"type": "object", "properties": {
         "text": {"type": "string"}, **_XY, "enter": {"type": "boolean"}}, "required": ["text"]}},
    {"name": "key",
     "description": "Press a key or chord: Enter, Escape, Tab, ArrowDown, Backspace, Control+A...",
     "inputSchema": {"type": "object", "properties": {"key": {"type": "string"}},
                     "required": ["key"]}},
    {"name": "scroll",
     "description": "Scroll about a screen (or most of the panel at x,y). x,y picks the panel "
                    "to scroll (default: the page). To reach something you can name, use find.",
     "inputSchema": {"type": "object", "properties": {
         "direction": {"type": "string", "enum": ["down", "up", "left", "right"]}, **_XY},
         "required": ["direction"]}},
    {"name": "hover",
     "description": "Move the mouse to x,y, e.g. to open a menu.",
     "inputSchema": {"type": "object", "properties": dict(_XY), "required": ["x", "y"]}},
    {"name": "drag",
     "description": "Press at x,y, drag to to_x,to_y and let go (sliders, maps).",
     "inputSchema": {"type": "object", "properties": {
         **_XY, "to_x": {"type": "number"}, "to_y": {"type": "number"}},
         "required": ["x", "y", "to_x", "to_y"]}},
    {"name": "back",
     "description": "Go back a page, or close a tab that opened and return to the last.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "screenshot",
     "description": "Look at the page again, e.g. once it has finished loading.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "read_text",
     "description": "The page's text, no screenshot: for reading articles and results. "
                    "start continues a long page.",
     "inputSchema": {"type": "object", "properties": {"start": {"type": "integer"}}}},
    {"name": "find",
     "description": "Where elements matching text are, as x,y to click; scrolls the best "
                    "match into view first if none is showing (in lists and panels too). "
                    "Use it to reach a named item instead of scrolling for it.",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}},
                     "required": ["text"]}},
    {"name": "download",
     "description": "Save a file (a PDF, a document, an image...) to your files, then read it with "
                    "read_file. Click its Download button or link: x,y. Or give its address: url "
                    "(with neither, the page you're on). Not for web pages: read those.",
     "inputSchema": {"type": "object", "properties": {
         **_XY, "url": {"type": "string"}}}},
    # Internal: FreeClaw's fast loop (browser_do) only — the builtin entry in
    # src/mcp_client.py excludes it from the model's tool list. Does one plain
    # action and answers with the page's controls as JSON, no screenshot.
    {"name": "fast_step",
     "description": "Internal to browser_do.",
     "inputSchema": {"type": "object", "properties": {
         "action": {"type": "string", "enum": ["observe", "click", "type", "select", "scroll", "back", "probe"]},
         **_XY, "text": {"type": "string"}, "enter": {"type": "boolean"},
         "label": {"type": "string"}, "ref": {"type": "integer"}, "link": {"type": "boolean"}}}},
    # Internal too: FreeClaw calls it when a message looks like it needs the
    # browser, so Chromium is up by the time the model's first step arrives.
    {"name": "warm", "description": "Internal: start the browser.",
     "inputSchema": {"type": "object", "properties": {}}},
    # Internal: src/watches.py reading a page it watches, in a tab of its own.
    {"name": "look", "description": "Internal: read a page in a spare tab.",
     "inputSchema": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}},
    {"name": "request_captcha_help",
     "description": "Hand the current page to the user to solve a CAPTCHA or human check. "
                    "End your turn after.\nreason: shown to them.",
     "inputSchema": {"type": "object", "properties": {"reason": {"type": "string"}}}},
]

TOOL_NAMES = frozenset(t["name"] for t in TOOLS)


# What is at x,y, for fast_step's probe: the control a click there would
# press (its nearest clickable ancestor), its label, and the form it would
# submit. "frame" when it's inside an iframe this page can't see into.
_PROBE_JS = r"""
([x, y]) => {
    const hit = document.elementFromPoint(x, y);
    if (!hit) return {};
    const el = hit.closest("a,button,input,select,textarea,label,summary,[role=button],[role=link]," +
                           "[role=menuitem],[role=tab],[role=option],[onclick]") || hit;
    const label = (s) => String(s || "").replace(/\s+/g, " ").trim().slice(0, 120);
    const form = el.form || el.closest("form");
    return {
        tag: el.tagName.toLowerCase(),
        text: label(el.getAttribute("aria-label") || el.innerText || el.value || el.title || el.alt),
        form: form ? label(form.getAttribute("aria-label") || form.id || form.action) : "",
        frame: hit.tagName === "IFRAME",
    };
}
"""


# The size of the scrollable panel under x,y, for scroll — or null when it's
# the page itself.
_PANEL_JS = r"""
([x, y]) => {
    let el = document.elementFromPoint(x, y);
    const page = document.scrollingElement;
    for (; el && el !== page && el !== document.body; el = el.parentElement) {
        const st = getComputedStyle(el);
        if (/(auto|scroll)/.test(st.overflowY + st.overflowX) &&
            (el.scrollHeight > el.clientHeight + 4 || el.scrollWidth > el.clientWidth + 4)) {
            return { h: el.clientHeight, w: el.clientWidth };
        }
    }
    return null;
}
"""


# What's on screen, for Browser.screen_ready: visible controls, their text,
# and how many visible images have loaded — and whether the page is still
# parsing. Only the viewport: below the fold may load for seconds more.
_SCREEN_JS = r"""
() => {
    const H = innerHeight, W = innerWidth;
    let n = 0, text = 0, images = 0;
    for (const el of document.querySelectorAll("a,button,input,select,textarea,img,[role=button],h1,h2,h3")) {
        const r = el.getBoundingClientRect();
        if (!r.width || !r.height || r.bottom <= 0 || r.top >= H || r.right <= 0 || r.left >= W) continue;
        n++;
        if (el.tagName === "IMG") { if (el.complete) images++; }
        else text += (el.innerText || el.value || "").length;
    }
    return [n + ":" + text + ":" + images, document.readyState];
}
"""
SCREEN_READY_SECONDS = 4
# fast_step's wait for a page change gives up this long after the last
# request the page started (or the action, if it started none); longer after
# a link, Enter or a dropdown, which are usually going somewhere.
CHANGE_IDLE_SECONDS = 0.4
CHANGE_IDLE_LEAVING_SECONDS = 1.0
# A scroll is over when nothing has scrolled for this long (Browser.scrolled).
SCROLL_QUIET_MS = 80
SCROLL_WAIT_MS = 600
_SCROLLED_JS = r"""
([quiet, most]) => new Promise((done) => {
    const t0 = performance.now();
    let last = t0;
    const moved = () => { last = performance.now(); };
    addEventListener("scroll", moved, {capture: true, passive: true});
    const end = () => { removeEventListener("scroll", moved, {capture: true}); done(); };
    const tick = () => {
        const now = performance.now();
        if (now - t0 >= most || (now - t0 >= 40 && now - last >= quiet)) end();
        else setTimeout(tick, 16);
    };
    setTimeout(tick, 16);
})
"""
# How often screen_ready looks: two looks this far apart showing the same
# screen is "stopped changing".
SCREEN_POLL_SECONDS = 0.07
# The beat after an action for whatever it set off to start (settle): a
# click's navigation or fetch starts within a frame or two, so a page that has
# started nothing by then isn't going anywhere, and one that has goes on to
# screen_ready at once, which waits for what it brings.
SETTLE_SECONDS = 0.08
# But a page can wait a moment before acting on a click (a script that
# navigates after a short timeout): until this long after the action, a
# request the page starts still sends settle back to wait for what it brings.
ACTED_WATCH_SECONDS = 0.25
# And at most this much waiting for the screen per tool call, however many
# times the call waits: a fast_step click waits after the click, then again
# when the page it reads is mid-navigation, and on ESPN — scores and ads
# that never stop moving — two clicks spent 10 and 12 seconds waiting.
READY_SECONDS_PER_CALL = SCREEN_READY_SECONDS


# Run in the page by `find`. Interactive elements first, then any element
# whose own text matches, so "the Sign in button" and "the paragraph that says
# 'out of stock'" are both findable. Points are clamped into the element's
# visible part, so a wide element half off-screen still gets an on-screen x,y.
_FIND_JS = r"""
(q) => {
  q = String(q || "").toLowerCase().replace(/\s+/g, " ").trim();
  if (!q) return [];
  const W = innerWidth, H = innerHeight;
  const INTERACTIVE = 'a[href],button,input,select,textarea,summary,label,[role=button],' +
    '[role=link],[role=tab],[role=menuitem],[role=checkbox],[role=radio],[role=option],' +
    '[role=combobox],[role=textbox],[role=searchbox],[role=switch],[onclick],[contenteditable=""],' +
    '[contenteditable=true]';
  const clean = (s) => String(s || "").replace(/\s+/g, " ").trim();
  const label = (el) => {
    const bits = [el.getAttribute("aria-label"), el.getAttribute("placeholder"),
                  el.getAttribute("title"), el.getAttribute("alt")];
    if (el.tagName === "INPUT" && /^(button|submit|reset)$/i.test(el.type)) bits.push(el.value);
    if (el.labels && el.labels.length) bits.push(el.labels[0].innerText);
    bits.push(el.innerText);
    return [...new Set(bits.map(clean).filter(Boolean))].join(" ");
  };
  const kind = (el) => {
    const role = el.getAttribute("role");
    if (role) return role;
    const tag = el.tagName.toLowerCase();
    if (tag === "a") return "link";
    if (tag === "input") return (el.type || "text") === "text" ? "text field" : el.type + " field";
    if (tag === "textarea") return "text field";
    if (tag === "select") return "dropdown";
    if (/^(button|label|summary)$/.test(tag)) return tag;
    return /^h[1-6]$/.test(tag) ? "heading" : "text";
  };
  const seen = new Set(), out = [];
  window.__fcFound = [];
  const add = (el, text, interactive) => {
    if (seen.has(el) || out.length >= 40) return;
    seen.add(el);
    const r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return;
    const st = getComputedStyle(el);
    if (st.visibility === "hidden" || st.display === "none" || +st.opacity === 0) return;
    const x = Math.round((Math.max(r.left, 0) + Math.min(r.right, W)) / 2);
    const y = Math.round((Math.max(r.top, 0) + Math.min(r.bottom, H)) / 2);
    // On screen means really showing there: in the window, and not cut off
    // by a scrolled list it sits in (what's at its middle is it).
    const inWindow = r.bottom > 0 && r.right > 0 && r.top < H && r.left < W;
    const top = inWindow ? document.elementFromPoint(x, y) : null;
    const onScreen = !!top && (top === el || el.contains(top) || top.contains(el));
    window.__fcFound.push(el);
    out.push({ kind: kind(el), text: text.slice(0, 70), x, y, onScreen, interactive,
               index: window.__fcFound.length - 1,
               where: r.bottom <= 0 ? "above" : r.top >= H ? "below" : "" });
  };
  for (const el of document.querySelectorAll(INTERACTIVE)) {
    const text = label(el);
    if (text.toLowerCase().includes(q)) add(el, text, true);
  }
  const walker = document.createTreeWalker(document.body || document.documentElement,
                                           NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n && out.length < 40; n = walker.nextNode()) {
    if (!n.nodeValue || !n.nodeValue.toLowerCase().includes(q)) continue;
    const el = n.parentElement;
    if (!el || /^(SCRIPT|STYLE|NOSCRIPT)$/.test(el.tagName)) continue;
    const owner = el.closest(INTERACTIVE);
    if (owner) add(owner, label(owner), true);
    else add(el, clean(el.innerText || n.nodeValue), false);
  }
  out.sort((a, b) => (b.onScreen - a.onScreen) || (b.interactive - a.interactive) || (a.y - b.y));
  return out.slice(0, 12);
}
"""


# What the fast loop (FreeClaw's browser_do, src/agent.py) reads instead of a
# screenshot: the page's headings, the start of its visible text, and every
# control on screen — kind, label, where to click, a field's current value —
# numbered. Same idea of a control as _FIND_JS, without a query. On-screen
# first, then a few just below the fold so "scroll down" has something to
# point at.
_WORDS_JS = r"""
(max) => {
  // The text on screen as rows, top to bottom: pieces at the same height are
  // one row (a table's cells, a card's label and price), split by " | ".
  const rows = [], W = innerWidth, H = innerHeight, range = document.createRange();
  const walk = document.createTreeWalker(document.body || document.documentElement, NodeFilter.SHOW_TEXT);
  let n, seen = 0, size = 0;
  while ((n = walk.nextNode()) && seen < 6000 && size < max * 3) {
    const text = n.nodeValue.replace(/\s+/g, " ").trim(), el = n.parentElement;
    if (!text || !el || /^(SCRIPT|STYLE|NOSCRIPT|TEMPLATE|OPTION)$/.test(el.tagName)) continue;
    seen++;
    range.selectNodeContents(n);
    const r = range.getBoundingClientRect();
    if (r.width < 2 || r.height < 2 || r.bottom <= 0 || r.top >= H || r.right <= 0 || r.left >= W) continue;
    if (el.checkVisibility && !el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) continue;
    // Which block it sits in: words of one sentence split by a link stay
    // together, cells and columns come apart.
    const block = el.closest("td,th,li,p,div,section,article,h1,h2,h3,h4,h5,h6,button,label,dt,dd") || el;
    rows.push({ y: r.top + Math.min(r.height, 24) / 2, x: r.left, text, block });
    size += text.length;
  }
  rows.sort((a, b) => a.y - b.y || a.x - b.x);
  const lines = [];
  let line = null;
  for (const r of rows) {
    if (line && Math.abs(r.y - line.y) <= 7) line.bits.push(r);
    else lines.push(line = { y: r.y, bits: [r] });
  }
  return lines.map((l) => {
    l.bits.sort((a, b) => a.x - b.x);
    return l.bits.map((b, i) => (i ? (b.block === l.bits[i - 1].block ? " " : " | ") : "") + b.text).join("");
  }).join("\n");
}
"""


def clip_words(text, most):
    """The first `most` characters of `text`, saying so when there were more."""
    text = str(text or "").strip()
    return text if len(text) <= most else text[:most].rstrip() + "… [cut: read_text has the rest]"


_ELEMENTS_JS = r"""
() => {
  const W = innerWidth, H = innerHeight;
  const INTERACTIVE = 'a[href],button,input:not([type=hidden]),select,textarea,summary,' +
    '[role=button],[role=link],[role=tab],[role=menuitem],[role=checkbox],[role=radio],' +
    '[role=option],[role=combobox],[role=textbox],[role=searchbox],[role=switch],[onclick],' +
    '[contenteditable=""],[contenteditable=true]';
  const clean = (s) => String(s || "").replace(/\s+/g, " ").trim();
  const label = (el) => {
    const bits = [el.getAttribute("aria-label"), el.getAttribute("placeholder"),
                  el.getAttribute("title"), el.getAttribute("alt")];
    if (el.tagName === "INPUT" && /^(button|submit|reset)$/i.test(el.type)) bits.push(el.value);
    if (el.labels && el.labels.length) bits.push(el.labels[0].innerText);
    bits.push(el.innerText);
    const img = el.querySelector && el.querySelector("img[alt]");
    if (img) bits.push(img.getAttribute("alt"));
    return [...new Set(bits.map(clean).filter(Boolean))].join(" ").slice(0, 60);
  };
  const kind = (el) => {
    const tag = el.tagName.toLowerCase();
    // The tag decides for form controls whatever their role says: a <select>
    // with role=combobox is still picked from, an <input> one still typed in.
    if (tag === "select") return "dropdown";
    const role = el.getAttribute("role");
    if (role && tag !== "input" && tag !== "textarea") return role;
    if (tag === "a") return "link";
    if (tag === "input") {
      const t = (el.type || "text").toLowerCase();
      return /^(text|search|email|tel|url|number|password)$/.test(t) ? (t === "search" ? "searchbox" : "text field")
           : t === "checkbox" || t === "radio" ? t : t + " button";
    }
    if (tag === "textarea") return "text field";
    if (tag === "select") return "dropdown";
    return tag;
  };
  // Which part of the page a control sits in — "Filters", "Sort", the nav —
  // from the nearest labelled ancestor or the heading above it in its
  // section. A bare "Price" means nothing until it's "Price (in: Filters)".
  const area = (el) => {
    let node = el.parentElement;
    for (let depth = 0; node && depth < 12; depth++, node = node.parentElement) {
      const by = node.getAttribute("aria-labelledby");
      const byEl = by && document.getElementById(by.split(" ")[0]);
      const named = node.getAttribute("aria-label") || (byEl && byEl.innerText) || (node.tagName === "FIELDSET" &&
        node.querySelector("legend") && node.querySelector("legend").innerText);
      if (named) return clean(named).slice(0, 40);
      const h = node.querySelector(":scope > h2, :scope > h3, :scope > h4, :scope > header");
      if (h && !h.contains(el)) return clean(h.innerText).slice(0, 40);
      if (/^(NAV|HEADER|FOOTER|ASIDE)$/.test(node.tagName)) return node.tagName.toLowerCase();
    }
    return "";
  };
  document.querySelectorAll("[data-fc-ref]").forEach(e => e.removeAttribute("data-fc-ref"));
  const out = [], below = [], above = [], seen = new Set(), refs = [];
  for (const el of document.querySelectorAll(INTERACTIVE)) {
    if (seen.has(el)) continue;
    seen.add(el);
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) continue;
    const st = getComputedStyle(el);
    if (st.visibility === "hidden" || st.display === "none" || +st.opacity === 0) continue;
    const text = label(el);
    const k = kind(el);
    if (!text && !/field|box|dropdown|combobox/.test(k)) continue;
    const x = Math.round((Math.max(r.left, 0) + Math.min(r.right, W)) / 2);
    const y = Math.round((Math.max(r.top, 0) + Math.min(r.bottom, H)) / 2);
    const item = { kind: k, text, x, y };
    const where = area(el);
    if (where && where.toLowerCase() !== text.toLowerCase()) item.area = where;
    if (el.tagName === "SELECT") {
      item.options = [...el.options].map(o => clean(o.text)).filter(Boolean).slice(0, 12);
      item.value = clean(el.options[el.selectedIndex] ? el.options[el.selectedIndex].text : "");
    }
    if (el.value && el.tagName !== "SELECT" && /field|box|combobox/.test(k)) item.value = clean(el.value).slice(0, 60);
    if (el.checked) item.checked = true;
    if (el.disabled || el.getAttribute("aria-disabled") === "true") item.disabled = true;
    if (r.right <= 0 || r.left >= W) continue;
    // Generous caps: a shop's header and nav alone can be 70 controls, and
    // the filter the goal needs comes after them. Jev reads 150 options in
    // one call as easily as 15.
    let list = null;
    if (r.bottom > 0 && r.top < H) { if (out.length < 130) list = out; }
    else if (r.top >= H && r.top < 3 * H) { item.below = true; list = below; }
    else if (r.bottom <= 0 && r.bottom > -2 * H) { item.above = true; list = above; }
    if (!list) continue;
    list.push(item);
    // Stamped so a later step can find this very element again — by
    // position alone a dropdown a shop has drawn its own box over is the
    // box, not the <select>, and a control below the screen has no
    // position worth clicking until it's scrolled to.
    item.ref = refs.length + 1;
    refs.push(el);
    el.setAttribute("data-fc-ref", String(item.ref));
  }
  // The same control repeated per card — "Propose Trade" under each team,
  // "Add to cart" under each product — is told apart by its card's title.
  // Without it the copies read alike (and the fast loop keeps only the first),
  // so it proposed a trade to the first team on the page, not the one asked.
  // The card is the largest ancestor holding no other copy; its title, the
  // first piece of text in it that isn't the control's own.
  const items = out.concat(below, above);
  const groups = new Map();
  items.forEach(item => {
    const key = item.kind + "\u0000" + item.text.toLowerCase();
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(item);
  });
  for (const copies of groups.values()) {
    if (copies.length < 2) continue;
    const els = copies.map(item => refs[item.ref - 1]);
    copies.forEach((item, i) => {
      let card = els[i];
      while (card.parentElement && card.parentElement !== document.body &&
             !els.some((other, j) => j !== i && card.parentElement.contains(other))) {
        card = card.parentElement;
      }
      if (card === els[i]) return;
      const own = item.text.toLowerCase();
      const walk = document.createTreeWalker(card, NodeFilter.SHOW_TEXT);
      for (let n = walk.nextNode(); n; n = walk.nextNode()) {
        const line = clean(n.nodeValue);
        if (line.length < 2 || els[i].contains(n) || own.includes(line.toLowerCase())) continue;
        const parent = n.parentElement;
        if (parent && /^(SCRIPT|STYLE)$/.test(parent.tagName)) continue;
        item.area = line.slice(0, 40);
        break;
      }
    });
  }
  const headings = [...document.querySelectorAll("h1,h2,h3")].map(h => clean(h.innerText))
    .filter(Boolean).slice(0, 8);
  const text = clean(document.body ? document.body.innerText : "").slice(0, 700);
  // A human check over the page (PerimeterX, reCAPTCHA, hCaptcha,
  // Cloudflare): invisible in the controls, and nothing the loop can do.
  const check = document.querySelector(
    'iframe[id*="captcha" i], iframe[src*="captcha" i], iframe[title*="challenge" i], ' +
    'iframe[src*="challenges.cloudflare.com"], #px-captcha, .g-recaptcha, .h-captcha, #cf-challenge-running');
  const shown = check && (() => { const r = check.getBoundingClientRect();
    return r.width > 50 && r.height > 50 && getComputedStyle(check).visibility !== "hidden"; })();
  const human = /press (&|and) hold|verify (that )?you are (a )?human|are you a robot|unusual traffic/i
    .test(text);
  // Below the screen, only the nearest: a sidebar filter just under the fold
  // is worth offering, the thirtieth product further down is not.
  // Above it too: scroll down a results page and its sort control is gone
  // from view — and from the choices, so a "Price" filter got picked instead.
  below.sort((a, b) => a.y - b.y);
  above.sort((a, b) => b.y - a.y);
  return { headings, text, elements: out.concat(below.slice(0, 30), above.slice(0, 15)),
           blocker: (shown || human) ? "human check" : "" };
}
"""


# ── the browser ──────────────────────────────────────────────

class Browser:
    """One Chromium, its context, and the page the agent is on.

    Everything runs on the server's one asyncio loop; tool calls are
    serialised by the caller, while the live view runs beside them."""

    def __init__(self, emit):
        self._emit = emit                # (event, params) -> notification
        self.pw = self.browser = self.context = None
        self.page = None
        self.mouse = (VIEWPORT["width"] / 2, VIEWPORT["height"] / 2)
        self.new_tab = False             # a tab opened since the last report
        self._looking = False            # look() is reading a page in a tab of its own
        self._look_pages = []
        self._launch_lock = asyncio.Lock()
        # The page's own data requests still out (page -> {request: started}),
        # for screen_ready: an app page (ESPN Fantasy, Gmail) draws its shell
        # first — signed-out header and all — and its data a second later.
        self._pending = {}
        # The page's own scripts and data its site's bot protection refused
        # since it last navigated (page -> count): see CHALLENGED_TYPES.
        self._challenged = {}
        # When the page last started any request (page -> monotonic time):
        # after an action, whether it set anything off.
        self._last_request = {}
        self._last_data = {}             # page -> when it last asked its own site for a page or data
        # One DevTools session per page for screenshots (page -> session).
        self._shot_cdp = {}
        # What the screen looked like when screen_ready last found it ready
        # (page -> (look, when)), so a call that only looks can skip the wait.
        self._ready_seen = {}
        self._looking_only = False       # settle(acted=False) under way
        # Screen waiting left for the tool call under way; None outside one.
        self._ready_left = None
        # Where the download tool saves: the user's files folder, from the
        # environment (a shared host is told per user instead).
        self.download_dir = (os.environ.get("FC_BROWSER_DOWNLOAD_DIR") or "").strip()
        # Set by the download tool while it waits for a click to start a file.
        self._want_download = None
        # The cookies as last loaded or saved (key -> (value, expires)), for
        # login_changes; empty when it started without saved logins.
        self._jar = {}

        # The live view.
        self.watch_until = 0.0
        self._watch_task = None
        self._last_url = ""

        # The person driving it instead of the agent; see Server._control.
        self.control_until = 0.0
        self._cdp = None
        self._cast_page = None
        self._cast_hd = False            # the screencast running is the HD one
        self._sharpen = None             # the sharp frame waiting for the page to be still
        self._cast_sharp = False         # the frames running are the sharp ones
        self._cast_fresh = False         # the next frame answers a (re)start

    # ── lifecycle ──

    def watched(self):
        return time.monotonic() < self.watch_until

    def controlled(self):
        return time.monotonic() < self.control_until

    def alive(self):
        try:
            return self.browser is not None and self.browser.is_connected()
        except Exception:                                    # noqa: BLE001
            return False

    async def ensure(self):
        """The page to act on, launching Chromium the first time and again if
        it went away (a crash, or the last tab closed itself)."""
        async with self._launch_lock:
            if not self.alive():
                await self._launch()
                self._jar = {}
                try:
                    self.note_jar(await self.context.cookies())
                except Exception:                            # noqa: BLE001 — nothing saved early, then
                    pass
            page = self.current()
            if page is None:
                page = await self.context.new_page()
                self.page = page
                self.new_tab = False          # ours, not one the site opened
            return page

    async def _launch(self):
        from playwright.async_api import async_playwright

        await self.close()
        state = _state_path()
        self.pw = await async_playwright().start()
        try:
            self.browser = await self.pw.chromium.launch(**headful_launch())
        except Exception as e:                               # noqa: BLE001 — headless will do
            _log(f"couldn't launch a headful chromium ({e}); running headless")
            _stop_xvfb()
            self.browser = await self.pw.chromium.launch(**launch_kwargs(headless=True))
        try:
            self.context = await self.browser.new_context(**context_kwargs(self.browser, state))
        except Exception as e:                               # noqa: BLE001 — degrade, don't die
            # A corrupt or truncated auth.json shouldn't cost the user their
            # browser entirely; it should cost them their logins, which they
            # can redo from the Browser app.
            if not state:
                raise
            _log(f"couldn't load saved logins from {state} ({e}); continuing signed out")
            self.context = await self.browser.new_context(**context_kwargs(self.browser))
            state = None
        await self.context.add_init_script(OFFSCREEN_ANIMATION_PAUSE_JS)
        await self.context.add_init_script(NO_PASSKEYS_JS)
        self.context.on("page", self._on_page)
        self.page = await self.context.new_page()
        self.new_tab = False
        self.mouse = (VIEWPORT["width"] / 2, VIEWPORT["height"] / 2)
        _log(f"chromium ready ({'with saved logins' if state else 'signed out'})")
        if self.watched():
            self._start_watching()

    def note_jar(self, cookies):
        """`cookies` are what the saved logins now hold."""
        self._jar = {_cookie_key(c): (c.get("value"), c.get("expires") or 0) for c in cookies or ()}

    async def login_changes(self):
        """The cookies that are new or renewed since the logins were loaded or
        last saved. Nothing when it started without any: a sign-in is saved
        by handing back, and browsing signed out isn't one. A cookie that
        went isn't reported; the saved one stays."""
        if not self._jar or not self.alive():
            return []
        cookies = await self.context.cookies()

        def changed(c):
            was = self._jar.get(_cookie_key(c))
            return (was is None or was[0] != c.get("value")
                    or abs((c.get("expires") or 0) - was[1]) > 3600)

        out = [c for c in cookies if changed(c)]
        self.note_jar(cookies)
        return out

    async def close(self):
        await self._stop_cast()
        for target, method in ((self.context, "close"), (self.browser, "close"),
                               (self.pw, "stop")):
            if target is None:
                continue
            try:
                await getattr(target, method)()
            except Exception:                                # noqa: BLE001 — teardown
                pass
        self.pw = self.browser = self.context = self.page = None
        _stop_xvfb()

    def _on_page(self, page):
        """Follow a tab the page opened: target=_blank links and sign-in
        popups land there, and it's nearly always where the agent needs to be."""
        if self._looking:
            # look()'s own tab, or something it opened: the agent stays where it is.
            self._look_pages.append(page)
            self._track_requests(page)
            page.on("download", self._on_download)
            return
        self.page = page
        self.new_tab = True
        self._track_requests(page)
        page.on("download", self._on_download)
        asyncio.ensure_future(self._trim_tabs(page))

    def _on_download(self, download):
        """A page started a file. The download tool, when it's waiting for
        one, takes it; any other is deleted at once, so a page can't fill the
        disk by starting downloads."""
        want = self._want_download
        if want is not None and not want.done():
            want.set_result(download)
            return
        asyncio.ensure_future(self._drop(download))

    @staticmethod
    async def _drop(download):
        try:
            await download.delete()
        except Exception:                                    # noqa: BLE001 — the browser closed first
            pass

    def _track_requests(self, page):
        """Count the page's own document, fetch and XHR requests while
        they're out. Same site only: ads and trackers poll forever and
        aren't what the page is waiting for."""
        pending = self._pending.setdefault(page, {})

        def started(request):
            self._last_request[page] = time.monotonic()
            try:
                if request.resource_type in ("document", "fetch", "xhr") and \
                        _site(request.url) == _site(page.url or request.url):
                    pending[request] = self._last_data[page] = time.monotonic()
            except Exception:                                # noqa: BLE001
                pass

        def ended(request):
            pending.pop(request, None)

        def answered(response):
            try:
                if response.status == 403 and response.request.resource_type in CHALLENGED_TYPES \
                        and (response.headers.get("cf-mitigated") or "").lower() == "challenge" \
                        and _site(response.url) == _site(page.url or response.url):
                    self._challenged[page] = self._challenged.get(page, 0) + 1
            except Exception:                                # noqa: BLE001
                pass

        def navigated(frame):
            if frame == page.main_frame:
                self._challenged.pop(page, None)

        page.on("request", started)
        page.on("requestfinished", ended)
        page.on("requestfailed", ended)
        page.on("response", answered)
        page.on("framenavigated", navigated)
        page.on("close", lambda *_: (self._pending.pop(page, None), self._last_request.pop(page, None),
                                     self._challenged.pop(page, None), self._last_data.pop(page, None),
                                     self._shot_cdp.pop(page, None), self._ready_seen.pop(page, None)))

    async def scrolled(self, page):
        """Once a wheel's scrolling has stopped: no scroll event anywhere in
        the page for SCROLL_QUIET_MS, at most SCROLL_WAIT_MS (a smooth scroll
        runs ~150-300ms; one that ended at an edge never starts)."""
        try:
            await asyncio.wait_for(page.evaluate(_SCROLLED_JS, [SCROLL_QUIET_MS, SCROLL_WAIT_MS]),
                                   SCROLL_WAIT_MS / 1000 + 1)
        except Exception:                                    # noqa: BLE001 — mid-navigation
            await asyncio.sleep(0.2)

    def data_since(self, page, when):
        """Whether the page has asked its own site for a page or data since
        `when` (not scripts, images, or ads)."""
        return self._last_data.get(page, 0.0) >= when

    def requested_since(self, page, when):
        """Whether the page has started any request since `when`."""
        return self._last_request.get(page, 0.0) >= when

    def challenged(self, page):
        """Whether the site's bot protection has refused this page's own
        scripts or data since it loaded (CHALLENGED_TYPES)."""
        return bool(self._challenged.get(page))

    def loading_data(self, page, recent=3.0):
        """Whether the page has its own requests out that started in the last
        `recent` seconds (older ones are long polls, not loading)."""
        now = time.monotonic()
        return any(now - t < recent for t in list(self._pending.get(page, {}).values()))

    async def clear_checks(self):
        """Clear the bot check of the site on screen: its check cookies out of
        the jar, and the page reopened in a fresh tab, which also leaves
        behind whatever the check kept in the old tab's session storage — a
        new browser is what got ESPN to check afresh, and this is the part of
        one that mattered. (site, cookies removed); the site is "" when
        there's no web page to clear."""
        page = await self.ensure()
        url = page.url
        if not url.lower().startswith(_SCHEMES):
            return "", 0
        site = _site(url)
        stale = [c for c in await self.context.cookies()
                 if is_check_cookie(c.get("name", ""))
                 and (c.get("domain", "").lstrip(".").lower() == site
                      or c.get("domain", "").lower().endswith("." + site))]
        for c in stale:
            try:
                await self.context.clear_cookies(name=c["name"], domain=c["domain"],
                                                 path=c.get("path") or "/")
            except TypeError:
                # A Playwright before 1.43 clears only everything: do that and
                # put the rest back.
                keep = [k for k in await self.context.cookies() if k not in stale]
                await self.context.clear_cookies()
                await self.context.add_cookies(keep)
                break
        fresh = await self.context.new_page()
        self.page, self.new_tab = fresh, False       # ours, not one the site opened
        try:
            await page.close()
        except Exception:                                    # noqa: BLE001 — already gone
            pass
        await fresh.goto(url, wait_until="commit", timeout=30000)
        return site, len(stale)

    async def look(self, url, seconds=LOOK_SECONDS):
        """Read `url` in a tab of its own, leaving the agent's where they are:
        {"text", "status", "check"}, or {"error"}. The caller holds the browser."""
        deadline = time.monotonic() + seconds
        await self.ensure()
        status = [None]
        self._looking, self._look_pages = True, []
        try:
            page = await self.context.new_page()

            def answered(response):
                try:
                    if response.request.is_navigation_request() and response.frame == page.main_frame:
                        status[0] = response.status
                except Exception:                            # noqa: BLE001
                    pass
            page.on("response", answered)
            try:
                await page.goto(url, wait_until="domcontentloaded",
                                timeout=max(1000, (deadline - time.monotonic()) * 700))
            except Exception as e:                           # noqa: BLE001
                if status[0] is None:
                    return {"error": "the site didn't answer" if "imeout" in str(e) else "the page wouldn't load"}
            # Read until the text stops growing. Once down the page and back,
            # for what's only drawn when it's reached.
            started, text, same, scrolled = time.monotonic(), "", 0, False
            while time.monotonic() < deadline:
                await asyncio.sleep(0.7)
                try:
                    now = await page.evaluate("() => document.body ? document.body.innerText : ''")
                except Exception:                            # noqa: BLE001 — mid-navigation
                    same = 0
                    continue
                same = same + 1 if now == text else 0
                text = now
                waited = time.monotonic() - started
                refused = (status[0] or 200) >= 400
                if same < 2 or waited < (8 if refused or len(text) < 200 else 2):
                    continue
                if scrolled or refused:
                    break
                scrolled, same = True, 0
                try:
                    await page.evaluate("async () => { window.scrollTo(0, document.body.scrollHeight);"
                                        " await new Promise(r => setTimeout(r, 400)); window.scrollTo(0, 0); }")
                except Exception:                            # noqa: BLE001
                    pass
            # A check's words or frame alone aren't one: many ordinary pages
            # carry an unseen reCAPTCHA. On a refused or nearly empty page they are.
            check = False
            if (status[0] or 200) >= 400 or len(text) < 1500:
                try:
                    check = bool(await page.evaluate(_CHECK_JS))
                except Exception:                            # noqa: BLE001
                    pass
            return {"text": text[:LOOK_TEXT], "status": status[0], "check": check}
        finally:
            opened, self._look_pages = self._look_pages, []
            for p in opened:
                try:
                    await asyncio.wait_for(p.close(), 5)
                except Exception:                            # noqa: BLE001 — already gone
                    pass
            self._looking = False

    async def _trim_tabs(self, keep):
        """Close the oldest tabs past MAX_TABS — never `keep`, the one just
        opened."""
        try:
            pages = [p for p in self.context.pages if not p.is_closed()]
        except Exception:                                    # noqa: BLE001 — context closing
            return
        for page in pages[:max(0, len(pages) - MAX_TABS)]:
            if page is keep:
                continue
            try:
                await page.close()
            except Exception:                                # noqa: BLE001 — already gone
                pass

    async def purge(self):
        """Have every page give back what it can: caches dropped and garbage
        collected, as Chromium does when the machine runs short of memory."""
        if not self.alive():
            return
        try:
            pages = [p for p in self.context.pages if not p.is_closed()]
        except Exception:                                    # noqa: BLE001
            return
        _log(f"idle: purging {len(pages)} page(s)")
        for page in pages:
            try:
                cdp = await page.context.new_cdp_session(page)
                await cdp.send("Memory.simulatePressureNotification", {"level": "critical"})
                await cdp.send("HeapProfiler.collectGarbage")
                await cdp.detach()
            except Exception:                                # noqa: BLE001 — page mid-navigation
                pass

    def current(self):
        """The page being driven, falling back to the newest open one when it
        closed under us (a popup that closes itself after signing in)."""
        if self.page is not None:
            try:
                if not self.page.is_closed():
                    return self.page
            except Exception:                                # noqa: BLE001
                pass
        pages = []
        if self.context is not None:
            try:
                pages = [p for p in self.context.pages if not p.is_closed()]
            except Exception:                                # noqa: BLE001
                pages = []
        self.page = pages[-1] if pages else None
        return self.page

    # ── looking ──

    async def settle(self, quick=False, acted=True, defer_late=False):
        """Give whatever the action set off a moment to land: a click starts
        its navigation a beat later, and a screenshot taken at once shows the
        page being left. Then wait for what's on screen to be ready — not
        the whole page: a shop keeps loading below the fold for seconds
        after the part anyone can see or click is there.

        The beat is at most SETTLE_SECONDS, over as soon as the page starts a
        request. With acted=False (a screenshot, read_text, find: nothing was
        done to the page since it was last looked at) there's no beat at all."""
        if acted:
            started = time.monotonic()
            deadline = started + SETTLE_SECONDS
            while time.monotonic() < deadline:
                page = self.current()
                if page is not None and self.requested_since(page, started):
                    break
                await asyncio.sleep(0.03)
        page = self.current()
        if page is None:
            return
        if quick:
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=8000)
            except Exception:                                # noqa: BLE001
                pass
            return
        self._looking_only = not acted
        try:
            await self.screen_ready(page)
            if acted:
                self._late = (started + ACTED_WATCH_SECONDS, time.monotonic(), page.url)
                if not defer_late:
                    await self.late_start()
        finally:
            self._looking_only = False

    async def late_start(self):
        """Ready already, but soon after the action: watch the rest of
        ACTED_WATCH_SECONDS for the page starting something after all, and
        wait for what it brings. True if it did. (settle(defer_late=True)
        leaves this to the caller, to look at the page meanwhile.)"""
        late, self._late = getattr(self, "_late", None), None
        if late is None:
            return False
        deadline, ready_at, url = late
        while True:
            page = self.current()
            if page is None:
                return False
            # A new page or the page's own data, not the scripts and pictures
            # a click on a search box can fetch without changing anything.
            if page.url != url or self.data_since(page, ready_at):
                await self.screen_ready(page)
                return True
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(0.03)

    async def screen_ready(self, page, limit=SCREEN_READY_SECONDS):
        """Until the page's own data has arrived and the viewport stops
        changing: about the same controls and text on screen two looks in a
        row. A page still parsing needs a
        screenful of controls to count as ready, so its first skeleton
        doesn't; a busy one is ready when two looks differ by a few percent
        (a shop's images keep popping in around what can be clicked). Gives
        up after `limit` seconds, or what's left of the tool call's
        READY_SECONDS_PER_CALL — a page that never settles (a ticker, a
        carousel) is read as it is."""
        if self._ready_left is not None:
            limit = min(limit, self._ready_left)
        started = time.monotonic()
        try:
            await self._screen_ready(page, started + limit)
        finally:
            if self._ready_left is not None:
                self._ready_left = max(0.0, self._ready_left - (time.monotonic() - started))

    async def _screen_ready(self, page, deadline):
        def close(a, b):
            return abs(a - b) <= max(2, 0.05 * max(a, b))

        def ready(look):
            self._ready_seen[page] = (look, time.monotonic())

        # A call that only looks, at a page that has started nothing since it
        # was last found ready and shows the same screen: ready on one look.
        before = self._ready_seen.get(page) if getattr(self, "_looking_only", False) else None
        last = None
        while time.monotonic() < deadline:
            try:
                # Bounded too: mid-navigation, evaluate waits for the next
                # document, which on a busy page is seconds away.
                seen, state = await asyncio.wait_for(
                    page.evaluate(_SCREEN_JS), max(0.05, deadline - time.monotonic()))
                count, text, images = (int(v) for v in seen.split(":"))
            except Exception:                                # noqa: BLE001 — mid-navigation
                seen, state, count = None, "loading", 0
                page = self.current() or page
            if before and seen == before[0] and state == "complete" \
                    and not self.requested_since(page, before[1]) and not self.loading_data(page):
                ready(seen)
                return
            before = None
            if seen and count and last:
                same = seen == last[0]
                near = count >= 15 and close(count, last[1]) and close(text, last[2])
                if ((same and (count >= 15 or state != "loading")) or near) \
                        and not self.loading_data(page):
                    ready(seen)
                    return
            last = (seen, count, text) if seen else None
            await asyncio.sleep(SCREEN_POLL_SECONDS)

    async def shot(self):
        """The page as the model sees it, base64 JPEG. Retried once: in the
        middle of a navigation there's no renderer to capture."""
        for attempt in (0, 1):
            page = self.current()
            if page is None:
                return None
            try:
                if SHOT_SCALE < 1:
                    return await self._scaled_shot(page)
                data = await page.screenshot(type="jpeg", quality=SHOT_QUALITY,
                                             caret="initial", timeout=10000)
                return base64.b64encode(data).decode("ascii")
            except Exception as e:                           # noqa: BLE001
                if attempt:
                    _log(f"screenshot failed: {e}")
                    return None
                await self.settle(quick=True)
        return None

    async def _scaled_shot(self, page):
        """The viewport at SHOT size. page.screenshot can't scale, so Chrome's
        own capture, clipped to what's showing — the clip is in document
        coordinates, so it starts at the scroll position. One DevTools session
        per page, kept: opening and closing one was two round trips a shot."""
        cdp = self._shot_cdp.get(page)
        if cdp is None:
            cdp = await page.context.new_cdp_session(page)
            self._shot_cdp[page] = cdp
        try:
            view = (await cdp.send("Page.getLayoutMetrics")).get("cssVisualViewport") or {}
            shot = await asyncio.wait_for(cdp.send("Page.captureScreenshot", {
                "format": "jpeg", "quality": SHOT_QUALITY,
                "clip": {"x": view.get("pageX", 0), "y": view.get("pageY", 0),
                         "width": VIEWPORT["width"], "height": VIEWPORT["height"],
                         "scale": SHOT_SCALE}}), 10)
            return shot.get("data") or None
        except Exception:
            # A session the page's navigation left behind: the next shot opens a new one.
            self._shot_cdp.pop(page, None)
            try:
                await cdp.detach()
            except Exception:                                # noqa: BLE001 — already gone
                pass
            raise

    async def where(self):
        page = self.current()
        if page is None:
            return {"url": "", "title": ""}
        try:
            title = await page.title()
        except Exception:                                    # noqa: BLE001 — mid-navigation
            title = ""
        return {"url": page.url, "title": title}

    async def words(self):
        """The text in view, row by row, or ""."""
        page = self.current()
        if page is None or not WORDS_MAX:
            return ""
        try:
            return str(await page.evaluate(_WORDS_JS, WORDS_MAX) or "")
        except Exception:                                    # noqa: BLE001 — mid-navigation
            return ""

    async def extent(self):
        """Where the view is on the page, as a line for the model, or "" when
        the whole page fits. A screenshot shows one screen of it; this says
        whether there's more, and how much, above or below."""
        page = self.current()
        if page is None:
            return ""
        try:
            y, vh, h = await page.evaluate(
                "() => { const e = document.scrollingElement || document.documentElement;"
                " return [scrollY, innerHeight, Math.max(e.scrollHeight, document.body ? document.body.scrollHeight : 0)]; }")
        except Exception:                                    # noqa: BLE001 — mid-navigation
            return ""
        return extent_line(y, vh, h)

    # ── the mouse ──

    async def glide(self, x, y):
        """Move the mouse to x,y. Watched, it travels — the viewer animates the
        same path — so the person sees where it's going before it clicks."""
        page = self.current()
        if self.watched():
            self._emit("cursor", {"x": x, "y": y, "kind": "move", "ms": int(CURSOR_GLIDE * 1000)})
            started = time.monotonic()
            await page.mouse.move(x, y, steps=4)
            # The glide's length in all, the moves' own time included.
            await asyncio.sleep(max(0.0, CURSOR_GLIDE - (time.monotonic() - started)))
        else:
            await page.mouse.move(x, y)
        self.mouse = (x, y)

    def mark(self, kind):
        """A press or release, for the viewer to draw where the cursor is."""
        x, y = self.mouse
        self._emit("cursor", {"x": x, "y": y, "kind": kind})

    # ── the live view ──

    def watch(self, seconds):
        """FreeClaw has someone watching: send frames for the next `seconds`.
        Renewed every few seconds while they are; lapses on its own when they
        stop, or when FreeClaw does."""
        try:
            seconds = float(seconds)
        except (TypeError, ValueError):
            seconds = 10.0
        seconds = min(max(seconds, 0.0), MAX_WATCH_LEASE)
        self.watch_until = time.monotonic() + seconds
        # Every renewal, not only the first: if the loop ever ended early (an
        # error from a page going away at the wrong moment), a viewer that
        # kept renewing never let the lease lapse, so nothing started it
        # again and the picture stayed frozen. A no-op while it's running.
        if seconds:
            self._start_watching()

    def _start_watching(self):
        if self._watch_task is None or self._watch_task.done():
            self._watch_task = asyncio.ensure_future(self._watch_loop())

    async def _watch_loop(self):
        """Keeps the screencast on whichever page is current while watched,
        and stops it once the lease lapses. Doesn't launch a browser: someone
        opening the viewer isn't a reason to start Chromium."""
        first = True
        try:
            while self.watched():
                if self.alive():
                    page = self.current()
                    if page is not None and (page is not self._cast_page
                                             or self._cast_hd != self.controlled()):
                        # A new page, or the person took control or gave it back.
                        await self._cast(page)
                        first = True
                    if first and page is not None:
                        # A still page sends no screencast frame until it next
                        # repaints, so the viewer gets one to start from.
                        first = False
                        await self._send_still(page)
                        self._emit("live", await self.where())
                    elif page is not None and page.url != self._last_url:
                        # Somewhere new with no tool call to say so: a link
                        # the person clicked, or a redirect after signing in.
                        self._emit("live", await self.where())
                    if page is not None:
                        self._last_url = page.url
                # Often enough that taking control turns HD on, and a link
                # clicked shows its address, without a wait anyone notices.
                await asyncio.sleep(0.25)
        finally:
            await self._stop_cast()

    def _live(self):
        """(quality, max width, min frame gap) for the live view now."""
        if self.controlled():
            return LIVE_HD_QUALITY, LIVE_HD_MAX_WIDTH, LIVE_HD_MIN_FRAME_GAP
        return LIVE_QUALITY, LIVE_MAX_WIDTH, LIVE_MIN_FRAME_GAP

    async def _send_still(self, page, quality=None):
        """The starting frame, the size the screencast sends: through its
        CDP session when there is one, since page.screenshot can't scale."""
        cdp = self._cdp
        live_quality, width, _ = self._live()
        quality = quality or live_quality
        try:
            if cdp is not None:
                # The clip is in document coordinates: offset by the scroll,
                # or a scrolled page sends its top instead of what's showing.
                view = (await cdp.send("Page.getLayoutMetrics")).get("cssVisualViewport") or {}
                shot = await cdp.send("Page.captureScreenshot", {
                    "format": "jpeg", "quality": quality,
                    "clip": {"x": view.get("pageX", 0), "y": view.get("pageY", 0),
                             "width": VIEWPORT["width"],
                             "height": VIEWPORT["height"],
                             "scale": width / VIEWPORT["width"]}})
                data = shot.get("data") or ""
            else:
                data = base64.b64encode(await page.screenshot(
                    type="jpeg", quality=quality, timeout=5000)).decode("ascii")
        except Exception:                                    # noqa: BLE001 — mid-navigation
            return
        self._emit("frame", {"data": data})

    async def _cast(self, page):
        await self._stop_cast()
        self._cast_page = page
        self._cast_hd = self.controlled()
        try:
            cdp = await page.context.new_cdp_session(page)
            # Bound to this session: frames still in flight from the page
            # being left mustn't be published over the new one.
            cdp.on("Page.screencastFrame", lambda params, c=cdp: self._on_frame(c, params))
            self._cdp = cdp
            await self._screencast(cdp, sharp=False)
        except Exception as e:                               # noqa: BLE001 — a picture is optional
            self._cdp = None
            _log(f"screencast unavailable: {e}")

    async def _screencast(self, cdp, sharp):
        """(Re)start the frames at the quality for now. Chromium answers a
        start with exactly one frame of the page as it is, which is how the
        sharp frame is made: a restart at LIVE_SHARP_QUALITY once the page
        is still. (A captureScreenshot would do too, but it makes the
        screencast send a frame of its own after it, at the moving quality,
        over the sharp one.)"""
        quality, width, _ = self._live()
        if sharp:
            quality = LIVE_SHARP_QUALITY
        self._cast_sharp = sharp
        self._cast_fresh = True          # the next frame is the start's, not a change
        await cdp.send("Page.startScreencast", {
            "format": "jpeg", "quality": quality,
            "maxWidth": width,
            "maxHeight": round(VIEWPORT["height"] * width / VIEWPORT["width"]),
        })

    async def _stop_cast(self):
        cdp, self._cdp, self._cast_page = self._cdp, None, None
        if self._sharpen is not None:
            self._sharpen.cancel()
            self._sharpen = None
        if cdp is None:
            return
        for call in (lambda: cdp.send("Page.stopScreencast"), cdp.detach):
            try:
                await call()
            except Exception:                                # noqa: BLE001 — page already gone
                pass

    def _on_frame(self, cdp, params):
        if cdp is not self._cdp:
            return
        self._emit("frame", {"data": params.get("data") or ""})
        # Chromium sends the next frame only once this one is acked, so the
        # ack's delay is the frame-rate cap.
        asyncio.ensure_future(self._ack(cdp, params.get("sessionId")))
        fresh, self._cast_fresh = self._cast_fresh, False
        if not self._cast_hd:
            return
        if self._cast_sharp:
            if not fresh:
                # Moving again: back to the lighter frames.
                self._restart(cdp, sharp=False)
            return
        # Moving: the sharp frame waits until it has been still a moment.
        if self._sharpen is not None:
            self._sharpen.cancel()
        self._sharpen = asyncio.ensure_future(self._sharp_when_still(cdp))

    def _restart(self, cdp, sharp):
        async def go():
            try:
                await cdp.send("Page.stopScreencast")
                if cdp is self._cdp:
                    await self._screencast(cdp, sharp)
            except Exception:                                # noqa: BLE001 — page went away
                pass
        asyncio.ensure_future(go())

    async def _sharp_when_still(self, cdp):
        await asyncio.sleep(LIVE_SHARP_AFTER)
        if cdp is self._cdp and self.controlled():
            self._restart(cdp, sharp=True)

    async def _ack(self, cdp, session_id):
        await asyncio.sleep(self._live()[2])
        if cdp is not self._cdp:
            return
        try:
            await cdp.send("Page.screencastFrameAck", {"sessionId": session_id})
        except Exception:                                    # noqa: BLE001 — page went away
            pass


def _state_path():
    """The storage_state this child should load, or None.

    Passed in the environment by src/mcp_client.py, which resolves it per
    FreeClaw user. Each user gets their own child (`for_user`), so two users
    never share a cookie jar."""
    path = (os.environ.get("FC_BROWSER_STORAGE_STATE") or "").strip()
    if not path or not os.path.exists(path):
        return None
    if os.path.getsize(path) == 0:
        _log(f"ignoring empty storage state at {path}")
        return None
    return path


def _site(url):
    """example.com from https://lm-api.example.com/x — the last two labels,
    or three for a country's second level (example.co.uk)."""
    host = (url.split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0]).lower()
    labels = host.split(".")
    if len(labels) > 2 and len(labels[-1]) == 2 and len(labels[-2]) <= 3:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def _cookie_key(cookie):
    return (cookie.get("name"), (cookie.get("domain") or "").lower(), cookie.get("path") or "/")


def _web_url(raw):
    """What navigate should open for `raw`, or a ToolError. Only the web:
    file:// and chrome:// would turn the browser into a reader for the
    machine FreeClaw runs on."""
    url = (raw or "").strip()
    if not url:
        raise ToolError("url is required.")
    if "://" not in url and not url.lower().startswith(("about:", "data:", "javascript:")):
        url = "https://" + url
    if not url.lower().startswith(_SCHEMES):
        raise ToolError("Only http:// and https:// addresses can be opened.")
    return url


# ── downloads ────────────────────────────────────────────────

DOWNLOAD_MAX = int(os.environ.get("FC_BROWSER_DOWNLOAD_MAX_MB") or 50) * 1024 * 1024
DOWNLOAD_START_SECONDS = 20
# Never saved: pages and scripts that would run if opened from the files, and programs.
_NO_DOWNLOAD = frozenset((".html", ".htm", ".xhtml", ".svg", ".js", ".mjs", ".exe", ".msi",
                          ".bat", ".cmd", ".com", ".scr", ".sh", ".dll", ".jar", ".apk", ".app"))


def _download_name(name, url, ctype):
    """A safe file name: the one the site gave, else the address's last part,
    else one made from the type. A ToolError for a kind that isn't saved."""
    name = unquote(name or "")
    if not name.strip():
        name = unquote(os.path.basename(urlsplit(url).path))
    name = re.sub(r"[^\w .()+,\-]", "_", os.path.basename(name.replace("\\", "/"))).strip(" .")[:120]
    if not name:
        name = "download"
    if not os.path.splitext(name)[1] and ctype:
        name += mimetypes.guess_extension(ctype) or ""
    if os.path.splitext(name)[1].lower() in _NO_DOWNLOAD:
        raise ToolError("That kind of file isn't saved to your files.")
    return name


def _free_path(folder, name):
    """folder/name, or folder/name (2) when that's taken."""
    os.makedirs(folder, exist_ok=True)
    stem, ext = os.path.splitext(name)
    path, n = os.path.join(folder, name), 1
    while os.path.exists(path):
        n += 1
        path = os.path.join(folder, f"{stem} ({n}){ext}")
    return path


def _write_file(path, data):
    with open(path, "xb") as f:
        f.write(data)


def _size_text(n):
    return f"{n / 1048576:.1f} MB" if n >= 1048576 else f"{max(1, round(n / 1024))} KB"


# ── the tools ────────────────────────────────────────────────

_FOCUSED_JS = """() => {
    let el = document.activeElement;
    while (el && el.shadowRoot && el.shadowRoot.activeElement) el = el.shadowRoot.activeElement;
    return el;
}"""
_FILLED_LINE_JS = """(el) => !!el && el.tagName === "INPUT" && !el.readOnly && !el.disabled && !!el.value
    && ["text", "search", "email", "url", "tel", "password", "number"].includes(el.type)"""


class Tools:
    """What each tool does. Returns MCP content blocks; raises ToolError for
    a mistake the model should see."""

    def __init__(self, browser, emit):
        self.b = browser
        self._emit = emit
        self._auto_cleared = {}          # site -> when its check was last cleared here
        self._words_sent = ("", 0.0)     # the words in view last sent, and when
        self._unchecked = None           # the page last asked about that showed no check
        self._last_look = None           # (name, args, answer) when the last call only looked

    async def run(self, name, args):
        if name not in TOOL_NAMES:
            raise ToolError(f"Unknown tool {name!r}.")
        args = args if isinstance(args, dict) else {}
        last, self._last_look = self._last_look, None
        self.b._ready_left = READY_SECONDS_PER_CALL
        try:
            tool, known = getattr(self, "t_" + name), _known(name, args)
            content = await tool(**known)
            if name in LOOK_TOOLS:
                if last == (name, known, content) and await self._page_changed():
                    self.b._ready_left = READY_SECONDS_PER_CALL
                    content = await tool(**known)
                self._last_look = (name, known, content)
            return content
        finally:
            self.b._ready_left = None

    async def _page_changed(self):
        """Wait up to LOOK_WAIT_SECONDS for the page's address or text to
        change. False when nothing did, or the person took over."""
        async def state():
            page = self.b.current()
            try:
                return page.url, await page.evaluate(
                    "() => document.title + '\\n' + (document.body ? document.body.innerText : '')")
            except Exception:                                # noqa: BLE001 — closed or mid-navigation
                return None
        before = await state()
        until = time.monotonic() + LOOK_WAIT_SECONDS
        while time.monotonic() < until and not self.b.controlled():
            await asyncio.sleep(LOOK_POLL_SECONDS)
            if await state() != before:
                return True
        return False

    def _status(self, action, busy=True, **extra):
        """What the viewer's status line says the agent is doing."""
        self._emit("live", {"action": action, "busy": busy, **extra})

    async def _locked_out(self, page):
        if self.b.challenged(page):
            return True
        try:
            title, body = await page.evaluate(LOCKOUT_JS)
        except Exception:                                    # noqa: BLE001 — mid-navigation
            return False
        if len(body) > LOCKOUT_TEXT_LIMIT:
            return False
        return any(p.search(f"{title}\n{body}") for p in LOCKOUT_PATTERNS)

    async def _unlock(self):
        """If the page is a bot-protection lockout, clear the site's check and
        reopen it, once per site per AUTO_CLEAR_EVERY. A note for the agent
        saying what happened, or "" when the page is no lockout."""
        page = self.b.current()
        if page is None or not page.url.lower().startswith(_SCHEMES):
            return ""
        if not await self._locked_out(page):
            return ""
        site = _site(page.url)
        last = self._auto_cleared.get(site)
        if last is not None and time.monotonic() - last < AUTO_CLEAR_EVERY:
            return (f"{site}'s bot protection is still refusing this browser, and its check "
                    f"was already cleared {max(1, round((time.monotonic() - last) / 60))} min "
                    "ago, so it's most likely refusing the server's address. Don't keep "
                    "retrying: tell the person, and try again later.")
        self._auto_cleared[site] = time.monotonic()
        self._status(f"Clearing {site}'s bot check")
        _, removed = await self.b.clear_checks()
        await self.b.settle()
        await self._save_logins()
        _log(f"cleared a bot-check lockout ({removed} cookie(s))")
        if await self._locked_out(self.b.current()):
            return (f"{site}'s bot protection had locked this browser out. Its stale check "
                    "was cleared and the page reopened, but it's still refusing, most likely "
                    "the server's address. Don't keep retrying: tell the person, and try again later.")
        return (f"{site}'s bot protection had locked this browser out; its stale check was "
                "cleared and the page reopened. What follows is the page now.")

    async def _save_logins(self):
        """The jar as it now is, saved as the user's logins — so a check
        cleared here stays cleared when the browser next starts. Same route
        as a hand-back: a private temp file FreeClaw files and removes."""
        try:
            import src.browser_handoff as browser_handoff
            state = await self.b.context.storage_state()
            self.b.note_jar(state.get("cookies"))
            self._emit("logins", {"state_file": browser_handoff.write_state_file(state)})
        except Exception as e:                               # noqa: BLE001 — the clear still stands
            _log(f"couldn't save the logins after clearing a check: {e}")

    async def _reply(self, text="", image=True, acted=True):
        """The page as it now is: where it is, any notes, and a screenshot.
        acted=False when this call only looked (see Browser.settle)."""
        await self.b.settle(acted=acted, defer_late=True)
        note = await self._unlock()
        # All three at once: each is a round trip to the page, and none changes it.
        where, extent, data = await asyncio.gather(self.b.where(), self.b.extent(),
                                                   self._shot_if(image))
        if await self.b.late_start():
            # The page started something after all: look again at what it brought.
            note = note or await self._unlock()
            where, extent, data = await asyncio.gather(self.b.where(), self.b.extent(),
                                                       self._shot_if(image))
        self._status("", busy=False, **where)
        lines = []
        if text:
            lines.append(text)
        if note:
            lines.append(note)
        if self.b.new_tab:
            self.b.new_tab = False
            lines.append("It opened in a new tab; you're on that tab now (back closes it).")
        title = where.get("title") or "(untitled)"
        lines.append(f"{title} | {where.get('url') or 'about:blank'}")
        if extent:
            lines.append(extent)
        if data:
            words = await self._new_words()
            if words:
                lines.append("\nText in view:\n" + words)
        content = [{"type": "text", "text": "\n".join(lines)}]
        if data:
            content.append({"type": "image", "data": data, "mimeType": "image/jpeg"})
        return content

    async def _new_words(self):
        """The words in view (_WORDS_JS), or "" when they're the ones sent a
        moment ago, or can't be read."""
        if not WORDS_MAX:
            return ""
        words = clip_words(await self.b.words(), WORDS_MAX)
        last, at = self._words_sent
        if words == last and time.monotonic() - at < WORDS_REPEAT_SECONDS:
            return ""
        self._words_sent = (words, time.monotonic())
        return words

    async def _shot_if(self, image):
        return await self.b.shot() if image else None

    def _model_xy(self, x, y, label="x,y"):
        """An x,y the model read off a screenshot, in page pixels: checked
        against the screenshot's size and scaled up from it (SHOT_SCALE)."""
        x, y = _number(x, label.split(",")[0]), _number(y, label.split(",")[-1])
        if not (0 <= x < SHOT["width"] and 0 <= y < SHOT["height"]):
            raise ToolError(f"{label} must be inside the {SHOT['width']}x{SHOT['height']} "
                            "screenshot. Scroll to bring something else into view.")
        return self._xy(x / SHOT_SCALE, y / SHOT_SCALE, label)

    def _xy(self, x, y, label="x,y"):
        x, y = _number(x, label.split(",")[0]), _number(y, label.split(",")[-1])
        if not (0 <= x < VIEWPORT["width"] and 0 <= y < VIEWPORT["height"]):
            raise ToolError(f"{label} must be inside the {VIEWPORT['width']}x{VIEWPORT['height']} "
                            "screenshot. Scroll to bring something else into view.")
        return x, y

    # ── navigation ──

    async def t_navigate(self, url=""):
        url = _web_url(url)
        page = await self.b.ensure()
        host = url.split("://", 1)[-1].split("/", 1)[0]
        self._status(f"Opening {host}")
        error = ""
        try:
            await page.goto(url, wait_until="commit", timeout=30000)
        except Exception as e:                               # noqa: BLE001
            lines = str(e).strip().splitlines()
            error = lines[0] if lines else "The page wouldn't load."
        if error and "interrupted by another navigation" not in error:
            content = await self._reply(f"Couldn't load {url}: {error}")
            raise ToolError(content)
        return await self._reply()

    # ── downloading ──

    async def t_download(self, url="", x=None, y=None):
        folder = self.b.download_dir
        if not folder:
            raise ToolError("Downloads aren't set up here.")
        page = await self.b.ensure()
        if x is not None and y is not None:
            x, y = self._model_xy(x, y)
            want = asyncio.get_running_loop().create_future()
            self.b._want_download = want
            try:
                self._status("Downloading")
                await self.b.glide(x, y)
                self.b.mark("click")
                await page.mouse.click(x, y)
                try:
                    download = await asyncio.wait_for(want, DOWNLOAD_START_SECONDS)
                except asyncio.TimeoutError:
                    raise ToolError(await self._reply(
                        "That click didn't start a download. Look for the file's own Download "
                        "button or link, or give its address as url."))
            finally:
                self.b._want_download = None
            try:
                failure = await download.failure()
                if failure:
                    raise ToolError(f"The download failed: {failure}")
                size = os.path.getsize(await download.path())
                if size > DOWNLOAD_MAX:
                    raise ToolError(f"That file is {size // 1048576} MB; the limit is "
                                    f"{DOWNLOAD_MAX // 1048576} MB.")
                name = _download_name(download.suggested_filename, download.url, "")
                dest = _free_path(folder, name)
                await download.save_as(dest)
            finally:
                await download.delete()
        else:
            url = _web_url(url or page.url)
            self._status("Downloading")
            try:
                resp = await self.b.context.request.get(url, timeout=60000, max_redirects=5)
            except Exception as e:                           # noqa: BLE001
                raise ToolError(f"Couldn't fetch {url}: {(str(e).strip().splitlines() or [''])[0]}")
            if not resp.ok:
                raise ToolError(f"{url} answered {resp.status} {resp.status_text}.".strip())
            headers = resp.headers
            ctype = (headers.get("content-type") or "").split(";")[0].strip().lower()
            if ctype in ("text/html", "application/xhtml+xml"):
                raise ToolError("That address is a web page, not a file. Open it and click the "
                                "file's Download button or link, then use download with x,y.")
            try:
                if int(headers.get("content-length") or 0) > DOWNLOAD_MAX:
                    raise ToolError(f"That file is over the {DOWNLOAD_MAX // 1048576} MB limit.")
            except ValueError:
                pass
            body = await resp.body()
            if len(body) > DOWNLOAD_MAX:
                raise ToolError(f"That file is over the {DOWNLOAD_MAX // 1048576} MB limit.")
            disposition = headers.get("content-disposition") or ""
            m = re.search(r"filename\*=(?:UTF-8'')?([^;]+)", disposition, re.I) \
                or re.search(r'filename="?([^";]+)"?', disposition, re.I)
            name = _download_name(m.group(1).strip().strip('"') if m else "", url, ctype)
            dest = _free_path(folder, name)
            _write_file(dest, body)
            size = len(body)
        return await self._reply(
            f'Saved "{os.path.basename(dest)}" ({_size_text(size)}) to your files. '
            "Open it with read_file.", image=False)

    async def t_back(self):
        page = await self.b.ensure()
        self._status("Going back")
        try:
            moved = await page.go_back(wait_until="commit", timeout=15000)
        except Exception:                                    # noqa: BLE001 — landed regardless
            moved = True
        if moved is None:
            # No history in this tab: a popup the page opened. Closing it is
            # the way back to where the agent came from.
            pages = [p for p in self.b.context.pages if not p.is_closed()]
            if len(pages) > 1:
                await page.close()
                self.b.page = None
                self.b.current()
                return await self._reply("Closed that tab.")
            return await self._reply("There's no previous page.")
        return await self._reply()

    # ── pointing ──

    async def t_look(self, url=""):
        """For src/watches.py. A browser nobody was using is closed again after."""
        url = _web_url(url)
        was_open = self.b.alive()
        got = await self.b.look(url)
        try:
            import src.browser_handoff as browser_handoff
            changed = await self.b.login_changes()
            if changed:
                self._emit("logins", {"renewed": True, "state_file":
                                      browser_handoff.write_state_file({"cookies": changed})})
        except Exception as e:                               # noqa: BLE001 — the next look saves them
            _log(f"couldn't save the renewed logins: {type(e).__name__}")
        if not was_open:
            await self.b.close()
        return [{"type": "text", "text": json.dumps(got)}]

    async def t_warm(self):
        await self.b.ensure()
        return [{"type": "text", "text": "ready"}]

    async def t_click(self, x=None, y=None, double=False, button="left", text=""):
        text = " ".join(str(text or "").split())
        if text and x is None and y is None:
            found = await self._named(text)
            if isinstance(found, str):
                content = await self._reply(found, acted=False)
                raise ToolError(content)
            x, y = found
        else:
            x, y = self._model_xy(x, y)
        button = button if button in ("left", "right", "middle") else "left"
        page = await self.b.ensure()
        self._status("Double-clicking" if double else "Clicking")
        await self.b.glide(x, y)
        self.b.mark("click")
        await page.mouse.click(x, y, button=button, click_count=2 if double else 1)
        return await self._reply()

    async def t_hover(self, x=None, y=None):
        x, y = self._model_xy(x, y)
        await self.b.ensure()
        self._status("Pointing")
        await self.b.glide(x, y)
        return await self._reply()

    async def t_drag(self, x=None, y=None, to_x=None, to_y=None):
        x, y = self._model_xy(x, y)
        to_x, to_y = self._model_xy(to_x, to_y, "to_x,to_y")
        page = await self.b.ensure()
        self._status("Dragging")
        await self.b.glide(x, y)
        self.b.mark("down")
        await page.mouse.down()
        try:
            await self.b.glide(to_x, to_y)
            # A slider or a map reads the drag from the moves in between, not
            # the endpoints; glide's steps are those moves.
            if not self.b.watched():
                await page.mouse.move(to_x, to_y, steps=15)
        finally:
            self.b.mark("up")
            await page.mouse.up()
        return await self._reply()

    async def t_scroll(self, direction="down", x=None, y=None):
        direction = direction if direction in ("down", "up", "left", "right") else "down"
        if x is None or y is None:
            x, y = VIEWPORT["width"] / 2, VIEWPORT["height"] / 2
        else:
            x, y = self._model_xy(x, y)
        page = await self.b.ensure()
        self._status("Scrolling " + direction)
        # The wheel scrolls whatever is under the mouse, which is how a
        # side panel or a dropdown list gets scrolled instead of the page.
        if (x, y) != self.b.mouse:
            await self.b.glide(x, y)
        # A list inside the page scrolls by most of its own height, not the
        # window's: a 300px player list wheeled 640px skips what's in between.
        try:
            box = await page.evaluate(_PANEL_JS, [x, y])
        except Exception:                                    # noqa: BLE001
            box = None
        step_y = (box or {}).get("h") or VIEWPORT["height"]
        step_x = (box or {}).get("w") or VIEWPORT["width"]
        step_y, step_x = step_y * 0.8, step_x * 0.8
        dx = {"left": -step_x, "right": step_x}.get(direction, 0)
        dy = {"up": -step_y, "down": step_y}.get(direction, 0)
        await page.mouse.wheel(dx, dy)
        # Smooth scrolling animates; a screenshot at once catches it midway.
        await self.b.scrolled(page)
        return await self._reply(acted=False)

    # ── the keyboard ──

    async def t_type(self, text="", enter=False, x=None, y=None):
        text = str(text or "")
        if not text and not enter:
            raise ToolError("text is required.")
        at = None if x is None and y is None else self._model_xy(x, y)
        page = await self.b.ensure()
        self._status("Typing")
        if at:
            await self.b.glide(*at)
            self.b.mark("click")
            await page.mouse.click(*at)
            # A search box can open a bigger one in its place and focus that.
            await self.b.settle(quick=True)
            if text and await self._in_filled_line(page):
                await page.keyboard.press("Control+A")
        delay = 0
        if self.b.watched() and text:
            delay = min(TYPE_DELAY_MS, TYPE_BUDGET_MS / len(text))
        await page.keyboard.type(text, delay=delay)
        if enter:
            await page.keyboard.press("Enter")
        return await self._reply()

    async def _in_filled_line(self, page):
        """Whether focus is in a one-line field that already holds something.
        The click before typing put the caret wherever it landed, so typing
        would go into the middle of it. A longer text (a textarea, an editor)
        is left alone: there a place in it can be just what was meant."""
        frame = page.main_frame
        try:
            for _ in range(5):                               # frames within frames
                focused = await frame.evaluate_handle(_FOCUSED_JS)
                inner = focused.as_element() and await focused.as_element().content_frame()
                if not inner:
                    return bool(await focused.evaluate(_FILLED_LINE_JS))
                frame = inner
        except Exception:                                    # noqa: BLE001 — mid-navigation
            pass
        return False

    async def t_key(self, key=""):
        key = str(key or "").strip()
        if not key:
            raise ToolError("key is required.")
        page = await self.b.ensure()
        self._status("Pressing " + key)
        try:
            await page.keyboard.press(key)
        except Exception as e:                               # noqa: BLE001
            message = str(e).strip().splitlines()
            raise ToolError(f"Couldn't press {key!r}: {message[0] if message else e}")
        return await self._reply()

    # ── reading ──

    async def t_screenshot(self):
        await self.b.ensure()
        self._status("Looking at the page")
        return await self._reply(acted=False)

    async def t_read_text(self, start=0):
        try:
            start = max(int(start or 0), 0)
        except (TypeError, ValueError):
            start = 0
        page = await self.b.ensure()
        self._status("Reading the page")
        await self.b.settle(quick=True, acted=False)
        try:
            text = await page.evaluate("() => document.body ? document.body.innerText : ''")
        except Exception as e:                               # noqa: BLE001 — mid-navigation
            raise ToolError(f"Couldn't read the page yet ({str(e).splitlines()[0]}). Try again.")
        text = re.sub(r"\n\s*\n+", "\n\n", re.sub(r"[ \t]+", " ", str(text or ""))).strip()
        chunk = text[start:start + TEXT_CHUNK]
        rest = len(text) - start - len(chunk)
        note = f"\n[{rest} more characters: read_text start={start + len(chunk)}]" if rest > 0 else ""
        content = await self._reply(image=False, acted=False)
        content[0]["text"] += "\n\n" + (chunk or "(no text)") + note
        return content

    async def t_find(self, text=""):
        text = str(text or "").strip()
        if not text:
            raise ToolError("text is required.")
        page = await self.b.ensure()
        self._status(f"Looking for “{text[:40]}”")
        hits = await self._matches(page, text)
        found = self._listed(hits) or f"Nothing matching \"{text}\" on this page."
        content = await self._reply(image=False, acted=False)
        content[0]["text"] = found + "\n" + content[0]["text"]
        return content

    async def _matches(self, page, text):
        """What on the page matches `text` (_FIND_JS), the best match
        scrolled into view when none is showing."""
        await self.b.settle(quick=True, acted=False)
        try:
            hits = await page.evaluate(_FIND_JS, text)
            # Nothing showing: scroll the best match into view — inside
            # whatever list or panel holds it — rather than have the model
            # scroll a screen at a time and sail past it.
            if hits and not any(h.get("onScreen") for h in hits):
                best = next((h for h in hits if h.get("interactive")), hits[0])
                await page.evaluate("(i) => window.__fcFound[i].scrollIntoView("
                                    "{block: 'center', behavior: 'instant'})", best["index"])
                await asyncio.sleep(0.3)
                hits = await page.evaluate(_FIND_JS, text)
        except Exception as e:                               # noqa: BLE001 — mid-navigation
            raise ToolError(f"Couldn't search the page yet ({str(e).splitlines()[0]}). Try again.")
        return hits or []

    @staticmethod
    def _listed(hits):
        lines = []
        for h in hits:
            label = f"{h.get('kind')} \"{h.get('text')}\""
            if h.get("onScreen"):
                # Measured on the page; told in screenshot pixels.
                lines.append(f"{label} at ({round((h.get('x') or 0) * SHOT_SCALE)}, "
                             f"{round((h.get('y') or 0) * SHOT_SCALE)})")
            else:
                lines.append(f"{label}: off-screen, scroll "
                             f"{'up' if h.get('where') == 'above' else 'down'} "
                             f"(or find it by name to bring it into view)")
        return "\n".join(lines)

    async def _named(self, text):
        """Where to click for the one control called `text`, in page pixels —
        or, when that isn't clear, what to tell the model. Never a guess
        between two: a click can't be taken back."""
        page = await self.b.ensure()
        hits = await self._matches(page, text)
        controls = [h for h in hits if h.get("interactive")]
        exact = [h for h in controls if " ".join(str(h.get("text")).split()).lower() == text.lower()]
        pick = exact if exact else controls
        if len(pick) == 1 and pick[0].get("onScreen"):
            return self._xy(pick[0].get("x"), pick[0].get("y"))
        if not hits:
            return f"Not clicked: nothing matching \"{text}\" on this page."
        return (f"Not clicked: \"{text}\" isn't one clear control here. Click the one you mean "
                "by x,y:\n" + self._listed(hits))

    # ── the fast loop's eyes and hands ──

    async def _await_change(self, page, url_before, budget, acted_at=None,
                            idle=CHANGE_IDLE_SECONDS):
        """After a fast_step action: wait (up to `budget` seconds) for the URL
        to change — a search submitted with Enter can take a second to start
        navigating, and settle() alone would read the page being left — then
        for what's on screen to be ready (settle), so results that render in
        after load (most shops) are there to be read. Not the whole page:
        waiting for a shop's bottom to finish loading cost seconds a step.

        Over early when the action plainly set nothing off: no request
        started since it for `idle` seconds (a button that opens a menu),
        or the requests it did start have all come back and the page has
        been quiet that long without going anywhere (a filter fetched in
        place). The full budget is for a page that is busy getting somewhere."""
        acted_at = acted_at if acted_at is not None else time.monotonic()
        deadline = acted_at + budget
        while time.monotonic() < deadline:
            page = self.b.current() or page
            if self.b.new_tab or page.url != url_before:
                break
            now = time.monotonic()
            quiet = now - max(acted_at, self.b._last_request.get(page, 0.0))
            if quiet >= idle and not self.b.loading_data(page):
                break
            await asyncio.sleep(0.05)
        await self.b.settle(acted=False)
        return self.b.current() or page

    async def t_fast_step(self, action="observe", x=None, y=None, text="", enter=False, label="",
                          ref=0, link=False):
        page = await self.b.ensure()
        if action == "probe":
            # What a click at x,y would press, before it's pressed: the fast
            # loop's screenshot picks (jev.browser_box) are checked against
            # the same never-press rules as its picks from the control list.
            x, y = self._xy(x, y)
            hit = await page.evaluate(_PROBE_JS, [x, y])
            return [{"type": "text", "text": json.dumps({**(hit or {}), "url": page.url, "title": await page.title()})}]
        url_before = page.url
        what = str(label or "")[:40]
        stale = False
        acted_at = None
        if action in ("click", "type", "select") and ref:
            # Jev may pick a control below the screen: bring that very element
            # into view and click where it now is.
            # Scroll first and measure after, separately: a page with smooth
            # scrolling is still moving when scrollIntoView returns, and a rect
            # read then sends the click to where the control was mid-scroll.
            found = await page.evaluate("""(ref) => {
                const el = document.querySelector(`[data-fc-ref="${ref}"]`);
                if (!el) return false;
                const r = el.getBoundingClientRect();
                if (r.top < 0 || r.bottom > innerHeight)
                    el.scrollIntoView({block: "center", behavior: "instant"});
                return true;
            }""", int(ref))
            spot = None
            if found:
                await asyncio.sleep(0.3)
                spot = await page.evaluate("""(ref) => {
                    const el = document.querySelector(`[data-fc-ref="${ref}"]`);
                    if (!el) return null;
                    const r = el.getBoundingClientRect();
                    const x = Math.round(r.left + r.width / 2), y = Math.round(r.top + r.height / 2);
                    const hit = document.elementFromPoint(x, y);
                    // The control's own label or row counts as the control: a
                    // shop's radio is a hidden <input> under a styled label,
                    // and clicking the label is how a person picks it.
                    const own = el.closest("label, li, [role=option], [role=radio], [role=menuitemradio]");
                    const ok = !!hit && (hit === el || el.contains(hit) || hit.contains(el)
                        || (own && own.contains(hit))
                        || [...(el.labels || [])].some(l => l.contains(hit)));
                    return [x, y, ok];
                }""", int(ref))
            if not spot:
                # The page changed under the pick (a sort reloaded it): don't
                # click where that control used to be — report the page as it
                # is now and let the loop decide again.
                action = "observe"
                stale = True
            else:
                x, y, reachable = spot
                if not reachable and action == "click":
                    # Something sits over it (a sticky bar, a leftover popover):
                    # click the element itself rather than whatever is on top.
                    self._status(f"Clicking “{what}”" if what else "Clicking")
                    await page.evaluate("(ref) => document.querySelector(`[data-fc-ref=\"${ref}\"]`).click()",
                                        int(ref))
                    action = "clicked"
        if action in ("click", "type"):
            x, y = self._xy(x, y)
            self._status((f"Clicking “{what}”" if action == "click" else f"Typing into “{what}”")
                         if what else "Clicking")
            await self.b.glide(x, y)
            self.b.mark("click")
            acted_at = time.monotonic()
            await page.mouse.click(x, y)
            if action == "type":
                await page.keyboard.press("Control+A")
                await page.keyboard.type(str(text or ""), delay=0)
                if enter:
                    await page.keyboard.press("Enter")
                acted_at = time.monotonic()
        elif action == "select":
            # A <select> at x,y, set to the option whose text is `text`, the
            # way a person picking from it would: change and input fire.
            x, y = self._xy(x, y)
            self._status(f"Choosing “{str(text)[:40]}”")
            await self.b.glide(x, y)
            ok = await page.evaluate("""([x, y, want, ref]) => {
                const hit = document.querySelector(`[data-fc-ref="${ref}"]`) || document.elementFromPoint(x, y);
                const sel = hit && (hit.tagName === "SELECT" ? hit : hit.closest("select") ||
                                    (hit.tagName === "LABEL" && hit.control));
                if (!sel || sel.tagName !== "SELECT") return false;
                const norm = s => String(s || "").replace(/\\s+/g, " ").trim().toLowerCase();
                const opt = [...sel.options].find(o => norm(o.text) === norm(want))
                         || [...sel.options].find(o => norm(o.text).includes(norm(want)));
                if (!opt) return false;
                sel.value = opt.value;
                sel.dispatchEvent(new Event("input", { bubbles: true }));
                sel.dispatchEvent(new Event("change", { bubbles: true }));
                return true;
            }""", [x, y, str(text or ""), int(ref or 0)])
            if not ok:
                raise ToolError(f"No dropdown option “{text}” at {x},{y}.")
        elif action == "scroll":
            self._status("Scrolling down")
            await page.mouse.wheel(0, VIEWPORT["height"] * 0.8)
            await self.b.scrolled(page)
        elif action == "back":
            self._status("Going back")
            try:
                await page.go_back(wait_until="commit", timeout=15000)
            except Exception:                                # noqa: BLE001 — landed regardless
                pass
        # How long a new page may take to *start* loading. A link almost always
        # leads somewhere, and on a slow box a shop's next page can start well
        # after a second; a button often just opens a menu, so it gets less.
        clicked = action in ("click", "clicked")
        budget = (4.0 if (action == "type" and enter) else 5.0 if (clicked and link)
                  else 5.0 if action == "select" else 1.5 if clicked else 0.0)
        leaving = (action == "type" and enter) or (clicked and link) or action == "select"
        page = await self._await_change(page, url_before, budget, acted_at,
                                        CHANGE_IDLE_LEAVING_SECONDS if leaving else CHANGE_IDLE_SECONDS)
        note = await self._unlock()
        if note:
            page = await self.b.ensure()                     # reopened in a fresh tab
        try:
            state = await page.evaluate(_ELEMENTS_JS)
        except Exception as e:                               # noqa: BLE001 — mid-navigation
            await self.b.settle()
            try:
                state = await page.evaluate(_ELEMENTS_JS)
            except Exception:                                # noqa: BLE001
                raise ToolError(f"Couldn't read the page yet ({str(e).splitlines()[0]}).")
        where = await self.b.where()
        self._status("", busy=False, **where)
        state.update({"url": where.get("url") or "", "title": where.get("title") or "",
                      # For browser_do's report, not its choices.
                      "words": await self.b.words()})
        if self.b.new_tab:
            self.b.new_tab = False
            state["new_tab"] = True
        if stale:
            state["stale"] = True
        if note:
            state["note"] = note
        return [{"type": "text", "text": json.dumps(state)}]

    # ── handing over ──

    def _no_check_on(self, url):
        """False when this page was already reported as showing no check: the
        agent asked again, so it is handed over whatever the page looks like."""
        return self._unchecked != url

    async def _shows_check(self, page):
        try:
            if await page.evaluate(_CHECK_JS):
                return True
            for frame in page.frames[1:]:
                if frame.url and re.search(r"captcha|challenge|turnstile|arkoselabs", frame.url, re.I):
                    return True
        except Exception:                                    # noqa: BLE001 — unsure: let them look
            return True
        return False

    async def t_request_captcha_help(self, reason=""):
        """Dumps the context's cookies to a private temp file and says where;
        FreeClaw keeps them as the user's saved logins and draws a button that
        hands them this browser, on this page (src/browser_handoff.py). Cookies
        never ride in the result itself."""
        if not self.b.alive():
            raise ToolError("Nothing to hand over: open the page with the check first.")
        page = await self.b.ensure()
        url = page.url
        if not url.lower().startswith(_SCHEMES):
            raise ToolError("Nothing to hand over: open the page with the check first.")
        if self._no_check_on(url) and not await self._shows_check(page):
            self._unchecked = url
            return [{"type": "text", "text": NO_CHECK.format(url=url)}]
        self._unchecked = None
        self._status("Asking you to solve a check", busy=False)
        import src.browser_handoff as browser_handoff
        state = await self.b.context.storage_state()
        try:
            title = await page.title()
        except Exception:                                    # noqa: BLE001 — cosmetic
            title = ""
        path = browser_handoff.write_state_file(state)
        return [{"type": "text", "text": json.dumps({"url": url, "title": title,
                                                     "state_file": path})}]


# Whether the page shows a human check: a CAPTCHA widget's frame, a known
# challenge page's form, or words that only such a page uses. request_captcha_help
# looks before handing the browser over, because a page with nothing to solve
# handed to the person stalls the task on them for nothing.
_CHECK_JS = r"""
() => {
    const frames = [...document.querySelectorAll('iframe')].map(f => (f.src || '') + ' ' + (f.title || ''));
    const frameRe = /recaptcha|hcaptcha|challenges\.cloudflare|turnstile|arkoselabs|funcaptcha|captcha-delivery|perimeterx|px-cloud|geetest|challenge/i;
    if (frames.some(f => frameRe.test(f))) return true;
    if (document.querySelector('#px-captcha, #challenge-form, #challenge-stage, .cf-turnstile, .g-recaptcha, .h-captcha, '
        + 'form[action*="captcha" i], [id*="captcha" i], [class*="captcha" i], [name*="captcha" i]')) return true;
    const text = (document.title + ' ' + ((document.body && document.body.innerText) || '').slice(0, 4000));
    return /captcha|are you (a )?(robot|human)|not a robot|press (&|and) hold|verify (that )?you are (a )?human|unusual traffic|just a moment|checking your browser|security check|human verification|bot detection/i.test(text);
}
"""

# Whether a human check is keeping the person out of the page: one that covers
# it or is all there is. Not a "not a robot" box or a puzzle on a sign-in form,
# which clearing (the page reopens) would only empty, nor an invisible badge.
_IN_THE_WAY_JS = r"""
() => {
    const shown = (e) => { const b = e.getBoundingClientRect(), s = getComputedStyle(e);
        return b.width > 40 && b.height > 20 && s.visibility !== 'hidden' && s.display !== 'none' && +s.opacity > 0.05; };
    const any = (q) => [...document.querySelectorAll(q)].some(shown);
    if (any('#px-captcha, #challenge-form, #challenge-stage, #cf-challenge-running, iframe[src*="captcha-delivery.com"], '
        + 'form[action*="validateCaptcha" i], #captcha-form')) return true;
    const text = ((document.body && document.body.innerText) || '').trim();
    if (text.length > 1500) return false;
    if (document.querySelector('input[type="password"]')) return false;
    return /are you (a )?(robot|human)|robot or human|not a robot|press (&|and) hold|(verify|confirm)( that)? you('re| are) (a |not a )?(human|robot)|verify(ing)? you are human|unusual traffic|just a moment|checking your browser|human verification|max challenge attempts exceeded/i
        .test(document.title + ' ' + text);
}
"""

# Told to the agent when it asks for help with a page that shows no check.
NO_CHECK = (
    "No CAPTCHA or human check was found on this page ({url}), so the browser was not handed "
    "over and the person was not asked anything. The page is usable as it is: a pop-up, banner "
    "or sign-in offer on it can be closed or ignored. If there really is a check this missed, "
    "call request_captcha_help again for this page.")


# What the person came to the page for, so a small screen can bring it up
# close and put up the right keyboard: the field they're in, the sign-in form,
# and a human check. Where things are and what kind a field is, never what's
# been typed in it.
_MATTERS_JS = r"""
() => {
  const W = innerWidth, H = innerHeight;
  const box = (el) => { const r = el.getBoundingClientRect();
    return { x: r.left, y: r.top, w: r.width, h: r.height }; };
  const seen = (el) => { const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 20 && r.height > 8 && r.bottom > 0 && r.right > 0 && r.top < H && r.left < W
      && s.visibility !== "hidden" && s.display !== "none" && Number(s.opacity) > 0.05; };
  const words = (el) => [el.name, el.id, el.autocomplete, el.getAttribute("aria-label"), el.placeholder,
    el.labels && el.labels[0] && el.labels[0].innerText].filter(Boolean).join(" ");
  const TYPED = /^(text|email|password|tel|number|search|url|)$/;
  const typeable = (el) => el && !el.disabled && !el.readOnly && (el.tagName === "TEXTAREA"
    || el.isContentEditable || (el.tagName === "INPUT" && TYPED.test((el.getAttribute("type") || "").toLowerCase())));
  const kind = (el) => {
    const type = (el.getAttribute("type") || "").toLowerCase(), auto = (el.getAttribute("autocomplete") || "").toLowerCase();
    const said = words(el);
    if (type === "password") return "password";
    if (auto.includes("one-time-code") || (/\b(otp|2fa|mfa|totp|passcode|verification|security code|one.?time)|(^|[^a-z])(code|pin)([^a-z]|$)/i.test(said)
        && !/zip|postal|post.?code|promo|coupon|discount|country|area.?code/i.test(said))) return "code";
    if (type === "email") return "email";
    if (auto.includes("username") || (type !== "search" && /user.?name|user.?id|log.?in|e-?mail/i.test(said))) return "username";
    return type === "tel" || type === "number" || type === "search" || type === "url" ? type : "text";
  };
  let on = document.activeElement;
  while (on && on.shadowRoot && on.shadowRoot.activeElement) on = on.shadowRoot.activeElement;
  let focus = null;
  if (typeable(on) && seen(on)) {
    const label = (el) => (el.getAttribute("aria-label") || el.placeholder
      || (el.labels && el.labels[0] && el.labels[0].innerText) || "").replace(/\s+/g, " ").trim().slice(0, 40);
    focus = { ...box(on), kind: kind(on), label: label(on),
              filled: !!(on.value || (on.isContentEditable && on.textContent)) };
  }
  // The sign-in form: round the field they're in, else the first one that's for signing in.
  const ways = ["password", "email", "username", "code"];
  let field = focus && ways.includes(focus.kind) ? on : null;
  if (!field) field = [...document.querySelectorAll("input")].find(el => typeable(el) && seen(el) && ways.includes(kind(el)));
  let form = null;
  if (field) {
    const at = box(field);
    form = { ...at };
    for (let el = field.parentElement, n = 0; el && el !== document.body && n < 12; el = el.parentElement, n++) {
      const r = box(el);
      if (r.w > Math.max(620, at.w + 160) || r.h > H) break;
      if (r.w >= form.w && r.h >= form.h) form = r;
      if (el.tagName === "FORM") break;
    }
    form.field = at;
  }
  const checks = [...document.querySelectorAll(
    'iframe[src*="captcha" i], iframe[id*="captcha" i], iframe[title*="challenge" i], iframe[src*="challenges.cloudflare.com"], '
    + 'iframe[src*="arkoselabs" i], iframe[src*="funcaptcha" i], iframe[src*="geo.captcha-delivery" i], '
    + '#px-captcha, .g-recaptcha, .h-captcha, .cf-turnstile, .geetest_panel_box, #captcha, [class*="captcha" i] img')]
    .filter(el => seen(el) && el.getBoundingClientRect().width > 60 && el.getBoundingClientRect().height > 40
      && !/invisible/.test(el.className + " " + (el.getAttribute("data-size") || ""))
      && !el.closest(".grecaptcha-badge"));
  // The puzzle rather than the tick box under it: the biggest.
  const area = (el) => { const r = el.getBoundingClientRect(); return r.width * r.height; };
  checks.sort((a, b) => area(b) - area(a));
  return { focus, form, check: checks.length ? box(checks[0]) : null,
           inner: !!(on && on.tagName === "IFRAME") };
}
"""


def _moved(box, by):
    """`box` of something in a frame, in the page's own coordinates."""
    if not box or not by:
        return box
    out = {**box, "x": box["x"] + by["x"], "y": box["y"] + by["y"]}
    if out.get("field"):
        out["field"] = _moved(out["field"], by)
    return out


def _whole(box):
    return {k: round(v) if isinstance(v, float) else _whole(v) if isinstance(v, dict) else v for k, v in box.items()}


async def what_matters(page):
    """{focus, form, check} for `page` (_MATTERS_JS), frames included: a
    sign-in form is often in one (Apple's is). Each is a box in the page's
    viewport, or None."""
    found = await page.evaluate(_MATTERS_JS)
    if (found["inner"] or not found["form"]) and not found["focus"]:
        for frame in page.frames[1:9]:
            try:
                # A moment each: a frame that never loads never answers.
                element = await asyncio.wait_for(frame.frame_element(), FRAME_SECONDS)
                at = await asyncio.wait_for(element.bounding_box(), FRAME_SECONDS)
                if not at or at["width"] < 200 or at["height"] < 60:
                    continue
                inside = await asyncio.wait_for(frame.evaluate(_MATTERS_JS), FRAME_SECONDS)
            except Exception:                                # noqa: BLE001 — a frame on its way out
                continue
            if inside["focus"] or (inside["form"] and not found["form"]):
                found["form"] = _moved(inside["form"], at) or found["form"]
                found["focus"] = _moved(inside["focus"], at)
            if found["focus"]:
                break
    found.pop("inner", None)
    for name in ("focus", "form", "check"):
        if found.get(name):
            found[name] = _whole(found[name])
    return found


def _scroll_dy(command):
    """A scroll command's distance, 0 for one that isn't a number."""
    try:
        dy = float(command.get("dy") or 0)
    except (TypeError, ValueError):
        return 0.0
    return dy if math.isfinite(dy) else 0.0


def _button(name):
    return name if name in ("left", "middle", "right") else "left"


# Told to the agent when the person took the browser over mid-task.
STILL_CONTROLLED = (
    "The person has taken control of this browser and is still using it — signing in, "
    "solving a check, or showing you something. Don't use the browser until they hand it "
    "back: tell them what you were about to do and that you'll carry on once they press "
    "Hand back, then end your turn.")
HANDED_BACK = (
    "The person took control of the browser while you waited and has handed it back. They "
    "may have signed in, gone to another page or changed something, so the step you asked "
    "for was NOT done — this is the page as they left it. Decide your next step from here.")


def _known(name, args):
    """`args` limited to what the tool takes, so a model inventing a parameter
    gets the tool's own behaviour rather than a TypeError."""
    schema = next(t["inputSchema"] for t in TOOLS if t["name"] == name)
    allowed = set(schema.get("properties") or {})
    return {k: v for k, v in args.items() if k in allowed}


# ── the server ───────────────────────────────────────────────

class Server:
    def __init__(self):
        self._out = sys.stdout.buffer
        self.browser = Browser(self.event)
        self.tools = Tools(self.browser, self.event)
        self._tool_lock = asyncio.Lock()
        # What the person does while they have control, applied in the order
        # they did it by one task (`_input_loop`).
        self._inputs = asyncio.Queue()
        self._last_input = None           # the last one queued (`_input`)
        self._held_keys = set()           # keys the person has down (keydown/keyup)
        self._pressed = False             # the person has a mouse button down
        self._input_task = None
        self._control_task = None
        self._did = asyncio.Event()       # the person did something (`_mind_fields`)
        self._used = 0                       # bumped by every tool call

    # ── writing ──

    def write(self, message):
        # ensure_ascii keeps every byte on the pipe ASCII, whatever the console
        # code page; the client decodes UTF-8 either way.
        line = json.dumps(message, separators=(",", ":")) + "\n"
        try:
            self._out.write(line.encode("ascii"))
            self._out.flush()
        except (BrokenPipeError, OSError, ValueError):
            pass                                             # FreeClaw went away; EOF follows

    def event(self, name, params):
        self.write({"jsonrpc": "2.0", "method": LIVE_PREFIX + name, "params": params})

    def reply(self, request_id, result=None, error=None):
        message = {"jsonrpc": "2.0", "id": request_id}
        if error is not None:
            message["error"] = error
        else:
            message["result"] = result
        self.write(message)

    # ── reading ──

    async def request(self, message):
        request_id, method = message.get("id"), message.get("method")
        params = message.get("params") or {}
        if method == "initialize":
            asked = params.get("protocolVersion")
            self.reply(request_id, {
                "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            })
        elif method == "ping":
            self.reply(request_id, {})
        elif method == "tools/list":
            self.reply(request_id, {"tools": TOOLS})
        elif method == "tools/call":
            self.reply(request_id, await self.call(params.get("name"), params.get("arguments")))
        else:
            self.reply(request_id, error={"code": -32601, "message": f"Method not found: {method}"})

    async def call(self, name, args):
        # One browser, one action at a time: two clicks interleaving would
        # each screenshot the other's result. And while the person has taken
        # control, none at all — see _agent_turn.
        try:
            waited = await self._agent_turn()
        except ToolError as e:
            return {"content": [{"type": "text", "text": str(e.args[0])}], "isError": True}
        try:
            if waited:
                if name == "fast_step":
                    # Its caller reads a JSON state; an error stops the fast
                    # loop, and the model decides again from a screenshot.
                    raise ToolError(HANDED_BACK)
                return {"content": await self.tools._reply(HANDED_BACK)}
            return {"content": await self.tools.run(name, args)}
        except ToolError as e:
            self._stopped()
            detail = e.args[0] if e.args else "Error"
            if isinstance(detail, list):
                return {"content": detail, "isError": True}
            return {"content": [{"type": "text", "text": str(detail)}], "isError": True}
        except Exception as e:                           # noqa: BLE001 — reported, not fatal
            self._stopped()
            _log(f"{name} failed: {type(e).__name__}: {e}")
            lines = str(e).strip().splitlines()
            text = lines[0] if lines else type(e).__name__
            if not self.browser.alive():
                text += " (the browser closed; the next call starts it again)"
            return {"content": [{"type": "text", "text": f"{name} failed: {text}"}],
                    "isError": True}
        finally:
            self._tool_lock.release()
            self._used += 1
            asyncio.ensure_future(self._purge_when_idle(self._used))
            asyncio.ensure_future(self._save_when_idle(self._used))

    async def _save_when_idle(self, used):
        """The login cookies sites renewed while the agent browsed, sent to be
        saved once it pauses (SAVE_LOGINS_AFTER_IDLE)."""
        await asyncio.sleep(SAVE_LOGINS_AFTER_IDLE)
        if used != self._used or self._tool_lock.locked() or self.browser.controlled():
            return                               # a later step, or the hand-back, saves them
        try:
            import src.browser_handoff as browser_handoff
            changed = await self.browser.login_changes()
            if changed:
                self.event("logins", {"renewed": True, "state_file":
                                      browser_handoff.write_state_file({"cookies": changed})})
        except Exception as e:                               # noqa: BLE001 — the next pause tries again
            _log(f"couldn't save the renewed logins: {type(e).__name__}")

    async def _purge_when_idle(self, used):
        """Purge once nothing has used the browser for PURGE_AFTER_IDLE."""
        await asyncio.sleep(PURGE_AFTER_IDLE)
        if used != self._used or self._tool_lock.locked() or self.browser.controlled():
            return                               # used since, or in use: a later one will
        async with self._tool_lock:
            await self.browser.purge()

    async def _agent_turn(self):
        """Take the browser for one agent tool call: the tool lock, once the
        person isn't driving. True if they were, so the call has to see what
        they left before acting — coordinates read off a screenshot from
        before they took over would land on whatever is there now. Raises
        ToolError if they're still at it after CONTROL_WAIT."""
        waited = False
        deadline = time.monotonic() + CONTROL_WAIT
        while True:
            while self.browser.controlled():
                waited = True
                if time.monotonic() > deadline:
                    raise ToolError(STILL_CONTROLLED)
                await asyncio.sleep(0.25)
            await self._tool_lock.acquire()
            # Taken over while this waited for the lock: back to waiting.
            if not self.browser.controlled():
                return waited
            self._tool_lock.release()

    # ── the person taking control ──
    #
    # Muse-style: the person drives the browser the agent is using — its page,
    # its tabs, its cookies — rather than a second browser beside it. FreeClaw
    # holds a lease on it (`control`) while their Browser app has control and
    # forwards what they do (`input`); agent tool calls wait meanwhile. When
    # control ends, by hand or by the lease lapsing, the logins are dumped to a
    # private temp file and FreeClaw files them in the user's profile, so a
    # site signed into here stays signed in the next time Chromium starts.

    def _control(self, params):
        try:
            seconds = float((params or {}).get("seconds") or 0)
        except (TypeError, ValueError):
            seconds = 0.0
        seconds = min(max(seconds, 0.0), MAX_CONTROL_LEASE)
        if not seconds:
            self.browser.control_until = 0.0         # _hold notices and hands back
            return
        self.browser.control_until = time.monotonic() + seconds
        # They can't drive what they can't see.
        self.browser.watch(min(seconds, MAX_WATCH_LEASE))
        if self._control_task is None or self._control_task.done():
            self._control_task = asyncio.ensure_future(self._hold())

    async def _hold(self):
        """The person having control, start to hand-back — again if they took
        it back while the logins were being saved."""
        while self.browser.controlled():
            self.event("control", {"held": True})
            self.event("live", {"action": "", "busy": False})
            if self._input_task is None or self._input_task.done():
                self._input_task = asyncio.ensure_future(self._input_loop())
            minding = [asyncio.ensure_future(self._mind_checks()), asyncio.ensure_future(self._mind_fields())]
            while self.browser.controlled():
                await asyncio.sleep(0.25)
            for task in minding:
                task.cancel()
            # Whatever they did last — the click that submits the login —
            # lands before the logins are taken.
            try:
                await asyncio.wait_for(self._inputs.join(), 30)
            except asyncio.TimeoutError:
                pass
            await self._let_go_of_keys()
            self.event("control", await self._handed_back())

    async def _mind_checks(self):
        """While the person drives: say when a site's human check has kept them
        out for STUCK_AFTER, so their window can offer to clear it, and when
        it's gone. Said again every so often, for a window that reconnected."""
        site, since, seen, told = "", 0.0, 0.0, 0.0
        self._pressed = False
        while True:
            await asyncio.sleep(STUCK_EVERY)
            if self._pressed:
                continue                         # mid-hold: leave the page alone
            page, now = self.browser.current(), time.monotonic()
            here = ""
            try:
                if page is not None and page.url.lower().startswith(_SCHEMES) \
                        and await asyncio.wait_for(page.evaluate(_IN_THE_WAY_JS), 3):
                    here = _site(page.url)
            except Exception:                                # noqa: BLE001 — mid-navigation, or a page that hangs
                if site:
                    continue
            if here and here == site:
                seen = now
            elif here:
                if told:
                    self.event("control", {"held": True, "stuck": ""})
                site, since, seen, told = here, now, now, 0.0
            elif site and (now - seen > STUCK_GAP or (page is not None and _site(page.url) != site)):
                if told:
                    self.event("control", {"held": True, "stuck": ""})
                site, told = "", 0.0
            if here and now - since >= STUCK_AFTER and now - told >= 10:
                told = now
                self.event("control", {"held": True, "stuck": site})

    async def _mind_fields(self):
        """While the person drives: tell their window what they came for
        (what_matters), just after each thing they do and every so often, when
        it has changed. Said again now and then for a window that reconnected."""
        last, told = None, 0.0
        while True:
            if not self._pressed:                # mid-hold: leave the page alone
                page = self.browser.current()
                try:
                    if page is not None and page.url.lower().startswith(_SCHEMES):
                        now = await asyncio.wait_for(what_matters(page), 5)
                        if now != last or time.monotonic() - told > FIELDS_AGAIN:
                            last, told = now, time.monotonic()
                            self.event("fields", now)
                except Exception:                            # noqa: BLE001 — mid-navigation, or a page that hangs
                    pass
            self._did.clear()
            try:
                await asyncio.wait_for(self._did.wait(), FIELDS_EVERY)
                await asyncio.sleep(FIELDS_SETTLE)
            except asyncio.TimeoutError:
                pass

    async def _let_go_of_keys(self):
        """Keys the person still held when control ended (their tab closed
        mid-press), let go, so the agent doesn't type with Shift down."""
        held, self._held_keys = self._held_keys, set()
        if not held or not self.browser.alive():
            return
        try:
            page = await self.browser.ensure()
            for key in held:
                await page.keyboard.up(key)
        except Exception:                                    # noqa: BLE001
            pass

    async def _handed_back(self):
        released = {"held": False}
        if not self.browser.alive():
            return released
        try:
            import src.browser_handoff as browser_handoff
            state = await self.browser.context.storage_state()
            self.browser.note_jar(state.get("cookies"))
            released["state_file"] = browser_handoff.write_state_file(state)
        except Exception as e:                               # noqa: BLE001 — told, not fatal
            _log(f"couldn't take the logins after control: {e}")
            released["error"] = "Couldn't save the logins from this session."
        released.update(await self.browser.where())
        return released

    def _input(self, command):
        if not isinstance(command, dict) or command.get("kind") not in INPUT_KINDS:
            return
        if not self.browser.controlled():
            return                                   # late, from a viewer that let go
        # A wheel turns in many small ticks, each slower to apply than the
        # next one is to arrive: queued one by one they kept the page
        # scrolling for seconds after the person stopped. Ticks still waiting
        # behind each other become one scroll by their sum.
        last = self._last_input
        if (command["kind"] == "scroll" and last is not None and last["kind"] == "scroll"
                and not last.get("taken")):
            last["dy"] = _scroll_dy(last) + _scroll_dy(command)
            return
        self._last_input = command
        self._inputs.put_nowait(command)

    async def _input_loop(self):
        clock = None                     # (their `t`, our monotonic time) of the last input
        while True:
            command = await self._inputs.get()
            command["taken"] = True          # later ticks no longer add to it
            try:
                t = command.get("t")
                if isinstance(t, (int, float)) and not isinstance(t, bool):
                    if clock is not None and t > clock[0]:
                        wait = min((t - clock[0]) / 1000.0, INPUT_GAP_MAX) - (time.monotonic() - clock[1])
                        if wait > 0:
                            await asyncio.sleep(wait)
                    clock = (t, time.monotonic())
                if self.browser.controlled():
                    # The lock, so a tool call already under way finishes
                    # before the person's first click lands on its page.
                    # Bounded: a click on a page that has stopped answering
                    # otherwise never returns, and with it go everything they
                    # do next and every agent call waiting on this lock.
                    async with self._tool_lock:
                        await asyncio.wait_for(self._apply(command), INPUT_SECONDS)
            except Exception as e:                           # noqa: BLE001 — see _apply
                lines = str(e).strip().splitlines()
                _log(f"input {command.get('kind')!r} failed: {lines[0] if lines else e}")
                if command.get("kind") in ("nav", "back", "forward", "reload"):
                    self.event("control", {"held": True,
                                           "error": lines[0] if lines else "The page wouldn't load."})
            finally:
                self._inputs.task_done()
                self._did.set()

    async def _apply(self, command):
        """One thing the person did. A failure is the page's business — a
        click landing mid-navigation — never the end of their control."""
        page = await self.browser.ensure()
        kind = command["kind"]
        x, y = command.get("x"), command.get("y")
        if kind == "click":
            await page.mouse.click(float(x or 0), float(y or 0),
                                   button=_button(command.get("button")),
                                   click_count=int(command.get("clicks") or 1))
        elif kind in ("down", "move", "up"):
            # A press held across commands, so "press and hold" checks and
            # slider CAPTCHAs see a real hold and a real drag.
            await page.mouse.move(float(x or 0), float(y or 0))
            self.browser.mouse = (float(x or 0), float(y or 0))
            clicks = int(command.get("clicks") or 1)
            if kind != "move":
                self._pressed = kind == "down"
            if kind == "down":
                await page.mouse.down(button=_button(command.get("button")), click_count=clicks)
            elif kind == "up":
                await page.mouse.up(button=_button(command.get("button")), click_count=clicks)
        elif kind == "text":
            # The browser's own composed input: accents and non-Latin scripts
            # arrive intact rather than as synthetic keydowns.
            await page.keyboard.insert_text(str(command.get("text") or ""))
        elif kind == "key":
            await page.keyboard.press(str(command.get("key") or ""))
        elif kind == "keydown":
            key = str(command.get("key") or "")
            try:
                await page.keyboard.down(key)
                self._held_keys.add(key)
            except Exception:                                # noqa: BLE001 — not a key Chromium knows
                if len(key) == 1:
                    await page.keyboard.insert_text(key)     # a letter no US keyboard has
        elif kind == "keyup":
            key = str(command.get("key") or "")
            if key in self._held_keys:
                self._held_keys.discard(key)
                await page.keyboard.up(key)
        elif kind == "type":
            # Typed on a phone's keyboard, which hands over whole words: each
            # letter pressed in turn (letters no US keyboard has as text).
            await page.keyboard.type(str(command.get("text") or ""), delay=45)
        elif kind == "scroll":
            await page.mouse.wheel(0, _scroll_dy(command))
        elif kind == "nav":
            await page.goto(_web_url(command.get("url")), wait_until="commit",
                            timeout=30000)
        elif kind == "back":
            await page.go_back(wait_until="commit", timeout=30000)
        elif kind == "forward":
            await page.go_forward(wait_until="commit", timeout=30000)
        elif kind == "reload":
            await page.reload(wait_until="commit", timeout=30000)
        elif kind == "clear_checks":
            site, removed = await self.browser.clear_checks()
            if not site:
                notice = "Open the site that's stuck on its check first."
            elif removed:
                notice = (f"Cleared {site}'s bot check and reopened the page. "
                          "Hand back to keep it cleared.")
            else:
                notice = f"{site} had no bot check saved. Reopened the page fresh anyway."
            self.event("control", {"held": True, "notice": notice})

    def _stopped(self):
        """A tool failed: whatever the viewer was told the agent is doing,
        it has stopped doing it."""
        self.event("live", {"action": "", "busy": False})

    def notification(self, message):
        method = message.get("method") or ""
        if method == LIVE_PREFIX + "watch":
            self.browser.watch((message.get("params") or {}).get("seconds"))
        elif method == LIVE_PREFIX + "control":
            self._control(message.get("params"))
        elif method == LIVE_PREFIX + "input":
            self._input(message.get("params"))
        elif method == "notifications/initialized":
            # Tells FreeClaw this user's browser exists, so a viewer that was
            # already open starts its watch from the agent's first action.
            self.event("live", {"ready": True})

    async def serve(self):
        loop = asyncio.get_running_loop()
        inbox = asyncio.Queue()

        def reader():
            # A thread rather than an asyncio pipe reader: the latter isn't
            # available for stdin on Windows' proactor loop.
            try:
                for raw in sys.stdin.buffer:
                    loop.call_soon_threadsafe(inbox.put_nowait, raw)
            finally:
                loop.call_soon_threadsafe(inbox.put_nowait, None)

        threading.Thread(target=reader, daemon=True, name="stdin").start()
        tasks = set()
        while True:
            raw = await inbox.get()
            if raw is None:
                break
            try:
                message = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                continue
            if not isinstance(message, dict):
                continue
            if message.get("method") and "id" in message:
                # A task, so the watch lease and pings are still read while a
                # tool call is in the middle of a page load.
                task = asyncio.ensure_future(self.request(message))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
            elif message.get("method"):
                self.notification(message)
        await self.browser.close()


# Playwright drives Chromium through a Node.js driver, and each user's browser
# server starts its own: measured at 144MB PSS, nearly as much as the Chromium
# beside it (~190MB). Its JavaScript is plumbing — relaying protocol messages
# and screenshots — so a small heap and no JIT cost it nothing measurable:
# 104MB with these, the same steps in the same time, every tool and the live
# view's frames still working. That's ~40MB a user back on a small machine.
# (--lite-mode went further and broke the driver outright.) Only a default:
# whatever NODE_OPTIONS the environment already has is left alone.
DRIVER_NODE_OPTIONS = "--max-old-space-size=64 --max-semi-space-size=1 --jitless"


def main():
    # Before anything starts the driver: it reads NODE_OPTIONS when it launches.
    os.environ.setdefault("NODE_OPTIONS", DRIVER_NODE_OPTIONS)
    if sys.platform == "win32":
        # Playwright drives Chromium through a subprocess, which only the
        # proactor loop supports on Windows. The default since 3.8; pinned so
        # an embedding that changed the policy doesn't break the browser.
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    asyncio.run(Server().serve())


if __name__ == "__main__":
    main()
