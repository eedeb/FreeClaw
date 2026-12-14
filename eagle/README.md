# Talon, live

The 3D eagle from Talon (FreeClaw's hosted version), as plain three.js: same
blocks and colours as [eedeb/Talon-eagle](https://github.com/eedeb/Talon-eagle)'s
`TalonBird.tsx`, plus blended poses, blinking and props. `talon-eagle.js` is the
built bundle (three.js included, MIT); it's committed, so running FreeClaw needs
no Node. `src/themes.py` adds it to every page while a theme with the eagle is on
(Settings → Theme), served at `/eagle/talon-eagle.js`.

In the chat he stands in for the eagle on the empty screen, then stands by the
message box and acts out the turn: thinking, searching, browsing, writing code,
reading, mail, scheduling, making images, asking for an OK. He cheers when the
turn ends and, idle for a while, dozes off or lounges in a beanbag with his
phone (or lifts weights). A holiday theme dresses him (Santa hat, pumpkin,
pilgrim hat). He reads the chat's own markup (thinking dots, `.tool-live`
pills, the approval card, `body.busy`), so nothing else in FreeClaw knows he's
there. Off with reduced motion; the page is unchanged where WebGL isn't there.

`src/`:

| File | What |
|---|---|
| `bird.js` | The eagle: blocks, poses, props (`aim()` points a wing; a prop's `work()` drives his wings and head, its `tick()` animates it), outfits |
| `stage.js` | A see-through canvas over the page, an actor flown to a spot on screen |
| `app.js` | The chat: what he does for each part of a turn (`LOOKS`, `ACTIVITIES`) |
| `site.js` | A long page he flies down as you scroll (`<html data-talon-eagle="site">`) |
| `demo.js` | Every pose at once (`<html data-talon-eagle="demo">`) |
| `index.js` | The entry: picks the one for the page |

Rebuild after editing `src/`:

    mkdir -p /var/tmp/eagle-build && cd /var/tmp/eagle-build
    npm install three@0.181.0 esbuild@0.25.10
    node /path/to/FreeClaw/eagle/build.mjs
