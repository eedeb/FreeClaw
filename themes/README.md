# Themes

Settings → Theme. Each folder is a theme: `theme.css`, the logo it swaps in
(`logo` in `src/themes.py` THEMES), and any images its stylesheet uses. Served at
`/themes/<key>/<file>`, stamped with the file's mtime so an edited stylesheet is
never served stale.

`talon` is Talon's look (FreeClaw's hosted version): its colours and type
(Geist, SIL Open Font License, in `talon/fonts/`) and the eagle mark. The
holiday themes go on top of it and dress the live eagle (`eagle/`): Christmas
(snow, a fireside scene, a Santa hat), Halloween (falling leaves, a pumpkin),
Thanksgiving (a harvest, a pilgrim hat).

Adding a theme: a folder with `theme.css` (and a logo), and an entry in THEMES.
