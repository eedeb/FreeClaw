"""The words in view come with each screenshot (src/browser_server.py _WORDS_JS).
Runs FreeClaw's own browser server (a real Chromium) against local pages.

    python tests/test_browser_words.py

Skipped when there's no Chromium to run."""
import asyncio
import os
import sys

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)
try:
    from playwright.async_api import async_playwright
    from src.browser_server import _WORDS_JS
except Exception as e:                                       # noqa: BLE001
    print(f"skipped: {e}")
    sys.exit(0)

ROWS = "".join(f"<tr><td>Dec {n}</td><td><a href=#>A-{n}</a></td><td>{'Not delivered' if n == 7 else 'Delivered'}</td></tr>"
               for n in range(1, 61))
PAGES = {
    "table": (f"<h1>Orders</h1><table>{ROWS}</table>",
              ["Orders", "Dec 7 | A-7 | Not delivered"], ["A-60"]),
    "sentence": ("<p>Read <a href=#>the rules</a> before <b>Friday</b>.</p>",
                 ["Read the rules before Friday"], [" | "]),
    "hidden": ("<p>seen</p><p style='display:none'>gone</p><p style='visibility:hidden'>unseen</p>"
               "<p style='opacity:0'>clear</p><script>var secret=1</script><input type=password value=hunter2>",
               ["seen"], ["gone", "unseen", "clear", "secret", "hunter2"]),
    "cards": ("<div style='display:flex;gap:40px'><div><div>Lamp</div><div>$9</div></div>"
              "<div><div>Mat</div><div>$12</div></div></div>", ["Lamp | Mat", "$9 | $12"], []),
    "empty": ("", [], ["|"]),
}


async def main():
    bad = 0
    async with async_playwright() as p:
        if not os.path.exists(p.chromium.executable_path):
            print("skipped: no Chromium")
            return 0
        browser = await p.chromium.launch(args=["--no-sandbox"])
        page = await browser.new_page(viewport={"width": 1280, "height": 720})
        for name, (body, there, absent) in PAGES.items():
            await page.set_content(f"<!doctype html><body>{body}</body>")
            words = await page.evaluate(_WORDS_JS, 2500)
            wrong = [w for w in there if w not in words] + [f"not {w}" for w in absent if w in words]
            print("FAIL" if wrong else "ok", name, wrong or "")
            bad += bool(wrong)
        await browser.close()
    return bad


if __name__ == "__main__":
    sys.exit(1 if asyncio.run(main()) else 0)
