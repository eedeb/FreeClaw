"""Someone driving the agent's browser who can't get past a site's human check is
offered to clear it: the browser says so once the check has been in the way a
while, says when it's gone, and stays quiet for a box on a sign-in form.

    python tests/test_browser_stuck_check.py

Runs FreeClaw's own browser server (a real Chromium) against local pages.
Skipped when there's no Chromium to run."""
import json, os, subprocess, sys, threading, time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
try:
    from playwright.sync_api import sync_playwright
    with sync_playwright() as _p:
        if not os.path.exists(_p.chromium.executable_path):
            raise RuntimeError("no Chromium")
except Exception as e:                                       # noqa: BLE001
    print(f"skipped: {e}")
    sys.exit(0)

CHECK = b"""<!doctype html><title>Robot or human?</title><h1>Robot or human?</h1>
<div id=px-captcha style="width:300px;height:60px;background:#ddd">Press &amp; hold</div>"""
PAGES = {
    "/shop": None,                # the check while the bot cookie is there, the shop without it
    "/words": b"<!doctype html><title>Just a moment...</title><p>Verify you are human to continue.</p>",
    "/login": b"""<!doctype html><title>Sign in</title><form><input name=user><input type=password>
        <div class=g-recaptcha style="width:300px;height:74px;background:#eee">I'm not a robot</div></form>""",
    "/article": b"<!doctype html><title>What is a captcha?</title><p>" + b"Sites ask whether you are a robot. " * 90,
    "/badge": b"""<!doctype html><title>Shop</title><p>Shoes, hats and coats.</p>
        <div id=px-captcha style="display:none">Press and hold</div>""",
}
os.environ["FC_STUCK_CHECK_SECONDS"] = "4"


class Site(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        path, jar = self.path.split("?")[0], self.headers.get("Cookie") or ""
        page = PAGES.get(path) or b"<!doctype html><title>404</title>"
        if path == "/shop":
            page = CHECK if "_px3=" in jar or "session=" not in jar else b"<title>Shop</title><p>Welcome back, Sam"
        self.send_response(200)
        if path == "/shop" and "session=" not in jar:         # first visit: signed in, and a bad check
            self.send_header("Set-Cookie", "session=sam; Path=/")
            self.send_header("Set-Cookie", "_px3=bad; Path=/")
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(page)))
        self.end_headers()
        self.wfile.write(page)


srv = ThreadingHTTPServer(("127.0.0.1", 0), Site)
threading.Thread(target=srv.serve_forever, daemon=True).start()
proc = subprocess.Popen([sys.executable, "-m", "src.browser_server"], cwd=APP, env=dict(os.environ),
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
n = [0]
# Read all the time, as FreeClaw does: the server's live-view messages would
# otherwise fill the pipe and hold it up.
import queue
replies = queue.Queue()
said = []                         # (when, the site a check is keeping them out of, or "")


def _drain():
    for line in proc.stdout:
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if "id" in m:
            replies.put(m)
        elif str(m.get("method", "")).endswith("/control") and "stuck" in (m.get("params") or {}):
            said.append((time.monotonic(), m["params"]["stuck"]))


threading.Thread(target=_drain, daemon=True).start()


def send(msg):
    proc.stdin.write((json.dumps(msg) + "\n").encode())
    proc.stdin.flush()


def call(method, params=None):
    n[0] += 1
    send({"jsonrpc": "2.0", "id": n[0], "method": method, "params": params or {}})
    while True:
        m = replies.get(timeout=120)
        if m.get("id") == n[0]:
            return m


def notify(what, params):
    send({"jsonrpc": "2.0", "method": "notifications/freeclaw/" + what, "params": params})


def tool(name, args):
    r = call("tools/call", {"name": name, "arguments": args})
    return " ".join(c.get("text", "") for c in r.get("result", {}).get("content", []) if c.get("type") == "text")


def wait_for(cond, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.1)
    return False


def drive(path):
    """The person has control and goes to `path`. When they did."""
    said.clear()
    notify("control", {"seconds": 60})
    notify("input", {"kind": "nav", "url": BASE + path})
    time.sleep(1.5)
    return time.monotonic()


BASE = f"http://localhost:{srv.server_address[1]}"
call("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
FAILURES = []


def check(label, ok, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'} {label}" + ("" if ok else f"  {detail}"))
    if not ok:
        FAILURES.append(label)


try:
    tool("navigate", {"url": BASE + "/badge"})
    began = drive("/shop")
    check("a check in the way is told", wait_for(lambda: said, 12), said)
    check("...with the site, and only after a while", said and said[0][1] == "localhost"
          and said[0][0] - began > 2, said)
    notify("input", {"kind": "clear_checks"})
    check("cleared from there, it's told it's gone", wait_for(lambda: said[-1][1] == "", 20), said)
    notify("control", {"seconds": 0})
    time.sleep(1.5)
    text = tool("read_text", {})
    check("...and the site lets them in, still signed in", "Welcome back, Sam" in text, text[:120])

    drive("/words")
    check("a page that is only a check counts too", wait_for(lambda: said and said[-1][1], 12), said)
    drive("/badge")
    check("leaving the site's check behind takes it back", wait_for(lambda: said and said[-1][1] == "", 16), said)
    for path, what in (("/login", "a box on a sign-in form"), ("/article", "an article about checks")):
        drive(path)
        time.sleep(8)
        check(f"quiet for {what}", not any(site for _, site in said), said)
    drive("/words")
    notify("input", {"kind": "down", "x": 200, "y": 100, "button": "left"})
    time.sleep(8)
    check("the page is left alone while a button is held", not said, said)
    notify("input", {"kind": "up", "x": 200, "y": 100, "button": "left"})
    check("...and looked at again after", wait_for(lambda: said, 12), said)
finally:
    proc.terminate()
print("all green" if not FAILURES else f"{len(FAILURES)} failed")
sys.exit(1 if FAILURES else 0)
