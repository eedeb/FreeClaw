"""browser_do: the fast loop. A goal in, Jev clicking toward it.

The main model drives the browser by screenshot, one 2-4 second request per
click. For the routine part of a web task — search, filter, sort, open a
menu, page through results — that is a large model deciding which of thirty
buttons to press. Here the main model hands over a short goal instead, and
each step is:

  1. the page as text: its controls on screen, numbered, with labels and
     where to click (browser_server fast_step — no screenshot);
  2. Jev picks the next control, or scroll / back / done / stop (~0.2s);
  3. the browser clicks it — or, for a text field, types what a small model
     says to type there.

Where the controls as text don't have it — a canvas game, a map, a picture
that is a button — or Jev isn't sure of a pick, the loop looks instead: a
screenshot goes to Jev with a Box question (jev.browser_box), and the browser
clicks the middle of the box Jev draws, once what's under that point has
passed the same never-press check as the list (a "probe").

until Jev says the goal is met, the loop is unsure, stuck or out of steps.
The main model then gets one screenshot and a list of what was done, and
carries on from there.

What it never does: press anything that spends money, sends a message or
deletes (jev.RISKY_CONTROL) — those controls are never offered — and keep
going when Jev isn't confident: an unsure step it can't settle by looking
hands back rather than guesses.
"""
import json
import time
from urllib.parse import urlsplit

from src.logging_setup import get_logger
import src.jev as jev

logger = get_logger(__name__)

DEFAULT_STEPS = 8
_APPLYING_KINDS = {"link", "radio", "checkbox", "switch", "option", "menuitem",
                   "menuitemradio", "menuitemcheckbox", "tab"}
MAX_STEPS = 15
# A look when the list's pick was "scroll" has to be surer than one when the
# list had nothing: scrolling on is a fine move on a long results page, and a
# look then should only win when it plainly sees the thing to press.
SIGHT_AFTER_SCROLL = {"confidence": 0.75, "there": 0.85}
TIME_BUDGET_SECONDS = 120

# Why the loop stopped, as the main model reads it.
_ENDINGS = {
    "done": "Goal reached, by the fast loop's judgment — check the screenshot.",
    "stop": "Stopped: the page needs the user (sign-in, CAPTCHA, payment), the next step is a "
            "purchase, message or deletion, or the page is blocked.",
    "unsure": "Handed back: the fast loop wasn't confident what to do next. Carry on yourself.",
    "repeat": "Handed back: the same move wasn't changing anything.",
    "steps": "Handed back: out of steps.",
    "time": "Handed back: out of time.",
    "stopped": "Stopped by the user.",
    "check": "Stopped: the site is showing a human check (CAPTCHA). Hand it to the user with "
             "request_captcha_help.",
    "error": "Handed back after a browser error.",
    "nojev": "The fast loop needs Jev and couldn't reach it. Use the browser tools directly.",
}
# Endings where the fast loop gives up but the task isn't over.
_HANDBACKS = {"unsure", "repeat", "steps", "time", "error"}


def _page_of(url):
    """A URL without its #fragment: a jump within the page isn't a new page."""
    return (url or "").split("#", 1)[0]


def _describe(element):
    return f'{element.get("kind")} "{(element.get("text") or "")[:50]}"'


# The words of the pages a run went through, handed back with what it did. A
# run that paged through a list told the agent which links it had clicked and
# nothing of what was on them, so whatever the list said was never read by
# anyone (2026-12-29). Each page's words once, the whole report bounded.
PAGE_WORDS = 2000
REPORT_WORDS = 8000


def _page_words(seen):
    """(the pages passed as text, how many): [(title, url, words)] in order,
    clipped to REPORT_WORDS in all. A page there's no room for is named, so
    it's clear it wasn't read."""
    out, room, left_out = [], REPORT_WORDS, []
    for title, url, words in seen:
        words = words if len(words) <= PAGE_WORDS else words[:PAGE_WORDS].rstrip() + "… [cut]"
        if len(words) > room:
            left_out.append(url)
            continue
        room -= len(words)
        out.append(f"[{title or '(untitled)'} | {url}]\n{words}")
    if not out:
        return "", 0
    text = "Text in view along the way:\n" + "\n\n".join(out)
    if left_out:
        text += "\n\nAlso passed, text not included (open them to read them): " + ", ".join(left_out)
    return text, len(out)


def run(goal, step, type_text, cancelled, max_steps=DEFAULT_STEPS, look=None):
    """Drive toward `goal`. `step(args)` runs fast_step and returns its parsed
    JSON (raising on a browser error); `type_text(goal, element, page)`
    returns what to type into a field, or None; `cancelled()` is the Stop
    button; `look()` returns (JPEG bytes, width, height) of the screen in
    click coordinates, or None (no looking). Returns (summary text, log of
    steps)."""
    try:
        max_steps = max(1, min(int(max_steps or DEFAULT_STEPS), MAX_STEPS))
    except (TypeError, ValueError):
        max_steps = DEFAULT_STEPS
    started = time.monotonic()
    done_so_far, log = [], []
    ending = "steps"
    last_sig = None
    # Each move as (page path, move, control, option), in order: going back
    # to a move made two steps ago — sort by price, sort by reviews, sort by
    # price — is the loop undoing itself, and it hands back rather than
    # flip-flopping until the step budget runs out.
    moves = []
    # Pages this run has gone forward from. "back" is offered only while
    # there's one: past it is wherever the agent was before it chose to start
    # here. Unbounded, a loop on ESPN went back four times in a row — off the
    # team page it was started on, through the site's home, to about:blank.
    depth = 0
    # Each forward step as (page it was taken on, control taken), and per
    # page the controls that led somewhere the loop then went back from. A
    # wrong turn isn't offered again: on ESPN the loop clicked a team, went
    # back, scrolled, and clicked the same team again, five times over,
    # until its steps ran out.
    forward, wrong = [], {}
    # What's been typed where: (page path, field, text). Typing the same text
    # into the same field again is a search that didn't get anywhere — on
    # ESPN, a fantasy team's name into the site search four times, ~23s.
    # The page around it changes (the suggestions), so the repeat check
    # above doesn't see it.
    typed = set()
    # Fields typed into since the last click, per page: not offered again
    # until something is pressed. A field typed into stays a field to type
    # into in the list, and Jev picked it again instead of the button that
    # submits it (a game's answer box: typed, typed again, handed back).
    filled = {}
    # What the browser said along the way (a site's bot check it cleared):
    # passed on, since only this summary reaches the agent.
    notes = []
    raw_step = step
    # Points clicked by sight, per page as it looked: the same point on the
    # same screen again is the look not getting anywhere.
    looked = set()

    # (title, url, words) of each screen as it was passed, once each.
    passed = []

    def step(args):
        page = raw_step(args)
        words = str(page.get("words") or "").strip()
        if words and not page.get("stale") and all(words != w for _t, _u, w in passed):
            passed.append((page.get("title"), page.get("url") or "", words))
        if page.get("note") and page["note"] not in notes:
            notes.append(page["note"])
        return page

    def by_sight(page, strict=False):
        """A click found by looking at the screen: (x, y, element) or None."""
        if look is None or cancelled():
            return None
        try:
            shot = look()
        except Exception:                                    # noqa: BLE001
            logger.exception("browser_do couldn't take a screenshot to look at")
            return None
        if not shot:
            return None
        image, width, height = shot
        answer = jev.browser_box(goal, image, done_so_far)
        if not answer:
            return None
        log.append({"url": page.get("url"), "move": "look",
                    **{k: v for k, v in answer.items() if k != "box"}})
        edges = answer.get("box")
        if not edges or (strict and any(answer.get(k, 0) < v for k, v in SIGHT_AFTER_SCROLL.items())):
            return None
        x = min(width - 1, max(0, int((edges["left"] + edges["right"]) / 2 * width)))
        y = min(height - 1, max(0, int((edges["top"] + edges["bottom"]) / 2 * height)))
        seen = tuple((e.get("text"), e.get("y")) for e in page.get("elements") or ())
        key = (_page_of(page.get("url")), seen, x // 16, y // 16)
        if key in looked:
            return None
        try:
            hit = raw_step({"action": "probe", "x": x, "y": y})
        except Exception:                                    # noqa: BLE001
            return None
        if (any(jev.RISKY_CONTROL.search(hit.get(k) or "") for k in ("text", "form"))
                or jev.changes_access(hit.get("text"), page.get("url"), page.get("title"))):
            log[-1]["refused"] = (hit.get("text") or "")[:40]
            return None
        looked.add(key)
        log[-1]["point"] = [x, y]
        return x, y, {"kind": hit.get("tag") or "spot",
                      "text": hit.get("text") or f"the spot at {x},{y}", "x": x, "y": y}

    try:
        page = step({"action": "observe"})
    except Exception as e:                                   # noqa: BLE001
        return f"{_ENDINGS['error']} ({e})", log
    for _n in range(max_steps):
        if cancelled():
            ending = "stopped"
            break
        if time.monotonic() - started > TIME_BUDGET_SECONDS:
            ending = "time"
            break
        if page.get("blocker"):
            ending = "check"
            break
        here = _page_of(page.get("url"))
        decision = jev.browser_step(goal, page, done_so_far, can_go_back=depth > 0,
                                    avoid=set(wrong.get(here, ())) | filled.get(here, set()))
        if decision is None:
            ending = "nojev" if not log else "unsure"
            break
        log.append({"url": page.get("url"), **{k: v for k, v in decision.items() if k not in ("element",)},
                    **({"control": _describe(decision["element"])} if decision.get("element") else {})})
        move = decision["move"]
        # Not sure from the list, or the list says the thing isn't in it:
        # look at the screen before handing back or scrolling on.
        sight = by_sight(page, strict=move == "scroll") if move in ("unsure", "scroll") else None
        if move in ("done", "stop", "unsure") and not sight:
            ending = move
            break
        element = decision.get("element") or {}
        if not sight:
            # A repeat is the same move on the same page *as it looked*:
            # scrolling twice to reach a button at the bottom is progress,
            # because what's on screen changed in between.
            seen = tuple((e.get("text"), e.get("y")) for e in page.get("elements") or ())
            sig = (page.get("url"), move, element.get("text"), element.get("x"), element.get("y"), seen)
            made = (urlsplit(page.get("url") or "").path, move, element.get("text"), decision.get("option"))
            if sig == last_sig or (move in ("click", "select", "type") and len(moves) >= 2
                                   and made == moves[-2] != moves[-1]):
                # The list's moves aren't getting anywhere: one look first.
                sight = by_sight(page)
                if not sight:
                    ending = "repeat"
                    break
            else:
                last_sig = sig
                moves.append(made)
        if sight:
            x, y, element = sight
            move = "click"
            last_sig = None
        args = {"action": move}
        if move in ("click", "type", "select"):
            args.update({"x": element.get("x"), "y": element.get("y"), "ref": element.get("ref") or 0,
                         "label": (element.get("text") or "")[:40]})
        # Controls that usually apply something — a link, a sort option, a
        # filter checkbox or switch — get the longer wait for the page to
        # start changing; a plain button often only opens a menu.
        if move == "click" and (element.get("kind") or "") in _APPLYING_KINDS:
            args["link"] = True
        if move == "select":
            args["text"] = decision.get("option") or ""
        if move == "type":
            text = type_text(goal, element, page)
            if text is None:
                args["action"] = move = "click"
            else:
                kind = (element.get("kind") or "") + " " + (element.get("text") or "")
                args.update({"text": text, "enter": "search" in kind.lower()})
                entry = (urlsplit(page.get("url") or "").path, jev.control_key(element), text.strip().lower())
                if entry in typed:
                    ending = "repeat"
                    break
                typed.add(entry)
        url_before = page.get("url")
        try:
            page = step(args)
        except Exception as e:                               # noqa: BLE001
            logger.warning("fast_step failed: %s", e)
            ending = "error"
            break
        if move == "back":
            depth = max(0, depth - 1)
            if forward:
                where, key = forward.pop()
                if key:
                    wrong.setdefault(where, set()).add(key)
        elif _page_of(page.get("url")) != _page_of(url_before):
            depth += 1
            forward.append((_page_of(url_before),
                            jev.control_key(element) if move in ("click", "select") and element else None))
        if move == "type":
            filled.setdefault(_page_of(url_before), set()).add(jev.control_key(element))
        elif move in ("click", "select", "back"):
            filled.clear()
        if page.get("stale"):
            # Nothing was done: the control had gone. Decide again on the
            # page as it is now (this still counts against the step budget).
            last_sig = None
            continue
        done_so_far.append(
            {"click": f"clicked {_describe(element)}" + (" (seen on the screen)" if sight else ""),
             "type": f"typed \"{args.get('text', '')}\" into {_describe(element)}"
                     + (" and pressed Enter" if args.get("enter") else ""),
             "select": f"chose \"{args.get('text', '')}\" in {_describe(element)}",
             "scroll": "scrolled down", "back": "went back"}[move])
    # Said first: the advisor and the stuck check read only the start of a long
    # result, and three reports that had read 24 pages between them looked like
    # three failures (2026-12-30).
    words, read = _page_words(passed)
    lines = [_ENDINGS[ending] + (f" Read {read} page{'s' * (read != 1)} on the way; what each said is below."
                                 if read else "")]
    if done_so_far:
        lines.append("Did: " + "; ".join(done_so_far) + ".")
    lines.extend(notes)
    if ending in _HANDBACKS:
        # A handback read as the end of the task: handed back before its
        # first click on a school calendar, the agent answered "the event
        # details wouldn't open" without clicking the link itself.
        lines.append(("Nothing was done, so the page is as it was. " if not done_so_far else "")
                     + "This isn't a dead end: carry on with the browser tools yourself (one "
                       "click is a click, not a browser_do), then finish the task.")
    lines.append(f"Now on: {page.get('title') or '(untitled)'} | {page.get('url') or ''}")
    if words:
        lines.append(words)
    logger.info("browser_do %r: %s after %d steps in %.1fs", goal[:80], ending, len(done_so_far),
                time.monotonic() - started)
    return "\n".join(lines), log
