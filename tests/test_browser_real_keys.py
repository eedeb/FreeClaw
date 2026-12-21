"""Someone controlling the agent's browser types as a keyboard would: the page
gets each key pressed and let go (Shift held for a capital), trusted, with the
gaps they left between keys, and nothing stays held once they hand back.

    python tests/test_browser_real_keys.py

Runs FreeClaw's own browser server (a real Chromium) against a local page.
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

PAGE = b"""<!doctype html><title>keys</title>
<input id=f autofocus style="width:600px">
<pre id=log></pre>
<script>
const log = [], f = document.getElementById('f');
for (const type of ['keydown', 'keyup']) f.addEventListener(type, (e) => {
  log.push({type, key: e.key, shift: e.shiftKey, trusted: e.isTrusted, at: Math.round(e.timeStamp)});
  document.getElementById('log').textContent = 'LOG' + JSON.stringify(log) + 'END';
});
f.addEventListener('input', () => { document.title = 'VALUE[' + f.value + ']'; });
</script>"""


class Site(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(PAGE)))
        self.end_headers()
        self.wfile.write(PAGE)


srv = ThreadingHTTPServer(("127.0.0.1", 0), Site)
threading.Thread(target=srv.serve_forever, daemon=True).start()
proc = subprocess.Popen([sys.executable, "-m", "src.browser_server"], cwd=APP, env=dict(os.environ),
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
n = [0]
# Read all the time, as FreeClaw does: the server's live-view messages would
# otherwise fill the pipe and hold it up.
import queue
replies = queue.Queue()


def _drain():
    for line in proc.stdout:
        try:
            m = json.loads(line)
        except ValueError:
            continue
        if "id" in m:
            replies.put(m)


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


def events():
    text = tool("read_text", {})
    if "LOG" not in text:
        return [], text
    return json.loads(text.split("LOG", 1)[1].split("END", 1)[0]), text


call("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
FAILURES = []


def check(label, ok, detail=""):
    print(f"  {'ok  ' if ok else 'FAIL'} {label}" + ("" if ok else f"  {detail}"))
    if not ok:
        FAILURES.append(label)


try:
    tool("navigate", {"url": f"http://127.0.0.1:{srv.server_address[1]}/"})
    notify("control", {"seconds": 60})
    time.sleep(0.5)
    t0 = 100000
    keys = [("keydown", "Shift", 0), ("keydown", "H", 80), ("keyup", "H", 160), ("keyup", "Shift", 200),
            ("keydown", "i", 450), ("keyup", "i", 520), ("keydown", "Shift", 700), ("keydown", "!", 760),
            ("keyup", "!", 820), ("keyup", "Shift", 860), ("keydown", "é", 1000), ("keydown", "Shift", 1100)]
    for kind, key, at in keys:                    # all at once, as one request would carry them
        notify("input", {"kind": kind, "key": key, "t": t0 + at})
    time.sleep(2.5)
    notify("control", {"seconds": 0})            # read once handed back (the agent can't look meanwhile)
    time.sleep(1.5)
    got, text = events()
    check("what was typed is what's in the field", "VALUE[Hi!é]" in text, text[:120])
    downs = [e for e in got if e["type"] == "keydown"]
    check("the page got each key pressed and let go",
          [e["key"] for e in downs] == ["Shift", "H", "i", "Shift", "!", "Shift"]
          and [e["key"] for e in got if e["type"] == "keyup"] == ["H", "Shift", "i", "!", "Shift", "Shift"], got)
    check("…as trusted events", got and all(e["trusted"] for e in got), got)
    check("a capital is Shift held with the letter", any(e["key"] == "H" and e["shift"] for e in downs), downs)
    h = next((e for e in downs if e["key"] == "H"), None)
    i = next((e for e in downs if e["key"] == "i"), None)
    gap = (i["at"] - h["at"]) if h and i else -1
    check("the gaps between keys are kept, though they arrived together", 300 <= gap <= 600, gap)
    tool("key", {"key": "a"})
    got, text = events()
    last = [e for e in got if e["type"] == "keydown"][-1:]
    check("Shift isn't left held after handing back", last and last[0]["key"] == "a" and not last[0]["shift"], last)
finally:
    proc.terminate()
print("all green" if not FAILURES else f"{len(FAILURES)} failed")
sys.exit(1 if FAILURES else 0)
