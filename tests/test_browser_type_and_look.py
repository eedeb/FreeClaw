"""Typing at a spot replaces what a one-line field holds, and a look asked for
again waits for a page that is still changing. Runs FreeClaw's own browser
server (a real Chromium) against local pages.

    python tests/test_browser_type_and_look.py

Skipped when there's no Chromium to run."""
import json, os, subprocess, sys, threading, time, urllib.parse
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TAG = ""
try:
    from playwright.sync_api import sync_playwright
    with sync_playwright() as _p:
        if not os.path.exists(_p.chromium.executable_path):
            raise RuntimeError("no Chromium")
except Exception as e:                                       # noqa: BLE001
    print(f"skipped: {e}")
    sys.exit(0)
S = "style='position:absolute;left:100px;top:20px;width:1080px;height:160px;font-size:40px'"
SHOW = "setInterval(()=>{const e=%s;document.title='V['+e.value+']'},30)"
def page(title, body, script=""):
    return f"<!doctype html><title>{title}</title><body style='margin:0'>{body}<script>{script}</script></body>".encode()
FIELD = f"<input id=i value='{{v}}' {S} {{more}}>"
PAGES = {
 "/line": lambda q: page("A", FIELD.format(v=q.get("v", ""), more=q.get("more", "")), SHOW % "i"),
 "/area": lambda q: page("A", f"<textarea id=i {S}>one two</textarea>", SHOW % "i"),
 "/shadow": lambda q: page("A", "<div id=h></div>", "h.attachShadow({mode:'open'}).innerHTML=`" + FIELD.format(v="old words", more="") + "`;" + SHOW % "h.shadowRoot.getElementById('i')"),
 "/inner": lambda q: page("I", FIELD.format(v="old words", more=""), "setInterval(()=>{parent.document.title='V['+i.value+']'},30)"),
 "/frame": lambda q: page("A", "<iframe src=/inner style='border:0;width:1280px;height:300px'></iframe>"),
 "/still": lambda q: page("Still", "<button>Go</button><p>nothing moves</p>"),
 "/later": lambda q: page("Later", "<button>Go</button><p id=p>counting</p>", f"setTimeout(()=>p.textContent='round 2',{q['ms']})"),
}
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        u = urllib.parse.urlsplit(self.path); q = dict(urllib.parse.parse_qsl(u.query))
        if "sleep" in q: time.sleep(float(q["sleep"]))
        body = b"data arrived" if u.path == "/data" else PAGES.get(u.path, lambda q: page("404", ""))(q)
        self.send_response(200); self.send_header("Content-Type", "text/html" if u.path != "/data" else "text/plain")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
srv = ThreadingHTTPServer(("127.0.0.1", 0), H); PORT = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
B = f"http://127.0.0.1:{PORT}"
env = dict(os.environ)
proc = subprocess.Popen([sys.executable, "-m", "src.browser_server"], cwd=APP, env=env,
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
n = [0]
def call(method, params=None, notify=False):
    msg = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if not notify: n[0] += 1; msg["id"] = n[0]
    proc.stdin.write((json.dumps(msg) + "\n").encode()); proc.stdin.flush()
    if notify: return None
    while True:
        m = json.loads(proc.stdout.readline())
        if m.get("id") == n[0]: return m
call("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
call("notifications/initialized", notify=True)
def tool(name, args):
    t = time.monotonic(); r = call("tools/call", {"name": name, "arguments": args}); dt = time.monotonic() - t
    text = " ".join(c.get("text", "") for c in r.get("result", {}).get("content", []) if c.get("type") == "text")
    return text, dt
def value(text):
    return text[text.index("V[") + 2:text.index("] |")] if "V[" in text else text[:80]
fails = 0
def check(name, got, ok):
    global fails
    fails += not ok
    print(("ok  " if ok else "FAIL"), name, "" if ok else repr(got)[:200])
AT = {"x": 512, "y": 80}
def typed(path, **args):
    tool("navigate", {"url": B + path}); tool("type", args); return value(tool("screenshot", {})[0])
try:
    for name, path, args, want in [
        ("a filled line is replaced", "/line?v=Wallace+and+Gromit", {"text": "Moomin", **AT}, "Moomin"),
        ("an empty line is filled", "/line", {"text": "Moomin", **AT}, "Moomin"),
        ("a search box too", "/line?v=old&more=type%3Dsearch", {"text": "new", **AT}, "new"),
        ("a number too", "/line?v=12&more=type%3Dnumber", {"text": "7", **AT}, "7"),
        ("inside a shadow root", "/shadow", {"text": "new", **AT}, "new"),
        ("inside a frame", "/frame", {"text": "new", **AT}, "new"),
        ("a read-only line is left alone", "/line?v=old&more=readonly", {"text": "new", **AT}, "old"),
        ("only Enter keeps the words", "/line?v=old", {"text": "", "enter": True, **AT}, "old"),
    ]:
        got = typed(path, **args); check(name, got, got == want)
    got = typed("/area", text="X", **AT); check("a textarea keeps its text", got, sorted(got) == sorted("one twoX"))
    tool("navigate", {"url": B + "/line?v=old"}); tool("click", AT); tool("key", {"key": "End"}); tool("type", {"text": "er"})
    got = value(tool("screenshot", {})[0]); check("without x,y it types where the caret is", got, got == "older")

    tool("navigate", {"url": B + "/later?ms=2500"})
    first, _ = tool("read_text", {}); second, took = tool("read_text", {})
    check("asked again, it waits for the change", (first, second, took), "counting" in first and "round 2" in second and took < 3.5)
    tool("navigate", {"url": B + "/still"})
    _, t1 = tool("read_text", {}); again, t2 = tool("read_text", {})
    check("nothing changes: the same answer, after a bounded wait", (t1, t2, again), t1 < 1.5 and 2.5 < t2 < 4.5 and "nothing moves" in again)
    _, t3 = tool("find", {"text": "nothing"}); check("a different look doesn't wait", t3, t3 < 1.5)
    tool("click", AT); _, t4 = tool("find", {"text": "nothing"}); check("nor one after an action", t4, t4 < 1.5)
finally:
    proc.stdin.close(); proc.terminate(); proc.wait(10); srv.shutdown()
print("all ok" if not fails else f"{fails} failed")
sys.exit(bool(fails))
