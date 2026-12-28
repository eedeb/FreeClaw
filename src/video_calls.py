"""Video calls with your agent: the eagle full screen, talking in an OpenAI voice.

From Talon (FreeClaw's hosted version), where it has been the website's /call
since 2026-12-03. /call is a FaceTime-style screen: the eagle, live in 3D, fills
it and acts out the call (listening, thinking, each tool it runs, talking with
its beak moving to its voice). Your browser turns what you say into text (the
Web Speech API: Chrome, Edge, Safari); each sentence of the reply is read aloud
by OpenAI's text-to-speech on your OpenAI provider's key (FC_VOICE_MODEL,
gpt-4o-mini-tts, about 1.5 cents a minute of speech), streamed as it's made.
Talk over it to cut in; what you say mid-turn steers it (/api/steer). With no
OpenAI provider, the call uses the browser's own voice.

    GET  /call               the call page (a button in the chat's header opens it)
    GET  /call/talon.js      the eagle (eagle/talon-embed.js)
    GET  /api/voice          voices, the one picked, camera on or off, whether a call's
                             been set up, roughly what the voice costs a minute
    POST /api/voice          {voice?, camera?, set_up?}: save them (per agent)
    POST /api/voice/speak    {text, voice?}: audio/pcm, 24 kHz mono s16le, streamed

The first call asks for the voice and the camera; after that a call starts
straight away with what was picked, changed in Settings → Video calls. A
message said on a call starts with 📞, so the agent and the history can tell it
was spoken. On a call the agent can look through your camera (take_picture,
src/call_camera.py). FC_VOICE=off switches the AI voice off.
"""
import json
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EAGLE_JS = os.path.join(ROOT, "eagle", "talon-embed.js")
STATE_FILE = ".voice.json"
OPENAI_SPEECH = "https://api.openai.com/v1/audio/speech"
_lock = threading.RLock()

# The two voices offered: OpenAI's own best-quality picks, one male, one female.
VOICE_NOTES = {
    "cedar": "Male · deep and natural",
    "marin": "Female · warm and natural",
}


def enabled():
    return os.environ.get("FC_VOICE", "on").strip().lower() not in ("off", "0", "false", "no")


def model():
    return os.environ.get("FC_VOICE_MODEL", "").strip() or "gpt-4o-mini-tts"


def default_voice():
    v = os.environ.get("FC_VOICE_DEFAULT", "").strip().lower()
    return v if v in VOICE_NOTES else "cedar"


MAX_CHARS = 1500
PER_MINUTE = "1.5¢"          # gpt-4o-mini-tts: $0.015 a minute of speech (OpenAI's price)


def _path(user):
    import src.users as users
    return os.path.join(users.user_dir(user), STATE_FILE)


def load(user):
    try:
        with open(_path(user), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save(user, data):
    path = _path(user)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with _lock:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)


def openai_key():
    try:
        import src.agent as agent
        import src.image_gen as image_gen
        return image_gen.openai_key(agent.read_providers())
    except Exception:                                    # noqa: BLE001
        return None


def _eagle_stamp():
    try:
        return int(os.path.getmtime(EAGLE_JS))
    except OSError:
        return 0


def _html(text):
    import html
    return html.escape(str(text or ""), quote=True)


def install(app, logged_in, current_user, key_of=None, opener=None):
    """The routes. `key_of()` gives the OpenAI key (default: the OpenAI
    provider's), `opener` urlopen (tests)."""
    from flask import Response, jsonify, redirect, request, stream_with_context, url_for
    key_of = key_of or openai_key
    opener = opener or urllib.request.urlopen

    def who():
        return current_user() if logged_in() else None

    def picked(name):
        voice = str(load(name).get("voice") or "")
        return voice if voice in VOICE_NOTES else default_voice()

    @app.route("/call", methods=["GET"])
    def video_call_page():
        if not logged_in():
            return redirect(url_for("login"))
        agent = current_user() or "your agent"
        page = (PAGE.replace("{{AGENT}}", _html(agent))
                .replace("{{USER}}", _html(current_user() or ""))
                .replace("{{USER_Q}}", _html(urllib.parse.quote(current_user() or "", safe="")))
                .replace('src="call/talon.js"', f'src="call/talon.js?v={_eagle_stamp()}"'))
        return Response(page, mimetype="text/html", headers={"Cache-Control": "no-store"})

    @app.route("/call/talon.js", methods=["GET"])
    def video_call_eagle():
        try:
            with open(EAGLE_JS, "rb") as f:
                body = f.read()
        except OSError:
            return Response("", status=404)
        return Response(body, mimetype="application/javascript", headers={"Cache-Control": "private, max-age=3600"})

    @app.route("/api/voice", methods=["GET"])
    def voice_state():
        name = who()
        if not name:
            return jsonify({"error": "Unauthorized"}), 401
        data = load(name)
        return jsonify({
            "call_ok": True, "call_why": None,
            "enabled": enabled() and bool(key_of()),
            "voice": picked(name), "camera": bool(data.get("camera")), "set_up": bool(data.get("set_up")),
            "voices": [{"id": v, "name": v.capitalize(), "note": n, "recommended": False}
                       for v, n in VOICE_NOTES.items()],
            "credits_per_minute": PER_MINUTE, "credits_left": None, "model": model(),
            "preview": f"Hi, I'm {name}. This is how I'll sound when we talk.", "lines": {},
        })

    @app.route("/api/voice", methods=["POST"])
    def voice_pick():
        name = who()
        if not name:
            return jsonify({"error": "Unauthorized"}), 401
        body = request.get_json(silent=True) or {}
        with _lock:
            data = load(name)
            if "voice" in body:
                voice = str(body.get("voice") or "").lower()
                if voice not in VOICE_NOTES:
                    return jsonify({"error": "Unknown voice."}), 400
                data["voice"] = voice
            if "camera" in body:
                data["camera"] = bool(body.get("camera"))
            if body.get("set_up"):
                data["set_up"] = True
            save(name, data)
        return jsonify({"voice": picked(name), "camera": bool(data.get("camera")), "set_up": bool(data.get("set_up"))})

    @app.route("/api/voice/speak", methods=["POST"])
    def voice_speak():
        name = who()
        if not name:
            return jsonify({"error": "Unauthorized"}), 401
        if not enabled():
            return jsonify({"error": "The AI voice is switched off here."}), 403
        key = key_of()
        if not key:
            return jsonify({"error": "The AI voice needs an OpenAI provider (Settings → Providers)."}), 403
        body = request.get_json(silent=True) or {}
        text = " ".join(str(body.get("text") or "").split())[:MAX_CHARS]
        if not text:
            return jsonify({"error": "Nothing to say."}), 400
        voice = str(body.get("voice") or "").lower()
        voice = voice if voice in VOICE_NOTES else picked(name)
        req = urllib.request.Request(OPENAI_SPEECH, method="POST", data=json.dumps({
            "model": model(), "voice": voice, "input": text, "response_format": "pcm",
            "instructions": "Speak naturally and warmly, like a helpful friend on a call."}).encode(),
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        try:
            upstream = opener(req, timeout=40)
        except urllib.error.HTTPError as e:
            try:
                message = ((json.loads(e.read() or b"{}").get("error")) or {}).get("message")
            except (ValueError, AttributeError):
                message = None
            status = e.code if e.code in (400, 401, 403, 429) else 502
            return jsonify({"error": message or "The voice couldn't be made.",
                            "out_of_credits": e.code == 429}), status
        except OSError as e:
            return jsonify({"error": f"OpenAI couldn't be reached ({type(e).__name__})."}), 502

        def relay():
            try:
                while True:
                    chunk = upstream.read(4800)
                    if not chunk:
                        return
                    yield chunk
            finally:
                upstream.close()

        return Response(stream_with_context(relay()), mimetype="audio/pcm",
                        headers={"X-Audio-Rate": "24000", "X-Audio-Format": "s16le",
                                 "Cache-Control": "no-store", "X-Accel-Buffering": "no"})


# The chat header's call button.
CALL_BUTTON = (
    '<style>#video-call-btn{display:inline-flex;align-items:center;justify-content:center;'
    'width:26px;height:26px;border-radius:999px;flex-shrink:0;text-decoration:none;'
    'color:var(--accent-text);background:var(--accent-soft);transition:filter .15s}'
    '#video-call-btn:hover{filter:brightness(1.25)}'
    '#video-call-btn svg{width:15px;height:15px;display:block}</style>'
    '<a href="call" id="video-call-btn" title="Video call your agent" aria-label="Video call">'
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
    'stroke-linejoin="round"><rect x="3" y="6" width="13" height="12" rx="2.5"/><path d="M16 10l5-3v10l-5-3z"/>'
    '</svg></a>')


PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#05070d">
<title>Call · {{AGENT}}</title>
<link rel="icon" href="https://freeclaw.eedeb.dev/eagle.png"/>
<link rel="apple-touch-icon" href="https://freeclaw.eedeb.dev/eagle.png"/>
<style>
  :root { --glass: rgba(255,255,255,.08); --line: rgba(255,255,255,.14); --text: #f4f6fb;
          --muted: rgba(244,246,251,.62); --accent: #f5b83d; --red: #ff3b30; --green: #30d158; }
  * { box-sizing: border-box; }
  html, body { margin: 0; height: 100%; background: #05070d; color: var(--text); overflow: hidden;
               font: 15px/1.4 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
               -webkit-font-smoothing: antialiased; }
  #scene { position: fixed; inset: 0; z-index: 0; overflow: hidden;
           background: radial-gradient(120% 80% at 50% 38%, #1b2540 0%, #0b1020 45%, #05070d 100%); }
  #scene::before { content: ""; position: absolute; inset: -20%;
           background: radial-gradient(40% 30% at 30% 30%, rgba(245,184,61,.10), transparent 70%),
                       radial-gradient(35% 30% at 72% 62%, rgba(80,140,255,.12), transparent 70%);
           animation: drift 18s ease-in-out infinite alternate; }
  #scene::after { content: ""; position: absolute; inset: 0;
           background-image: linear-gradient(rgba(255,255,255,.035) 1px, transparent 1px),
                             linear-gradient(90deg, rgba(255,255,255,.035) 1px, transparent 1px);
           background-size: 46px 46px; mask-image: radial-gradient(70% 60% at 50% 60%, #000, transparent);
           -webkit-mask-image: radial-gradient(70% 60% at 50% 60%, #000, transparent); }
  @keyframes drift { to { transform: translate(4%, -3%) scale(1.08); } }
  body.speaking #scene { --glow: 1; }
  #glow { position: fixed; left: 50%; top: 52%; width: 70vmin; height: 70vmin; z-index: 0;
          transform: translate(-50%, -50%) scale(calc(.85 + var(--level, 0) * .35)); border-radius: 50%;
          background: radial-gradient(closest-side, rgba(245,184,61,.22), transparent);
          opacity: calc(.25 + var(--level, 0)); transition: opacity .12s, transform .12s; pointer-events: none; }
  /* the eagle's canvas (talon.js makes it, fixed, z 1): a slow handheld drift */
  canvas { animation: handheld 9s ease-in-out infinite alternate; }
  @keyframes handheld { 0% { transform: translate(0,0) rotate(0); } 50% { transform: translate(-.4%, .3%) rotate(-.15deg); }
                        100% { transform: translate(.3%, -.2%) rotate(.12deg); } }
  .ui { position: fixed; z-index: 5; }
  .glass { background: var(--glass); border: 1px solid var(--line); backdrop-filter: blur(22px) saturate(1.4);
           -webkit-backdrop-filter: blur(22px) saturate(1.4); }
  #top { top: max(14px, env(safe-area-inset-top)); left: 16px; right: 16px; display: flex; align-items: center;
         gap: 12px; pointer-events: none; }
  #who { display: flex; flex-direction: column; gap: 2px; padding: 10px 16px; border-radius: 18px; pointer-events: auto; }
  #who b { font-size: 17px; font-weight: 650; letter-spacing: .2px; }
  #who span { font: 12px ui-monospace, SFMono-Regular, Menlo, monospace; color: var(--muted); }
  #status { display: inline-flex; align-items: center; gap: 8px; padding: 8px 14px; border-radius: 999px;
            font-size: 13px; color: var(--text); }
  #status i { width: 8px; height: 8px; border-radius: 50%; background: var(--green); box-shadow: 0 0 10px var(--green); }
  body.thinking #status i { background: var(--accent); box-shadow: 0 0 10px var(--accent); animation: pulse 1s infinite; }
  body.speaking #status i { background: #7fb2ff; box-shadow: 0 0 10px #7fb2ff; }
  @keyframes pulse { 50% { opacity: .35; } }
  #self { top: max(14px, env(safe-area-inset-top)); right: 16px; width: 116px; height: 156px; border-radius: 18px;
          overflow: hidden; box-shadow: 0 10px 40px rgba(0,0,0,.5); display: none; }
  #self video { width: 100%; height: 100%; object-fit: cover; transform: scaleX(-1); }
  #self small { position: absolute; left: 0; right: 0; bottom: 6px; text-align: center; font-size: 10px; color: var(--muted); }
  #self.back video { transform: none; }
  #self::after { content: ""; position: absolute; inset: 0; background: #fff; opacity: 0; pointer-events: none; }
  #self.snap::after { animation: snap .45s ease-out; }
  @keyframes snap { 0% { opacity: .95; } 100% { opacity: 0; } }
  #flip { position: absolute; top: 6px; right: 6px; width: 28px; height: 28px; border-radius: 50%; border: 0; cursor: pointer;
          background: rgba(0,0,0,.45); color: #fff; display: grid; place-items: center; }
  #flip svg { width: 16px; height: 16px; }
  body.cam #self { display: block; }
  body.cam #top { right: 146px; }
  #doing { left: 50%; bottom: calc(190px + env(safe-area-inset-bottom)); transform: translateX(-50%); padding: 8px 16px;
           border-radius: 999px; font-size: 13px; white-space: nowrap; opacity: 0; transition: opacity .25s, transform .25s; }
  #doing.on { opacity: 1; transform: translateX(-50%) translateY(-4px); }
  #caption { left: 50%; bottom: calc(112px + env(safe-area-inset-bottom)); transform: translateX(-50%);
             width: min(760px, calc(100% - 32px)); text-align: center; font-size: 19px; line-height: 1.35;
             text-shadow: 0 2px 14px rgba(0,0,0,.7); min-height: 52px; }
  #caption .you { color: var(--muted); font-style: italic; }
  #dock { left: 50%; bottom: calc(22px + env(safe-area-inset-bottom)); transform: translateX(-50%); display: flex;
          gap: 18px; padding: 12px 18px; border-radius: 30px; }
  .btn { width: 58px; height: 58px; border-radius: 50%; border: 0; display: grid; place-items: center; cursor: pointer;
         background: rgba(255,255,255,.14); color: #fff; transition: transform .15s, background .2s; }
  .btn:hover { transform: scale(1.06); } .btn:active { transform: scale(.96); }
  .btn.on { background: #fff; color: #05070d; }
  .btn.end { background: var(--red); }
  .btn svg { width: 24px; height: 24px; }
  #lobby { inset: 0; z-index: 10; display: grid; place-items: center; padding: 20px;
           background: linear-gradient(180deg, rgba(5,7,13,.2), rgba(5,7,13,.86) 55%); overflow-y: auto; }
  #lobby .card { width: min(560px, 100%); border-radius: 28px; padding: 26px; margin-top: 34vh; }
  #lobby h1 { margin: 0 0 4px; font-size: 26px; font-weight: 700; }
  #lobby p { margin: 6px 0; color: var(--muted); }
  #voices { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 8px; margin: 16px 0; }
  .voice { position: relative; text-align: left; padding: 10px 12px; border-radius: 14px; cursor: pointer; color: var(--text);
           background: rgba(255,255,255,.06); border: 1px solid var(--line); font: inherit; }
  .voice b { display: block; font-size: 14px; } .voice span { font-size: 12px; color: var(--muted); }
  .voice.sel { border-color: var(--accent); background: rgba(245,184,61,.14); }
  .voice em { position: absolute; top: 9px; right: 10px; font-style: normal; font-size: 10px; color: var(--accent); }
  .row { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
  .primary { flex: 1; min-width: 180px; padding: 15px 18px; border-radius: 16px; border: 0; cursor: pointer; font: 600 16px inherit;
             font-family: inherit; background: var(--green); color: #04130a; }
  .ghost { padding: 14px 16px; border-radius: 16px; border: 1px solid var(--line); background: transparent; color: var(--text);
           cursor: pointer; font: 500 14px inherit; font-family: inherit; }
  .note { font-size: 13px; line-height: 1.5; padding: 12px 14px; border-radius: 14px; background: rgba(245,184,61,.09);
          border: 1px solid rgba(245,184,61,.25); color: #f7e2b5; margin: 14px 0; }
  .note.warn { background: rgba(255,59,48,.1); border-color: rgba(255,59,48,.35); color: #ffd0cc; }
  label.check { display: flex; align-items: center; gap: 8px; font-size: 14px; color: var(--muted); margin: 6px 0 14px; }
  body.incall #lobby { display: none; }
  /* After the first call: no questions, the picks are in Settings. */
  .quick-note { display: none; font-size: 13px; }
  .quick-note a { color: var(--accent); }
  body.quick #voices, body.quick #note, body.quick label.check, body.quick #hear { display: none; }
  body.quick .quick-note { display: block; }
  body.quick #lobby .card { margin-top: 46vh; }
  body:not(.incall) #dock, body:not(.incall) #caption, body:not(.incall) #status { visibility: hidden; }
  #toast { left: 50%; top: 84px; transform: translateX(-50%); padding: 10px 16px; border-radius: 14px; font-size: 13px;
           opacity: 0; transition: opacity .3s; pointer-events: none; max-width: calc(100% - 32px); text-align: center; }
  #toast.on { opacity: 1; }
  /* What he's using, popped up as in the chat: the browser live, or the app. */
  #pop { left: 16px; top: 50%; transform: translateY(-50%); width: min(460px, calc(100% - 32px)); border-radius: 18px;
         overflow: hidden; box-shadow: 0 18px 50px rgba(0,0,0,.55); display: none; }
  #pop.on { display: block; animation: popin .25s ease-out; }
  @keyframes popin { from { opacity: 0; transform: translateY(-50%) scale(.96); } }
  #pop header { display: flex; align-items: center; gap: 8px; padding: 8px 10px 8px 12px; font-size: 13px; }
  #pop header img, #pop header .letter { width: 22px; height: 22px; border-radius: 6px; object-fit: contain; flex: none; }
  #pop header .letter { display: grid; place-items: center; background: rgba(255,255,255,.14); font-weight: 700; font-size: 12px; }
  #pop header span { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  #pop header i { width: 7px; height: 7px; border-radius: 50%; background: var(--accent); animation: pulse 1s infinite; flex: none; }
  #pop.idle header i { animation: none; opacity: .4; }
  #pop header button { border: 0; background: rgba(255,255,255,.12); color: #fff; width: 24px; height: 24px; border-radius: 50%;
                       cursor: pointer; font-size: 14px; line-height: 1; }
  #pop iframe { display: none; width: 100%; aspect-ratio: 1000 / 670; border: 0; background: #000; }
  #pop.browser iframe { display: block; }
  #pop.big { width: min(1000px, calc(100% - 32px)); left: 50%; transform: translate(-50%, -50%); }
  #pop.big.on { animation: none; }
  @media (max-width: 720px) { #pop { top: calc(max(14px, env(safe-area-inset-top)) + 70px); transform: none; }
                              #pop.big { left: 16px; transform: none; } @keyframes popin { from { opacity: 0; } } }
  @media (max-width: 520px) { #caption { font-size: 17px; } #self { width: 92px; height: 124px; } body.cam #top { right: 120px; }
                              .btn { width: 54px; height: 54px; } }
  @media (prefers-reduced-motion: reduce) { #scene::before, canvas { animation: none; } }
</style>
</head>
<body>
<div id="scene"></div>
<div id="glow"></div>

<div id="top" class="ui">
  <div id="who" class="glass"><b>{{AGENT}}</b><span id="clock">Video call</span></div>
  <div id="status" class="glass"><i></i><span id="statusText">Connecting</span></div>
</div>
<div id="self" class="ui glass"><video id="cam" autoplay playsinline muted></video><small>Seen only when you ask</small>
  <button id="flip" title="Switch camera" aria-label="Switch camera"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 9a8 8 0 0 1 14-3l2 2M20 15a8 8 0 0 1-14 3l-2-2M20 4v4h-4M4 20v-4h4"/></svg></button></div>
<div id="doing" class="ui glass"></div>
<div id="pop" class="ui glass" data-user="{{USER}}"><header><span class="ico"></span><span id="popName"></span><i></i>
  <button id="popBig" title="Bigger" aria-label="Make it bigger">⤢</button><button id="popClose" title="Close" aria-label="Close">×</button></header>
  <iframe id="popFrame" title="The browser, live" allow="clipboard-read; clipboard-write"></iframe></div>
<div id="caption" class="ui"></div>
<div id="toast" class="ui glass"></div>

<div id="dock" class="ui glass">
  <button class="btn" id="mute" title="Mute" aria-label="Mute"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg></button>
  <button class="btn" id="camBtn" title="Camera" aria-label="Camera"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"><rect x="3" y="6" width="13" height="12" rx="2.5"/><path d="M16 10l5-3v10l-5-3z"/></svg></button>
  <button class="btn end" id="end" title="End call" aria-label="End call"><svg viewBox="0 0 24 24" fill="currentColor"><path d="M12 9c-3.2 0-6.2.9-8.6 2.6-.6.4-.8 1.2-.5 1.9l1 2c.3.6 1 .9 1.6.7l2.6-.9c.6-.2 1-.8.9-1.4l-.2-1.6c2.1-.7 4.3-.7 6.4 0l-.2 1.6c-.1.6.3 1.2.9 1.4l2.6.9c.6.2 1.3-.1 1.6-.7l1-2c.3-.7.1-1.5-.5-1.9C18.2 9.9 15.2 9 12 9z"/></svg></button>
</div>

<div id="lobby" class="ui">
  <div class="card glass">
    <h1>Video call {{AGENT}}</h1>
    <p>Talk out loud. {{AGENT}} answers in a real voice and you watch it work.</p>
    <div id="voices"></div>
    <div class="note" id="note">Loading…</div>
    <label class="check"><input type="checkbox" id="useCam"> Turn on my camera ({{AGENT}} sees a picture only when you ask it to look)</label>
    <p class="quick-note" id="quickNote"></p>
    <div class="row">
      <button class="primary" id="start">Start video call</button>
      <button class="ghost" id="hear">▶ Hear voice</button>
      <a class="ghost" href="chat?user={{USER_Q}}" style="text-decoration:none">Back to chat</a>
    </div>
  </div>
</div>

<script src="call/talon.js"></script>
<script>
(() => {
  const $ = (id) => document.getElementById(id);
  const AGENT = $("who").querySelector("b").textContent;
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  const state = { voice: "cedar", voices: [], perMinute: 39, lines: {}, lastSpoke: 0, cutIn: false, left: null, started: 0, phase: "", muted: false,
                  inCall: false, aiVoice: true, rec: null, heard: "", lastChange: 0, turn: null, speaking: 0 };
  let ctx = null, analyser = null, nextAt = 0, levelRaf = 0;

  // ── the eagle ──
  function eagle(o) { try { window.talon && window.talon.set(Object.assign({ frame: "call", face: -0.1 }, o)); } catch (e) {} }
  eagle({ state: "wave" });
  setTimeout(() => eagle({ state: "idle" }), 2500);

  function phase(p, text) {
    state.phase = p;
    document.body.classList.toggle("thinking", p === "thinking");
    document.body.classList.toggle("speaking", p === "speaking");
    $("statusText").textContent = text || { listening: state.muted ? "Muted" : "Listening", thinking: "Thinking",
      speaking: "Speaking", connecting: "Connecting" }[p] || p;
    if (p === "listening") eagle({ state: state.muted ? "idle" : "listen" });
    else if (p === "thinking" && !state.tool) eagle({ state: "think" });
    else if (p === "speaking") eagle({ state: "talk" });
  }
  function toast(text, ms) {
    const t = $("toast"); t.textContent = text; t.classList.add("on");
    clearTimeout(toast.t); toast.t = setTimeout(() => t.classList.remove("on"), ms || 3500);
  }
  function caption(text, you) {
    const c = $("caption"); c.textContent = "";
    if (!text) return;
    const s = document.createElement("span"); if (you) s.className = "you"; s.textContent = text; c.appendChild(s);
  }

  // ── the lobby: voices and what they cost ──
  async function loadVoices() {
    try {
      const r = await fetch("api/voice", { credentials: "same-origin" });
      const d = await r.json();
      if (!r.ok) throw new Error(d.error || r.status);
      Object.assign(state, { voice: d.voice, voices: d.voices, perMinute: d.credits_per_minute, left: d.credits_left,
                             aiVoice: d.enabled, preview: d.preview, lines: d.lines || {}, setUp: !!d.set_up,
                             callOk: d.call_ok !== false, callWhy: d.call_why || "" });
      $("useCam").checked = !!d.camera;
    } catch (e) { state.aiVoice = false; }
    const box = $("voices"); box.textContent = "";
    for (const v of state.voices) {
      const b = document.createElement("button"); b.type = "button";
      b.className = "voice" + (v.id === state.voice ? " sel" : "");
      b.innerHTML = "<b></b><span></span>" + (v.recommended ? "<em>BEST</em>" : "");
      b.querySelector("b").textContent = v.name; b.querySelector("span").textContent = v.note;
      b.onclick = () => { state.voice = v.id; [...box.children].forEach((x) => x.classList.toggle("sel", x === b));
        fetch("api/voice", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
                             body: JSON.stringify({ voice: v.id }) }).catch(() => {}); };
      box.appendChild(b);
    }
    const note = $("note");
    if (!state.callOk) {
      // Not enough credits left for a call (on every plan): say so, no start.
      note.className = "note warn";
      note.textContent = state.callWhy;
      $("start").disabled = true; $("start").style.opacity = .5;
    } else if (!SR) {
      note.className = "note warn";
      note.textContent = "This browser can't turn speech into text. Use Chrome, Edge or Safari.";
      $("start").disabled = true; $("start").style.opacity = .5;
    } else if (!state.aiVoice) {
      note.className = "note warn";
      note.textContent = `${AGENT}'s AI voice needs an OpenAI provider (Settings → Providers), so this call uses your browser's built-in voice.`;
    } else {
      note.textContent = `${AGENT}'s voice is made by OpenAI on your key: about ${state.perMinute} a minute while ` +
        `${AGENT} is talking (listening and thinking cost nothing). Talk over ${AGENT} any time to cut in. What you ` +
        `say is turned into text by your browser; the agent's work costs what it does in chat.`;
    }
  }

  // ── speaking ──
  // Everything the agent says goes through one queue, read in order, each
  // line's audio fetched while the one before plays. hush() drops all of it
  // at once (a new generation): that's how he stops when you talk over him.
  let gen = 0, chain = Promise.resolve(), spoken = "";
  const playing = new Set(), aborts = new Set();
  function audio() {
    if (!ctx) {
      // At the voice's own rate (24 kHz PCM): each piece then plays as it
      // is, end to end. At the device's rate (48 kHz) every piece was
      // resampled on its own, and the joins between them clicked.
      const AC = window.AudioContext || window.webkitAudioContext;
      try { ctx = new AC({ sampleRate: 24000 }); } catch (e) { ctx = new AC(); }
      analyser = ctx.createAnalyser(); analyser.fftSize = 512; analyser.connect(ctx.destination);
    }
    if (ctx.state === "suspended") ctx.resume();
    return ctx;
  }
  function meter() {
    cancelAnimationFrame(levelRaf);
    const buf = new Uint8Array(analyser.fftSize);
    const tick = () => {
      analyser.getByteTimeDomainData(buf);
      let sum = 0; for (let i = 0; i < buf.length; i++) { const v = (buf[i] - 128) / 128; sum += v * v; }
      const level = Math.min(1, Math.sqrt(sum / buf.length) * 4.5);
      document.documentElement.style.setProperty("--level", level.toFixed(3));
      if (state.phase === "speaking") eagle({ state: "talk", level });
      levelRaf = requestAnimationFrame(tick);
    };
    tick();
  }
  function hush() {
    gen++; state.speaking = 0; chain = Promise.resolve();
    for (const s of playing) { try { s.stop(); } catch (e) {} } playing.clear();
    for (const a of aborts) { try { a.abort(); } catch (e) {} } aborts.clear();
    try { speechSynthesis.cancel(); } catch (e) {}
    if (ctx) nextAt = ctx.currentTime;
    document.body.classList.remove("speaking");
  }
  function say(text) {
    text = cleaned(text);
    if (!text) return chain;
    const my = gen; state.speaking++;
    const fetched = state.aiVoice ? fetchVoice(text, my) : Promise.resolve(null);
    chain = chain.then(async () => {
      if (!state.inCall || my !== gen) return;
      phase("speaking"); caption(text);
      spoken = (spoken + " " + text).slice(-600); state.lastSpoke = Date.now();
      const res = await fetched;
      if (my !== gen) return;
      if (res) await playStream(res, my); else await browserVoice(text, my);
      state.lastSpoke = Date.now();
    }).catch(() => {}).finally(() => {
      if (my !== gen) return;
      state.speaking = Math.max(0, state.speaking - 1);
      if (!state.speaking && state.inCall) settle();
    });
    return chain;
  }
  async function fetchVoice(text, my) {
    const abort = new AbortController(); aborts.add(abort);
    try {
      const r = await fetch("api/voice/speak", { method: "POST", credentials: "same-origin", signal: abort.signal,
        headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text, voice: state.voice }) });
      if (r.ok && r.body) return r;
      const d = await r.json().catch(() => ({}));
      if (d.out_of_credits) { state.aiVoice = false; toast("OpenAI refused the voice (rate limit or no credit left): switching to your browser's voice.", 6000); }
      else if (r.status !== 400) { toast(d.error || "The voice didn't load; using your browser's voice for that.", 4000); }
    } catch (e) {
      if (my !== undefined && my !== gen) return null;
      toast("The voice didn't load; using your browser's voice for that.", 4000);
    } finally { aborts.delete(abort); }
    return null;
  }
  const stale = (my) => my !== undefined && my !== gen;
  async function playStream(res, my) {
    const c = audio(); meter();
    const rate = parseInt(res.headers.get("X-Audio-Rate") || "24000", 10);
    const reader = res.body.getReader();
    // Played a little behind what's arrived, in pieces of at least PIECE
    // seconds, so a late packet or a busy moment drawing the eagle never leaves
    // the speakers empty mid-word. When it does run dry, it starts again
    // LEAD behind rather than playing pieces late, on top of each other.
    const LEAD = 0.25, PIECE = 0.12, least = Math.round(rate * PIECE) * 2;
    let held = new Uint8Array(0), last = null;
    const play = (bytes) => {
      const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.length);
      const n = bytes.length / 2, buf = c.createBuffer(1, n, rate), ch = buf.getChannelData(0);
      for (let i = 0; i < n; i++) ch[i] = view.getInt16(i * 2, true) / 32768;
      const src = c.createBufferSource(); src.buffer = buf; src.connect(analyser);
      src.onended = () => playing.delete(src);
      if (nextAt < c.currentTime + 0.03) nextAt = c.currentTime + LEAD;
      playing.add(src); src.start(nextAt); nextAt += buf.duration; last = src;
    };
    try {
      for (;;) {
        const { value, done } = await reader.read();
        if (!state.inCall || stale(my)) break;
        if (value && value.length) {
          const m = new Uint8Array(held.length + value.length); m.set(held); m.set(value, held.length); held = m;
        }
        const even = held.length - (held.length % 2);
        if (even && (done || even >= least)) { play(held.slice(0, even)); held = held.slice(even); }
        if (done) break;
      }
    } catch (e) {}
    if (stale(my)) { try { reader.cancel(); } catch (e) {} return; }
    if (!last || !state.inCall) return;
    await new Promise((ok) => {
      const wait = setTimeout(ok, Math.max(0, (nextAt - c.currentTime) * 1000) + 400);
      last.addEventListener("ended", () => { clearTimeout(wait); ok(); });
    });
  }
  function browserVoice(text, my) {
    return new Promise((ok) => {
      if (!window.speechSynthesis || stale(my)) return ok();
      const u = new SpeechSynthesisUtterance(text);
      const pulse = setInterval(() => eagle({ state: "talk" }), 400);
      u.onend = u.onerror = () => { clearInterval(pulse); ok(); };
      speechSynthesis.speak(u);
    });
  }
  function cleaned(text) {
    return String(text || "")
      .replace(/```[\s\S]*?```/g, " ")
      .replace(/!\[[^\]]*\]\([^)]*\)/g, " ")
      .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
      .replace(/https?:\/\/\S+/g, "the link")
      .replace(/(^|\n)\s*(?:[-*•]|\d+[.)])\s+/g, "$1")
      .replace(/\s*[—–]\s*/g, ", ").replace(/^[,\s]+/, "")
      .replace(/[*_#`>|~]+/g, "")
      .replace(/\s+/g, " ").trim();
  }

  // ── lines said often (recorded once on the server, so free) ──
  const FALLBACK = { greet: ["Hey! What can I do for you?"], start: ["Sure, one sec."], still: ["Still on it."],
                     approval: ["That needs your OK in the chat, so I've left it for now."],
                     error: ["Sorry, something went wrong there."] };
  const lastLine = {};
  function line(kind) {
    const all = (state.lines && state.lines[kind] && state.lines[kind].length ? state.lines[kind] : FALLBACK[kind]) || [];
    if (!all.length) return "";
    const choices = all.length > 1 ? all.filter((l) => l !== lastLine[kind]) : all;
    return (lastLine[kind] = choices[Math.floor(Math.random() * choices.length)]);
  }
  // Which line a tool gets said with, or null for the quick internal ones.
  function kindOf(name, mcp) {
    const n = String(name || "").toLowerCase(), m = String(mcp || "").toLowerCase();
    if (/^(get_time|add_context|add_header|search_context|load_tools|update_plan|plan|ask_advisor|calculate|search_history|read_memory)$/.test(n)) return null;
    if (n === "take_picture") return "picture";
    if (n === "web_search" || n === "search" || n === "read_web") return "search";
    if (n.startsWith("mcp_browser_") || n === "browser_do" || m === "browser" || n === "open_url") return "browser";
    if (/mail|gmail|outlook/.test(n + " " + m)) return "email";
    if (/calendar/.test(n)) return "calendar";
    if (/ping|remind|schedule|routine/.test(n)) return "reminder";
    if (/file/.test(n)) return "files";
    if (n === "generate_image") return "image";
    if (n.startsWith("mcp_developer_") || /^(run|start_job|check_job|stop_job|apply_patch|search_files|find_definition|project_overview|outline_code|preview_site|test_page)$/.test(n)) return "code";
    if (n.startsWith("mcp_composio_") || m === "composio") return "apps";
    return "start";
  }
  // One line a tool, said only while he's quiet: never a pile-up of them.
  function announce(turn, kind) {
    if (!kind || turn.quiet || turn.announced.has(kind) || state.speaking || turn.announced.size >= 2) return;
    turn.announced.add(kind);
    say(line(kind));
  }
  // While a tool runs long and he's said nothing for a while: "Still on it."
  setInterval(() => {
    const turn = state.turn;
    if (!turn || !state.inCall || state.speaking || state.heard || turn.quiet) return;
    if (Date.now() - state.lastSpoke > 9000 && turn.fillers < 3) { turn.fillers++; say(line("still")); }
  }, 500);

  // ── listening: the browser's own speech recognition, on the whole call ──
  // It keeps listening while he talks, so you can cut in: a couple of words
  // that aren't his own voice coming back through the speakers stop him.
  const words = (t) => String(t || "").toLowerCase().replace(/[^\p{L}\p{N}' ]+/gu, " ").split(/\s+/).filter(Boolean);
  const STOP = /^(stop|wait|hold on|hang on|no|nope|actually|sorry)\b/i;
  function isEcho(text) {
    if (!state.speaking && Date.now() - (state.lastSpoke || 0) > 1500) return false;
    const w = words(text), his = new Set(words(spoken));
    if (!w.length) return true;
    return w.filter((x) => his.has(x)).length / w.length >= 0.6;
  }
  function startRec() {
    if (!state.inCall || state.muted || state.rec) return;
    const rec = new SR(); state.rec = rec;
    rec.continuous = true; rec.interimResults = true; rec.lang = navigator.language || "en-US";
    rec.onresult = (e) => {
      if (state.rec !== rec) return;
      let text = "";
      for (let i = 0; i < e.results.length; i++) text += e.results[i][0].transcript;
      text = text.trim();
      if (!text || text === state.heard) return;
      if (isEcho(text)) { if (!state.heard) restartRec(); return; }
      state.heard = text; state.lastChange = Date.now();
      if (state.speaking && (words(text).length >= 2 || STOP.test(text))) cutIn();
      if (!state.speaking) caption(text, true);
    };
    rec.onerror = (e) => { if (e.error === "not-allowed") toast("Allow the microphone to talk to " + AGENT + ".", 8000); };
    rec.onend = () => { if (state.rec === rec) { state.rec = null; setTimeout(startRec, 120); } };
    try { rec.start(); } catch (e) { state.rec = null; }
  }
  function stopRec() { const r = state.rec; state.rec = null; try { r && r.abort(); } catch (e) {} }
  function restartRec() { stopRec(); setTimeout(startRec, 60); }
  // You talked over him: he stops mid-word and listens.
  function cutIn() {
    hush(); state.cutIn = true;
    if (state.turn) state.turn.quiet = true;
    phase("listening"); eagle({ state: "listen" }); caption(state.heard, true);
  }
  // A short pause after you've said something ends what you're saying.
  setInterval(() => {
    if (state.heard && state.lastChange && Date.now() - state.lastChange > 900) {
      const text = state.heard; state.heard = ""; state.lastChange = 0;
      restartRec(); commit(text);
    }
  }, 120);

  // ── the agent's turn ──
  const GOODBYE = /\b(good ?bye|bye|talk (to you )?later|hang up|that'?s all|gotta go)\b/i;
  // What you said goes to the turn he's working on, if there is one (the
  // chat's steering: he takes it at his next step, as you'd add to what you
  // asked a person), else starts a new one. "(interrupted you)" tells him
  // you cut in and didn't hear the rest of what he was saying.
  async function commit(text) {
    const cut = state.cutIn; state.cutIn = false;
    const message = "📞 " + (cut ? "(interrupted you) " : "") + text;
    caption(text, true);
    state.lastSaid = text;
    if (state.turn) {
      state.turn.quiet = true; state.turn.buffer = "";
      hush(); phase("thinking");
      try {
        const r = await fetch("api/steer", { method: "POST", credentials: "same-origin",
          headers: { "Content-Type": "application/json" }, body: JSON.stringify({ message }) });
        if (r.ok) return;
      } catch (e) {}
      while (state.turn) await new Promise((ok) => setTimeout(ok, 100));
    }
    send(message);
  }
  async function send(message) {
    phase("thinking"); state.tool = null; state.lastSpoke = Date.now();
    const turn = state.turn = { buffer: "", announced: new Set(), fillers: 0, quiet: false };
    try {
      const r = await fetch("chat", { method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify({ message }) });
      if (!r.ok || !r.body) { const d = await r.json().catch(() => ({})); throw new Error(d.error || ("HTTP " + r.status)); }
      const reader = r.body.getReader(), dec = new TextDecoder();
      let pending = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done || !state.inCall) break;
        pending += dec.decode(value, { stream: true });
        let cut;
        while ((cut = pending.indexOf("\n\n")) >= 0) {
          const frame = pending.slice(0, cut); pending = pending.slice(cut + 2);
          for (const l of frame.split("\n")) if (l.startsWith("data: ")) {
            try { onEvent(turn, JSON.parse(l.slice(6))); } catch (e) {}
          }
        }
      }
    } catch (e) {
      if (!turn.quiet) say(line("error"));
    }
    const rest = turn.buffer.trim(); turn.buffer = "";
    if (rest && !turn.quiet) say(rest);
    doing("");
    if (state.turn === turn) state.turn = null;
    pop.turnEnd();
    if (GOODBYE.test(state.lastSaid || "")) { await chain; return hangUp(); }
    if (!state.speaking) settle();
  }
  function onEvent(turn, ev) {
    if (ev.type === "token") {
      if (state.tool) { state.tool = null; doing(""); }
      if (turn.quiet) return;
      turn.buffer += ev.text || "";
      let m;
      // A sentence at a time, and a line at a time (a list in the reply).
      // Not after a one-letter word ("p.m.", "e.g."): that isn't a sentence's end.
      while ((m = turn.buffer.match(/^([\s\S]*?)(?:(?<![\s.][A-Za-z])(?<!^[A-Za-z])([.!?])\s+|\n+)/))) { say(m[1] + (m[2] || "")); turn.buffer = turn.buffer.slice(m[0].length); }
    } else if (ev.type === "steer") {
      // He's taken what you added: what he says from here answers it.
      turn.quiet = false; turn.buffer = ""; turn.announced.clear(); turn.fillers = 0;
    } else if (ev.type === "tool_call") {
      turn.buffer = "";
      if (ev.name === "take_picture") snap();
      state.tool = ev.name;
      if (!state.speaking) phase("thinking", "Working");
      eagle({ state: "tool", tool: ev.name });
      doing(describe(ev.name, ev.arguments, ev.mcp));
      pop.tool(ev.name, ev.arguments, ev.mcp);
      announce(turn, kindOf(ev.name, ev.mcp));
    } else if (ev.type === "approval_request" && ev.id) {
      fetch("api/approval", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: ev.id, decision: "deny" }) }).catch(() => {});
      say(line("approval"));
    } else if (ev.type === "error") {
      if (!turn.quiet) say(line("error"));
    }
  }
  function settle() {
    if (state.turn || state.speaking) return;
    if (!state.heard) caption("");
    eagle({ state: "done" });
    setTimeout(() => { if (!state.turn && !state.speaking) phase("listening"); }, 350);
  }
  function doing(text) { const d = $("doing"); if (text) { d.textContent = text; d.classList.add("on"); } else d.classList.remove("on"); }
  function describe(name, args, mcp) {
    const n = String(name || "").toLowerCase(), a = args || {};
    let host = "";
    try { if (a.url) host = new URL(String(a.url).includes("://") ? a.url : "https://" + a.url).host.replace(/^www\./, ""); } catch (e) {}
    if (n === "take_picture") return "📸 Taking a picture";
    if (n === "web_search") return "🔎 Searching" + (a.query ? ": " + String(a.query).slice(0, 48) : " the web");
    if (n.startsWith("mcp_browser_") || n === "browser_do") return "🌐 " + (host ? "On " + host : "Using the browser");
    if (/file/.test(n)) return "📁 Working in your files";
    if (/ping/.test(n)) return "⏰ Setting a reminder";
    if (/mail|gmail/.test(n + " " + (mcp || ""))) return "✉️ Checking email";
    if (/calendar/.test(n)) return "📅 Checking your calendar";
    if (n.startsWith("mcp_developer_") || /^(run|start_job|check_job|stop_job|apply_patch|search_files|find_definition|project_overview|outline_code|preview_site|test_page)$/.test(n)) return "🛠️ Working on code";
    if (n === "generate_image") return "🎨 Making an image";
    if (n.startsWith("mcp_composio_")) return "🧩 Using your apps";
    return "⚙️ Working";
  }

  // ── what he's using, popped up (as the chat does) ──
  // The browser opens live while he browses; an app shows as a card while
  // he uses it. Closed by you, it stays closed for the rest of that turn;
  // left alone, it tidies itself away a little after he's done.
  const pop = (() => {
    const el = $("pop"), frame = $("popFrame");
    let kind = "", touched = false, closedThisTurn = false, timer = null;
    const appName = (slug) => slug.replace(/^google/, "Google ").replace(/^\w/, (c) => c.toUpperCase());
    function app(name, args, mcp) {
      const n = String(name || ""), m = String(mcp || "");
      if (/^mcp_composio_composio_multi_execute_tool$/i.test(n)) {
        const first = (args && Array.isArray(args.tools) && args.tools[0]) || {};
        const slug = String(first.tool_slug || "").split("_")[0].toLowerCase();
        return slug ? { slug, name: appName(slug) } : null;
      }
      if (/^mcp_composio_/i.test(n)) return null;              // looking tools up, not using one
      const server = (n.match(/^mcp_([^_]+)_/) || [])[1] || m;
      if (!server || /^(browser|developer|desktop|composio)$/i.test(server)) return null;
      return { slug: "", name: server === "mail" ? "Email" : server };
    }
    function show(what, label, logo) {
      clearTimeout(timer);
      if (closedThisTurn) return;
      el.classList.remove("idle");
      el.classList.toggle("browser", what === "browser");
      const ico = el.querySelector(".ico");
      if (logo) ico.outerHTML = '<img class="ico" alt="" src="' + logo + '">';
      else ico.outerHTML = '<span class="ico letter">' + (what === "browser" ? "🌐" : (label[0] || "?").toUpperCase()) + "</span>";
      $("popName").textContent = label;
      if (what === "browser" && kind !== "browser") {
        frame.src = "browser?user=" + encodeURIComponent(el.dataset.user || "");
      }
      if (what !== "browser" && kind === "browser") { frame.src = "about:blank"; el.classList.remove("big"); }
      kind = what; el.classList.add("on");
    }
    function tool(name, args, mcp) {
      if (typeof args === "string") { try { args = JSON.parse(args); } catch (e) { args = {}; } }
      const n = String(name || "");
      if (n.startsWith("mcp_browser_") || n === "browser_do") {
        let host = "";
        try { if (args && args.url) host = new URL(String(args.url).includes("://") ? args.url : "https://" + args.url).host.replace(/^www\./, ""); } catch (e) {}
        return show("browser", host ? "Browser · " + host : "Browser · live");
      }
      if (kind === "browser" && el.classList.contains("on")) return;   // keep the browser up for the turn
      const a = app(n, args, mcp);
      if (a) show("app", "Using " + a.name, a.slug ? "api/connected-apps/logo/" + encodeURIComponent(a.slug) : "");
    }
    function hide() {
      clearTimeout(timer);
      el.classList.remove("on", "big"); frame.src = "about:blank"; kind = ""; touched = false;
    }
    function turnEnd() {
      closedThisTurn = false;
      if (!el.classList.contains("on")) return;
      el.classList.add("idle");
      if (!touched) timer = setTimeout(hide, kind === "browser" ? 8000 : 4000);
    }
    el.addEventListener("pointerdown", () => { touched = true; clearTimeout(timer); });
    $("popClose").onclick = (e) => { e.stopPropagation(); if (state.turn) closedThisTurn = true; hide(); };
    $("popBig").onclick = () => el.classList.toggle("big");
    return { tool, turnEnd, hide };
  })();

  // ── the call ──
  async function startCall() {
    audio();                                    // inside the click: browsers start audio only then
    state.inCall = true; state.started = Date.now();
    document.body.classList.add("incall");
    if ($("useCam").checked) camera(true); else cameraState(false);
    phase("connecting");
    try { const s = await navigator.mediaDevices.getUserMedia({ audio: true }); s.getTracks().forEach((t) => t.stop()); }
    catch (e) { toast("Allow the microphone to talk to " + AGENT + ".", 8000); }
    eagle({ state: "wave" });
    startRec();
    await say(line("greet"));
  }
  function hangUp() {
    hush(); state.inCall = false; stopRec();
    try { ctx && ctx.close(); } catch (e) {} ctx = null; nextAt = 0;
    camera(false);
    document.body.classList.remove("incall", "speaking", "thinking");
    caption(""); doing(""); pop.hide(); eagle({ state: "wave" });
    toast("Call ended", 2500);
    // Back to the chat the call was in (not the profile picker at "./").
    setTimeout(() => { location.href = "chat?user=" + encodeURIComponent($("pop").dataset.user || ""); }, 1600);
  }
  let camStream = null, facing = "user";
  // Whether the camera's on goes to the agent with what you say
  // (deploy/call_camera.py), so it knows it can look.
  function cameraState(on) {
    fetch("api/call/camera", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
                               body: JSON.stringify({ on: !!on }) }).catch(() => {});
  }
  async function camera(on) {
    $("camBtn").classList.toggle("on", !!on);
    document.body.classList.toggle("cam", !!on);
    if (camStream) camStream.getTracks().forEach((t) => t.stop());
    camStream = null;
    if (!on) { if (state.inCall) cameraState(false); return; }
    try {
      camStream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: facing, width: { ideal: 1280 } } });
      $("cam").srcObject = camStream;
      $("self").classList.toggle("back", facing !== "user");
      cameraState(true);
    } catch (e) {
      toast("The camera isn't available.", 4000); document.body.classList.remove("cam"); $("camBtn").classList.remove("on");
      cameraState(false);
    }
  }
  // take_picture (deploy/call_camera.py): the frame the camera shows right
  // now, to the agent. Only when it asks, and only with the camera on.
  function postPicture(body) {
    return fetch("api/call/picture", { method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }).catch(() => {});
  }
  async function snap() {
    const v = $("cam");
    if (!camStream || !v.videoWidth) { toast(AGENT + " wants to look: turn your camera on.", 5000); return postPicture({ off: "their camera is off" }); }
    const scale = Math.min(1, 1024 / Math.max(v.videoWidth, v.videoHeight));
    const c = document.createElement("canvas");
    c.width = Math.round(v.videoWidth * scale); c.height = Math.round(v.videoHeight * scale);
    c.getContext("2d").drawImage(v, 0, 0, c.width, c.height);
    const s = $("self"); s.classList.remove("snap"); void s.offsetWidth; s.classList.add("snap");
    toast("📸 " + AGENT + " took a picture", 2500);
    return postPicture({ image: c.toDataURL("image/jpeg", 0.82) });
  }
  setInterval(() => {
    if (!state.inCall) return;
    const s = Math.floor((Date.now() - state.started) / 1000);
    $("clock").textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")} · ${state.aiVoice ? "voice " + state.voice : "browser voice"}`;
  }, 1000);

  // The first call asks; it's saved, and later ones start without asking
  // (Settings → Video calls changes the voice and the camera).
  $("start").onclick = () => {
    if (!state.setUp) {
      state.setUp = true;
      fetch("api/voice", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
                           body: JSON.stringify({ voice: state.voice, camera: $("useCam").checked, set_up: true }) })
        .catch(() => {});
    }
    startCall();
  };
  async function quickStart() {
    const v = (state.voices || []).find((x) => x.id === state.voice);
    $("quickNote").innerHTML = "";
    $("quickNote").append((state.aiVoice && v ? v.name + " voice" : "Browser voice") + " · camera " +
      ($("useCam").checked ? "on" : "off") + ". ");
    const a = document.createElement("a"); a.href = "settings#videocalls"; a.textContent = "Change in Settings";
    $("quickNote").append(a);
    document.body.classList.add("quick");
    // Straight in when the browser lets this page play sound already; when
    // it wants a tap first (it usually does, on a new page), one tap starts it.
    const c = audio();
    const ok = await Promise.race([c.resume().then(() => c.state === "running", () => false),
                                   new Promise((r) => setTimeout(() => r(false), 300))]);
    if ((ok || c.state === "running") && !state.inCall) startCall();
  }
  $("hear").onclick = async () => {
    audio();
    const r = state.aiVoice ? await fetchVoice(state.preview || ("Hi, I'm " + AGENT + ".")) : null;
    if (r) { phase("speaking"); await playStream(r); state.phase = ""; eagle({ state: "idle" }); }
    else browserVoice(state.preview || ("Hi, I'm " + AGENT + "."));
  };
  $("end").onclick = hangUp;
  $("mute").onclick = () => {
    state.muted = !state.muted; $("mute").classList.toggle("on", state.muted);
    if (state.muted) { stopRec(); state.heard = ""; } else startRec();
    if (state.phase === "listening") phase("listening");
  };
  $("camBtn").onclick = () => camera(!camStream);
  $("flip").onclick = () => { facing = facing === "user" ? "environment" : "user"; if (camStream) camera(true); };
  addEventListener("keydown", (e) => { if (e.key === "Escape" && state.inCall) hangUp(); });
  loadVoices().then(() => { if (state.setUp && SR && state.callOk) quickStart(); });
})();
</script>
</body>
</html>
"""


# Settings → Video calls: the voice and whether the camera starts on, as the
# first call picked them (it asks only then).
