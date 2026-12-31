"""A web page the agent made, opened as a page by the person it was made for.

A link to one in the chat used to open the Files window on its source: someone
who asked for "a page I can open every morning" pressed it and got code
(2026-12-31). Publishing it (preview_site) gives a link anyone can open, which
isn't what a page of their customers' names and balances wants.

So it opens in a tab of its own, for them alone (the route asks for their
login, never a link's token), and it can't touch their account: the page runs
in a sandboxed frame with an origin of its own, where cookies, storage and the
chat's pages are out of reach. What it keeps in localStorage would be lost
there, so the tab around it keeps that for it, under the page's own name.

One file at a time goes in, so the styles, scripts and pictures it names
beside it are put into it on the way.
"""
import base64
import html
import json
import mimetypes
import posixpath
import re
import urllib.parse

EXTS = (".html", ".htm")
PAGE_MAX = 5 * 1024 * 1024
PART_MAX, PARTS_TOTAL = 3 * 1024 * 1024, 12 * 1024 * 1024
KEPT_MAX = 1024 * 1024                      # what one page may keep, in characters
SANDBOX = "allow-scripts allow-forms allow-popups allow-downloads allow-modals"

_TAG = re.compile(r"<(link|script|img)\b([^>]*)>(\s*</script\s*>)?", re.I)
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_OPENING = re.compile(r"\s*(?:<!doctype[^>]*>)?\s*(?:<!--.*?-->\s*)*(?:<html\b[^>]*>)?\s*(?:<head\b[^>]*>)?", re.I | re.S)


def is_page(name):
    return str(name or "").lower().endswith(EXTS)


def how_to_open(rel):
    """What a tool says of a page it made or tested. Said by each of them: a
    page made with one that didn't went online, customers' names and all, since
    publishing was the only way to a link it had been told of (2026-12-31)."""
    return f"The user can open it as a page, privately, with a link to its path in your reply: [its name]({rel})."


def _attr(attrs, name):
    m = re.search(rf"""(?<![\w-]){name}\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>"']+))""", attrs, re.I)
    return html.unescape(next(g for g in m.groups() if g is not None)) if m else ""


def _beside(rel, link):
    """The path of a file named in the page `rel`, or None for one that isn't
    beside it (another site, an address from the top, outside the folder)."""
    if not link or re.match(r"[a-z][a-z0-9+.-]*:|[/\\#?]", link, re.I):
        return None
    folder = posixpath.dirname(rel)
    path = posixpath.normpath(posixpath.join(folder, urllib.parse.unquote(re.split(r"[?#]", link)[0])))
    return path if path.startswith(folder + "/") else None


def with_parts(text, rel, read):
    """The page with the files it names beside it put in. `read(path)` gives
    one's bytes, or None."""
    left = [PARTS_TOTAL]

    def part(link):
        path = _beside(rel, link)
        data = read(path) if path else None
        if data is None or len(data) > min(PART_MAX, left[0]):
            return None, None
        left[0] -= len(data)
        return path, data

    def put(m):
        tag, attrs = m.group(1).lower(), m.group(2)
        if tag == "link" and "stylesheet" in _attr(attrs, "rel").lower():
            path, data = part(_attr(attrs, "href"))
            if path:
                css = data.decode("utf-8", "replace").replace("</style", "<\\/style")
                return f"<style>{css}</style>"
        elif tag == "script" and m.group(3):
            path, data = part(_attr(attrs, "src"))
            if path:
                js = re.sub(r"</(script)", r"<\\/\1", data.decode("utf-8", "replace"), flags=re.I)
                # A deferred script runs once the page is there; one written in runs where it stands.
                later = re.search(r"(?<![\w-])(?:defer|async)(?![\w-])", attrs, re.I)
                if _attr(attrs, "type").lower() == "module":
                    return f'<script type="module">{js}</script>'
                return (f"<script>addEventListener('DOMContentLoaded',()=>{{{js}\n}})</script>" if later
                        else f"<script>{js}</script>")
        elif tag == "img":
            link = _attr(attrs, "src")
            path, data = part(link)
            if path:
                kind = mimetypes.guess_type(path)[0] or "application/octet-stream"
                url = f"data:{kind};base64,{base64.b64encode(data).decode()}"
                rest = re.sub(r"""(?<![\w-])src\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>"']+)""", "", attrs, count=1, flags=re.I)
                return f'<img src="{url}"{rest}>'
        return m.group(0)
    return _TAG.sub(put, text)


# In the frame, ahead of the page's own scripts: storage that works there, with
# what the page kept before already in it.
_STORAGE = """<script>(()=>{const make=(kept,save)=>{const d=new Map(Object.entries(kept));const own={
getItem:k=>d.has(String(k))?d.get(String(k)):null,setItem:(k,v)=>{d.set(String(k),String(v));save(d)},
removeItem:k=>{d.delete(String(k));save(d)},clear:()=>{d.clear();save(d)},key:i=>[...d.keys()][i]??null};
return new Proxy(own,{get:(t,k)=>k==='length'?d.size:k in t?t[k]:d.get(k),set:(t,k,v)=>{t.setItem(k,v);return true},
has:(t,k)=>k in t||d.has(k),deleteProperty:(t,k)=>{t.removeItem(k);return true},ownKeys:()=>[...d.keys()],
getOwnPropertyDescriptor:(t,k)=>d.has(k)?{value:d.get(k),enumerable:true,configurable:true,writable:true}:undefined})};
const put=(n,s)=>Object.defineProperty(window,n,{value:s,configurable:true});
put('localStorage',make(__KEPT__,d=>parent.postMessage({pageKeeps:Object.fromEntries(d)},'*')));
put('sessionStorage',make({},()=>{}))})()</script>"""


def _js(value):
    """A value as JavaScript that can sit in a <script>: nothing in it can end
    the script, or be taken for part of the page around it."""
    return (json.dumps(value).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


def shell(name, rel, text):
    """The tab the page opens in: a frame, and what the page keeps."""
    at = _OPENING.match(text).end()
    title = _TITLE.search(text)
    title = html.unescape(re.sub(r"\s+", " ", title.group(1)).strip())[:200] if title else posixpath.basename(rel)
    before, after = _STORAGE.split("__KEPT__")
    return f"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>html,body{{margin:0;height:100%}}iframe{{border:0;display:block;width:100%;height:100%}}</style>
<iframe id="page" sandbox="{SANDBOX}" title="{html.escape(title)}"></iframe>
<script>(()=>{{
const at={_js(f"page-keeps:{name}/{rel}")}, frame=document.getElementById('page');
let kept={{}};
try {{ kept=JSON.parse(localStorage.getItem(at)||'{{}}')||{{}}; }} catch (_) {{}}
const safe=JSON.stringify(kept).replace(/</g,'\\\\u003c');
addEventListener('message',e=>{{
  if (e.source!==frame.contentWindow || !e.data || typeof e.data.pageKeeps!=='object') return;
  const text=JSON.stringify(e.data.pageKeeps);
  if (text.length<={KEPT_MAX}) try {{ localStorage.setItem(at,text); }} catch (_) {{}}
}});
frame.srcdoc={_js(text[:at])}+{_js(before)}+safe+{_js(after)}+{_js(text[at:])};
}})()</script>
"""
