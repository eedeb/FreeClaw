"""Connected apps: Composio's 1,000+ apps in the App Store, on your own key.

From Talon (FreeClaw's hosted version), where it has been the way every account
adds apps since 2026-11-02. Here it runs on the install's own Composio project
key (COMPOSIO_API_KEY: Settings → Quick setup, or Settings → Connected apps):

  * The App Store gets a "Connected apps" section above its catalog: search
    Composio's apps, tap Connect, sign in at the app's own page (Composio holds
    the sign-in), and the agent can use it. Connected apps can be switched off
    (still connected, the agent leaves them alone) or disconnected.
  * Each FreeClaw user is their own Composio user ("freeclaw-<user>") with their
    own Tool Router session, so one person's Gmail is never another's.
  * The session is an MCP server named "Composio" in that user's list (beside
    the browser, the Developer server and anything they've added), switched on
    and off in the sidebar like any other. The key goes in its x-api-key header
    from this process; it's never shown to the agent or the page.
  * Every other MCP server works as before: the App Store's catalog and "Add
    custom server" are unchanged. Someone who already added a server named
    "Composio" themselves (Composio Connect with a ck_ key) keeps theirs, and
    this one is "Composio apps" beside it.
  * Composio's no-auth toolkits that are gone or turned paid on 13 November
    2026 are kept out (RETIRED_TOOLKITS), so the agent uses its own browser and
    web search instead.
"""
import json
import os
import re
import threading
import time

import httpx

from src.logging_setup import get_logger

logger = get_logger(__name__)

API = "https://backend.composio.dev/api/v3.1"
KEY_ENV = "COMPOSIO_API_KEY"
SERVER_NAME = "Composio"
OTHER_NAME = "Composio apps"          # when a server of theirs already has SERVER_NAME
STATE_FILE = ".composio.json"
TIMEOUT = 20
CATALOG_SECONDS = 6 * 3600
RETIRED_TOOLKITS = tuple(s.strip().lower() for s in os.getenv(
    "FC_COMPOSIO_RETIRED",
    "browser_tool,composio_search,weathermap,text_to_pdf,gemini,yelp,seat_geek").split(",") if s.strip())
_SLUG = re.compile(r"^[a-z0-9_-]{1,80}$")

_http = httpx.request            # replaced in tests
_lock = threading.Lock()
_catalog = {"at": 0.0, "items": []}


class ComposioError(Exception):
    """Something to show the person, said as it is."""


def api_key():
    return os.environ.get(KEY_ENV, "").strip()


def enabled():
    return bool(api_key())


def user_id(user):
    return f"freeclaw-{user}"


def clean_slug(slug):
    slug = str(slug or "").strip().lower()
    if not _SLUG.match(slug):
        raise ComposioError("Which app?")
    return slug


# ── the API ──────────────────────────────────────────────────

def _api(method, path, body=None, params=None, key=None):
    key = key or api_key()
    if not key:
        raise ComposioError("Add your Composio API key in Settings first.")
    try:
        r = _http(method, f"{API}/{path.lstrip('/')}", json=body, params=params, timeout=TIMEOUT,
                  headers={"x-api-key": key, "Accept": "application/json"})
    except httpx.HTTPError:
        raise ComposioError("Couldn't reach Composio just now. Try again in a minute.") from None
    if r.status_code in (401, 403):
        raise ComposioError("Composio didn't accept the API key. Check it in Settings.")
    if r.status_code >= 400:
        try:
            msg = (r.json().get("error") or {}).get("message") or ""
        except (ValueError, AttributeError):
            msg = ""
        logger.warning("composio: %s %s answered %s", method, path.split("?")[0], r.status_code)
        raise ComposioError(msg or f"Composio answered {r.status_code}.")
    if not r.content:
        return {}
    try:
        return r.json()
    except ValueError:
        return {}


def check_key(key):
    """(ok, message): whether Composio accepts `key`. Only a refusal fails it."""
    try:
        _api("GET", "toolkits", params={"limit": 1}, key=key)
    except ComposioError as e:
        if "didn't accept" in str(e):
            return False, "Composio didn't accept that key."
    return True, ""


# ── a user's state: their session and switched-off apps ──────

def _state_path(user):
    import src.users as users
    return os.path.join(users.user_dir(user), STATE_FILE)


def _read(user):
    try:
        with open(_state_path(user), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(user, data):
    path = _state_path(user)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def switched_off(user):
    return sorted({s for s in _read(user).get("off") or [] if isinstance(s, str)})


def _disabled(user):
    return sorted(set(switched_off(user)) | set(RETIRED_TOOLKITS))


def session_for(user, callback_url="", fresh=False):
    """{"id", "mcp_url"} of the user's Tool Router session, made on first use.
    A new key means a new session (sessions belong to a project)."""
    with _lock:
        st = _read(user)
        mark = api_key()[-6:]
        s = st.get("session") or {}
        if s.get("id") and s.get("mcp_url") and s.get("key") == mark and not fresh:
            return s
        body = {"user_id": user_id(user), "toolkits": {"disable": _disabled(user)}}
        if callback_url:
            body["manage_connections"] = {"enable": True, "callback_url": callback_url}
        d = _api("POST", "tool_router/session", body)
        sid, url = d.get("session_id"), (d.get("mcp") or {}).get("url")
        if not sid or not url:
            raise ComposioError("Composio didn't start a session.")
        st["session"] = {"id": sid, "mcp_url": url, "key": mark}
        _write(user, st)
        return st["session"]


def has_session(user):
    s = _read(user).get("session") or {}
    return bool(s.get("mcp_url")) and s.get("key") == api_key()[-6:]


def set_enabled(user, slug, on):
    """Switch a connected app on or off: still connected, but out of (or back
    in) the agent's tools. Changes the session in place (same MCP address)."""
    slug = clean_slug(slug)
    with _lock:
        st = _read(user)
        off = set(st.get("off") or [])
        (off.discard if on else off.add)(slug)
        st["off"] = sorted(off)
        _write(user, st)
    s = session_for(user)
    try:
        _api("PATCH", f"tool_router/session/{s['id']}", {"toolkits": {"disable": _disabled(user)}})
    except ComposioError:
        session_for(user, fresh=True)         # made with the list already in it
    return switched_off(user)


# ── the catalog ──────────────────────────────────────────────

def _item(t):
    meta = t.get("meta") or {}
    cats = meta.get("categories") or t.get("categories") or []
    cats = [c.get("name") or c.get("slug") if isinstance(c, dict) else str(c) for c in cats]
    return {"slug": str(t.get("slug") or "").lower(), "name": t.get("name") or t.get("slug") or "",
            "logo": meta.get("logo") or t.get("logo") or "",
            "description": " ".join(str(meta.get("description") or t.get("description") or "").split())[:240],
            "categories": [c for c in cats if c][:3]}


def catalog():
    """Composio's apps that connect with a tap, most used first. Cached."""
    with _lock:
        if _catalog["items"] and time.time() - _catalog["at"] < CATALOG_SECONDS:
            return _catalog["items"]
    items, cursor = [], None
    for _ in range(10):
        params = {"limit": 200, "sort_by": "usage"}
        if cursor:
            params["cursor"] = cursor
        d = _api("GET", "toolkits", params=params)
        rows = d.get("items") if isinstance(d, dict) else d
        for t in rows or []:
            if not isinstance(t, dict) or t.get("deprecated") is True or t.get("is_local_toolkit"):
                continue
            # Composio signs them in (managed auth), or they need no sign-in.
            if t.get("composio_managed_auth_schemes") or t.get("no_auth") or not t.get("auth_schemes"):
                item = _item(t)
                if item["slug"] and item["slug"] != "composio" and item["slug"] not in RETIRED_TOOLKITS:
                    items.append(item)
        cursor = d.get("next_cursor") if isinstance(d, dict) else None
        if not cursor:
            break
    if items:
        with _lock:
            _catalog.update(at=time.time(), items=items)
    return items


def connected(user):
    """{slug: connected account id} for the user's active connections."""
    d = _api("GET", "connected_accounts", params={"user_ids": user_id(user), "statuses": "ACTIVE", "limit": 200})
    out = {}
    for a in (d.get("items") if isinstance(d, dict) else d) or []:
        if not isinstance(a, dict):
            continue
        kit = a.get("toolkit") or {}
        slug = (kit.get("slug") if isinstance(kit, dict) else kit) or a.get("toolkit_slug") or ""
        if slug and str(a.get("status") or "ACTIVE").upper() == "ACTIVE":
            out[str(slug).lower()] = a.get("id") or a.get("nanoid") or ""
    return out


def connect_link(user, slug, callback_url):
    """The sign-in page that connects `slug` for this user."""
    slug = clean_slug(slug)
    s = session_for(user, callback_url)
    try:
        d = _api("POST", f"tool_router/session/{s['id']}/link", {"toolkit": slug, "callback_url": callback_url})
    except ComposioError as e:
        if "API key" in str(e):
            raise
        s = session_for(user, callback_url, fresh=True)      # a session Composio no longer knows
        d = _api("POST", f"tool_router/session/{s['id']}/link", {"toolkit": slug, "callback_url": callback_url})
    url = d.get("redirect_url")
    if not url or not str(url).startswith("https://"):
        raise ComposioError("Composio didn't give a sign-in link for that app.")
    return url


def disconnect(user, slug):
    slug = clean_slug(slug)
    cid = connected(user).get(slug)
    if not cid:
        return False
    _api("DELETE", f"connected_accounts/{cid}")
    if slug in switched_off(user):
        set_enabled(user, slug, True)         # connected again later, it starts on
    return True


# ── the MCP server ───────────────────────────────────────────

def server_for(user):
    """The user's "Composio" MCP entry, or None (no key, or no session yet)."""
    if not (user and enabled() and has_session(user)):
        return None
    s = _read(user)["session"]
    return {"name": SERVER_NAME, "url": s["mcp_url"], "token": api_key(), "header": "x-api-key",
            "enabled": True, "transport": "http", "command": "", "composio_apps": True,
            "builtin": True, "site": "composio.dev",
            "description": "Your connected apps. Add or remove them in the App Store."}


def install(mcp_client):
    """Wrap mcp_client.read_servers: a user's list gets their Composio entry
    ("Composio apps" if a server of theirs is already called "Composio").
    Idempotent."""
    import functools
    if getattr(mcp_client, "_fc_composio_apps", False):
        return
    mcp_client._fc_composio_apps = True
    upstream = mcp_client.read_servers

    @functools.wraps(upstream)
    def read_servers(user=None):
        servers = upstream(user)
        try:
            entry = server_for(user)
        except Exception:                                # noqa: BLE001 — the list as it was
            logger.exception("Couldn't add the Composio entry")
            entry = None
        if entry:
            if any(s.get("name") == SERVER_NAME for s in servers):
                entry["name"] = OTHER_NAME         # theirs keeps the name; both work
            prefs = mcp_client.read_prefs(user) or {}
            if entry["name"] in prefs:
                entry["enabled"] = prefs[entry["name"]]
            servers = list(servers) + [entry]
        return servers
    mcp_client.read_servers = read_servers


def install_ui(app, current_user, logged_in, write_env=None, release=None):
    """The App Store's routes: /api/composio/* and the page a sign-in ends on."""
    from flask import jsonify, request

    def who():
        if not logged_in():
            return None, (jsonify({"error": "Unauthorized"}), 401)
        user = current_user()
        if not user:
            return None, (jsonify({"error": "Pick a user first."}), 400)
        return user, None

    def back():
        return request.host_url.rstrip("/") + "/apps/connected"

    def refreshed(user):
        if release is not None:
            try:
                entry = server_for(user)
                if entry:
                    release(entry)
                    release({**entry, "name": OTHER_NAME})
            except Exception:                            # noqa: BLE001
                pass

    @app.route("/api/composio/apps", methods=["GET"])
    def composio_apps():
        user, err = who()
        if err:
            return err
        if not enabled():
            return jsonify({"enabled": False, "apps": [], "connected": [], "off": []})
        try:
            apps = catalog()
            linked = sorted(connected(user))
        except ComposioError as e:
            return jsonify({"enabled": True, "error": str(e), "apps": [], "connected": [], "off": []})
        return jsonify({"enabled": True, "apps": apps, "connected": linked, "off": switched_off(user)})

    @app.route("/api/composio/connect", methods=["POST"])
    def composio_connect():
        user, err = who()
        if err:
            return err
        try:
            url = connect_link(user, (request.get_json(silent=True) or {}).get("slug"), back())
        except ComposioError as e:
            return jsonify({"error": str(e)}), 400
        return jsonify({"url": url})

    @app.route("/api/composio/disconnect", methods=["POST"])
    def composio_disconnect():
        user, err = who()
        if err:
            return err
        try:
            done = disconnect(user, (request.get_json(silent=True) or {}).get("slug"))
        except ComposioError as e:
            return jsonify({"error": str(e)}), 400
        refreshed(user)
        return jsonify({"ok": done})

    @app.route("/api/composio/switch", methods=["POST"])
    def composio_switch():
        user, err = who()
        if err:
            return err
        data = request.get_json(silent=True) or {}
        try:
            off = set_enabled(user, data.get("slug"), bool(data.get("on")))
        except ComposioError as e:
            return jsonify({"error": str(e)}), 400
        refreshed(user)
        return jsonify({"off": off})

    @app.route("/api/composio/key", methods=["GET", "POST"])
    def composio_key():
        if not logged_in():
            return jsonify({"error": "Unauthorized"}), 401
        if request.method == "GET":
            k = api_key()
            return jsonify({"set": bool(k), "hint": k[-4:] if len(k) >= 12 else ""})
        key = str((request.get_json(silent=True) or {}).get("key") or "").strip()
        if key and (any(c in key for c in "'\"\r\n \t") or len(key) > 200):
            return jsonify({"error": "That doesn't look like a Composio API key."}), 400
        if key:
            ok, message = check_key(key)
            if not ok:
                return jsonify({"error": message}), 400
        if write_env is None:
            return jsonify({"error": "Can't save settings here."}), 500
        write_env({KEY_ENV: key})
        return jsonify({"set": bool(key), "hint": key[-4:] if len(key) >= 12 else ""})

    @app.route("/apps/connected")
    def composio_connected_page():
        return ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
                "<title>Connected</title><body style='font-family:system-ui;padding:40px;text-align:center'>"
                "<h2>Connected</h2><p>You can close this tab and go back to FreeClaw.</p>"
                "<script>try{window.opener&&window.opener.postMessage({type:'freeclaw-app-connected'},"
                "location.origin)}catch(e){}setTimeout(function(){window.close()},1200)</script>")
