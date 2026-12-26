"""Steps a scheduled job couldn't take without you. From Talon (FreeClaw's
hosted version).

A scheduled task runs with nobody to ask. Before, anything that needed approval
in one (an app action Settings → Permissions asks about, a shell command the
approval rules would ask about) was simply refused, and the job's report said
so in passing. Now each such step is kept here, per agent, and the job carries
on with everything that doesn't need it. When you next open the chat, a card
lists what's waiting; "go ahead" sends the agent that list as your message, and
it takes each step again, now with you there to answer its approval card.
Nothing held here ever runs by itself.

    Flask/static/<agent>/held_actions.json   [{id, kind, title, detail, at}]

Beside conversation.json, not in files/: the agent's file tools can't edit it.
Kept for KEEP_DAYS, at most MAX_ITEMS.
"""
import json
import os
import threading
import time
import uuid

KEEP_DAYS = 7
MAX_ITEMS = 20
MAX_DETAIL = 5000            # a whole message with who it's to (permissions' WORDS_SHOWN)
REVISE_SECONDS = 15 * 60     # a newer version of a step within this replaces it (_revises)
FILE = "held_actions.json"
_lock = threading.Lock()

# Also what a chat turn gets once the person has left it (Flask/main.py turns
# it non-interactive then), so it doesn't say "scheduled run" (2026-11-13).
HELD = ("This was NOT done yet ({what}): it needs the user's approval, and nobody is here to answer "
        "right now (a scheduled run, or they left the chat), so it has been saved for them. When they next open the chat they'll see "
        "it waiting, and if they say go ahead you'll do it then, with their approval. Carry on now "
        "with everything that doesn't depend on it, and end your report by saying exactly what is "
        "waiting for their approval. If it's something written to somebody, that means who it's to and "
        "every word of it: the words are what they're deciding on.{notify} Don't try another way to do it.")
GO_AHEAD = "Go ahead with what's waiting for my approval:"


def _path(user_dir):
    return os.path.join(user_dir, FILE)


def _load(user_dir):
    try:
        with open(_path(user_dir), encoding="utf-8") as f:
            items = json.load(f)
    except (OSError, ValueError):
        return []
    cutoff = time.time() - KEEP_DAYS * 86400
    return [i for i in items if isinstance(i, dict) and i.get("at", 0) >= cutoff][-MAX_ITEMS:]


def _save(user_dir, items):
    tmp = _path(user_dir) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items[-MAX_ITEMS:], f)
    os.replace(tmp, _path(user_dir))


def _fields(detail):
    """The lines of a step's details, one to a field: a message's further lines are
    indented (_summary), and belong to the line they follow."""
    out = []
    for line in str(detail or "").splitlines():
        if out and (not line.strip() or line.startswith("  ")):
            out[-1] += "\n" + line
        else:
            out.append(line)
    return out


def _revises(old, kind, title, detail, now):
    """Whether a step held now is a newer version of `old`: the same kind of
    step, kept within REVISE_SECONDS (the same job), whose details agree on
    every field but one. Seen 2026-11-17: a job held an email with a filler
    body, then the same email (same recipient and subject) with the real one;
    "Go ahead" would have sent both. Two different steps (another recipient,
    or another subject and text) differ in more than one field and are both
    kept."""
    if old.get("kind") != kind or old.get("title") != title:
        return False
    if now - int(old.get("at") or 0) > REVISE_SECONDS:
        return False
    a, b = _fields(old.get("detail")), _fields(detail)
    if len(a) != len(b) or len(a) < 2:
        return False
    return sum(x != y for x, y in zip(a, b)) <= 1


def add(user_dir, kind, title, detail=""):
    """Keep one held step. The same step twice (title and detail) is kept
    once, and a newer version of it (_revises) replaces the older."""
    title = " ".join(str(title or "").split())[:200]
    detail = str(detail or "").strip()[:MAX_DETAIL]
    now = int(time.time())
    with _lock:
        items = _load(user_dir)
        items = [i for i in items if not (i.get("title") == title and i.get("detail") == detail)
                 and not _revises(i, kind, title, detail, now)]
        items.append({"id": uuid.uuid4().hex[:12], "kind": kind, "title": title, "detail": detail,
                      "at": int(time.time())})
        _save(user_dir, items)


def items(user_dir):
    with _lock:
        return _load(user_dir)


def clear(user_dir):
    with _lock:
        try:
            os.remove(_path(user_dir))
        except FileNotFoundError:
            pass


def held_text(what):
    return HELD.format(what=what, notify="")


def go_ahead_message(held):
    """What "Go ahead" sends the agent: the list, readable by both of them."""
    lines = [GO_AHEAD]
    for n, item in enumerate(held, 1):
        line = f"{n}. {item.get('title')}"
        detail = (item.get("detail") or "").strip()
        if detail:
            line += f": {detail}"       # whole: these are the words they said yes to
        lines.append(line)
    return "\n".join(lines)


# ── the chat card ────────────────────────────────────────────────────────

CARD_JS = r"""<script>
(function () {
  // Steps a scheduled job saved for the person's approval (src/held_actions.py).
  let shownFor = null;
  function q() {
    const p = new URLSearchParams();
    if (typeof currentUser !== 'undefined' && currentUser) p.set('user', currentUser);
    return p.toString();
  }
  async function act(action) {
    const r = await fetch('/api/held-actions?' + q(), {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action }) });
    return r.ok ? r.json() : {};
  }
  function remove() {
    const old = document.getElementById('fb-held');
    if (old) old.remove();
  }
  async function refresh() {
    let d = {};
    try {
      const r = await fetch('/api/held-actions?' + q(), { cache: 'no-store' });
      d = r.ok ? await r.json() : {};
    } catch (e) { return; }
    const items = d.items || [];
    remove();
    if (!items.length || typeof messagesEl === 'undefined') return;
    const wrap = document.createElement('div');
    wrap.id = 'fb-held';
    wrap.className = 'tool-group approval';
    const head = document.createElement('div');
    head.className = 'approval-head';
    head.textContent = items.length === 1 ? 'waiting for your approval'
      : `${items.length} things waiting for your approval`;
    const list = document.createElement('div');
    list.className = 'tool-code';
    list.textContent = items.map((it, n) => `${n + 1}. ${it.title}${it.detail ? '\n   ' + it.detail.replace(/\n/g, '\n   ') : ''}`).join('\n');
    const note = document.createElement('div');
    note.className = 'approval-note';
    note.textContent = 'From a scheduled job, which couldn\'t ask you. Go ahead and your agent does them now, asking you about each one as usual.';
    const actions = document.createElement('div');
    actions.className = 'approval-actions';
    const go = document.createElement('button');
    go.type = 'button'; go.className = 'approval-btn'; go.textContent = 'go ahead';
    const no = document.createElement('button');
    no.type = 'button'; no.className = 'approval-btn deny'; no.textContent = 'not now';
    go.onclick = async () => {
      go.disabled = no.disabled = true;
      const r = await act('go');
      remove();
      if (r.message && typeof inputEl !== 'undefined' && typeof sendMessage === 'function') {
        inputEl.value = r.message;
        sendMessage();
      }
    };
    no.onclick = async () => { go.disabled = no.disabled = true; await act('dismiss'); remove(); };
    actions.append(go, no);
    wrap.append(head, list, actions, note);
    messagesEl.appendChild(wrap);
    messagesEl.scrollTop = messagesEl.scrollHeight;
  }
  // When the chat opens or switches agent, and when a turn ends.
  setInterval(() => {
    const who = (typeof currentUser !== 'undefined' && currentUser) || '';
    if (who !== shownFor && document.visibilityState === 'visible') { shownFor = who; refresh(); }
  }, 1500);
  setInterval(() => { if (document.visibilityState === 'visible') refresh(); }, 60000);
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') refresh(); });
  window.fbHeldRefresh = refresh;
})();
</script>"""


def install_routes(app, logged_in, current_user, user_exists, user_dir_of):
    """GET /api/held-actions (the list for the chat's agent) and POST
    {"action": "go"|"dismiss"} (go returns the message to send)."""
    from flask import jsonify, request

    def who():
        name = (request.args.get("user") or "").strip()
        if name and user_exists(name):
            return name
        return current_user()

    @app.route("/api/held-actions", methods=["GET", "POST"])
    def _api_held_actions():
        if not logged_in():
            return jsonify({"error": "Unauthorized"}), 401
        name = who()
        if not name:
            return jsonify({"items": []})
        folder = user_dir_of(name)
        held = items(folder)
        if request.method == "POST":
            action = (request.get_json(silent=True) or {}).get("action")
            if action not in ("go", "dismiss"):
                return jsonify({"error": "action is go or dismiss"}), 400
            clear(folder)
            return jsonify({"ok": True, "message": go_ahead_message(held) if action == "go" and held else ""})
        return jsonify({"items": [{k: i.get(k) for k in ("id", "kind", "title", "detail", "at")}
                                  for i in held]})
