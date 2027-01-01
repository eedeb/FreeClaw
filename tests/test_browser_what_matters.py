"""Someone driving the agent's browser from a phone has the field, the sign-in form or the
check they came for brought up close: the browser says where each is and what kind a field is
(src/browser_server.py what_matters), and never what was typed in it.

    python tests/test_browser_what_matters.py

Runs a real Chromium. Skipped when there's none to run."""
import asyncio, json, os, sys
APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP)
try:
    from playwright.async_api import async_playwright
except ImportError as e:
    print(f"skipped: {e}")
    sys.exit(0)
from src import browser_live, browser_server

results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok)))
    print(("  PASS  " if ok else "  FAIL  ") + name + (f"  [{detail}]" if detail and not ok else ""))


LOGIN = """<body style="margin:0"><nav style="height:60px"><input type=search placeholder="Search products"></nav>
<form style="position:absolute;left:440px;top:200px;width:400px;height:260px">
<label for=u>Email or phone</label><input id=u name=login style="width:300px;height:40px"><br>
<input id=p type=password placeholder="Password" style="width:300px;height:40px"><br>
<input id=c name=otpCode placeholder="6-digit code" style="width:300px;height:40px"><button>Sign in</button></form>"""


async def main():
    async with async_playwright() as p:
        try:
            b = await p.chromium.launch(args=["--no-sandbox"])
        except Exception as e:                               # noqa: BLE001
            print(f"skipped: {str(e).splitlines()[0]}")
            sys.exit(0)
        page = await b.new_page(viewport={"width": 1280, "height": 800})
        look = lambda: browser_server.what_matters(page)
        await page.set_content(LOGIN)
        m = await look()
        check("a sign-in form is found before anything is tapped", m["form"] and m["focus"] is None
              and m["form"]["x"] == 440 and m["form"]["w"] == 400 and m["check"] is None, m)
        check("with the first field to fill in", m["form"]["field"]["w"] >= 300 and m["form"]["field"]["y"] >= 200, m)
        await page.click("#u")
        m = await look()
        check("the field they're in, by kind and name", m["focus"]["kind"] == "username"
              and m["focus"]["label"] == "Email or phone" and m["focus"]["filled"] is False, m)
        await page.click("#p")
        await page.keyboard.type("hunter2")
        m = await look()
        check("a password is a password, and filled", m["focus"]["kind"] == "password" and m["focus"]["filled"] is True, m)
        check("what was typed is never in it", "hunter2" not in json.dumps(m))
        await page.click("#c")
        check("a one-time code is known", (await look())["focus"]["kind"] == "code")
        await page.click("nav input")
        check("a search box isn't a login", (await look())["focus"]["kind"] == "search")

        await page.set_content(f"""<body style="margin:0"><h1 style="height:100px;margin:0">Account</h1>
            <iframe style="margin-left:300px;border:0;width:600px;height:500px" srcdoc='{LOGIN.replace("440px", "50px")}'></iframe>""")
        await page.wait_for_timeout(300)
        m = await look()
        check("a form inside a frame, in the page's coordinates", m["form"] and m["form"]["x"] == 350
              and m["form"]["y"] == 300, m)
        await page.frames[1].click("#p")
        m = await look()
        check("and the field they're in there", m["focus"] and m["focus"]["kind"] == "password" and m["focus"]["x"] >= 350, m)

        await page.set_content("""<body style="margin:0"><form><input type=email></form>
            <div class=g-recaptcha style="position:absolute;left:100px;top:300px;width:304px;height:78px"></div>
            <iframe title="recaptcha challenge expires in two minutes" srcdoc="" style="position:absolute;left:400px;top:100px;width:400px;height:580px"></iframe>""")
        m = await look()
        check("the puzzle rather than the tick box under it", m["check"] and m["check"]["w"] >= 400, m)
        await page.set_content("""<p>Shoes</p><div class="grecaptcha-badge" style="width:256px;height:60px">
            <iframe src="about:blank#captcha" style="width:256px;height:60px"></iframe></div>
            <div class="g-recaptcha" data-size="invisible" style="width:300px;height:80px"></div>""")
        m = await look()
        check("an invisible check's badge isn't one to solve", m["check"] is None and m["form"] is None, m)
        await b.close()

    print("to the window")

    class Child:
        def notify(self, *a):
            return True
    browser_live.publish("sam", Child(), "fields", {"focus": {"kind": "password"}, "form": None, "check": None, "value": "x"})
    _seq, items = browser_live.wait("sam", 0, 1)
    check("it reaches whoever is watching, and nothing besides", items[-1] == (
        "fields", {"focus": {"kind": "password"}, "form": None, "check": None}), items)


asyncio.run(main())
failed = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
sys.exit(1 if failed else 0)
