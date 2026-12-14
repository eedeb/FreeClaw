"""Themes, in Settings → Theme: Talon's look, the holiday themes, or FreeClaw's own.

From Talon (FreeClaw's hosted version). Each theme is a folder in themes/ (a
stylesheet, a logo, the images it uses), served at /themes/<key>/<file> with
the file's mtime in the URL so an edited stylesheet is never served stale.
On the way out, every page gets:

  * Talon's look underneath (themes/talon: its colours, type and eagle mark),
    unless the theme is "classic", FreeClaw's own;
  * a holiday theme's stylesheet on top of it, and its scene (snow, falling
    leaves, a harvest) just inside <body>;
  * the live 3D eagle (eagle/, /eagle/talon-eagle.js) in the chat's bottom
    right, dressed for the theme (<meta name="talon-outfit">);
  * FC_WORDMARK in place of "FreeClaw" in the wordmark spots (the sidebar, the
    splash, page titles), if set ("Talon" makes it Talon by name too).

FreeClaw's templates aren't changed: the page is rewritten as it's sent, the
way Talon's hosting skins it. The choice is FC_THEME in .env (default "talon"),
for every agent on this FreeClaw. FC_EAGLE=off keeps the eagle out.
"""
import os
import random
import re

THEMES_DIR = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "themes"))
EAGLE_DIR = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "eagle"))
ENV = "FC_THEME"
WORDMARK_ENV = "FC_WORDMARK"
EAGLE_ENV = "FC_EAGLE"
DEFAULT = "talon"
CLASSIC = "classic"
SKIN = "talon"
# FreeClaw's templates name their logo by this address; a theme swaps it.
STOCK_LOGO = "https://freeclaw.eedeb.dev/eagle.png"


def _snowfall(count=36, seed=25):
    """The Christmas theme's snow and fire: `count` flakes, each its own size, speed,
    drift and start, styled by its theme.css (.xmas-snow). A fixed seed, so
    every page is the same markup — and the same size to send — every time.
    Bigger flakes are nearer: fainter blur, faster fall. Negative delays put
    them mid-fall when the page opens, rather than all starting at the top."""
    rng = random.Random(seed)
    flakes = []
    for _ in range(count):
        near = rng.random()
        size = 4 + near * 9                       # 4-13px
        delay = rng.uniform(0, 26)
        # Concrete values on the element, and the drift as one of six fixed
        # keyframes (class f0-f5): Safari resolves var() inside @keyframes
        # once rather than per element, which lined every flake up on one
        # diagonal on iPhones.
        flakes.append(
            f'<i class="f{rng.randrange(6)}" style="left:{rng.uniform(0, 100):.1f}%;'
            f"animation-duration:{rng.uniform(17, 26) - near * 7:.1f}s;animation-delay:-{delay:.1f}s\">"
            f'<b style="width:{size:.1f}px;height:{size:.1f}px;opacity:{0.14 + near * 0.3:.2f};'
            f"filter:blur({near * 1.6:.1f}px);animation-duration:{rng.uniform(3.5, 7):.1f}s;"
            f'animation-delay:-{delay:.1f}s"></b></i>')
    # A fireside scene resting on the chat bar — a tree, the fireplace with
    # stockings, presents — before the flakes so snow falls in front of it
    # (styled by theme.css: .xmas-scene).
    fire = ('<span class="xmas-glow"></span>'
            '<span class="xmas-scene">'
            '<span class="tree"><span class="star"></span>'
            '<span class="tier t1"></span><span class="tier t2"></span><span class="tier t3"></span>'
            '<span class="trunk"></span>'
            + "".join(f'<span class="bauble b{n}"></span>' for n in range(1, 8)) +
            '</span>'
            '<span class="gift g4"></span>'
            '<span class="xmas-fire"><span class="hearth">'
            '<span class="stocking s1"></span><span class="stocking s2"></span>'
            '<span class="opening">'
            '<span class="log one"></span><span class="log two"></span>'
            '<span class="flame f1"></span><span class="flame f2"></span>'
            '<span class="flame f3"></span><span class="flame f4"></span>'
            '<span class="ember e1"></span><span class="ember e2"></span><span class="ember e3"></span>'
            '</span></span></span>'
            '<span class="gifts"><span class="gift g1"></span><span class="gift g2"></span>'
            '<span class="gift g3"></span></span>'
            '</span>')
    return '<div class="xmas-snow" aria-hidden="true">' + fire + "".join(flakes) + "</div>"


# Fall colours: burnt orange, rust, amber, brown.
_LEAF_COLOURS = ("#e8641b", "#c8401c", "#f2a024", "#a3541f", "#d4881a", "#8c2f1a")
# Harvest colours for Thanksgiving: more red and gold, less orange.
_HARVEST_COLOURS = ("#b8321f", "#d9661c", "#e0a526", "#8c2f1a", "#a3541f", "#c4881a", "#9e2a2b")


def _falling_leaves(rng, count, colours):
    """`count` falling leaves (maple or oak), each tumbling as it falls with
    its own colour, size, drift and spin — the autumn themes' <i> elements,
    styled by their theme.css (.fall-leaves > i)."""
    parts = []
    for _ in range(count):
        near = rng.random()
        size = 20 + near * 20
        fall = rng.uniform(16, 26) - near * 6
        sway = rng.uniform(2.6, 4.8)
        delay = rng.uniform(0, 26)
        # Concrete values on each element; drift (f0-f5) and spin (s0-s5) as
        # fixed keyframes picked by class — never var() inside @keyframes,
        # which Safari resolves once for every element (see _snowfall).
        parts.append(
            f'<i class="{rng.choice("mo")} f{rng.randrange(6)} s{rng.randrange(6)}" '
            f'style="left:{rng.uniform(0, 100):.1f}%;animation-duration:{fall:.1f}s;'
            f'animation-delay:-{delay:.1f}s">'
            f'<b style="width:{size:.0f}px;height:{size:.0f}px;opacity:{0.32 + near * 0.33:.2f};'
            f"background:{rng.choice(colours)};"
            f"animation-duration:{sway:.1f}s,{fall:.1f}s,{sway * .8:.1f}s;"
            f'animation-delay:-{delay:.1f}s,-{delay:.1f}s,-{delay:.1f}s"></b></i>')
    return parts


def _leaf_pile(rng, n, width, colours):
    """A pile of gathered leaves: `n` overlapping leaves heaped into a mound
    `width` px wide, wider and lower toward the edges (.leafpile > span)."""
    leaves = []
    for _ in range(n):
        t = rng.random()                              # 0 at an edge, .5 the middle
        x = t * (width - 14)
        h = (1 - abs(t - .5) * 2) ** .8 * 26          # heaped: higher in the middle
        leaves.append(
            f'<span class="{rng.choice("mo")}" style="left:{x:.0f}px;'
            f'bottom:{rng.uniform(0, h):.0f}px;--c:{rng.choice(colours)};'
            f'rotate:{rng.randint(-80, 80)}deg;--s:{rng.randint(14, 20)}px"></span>')
    return "".join(leaves)


def _leaffall(count=24, seed=31):
    """The Halloween theme's autumn: falling leaves; hay bales and piles of
    gathered leaves on the chat bar; two bats that cross the screen now and
    then; and cobwebs in the top corners. Fixed seed, as for the snow."""
    rng = random.Random(seed)
    parts = _falling_leaves(rng, count, _LEAF_COLOURS)
    # Hay bales with gathered leaves (and a jack-o'-lantern on one), resting
    # on the chat bar — first in the layer, so the falling leaves pass in
    # front of them (theme.css: .hw-scene).
    parts.insert(0, '<span class="hw-scene">'
                 f'<span class="leafpile p1">{_leaf_pile(rng, 26, 70, _LEAF_COLOURS)}</span>'
                 '<span class="bale one"></span>'
                 '<span class="bale two"><span class="pumpkin"><span class="eye l"></span><span class="eye r"></span><span class="grin"></span></span></span>'
                 f'<span class="leafpile p2">{_leaf_pile(rng, 30, 84, _LEAF_COLOURS)}</span>'
                 '</span>')
    parts.append('<u class="bat" style="top:18%;animation-duration:34s;animation-delay:-6s"><b></b></u>')
    parts.append('<u class="bat" style="top:31%;animation-duration:47s;animation-delay:-29s"><b></b></u>')
    parts.append('<s class="web left"></s><s class="web right"></s>')
    return '<div class="fall-leaves" aria-hidden="true">' + "".join(parts) + "</div>"


# The Thanksgiving table's pieces, drawn as small inline SVGs (styled and
# placed by thanksgiving/theme.css, .tg-scene). Each one's lowest point is the
# bottom of its own viewBox, so everything stands exactly on the tabletop.
def _candlestick(cls):
    """A brass candlestick with a cream taper; the flame flickers (CSS)."""
    return (
        f'<svg class="candle {cls}" viewBox="0 0 26 100" width="24" height="92">'
        f'<defs><radialGradient id="tg-halo-{cls}"><stop offset="0" stop-color="#ffd27a" stop-opacity=".9"/>'
        '<stop offset=".45" stop-color="#ffb84a" stop-opacity=".35"/>'
        '<stop offset="1" stop-color="#ffb84a" stop-opacity="0"/></radialGradient></defs>'
        f'<circle class="halo" cx="13" cy="9" r="13" fill="url(#tg-halo-{cls})"/>'
        '<path class="flame" d="M13 1 C16 6 17.5 9.5 16 12.5 C15 14.5 11 14.5 10 12.5 C8.5 9.5 10 6 13 1 Z" fill="#ffc64a"/>'
        '<path class="flame" d="M13 6 C14.4 8.6 14.8 10.6 14 12 C13.4 13 12.6 13 12 12 C11.2 10.6 11.6 8.6 13 6 Z" fill="#fff4cc"/>'
        '<path d="M13 13 V16" stroke="#3a2a1a" stroke-width="1"/>'
        '<rect x="9" y="15" width="8" height="34" rx="1.5" fill="#f2e6cc"/>'
        '<rect x="9" y="15" width="2.6" height="34" rx="1.2" fill="#fffaf0" opacity=".7"/>'
        '<path d="M15.5 15 C15.5 19 16.6 20 16.6 23 C16.6 25 15.4 25 15.4 23" fill="#f7eedb"/>'
        '<ellipse cx="13" cy="50" rx="9" ry="2.6" fill="#c8973a"/>'
        '<path d="M11 52 H15 L14.2 62 C16.5 63 16.5 67 14.2 68 L14.6 88 H11.4 L11.8 68 C9.5 67 9.5 63 11.8 62 Z" fill="#b8862e"/>'
        '<path d="M12 53 V87" stroke="#e8c070" stroke-width=".8" opacity=".6"/>'
        '<path d="M4 97 C4 92 8 89 13 89 C18 89 22 92 22 97 Z" fill="#a8782a"/>'
        '<ellipse cx="13" cy="97" rx="10" ry="3" fill="#8a6020"/>'
        '<path d="M7 94 C9 91 11 90.5 13 90.5" stroke="#e8c070" stroke-width=".9" fill="none" opacity=".7"/>'
        '</svg>')


_PIE_STAND = (
    # A pumpkin pie, a slice's worth of cream on top, on a cake stand.
    '<svg class="pie" viewBox="0 0 86 62" width="86" height="62">'
    '<ellipse cx="43" cy="59" rx="15" ry="3" fill="#cfc6b4"/>'
    '<path d="M38 57 L40 40 H46 L48 57 Z" fill="#e3dccd"/>'
    '<path d="M41 42 V56" stroke="#fffaf0" stroke-width="1" opacity=".6"/>'
    '<ellipse cx="43" cy="39" rx="40" ry="5" fill="#e9e2d4"/>'
    '<ellipse cx="43" cy="38" rx="36" ry="3.4" fill="#f6f1e6"/>'
    '<path d="M15 24 H71 L67 36 H19 Z" fill="#a4a9b2"/>'
    '<path d="M17 26.5 H69" stroke="#cfd3da" stroke-width="1" opacity=".7"/>'
    '<ellipse cx="43" cy="24" rx="29" ry="7.5" fill="#d9a35c"/>'
    '<ellipse cx="43" cy="23.5" rx="24" ry="5.2" fill="#c0611c"/>'
    '<ellipse cx="38" cy="22.5" rx="10" ry="1.8" fill="#d97a2c" opacity=".55"/>'
    '<g fill="#d9a35c"><circle cx="16" cy="23" r="2.5"/><circle cx="22" cy="19.4" r="2.5"/>'
    '<circle cx="31" cy="17.4" r="2.5"/><circle cx="40" cy="16.6" r="2.5"/><circle cx="49" cy="16.8" r="2.5"/>'
    '<circle cx="58" cy="18.2" r="2.5"/><circle cx="65" cy="20.8" r="2.5"/><circle cx="70" cy="23.6" r="2.3"/></g>'
    '<path d="M37 22 C36 17 40 14 43 16 C46 14 49 17 47 21 C49 22 47 25 42 24.5 C37 25 35 23 37 22 Z" fill="#fbf3e6"/>'
    '</svg>')

_TURKEY = (
    # The centrepiece: a roast turkey on a platter, with herbs and cranberries.
    '<svg class="turkey" viewBox="0 0 156 84" width="156" height="84">'
    '<defs><radialGradient id="tg-roast" cx=".42" cy=".32" r=".75">'
    '<stop offset="0" stop-color="#e3a24f"/><stop offset=".45" stop-color="#c06f27"/>'
    '<stop offset="1" stop-color="#7c3f14"/></radialGradient></defs>'
    '<ellipse cx="78" cy="78" rx="74" ry="6" fill="#d8d0bf"/>'
    '<ellipse cx="78" cy="76.5" rx="66" ry="4.4" fill="#f1ebdf"/>'
    '<ellipse cx="78" cy="76.5" rx="56" ry="2.8" fill="#e6dccb"/>'
    '<g fill="#5f7a2e"><ellipse cx="30" cy="72" rx="8" ry="3" transform="rotate(-14 30 72)"/>'
    '<ellipse cx="124" cy="72" rx="8" ry="3" transform="rotate(14 124 72)"/>'
    '<ellipse cx="42" cy="74" rx="6" ry="2.4" transform="rotate(10 42 74)"/>'
    '<ellipse cx="113" cy="74" rx="6" ry="2.4" transform="rotate(-10 113 74)"/></g>'
    '<g fill="#a51e2b"><circle cx="36" cy="71" r="2.2"/><circle cx="40" cy="69.5" r="2"/>'
    '<circle cx="118" cy="71" r="2.2"/><circle cx="114" cy="69.5" r="2"/><circle cx="121" cy="68.5" r="1.8"/></g>'
    '<path d="M38 70 C34 52 48 30 78 28 C108 30 122 52 118 70 Z" fill="url(#tg-roast)"/>'
    '<path d="M54 44 C60 36 70 33 80 33" stroke="#f2c27a" stroke-width="3" fill="none" stroke-linecap="round" opacity=".55"/>'
    '<path d="M64 60 C70 64 86 64 92 60" stroke="#7c3f14" stroke-width="1.4" fill="none" opacity=".5"/>'
    '<g><path d="M46 62 C36 60 30 52 33 45 C36 39 46 40 52 48 C56 53 54 62 46 62 Z" fill="#b5631f"/>'
    '<path d="M34 46 L24 36" stroke="#efe6d6" stroke-width="4" stroke-linecap="round"/>'
    '<circle cx="22" cy="34" r="4.4" fill="#fbf6ec"/><circle cx="22" cy="34" r="2.2" fill="#e4dac8"/></g>'
    '<g><path d="M110 62 C120 60 126 52 123 45 C120 39 110 40 104 48 C100 53 102 62 110 62 Z" fill="#b5631f"/>'
    '<path d="M122 46 L132 36" stroke="#efe6d6" stroke-width="4" stroke-linecap="round"/>'
    '<circle cx="134" cy="34" r="4.4" fill="#fbf6ec"/><circle cx="134" cy="34" r="2.2" fill="#e4dac8"/></g>'
    '<path d="M38.5 41 C40 40 42 40 43 41" stroke="#f2c27a" stroke-width="1.6" fill="none" opacity=".6"/>'
    '</svg>')

_SIDES = (
    # A bowl of cranberry sauce with a spoon, and two little gourds.
    '<svg class="sides" viewBox="0 0 78 34" width="78" height="34">'
    '<path d="M2 16 C2 28 10 33 21 33 C32 33 40 28 40 16 Z" fill="#efe8da"/>'
    '<path d="M5 18 C6 26 12 30 21 30" stroke="#ffffff" stroke-width="1.2" fill="none" opacity=".6"/>'
    '<ellipse cx="21" cy="16" rx="19" ry="4" fill="#d7cebd"/>'
    '<ellipse cx="21" cy="15.4" rx="16" ry="3" fill="#8e1626"/>'
    '<path d="M10 15 C13 11 17 10 21 10 C25 10 29 11 32 15" fill="#a51e2b"/>'
    '<ellipse cx="17" cy="12.6" rx="3" ry="1" fill="#e05a68" opacity=".6"/>'
    '<path d="M27 13 L37 2" stroke="#c9ccd2" stroke-width="2" stroke-linecap="round"/>'
    '<ellipse cx="55" cy="25" rx="11" ry="8.5" fill="#e07a1f"/>'
    '<path d="M48 19 C46 24 46 28 49 32 M55 16.6 V33.4 M62 19 C64 24 64 28 61 32" stroke="#b4560e" stroke-width="1.2" fill="none"/>'
    '<path d="M55 17 C55 13.5 57 12.5 59 12.5" stroke="#5c6a24" stroke-width="2.4" fill="none" stroke-linecap="round"/>'
    '<ellipse cx="71" cy="28.5" rx="6.5" ry="5.2" fill="#ece3cf"/>'
    '<path d="M67 26 C66 29 66.6 31.5 68 33 M71 23.4 V33.6 M75 26 C76 29 75.4 31.5 74 33" stroke="#cdbf9f" stroke-width="1" fill="none"/>'
    '<path d="M71 23.6 C71 21.4 72.4 20.6 73.6 20.8" stroke="#6b5a2a" stroke-width="1.8" fill="none" stroke-linecap="round"/>'
    '</svg>')


def _harvest(count=24, seed=47):
    """The Thanksgiving theme: the same falling leaves in harvest colours,
    and on the chat bar a table laid for dinner — a wooden tabletop with a
    cranberry runner, a roast turkey on a platter in the middle, a pumpkin pie
    on a cake stand, cranberry sauce and gourds, a candlestick at each end. No
    bats, no cobwebs. Fixed seed, as for the snow."""
    rng = random.Random(seed)
    parts = _falling_leaves(rng, count, _HARVEST_COLOURS)
    parts.insert(0, '<span class="tg-scene"><span class="runner"></span>'
                 f'{_candlestick("l")}{_PIE_STAND}{_TURKEY}{_SIDES}{_candlestick("r")}'
                 '</span>')
    return '<div class="fall-leaves" aria-hidden="true">' + "".join(parts) + "</div>"


# The picker lists these in this order. A holiday theme goes on top of Talon's
# look and dresses the eagle; `html` goes in right after <body>.
THEMES = {
    "talon": {"name": "Talon", "logo": "mark.png"},
    "christmas": {"name": "Christmas", "outfit": "santa", "logo": "eagle.png", "html": _snowfall()},
    "halloween": {"name": "Halloween", "outfit": "pumpkin", "logo": "eagle.png", "html": _leaffall()},
    "thanksgiving": {"name": "Thanksgiving", "outfit": "pilgrim", "logo": "eagle.png", "html": _harvest()},
    "classic": {"name": "Classic FreeClaw", "classic": True},
}

# Where FreeClaw's own wordmark sits, never a bare "FreeClaw" (that would
# rewrite sentences talking about the software).
WORDMARK_SPOTS = ('<span class="sb-brand">FreeClaw</span>', '<div class="splash-name">FreeClaw</div>',
                  '<div class="empty-name">FreeClaw</div>', "<h1>FreeClaw</h1>", "<title>FreeClaw",
                  "Message FreeClaw\u2026", 'alt="FreeClaw"',
                  'name="apple-mobile-web-app-title" content="FreeClaw"')

_BODY_OPEN = re.compile(r"<body\b[^>]*>", re.I)


def selected(env=None):
    """The theme key in use."""
    key = str((env or os.environ).get(ENV, "") or "").strip().lower()
    return key if key in THEMES else DEFAULT


def eagle_on(key=None):
    if os.environ.get(EAGLE_ENV, "on").strip().lower() in ("0", "off", "false", "no"):
        return False
    return not THEMES.get(key or selected(), {}).get("classic")


def stamp(path):
    try:
        return int(os.path.getmtime(path))
    except OSError:
        return 0


def theme_url(key, name):
    return f"/themes/{key}/{name}?v={stamp(os.path.join(THEMES_DIR, key, name))}"


def eagle_url():
    return f"/eagle/talon-eagle.js?v={stamp(os.path.join(EAGLE_DIR, 'talon-eagle.js'))}"


def _after_body_open(page, extra):
    """`page` with `extra` just inside its real <body> tag (searched for after
    </head>: a page's CSS can mention "<body>" in a comment)."""
    head_end = page.lower().find("</head>")
    m = _BODY_OPEN.search(page, head_end if head_end >= 0 else 0)
    if not m:
        return page
    return page[:m.end()] + extra + page[m.end():]


def render(page, key=None):
    """`page` (a FreeClaw HTML page) dressed in theme `key` (default: the one
    selected)."""
    key = key if key in THEMES else selected()
    spec = THEMES[key]
    head = ""
    if not spec.get("classic"):
        head += f'<link rel="stylesheet" href="{theme_url(SKIN, "theme.css")}">'
        if key != SKIN:
            head += f'<link rel="stylesheet" href="{theme_url(key, "theme.css")}">'
        if spec.get("outfit"):
            head += f'<meta name="talon-outfit" content="{spec["outfit"]}">'
    if head and "</head>" in page:
        # Just before </head>: after the page's own <style>, so it wins the cascade.
        page = page.replace("</head>", head + "</head>", 1)
    logo = spec.get("logo")
    if logo:
        page = page.replace(STOCK_LOGO, theme_url(key if key != SKIN else SKIN, logo))
    word = os.environ.get(WORDMARK_ENV, "").strip()
    if word and word != "FreeClaw" and all(c not in word for c in "<>\"&"):
        for spot in WORDMARK_SPOTS:
            page = page.replace(spot, spot.replace("FreeClaw", word))
    if spec.get("html"):
        page = _after_body_open(page, spec["html"])
    if eagle_on(key) and "</body>" in page and "talon-eagle.js" not in page:
        page = page.replace("</body>", f'<script src="{eagle_url()}" defer></script></body>', 1)
    return page


def picker():
    return [{"key": k, "name": v["name"]} for k, v in THEMES.items()]
