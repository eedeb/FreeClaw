"""A stale bot check that only shows in a page's own requests: the page loads,
but the site's protection refuses its scripts ("cf-mitigated: challenge", what
Cloudflare sends a browser whose clearance was earned on another address), so
nothing on it works. The browser clears that site's check cookies and reopens
the page by itself, as it does for a block page, and says so. A page whose
scripts load is left alone.

    python tests/test_browser_stale_check.py

Runs FreeClaw's own browser server (a real Chromium) against a local site.
Skipped when there's no Chromium to run."""
import json, os, subprocess, sys, threading, time, urllib.parse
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


class Site(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path)
        stale = "cf_clearance=old" in (self.headers.get("Cookie") or "")
        if u.path == "/app.js":
            if stale:
                body, status, extra = b"<html>Just a moment...</html>", 403, {"cf-mitigated": "challenge"}
                ctype = "text/html"
            else:
                body, status, extra, ctype = b"document.title='READY'", 200, {}, "application/javascript"
        elif u.path == "/stale":
            # Hands the browser a clearance cookie the site no longer honours.
            body, status, ctype = b"<title>set</title>set", 200, "text/html"
            extra = {"Set-Cookie": "cf_clearance=old; Path=/; Max-Age=3600"}
        else:
            body = b"<!doctype html><title>LOADING</title><h1>Shop</h1><button>Login</button><script src=/app.js></script>"
            status, extra, ctype = 200, {}, "text/html"
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        for k, v in extra.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


srv = ThreadingHTTPServer(("127.0.0.1", 0), Site)
threading.Thread(target=srv.serve_forever, daemon=True).start()
B = f"http://localhost:{srv.server_address[1]}"
proc = subprocess.Popen([sys.executable, "-m", "src.browser_server"], cwd=APP, env=dict(os.environ),
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
n = [0]


def call(method, params=None, notify=False):
    msg = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if not notify:
        n[0] += 1
        msg["id"] = n[0]
    proc.stdin.write((json.dumps(msg) + "\n").encode())
    proc.stdin.flush()
    if notify:
        return None
    while True:
        m = json.loads(proc.stdout.readline())
        if m.get("id") == n[0]:
            return m


def tool(name, args):
    r = call("tools/call", {"name": name, "arguments": args})
    return " ".join(c.get("text", "") for c in r.get("result", {}).get("content", []) if c.get("type") == "text")


call("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
call("notifications/initialized", notify=True)
FAILURES = []


def check(label, ok):
    print(f"  {'ok  ' if ok else 'FAIL'} {label}")
    if not ok:
        FAILURES.append(label)


try:
    text = tool("navigate", {"url": B + "/"})
    check("a page whose scripts load is left alone", "bot protection" not in text and text.startswith("READY"))
    tool("navigate", {"url": B + "/stale"})
    text = tool("navigate", {"url": B + "/"})
    check("its scripts refused: the stale check is cleared and the page reopened",
          "stale check was cleared" in text)
    check("and the page now works", "READY |" in text)
    again = tool("navigate", {"url": B + "/"})
    check("and stays working", again.startswith("READY") and "bot protection" not in again)
finally:
    proc.terminate()
print("all green" if not FAILURES else f"{len(FAILURES)} failed")
sys.exit(1 if FAILURES else 0)
