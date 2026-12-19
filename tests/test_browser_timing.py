"""The browser's waits: after a click, a key, a scroll or a fast_step, the
reply shows the page as the action left it — a navigation a script starts a
moment later, a page that is slow to answer, content fetched in place — and
not the page being left. Runs FreeClaw's own browser server (a real Chromium)
against local pages built to be late.

    python tests/test_browser_timing.py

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
BTN = '<button id=b style="position:absolute;left:100px;top:20px;width:1080px;height:160px;font-size:40px">Go</button>'
def page(title, body, script=""):
    return f"<!doctype html><title>{title}</title><body style='margin:0'>{body}<script>{script}</script></body>".encode()
PAGES = {
 "/b": lambda q: page("B", "<h1>Page B</h1>"),
 "/delaynav": lambda q: page("A", BTN, f"b.onclick=()=>setTimeout(()=>location='/b',{q.get('d','100')})"),
 "/slowlink": lambda q: page("A", '<a id=b href="/b?sleep=1.5" style="position:absolute;left:100px;top:20px;width:1080px;height:160px;display:block;font-size:40px">Go</a>'),
 "/fetch": lambda q: page("A", BTN + "<div id=out style='margin-top:220px'></div>", f"b.onclick=()=>setTimeout(()=>fetch('/data?sleep={q.get('s','0.8')}').then(r=>r.text()).then(t=>{{out.textContent=t;document.title='LOADED'}}),{q.get('d','0')})"),
 "/form": lambda q: page("A", '<form action="/b"><input id=i name=q autofocus style="position:absolute;left:100px;top:20px;width:1080px;height:160px;font-size:40px"></form>', "i.focus()"),
 "/lazy": lambda q: page("A", "<div style='height:3000px'>top</div><div id=more></div>", "let done=0;addEventListener('scroll',()=>{if(done)return;done=1;setTimeout(()=>fetch('/data?sleep=0.5').then(r=>r.text()).then(t=>{more.textContent=t;document.title='MORE'}),50)})"),
 "/menu": lambda q: page("A", BTN + "<ul id=m hidden style='margin-top:220px'><li>One<li>Two</ul>", "b.onclick=()=>{m.hidden=false;document.title='MENU'}"),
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
def title_of(text):
    for line in text.splitlines():
        if " | http" in line: return line.split(" | ")[0].strip()
    try: return json.loads(text).get("title")
    except Exception: return text[:60]
tool("navigate", {"url": B + "/b"})
CASES = [
 ("click, JS navigates after 100ms", "/delaynav?d=100", "click", {"x": 512, "y": 80}, "B"),
 ("click, JS navigates after 200ms", "/delaynav?d=200", "click", {"x": 512, "y": 80}, "B"),
 ("click a link to a 1.5s page", "/slowlink", "click", {"x": 512, "y": 80}, "B"),
 ("click, content fetched 0.8s", "/fetch", "click", {"x": 512, "y": 80}, "LOADED"),
 ("click, fetch starts after 150ms", "/fetch?d=150&s=0.5", "click", {"x": 512, "y": 80}, "LOADED"),
 ("type + Enter submits", "/form", "type", {"text": "abc", "enter": True}, "B"),
 ("scroll loads more", "/lazy", "scroll", {"direction": "down"}, "MORE"),
 ("click opens a menu", "/menu", "click", {"x": 512, "y": 80}, "MENU"),
 ("fast: link to a 1.5s page", "/slowlink", "fast_step", {"action": "click", "x": 640, "y": 100, "link": True}, "B"),
 ("fast: button fetches 0.8s", "/fetch", "fast_step", {"action": "click", "x": 640, "y": 100}, "LOADED"),
 ("fast: fetch starts after 150ms", "/fetch?d=150&s=0.5", "fast_step", {"action": "click", "x": 640, "y": 100}, "LOADED"),
 ("fast: type + Enter submits", "/form", "fast_step", {"action": "type", "x": 640, "y": 100, "text": "abc", "enter": True}, "B"),
 ("fast: button opens a menu", "/menu", "fast_step", {"action": "click", "x": 640, "y": 100}, "MENU"),
]
ok = 0
for label, path, name, args, want in CASES:
    tool("navigate", {"url": B + path})
    text, dt = tool(name, args)
    got = title_of(text); good = got == want; ok += good
    print(f"  {'ok  ' if good else 'FAIL'} {dt:5.2f}s  {label}  (title {got!r}, want {want!r})", flush=True)
proc.terminate()
print("all green" if ok == len(CASES) else f"{len(CASES) - ok} failed")
sys.exit(0 if ok == len(CASES) else 1)
