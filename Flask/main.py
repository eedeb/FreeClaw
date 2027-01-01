from flask import Flask, render_template, request, jsonify, send_from_directory, redirect, url_for, session, Response, stream_with_context
from werkzeug.exceptions import HTTPException
import src.account_config as account_config
import src.accounts as accounts
import src.activity as activity
import src.quota as quota
import src.advisor as advisor
import src.agent as agent
import src.agent_names as agent_names
import src.approvals as approvals
import src.browser_handoff as browser_handoff
import src.browser_live as browser_live
import src.browser_profiles as browser_profiles
import src.browser_setup as browser_setup
import src.cancellation as cancellation
import src.dev_git as dev_git
import src.dev_server as dev_server
import src.jev as jev
import src.live_turns as live_turns
import src.mcp_client as mcp_client
import src.mcp_catalog as mcp_catalog
import src.quick_setup as quick_setup
import src.premium as premium
import src.tool_universe as tool_universe
import src.composio_apps as composio_apps
import src.host_provides as host_provides
import src.app_permissions as app_permissions
import src.held_actions as held_actions
import src.video_calls as video_calls
import src.call_camera as call_camera
import src.themes as themes
import src.routines as routines
import src.thumbs_up as thumbs_up
import src.watches as watches
import src.session as sessions
import src.shell as shell
import src.discord_link as discord_link
import src.side_questions as side_questions
import src.steering as steering
import src.subagents as subagents
import src.undo as undo
import src.page_view as page_view
import src.telemetry as telemetry
import src.uploads as uploads
import src.wizard as wizard
from src.users import (
    STATIC_DIR, safe_username, user_dir, conv_files_dir,
    user_ping_path, list_users, user_exists, create_user,
    load_conversation, save_conversation, derive_title, spoken, ensure_conversation,
    activate_session, read_user_context, write_user_context, write_file_atomic,
)
from src.logging_setup import get_logger
import base64
import uuid
import hmac
import json
import zipfile
import io
import re
import struct
import time
import queue
import threading
import shutil
import subprocess
import functools
from datetime import datetime, timedelta

from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired

from dotenv import load_dotenv, dotenv_values
from urllib.parse import urlsplit, urlunsplit, parse_qsl, quote, urljoin
import requests
import os
import sys
load_dotenv()

logger = get_logger(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

app = Flask(__name__, static_folder=None)

# Persist the session-signing secret across restarts (in a gitignored local
# file) instead of regenerating a random one every run — otherwise every
# restart invalidates existing session cookies, logging everyone out and
# clearing their "current user / current chat" selection, which looks like
# data loss even though nothing on disk actually changed.
_secret_key = os.getenv("SECRET_KEY")
if not _secret_key:
    _secret_key_path = os.path.join(BASE_DIR, ".secret_key")
    try:
        if os.path.exists(_secret_key_path):
            with open(_secret_key_path, "r") as f:
                _secret_key = f.read().strip()
        if not _secret_key:
            _secret_key = os.urandom(24).hex()
            with open(_secret_key_path, "w") as f:
                f.write(_secret_key)
    except OSError as e:
        # Read-only filesystem, permissions issue, etc. — fall back to an
        # in-memory key rather than crashing the whole app at import time.
        print(f"[freeclaw] Warning: couldn't persist secret key to {_secret_key_path} ({e}); "
              f"sessions won't survive a restart. Set SECRET_KEY to fix this.")
        logger.exception("Couldn't persist secret key to %s", _secret_key_path)
        _secret_key = os.urandom(24).hex()
app.secret_key = _secret_key

# Refuse an oversized body while it is still on the wire. Without this Werkzeug
# spools the whole request to disk before a route ever runs, so the upload
# handler's own ceiling would be checked after the bytes had already landed —
# and nginx's client_max_body_size only covers requests that came through
# nginx, which a self-hosted install's do not.
app.config['MAX_CONTENT_LENGTH'] = uploads.max_bytes()


@app.errorhandler(413)
def _too_large(_e):
    mb = uploads.max_bytes() // (1024 * 1024)
    return jsonify({'error': f'That file is larger than the {mb}MB upload limit.'}), 413


# Nothing under static/ is ever meant to be executable — not an upload, not a
# file the agent wrote, not one restored from a backup. The mount options do
# the real enforcing on a hosted box (noexec,nosuid,nodev); this is what makes
# the promise true on a self-hosted one, and what corrects files written before
# any of this existed.
try:
    _fixed = uploads.harden_tree(STATIC_DIR)
    if _fixed:
        logger.warning("Removed execute/setuid bits from %d file(s) under %s",
                       _fixed, STATIC_DIR)
except OSError:
    logger.exception("Could not sweep %s for execute bits", STATIC_DIR)

# Signs short-lived tokens for /static/<path> links that get opened outside
# the logged-in browser session — e.g. a generated .ics handed to the iOS
# app's open_url tool, which launches Safari/Calendar in a separate process
# that doesn't carry our session cookie. The token authorizes only the exact
# file path it was signed for, and expires, so it can't be used to browse
# other users' files or stay valid indefinitely if a link leaks.
STATIC_TOKEN_MAX_AGE = 24 * 60 * 60  # 24 hours
_static_token_serializer = URLSafeTimedSerializer(_secret_key, salt="static-file-access")


def _make_static_token(rel_path):
    return _static_token_serializer.dumps(rel_path)


def _verify_static_token(rel_path, token):
    try:
        signed_path = _static_token_serializer.loads(token, max_age=STATIC_TOKEN_MAX_AGE)
    except (BadSignature, SignatureExpired):
        return False
    return signed_path == rel_path


agent.set_static_token_signer(_make_static_token)


def _log_and_error(e, message=None, status=500):
    """Log the full exception (with traceback) to logs/freeclaw.log, then
    build the short JSON error body the frontend actually sees — same
    shape every route already returned, just no longer throwing the real
    cause away. Call from inside the except block so exc_info is live."""
    logger.exception("Request failed: %s %s", request.method, request.path)
    return jsonify({'error': message or f'{type(e).__name__}: {e}'}), status


@app.errorhandler(Exception)
def _handle_uncaught(e):
    """Safety net for anything that escapes a route's own try/except (or a
    route with none) — logs the full traceback so a failure is never just
    a blank 500 with no record of what happened. Werkzeug's own routing
    exceptions (404, 405, ...) are real, intended responses, not bugs, so
    they pass through unchanged instead of being logged as errors."""
    if isinstance(e, HTTPException):
        return e
    logger.exception("Unhandled exception on %s %s", request.method, request.path)
    return jsonify({'error': 'Internal server error — see logs/freeclaw.log for details.'}), 500


# A handful of users may legitimately hit /chat at the same moment. The agent's
# "active conversation" now lives on a per-user Session (src/session.py) rather
# than in module globals, so those requests no longer contend for one lock:
# each turn takes its own conversation's lock, and two users run side by side.
#
# What still needs serialising is the conversation itself — a second turn must
# not start in a conversation whose first turn hasn't finished and been
# persisted — which is exactly the scope of Session.lock.
def _session_lock(name):
    """The lock serialising turns in `name`'s conversation."""
    return sessions.for_user(name).lock


# Global settings, on the other hand, are still global: the provider and MCP
# routes below do a read-modify-write of .env, and two of those interleaving
# would lose an entry. That's what this guards — config, never conversations.
config_lock = threading.Lock()

# NOTE: we deliberately do NOT call agent.reset() here at startup. reset()
# reads/creates a context.md inside whatever folder agent.static_dir
# currently points to — calling it before a user/chat has been selected
# would create a stray context.md directly in static/ instead of inside a
# user's files folder. The tool list gets initialized lazily, scoped
# correctly, the first time ensure_conversation() or activate_session()
# runs (both call set_static_dir before reset()).


def url_account():
    """The account this URL belongs to, when the host gives each one its own.

    A hosted FreeClaw is reachable at /<account>/ as well as the shared /u/,
    so that a subscriber's address looks like a FreeClaw of their own. nginx
    puts the name from the path into X-FC-Account; it is the only thing that
    can, because the instance's port refuses every connection that is not
    nginx's (deploy/tenant-firewall.sh). Validated all the same, since a header
    that decides which account a page belongs to should not also be trusted to
    be well-formed."""
    if not accounts.enabled():
        return None
    name = (request.headers.get("X-FC-Account") or "").strip().lower()
    return name if accounts.valid_account(name) else None


def account():
    """The account this session is signed in as, or None on a single-user
    install. Every user name a request names is resolved inside it."""
    return session.get("account") if accounts.enabled() else None


def logged_in():
    if session.get("authenticated") is not True:
        return False
    if not accounts.enabled():
        return True
    # An account deleted while its session was still alive stops being logged
    # in at its next request, rather than keeping a working session against
    # data that is no longer anybody's.
    name = session.get("account")
    if not name or not accounts.exists(name):
        return False
    # On a per-account address, a session belonging to somebody else is not a
    # session here: /alice/ shows alice's sign-in page even to a browser
    # already signed in as bob, which is what "a FreeClaw of your own" has to
    # mean for the illusion to be worth anything.
    here = url_account()
    return here is None or here == name


def stored_name(display):
    """A profile name as the request spells it -> the name it is stored under.

    On a single-user install that is just the validated name. With accounts on,
    it is namespaced into the caller's account, which is what stops a request
    naming somebody else's profile: there is no spelling of `user=` that
    resolves outside the account, because the account comes from the session
    and the name is built here rather than accepted from the wire."""
    if not accounts.enabled():
        return safe_username(display)
    acct = account()
    # Idempotent on purpose. Links, bookmarks and anything the UI once rendered
    # with the stored spelling come back as "<account>__<profile>", and
    # namespacing that a second time produces "<account>__<account>__<profile>"
    # — a name that exists for nobody, which is how a working page turns into
    # an empty one. Accepting a name that already belongs to this account is
    # not a hole: it still has to belong to them.
    name = (display or "").strip()
    if acct and name.startswith(f"{acct}{accounts.SEP}"):
        _, profile = accounts.split(name)
        return accounts.scoped(acct, profile)
    return accounts.scoped(acct, name)


def display_name(stored):
    """The stored name as the person should see it."""
    return accounts.split(stored)[1] if accounts.enabled() else stored


def subagent_public(stored):
    """subagents.info for `stored`, its parent named as the person sees it."""
    info = subagents.info(stored) if stored else None
    if not info:
        return None
    return {**info, 'parent': display_name(info['parent'])}


def may_use(stored):
    """Whether this session may address the stored user `stored`."""
    if not accounts.enabled():
        return True
    return accounts.owns(account(), stored or "")


def own_providers():
    """The provider list this session owns and may edit.

    On a hosted install that is the account's own file — never `.env`, which
    holds the plan's provider and is the host's, not any subscriber's."""
    acct = account()
    if acct:
        return account_config.providers_of(acct)
    return agent.read_providers()


def save_own_providers(providers):
    acct = account()
    if acct:
        account_config.save_providers(acct, providers)
    else:
        _write_env(agent.providers_to_env(providers))
    agent.forget_provider_capabilities()


def host_only():
    """A refusal when an account is driving an install-wide action, else None.

    Restarting, updating and the instance settings act on the whole install.
    On a shared one that is every other subscriber's agent too: a restart ends
    everyone's turn mid-sentence, and an update installs code on the host. A
    session belonging to an account is not the host, however legitimately it
    is signed in."""
    if account():
        return jsonify({'error': 'This action belongs to the host of this '
                                 'install, not to an account.'}), 403
    return None


def own_vision_provider():
    """This session's Settings → Vision Model selection."""
    acct = account()
    if acct:
        return account_config.vision_provider_of(acct)
    return _read_env().get('VISION_PROVIDER', '')


def save_own_vision_provider(name):
    acct = account()
    if acct:
        account_config.save_vision_provider(acct, name)
    else:
        _write_env({'VISION_PROVIDER': name})


def own_servers(user=None):
    acct = account()
    if acct:
        return mcp_client.read_servers(user) if user else \
            mcp_client._merge_builtins(account_config.servers_of(acct), user)
    return mcp_client.read_servers(user)


def save_own_servers(servers):
    acct = account()
    if acct:
        account_config.save_servers(acct, servers)
    else:
        _write_env(mcp_client.servers_to_env(servers))


def visible_users():
    """The profile names this session may see, as displayed."""
    names = list_users()
    if not accounts.enabled():
        return names
    return [profile for _, profile in accounts.profiles_of(account(), names)]


# Build the agent's tool list now (built-ins + any MCP servers configured in
# .env) so tools are ready even for the very first request against an existing
# conversation — which doesn't otherwise trigger agent.reset(). A flaky MCP
# server must never stop the app from booting.
# Sub-agents run beside the conversation that started them, as users of their
# own the homepage shows (src/subagents.py). Before the tool list below is
# built: the spawn tool's description depends on it.
agent.set_subagent_launcher(subagents.launch)
# Code the Developer app runs can use the agent's connected apps
# (src/workbench.py); the socket it goes through is served from here.
try:
    import src.workbench as workbench
    workbench.start()
except OSError:
    logger.exception("The workbench socket couldn't start; runs won't reach connected apps")

try:
    agent.refresh_tools()
except Exception as e:
    print(f"[freeclaw] Warning: couldn't load tools at startup ({e}).")
    logger.exception("Couldn't load tools at startup")


def current_user():
    name = session.get("current_user")
    if name and user_exists(name) and may_use(name):
        return name
    return None


def _reset_conversation(name):
    """Start `name`'s conversation over. Shared by the /reset route and the
    /reset slash-command so the two can't drift.

    Closes `name`'s browser too, so a fresh conversation doesn't carry on in
    whatever page the last one left open, and doesn't hold a Chromium nobody is
    using. Their saved logins are on disk and load again the next time the
    agent browses."""
    with _session_lock(name):
        activate_session(name)
        agent.reset()
        save_conversation(name, agent.get_messages(), title="New chat")
    _close_browsers(name)


def _close_browsers(name):
    """Stop `name`'s browser. Failures are logged: the conversation was reset
    either way."""
    try:
        mcp_client.release_user_browser(name)
    except Exception:
        logger.exception("Couldn't close %r's browser on reset", name)


def _has_title(name):
    """Whether this conversation already has a real (non-default) title —
    checked before a turn so only the first exchange derives one."""
    try:
        return load_conversation(name).get("title") not in (None, "", "New chat")
    except (OSError, json.JSONDecodeError):
        return False


# ── AUTH ROUTES ──────────────────────────────────────────────

@app.route('/login', methods=['GET', 'POST'])
def login():
    error = False
    if request.method == 'POST':
        # Read at request time (not cached at import) so a password changed in
        # Settings — which _write_env pushes into os.environ — takes effect on
        # the very next login without a restart.
        if accounts.enabled():
            # Per-account credentials: the password is the account's own and
            # the session carries who it belongs to. The install-wide
            # FC_PASSWORD is not accepted here at all.
            #
            # On a per-account address the account comes from the URL and the
            # form asks for a password only — and the submitted name, if any,
            # is ignored rather than trusted, so /alice/login cannot be used to
            # sign in as bob.
            asked = url_account() or (request.form.get('username') or '').strip()
            name = accounts.verify(asked, request.form.get('password') or '')
            if name:
                session.clear()          # nothing carries across a sign-in
                session.permanent = True
                session['authenticated'] = True
                session['account'] = name
                return redirect(url_for('index'))
            error = True
        elif request.form.get('password') == os.getenv("FC_PASSWORD"):
            session.permanent = True
            session['authenticated'] = True
            return redirect(url_for('index'))
        else:
            error = True
    return render_template('login.html', error=error,
                           accounts_mode=accounts.enabled(),
                           fixed_account=url_account())


@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))


# ── LANDING PAGE ─────────────────────────────────────────────

def _ensure_setup_wizard():
    """Give a brand-new hosted account its setup wizard, on the first page it
    loads.

    Here rather than in provisioning because building the wizard's opening
    conversation needs this process's imports and this account's environment;
    provisioning creates the account, and what lives inside it is created by
    the thing that knows how to create profiles.

    Only when the account has no profiles at all. Somebody who has deleted the
    wizard has said what they think of it, and an onboarding agent that grows
    back is a bug, not a feature.
    """
    if not accounts.enabled():
        return                        # a self-hosted FreeClaw ships its own
    acct = account()
    if not acct:
        return
    names = [stored for stored, _ in accounts.profiles_of(acct, list_users())]
    if names:
        return
    scoped = accounts.scoped(acct, wizard.WIZARD_NAME)
    if scoped:
        wizard.ensure(scoped, names)


_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})


@app.before_request
def _reject_cross_origin_writes():
    """Refuse a state-changing request that a different site sent.

    The session cookie is SameSite=Lax, so a cross-*site* POST does not carry
    it — but SameSite is scoped to the registrable domain, and a hosted install
    usually shares one with whatever else the operator runs. A page on a
    sibling subdomain is "same site" to the browser and its POST would arrive
    fully authenticated. This is the check that does not care about that
    distinction.

    A missing Origin is allowed deliberately: browsers always send one on a
    cross-origin write, while the internal callers that have no browser behind
    them — the Discord bridge, the setup wizard's tools, the /v1 API — send
    none at all.
    """
    if request.method in _SAFE_METHODS:
        return None
    origin = request.headers.get("Origin")
    if not origin:
        return None
    scheme = request.headers.get("X-Forwarded-Proto", request.scheme)
    if origin != f"{scheme}://{request.host}":
        logger.warning("Refused cross-origin %s %s from %s",
                       request.method, request.path, origin)
        return jsonify({'error': 'Cross-origin request refused.'}), 403
    return None


@app.route('/')
def index():
    if not logged_in():
        return redirect(url_for('login'))
    _ensure_setup_wizard()
    return render_template('index.html')


@app.route('/settings')
def settings_page():
    if not logged_in():
        return redirect(url_for('login'))
    # A hosted FreeClaw refuses shell commands and local MCP servers, so the
    # page must not offer either: a control that returns 400 or 403 whenever it
    # is used reads as a broken product, not as a policy.
    return render_template('settings.html',
                           shell_enabled=not shell.bash_disabled(),
                           stdio_enabled=not mcp_client.stdio_disabled())


@app.route('/appstore')
def appstore_page():
    if not logged_in():
        return redirect(url_for('login'))
    return render_template('appstore.html')


# ── USER / CONVERSATION API ──────────────────────────────────

@app.route('/api/users', methods=['GET'])
def api_list_users():
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    try:
        users = [{'name': name, 'subagent': subagent_public(stored_name(name)),
                  'person': _person_of(stored_name(name))}
                 for name in visible_users()]
        # The path is a debugging aid for someone running FreeClaw on their own
        # machine — "no users? here's the folder I'm looking in". A subscriber
        # on a hosted box can't act on it and shouldn't be shown the server's
        # filesystem layout, so it stops at the account boundary.
        payload = {'users': users}
        if not accounts.enabled():
            payload['static_dir'] = STATIC_DIR
        return jsonify(payload)
    except Exception as e:
        return _log_and_error(e)


@app.route('/api/users', methods=['POST'])
def api_create_user():
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    data = request.get_json(silent=True) or {}
    requested = str(data.get('name', '') or '').strip()
    # A naming policy, applied where names are handed out. Not in
    # accounts.valid_profile: that decides what can be *addressed*, and a
    # profile already created under one of these names must stay deletable.
    if accounts.split(requested)[1].lower() in accounts.RESERVED_PROFILES:
        return jsonify({'error': 'That name is reserved. Pick another.'}), 400
    name = stored_name(requested)
    # Who the agent is for: optional, and kept in its context.md (agent_names).
    person = str(data.get('person') or '').strip()[:60]
    if not name:
        return jsonify({'error': 'Invalid name. Use 1-40 letters, numbers, spaces, - or _.'}), 400
    if user_exists(name):
        return jsonify({'error': 'You already have an agent with that name.'}), 409
    # Against this account's own agents only (visible_users), by the name the
    # person sees.
    why = agent_names.clash(display_name(name), person,
                            [_person_of(stored_name(u)) for u in visible_users()])
    if why:
        return jsonify({'error': why}), 400
    try:
        create_user(name, person)
    except Exception as e:
        return _log_and_error(e)
    return jsonify({'name': display_name(name), 'person': person})


def _person_of(name):
    """The person agent `name` (stored) works for, from its context.md, or ""."""
    try:
        return agent_names.person_in(read_user_context(name)) if name else ''
    except Exception:
        return ''


@app.route('/api/users/<name>/rename', methods=['POST'])
def api_rename_user(name):
    """Give agent `name` a new name. Everything kept under the name moves with
    it: its folder (chats, memory, scheduled pings, approvals, which apps are
    on), its browser sign-ins, and the line in its context.md that tells it
    what it's called. Refused while it's mid-turn or has a sub-agent working,
    and for a sub-agent; a failed folder move changes nothing.

    Both names arrive as the person sees them and are resolved inside the
    account (stored_name) before any path is built from them."""
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    old = stored_name(name)
    if not old or not user_exists(old):
        return jsonify({'error': 'No such agent.'}), 404
    requested = str((request.get_json(silent=True) or {}).get('to', '') or '').strip()
    if accounts.split(requested)[1].lower() in accounts.RESERVED_PROFILES:
        return jsonify({'error': 'That name is reserved. Pick another.'}), 400
    new = stored_name(requested)
    if not new:
        return jsonify({'error': 'Invalid name. Use 1-40 letters, numbers, spaces, - or _.'}), 400
    if new == old:
        return jsonify({'name': display_name(new)})
    if user_exists(new):
        return jsonify({'error': 'You already have an agent with that name.'}), 409
    why = agent_names.clash(display_name(new), _person_of(old),
                            [_person_of(stored_name(u)) for u in visible_users()
                             if stored_name(u) != old])
    if why:
        return jsonify({'error': why}), 400
    if subagents.info(old):
        return jsonify({'error': "A sub-agent can't be renamed; it's deleted when it finishes."}), 409
    if subagents.children(old):
        return jsonify({'error': 'It has a sub-agent working for it. Try again once that is done.'}), 409
    lock = _session_lock(old)
    if not lock.acquire(blocking=False):
        return jsonify({'error': "It's in the middle of something. Try again when it's finished."}), 409
    note = ''
    try:
        try:
            mcp_client.release_user_browser(old)
        except Exception:
            logger.exception("Couldn't stop the browser of renamed user %r", old)
        try:
            os.rename(user_dir(old).rstrip(os.sep), user_dir(new).rstrip(os.sep))
        except OSError as e:
            return _log_and_error(e)
        # Browser sign-ins: kept under the new name, or cleared when the new
        # name isn't one browser_profiles keeps logins for, so they never pass
        # to a later agent of the old name.
        old_state, new_state = browser_profiles.state_path(old), browser_profiles.state_path(new)
        if old_state and os.path.isdir(os.path.dirname(old_state)):
            if new_state and not os.path.exists(os.path.dirname(new_state)):
                os.rename(os.path.dirname(old_state), os.path.dirname(new_state))
            else:
                shutil.rmtree(os.path.dirname(old_state), ignore_errors=True)
                note = ("Its browser sign-ins couldn't move to a name with spaces, so it will "
                        "need to sign in to websites again.")
        try:
            write_user_context(new, agent_names.renamed(read_user_context(new),
                                                        display_name(old), display_name(new)))
        except OSError:
            logger.exception("Couldn't tell %r its new name", new)
    finally:
        lock.release()
    sessions.discard(old)
    if session.get('current_user') == old:
        session['current_user'] = new
    return jsonify({'name': display_name(new), **({'note': note} if note else {})})


@app.route('/api/users/<name>', methods=['DELETE'])
def api_delete_user(name):
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    # `name` arrives from the URL, so it is resolved inside the account before
    # anything builds a directory path out of it — this route calls rmtree.
    name = stored_name(name)
    if not name or not user_exists(name):
        return jsonify({'error': 'No such user'}), 404
    if subagents.info(name):
        return jsonify({'error': "It's still working, and is deleted when it finishes. "
                                 "Open it and press Stop to end it now."}), 409
    with _session_lock(name):
        shutil.rmtree(user_dir(name), ignore_errors=True)
        _forget_browser(name)
        # Drop the in-memory conversation too, so a user recreated under the
        # same name starts clean instead of inheriting the deleted one's
        # messages from the registry.
        sessions.discard(name)
        # If the deleted user was active in this browser session, clear it
        # so we don't keep pointing at a now-missing conversation.
        if session.get('current_user') == name:
            session.pop('current_user', None)
    return jsonify({'ok': True})


def _forget_browser(name):
    """Everything browser-shaped a deleted user leaves behind.

    Their saved logins live in browser-profiles/, outside the user directory,
    so rmtree above doesn't reach them — and a user created later under the
    same name would have been signed straight into whatever this one was.
    And the agent's browser child, which holds them in memory."""
    try:
        mcp_client.release_user_browser(name)
    except Exception:
        logger.exception("Couldn't stop the browser of deleted user %r", name)
    path = browser_profiles.state_path(name)
    if path:
        shutil.rmtree(os.path.dirname(path), ignore_errors=True)


@app.route('/api/users/<name>/context', methods=['GET', 'PUT'])
def api_user_context(name):
    """Read or replace a user's context.md — the agent's long-term memory.

    The file is the agent's own to edit (add_context, edit_file), so this is
    for what those can't do: seeding a persona at setup, or showing someone
    their memory to edit outside a conversation. Without it the only way in is
    a file write, which is the one thing that ties a client to the machine
    FreeClaw runs on.

    A PUT takes effect on the conversation already running. The system message
    holds a snapshot of context.md taken at the last reset, so a write alone
    wouldn't be seen until the next one — the reason a client that wrote the
    file directly had to select the user and reset afterwards."""
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    name = stored_name(name)
    if not name or not user_exists(name):
        return jsonify({'error': 'No such user'}), 404
    if request.method == 'GET':
        return jsonify({'user': display_name(name), 'context': read_user_context(name)})
    data = request.get_json(silent=True) or {}
    content = data.get('context')
    if not isinstance(content, str):
        return jsonify({'error': "Send JSON with a 'context' string."}), 400
    try:
        with _session_lock(name):
            write_user_context(name, content)
            activate_session(name)
            if agent.refresh_context():
                save_conversation(name, agent.get_messages())
    except Exception as e:
        return _log_and_error(e)
    return jsonify({'ok': True, 'user': display_name(name)})


# ── HANDING A STORED FILE BACK ───────────────────────────────

# The only things served with their own Content-Type and shown in place. An
# <img> never executes what it is pointed at, whatever the bytes turn out to
# be, so this list is about what the file panel and the chat need to display —
# not about what we believe the file is.
INLINE_TYPES = {
    '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
    '.gif': 'image/gif', '.webp': 'image/webp', '.bmp': 'image/bmp',
    '.ico': 'image/x-icon', '.svg': 'image/svg+xml',
    # A <video> plays its bytes and runs nothing, the same as an <img>.
    '.mp4': 'video/mp4', '.m4v': 'video/mp4', '.webm': 'video/webm',
    '.mov': 'video/quicktime', '.ogv': 'video/ogg',
    # And an <audio> likewise.
    '.mp3': 'audio/mpeg', '.wav': 'audio/wav', '.m4a': 'audio/mp4', '.aac': 'audio/aac',
    '.ogg': 'audio/ogg', '.oga': 'audio/ogg', '.opus': 'audio/ogg', '.flac': 'audio/flac',
}


def send_user_file(root, rel):
    """Send a file out of an account's own folder, defused.

    A subscriber's files are served from the same origin as their FreeClaw. So
    a stored .html, .svg or .xhtml handed back as itself is a script running
    with that session's cookies — stored XSS, uploaded through the front door.
    nginx already sandboxes /<account>/static/ for exactly this reason, but the
    files API answers under the general prefix and got none of it, and a
    self-hosted install has no nginx in front of it at all. So the response
    carries its own defences:

      * `sandbox` puts anything that does get rendered into an opaque origin,
        where it can read nothing and speak for nobody.
      * `nosniff` stops a browser deciding for itself that our
        application/octet-stream was really HTML.
      * everything that is not a displayable image, video or audio is an
        attachment, so the browser saves it instead of running it.

    The download name is the stored one (a uuid). It is not the name the
    person originally chose — that is theirs to retype — but it also cannot
    carry a quote, a newline or a second extension into this header.
    """
    resp = send_from_directory(root, rel)
    ext = os.path.splitext(rel)[1].lower()
    inline = INLINE_TYPES.get(ext)
    if inline:
        resp.headers['Content-Type'] = inline
    else:
        resp.headers['Content-Type'] = 'application/octet-stream'
        name = os.path.basename(rel).replace('"', '')
        resp.headers['Content-Disposition'] = f'attachment; filename="{name}"'
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    resp.headers['Content-Security-Policy'] = "sandbox; default-src 'none'"
    resp.headers['X-Frame-Options'] = 'DENY'
    resp.headers['Cross-Origin-Resource-Policy'] = 'same-origin'
    return resp


# ── USER FILES API ───────────────────────────────────────────
# Everything FreeClaw keeps for one user lives in static/<user>/:
#
#     conversation.json   the conversation itself
#     files/              the agent's workspace — its memory (context.md), its
#                         schedule (ping.md), anything it created or was sent
#     history/            conversations archived by /reset, for search_history
#
# These routes put that folder in front of the person the agent works for, one
# folder at a time: list it, open a file, edit and save it, throw one away.
# Paths are relative to static/<user>/ and always use forward slashes, so the
# same name round-trips through a URL on any OS.

# Never deletable from the panel: the conversation, and the agent's memory and
# schedule — the last two being the pair agent._PROTECTED_FILES stops the model
# itself deleting. Order matters: it's the order they're pinned in a listing.
PROTECTED_FILES = ('conversation.json', 'files/context.md', 'files/ping.md')

# Shown but never saved from the panel. conversation.json is rewritten by every
# turn and a hand edit that broke its JSON would break the conversation, and an
# archive is a record of what was said — editing one would make search_history
# quote things nobody said. /reset and delete are the ways to change them.
HISTORY_DIR = 'history'
CONVERSATION_FILE = 'conversation.json'

# Folders pinned to the top of the root listing, in this order.
PINNED_DIRS = ('files', HISTORY_DIR)

# Extensions we serve as images rather than trying to show as text. Anything
# not here is classified by sniffing its bytes, so a .py, .csv, .json or a
# text file with no extension at all still opens in the editor.
IMAGE_EXTS = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.bmp', '.ico', '.svg'}
VIDEO_EXTS = {'.mp4', '.m4v', '.webm', '.mov', '.ogv'}
AUDIO_EXTS = {'.mp3', '.wav', '.m4a', '.aac', '.ogg', '.oga', '.opus', '.flac'}


def _is_readonly(rel):
    return rel == CONVERSATION_FILE or rel.startswith(HISTORY_DIR + '/')


def _user_root(name):
    """Absolute, symlink-resolved path of this user's folder. conv_files_dir()
    is called for its side effect: files/ always exists, so the panel's root
    listing never comes up without it."""
    conv_files_dir(name)
    return os.path.realpath(user_dir(name))


def _resolve_user_path(name, relpath):
    """Absolute path of `relpath` inside this user's folder — the folder
    itself for "" — or None if it points anywhere else.

    Both halves are resolved before comparing, so a symlink planted in the
    folder can't be followed out of it, and the comparison goes through
    normcase because Windows paths differ in case without differing."""
    relpath = relpath or ''
    if '\x00' in relpath:
        return None
    # Anything the listing hides is off limits by path too, not just unlisted.
    # The one that matters: static/<user>/.bash_approvals.json, the always-
    # allow rules, which sits in this folder and is managed only through the
    # approvals API — a hand edit here could quietly widen what bash may run.
    if any(_hidden_entry(part) for part in re.split(r'[\\/]', relpath) if part):
        return None
    if os.path.isabs(relpath) or relpath.startswith(('/', '\\')):
        return None
    root = _user_root(name)
    full = os.path.realpath(os.path.join(root, relpath))
    root_cmp, full_cmp = os.path.normcase(root), os.path.normcase(full)
    if full_cmp != root_cmp and not full_cmp.startswith(root_cmp + os.sep):
        return None
    return full


def _rel_to_user(name, path):
    """`path` as the panel names it: relative to the user's folder, forward
    slashes, "" for the folder itself."""
    rel = os.path.relpath(path, _user_root(name)).replace(os.sep, '/')
    return '' if rel == '.' else rel


def _file_kind(path):
    """'image', 'video', 'audio', 'text' or 'binary' — what the panel should
    do with this file.

    Extension decides images, videos and audio (we need a real decoder either
    way). For
    everything else the bytes decide: a file that's valid UTF-8 with no NULs
    in its first chunk is editable text, whatever it's called."""
    ext = os.path.splitext(path)[1].lower()
    if ext in IMAGE_EXTS:
        return 'image'
    if ext in VIDEO_EXTS:
        return 'video'
    if ext in AUDIO_EXTS:
        return 'audio'
    try:
        with open(path, 'rb') as f:
            chunk = f.read(8192)
    except OSError:
        return 'binary'
    if b'\x00' in chunk:
        return 'binary'
    try:
        chunk.decode('utf-8')
    except UnicodeDecodeError:
        # A multi-byte character can legitimately straddle the end of the
        # chunk, so a failure there doesn't mean the file isn't text — but
        # only when we stopped mid-file. A short file we read to the end has
        # no continuation to wait for, so its failure is the real thing.
        if len(chunk) < 8192:
            return 'binary'
        try:
            chunk[:-4].decode('utf-8')
        except UnicodeDecodeError:
            return 'binary'
    return 'text'


def _hidden_entry(fname):
    """Our own working files, which don't belong to the user and shouldn't be
    edited: the conversation lock sidecar and the ".tmp-"/".ctx-"/".edit-"/
    ".conv-" leftovers an interrupted atomic write leaves behind."""
    return fname.startswith('.') or fname.endswith(('.lock', '.tmp'))


def _history_label(fname):
    """"2026-09-30 15:16" for an archive named 2026-09-30_151600.json — when
    the conversation was reset — or None for anything named otherwise."""
    m = re.fullmatch(r'(\d{4}-\d{2}-\d{2})_(\d{2})(\d{2})\d{2}\.json', fname)
    return f"{m.group(1)} {m.group(2)}:{m.group(3)}" if m else None


def _list_user_dir(name, directory):
    """One folder of this user's, as the panel shows it: folders and files,
    pinned entries first, then folders, then files alphabetically — except
    history/, which lists newest first because that's the order anyone looks
    through past conversations in."""
    rel_dir = _rel_to_user(name, directory)
    entries = []
    for fname in os.listdir(directory):
        if _hidden_entry(fname):
            continue
        full = os.path.join(directory, fname)
        rel = f"{rel_dir}/{fname}" if rel_dir else fname
        try:
            stat = os.stat(full)
        except OSError:
            continue
        if os.path.isdir(full):
            try:
                count = sum(1 for f in os.listdir(full) if not _hidden_entry(f))
            except OSError:
                count = 0
            entries.append({'name': rel, 'type': 'dir', 'count': count,
                            'modified': stat.st_mtime, 'protected': True})
            continue
        entry = {
            'name': rel,
            'type': 'file',
            'kind': _file_kind(full),
            'size': stat.st_size,
            'modified': stat.st_mtime,
            'protected': rel in PROTECTED_FILES,
            'readonly': _is_readonly(rel),
        }
        if rel_dir == HISTORY_DIR:
            entry['label'] = _history_label(fname)
        entries.append(entry)

    pinned = {n: i for i, n in enumerate(PROTECTED_FILES + tuple(PINNED_DIRS))}
    if rel_dir == HISTORY_DIR:
        entries.sort(key=lambda e: e['name'].lower(), reverse=True)
    else:
        entries.sort(key=lambda e: (pinned.get(e['name'], len(pinned)),
                                    e['type'] != 'dir', e['name'].lower()))
    return {'dir': rel_dir, 'entries': entries}


def _files_user(name):
    """(name, error_response) for the file routes — exactly one is set.

    stored_name(), not safe_username(): the panel asks for the profile by the
    name it displays ("Work"), and with accounts on it is stored namespaced
    ("<account>__Work"). Validating the display name and looking *that* up
    found nothing, so the Files button answered 404 on every hosted install
    while working fine on a self-hosted one — the same bug shape as any other
    route that forgets this, and the reason every route resolves names in one
    place. It is also the ownership check: the account comes from the session
    and the name is built here, so there is no spelling of `name` that
    resolves into somebody else's profile.
    """
    if not logged_in():
        return None, (jsonify({'error': 'Unauthorized'}), 401)
    name = stored_name(name)
    if not name or not user_exists(name) or not may_use(name):
        return None, (jsonify({'error': 'No such user'}), 404)
    return name, None


@app.route('/api/users/<name>/export', methods=['GET'])
def api_export_user(name):
    """Download everything belonging to one profile, as a zip.

    The point of this is the promise on the hosted page: the agent is MIT
    licensed and the data is yours, so leaving has to be something you can
    actually do rather than something we say. That means the *whole* profile —
    the conversation, context.md, ping.md, uploads and the MCP choices — not
    the files folder the panel happens to show.

    Built in memory and streamed: a profile is capped at FC_ACCOUNT_QUOTA_MB
    (50MB on the hosted plan), so this cannot be asked to buffer more than
    that, and a temp file on the encrypted volume would outlive the request.
    """
    name, err = _files_user(name)
    if err:
        return err
    root = user_dir(name)
    buf = io.BytesIO()
    try:
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
            for folder, _dirs, filenames in os.walk(root):
                for filename in filenames:
                    full = os.path.join(folder, filename)
                    # Lock sidecars are runtime plumbing, not anyone's data.
                    if filename.endswith('.lock') or filename.endswith('.tmp'):
                        continue
                    if not os.path.isfile(full):
                        continue
                    zf.write(full, os.path.join(
                        display_name(name), os.path.relpath(full, root)))
    except OSError as e:
        return _log_and_error(e, message=f'Could not build the export: {e}')
    buf.seek(0)
    stamp = datetime.now().strftime('%Y-%m-%d')
    safe = re.sub(r'[^A-Za-z0-9_-]', '-', display_name(name)) or 'freeclaw'
    return Response(
        buf.getvalue(),
        mimetype='application/zip',
        headers={'Content-Disposition':
                 f'attachment; filename="freeclaw-{safe}-{stamp}.zip"'})


@app.route('/api/users/<name>/files', methods=['GET'])
def api_list_user_files(name):
    """One folder of this user's, as the panel shows it — ?dir=files for the
    agent's workspace, ?dir=history for archived conversations, nothing for
    the user's folder itself."""
    name, err = _files_user(name)
    if err:
        return err
    directory = _resolve_user_path(name, request.args.get('dir', ''))
    if directory is None:
        return jsonify({'error': 'Invalid folder'}), 400
    if not os.path.isdir(directory):
        return jsonify({'error': 'Folder not found'}), 404
    try:
        return jsonify({'user': name, **_list_user_dir(name, directory)})
    except Exception as e:
        return _log_and_error(e)


@app.route('/api/users/<name>/move', methods=['POST'])
def api_move_user_file(name):
    """Move a file or folder into another folder ({"from", "to_dir"}): what
    dragging a row onto a folder in the Files panel does. "" is the top.

    Not the pinned folders, the files the panel won't delete, or anything in
    or into the archive (read-only), and never on top of something that's
    already there."""
    name, err = _files_user(name)
    if err:
        return err
    data = request.get_json(silent=True) or {}
    src = _resolve_user_path(name, str(data.get('from') or ''))
    dest_dir = _resolve_user_path(name, str(data.get('to_dir') or ''))
    if src is None or dest_dir is None:
        return jsonify({'error': 'Invalid path'}), 400
    rel, dest_rel = _rel_to_user(name, src), _rel_to_user(name, dest_dir)
    if not rel or not os.path.exists(src):
        return jsonify({'error': 'Not found'}), 404
    if rel in PROTECTED_FILES or rel in PINNED_DIRS or _is_readonly(rel):
        return jsonify({'error': f"{rel} can't be moved."}), 403
    if dest_rel == HISTORY_DIR or dest_rel.startswith(HISTORY_DIR + '/'):
        return jsonify({'error': "The archive is read-only."}), 403
    if not os.path.isdir(dest_dir):
        return jsonify({'error': 'Drop it on a folder.'}), 400
    if dest_dir == src or dest_dir.startswith(src.rstrip(os.sep) + os.sep):
        return jsonify({'error': "A folder can't go inside itself."}), 400
    target = os.path.join(dest_dir, os.path.basename(src))
    if os.path.dirname(src) == dest_dir:
        return jsonify({'ok': True, 'name': rel})
    if os.path.exists(target):
        return jsonify({'error': f"There's already a {os.path.basename(src)} there."}), 409
    try:
        with _session_lock(name):
            os.rename(src, target)
    except Exception as e:
        return _log_and_error(e)
    return jsonify({'ok': True, 'name': _rel_to_user(name, target)})


@app.route('/api/users/<name>/page/<path:relpath>')
def api_user_page(name, relpath):
    """A web page of theirs, opened as one, in a tab of its own
    (src/page_view.py). Asks for the login, as the rest of their files do."""
    name, err = _files_user(name)
    if err:
        return err

    def read(rel):
        path = _resolve_user_path(name, rel)
        if path is None or not os.path.isfile(path) or os.path.getsize(path) > page_view.PAGE_MAX:
            return None
        with open(path, 'rb') as f:
            return f.read()
    data = read(relpath) if page_view.is_page(relpath) and relpath.startswith('files/') else None
    if data is None:
        return jsonify({'error': "There's no page here."}), 404
    text = page_view.with_parts(data.decode('utf-8', 'replace'), relpath, read)
    resp = Response(page_view.shell(name, relpath, text), mimetype='text/html')
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    resp.headers['X-Frame-Options'] = 'DENY'
    resp.headers['Cache-Control'] = 'no-store'
    resp.headers['Referrer-Policy'] = 'no-referrer'
    resp.headers['X-FC-Page'] = '1'
    return resp


@app.route('/api/users/<name>/files/<path:relpath>', methods=['GET', 'PUT', 'DELETE'])
def api_user_file(name, relpath):
    """Open, save or delete one file in this user's folder.

    GET returns the text of a text file as JSON; ?raw=1 (and anything that
    isn't text) sends the bytes instead, which is what an <img> needs. The
    read-only JSON files come back pretty-printed, because they're written as
    one long line and nobody can read a conversation that way.

    A PUT to files/context.md goes through write_user_context so the edit
    reaches the conversation that's already running — same as the context
    route."""
    name, err = _files_user(name)
    if err:
        return err
    path = _resolve_user_path(name, relpath)
    if path is None:
        return jsonify({'error': 'Invalid file name'}), 400
    # Take the name back off the resolved path rather than off the URL, so it
    # is spelled exactly as the listing spells it — which is what the
    # protected and read-only checks below are comparing against.
    rel = _rel_to_user(name, path)
    if not rel or os.path.isdir(path):
        return jsonify({'error': 'That is a folder, not a file.'}), 400

    if request.method == 'DELETE':
        if rel in PROTECTED_FILES:
            return jsonify({'error': f"{rel} can't be deleted."}), 403
        if not os.path.exists(path):
            return jsonify({'error': 'File not found'}), 404
        try:
            with _session_lock(name):
                os.remove(path)
        except Exception as e:
            return _log_and_error(e)
        return jsonify({'ok': True, 'name': rel})

    if not os.path.isfile(path):
        return jsonify({'error': 'File not found'}), 404

    if request.method == 'GET':
        kind = _file_kind(path)
        if kind != 'text' or request.args.get('raw'):
            return send_user_file(_user_root(name), rel)
        try:
            with open(path, 'r', encoding='utf-8', errors='replace') as f:
                content = f.read()
        except Exception as e:
            return _log_and_error(e)
        if _is_readonly(rel) and rel.endswith('.json'):
            try:
                content = json.dumps(json.loads(content), indent=2, ensure_ascii=False)
            except ValueError:
                pass  # show it as it is — a broken file is still worth seeing
        return jsonify({'user': name, 'name': rel, 'kind': kind, 'content': content,
                        'readonly': _is_readonly(rel)})

    # PUT
    if _is_readonly(rel):
        return jsonify({'error': f"{rel} is read-only."}), 403
    if _file_kind(path) != 'text':
        return jsonify({'error': "That file isn't text — it can't be edited here."}), 400
    data = request.get_json(silent=True) or {}
    content = data.get('content')
    if not isinstance(content, str):
        return jsonify({'error': "Send JSON with a 'content' string."}), 400
    try:
        with _session_lock(name):
            if rel == 'files/context.md':
                write_user_context(name, content)
                activate_session(name)
                if agent.refresh_context():
                    save_conversation(name, agent.get_messages())
            else:
                write_file_atomic(path, content)
    except Exception as e:
        return _log_and_error(e)
    return jsonify({'ok': True, 'name': rel})


# ── CONVERSATIONS API ────────────────────────────────────────
# The Conversations app: the one going on now and the ones /reset archived
# into history/, each of which can be picked up again (it becomes the current
# conversation, and the current one is archived in its place) or thrown away.
# Archives are read-only everywhere else; these are the only ways they change.

_ARCHIVE_ID = re.compile(r'\d{4}-\d{2}-\d{2}_\d{6}')
_PREVIEW_CHARS = 140
# (path, mtime, size) -> summary, so the list doesn't re-read every archive.
_archive_summaries = {}


def _message_text(m):
    content = m.get('content')
    if isinstance(content, str):
        return ' '.join(content.split())
    if isinstance(content, list):
        texts = [b.get('text') for b in content if isinstance(b, dict) and isinstance(b.get('text'), str)]
        return ' '.join(' '.join(texts).split()) or '[picture]'
    return ''


def _summary(messages, title=None):
    """Title, first and last thing the person said, and how many messages."""
    said = [_message_text(m) for m in messages if m.get('role') == 'user']
    said = [t for t in said if t]
    cut = lambda t: t if len(t) <= _PREVIEW_CHARS else t[:_PREVIEW_CHARS - 1].rstrip() + '…'  # noqa: E731
    first = cut(said[0]) if said else ''
    if not title or title == 'New chat':
        title = (cut(spoken(said[0])) if said else '')[:60] or 'Empty conversation'
    return {'title': title, 'first': first, 'last': cut(said[-1]) if said else '',
            'messages': sum(1 for m in messages if m.get('role') in ('user', 'assistant')
                            and (m.get('role') == 'user' or m.get('content')))}


def _archive_path(name, conv_id):
    if not conv_id or not _ARCHIVE_ID.fullmatch(conv_id):
        return None
    return os.path.join(_user_root(name), HISTORY_DIR, conv_id + '.json')


def _archive_summary(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (path, st.st_mtime, st.st_size)
    if key not in _archive_summaries:
        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, ValueError):
            return None
        if len(_archive_summaries) > 500:
            _archive_summaries.clear()
        _archive_summaries[key] = {**_summary(data.get('messages') or [], data.get('title')),
                                   'archived_at': data.get('archived_at')}
    return {**_archive_summaries[key], 'size': st.st_size}


@app.route('/api/users/<name>/conversations', methods=['GET'])
def api_conversations(name):
    """The conversation going on now, then the archived ones, newest first."""
    name, err = _files_user(name)
    if err:
        return err
    try:
        ensure_conversation(name)
        data = load_conversation(name)
    except Exception as e:
        return _log_and_error(e)
    current = {**_summary(data.get('messages') or [], data.get('title')),
               'updated_at': data.get('updated_at'),
               'live': live_turns.current(name) is not None}
    past = []
    folder = os.path.join(_user_root(name), HISTORY_DIR)
    try:
        names = sorted((f for f in os.listdir(folder) if _ARCHIVE_ID.fullmatch(f[:-5] or '')
                        and f.endswith('.json')), reverse=True)
    except OSError:
        names = []
    for fname in names:
        summary = _archive_summary(os.path.join(folder, fname))
        if summary:
            past.append({'id': fname[:-5], 'label': _history_label(fname), **summary})
    return jsonify({'user': name, 'current': current, 'past': past})


@app.route('/api/users/<name>/conversations/<conv_id>', methods=['DELETE'])
def api_delete_conversation(name, conv_id):
    """Throw away one archived conversation."""
    name, err = _files_user(name)
    if err:
        return err
    path = _archive_path(name, conv_id)
    if path is None:
        return jsonify({'error': 'No such conversation'}), 400
    if not os.path.isfile(path):
        return jsonify({'error': 'That conversation is already gone.'}), 404
    try:
        with _session_lock(name):
            os.remove(path)
    except Exception as e:
        return _log_and_error(e)
    return jsonify({'ok': True, 'id': conv_id})


@app.route('/api/users/<name>/conversations/<conv_id>/continue', methods=['POST'])
def api_continue_conversation(name, conv_id):
    """Make an archived conversation the current one again. The current one is
    archived first, as a reset would; the system message is built fresh, so
    the picked-up conversation sees today's instructions and memory."""
    name, err = _files_user(name)
    if err:
        return err
    path = _archive_path(name, conv_id)
    if path is None:
        return jsonify({'error': 'No such conversation'}), 400
    if live_turns.current(name) is not None:
        return jsonify({'error': "The agent is in the middle of something. Try again when it's done."}), 409
    try:
        with open(path, 'r', encoding='utf-8') as f:
            archived = json.load(f)
    except FileNotFoundError:
        return jsonify({'error': 'That conversation is gone.'}), 404
    except (OSError, ValueError) as e:
        return _log_and_error(e)
    messages = [m for m in archived.get('messages') or [] if isinstance(m, dict) and m.get('role') != 'system']
    title = _summary(messages, archived.get('title'))['title']
    try:
        with _session_lock(name):
            activate_session(name)
            agent.reset()
            agent.set_messages(agent.get_messages()[:1] + messages)
            updated_at = save_conversation(name, agent.get_messages(), title=title)
            os.remove(path)
    except Exception as e:
        return _log_and_error(e)
    _close_browsers(name)
    return jsonify({'ok': True, 'title': title, 'updated_at': updated_at})


@app.route('/api/conversation', methods=['GET'])
def api_get_conversation():
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    name = current_user()
    if not name:
        return jsonify({'error': 'No active conversation'}), 400
    ensure_conversation(name)
    data = load_conversation(name)
    return jsonify({
        'user': display_name(name),
        # Who the agent works for, for the greeting: never the agent's own name.
        'person': _person_of(name),
        'title': data.get('title'),
        'messages': data.get('messages', []),
        'updated_at': data.get('updated_at')
    })


@app.route('/api/conversation/meta', methods=['GET'])
def api_get_conversation_meta():
    """Cheap poll target: just the conversation's updated_at, not the full
    message history. The chat page polls this every few seconds so a ping
    delivered in the background (see PING SCHEDULER below) shows up without
    a manual page refresh — only fetching /api/conversation in full once
    this value actually changes."""
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    name = current_user()
    if not name:
        return jsonify({'error': 'No active conversation'}), 400
    ensure_conversation(name)
    data = load_conversation(name)
    # A turn under way that this page may not have started (a phone call,
    # another device, a ping): the page follows it at /api/turn/live.
    return jsonify({'updated_at': data.get('updated_at'),
                    'live': live_turns.current(name) is not None,
                    'subagent': subagent_public(name)})


@app.route('/api/turn/live', methods=['GET'])
def api_turn_live():
    """Follow the turn this user's agent is working on, wherever it was
    started, as the same events /chat streams: first a live_start with the
    message that started it and where from, then what's happened so far, then
    each event as it happens, then live_end once the turn is over and saved.
    204 when nothing is running."""
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    name = current_user()
    turn = live_turns.current(name) if name else None
    if turn is None:
        return ('', 204)
    # A page that shows approval cards says so, and the turn can ask it from
    # here on, whoever started it.
    sess = sessions.existing(name) if request.args.get('answers') == '1' else None

    def relay():
        if sess is not None:
            approvals.attend(sess)
        try:
            so_far, seen = turn.snapshot()
            yield f"data: {json.dumps(turn.start_event())}\n\n"
            for event in so_far:
                yield f"data: {json.dumps(event)}\n\n"
            for event in turn.follow(seen):
                # A comment line on quiet stretches: keeps proxies from closing
                # the stream, and finds out a watcher who left.
                yield ": keep-alive\n\n" if event is None else f"data: {json.dumps(event)}\n\n"
            yield f"data: {json.dumps({'type': 'live_end'})}\n\n"
        finally:
            if sess is not None:
                approvals.leave(sess, name, lambda: live_turns.current(name) is turn)

    return Response(relay(), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


# ── CHAT ENTRY POINT ─────────────────────────────────────────

@app.route('/chat', methods=['GET'])
def open_chat():
    """ip:6767/chat?user=Elliot — selects which user's (single) conversation
    subsequent requests in this browser session talk to, then serves the
    chat UI."""
    if not logged_in():
        return redirect(url_for('login'))

    name = stored_name(request.args.get('user', ''))

    if name and user_exists(name) and may_use(name):
        session['current_user'] = name
    elif not current_user():
        return redirect(url_for('index'))

    return render_template('chat.html', developer=not dev_server.disabled())


# How long the /chat stream stays quiet before a keep-alive goes out. A turn
# can say nothing for minutes (a slow tool, a page loading, an approval card
# waiting on the person), and a proxy in front of FreeClaw drops a response
# that has been silent too long: Cloudflare after 100 seconds, nginx after its
# proxy_read_timeout. The page then showed "Connection error" for a turn that
# was still running, and the hang-up refused the approval it was waiting on.
_CHAT_KEEPALIVE = 15.0


@app.route('/chat', methods=['POST'])
def chat():
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401

    name = current_user()
    if not name:
        return jsonify({'error': 'No active conversation selected'}), 400

    data = request.get_json(silent=True)
    user_input = str((data.get('message') if isinstance(data, dict) else None) or '').strip()
    if not user_input:
        return jsonify({'error': 'Empty message'}), 400
    helping = subagents.info(name)
    if helping:
        return jsonify({'error': f"This is a sub-agent working for {helping['parent']}, and it "
                                 f"takes no messages. Talk to {helping['parent']} instead."}), 409

    # A 👍 on something ready to send approves sending it (src/thumbs_up.py).
    thumbs_up.heard(name, user_input, data.get('answer'))

    # An emoji reaction is kept for the next message, not answered: the stream
    # is just its end. Unless it's the `answer` to a reply that ended with an
    # offer ("Want me to…?"): then it's a message like any other.
    if steering.is_reaction(user_input) and data.get('answer') is not True:
        _keep_reaction(name, user_input)
        data = load_conversation(name)
        done = {'type': 'done', 'conversation': data.get('messages', []), 'updated_at': data.get('updated_at')}
        return Response(f"data: {json.dumps(done)}\n\n", mimetype='text/event-stream',
                        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})

    # Slash-commands stay as quick, plain JSON responses — no need to stream these.
    if user_input.lower() == '/reset':
        _reset_conversation(name)
        return jsonify({'response': 'Agent reset successfully'})
    elif user_input.lower() == '/startapi':
        _set_api_enabled(True)
        return jsonify({'response': 'API enabled. Use your FreeClaw password as the Bearer token at /v1/chat/completions'})
    elif user_input.lower() == '/stopapi':
        _set_api_enabled(False)
        return jsonify({'response': 'API disabled'})

    # The turn runs on a thread of its own, and this request only relays its
    # events. A dropped connection — a tab closed, a phone that lost signal or
    # timed out mid-turn — used to close the generator the turn ran in, ending
    # it wherever it had got to and skipping the save: an agent halfway
    # through "remove this from my cart and add that" removed the one, never
    # added the other, and left no trace of either in the conversation. Now
    # the relay stops and the turn finishes on its own, saving as always. The
    # Stop button (/api/stop) is still how a turn is ended on purpose.
    events = queue.Queue()
    finished = object()

    def run_turn():
        # This user's conversation only — another user's turn runs alongside
        # it rather than queueing behind it.
        with _session_lock(name):
            # One try/except around the whole turn (not just agent_stream)
            # so a failure in activate_session() or the title check — not
            # just in the agent loop itself — still gets logged and turned
            # into a proper SSE error event instead of a silently broken
            # stream.
            session_active = False
            try:
                # interactive=True: there's a browser on the other end of this
                # stream that can answer a bash approval prompt (see
                # /api/approval below) — until it hangs up (relay, below).
                sess = activate_session(name, interactive=True)
                session_active = True
                # The Terra button: this message was sent with it on (src/premium.py).
                setattr(sess, premium.WANT_ATTR, bool(isinstance(data, dict) and data.get('premium')))
                # Arm the Stop button for this turn. Clears any stop left over
                # from the previous one, so a press that raced the end of its
                # own turn can't kill this one.
                cancellation.begin_turn(sess)
                # Messages typed while it works are taken mid-turn (/api/steer).
                steering.start(sess)
                had_title = _has_title(name)
                # Published for any other page watching (live_turns): this
                # chat open on another device, or the web chat while someone
                # talks to the agent on a phone call.
                with live_turns.turn(name, user_input,
                                     live_turns.source_of(user_input, "chat")) as live:
                    for event in live.watch(agent.agent_stream(user_input=user_input)):
                        events.put(event)
                    # Sent too late for the turn to pick up (as it was ending,
                    # or after a Stop): answered now, as the next message,
                    # before anything else can take the conversation.
                    while True:
                        late = steering.close(sess)
                        if not late:
                            break
                        cancellation.begin_turn(sess)
                        for item in late:
                            note = {'type': 'steer', 'text': item['text'], 'late': True}
                            live.publish(note)
                            events.put(note)
                        for event in live.watch(agent.agent_stream(user_input=steering.joined(late))):
                            events.put(event)
                    messages = agent.get_messages()
                    title = None if had_title else derive_title(messages)
                    updated_at = save_conversation(name, messages, title=title)
                # Hand back the stamp we just wrote so the page can retire its
                # own turn without the ping poller then seeing updated_at move
                # and re-fetching/re-rendering the whole thread a few seconds
                # later.
                events.put({'type': 'done', 'conversation': messages, 'updated_at': updated_at})
            except Exception as e:
                logger.exception("Chat request failed for user=%s", name)
                # A turn that blew up mid-flight may have left an approval
                # prompt on screen with nothing behind it; release any waiter
                # instead of letting it sit out the full timeout. Scoped to
                # this user, so another user's prompt isn't refused by a
                # failure in a conversation that has nothing to do with it.
                approvals.abandon_all(name)
                if session_active:
                    # agent_stream can append several messages (e.g. a
                    # completed tool call) before failing on a later step —
                    # without this, the next turn reloads the pre-turn
                    # conversation from disk and that work silently
                    # vanishes. Only safe once activate_session() has
                    # actually run: before that, agent.get_messages()
                    # could still be a *different* user's leftover state.
                    try:
                        steering.keep_reactions(sessions.for_user(name))
                        save_conversation(name, agent.get_messages())
                    except Exception:
                        logger.exception("Also failed to save partial conversation for user=%s", name)
                events.put({'type': 'error', 'error': str(e)})
            finally:
                # Finished, failed or stopped — either way the flag must not
                # outlive the turn that owns it.
                cancellation.end_turn(sessions.for_user(name))
                left = steering.shut(sessions.for_user(name))
                if left:
                    logger.warning("Turn for user=%s ended with %d message(s) sent mid-turn unanswered",
                                   name, len(left))
                    events.put({'type': 'steer_dropped', 'texts': [i['text'] for i in left]})
                events.put(finished)

    # In the app context, as the turn ran before: anything in it that reaches
    # for current_app still finds this app. It needs nothing from the request.
    app_context = app.app_context()

    def run_turn_in_app():
        with app_context:
            run_turn()

    turn_thread = threading.Thread(target=run_turn_in_app, name=f"turn:{name}", daemon=True)
    turn_thread.start()

    watched = sessions.for_user(name)

    def relay():
        ended = False
        approvals.attend(watched)
        try:
            while True:
                try:
                    event = events.get(timeout=_CHAT_KEEPALIVE)
                except queue.Empty:
                    # A comment line, which every reader of this stream skips.
                    yield ": keep-alive\n\n"
                    continue
                if event is finished:
                    ended = True
                    return
                yield f"data: {json.dumps(event)}\n\n"
        except GeneratorExit:
            # The client hung up. The turn carries on and saves itself. Unless
            # a page joins it again (/api/turn/live), nobody can answer an
            # approval prompt, so any waiting one is refused and later ones
            # are refused at once rather than each sitting out the full
            # timeout, as for a scheduled ping.
            logger.info("Client left mid-turn for user=%s; the turn carries on", name)
            raise
        finally:
            approvals.leave(watched, name, None if ended else turn_thread.is_alive)

    return Response(
        relay(),
        mimetype='text/event-stream',
        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'}
    )


def _keep_reaction(name, text):
    """Put an emoji reaction in `name`'s conversation, for the agent to read
    with the next message (src/steering.py). Returns the conversation's
    updated_at (before, after), or None when a running turn has it: that turn
    saves it as it ends."""
    if steering.add(sessions.existing(name), text, 'chat'):
        return None

    def save():
        data = load_conversation(name)
        messages = data.get('messages') or []
        messages.append(steering.as_message({'text': text, 'ts': time.strftime('%Y-%m-%d %H:%M')}))
        return data.get('updated_at'), save_conversation(name, messages)

    lock = _session_lock(name)
    if lock.acquire(timeout=1.5):
        try:
            return save()
        finally:
            lock.release()

    # A turn that takes no messages (a scheduled task's): once it's done.
    def wait():
        with lock:
            try:
                save()
            except Exception:
                logger.exception("Couldn't keep a reaction for user=%s", name)
    threading.Thread(target=wait, name=f"reaction:{name}", daemon=True).start()
    return None


@app.route('/api/react', methods=['POST'])
def api_react():
    """An emoji reaction to a message (Flask/templates/_reactions.html). Any
    time, also while the agent works; it's never answered on its own."""
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    name = current_user()
    if not name or not user_exists(name):
        return jsonify({'error': 'No active conversation'}), 400
    if subagents.info(name):
        return jsonify({'error': "This is a sub-agent, and it takes no messages."}), 409
    data = request.get_json(silent=True)
    text = str((data.get('message') if isinstance(data, dict) else None) or '').strip()
    if len(text) > 400 or not steering.is_reaction(text):
        return jsonify({'error': 'Not a reaction'}), 400
    stamps = _keep_reaction(name, text)
    return jsonify({'ok': True, **({'before': stamps[0], 'updated_at': stamps[1]} if stamps else {})})


@app.route('/api/steer', methods=['POST'])
def api_steer():
    """A message typed while this user's turn is running (src/steering.py).
    The turn reads it at its next step. 409 when no turn is taking messages
    (it finished as this was sent): the page sends it to /chat instead.

    Doesn't take the conversation's lock, like /api/stop: the turn holds it."""
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    name = current_user()
    if not name:
        return jsonify({'error': 'No active conversation'}), 400
    data = request.get_json(silent=True)
    text = str((data.get('message') if isinstance(data, dict) else None) or '').strip()
    if not text:
        return jsonify({'error': 'Empty message'}), 400
    if not steering.add(sessions.existing(name), text, 'chat'):
        return jsonify({'error': 'No turn is running.', 'idle': True}), 409
    return jsonify({'ok': True})


@app.route('/api/btw', methods=['POST'])
def api_btw():
    """A side question (src/side_questions.py): answered from the
    conversation and memory with no tools, and never saved into the
    conversation. Works while a turn runs, without disturbing it."""
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    name = current_user()
    if not name:
        return jsonify({'error': 'No active conversation'}), 400
    data = request.get_json(silent=True)
    question = str((data.get('question') if isinstance(data, dict) else None) or '').strip()
    if side_questions.is_side_question(question):
        question = side_questions.question_of(question)
    if not question:
        return jsonify({'error': 'Ask something after /btw.'}), 400
    live = sessions.existing(name)
    if live is not None and live.messages:
        messages = list(live.messages)
    else:
        try:
            messages = load_conversation(name).get('messages') or []
        except (OSError, ValueError):
            messages = []
    static_dir = os.path.join(conv_files_dir(name), '')
    out = side_questions.answer(name, question, messages, static_dir, name.split('__')[-1])
    return jsonify(out), (200 if 'answer' in out else 502)


@app.route('/api/stop', methods=['POST'])
def api_stop():
    """Ask this user's in-flight turn to wind down.

    Like /api/approval below, this deliberately does NOT take the conversation's
    lock: the turn being stopped is holding it, so waiting for it here would
    deadlock the two against each other. Setting a flag the generator polls is
    the whole mechanism.

    The Session has to be named rather than inferred — this request runs on a
    different thread from the turn, so it has no binding of its own to read.
    That also keeps Stop pointed at the presser's own conversation instead of
    whichever turn happens to be running.

    Any pending bash approval is abandoned too — a turn blocked on a prompt is
    exactly the case where Stop is most wanted, and it can't reach a
    cancellation checkpoint while it sits in approvals.wait()."""
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    name = current_user()
    if not name:
        return jsonify({'error': 'No active conversation'}), 400
    sess = sessions.existing(name)
    if sess is None or not cancellation.request_stop(sess):
        # 409 rather than 400, matching /api/approval: the request was fine,
        # there just isn't a turn to stop (it finished as the click landed).
        return jsonify({'error': 'No turn is currently running.'}), 409
    approvals.abandon_all(name)
    return jsonify({'ok': True})


# ── BASH APPROVALS ───────────────────────────────────────────
#
# When a command isn't covered by a saved rule, the agent turn emits an
# `approval_request` SSE event and blocks; the browser shows the command and
# posts the answer back here. These routes deliberately do NOT take the
# conversation's lock — the turn that's waiting is holding it. That's the whole
# mechanism: a blocked generator on one thread, released by a request on
# another. Prompts are keyed by request id, which is already unique per prompt,
# so this keeps working unchanged now that several turns can be waiting at once.

@app.route('/api/approval', methods=['POST'])
def api_resolve_approval():
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    data = request.get_json(silent=True) or {}
    request_id = str(data.get('id', '')).strip()
    decision = str(data.get('decision', '')).strip()
    if not request_id:
        return jsonify({'error': "Body must include 'id'."}), 400
    if decision not in approvals.DECISIONS:
        return jsonify({'error': f"decision must be one of: {', '.join(approvals.DECISIONS)}."}), 400
    feedback = data.get('feedback')
    ok, error = approvals.resolve(request_id, decision,
                                  feedback if isinstance(feedback, str) else None)
    if not ok:
        # 409, not 400: the request was well-formed, the prompt just isn't
        # waiting any more (answered already, or timed out).
        return jsonify({'error': error}), 409
    return jsonify({'ok': True})


@app.route('/api/undo', methods=['GET'])
def api_undo_list():
    """The turns whose file changes can be undone, newest first (src/undo.py)."""
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    name = current_user()
    if not name:
        return jsonify({'error': 'No active user selected'}), 400
    return jsonify({'turns': [{'id': r['id'], 'at': r.get('at'), 'label': r.get('label') or '',
                               'files': sorted(r['files'])[:50], 'count': len(r['files'])}
                              for r in undo.records(user_dir(name))]})


@app.route('/api/undo', methods=['POST'])
def api_undo():
    """Put the files back as they were before turn `id` (and every turn after
    it), and tell the agent in its conversation. Not while it's working."""
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    name = current_user()
    if not name:
        return jsonify({'error': 'No active user selected'}), 400
    turn_id = str((request.get_json(silent=True) or {}).get('id') or '').strip()
    label = next((r.get('label') or '' for r in undo.records(user_dir(name)) if r['id'] == turn_id), '')
    lock = _session_lock(name)
    if not lock.acquire(blocking=False):
        return jsonify({'error': "It's in the middle of something. Try again when it's finished."}), 409
    try:
        try:
            restored, deleted, failed = undo.undo(user_dir(name), conv_files_dir(name), turn_id)
        except ValueError as e:
            return jsonify({'error': str(e)}), 409
        sess = sessions.for_user(name)
        with sessions.use(sess):
            activate_session(name)
            messages = agent.get_messages()
            messages.append({'role': 'user', 'content': undo.note(restored, deleted, failed, label),
                             'auto_kind': 'undo',
                             'ts': datetime.now().strftime(agent.PING_TIME_FORMAT)})
            save_conversation(name, messages)
    finally:
        lock.release()
    return jsonify({'restored': restored, 'deleted': deleted, 'failed': failed})


@app.route('/api/bash-approvals', methods=['GET'])
def api_list_bash_approvals():
    """The always-allow rules saved for the session's current user."""
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    name = current_user()
    if not name:
        return jsonify({'error': 'No active user selected'}), 400
    return jsonify({'user': display_name(name), **approvals.list_rules(name)})


@app.route('/api/bash-approvals', methods=['DELETE'])
def api_delete_bash_approval():
    """Revoke one saved rule, or all of them with {"all": true}. Anything
    revoked here goes back to prompting on the next attempt."""
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    name = current_user()
    if not name:
        return jsonify({'error': 'No active user selected'}), 400
    data = request.get_json(silent=True) or {}
    if data.get('all'):
        approvals.clear_rules(name)
    else:
        kind = str(data.get('kind', '')).strip()
        value = data.get('value')
        if kind not in ('exact', 'programs') or not isinstance(value, str):
            return jsonify({'error': "Body must include kind ('exact' or 'programs') and value, "
                                     "or {\"all\": true}."}), 400
        if not approvals.remove_rule(name, kind, value):
            return jsonify({'error': 'No such rule'}), 404
    return jsonify({'ok': True, **approvals.list_rules(name)})


# ── BROWSER ──────────────────────────────────────────────────
#
# The agent's own browser, shown live in the Browser app (src/browser_live.py),
# for the person to watch and to take over. It exists in the person's hands
# because the agent's browser starts signed out of everything, so any site
# behind a login is a wall — and a login form, or a CAPTCHA, is the one thing
# the agent must never fill in itself. So they take control, sign in or solve
# it, and hand it back: the agent carries on in the same browser, and the
# logins are written per FreeClaw user (src/browser_profiles.py) for its next
# one. It renders as a stream of frames and forwards clicks and keystrokes
# back, behind the same login as everything else.
#
# One browser, not two: there used to be a separate sign-in browser beside the
# agent's, which then had to copy its cookies across and hope the site took it
# for the same visitor. The agent's browser runs headful (src/browser_server.py)
# so the sign-in pages that refuse a headless one accept it.
#
# The user is named in the request (?user=… / "user" in the body) rather than
# taken from the session's current chat: this is a window onto one user's
# browsing, and which chat happens to be open is a different question. That's
# no wider a door than FreeClaw already has — every named user sits behind the
# single FC_PASSWORD, and /chat?name=… switches between them the same way — but
# every route still requires logged_in(), and there is deliberately no
# token-based escape hatch like serve_static's: a frame of this browser may
# have someone's inbox in it, and a saved session is a live credential.

# Schemes the browser will open. Anything else — file://, chrome://,
# view-source: — turns a window meant for websites into a reader for the
# server's own filesystem, rendered back over HTTP as a screenshot.
_BROWSER_SCHEMES = ('http://', 'https://')

# What the address bar does with something that isn't an address, as Chrome's
# does: search for it.
_BROWSER_SEARCH = 'https://www.google.com/search?q='
_IPV4_RE = re.compile(r'^\d{1,3}(\.\d{1,3}){3}$')


def _browser_address(text):
    """What typing `text` into the browser's address bar should open.

    Prefixing https:// to anything without a scheme turned "google" into
    https://google/, which can't resolve — and as the address a session starts
    with, that failed the whole session. So: an explicit scheme is kept as
    typed (the caller still checks it); something shaped like a host —
    a dot in it, localhost, an IP — is an address; anything else, and anything
    with a space in it, is a search. localhost and bare IPs get http://, since
    that is what a dev server or a router on the user's own network speaks."""
    text = (text or '').strip()
    if not text or '://' in text:
        return text
    # A space, or an email address, which Chrome also searches for rather than
    # opening as user@host.
    if any(c.isspace() for c in text) or ('@' in text and '/' not in text):
        return _BROWSER_SEARCH + quote(text, safe='')
    host = re.split(r'[/?#]', text, 1)[0].rsplit('@', 1)[-1]
    hostname = host.rsplit(':', 1)[0] if host.count(':') == 1 else host
    if hostname.lower() == 'localhost' or _IPV4_RE.match(hostname):
        return 'http://' + text
    if '.' in hostname.strip('.'):
        return 'https://' + text
    return _BROWSER_SEARCH + quote(text, safe='')


def _requested_user():
    """The FreeClaw user this request is about, from the query string or the
    JSON body. Validated against the real user list — the name becomes a path
    under browser-profiles/, and it decides whose cookies are handed out."""
    name = (request.args.get('user') or '').strip()
    if not name and request.method in ('POST', 'DELETE'):
        name = str((request.get_json(silent=True) or {}).get('user', '')).strip()
    if not name:
        return name
    # Resolved inside the caller's account, so a request cannot name a profile
    # that isn't theirs: stored_name() returns None rather than a name when the
    # spelling is unacceptable, and every caller treats that as "no user".
    return stored_name(name) or ""


def _takeover_user():
    """(user, error_response) — the user, or the 400 to return instead."""
    name = _requested_user()
    if not name:
        return None, (jsonify({'error': "Name a user: /browser?user=…"}), 400)
    if not user_exists(name):
        return None, (jsonify({'error': f"No FreeClaw user called {name!r}."}), 404)
    return name, None


@app.route('/browser')
def browser_page():
    if not logged_in():
        return redirect(url_for('login'))
    name = _requested_user()
    # No user named: send them to the one whose chat is open rather than making
    # them pick again, and fall back to a picker when there isn't one.
    # The rest of the query rides along: a sign-in button from the chat carries
    # the address to open (?url=…) and where to go back to (?from=chat).
    if not name:
        fallback = current_user()
        if fallback:
            # The display name, not the stored one: the URL a person sees, and
            # bookmarks, should say "Home" rather than "alice__Home".
            return redirect(url_for('browser_page', **{**request.args.to_dict(),
                                                       'user': display_name(fallback)}))
    valid = bool(name) and user_exists(name)
    return render_template(
        'browser.html',
        # Displayed, and announced to the chat tab — which knows the profile
        # by its display name. API calls re-scope it (stored_name is
        # idempotent), so either spelling reaches the same profile.
        user=display_name(name) if valid else None,
        unknown=name if (name and not valid) else None,
        users=visible_users(),
    )


@app.route('/api/browser/agent/open', methods=['POST'])
def api_browser_agent_open():
    """Open the agent's browser at an address, starting it if it isn't running:
    the Browser app's address bar with no browser open, and the chat's sign-in
    and CAPTCHA buttons. Through mcp_client like any of the agent's own browser
    calls, so whatever an install puts around those applies here too."""
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    name, error = _takeover_user()
    if error:
        return error
    command, problem = _checked_input({'kind': 'nav',
                                       'url': (request.get_json(silent=True) or {}).get('url')})
    if problem:
        return jsonify({'error': problem}), 400
    if not browser_setup.chromium_present():
        return jsonify({'error': 'Chromium isn\'t installed yet. Switch the browser server on '
                                 'in Settings first — that\'s what downloads it.'}), 409
    server = next((s for s in mcp_client.BUILTIN_SERVERS if s.get('needs_browser')), None)
    if server is None:
        return jsonify({'error': 'This install has no browser.'}), 503
    try:
        result = str(mcp_client.call_tool(mcp_client.for_user(server, name), 'navigate',
                                          {'url': command['url']}))
    except Exception as e:
        logger.exception('Couldn\'t open the agent\'s browser')
        return jsonify({'error': f'Couldn\'t open the browser: {e}'}), 500
    if not browser_live.status(name).get('live'):
        # Refused before a browser started: its answer, which was written for
        # the model, is still the reason.
        return jsonify({'error': result.split('. ')[0] or 'The browser couldn\'t be opened.'}), 503
    return jsonify({'ok': True})


@app.route('/api/browser/handoff', methods=['POST'])
def api_browser_handoff():
    """The page the agent handed over for a CAPTCHA (src/browser_handoff.py):
    {url, reason}, one-shot. The Browser app then takes control of the agent's
    browser — still on that page, or reopened at it (/agent/open) if it closed
    meanwhile."""
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    name, error = _takeover_user()
    if error:
        return error
    handed = browser_handoff.take(name)
    if handed is None:
        return jsonify({'error': 'Nothing to open — the agent hasn\'t handed over a page, '
                                 'or it was opened already.'}), 404
    return jsonify({'ok': True, 'url': handed['url'], 'reason': handed['reason'],
                    'live': bool(browser_live.status(name).get('live'))})


@app.route('/api/browser/status', methods=['GET'])
def api_browser_status():
    """Whether the agent has a browser open and where, and the sites it's
    signed into."""
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    name, error = _takeover_user()
    if error:
        return error
    return jsonify({'agent': browser_live.status(name),
                    'saved_domains': browser_profiles.domains(name)})


# The stream sends a keepalive this often when nothing happens, so the page can
# tell a quiet browser from a dead connection — and so a viewer that has gone
# away is noticed at the next write rather than never.
_STREAM_KEEPALIVE = 5.0


# Record kinds on the agent stream.
_AGENT_KEEPALIVE, _AGENT_FRAME, _AGENT_EVENT = 0, 1, 2


@app.route('/api/browser/agent/stream', methods=['GET'])
def api_browser_agent_stream():
    """The agent's own browser as it works (src/browser_live.py), on one long
    response of records: a 1-byte kind, a 4-byte big-endian length, then that
    many bytes. Kind 1 is a JPEG frame, 2 a JSON event — where the cursor is
    going, which page it's on, the browser closing — and 0 a keepalive.

    Nothing comes back the other way on this response — taking control and
    driving go through /api/browser/agent/control and /agent/input. Being open
    is what turns the frames on (browser_live.watch), so they stop when the
    last viewer closes.
    Answers even when the agent has no browser open, and starts showing it
    the moment it does."""
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    name, error = _takeover_user()
    if error:
        return error

    def record(kind, payload):
        return struct.pack('>BI', kind, len(payload)) + payload

    def event(data):
        return record(_AGENT_EVENT, json.dumps(data).encode('utf-8'))

    def frame(data):
        try:
            return record(_AGENT_FRAME, base64.b64decode(data))
        except (ValueError, TypeError):
            return b''

    def generate():
        browser_live.watch(name)
        seq, latest, meta, live = browser_live.snapshot(name)
        yield event({'t': 'live', **meta, 'live': live})
        if latest:
            yield frame(latest)
        while True:
            browser_live.watch(name)
            seq, items = browser_live.wait(name, seq, _STREAM_KEEPALIVE)
            if not items:
                yield record(_AGENT_KEEPALIVE, b'')
                continue
            for kind, payload in items:
                if kind == 'frame':
                    yield frame(payload)
                elif kind == 'cursor':
                    yield event({'t': 'cursor', **payload})
                elif kind == 'live':
                    yield event({'t': 'live', **payload, 'live': True})
                elif kind == 'control':
                    yield event({'t': 'control', **payload})
                elif kind == 'fields':
                    yield event({'t': 'fields', **payload})
                elif kind == 'gone':
                    yield event({'t': 'live', 'live': False})

    return Response(generate(), mimetype='application/octet-stream',
                    headers={'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no'})


_INPUT_KINDS =('click', 'down', 'move', 'up', 'text', 'key', 'scroll', 'nav', 'back',
                'forward', 'reload', 'clear_checks', 'keydown', 'keyup', 'type')
# A generous burst — a long paste arrives as one 'text', not a command per key.
_INPUT_BATCH_LIMIT = 200


def _checked_input(data):
    """(command, error) for one input command from the page."""
    if not isinstance(data, dict):
        return None, 'Each input must be an object.'
    kind = str(data.get('kind', '')).strip()
    if kind not in _INPUT_KINDS:
        return None, f'Unknown input kind {kind!r}.'
    if kind in ('keydown', 'keyup') and not (isinstance(data.get('key'), str) and 0 < len(data['key']) <= 32):
        return None, 'A key needs its name.'
    if kind == 'nav':
        url = str(data.get('url', '')).strip()
        url = _browser_address(url)
        if not url.lower().startswith(_BROWSER_SCHEMES):
            return None, 'Only http:// and https:// addresses can be opened here.'
        data = {**data, 'url': url}
    return {**data, 'kind': kind}, None


@app.route('/api/browser/agent/control', methods=['POST'])
def api_browser_agent_control():
    """Take the agent's browser over, or hand it back.

    `{"take": true}` takes control (or keeps it: the page repeats this every
    few seconds while the person has it, and control lapses back to the agent
    if it stops — a closed tab can't strand the agent). The agent's browser
    tool calls wait meanwhile. `{"take": false}` hands it back, and answers
    once the logins from the session are saved to the user's profile."""
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    name, error = _takeover_user()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    # `renew`: the Browser page keeping control it already has. Handed back
    # meanwhile (the chat's "I'm signed in — continue" does that), it stays
    # handed back: a renewal never takes control again.
    if data.get('take') and data.get('renew') and not browser_live.holding(name):
        return jsonify({'error': 'Handed back to the agent.', 'control': False}), 409
    if data.get('take'):
        # Made now, so the hand-back has somewhere to save to — and so one
        # that finds it gone knows the user was deleted meanwhile.
        if not browser_profiles.ensure_dir(name):
            return jsonify({'error': "That user name can't have a browser profile."}), 400
        # `away`: the page is being hidden with control held, and can't renew
        # for a while (browser_live.AWAY_LEASE).
        if not browser_live.take(name, away=bool(data.get('away'))):
            return jsonify({'error': "The agent's browser isn't open."}), 409
        return jsonify({'ok': True, 'control': True})
    handed = browser_live.release(name)
    if handed is None:
        return jsonify({'ok': True, 'control': False,
                        'saved_domains': browser_profiles.domains(name)})
    # No clear_cache() here: the agent's browser already holds these logins,
    # and restarting it would lose the page the person left it on.
    return jsonify({'ok': True, 'control': False, 'saved': bool(handed.get('saved')),
                    'error': handed.get('error') or '',
                    'saved_domains': browser_profiles.domains(name)})


@app.route('/api/browser/agent/input', methods=['POST'])
def api_browser_agent_input():
    """What the person does in the agent's browser while they have control:
    one command, or `{"batch": [...]}` of them applied in order.

    The page batches because it can't otherwise keep order: one request per
    keystroke means several in flight at once on a threaded server, and those
    land in whatever order their threads get scheduled — a fast-typed password
    arriving scrambled. A batch is checked whole and forwarded by a single
    request thread, so it reaches the browser exactly as typed."""
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    name, error = _takeover_user()
    if error:
        return error
    data = request.get_json(silent=True) or {}
    items = data.get('batch') if isinstance(data.get('batch'), list) else [data]
    if len(items) > _INPUT_BATCH_LIMIT:
        return jsonify({'error': 'Too many inputs in one batch.'}), 400
    commands = []
    for item in items:
        command, problem = _checked_input(item)
        if problem:
            return jsonify({'error': problem}), 400
        commands.append(command)
    # Numbered by the page so it needn't wait for one answer to send the next.
    stream, seq = data.get('stream'), data.get('seq')
    stream = stream if isinstance(stream, str) and 0 < len(stream) <= 64 else None
    seq = seq if isinstance(seq, int) and not isinstance(seq, bool) and 0 <= seq < 2 ** 31 else None
    if not browser_live.send_input(name, commands, stream, seq):
        return jsonify({'error': "You don't have control of the agent's browser."}), 409
    return jsonify({'ok': True})


@app.route('/api/browser/saved', methods=['DELETE'])
def api_browser_clear():
    """Forget every site this user's agent is signed into."""
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    name, error = _takeover_user()
    if error:
        return error
    browser_profiles.clear(name)
    mcp_client.clear_cache()
    agent.refresh_tools()
    return jsonify({'ok': True, 'saved_domains': []})


# ── DEVELOPER APP ────────────────────────────────────────────
#
# An editor over each user's projects folder (static/<user>/files/projects/),
# the same workspace the agent's Developer tools work in (src/dev_server.py).
# Paths are checked by dev_server.resolve, the agent's own fence, so the page
# and the agent can't disagree about what's inside it.
#
# The Run button is the person's own action, so it runs here, directly, with
# no approval card — under the same time ceiling and output cap as the agent's
# run tool. It never goes through the agent's server, which only ever runs
# what the agent's approval gate let through.
#
# Off (dev_server.disabled — FC_DISABLE_DEVELOPER, or bash switched off) means
# gone: the page and every route here answer 404, as if they didn't exist.

# The largest file the editor opens; anything bigger isn't hand-edited.
DEV_EDIT_MAX_BYTES = 1_000_000
# Entries the file list shows before it stops.
DEV_TREE_MAX = 2000

# One run per user at a time: {user: Popen}. A second Run stops the first.
_dev_runs = {}
_dev_runs_lock = threading.Lock()


def _dev_user(name):
    """(name, workspace, error_response) for a Developer route — the error is
    a 404 when the app is switched off, whoever is asking."""
    if dev_server.disabled():
        return None, None, (jsonify({'error': 'Not found'}), 404)
    name, err = _files_user(name or '')
    if err:
        return None, None, err
    root = mcp_client.developer_workspace(name)
    if not root:
        return None, None, (jsonify({'error': 'No such user'}), 404)
    return name, os.path.realpath(root), None


def _dev_path(root, rel, must_exist=False):
    """(absolute path, error_response) for `rel` inside the workspace."""
    try:
        return dev_server.resolve(root, rel, must_exist=must_exist, shown=False), None
    except dev_server.ToolError as e:
        return None, (jsonify({'error': str(e)}), 400)


def _dev_args():
    """The request's arguments, from the query string or the JSON body."""
    if request.method in ('GET', 'DELETE'):
        return request.args
    return request.get_json(silent=True) or {}


@app.route('/developer')
def developer_page():
    if dev_server.disabled():
        return 'Not found', 404
    if not logged_in():
        return redirect(url_for('login'))
    # stored_name, as every route here resolves names: the page asks by the
    # name it displays ("FreeClaw"), and with accounts on it is stored
    # namespaced ("elliot__FreeClaw"). safe_username looked up the bare name,
    # found nobody, and sent the window to the home page.
    asked = request.args.get('user', '')
    name = stored_name(asked) if asked else current_user()
    if not name or not user_exists(name) or not may_use(name):
        return redirect(url_for('index'))
    mcp_client.developer_workspace(name)
    return render_template('developer.html', user=display_name(name))


@app.route('/api/dev/tree', methods=['GET'])
def api_dev_tree():
    """Every file in the workspace, as a flat sorted list the page folds into
    folders. Skips what the agent's tools skip (dependencies, caches, builds)."""
    name, root, err = _dev_user(request.args.get('user'))
    if err:
        return err
    files, folders = [], []
    for folder, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in dev_server.SKIP_DIRS
                         and not os.path.islink(os.path.join(folder, d)))
        rel_dir = os.path.relpath(folder, root).replace(os.sep, '/')
        if rel_dir != '.':
            folders.append(rel_dir)
        for fname in sorted(names, key=str.lower):
            full = os.path.join(folder, fname)
            if '.tmp-' in fname or os.path.islink(full):
                continue
            if len(files) >= DEV_TREE_MAX:
                break
            rel = fname if rel_dir == '.' else f"{rel_dir}/{fname}"
            try:
                st = os.stat(full)
            except OSError:
                continue
            files.append({'path': rel, 'size': st.st_size, 'modified': st.st_mtime})
    return jsonify({'user': name, 'files': files, 'folders': folders,
                    'truncated': len(files) >= DEV_TREE_MAX})


@app.route('/api/dev/file', methods=['GET', 'PUT', 'DELETE'])
def api_dev_file():
    """Open (GET), save or create (PUT) and delete (DELETE) one file.

    GET with ?stat=1 answers with just the modified time: what the editor
    polls to notice the agent changing the file it has open. DELETE on a
    folder takes an empty one, or with ?recursive=1 the folder and everything
    in it (the page asks first, saying how much)."""
    args = _dev_args()
    name, root, err = _dev_user(args.get('user'))
    if err:
        return err
    path, err = _dev_path(root, args.get('path'), must_exist=request.method != 'PUT')
    if err:
        return err
    if path != root and os.path.isdir(path) and request.method == 'DELETE':
        # A folder with something in it only when asked for in so many words
        # (recursive): the page says how much is in it and asks first.
        inside = [n for n in os.listdir(path) if n != '.gitkeep']
        if inside:
            if args.get('recursive') not in ('1', 'true', True):
                # What the file list hides (.git, node_modules, ...) is named,
                # or a folder that looks empty can't be deleted and nobody
                # can see why.
                hidden = sorted(n for n in inside if n in dev_server.SKIP_DIRS)
                if hidden and len(hidden) == len(inside):
                    return jsonify({'error': f"That folder isn't empty: it holds {', '.join(hidden)}, "
                                             "which the file list doesn't show. Delete it with "
                                             "everything in it to remove it.", 'hidden': hidden}), 400
                return jsonify({'error': "That folder isn't empty."}), 400
            try:
                # rmtree removes links inside it rather than following them.
                shutil.rmtree(path)
            except Exception as e:
                return _log_and_error(e)
            return jsonify({'ok': True, 'path': dev_server.inner_rel(root, path)})
        try:
            keep = os.path.join(path, '.gitkeep')
            if os.path.isfile(keep) and not os.path.islink(keep):
                os.remove(keep)
            os.rmdir(path)
        except Exception as e:
            return _log_and_error(e)
        return jsonify({'ok': True, 'path': dev_server.inner_rel(root, path)})
    if path == root or os.path.isdir(path):
        return jsonify({'error': 'That is a folder, not a file.'}), 400
    rel = dev_server.inner_rel(root, path)

    if request.method == 'GET':
        st = os.stat(path)
        if args.get('stat'):
            return jsonify({'path': rel, 'modified': st.st_mtime, 'size': st.st_size})
        if st.st_size > DEV_EDIT_MAX_BYTES:
            return jsonify({'error': f'{rel} is too big to edit here.'}), 400
        if _file_kind(path) != 'text':
            return jsonify({'error': f"{rel} isn't a text file."}), 400
        try:
            with open(path, 'r', encoding='utf-8', errors='replace', newline='') as f:
                content = f.read()
        except Exception as e:
            return _log_and_error(e)
        return jsonify({'path': rel, 'content': content, 'modified': st.st_mtime})

    if request.method == 'DELETE':
        try:
            os.remove(path)
        except Exception as e:
            return _log_and_error(e)
        return jsonify({'ok': True, 'path': rel})

    # PUT. `create` refuses to overwrite: the New file box shouldn't be able
    # to wipe out a file that's already there under that name.
    content = args.get('content')
    if not isinstance(content, str):
        return jsonify({'error': "Send JSON with a 'content' string."}), 400
    if len(content.encode('utf-8')) > DEV_EDIT_MAX_BYTES:
        return jsonify({'error': 'Too big to save from the editor.'}), 400
    if args.get('create') and os.path.exists(path):
        return jsonify({'error': f'{rel} already exists.'}), 409
    if os.path.exists(path) and _file_kind(path) != 'text':
        return jsonify({'error': f"{rel} isn't a text file."}), 400
    try:
        dev_server._write_text(path, content)
    except Exception as e:
        return _log_and_error(e)
    return jsonify({'ok': True, 'path': rel, 'modified': os.stat(path).st_mtime})


@app.route('/api/dev/rename', methods=['POST'])
def api_dev_rename():
    args = _dev_args()
    name, root, err = _dev_user(args.get('user'))
    if err:
        return err
    src, err = _dev_path(root, args.get('from'), must_exist=True)
    if err:
        return err
    dst, err = _dev_path(root, args.get('to'))
    if err:
        return err
    if src == root or dst == root:
        return jsonify({'error': "The workspace itself can't be renamed."}), 400
    if dst.startswith(src.rstrip(os.sep) + os.sep):
        return jsonify({'error': "A folder can't go inside itself."}), 400
    if os.path.exists(dst):
        return jsonify({'error': f'{dev_server.inner_rel(root, dst)} already exists.'}), 409
    try:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        os.rename(src, dst)
    except Exception as e:
        return _log_and_error(e)
    return jsonify({'ok': True, 'path': dev_server.inner_rel(root, dst)})


def _dev_stop(name):
    with _dev_runs_lock:
        proc = _dev_runs.pop(name, None)
    if proc is not None:
        dev_server.kill(proc)
    return proc is not None


@app.route('/api/dev/run', methods=['POST'])
def api_dev_run():
    """Run the open file — .py under Python, .sh under bash — from the
    workspace, streaming its output as Server-Sent Events:

        {"type": "start", "command": "python app.py"}
        {"type": "out", "text": "..."}            while inside the output cap
        {"type": "end", "code": 0, "seconds": 1.2, "timed_out": false,
         "tail": "..."}                           the cut note and the tail

    The cap is the agent's (dev_server.Trimmer): the head streams live and
    the tail arrives at the end, so a runaway print loop can't fill the page
    or the server's memory."""
    args = _dev_args()
    name, root, err = _dev_user(args.get('user'))
    if err:
        return err
    run_args = {'file': args.get('path'), 'args': []}
    # The person's own Run: from the workspace, files named as this page
    # names them (the agent's runs start at the top of their files).
    shown, error = dev_server.command_line(run_args, files=False)
    if error:
        return jsonify({'error': error}), 400
    try:
        argv, popen_kwargs = dev_server.argv_for(root, run_args, files=False)
        proc = dev_server.spawn(argv, root, popen_kwargs)
    except dev_server.ToolError as e:
        return jsonify({'error': str(e)}), 400
    except OSError as e:
        return jsonify({'error': f"Couldn't start it: {e}"}), 500
    _dev_stop(name)
    with _dev_runs_lock:
        _dev_runs[name] = proc

    timed_out = threading.Event()

    def expire():
        timed_out.set()
        dev_server.kill(proc)

    timer = threading.Timer(dev_server.MAX_TIMEOUT, expire)
    timer.start()
    started = time.monotonic()

    def sse(event):
        return f"data: {json.dumps(event)}\n\n"

    def stream():
        trim = dev_server.Trimmer()
        try:
            yield sse({'type': 'start', 'command': shown})
            read = getattr(proc.stdout, 'read1', proc.stdout.read)
            for chunk in iter(lambda: read(4096), b''):
                live = trim.feed(chunk.decode('utf-8', 'replace'))
                if live:
                    yield sse({'type': 'out', 'text': live})
            proc.wait()
            yield sse({'type': 'end', 'code': proc.returncode,
                       'seconds': round(time.monotonic() - started, 2),
                       'timed_out': timed_out.is_set(), 'limit': dev_server.MAX_TIMEOUT,
                       'tail': trim.tail()})
        finally:
            # However the stream ended — finished, stopped, or the page went
            # away mid-run — nothing is left running behind it.
            timer.cancel()
            dev_server.kill(proc)
            proc.stdout.close()
            with _dev_runs_lock:
                if _dev_runs.get(name) is proc:
                    del _dev_runs[name]

    return Response(stream(), mimetype='text/event-stream',
                    headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


@app.route('/api/dev/stop', methods=['POST'])
def api_dev_stop():
    args = _dev_args()
    name, root, err = _dev_user(args.get('user'))
    if err:
        return err
    return jsonify({'ok': True, 'stopped': _dev_stop(name)})


# The Developer app's Source control panel: the same git the agent's tools use
# (src/dev_git.py), with the token from this user's GitHub connection. The
# person pressing a button is the approval, as with Run.
_DEV_GIT_OPS = ('status', 'diff', 'commit', 'push', 'pull', 'branch', 'clone', 'fetch', 'origin',
                'changes')


@app.route('/api/dev/git/<op>', methods=['GET', 'POST'])
def api_dev_git(op):
    if op not in _DEV_GIT_OPS:
        return jsonify({'error': 'Not found'}), 404
    args = _dev_args()
    name, root, err = _dev_user(args.get('user'))
    if err:
        return err
    repo = None
    if op != 'clone':
        repo, err = _dev_path(root, args.get('repo'), must_exist=True)
        if err:
            return err
    try:
        with dev_git.using_token(mcp_client.github_token(name)):
            if op == 'clone':
                text = dev_git.clone(root, args.get('url'), args.get('folder') or None)
            elif op == 'status':
                text = dev_git.status(repo)
            elif op == 'diff':
                text = dev_git.diff(repo, args.get('file') or None, bool(args.get('staged')))
            elif op == 'commit':
                text = dev_git.commit(repo, args.get('message'), args.get('files') or None)
            elif op == 'push':
                text = dev_git.push(repo, args.get('branch') or None)
            elif op == 'pull':
                text = dev_git.pull(repo)
            elif op == 'fetch':
                dev_git.fetch(repo)
                return jsonify({'ok': True, 'origin': dev_git.origin(repo)})
            elif op == 'origin':
                return jsonify({'ok': True, 'origin': dev_git.origin(repo)})
            elif op == 'changes':
                return jsonify({'ok': True, 'changes': dev_git.changes(repo)})
            else:
                text = dev_git.branch(repo, args.get('name') or None, bool(args.get('switch')))
    except dev_git.GitError as e:
        return jsonify({'error': str(e)}), 400
    return jsonify({'ok': True, 'text': text})


@app.route('/api/dev/git/repos', methods=['GET'])
def api_dev_git_repos():
    """The person's own GitHub repos, for the Clone picker."""
    name, root, err = _dev_user(request.args.get('user'))
    if err:
        return err
    try:
        with dev_git.using_token(mcp_client.github_token(name)):
            return jsonify({'repos': dev_git.my_repos()})
    except dev_git.GitError as e:
        return jsonify({'error': str(e)}), 400


@app.route('/api/dev/git', methods=['GET'])
def api_dev_git_info():
    """For the panel: whether GitHub is connected, and which top-level
    folders in the workspace are repos."""
    name, root, err = _dev_user(request.args.get('user'))
    if err:
        return err
    repos = sorted(d for d in os.listdir(root)
                   if os.path.isdir(os.path.join(root, d)) and not os.path.islink(os.path.join(root, d))
                   and dev_git.is_repo(os.path.join(root, d)))
    return jsonify({'connected': bool(mcp_client.github_token(name)), 'repos': repos})


@app.route('/reset', methods=['GET', 'POST'])
def reset():
    if not logged_in():
        return redirect(url_for('login'))
    name = current_user()
    if name:
        _reset_conversation(name)
    if request.method == 'POST':
        return jsonify({'response': 'Agent reset successfully'})
    return redirect(url_for('index'))


@app.route('/upload', methods=['POST'])
def upload():
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401

    name = current_user()
    if not name:
        return jsonify({'error': 'No active conversation selected'}), 400

    file = request.files.get('file')
    if not file or file.filename == '':
        return jsonify({'error': 'No file provided'}), 400

    # Uploads are the other way bytes arrive, so the account ceiling applies
    # here too — Content-Length is what the browser says it is sending, which
    # is enough to refuse an oversized upload before reading it.
    acct = account()
    if acct:
        ok, message = quota.check(acct, request.content_length or 0)
        if not ok:
            return jsonify({'error': message}), 413

    # Everything about *whether* these bytes may be kept — the hard size cap,
    # the bomb and corruption checks, the mode the file is created with — is
    # src/uploads.py's, so the agent's own file tools and any future way of
    # putting a file here go through the same rules rather than a second copy
    # of half of them.
    try:
        safe_name, _size = uploads.store(
            file.stream, file.filename, conv_files_dir(name))
    except uploads.RejectedUpload as e:
        logger.warning("Refused upload %r for %s: %s",
                       uploads.safe_display_name(file.filename), name, e.message)
        return jsonify({'error': e.message}), e.status
    except Exception as e:
        return _log_and_error(e, message='Could not save that file.')

    # Return the path the agent can reference (relative to app root). Use
    # forward slashes explicitly since this is a URL, not an OS file path
    # (os.path.join would emit backslashes on Windows, breaking <img src>).
    rel_path = '/'.join(['static', name, 'files', safe_name])
    return jsonify({'path': rel_path,
                    'filename': uploads.safe_display_name(file.filename)})


# ── BRIDGE: a turn started from somewhere other than the web UI ──

def _bridge_secret():
    return (os.environ.get("FC_BRIDGE_SECRET") or "").strip()


@app.route('/api/bridge/message', methods=['POST'])
def api_bridge_message():
    """Run one turn for a user and return the reply as plain text.

    This is how a message that arrived somewhere else — Discord today — becomes
    an ordinary turn: same session, same agent, same conversation file. The UI
    shows it because it *is* the conversation, not a copy of it; a browser with
    that chat open picks it up on its next poll.

    Authenticated by a shared secret rather than a login, because the caller is
    another service on this box and has no session to present. Unset secret
    means the endpoint does not exist: a bridge nobody configured must not be
    an unauthenticated way to spend somebody's tokens.
    """
    secret = _bridge_secret()
    if not secret:
        return jsonify({'error': 'Bridge not enabled'}), 404
    if not hmac.compare_digest(request.headers.get('X-FC-Bridge', ''), secret):
        return jsonify({'error': 'Unauthorized'}), 401

    data = request.get_json(silent=True) or {}
    name = str(data.get('user') or '').strip()
    text = str(data.get('message') or '').strip()
    if not name or not user_exists(name):
        return jsonify({'error': f'No such user: {name}'}), 404
    if not text:
        return jsonify({'error': 'message is required'}), 400

    # The same in-band commands the web chat takes, so "/reset" means the same
    # thing wherever it is typed — and one implementation, so the two cannot
    # drift. Deliberately not /startapi and /stopapi: those change the whole
    # install's behaviour, which is not something to do from a chat window on
    # a hosted box.
    if text.lower() == '/reset':
        _reset_conversation(name)
        return jsonify({'user': display_name(name),
                        'reply': "Conversation cleared — starting fresh. "
                                 "(What your agent remembers about you is kept; "
                                 "this only clears the chat.)"})

    # A turn already running for this user (started in the app, on the web,
    # or by an earlier Discord message) takes this one mid-turn
    # (src/steering.py) instead of waiting for it to finish and then starting
    # over. The reply is that turn's, once it's done, which answers both.
    if steering.add(sessions.existing(name), text, 'bridge'):
        try:
            with _session_lock(name):
                messages = (load_conversation(name) or {}).get('messages') or []
        except Exception as e:                    # noqa: BLE001 — answered, not raised
            logger.exception("Bridge couldn't read the reply for %s", name)
            return jsonify({'error': str(e)}), 500
        reply = next((m['content'] for m in reversed(messages)
                      if m.get('role') == 'assistant' and m.get('content')), '')
        return jsonify({'user': display_name(name), 'reply': reply, 'steered': True})

    try:
        with _session_lock(name):
            sess = activate_session(name, interactive=False)
            had_title = _has_title(name)
            # Messages sent from elsewhere while this runs are taken mid-turn.
            steering.start(sess)
            try:
                # interactive=False: nobody is watching a screen to answer a
                # bash approval, and a turn that blocks on one would hold the
                # bridge open until it timed out.
                for _event in agent.agent_stream(user_input=text):
                    pass
                while True:
                    late = steering.close(sess)
                    if not late:
                        break
                    for _event in agent.agent_stream(user_input=steering.joined(late)):
                        pass
            finally:
                steering.shut(sess)
            messages = agent.get_messages()
            title = None if had_title else derive_title(messages)
            save_conversation(name, messages, title=title)
    except Exception as e:                        # noqa: BLE001 — answered, not raised
        logger.exception("Bridge turn failed for %s", name)
        return jsonify({'error': str(e)}), 500

    reply = ''
    for message in reversed(messages):
        if message.get('role') == 'assistant' and message.get('content'):
            reply = message['content']
            break
    return jsonify({'user': display_name(name), 'reply': reply})


def _local_only():
    """Whether this request came from a process on this box rather than from
    the internet by way of nginx.

    Every proxied request carries X-Forwarded-For (the vhost sets it with
    $proxy_add_x_forwarded_for, which appends the client and cannot be erased
    by the client), and a direct call on loopback carries none. So the pair —
    loopback peer *and* no forwarding header — is the test. remote_addr alone
    is not: behind a reverse proxy on the same host it reads 127.0.0.1 for
    everybody on the internet too."""
    if request.headers.get('X-Forwarded-For'):
        return False
    return request.remote_addr in ('127.0.0.1', '::1')


@app.route('/api/wizard', methods=['POST'])
def api_wizard():
    """The setup wizard's tools (src/setup_mcp.py), which run in a child
    process and ask their questions here.

    Two things guard it. The bridge secret, which the child was handed in its
    environment by this process — so holding it means being a program this app
    started. And loopback-only, which the Discord bridge deliberately is not:
    that one has to answer the bot, but nothing off this box has any business
    creating profiles or rewriting an account's server list, so the reachable
    surface is kept as small as the caller actually needs.

    The account is taken from the body, which sounds wrong and is not: the only
    caller is a child this app spawned with FC_WIZARD_ACCOUNT set from the
    profile's own name (mcp_client.for_user). The model driving the tools never
    sees that value and has nowhere to put one of its own.
    """
    secret = _bridge_secret()
    if not secret:
        return jsonify({'error': 'Not enabled'}), 404
    if not _local_only():
        return jsonify({'error': 'Not found'}), 404
    if not hmac.compare_digest(request.headers.get('X-FC-Bridge', ''), secret):
        return jsonify({'error': 'Unauthorized'}), 401

    data = request.get_json(silent=True) or {}
    op = str(data.get('op') or '').strip()
    acct = str(data.get('account') or '').strip().lower()
    caller = str(data.get('profile') or '').strip()

    # The caller must be a wizard profile of the account it names. Without this
    # the secret alone would act on any account on the box.
    if accounts.enabled():
        if not acct or not accounts.owns(acct, caller):
            return jsonify({'error': 'Unknown account.'}), 403
    if not wizard.is_wizard(caller):
        return jsonify({'error': 'Not a setup wizard.'}), 403

    def scoped_name(display):
        safe = safe_username(display)
        if not safe:
            return None
        return accounts.scoped(acct, safe) if accounts.enabled() else safe

    if op == 'status':
        names = [n for n in list_users() if not accounts.enabled() or accounts.owns(acct, n)]
        return jsonify({
            # Names and on/off only — never a url, key or token. This answer is
            # read aloud by a model into a chat window.
            'providers': [{'name': p.get('name'), 'enabled': p.get('enabled', True)}
                          for p in (account_config.providers_of(acct) if accounts.enabled()
                                    else agent.read_providers())],
            'servers': [{'name': srv.get('name'), 'enabled': bool(srv.get('enabled')),
                         'builtin': bool(srv.get('builtin'))}
                        for srv in mcp_client.read_servers(caller)],
            'agents': [accounts.split(n)[1] for n in wizard.others(names)],
            'discord_linked': any(discord_link.linked(n) for n in wizard.others(names)),
        })

    if op == 'create_user':
        name = scoped_name(data.get('name', ''))
        if not name:
            return jsonify({'error': 'Invalid name. Use 1-40 letters, numbers, '
                                     'spaces, - or _.'}), 400
        if user_exists(name):
            return jsonify({'error': 'They already have an agent with that name.'}), 409
        try:
            create_user(name)
            about = str(data.get('about') or '').strip()
            if about:
                # Into the same file and under the same heading the agent's own
                # memory writes use, so its first turn reads it as something it
                # already knew rather than as a note from a stranger.
                write_user_context(name, agent.CONTEXT_TEMPLATE.replace(
                    '## About-user\n', '## About-user\n' + about.rstrip() + '\n', 1))
            wizard.carry_prefs(caller, name)
        except Exception as e:
            return _log_and_error(e)
        return jsonify({'name': display_name(name)})

    if op == 'add_mcp_server':
        name = str(data.get('name') or '').strip()
        url = str(data.get('url') or '').strip()
        token = str(data.get('token') or '').strip()
        # http only, and the same field rules the Settings page enforces. A
        # stdio server is a command line, which is the one thing a hosted
        # install will not take from a subscriber — and the wizard is talking
        # to a subscriber.
        if not name:
            return jsonify({'error': 'A name is required.'}), 400
        if not re.match(r'^https?://', url, re.IGNORECASE):
            return jsonify({'error': 'The URL must start with http:// or https://.'}), 400
        for field, val in (('name', name), ('URL', url), ('token', token)):
            if any(c in val for c in _MCP_BAD_CHARS):
                return jsonify({'error': f'The {field} contains unsupported '
                                         'characters (quotes or newlines).'}), 400

        entry = {'name': name, 'url': url, 'token': token, 'enabled': True,
                 'transport': mcp_client.HTTP, 'command': ''}
        with config_lock:
            servers = (account_config.servers_of(acct) if accounts.enabled()
                       else [s for s in mcp_client.read_servers()
                             if not mcp_client.is_builtin(s.get('name'))])
            if any(s.get('name') == name for s in servers):
                return jsonify({'error': f"They already have a server called '{name}'."}), 409
            servers.append(entry)
            if accounts.enabled():
                account_config.save_servers(acct, servers)
            else:
                _write_env(mcp_client.servers_to_env(servers))
            # Reach it now, so "added" in the chat means the URL they pasted
            # actually answers — the alternative is the wizard congratulating
            # them and the tools never appearing.
            mcp_client.release(entry)
            warning, tool_count = None, 0
            try:
                tool_count = len(mcp_client.list_tools(entry))
            except Exception as e:                    # noqa: BLE001 — reported
                warning = str(e)
                logger.exception("Wizard-added MCP server %r unreachable", name)
            agent.refresh_tools()
        return jsonify({'name': name, 'tool_count': tool_count, 'warning': warning})

    return jsonify({'error': f'Unknown op: {op}'}), 400


@app.route('/static/<path:filename>')
def serve_static(filename):
    token = request.args.get('token')
    signed = bool(token and _verify_static_token(filename, token))
    if not logged_in() and not signed:
        return jsonify({'error': 'Unauthorized'}), 401
    # Everything under static/ is <user>/..., and with accounts on those users
    # belong to somebody. A signed token names one exact path and is its own
    # authority; a session may only reach its own account's folders. Without
    # this, one subscriber's uploads, context.md and conversation metadata sit
    # one URL away from every other subscriber.
    if accounts.enabled() and not signed:
        owner = (filename or '').replace('\\', '/').split('/')[0]
        if not may_use(owner):
            return jsonify({'error': 'Unauthorized'}), 401
    return send_user_file(STATIC_DIR, filename)


# ── OPENAI-COMPATIBLE API ────────────────────────────────────

# Whether /v1 is switched on, as a flag file. It lives with the data rather
# than beside main.py: a hosted install serves its code read-only to the uid
# running it, so the one piece of runtime state FreeClaw kept in its own
# source directory was also the one thing stopping that. Migrated on startup
# from the old location, so an existing install does not silently lose the
# setting.
_API_FLAG = os.path.join(STATIC_DIR, '.api_enabled')
_LEGACY_API_FLAG = os.path.join(BASE_DIR, '.api_enabled')
if os.path.exists(_LEGACY_API_FLAG) and not os.path.exists(_API_FLAG):
    try:
        open(_API_FLAG, 'w').close()
        os.remove(_LEGACY_API_FLAG)
    except OSError:
        # Read-only code directory and nothing to migrate into: the flag stays
        # where it is and api_is_enabled() below still finds nothing, which on
        # a hosted install is correct — /v1 is refused there regardless.
        logger.warning("Could not migrate .api_enabled out of %s", BASE_DIR)


def api_is_enabled():
    return os.path.exists(_API_FLAG)


def _set_api_enabled(enable):
    """Flip the flag file that enables /v1. Shared by the /startapi and
    /stopapi slash-commands and the /api/api-status toggle."""
    if enable:
        open(_API_FLAG, 'w').close()
    elif os.path.exists(_API_FLAG):
        os.remove(_API_FLAG)


def _require_api_auth(f):
    """Decorator: checks Bearer token == FC_PASSWORD and that the API is enabled."""
    @functools.wraps(f)
    def wrapper(*args, **kwargs):
        if not api_is_enabled():
            return jsonify({"error": {"message": "API is disabled", "type": "api_disabled", "code": 503}}), 503
        auth = request.headers.get('Authorization', '')
        if not auth.startswith('Bearer '):
            return jsonify({"error": {"message": "Missing Bearer token", "type": "invalid_request_error", "code": 401}}), 401
        # The OpenAI-compatible API authenticates with the install-wide
        # password and picks its user out of the `model` field, which on a
        # shared instance would be one credential that reaches every account.
        # It stays shut until keys belong to accounts rather than to the
        # install (see docs/shared-instance.md, step 3).
        if accounts.enabled():
            return jsonify({"error": {
                "message": "The OpenAI-compatible API isn't available on this FreeClaw.",
                "type": "invalid_request_error", "code": 404}}), 404
        token = auth[len('Bearer '):]
        if token != os.getenv("FC_PASSWORD"):  # fresh read — see login()
            return jsonify({"error": {"message": "Invalid API key", "type": "invalid_request_error", "code": 401}}), 401
        return f(*args, **kwargs)
    return wrapper


@app.route('/api/api-status', methods=['GET'])
def api_get_api_status():
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    return jsonify({'enabled': api_is_enabled()})


@app.route('/api/api-status', methods=['POST'])
def api_toggle_api():
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    data = request.get_json(silent=True) or {}
    _set_api_enabled(data.get('enabled', not api_is_enabled()))
    return jsonify({'enabled': api_is_enabled()})


@app.route('/v1/models', methods=['GET'])
@_require_api_auth
def v1_models():
    """Your FreeClaw users, in the shape an OpenAI client expects a model list.

    Picking a "model" is picking whose conversation you're continuing — so the
    model list is the user list, and an off-the-shelf client's model dropdown
    becomes a user picker with no extra work."""
    return jsonify({
        "object": "list",
        "data": [{"id": name, "object": "model", "created": 0, "owned_by": "freeclaw"}
                 for name in visible_users()],
    })


def _api_error(message, status, err_type="invalid_request_error", code=None):
    body = {"message": message, "type": err_type}
    if code:
        body["code"] = code
    return jsonify({"error": body}), status


def _last_user_message(messages):
    """The prompt to act on: the last user-role message in the request.

    History lives on the server, so everything before it is ignored. Clients
    that resend the whole transcript every call (most do) therefore work
    unchanged — their earlier turns are simply redundant, not duplicated into
    the stored conversation."""
    for m in reversed(messages):
        if not isinstance(m, dict) or m.get("role") != "user":
            continue
        content = m.get("content")
        if isinstance(content, list):
            # Multimodal shape: keep the text parts, drop the rest.
            content = "\n".join(b.get("text", "") for b in content
                                if isinstance(b, dict) and b.get("type") == "text")
        if isinstance(content, str) and content.strip():
            return content.strip()
    return None


@app.route('/v1/chat/completions', methods=['POST'])
@_require_api_auth
def v1_chat_completions():
    """A stateful chat turn, wearing the OpenAI chat-completions shape.

    Two departures from a plain completions endpoint, both deliberate:

      * **`model` names a FreeClaw user**, not a model. The provider chain is
        FreeClaw's own business (Settings → Providers); what the caller is
        choosing is whose memory, whose conversation and whose approval rules
        this turn runs against.
      * **History is the server's.** Only the last user message in the request
        is acted on; the stored conversation supplies everything before it, and
        the turn is appended to it. So the same thread is shared with the web
        UI and the CLI — send a message here and it's there when you open the
        chat page.

    It's a full agent turn, not a raw model call: tools run, memory is read and
    written, and the reply comes back after all of that. Bash runs only if it
    matches a saved always-allow rule for that user — there's nobody on an API
    call to answer a prompt, so anything else is refused rather than hanging.
    """
    data = request.get_json(silent=True)
    if not data:
        return _api_error("Invalid JSON body", 400)

    messages = data.get('messages')
    if not messages or not isinstance(messages, list):
        return _api_error("messages field is required", 400)

    user_input = _last_user_message(messages)
    if not user_input:
        return _api_error("messages must contain a user message with text content", 400)

    req_model = str(data.get('model') or '').strip()
    if not req_model:
        return _api_error(
            "model is required — set it to the FreeClaw user you want to talk to. "
            "GET /v1/models lists them.", 400, code="model_not_found")
    name = safe_username(req_model)
    if not name or not user_exists(name):
        known = ", ".join(visible_users()) or "none yet"
        return _api_error(
            f"No FreeClaw user named '{req_model}'. The model field selects the user "
            f"to talk to; available: {known}.", 404, code="model_not_found")

    stream = bool(data.get('stream', False))
    completion_id = 'chatcmpl-' + uuid.uuid4().hex[:12]
    created = int(time.time())

    def run_turn():
        """One agent turn for `name`, yielding its events as they happen and
        persisting the conversation at the end. Mirrors the /chat route: the
        same conversation lock held across the whole turn, the same title
        behaviour, and a save even when the turn raises part-way so completed
        tool work isn't lost.

        Taking this user's lock (not a global one) is also what stops an API
        call and a browser turn interleaving inside the same conversation while
        leaving a different user's turn free to run alongside."""
        with _session_lock(name):
            session_active = False
            try:
                # interactive=False: an API caller can't answer a bash approval
                # prompt, so unapproved commands are refused, not queued.
                activate_session(name, interactive=False)
                session_active = True
                had_title = _has_title(name)
                with live_turns.turn(name, user_input, "api") as live:
                    yield from live.watch(agent.agent_stream(user_input=user_input))
                    msgs = agent.get_messages()
                    save_conversation(name, msgs, title=None if had_title else derive_title(msgs))
            except Exception:
                if session_active:
                    try:
                        save_conversation(name, agent.get_messages())
                    except Exception:
                        logger.exception("Also failed to save partial conversation for user=%s", name)
                raise

    def usage_block():
        u = agent.get_turn_usage()
        return {"prompt_tokens": u["prompt_tokens"],
                "completion_tokens": u["completion_tokens"],
                "total_tokens": u["prompt_tokens"] + u["completion_tokens"]}

    if stream:
        def generate():
            said = broke = False
            try:
                for event in run_turn():
                    # Tools run transparently — only assistant text goes out,
                    # so a caller sees the same reply the chat UI renders. An
                    # update said before a tool call ends its paragraph there.
                    if event.get("type") == "tool_call":
                        broke = said
                    if event.get("type") != "token":
                        continue
                    if broke:
                        event = {**event, "text": "\n\n" + event.get("text", "")}
                        broke = False
                    said = True
                    yield "data: " + json.dumps({
                        "id": completion_id, "object": "chat.completion.chunk",
                        "created": created, "model": name,
                        "choices": [{"index": 0,
                                     "delta": {"content": event.get("text", "")},
                                     "finish_reason": None}],
                    }) + "\n\n"
                yield "data: " + json.dumps({
                    "id": completion_id, "object": "chat.completion.chunk",
                    "created": created, "model": name,
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                    "usage": usage_block(),
                }) + "\n\n"
                yield "data: [DONE]\n\n"
            except agent.AllProvidersFailedError as e:
                logger.error("v1 stream: all providers failed: %s", e.failures)
                yield f"data: {json.dumps({'error': {'message': agent._user_facing_error(e.failures), 'type': 'server_error'}})}\n\n"
            except Exception as e:
                logger.exception("v1_chat_completions stream failed for user=%s", name)
                yield f"data: {json.dumps({'error': {'message': str(e), 'type': 'server_error'}})}\n\n"

        return Response(
            stream_with_context(generate()),
            mimetype='text/event-stream',
            headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'},
        )

    parts = []
    try:
        for event in run_turn():
            if event.get("type") == "token":
                parts.append(event.get("text", ""))
            elif event.get("type") == "tool_call":
                parts.clear()           # an update on the way, not the reply
    except agent.AllProvidersFailedError as e:
        # Each provider's full traceback is already logged inside
        # _create_completion; this just ties them to the /v1 request.
        logger.error("v1_chat_completions: all providers failed: %s", e.failures)
        reasons = {r for _, r, _ in e.failures}
        status = 429 if reasons == {"rate_limited"} else 500
        err_type = "rate_limit_error" if reasons == {"rate_limited"} else "server_error"
        return _api_error(agent._user_facing_error(e.failures), status, err_type)
    except Exception as e:
        logger.exception("v1_chat_completions failed for user=%s", name)
        return _api_error(str(e), 500, "server_error")

    return jsonify({
        "id": completion_id,
        "object": "chat.completion",
        "created": created,
        "model": name,
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": "".join(parts)},
            "finish_reason": "stop",
        }],
        "usage": usage_block(),
    })


# ── SETTINGS (env file) ──────────────────────────────────────

# Known .env keys shown in the settings UI, in display order. LLM provider
# credentials (name/url/key/model) live under Settings → Providers instead
# (see agent.read_providers / providers_to_env) — this list is only for
# config that isn't a provider: login, session, and misc.
SETTINGS_KEYS = [
    ("FC_PASSWORD",      "Login Password",          False),
    ("SECRET_KEY",       "Session Secret Key",      False),
    ("CUSTOM_DOMAIN",    "Custom Domain",           False),
    ("FC_TELEMETRY",     "Anonymous Install Ping (1 = on, 0 = off)", False),
]
KNOWN_KEYS = {k for k, _, _ in SETTINGS_KEYS}

def _env_path():
    """Return path to .env file two directories up from Flask/."""
    return os.path.join(os.path.dirname(BASE_DIR), '.env')


def _read_env():
    """Read the .env file and return a dict of key→value."""
    path = _env_path()
    if not os.path.exists(path):
        return {}
    return dict(dotenv_values(path))


# Keys that describe one account rather than the installation. On a
# multi-user install these belong in that account's own file; .env is the
# host's, read by every account, so a per-account value written here is both
# invisible to the account that set it and applied to everybody else.
# mcp_client.read_servers already refuses to mix .env's server list into an
# account's (see its docstring); MCP_ is here so the rule is uniform and a
# future writer cannot open the same hole for servers that was open for
# providers.
_ACCOUNT_SCOPED_ENV = ("PROVIDER_", "VISION_PROVIDER", "MCP_")


def _write_env(updates: dict):
    """Write only the known keys back into the .env file, preserving unknown lines."""
    if accounts.enabled():
        misplaced = [k for k in updates
                     if any(k.startswith(prefix) for prefix in _ACCOUNT_SCOPED_ENV)]
        if misplaced:
            # Loudly, not silently. A route that reaches this has a bug, and
            # the last time one did it published a subscriber's API keys to
            # every other account on the install and still returned 200.
            raise RuntimeError(
                "Refusing to write per-account settings to the install's .env: "
                + ", ".join(sorted(misplaced))
                + ". Use save_own_providers / save_own_vision_provider.")
    path = _env_path()
    # Read existing lines
    lines = []
    if os.path.exists(path):
        with open(path, 'r', encoding='utf-8') as f:
            lines = f.readlines()

    written = set()
    new_lines = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith('#') or '=' not in stripped:
            new_lines.append(line)
            continue
        key = stripped.split('=', 1)[0].strip()
        if key in updates:
            new_lines.append(f'{key}={updates[key]}\n')
            written.add(key)
        else:
            new_lines.append(line)

    # Append any new keys not already in the file
    for key, value in updates.items():
        if key not in written:
            new_lines.append(f'{key}={value}\n')

    with open(path, 'w', encoding='utf-8') as f:
        f.writelines(new_lines)

    # Also update the live process environment so a key added/changed here
    # (e.g. a PROVIDER_KEYS entry) is picked up on the very next request,
    # without restarting the app.
    for key, value in updates.items():
        os.environ[key] = value


@app.route('/api/settings', methods=['GET'])
def api_get_settings():
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    current = _read_env()
    result = []
    for key, label, is_secret in SETTINGS_KEYS:
        result.append({
            'key': key,
            'label': label,
            'value': current.get(key, ''),
            'secret': is_secret,
        })
    return jsonify({'settings': result})


@app.route('/api/settings', methods=['POST'])
def api_update_settings():
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    # The login password, the session secret, the domain it answers on.
    refusal = host_only()
    if refusal:
        return refusal
    data = request.get_json(silent=True) or {}
    updates = {k: str(v) for k, v in data.items() if k in KNOWN_KEYS}
    if not updates:
        return jsonify({'error': 'No valid keys provided'}), 400
    # _write_env writes values verbatim, one KEY=value per line — a newline in
    # a value would spill onto its own line and be read back as a different
    # (or brand-new) key.
    for key, value in updates.items():
        if '\n' in value or '\r' in value:
            return jsonify({'error': f'{key} cannot contain newlines.'}), 400
    try:
        _write_env(updates)
    except Exception as e:
        return _log_and_error(e, message=str(e))
    return jsonify({'ok': True})


# ── MCP SERVERS (env-backed parallel lists) ──────────────────

# Characters that would break the single-quote-wrapped JSON we store in .env.
# Rejected on input so the round-trip is safe.
_MCP_BAD_CHARS = ("'", '"', '\n', '\r')

# A stdio command legitimately needs quoting for paths with spaces, and a
# double quote survives our .env encoding intact (json.dumps escapes it, and
# the file is read back verbatim — mcp_client.read_env_values, which exists
# because python-dotenv *does* reinterpret escapes inside a single-quoted
# value and so mangled every Windows path). A single quote would terminate the
# value, so it's still out.
_MCP_BAD_COMMAND_CHARS = ("'", '\n', '\r')

# The optional extras an App Store install can carry (EXTRA_FIELDS in
# src/mcp_client.py): a header to send the token in, env vars for a stdio
# child, and the vendor's site for the icon.
_HEADER_NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$')
_ENV_NAME_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]{0,63}$')
_SITE_RE = re.compile(r'^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$')


# A query parameter whose name says it holds a credential — how Exa and Tavily
# take their API keys. Masked on the way out like a token is.
_SECRET_PARAM_RE = re.compile(r'(key|token|secret|auth)', re.IGNORECASE)


def _redact_url(url):
    """`url` with any credential-looking query values replaced by dots."""
    if not url or '?' not in url:
        return url
    try:
        parts = urlsplit(url)
        query = '&'.join(
            f"{quote(k)}={'•••' if _SECRET_PARAM_RE.search(k) and v else quote(v)}"
            for k, v in parse_qsl(parts.query, keep_blank_values=True))
        return urlunsplit(parts._replace(query=query))
    except ValueError:
        return url


def _mcp_server_public(s):
    """Shape a stored server for the client. The token is write-only — we only
    report whether one is set, never echo it back. The command is not a
    secret (it's what the user typed) so it round-trips, which is what lets
    the UI show what a stdio server actually runs.

    A builtin carries two extras: a description, since the user never typed a
    command line to recognise it by, and — for one that drives a browser — how
    far along the one-time Chromium download is, which is what the card shows
    in place of the command."""
    out = {
        'name': s.get('name', ''),
        'url': _redact_url(s.get('url', '')),
        'has_token': bool((s.get('token') or '').strip()),
        'enabled': s.get('enabled', True),
        'transport': s.get('transport') or mcp_client.HTTP,
        'command': s.get('command', ''),
    }
    # The header's *name* and the env var *names* aren't secrets and say what
    # a server is set up with; their values are, and stay server-side.
    if s.get('header'):
        out['header'] = s['header']
    if s.get('env') and not s.get('builtin'):
        out['env_keys'] = sorted(s['env'])
    for key in ('site', 'catalog'):
        if s.get(key):
            out[key] = s[key]
    if s.get('builtin'):
        out['builtin'] = True
        out['description'] = s.get('description', '')
        # The command is an absolute interpreter path we generated, not
        # something the user would recognise or should edit. Don't show it.
        out['command'] = ''
    if s.get('needs_browser'):
        out['browser'] = browser_setup.state()
    return out


def _mcp_user(explicit=None):
    """Whose on/off choices a request is about: the ?user= / "user" it named,
    else whoever this browser session is chatting as.

    Which servers *exist* is install-wide, but whether each is switched on is
    that user's own (src/mcp_client.py, "per-user selection") — so Settings
    lets you pick which user you're setting up rather than making you open
    their chat first. Returns (name, error_response); name is None with no
    error when nobody is selected at all, which is a readable list of the
    install defaults and no toggles, not a failure."""
    raw = explicit if explicit is not None else request.args.get('user')
    if raw:
        name = stored_name(raw)
        if not name or not user_exists(name):
            return None, (jsonify({'error': f'No such user: {raw}'}), 404)
        return name, None
    return current_user(), None


@app.route('/api/mcp', methods=['GET'])
def api_list_mcp():
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    name, error = _mcp_user()
    if error:
        return error
    try:
        servers = own_servers(name)
    except Exception as e:
        return _log_and_error(e, message=str(e))
    # `user` and `users` so the Settings list can say — and let you change —
    # whose switches are on screen.
    return jsonify({'servers': [_mcp_server_public(s) for s in servers],
                    'user': display_name(name), 'users': visible_users()})


@app.route('/api/mcp', methods=['POST'])
def api_add_mcp():
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    data = request.get_json(silent=True) or {}
    # Adding is install-wide; `user` only says whose switches the list coming
    # back should show, so the Settings page re-renders as the same person it
    # was already looking at.
    view_user, bad_user = _mcp_user(data.get('user'))
    if bad_user:
        return bad_user
    name = str(data.get('name', '')).strip()
    url = str(data.get('url', '')).strip()
    token = str(data.get('token', '')).strip()
    transport = str(data.get('transport', '') or mcp_client.HTTP).strip().lower()
    command = str(data.get('command', '')).strip()
    header = str(data.get('header', '') or '').strip()
    site = str(data.get('site', '') or '').strip().lower()
    catalog = str(data.get('catalog', '') or '').strip()
    raw_env = data.get('env') or {}
    if not isinstance(raw_env, dict):
        return jsonify({'error': 'env must be an object of NAME: value pairs.'}), 400
    env = {str(k).strip(): str(v if v is not None else '').strip() for k, v in raw_env.items()}
    env = {k: v for k, v in env.items() if k and v}

    if transport not in mcp_client.TRANSPORTS:
        return jsonify({'error': f"Transport must be one of: {', '.join(mcp_client.TRANSPORTS)}."}), 400
    if not name:
        return jsonify({'error': 'A name is required.'}), 400

    if transport == mcp_client.STDIO:
        # A stdio server is a command line this install would run. Where local
        # commands are switched off (mcp_client.stdio_disabled — a host running
        # other people's FreeClaws), refuse it at the door rather than saving
        # an entry that can only ever fail to start.
        if mcp_client.stdio_disabled():
            return jsonify({'error': "This FreeClaw doesn't run local MCP servers. "
                                     'Add one that speaks HTTP instead.'}), 403
        # A stdio server has no URL or bearer token — it's a local process, so
        # anything it needs to authenticate comes from the environment (see
        # the module docstring in src/mcp_client.py).
        url, token = '', ''
        if not command:
            return jsonify({'error': 'A command is required for a stdio server.'}), 400
        if any(c in command for c in _MCP_BAD_COMMAND_CHARS):
            return jsonify({'error': 'The command cannot contain single quotes or newlines. '
                                     'Use double quotes to wrap a path with spaces.'}), 400
        header = ''
        for key, val in env.items():
            if not _ENV_NAME_RE.match(key):
                return jsonify({'error': f"'{key}' isn't a valid environment variable name."}), 400
            if any(c in val for c in _MCP_BAD_CHARS):
                return jsonify({'error': f'The value for {key} contains unsupported characters (quotes or newlines).'}), 400
    else:
        command = ''
        # Environment variables mean nothing to a server we only reach over
        # the network.
        env = {}
        if header and not _HEADER_NAME_RE.match(header):
            return jsonify({'error': 'The header name can only contain letters, digits, dashes and underscores.'}), 400
        if header.lower() in ('content-type', 'accept', 'mcp-protocol-version', 'mcp-session-id'):
            return jsonify({'error': f"'{header}' is set by FreeClaw itself and can't carry the key."}), 400
        if not url:
            return jsonify({'error': 'A URL is required for an HTTP server.'}), 400
        if not re.match(r'^https?://', url, re.IGNORECASE):
            return jsonify({'error': 'URL must start with http:// or https://.'}), 400

    if site and not _SITE_RE.match(site):
        return jsonify({'error': 'The site must be a bare domain like example.com.'}), 400
    if catalog and not re.match(r'^[a-z0-9-]{1,40}$', catalog):
        catalog = ''

    for field, val in (('name', name), ('URL', url), ('token', token)):
        if any(c in val for c in _MCP_BAD_CHARS):
            return jsonify({'error': f'The {field} contains unsupported characters (quotes or newlines).'}), 400

    entry = {'name': name, 'url': url, 'token': token, 'enabled': True,
             'transport': transport, 'command': command}
    for key, val in (('header', header), ('env', env), ('site', site), ('catalog', catalog)):
        if val:
            entry[key] = val

    with config_lock:
        servers = own_servers()
        if any(s.get('name') == name for s in servers):
            return jsonify({'error': f"An MCP server named '{name}' already exists."}), 409
        servers.append(entry)
        try:
            save_own_servers(servers)
        except Exception as e:
            return _log_and_error(e, message=f'Could not save: {e}')

        # Verify the server is reachable and pick up its tool count now, so
        # the user gets immediate feedback instead of a silent no-op. For
        # stdio this is also what spawns the process for the first time, so a
        # bad command line surfaces here rather than mid-conversation.
        #
        # release() rather than clear_cache(): only this name's cache can be
        # stale (an earlier server that used the same URL or command), and
        # dropping every other server's live connection would interrupt
        # whatever anyone else's agent is in the middle of.
        mcp_client.release(entry)
        error = None
        tool_count = 0
        try:
            tool_count = len(mcp_client.list_tools(entry))
        except Exception as e:
            error = str(e)
            logger.exception("New MCP server '%s' (%s) unreachable at add time",
                             name, mcp_client.describe(entry))
        agent.refresh_tools()

    resp = {'ok': True, 'user': display_name(view_user), 'users': visible_users(),
            'servers': [_mcp_server_public(s)
                        for s in own_servers(view_user)],
            'tool_count': tool_count}
    if error:
        resp['warning'] = f"Saved, but couldn't reach the server yet: {error}"
    return jsonify(resp)


def _enabled_for_anyone(name):
    """Whether any FreeClaw user still has server `name` switched on."""
    for user in list_users():
        match = next((s for s in mcp_client.read_servers(user)
                      if s.get('name') == name), None)
        if match is not None and match.get('enabled', True):
            return True
    return False


# `path:` on every route that takes a server or provider name: a name is free
# text, and one with a slash in it ("https://…") never matched a plain <name>,
# so it could be added but never switched off or removed.
@app.route('/api/mcp/<path:name>', methods=['PATCH'])
def api_toggle_mcp(name):
    """Switch a server on or off **for one user**, without touching its saved
    URL/token — a server that's off is left out of that user's tool list (see
    load_mcp_tools in agent.py) while its config stays in .env untouched, so
    switching it back on later needs no re-entering of credentials.

    Per user, not per install: two people sharing a FreeClaw shouldn't have to
    share a tool set, and one of them wanting the browser shouldn't put twenty
    browser tools in front of the other's model on every turn. The `enabled`
    flag in .env stays what a user inherits until they choose, so nothing here
    writes it."""
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    data = request.get_json(silent=True) or {}
    if 'enabled' not in data:
        return jsonify({'error': "Body must include 'enabled'."}), 400
    enabled = bool(data.get('enabled'))
    user, error = _mcp_user(data.get('user'))
    if error:
        return error
    if not user:
        return jsonify({'error': 'Pick which user to switch this on for.'}), 400

    # Not under config_lock: that one guards read-modify-write of .env, and
    # this writes a per-user file instead (mcp_client.set_enabled takes its
    # own lock). Two users toggling at once no longer contend at all.
    servers = own_servers(user)
    match = next((s for s in servers if s.get('name') == name), None)
    if match is None:
        return jsonify({'error': 'No such MCP server'}), 404
    try:
        mcp_client.set_enabled(user, name, enabled)
    except Exception as e:
        return _log_and_error(e, message=f'Could not save: {e}')
    match['enabled'] = enabled

    # Switching a stdio server off has to actually stop its child process, not
    # just hide its tools — but only once nobody is left using it. Ending
    # someone else's server because this user stopped wanting it would break a
    # conversation they're in the middle of.
    if not enabled and not _enabled_for_anyone(name):
        mcp_client.release(match)
    elif (match.get('transport') or mcp_client.HTTP) != mcp_client.STDIO:
        # An http server has no child process to end, so release() here drops
        # its cached tool list and session and nothing else — cheap enough to
        # do on every toggle, and it is what makes switching a server off and
        # on a way to pick up tools that have changed behind it.
        #
        # Without it the tool list is cached for the life of the process:
        # list_tools() never expires an entry, and invalidate_tools() below
        # clears the assembled catalogue but not the per-server list it was
        # built from. A remote server that gained a tool was then invisible
        # until a restart, and toggling — the obvious thing to try — did
        # nothing, because the branch above is skipped whenever anyone else
        # still has the same server on.
        mcp_client.release(match)
    # Switching a browser-backed server on is what triggers its one-time
    # Chromium download, which is why FreeClaw's own install stays small.
    # start() returns straight away and the work continues on a background
    # thread; the card polls /api/mcp for the result. Its tools stay out of the
    # agent's list until that lands (see load_mcp_tools).
    browser = None
    if enabled and match.get('needs_browser'):
        browser = browser_setup.start()
    agent.invalidate_tools(user)

    resp = {'ok': True, 'user': display_name(user), 'users': visible_users(),
            'servers': [_mcp_server_public(s) for s in servers]}
    if browser and browser.get('status') == browser_setup.INSTALLING:
        resp['warning'] = browser.get('message')
    return jsonify(resp)


@app.route('/api/mcp/<path:name>', methods=['DELETE'])
def api_delete_mcp(name):
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    # Removing is install-wide too — `?user=` only picks whose switches the
    # list coming back should show.
    view_user, error = _mcp_user()
    if error:
        return error
    # A server FreeClaw ships with isn't the user's to remove — read_servers()
    # would put it straight back on the next page load, so deleting it would
    # look broken rather than forbidden. Switching it off is the way to be rid
    # of it, and that already takes its tools out of that user's list.
    if mcp_client.is_builtin(name):
        return jsonify({'error': f"'{name}' ships with FreeClaw and can't be removed. "
                                 "Switch it off instead."}), 400
    with config_lock:
        servers = own_servers()
        remaining = [s for s in servers if s.get('name') != name]
        if len(remaining) == len(servers):
            return jsonify({'error': 'No such MCP server'}), 404
        gone = next(s for s in servers if s.get('name') == name)
        try:
            save_own_servers(remaining)
        except Exception as e:
            return _log_and_error(e, message=f'Could not save: {e}')
        # Only this server's connections need dropping — and its child process
        # does need killing, or removing it would leave an orphan running with
        # nothing able to reach it.
        mcp_client.release(gone)
        # Nobody's on/off choice about a server that no longer exists is worth
        # keeping: re-adding the name later would otherwise come back switched
        # off for whoever had once switched it off, with nothing on screen to
        # explain why.
        mcp_client.forget_everywhere(name)
        agent.refresh_tools()
    return jsonify({'ok': True, 'user': display_name(view_user), 'users': visible_users(),
                    'servers': [_mcp_server_public(s)
                                for s in own_servers(view_user)]})


# ── APP STORE ────────────────────────────────────────────────
#
# The store itself is a page (templates/appstore.html) over the MCP routes
# above: installing is POST /api/mcp, removing is DELETE. What it adds is the
# catalog, and the icons the desktop shows for each installed server.

@app.route('/api/appstore/catalog', methods=['GET'])
def api_appstore_catalog():
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    return jsonify({'catalog': mcp_catalog.CATALOG})


# host -> (fetched_at, (bytes, mimetype) or None). A miss is retried after an
# hour; a hit is kept for the life of the process.
_icon_cache = {}
_ICON_MISS_TTL = 3600
_ICON_MAX_BYTES = 256 * 1024
_ICON_LINK_RE = re.compile(r'<link\b[^>]*>', re.IGNORECASE)
# Quoted or bare — plenty of generated sites write `rel=icon href=/x.ico`.
_ICON_ATTR_RE = re.compile(r"""\b(rel|href)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""", re.IGNORECASE)


def _icon_hosts():
    """Hosts this server will fetch an icon for: the catalog's sites, and the
    site or URL host of every configured MCP server. Nothing else — a free
    `?host=` would let any logged-in page make this machine fetch any address
    on its network."""
    hosts = set(mcp_catalog.SITES)
    for srv in mcp_client.read_servers():
        if srv.get('site'):
            hosts.add(srv['site'].lower())
        if srv.get('url'):
            try:
                host = urlsplit(srv['url']).hostname
            except ValueError:
                host = None
            if host:
                hosts.add(host.lower())
    return hosts


def _get_icon_bytes(url):
    resp = requests.get(url, timeout=(3, 4), stream=True,
                        headers={'User-Agent': 'Mozilla/5.0 (FreeClaw app icon)'})
    try:
        if resp.status_code != 200:
            return None
        ctype = (resp.headers.get('Content-Type') or '').split(';')[0].strip().lower()
        if not (ctype.startswith('image/') or ctype in ('application/octet-stream', 'image/x-icon')):
            return None
        data = resp.raw.read(_ICON_MAX_BYTES + 1, decode_content=True)
        if not data or len(data) > _ICON_MAX_BYTES:
            return None
        if ctype == 'application/octet-stream':
            ctype = 'image/x-icon'
        return data, ctype
    finally:
        resp.close()


def _find_icon(host):
    """The best icon `host` (or, failing that, its parent domain) publishes:
    a declared apple-touch-icon or icon from its home page, else /favicon.ico.
    None if there's nothing — the desktop then draws the name's first letter."""
    candidates = [host]
    labels = host.split('.')
    if len(labels) > 2:
        candidates.append('.'.join(labels[-2:]))
    for h in candidates:
        base = f'https://{h}/'
        links = []
        try:
            resp = requests.get(base, timeout=(3, 4), stream=True,
                                headers={'User-Agent': 'Mozilla/5.0 (FreeClaw app icon)'})
            try:
                if resp.status_code == 200 and 'html' in (resp.headers.get('Content-Type') or ''):
                    html = resp.raw.read(300_000, decode_content=True).decode('utf-8', 'replace')
                    base = resp.url or base
                    for tag in _ICON_LINK_RE.findall(html):
                        attrs = {m[0].lower(): m[1] or m[2] or m[3]
                                 for m in _ICON_ATTR_RE.findall(tag)}
                        rel = attrs.get('rel', '').lower()
                        if 'icon' in rel and attrs.get('href'):
                            # Bigger first: an apple-touch-icon is usually 180px,
                            # a plain icon often 16 or 32.
                            rank = 0 if 'apple-touch' in rel else 1
                            links.append((rank, urljoin(base, attrs['href'])))
            finally:
                resp.close()
        except requests.RequestException:
            pass
        links.sort(key=lambda x: x[0])
        for _, href in links + [(2, urljoin(base, '/favicon.ico'))]:
            if not href.startswith('https://') and not href.startswith('http://'):
                continue
            try:
                found = _get_icon_bytes(href)
            except requests.RequestException:
                found = None
            if found:
                return found
    return None


@app.route('/api/appstore/icon', methods=['GET'])
def api_appstore_icon():
    """An installed app's icon, fetched from its vendor's site here rather
    than by the page, so the list of what someone has installed isn't handed
    to a third-party favicon service."""
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    host = (request.args.get('host') or '').strip().lower()
    if not host or host not in _icon_hosts():
        return jsonify({'error': 'Unknown host'}), 404
    cached = _icon_cache.get(host)
    if cached is None or (cached[1] is None and time.time() - cached[0] > _ICON_MISS_TTL):
        try:
            found = _find_icon(host)
        except Exception:
            logger.exception("Couldn't fetch an icon for %s", host)
            found = None
        cached = (time.time(), found)
        _icon_cache[host] = cached
    if cached[1] is None:
        return jsonify({'error': 'No icon'}), 404
    data, ctype = cached[1]
    resp = Response(data, mimetype=ctype)
    resp.headers['Cache-Control'] = 'private, max-age=86400'
    # Only ever shown through <img>, but an SVG opened directly would run as a
    # page on this origin. It gets nothing to run with.
    resp.headers['Content-Security-Policy'] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    return resp


# ── LLM PROVIDERS (env-backed parallel lists) ────────────────
#
# User-defined OpenAI-compatible endpoints. Stored + read by agent.py
# (read_providers / providers_to_env), persisted the same single-quoted-JSON
# way MCP servers are. Reject the same characters MCP does so the round-trip
# through .env is safe (the api key is the risky field here).

def _provider_public(p):
    """Shape a stored provider for the client. The key is write-only — we
    only report whether one is set, never echo it back."""
    return {
        'name': p.get('name', ''),
        'url': p.get('url', ''),
        'model': p.get('model', ''),
        'has_key': bool((p.get('key') or '').strip()),
        'enabled': p.get('enabled', True),
        'api': p.get('api', 'chat'),
    }


@app.route('/api/providers', methods=['GET'])
def api_list_providers():
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    try:
        providers = own_providers()
    except Exception as e:
        return _log_and_error(e, message=str(e))
    return jsonify({'providers': [_provider_public(p) for p in providers]})


def _add_position(providers):
    """Where a newly added provider goes in the chain.

    Above the plan's provider on a hosted install, and at the end otherwise.

    The chain is tried top to bottom, so this decides which endpoint answers an
    ordinary turn. A key the subscriber brought costs them nothing per token;
    the included allowance is a fixed pot that runs out and then stops the
    agent working until the month turns over. Spending the free one first makes
    the allowance last, which is what somebody adding a free provider plainly
    wanted — nobody pastes four API keys in order to keep them in reserve.

    It is a default, not a policy: the list is drag-to-reorder and every entry
    has an on/off switch, so anyone who would rather have the better model
    answer first moves it back in two seconds. The rule is applied without
    exception, including to somebody who has already dragged the plan to the
    top — a provider added later still lands above it. That is the consistent
    reading of "your own keys come first", and one drag undoes it; making the
    add position depend on the current order would be the harder thing to
    predict.

    Ordering among the new ones is preserved, because each insert lands
    directly above the plan and therefore below the previous insert. Quick
    setup adds Groq, Cerebras, NVIDIA then OpenRouter, and that is the order
    they end up in.
    """
    for i, provider in enumerate(providers):
        if provider.get('plan'):
            return i
    return len(providers)


@app.route('/api/providers', methods=['POST'])
def api_add_provider():
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    data = request.get_json(silent=True) or {}
    name = str(data.get('name', '')).strip()
    url = str(data.get('url', '')).strip()
    key = str(data.get('key', '')).strip()
    model = str(data.get('model', '')).strip()
    # Which wire protocol to speak to this endpoint. Anything unrecognised
    # falls back to "chat", the dialect every OpenAI-compatible endpoint takes.
    api = str(data.get('api', 'chat')).strip()
    if api not in agent.PROVIDER_APIS:
        return jsonify({'error': f"Unknown api '{api}'."}), 400

    if not name or not url or not key:
        return jsonify({'error': 'Name, URL, and API key are all required.'}), 400
    if not re.match(r'^https?://', url, re.IGNORECASE):
        return jsonify({'error': 'URL must start with http:// or https://.'}), 400
    for field, val in (('name', name), ('URL', url), ('API key', key), ('model', model)):
        if any(c in val for c in _MCP_BAD_CHARS):  # same quote/newline rejects as MCP
            return jsonify({'error': f'The {field} contains unsupported characters (quotes or newlines).'}), 400

    with config_lock:
        providers = own_providers()
        if any(p.get('name') == name for p in providers):
            return jsonify({'error': f"A provider named '{name}' already exists."}), 409
        entry = {'name': name, 'url': url, 'key': key, 'model': model,
                 'enabled': True, 'api': api}
        providers.insert(_add_position(providers), entry)
        try:
            save_own_providers(providers)
        except Exception as e:
            return _log_and_error(e, message=f'Could not save: {e}')
        agent.forget_provider_capabilities()
    return jsonify({'ok': True, 'providers': [_provider_public(p) for p in providers]})


@app.route('/api/providers/<path:name>', methods=['PATCH'])
def api_toggle_provider(name):
    """Flip a provider's 'enabled' or 'api' without dropping its saved
    url/key/model. Either field alone is a valid body."""
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    data = request.get_json(silent=True) or {}
    if 'enabled' not in data and 'api' not in data:
        return jsonify({'error': "Body must include 'enabled' or 'api'."}), 400
    if 'api' in data and data.get('api') not in agent.PROVIDER_APIS:
        return jsonify({'error': f"Unknown api '{data.get('api')}'."}), 400
    with config_lock:
        providers = own_providers()
        match = next((p for p in providers if p.get('name') == name), None)
        if match is None:
            return jsonify({'error': 'No such provider'}), 404
        if 'enabled' in data:
            match['enabled'] = bool(data.get('enabled'))
        if 'api' in data:
            match['api'] = data['api']
        try:
            save_own_providers(providers)
        except Exception as e:
            return _log_and_error(e, message=f'Could not save: {e}')
        agent.forget_provider_capabilities()
    return jsonify({'ok': True, 'providers': [_provider_public(p) for p in providers]})


@app.route('/api/providers/reorder', methods=['POST'])
def api_reorder_providers():
    """Persist a new top-to-bottom order for the provider chain — this is
    the order _active_providers() (and so _create_completion's fallback
    chain) tries them in, so dragging a provider to the top makes it the
    one used first."""
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    data = request.get_json(silent=True) or {}
    order = data.get('order')
    if not isinstance(order, list) or not all(isinstance(n, str) for n in order):
        return jsonify({'error': "Body must include 'order' as a list of provider names."}), 400
    with config_lock:
        providers = own_providers()
        by_name = {p.get('name'): p for p in providers}
        # Providers named in `order` come first, in that order; anything not
        # named (shouldn't normally happen — the client always sends every
        # name it has) is appended after, in its existing order, so a stale
        # request can't silently drop a provider from the chain.
        reordered = [by_name[n] for n in order if n in by_name]
        seen = set(order)
        reordered += [p for p in providers if p.get('name') not in seen]
        try:
            save_own_providers(reordered)
        except Exception as e:
            return _log_and_error(e, message=f'Could not save: {e}')
        agent.forget_provider_capabilities()
    return jsonify({'ok': True, 'providers': [_provider_public(p) for p in reordered]})


@app.route('/api/providers/<path:name>', methods=['DELETE'])
def api_delete_provider(name):
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    with config_lock:
        providers = own_providers()
        remaining = [p for p in providers if p.get('name') != name]
        if len(remaining) == len(providers):
            return jsonify({'error': 'No such provider'}), 404
        try:
            # save_own_providers, not _write_env: on a hosted install the
            # subscriber's providers live in their own account file and .env
            # is the host's. Writing .env here removed nothing the caller
            # could see and published their whole list — keys included — to
            # every other account, since read_providers() feeds them all.
            # Every sibling route already goes through this helper.
            save_own_providers(remaining)
        except Exception as e:
            return _log_and_error(e, message=f'Could not save: {e}')
    return jsonify({'ok': True, 'providers': [_provider_public(p) for p in remaining]})


# ── VISION MODEL (single scalar, references a provider by name) ──

@app.route('/api/vision-model', methods=['GET'])
def api_get_vision_model():
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    return jsonify({'provider': own_vision_provider()})


@app.route('/api/vision-model', methods=['POST'])
def api_set_vision_model():
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    data = request.get_json(silent=True) or {}
    name = str(data.get('provider', '')).strip()
    # Checked against the list this session can actually see. Checking
    # agent.read_providers() meant checking the host's .env, which on a hosted
    # install holds none of the subscriber's providers — so every name they
    # could pick was rejected as "no such provider".
    if name and not any(p.get('name') == name for p in own_providers()):
        return jsonify({'error': f"No such provider: '{name}'."}), 400
    try:
        save_own_vision_provider(name)
    except Exception as e:
        return _log_and_error(e, message=str(e))
    return jsonify({'ok': True, 'provider': name})


# ── JEV (optional turn routing; see src/jev.py) ─────────────

@app.route('/api/jev', methods=['GET'])
def api_get_jev():
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    # Write-only, like provider keys: say whether one is set and how it ends —
    # enough to tell which key it is, never enough to use it.
    key = jev.api_key()
    return jsonify({'has_key': bool(key), 'hint': key[-4:] if len(key) >= 12 else ''})


@app.route('/api/jev', methods=['POST'])
def api_set_jev():
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    data = request.get_json(silent=True) or {}
    key = str(data.get('key', '')).strip()
    if any(c in key for c in "'\"\r\n "):
        return jsonify({'error': "That doesn't look like a Jev key."}), 400
    if key:
        # Tried before it's saved, so a typo is caught here rather than as
        # every turn quietly going out with every tool.
        ok, message = jev.check_key(key)
        if not ok:
            return jsonify({'error': message}), 400
    try:
        _write_env({jev.ENV_KEY: key})
    except Exception as e:
        return _log_and_error(e, message=str(e))
    # The fast browser (browser_do) is offered only with a key: rebuild the
    # tool lists so it appears or goes on the next message.
    agent.invalidate_tools()
    return jsonify({'ok': True, 'has_key': bool(key),
                    'hint': key[-4:] if len(key) >= 12 else ''})


# ── QUICK SETUP ──────────────────────────────────────────────
# Two keys (Jev and a model provider's) and FreeClaw is set up the way Talon
# runs it: see src/quick_setup.py for what that writes.

@app.route('/api/quick-setup', methods=['GET'])
def api_quick_setup_state():
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    return jsonify({**quick_setup.status(_read_env(), agent.read_providers(), jev.api_key()),
                    'composio': composio_apps.enabled()})


@app.route('/api/quick-setup', methods=['POST'])
def api_quick_setup():
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    data = request.get_json(silent=True) or {}
    preset = str(data.get('preset') or '')
    try:
        spec = quick_setup.PRESETS.get(preset)
        if spec is None:
            raise quick_setup.SetupError('Pick a provider to set up.')
        key = quick_setup.clean_key(data.get('key'), spec['label'])
        jev_key = str(data.get('jev_key') or '').strip()
        if jev_key:
            jev_key = quick_setup.clean_key(jev_key, 'Jev')
        composio_key = str(data.get('composio_key') or '').strip()
        if composio_key:
            composio_key = quick_setup.clean_key(composio_key, 'Composio')
    except quick_setup.SetupError as e:
        return jsonify({'error': str(e)}), 400
    # Both keys tried before anything is saved: a typo is caught here, not as
    # a first message that fails.
    ok, message = quick_setup.check_key(preset, key)
    if not ok:
        return jsonify({'error': message}), 400
    if jev_key:
        ok, message = jev.check_key(jev_key)
        if not ok:
            return jsonify({'error': message}), 400
    if composio_key:
        ok, message = composio_apps.check_key(composio_key)
        if not ok:
            return jsonify({'error': message}), 400
    try:
        with config_lock:
            providers, env, vision = quick_setup.plan(preset, key, agent.read_providers())
            updates = dict(agent.providers_to_env(providers))
            updates.update(env)
            updates[agent._VISION_PROVIDER_KEY] = vision
            if jev_key:
                updates[jev.ENV_KEY] = jev_key
            if composio_key:
                updates[composio_apps.KEY_ENV] = composio_key
            _write_env(updates)
    except quick_setup.SetupError as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        return _log_and_error(e, message=str(e))
    agent.invalidate_tools()
    return jsonify({'ok': True, **quick_setup.status(_read_env(), agent.read_providers(), jev.api_key()),
                    'composio': composio_apps.enabled()})


# ── THEMES AND THE EAGLE (src/themes.py) ────────────────────
# Every page goes out in the chosen theme: Talon's look, a holiday one on top,
# or FreeClaw's own; with the live 3D eagle in the chat's corner.

@app.after_request
def _apply_theme(resp):
    # A page the agent made keeps its own look (src/page_view.py).
    if resp.mimetype != 'text/html' or resp.direct_passthrough or resp.status_code >= 300 or 'X-FC-Page' in resp.headers:
        return resp
    if host_provides.provided('themes'):
        return resp
    try:
        body = resp.get_data(as_text=True)
        themed = themes.render(body)
        if themed != body:
            resp.set_data(themed)
    except Exception:                                    # noqa: BLE001 — the page as it was
        logger.exception("Couldn't apply the theme")
    return resp


if not host_provides.provided('themes'):   # the host's own stands in (src/host_provides.py)
    @app.route('/themes/<key>/<path:name>')
    def theme_file(key, name):
        if key not in themes.THEMES or themes.THEMES[key].get('classic'):
            return jsonify({'error': 'Not found'}), 404
        resp = send_from_directory(os.path.join(themes.THEMES_DIR, key), name, max_age=31536000)
        resp.headers['X-Content-Type-Options'] = 'nosniff'
        return resp


if not host_provides.provided('themes'):   # the host's own stands in (src/host_provides.py)
    @app.route('/eagle/talon-eagle.js')
    def eagle_bundle():
        resp = send_from_directory(themes.EAGLE_DIR, 'talon-eagle.js', mimetype='application/javascript',
                                   max_age=31536000)
        resp.headers['X-Content-Type-Options'] = 'nosniff'
        return resp


if not host_provides.provided('themes'):   # the host's own stands in (src/host_provides.py)
    @app.route('/api/theme', methods=['GET', 'POST'])
    def api_theme():
        """Settings → Theme: the theme, the eagle, the wordmark."""
        if not logged_in():
            return jsonify({'error': 'Unauthorized'}), 401
        if request.method == 'POST':
            data = request.get_json(silent=True) or {}
            updates = {}
            if 'theme' in data:
                key = str(data.get('theme') or '')
                if key not in themes.THEMES:
                    return jsonify({'error': 'No such theme.'}), 400
                updates[themes.ENV] = key
            if 'eagle' in data:
                if not isinstance(data['eagle'], bool):
                    return jsonify({'error': "'eagle' is true or false."}), 400
                updates[themes.EAGLE_ENV] = 'on' if data['eagle'] else 'off'
            if 'wordmark' in data:
                word = str(data.get('wordmark') or '').strip()
                if len(word) > 40 or any(c in word for c in '<>"&\'\r\n'):
                    return jsonify({'error': "That can't be the name on the screen."}), 400
                updates[themes.WORDMARK_ENV] = word
            if updates:
                with config_lock:
                    _write_env(updates)
        return jsonify({'theme': themes.selected(), 'themes': themes.picker(),
                        'eagle': os.environ.get(themes.EAGLE_ENV, 'on').strip().lower() not in ('0', 'off', 'false', 'no'),
                        'wordmark': os.environ.get(themes.WORDMARK_ENV, '').strip()})


# The chat page's MCP switches show the conversation's own list (src/tool_universe.py).
# A host's own versions of some features stand in for FreeClaw's (src/host_provides.py);
# the pages ask with host_provides('<name>').
@app.context_processor
def _host_provides_context():
    return {'host_provides': host_provides.provided}


if not host_provides.provided('tool_universe'):
    tool_universe.install_ui(app, STATIC_DIR, lambda: current_user(), lambda: logged_in())


# Connected apps: Composio's apps in the App Store on the install's own key, as
# one "Composio" MCP server per user beside every other (src/composio_apps.py).
def _write_composio_env(updates):
    with config_lock:
        _write_env(updates)
    agent.invalidate_tools()


if not host_provides.provided('composio'):
    composio_apps.install_ui(app, lambda: current_user(), lambda: logged_in(),
                             write_env=_write_composio_env, release=mcp_client.release)

# Settings → Permissions, and the steps a scheduled run kept for you
# (src/app_permissions.py, src/held_actions.py).
if not host_provides.provided('permissions'):
    app_permissions.install_routes(app, lambda: logged_in(), lambda: current_user(), user_exists)
    held_actions.install_routes(app, lambda: logged_in(), lambda: current_user(), user_exists, user_dir)

# Video calls with your agent (/call, src/video_calls.py), and take_picture on
# them (src/call_camera.py).
if not host_provides.provided('video_calls'):
    video_calls.install(app, lambda: logged_in(), lambda: current_user())
    call_camera.install(app, agent, lambda: logged_in(), lambda: current_user())


if not host_provides.provided('premium'):   # the host's own stands in (src/host_provides.py)
    @app.route('/api/premium', methods=['GET', 'POST'])
    def api_premium():
        """The Terra button: whether it's on for the current agent, and which
        model it is. No premium model set: {"model": null} and no button."""
        if not logged_in():
            return jsonify({'error': 'Unauthorized'}), 401
        name = current_user()
        folder = user_dir(name) if name else None
        if request.method == 'POST':
            on = (request.get_json(silent=True) or {}).get('on')
            if not isinstance(on, bool):
                return jsonify({'error': "Send JSON with 'on': true or false."}), 400
            if on and not premium.model():
                return jsonify({'error': 'No premium model is set (Settings → Advisor and Terra).'}), 400
            if not premium.switch(folder, on):
                return jsonify({'error': "Couldn't save that. Try again."}), 500
        m = premium.model()
        return jsonify({'model': m, 'label': premium.label(m) if m else None,
                        'on': bool(m) and premium.switched_on(folder),
                        'provider': premium.provider() or ''})


if not host_provides.provided('premium'):   # the host's own stands in (src/host_provides.py)
    @app.route('/api/premium/model', methods=['POST'])
    def api_premium_model():
        """Settings: the premium model, its label and its provider, by hand."""
        if not logged_in():
            return jsonify({'error': 'Unauthorized'}), 401
        data = request.get_json(silent=True) or {}
        updates = {}
        for field, env in (('model', premium.MODEL_ENV), ('label', premium.LABEL_ENV), ('provider', premium.PROVIDER_ENV)):
            if field in data:
                value = str(data.get(field) or '').strip()
                if any(c in value for c in "'\"\r\n") or (field == 'model' and ' ' in value):
                    return jsonify({'error': f"That doesn't look like a {field}."}), 400
                updates[env] = value
        if updates:
            with config_lock:
                _write_env(updates)
        m = premium.model()
        return jsonify({'model': m, 'label': premium.label(m) if m else None, 'provider': premium.provider() or ''})


if not host_provides.provided('advisor'):   # the host's own stands in (src/host_provides.py)
    @app.route('/api/advisor', methods=['GET', 'POST'])
    def api_advisor():
        """Settings → Advisor: whether it's on and its model (blank: each
        provider's own). Quick setup sets both; this is for doing it by hand."""
        if not logged_in():
            return jsonify({'error': 'Unauthorized'}), 401
        if request.method == 'POST':
            data = request.get_json(silent=True) or {}
            updates = {}
            if 'on' in data:
                if not isinstance(data['on'], bool):
                    return jsonify({'error': "'on' is true or false."}), 400
                updates[quick_setup.ADVISOR_ENV] = 'on' if data['on'] else 'off'
            if 'model' in data:
                model = str(data.get('model') or '').strip()
                if any(c in model for c in "'\"\r\n "):
                    return jsonify({'error': "That doesn't look like a model name."}), 400
                updates[quick_setup.ADVISOR_MODEL_ENV] = model
            if updates:
                with config_lock:
                    _write_env(updates)
        return jsonify({'on': advisor.enabled(), 'model': advisor.model() or ''})


# ── SERVER RESTART ───────────────────────────────────────────

# Exit code the process uses to mean "put me back", as opposed to "I am done".
#
# systemd (Restart=always) respawns on any exit code, so for that supervisor
# the value is arbitrary. The tray apps (windows/tray.py, mac/tray.py) are the
# ones that need to tell the difference: they also handle Quit, so an exit
# they cannot classify would either resurrect a server the user just closed or
# fail to bring back one that asked to restart.
RESTART_EXIT_CODE = 42


@app.route('/api/restart', methods=['POST'])
def api_restart():
    """Restart the server so config that isn't picked up live (SECRET_KEY,
    a newly-installed dependency, code pulled by update.sh) takes effect.

    Mechanism: the process simply exits with RESTART_EXIT_CODE, and whatever
    is supervising it brings it back within a few seconds — systemd with
    Restart=always / RestartSec=5 on Linux (see install.sh), the menu bar app
    on macOS, the tray app on Windows. No sudo, no shelling out to systemctl.
    The frontend polls until the server answers again, then reloads. If FreeClaw is being run WITHOUT a supervisor (e.g. a bare
    `python -m Flask.main` during development), nothing restarts it and the
    process just stops — the poll will time out with a clear message rather
    than silently hang."""
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    refusal = host_only()
    if refusal:
        return refusal

    def _exit_soon():
        # Give the HTTP response time to flush to the browser before the
        # worker dies; os._exit skips atexit/cleanup so the supervisor sees a
        # clean process gone and restarts it immediately.
        time.sleep(0.7)
        logger.info("Restart requested via /api/restart — exiting with %s for the "
                    "supervisor to respawn", RESTART_EXIT_CODE)
        os._exit(RESTART_EXIT_CODE)

    threading.Thread(target=_exit_soon, daemon=True).start()
    return jsonify({'ok': True})


# ── UPDATE ───────────────────────────────────────────────────
#
# "Update FreeClaw" in Settings. What that can mean depends entirely on how
# FreeClaw was installed, so install_kind() decides:
#
#   linux    A git checkout with a venv, supervised by systemd. update.sh is
#            right there, so run it and restart afterwards.
#   mac      A git checkout with a private interpreter, supervised by the menu
#            bar app. The same shape as linux, and the same path through this
#            code — only the script's name and its flag differ.
#   windows  A packaged tree with no git and no update script. The tray app is
#            the supervisor and the only thing that can replace files that are
#            currently in use, so the server exits with UPDATE_EXIT_CODE and
#            windows/tray.py fetches and runs the installer.

# Exit code meaning "replace me, then start me again", as opposed to
# RESTART_EXIT_CODE's "start me again". Only the Windows tray distinguishes
# them: everywhere else the update runs in place and ends with an ordinary
# restart, which is exactly why only Windows needs a second code.
UPDATE_EXIT_CODE = 43

# Repo root, one level up from Flask/.
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# The updater each platform ships, and the flag that tells it to leave the
# running server alone — this process *is* that server, and on both platforms
# stopping it would kill the update halfway through. See the comment on the
# flag in update.sh / update-mac.sh.
_UPDATE_SCRIPTS = {
    "linux": ("update.sh", "--no-service"),
    "mac": ("update-mac.sh", "--no-restart"),
}


def _update_script(kind):
    """(path, flag) for this kind of install, or (None, None)."""
    name, flag = _UPDATE_SCRIPTS.get(kind, (None, None))
    return (os.path.join(_REPO_ROOT, name) if name else None), flag


def _windows_install():
    """Whether this Windows process is a FreeClaw *install* rather than someone
    running the server out of a checkout.

    It matters because the Windows update is the one that cannot be undone from
    here: the server exits and something else has to bring it back. Under the
    tray that is guaranteed. Run by hand from a clone — `python -m Flask.main`
    in a terminal — nothing is supervising, so the button would simply make
    FreeClaw exit, and install.ps1 would then convert the developer's checkout
    into an install behind their back.

    Two ways to be sure, because one of them is newer than some installs:
    windows/tray.py stamps FC_SUPERVISOR into the environment of the server it
    spawns, and install.ps1 leaves .freeclaw-install in the install directory.
    """
    if (os.environ.get("FC_SUPERVISOR") or "").strip():
        return True
    return os.path.isfile(os.path.join(_REPO_ROOT, ".freeclaw-install"))


def install_kind():
    """Which kind of install this is: 'windows', 'mac', 'linux' or 'unknown'.

    Windows first, on os.name, because nothing below it is true there.

    macOS and Linux are told apart by sys.platform and then confirmed the same
    way: the install has to be a git checkout with its own updater sitting in
    it. install-mac.sh and install.sh both produce exactly that.

    'unknown' covers a native install that is not a git checkout — someone
    running `python -m Flask.main` out of a tarball, or inside a container they
    built themselves. No button, because there is no update script to run and
    nothing sensible to guess.
    """
    if os.name == "nt":
        return "windows" if _windows_install() else "unknown"
    kind = "mac" if sys.platform == "darwin" else "linux"
    script, _ = _update_script(kind)
    if script and os.path.isfile(script) and os.path.isdir(os.path.join(_REPO_ROOT, ".git")):
        return kind
    return "unknown"


UPDATABLE = ("linux", "mac", "windows")

# Progress for the run in flight. One update at a time, process-wide — it
# rewrites the install, so two at once would be two git checkouts and two pips
# racing over the same tree. `_update_lock` guards every field.
_update_lock = threading.Lock()
_update_state = {
    "running": False,
    "lines": [],      # captured stdout/stderr, oldest first
    "done": False,
    "ok": None,       # True/False once done
    "error": None,
}


def _update_append(line):
    with _update_lock:
        _update_state["lines"].append(line)


def _run_update_script(kind):
    """Run this platform's updater with its leave-the-server-alone flag, and
    record the output.

    That flag matters: this process is the thing the script would otherwise be
    stopping — see the long comment on it in update.sh and update-mac.sh. The
    restart is left to the browser, which calls /api/restart once the log shows
    a clean finish, so a failed update leaves the current version running
    rather than bouncing the server into whatever half-applied state it
    produced.
    """
    script, flag = _update_script(kind)
    try:
        proc = subprocess.Popen(
            ["bash", script, flag],
            cwd=_REPO_ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,   # one interleaved stream, in real order
            text=True,
            # The updaters print box-drawing characters and arrows, and a
            # `LANG=C` systemd unit would decode those as ASCII and raise
            # part-way through the log — losing the rest of an update that is
            # still running. errors="replace" keeps a stray byte from doing the
            # same.
            encoding="utf-8", errors="replace",
            bufsize=1,
            env={**os.environ, "TERM": "dumb"},
        )
    except OSError as e:
        logger.exception("Couldn't start %s", script)
        with _update_lock:
            _update_state.update(running=False, done=True, ok=False,
                                 error=f"Couldn't start {os.path.basename(script)}: {e}")
        return

    try:
        for line in proc.stdout:
            _update_append(_strip_ansi(line.rstrip("\n")))
        code = proc.wait()
    except Exception as e:
        logger.exception("%s failed while running", script)
        with _update_lock:
            _update_state.update(running=False, done=True, ok=False,
                                 error=str(e))
        return

    logger.info("%s finished with exit code %s", script, code)
    with _update_lock:
        _update_state.update(
            running=False, done=True, ok=(code == 0),
            error=None if code == 0
            else f"{os.path.basename(script)} exited with code {code}")


# The updaters write colour escapes unconditionally; they are meaningless in
# the browser and would show up as literal "[38;5;154m".
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _strip_ansi(text):
    return _ANSI_RE.sub("", text)


@app.route('/api/update/info', methods=['GET'])
def api_update_info():
    """What the Settings page needs to decide whether to draw the button."""
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    kind = install_kind()
    with _update_lock:
        running = _update_state["running"]
    return jsonify({
        'kind': kind,
        # Not "can this install update" but "may this session" — an account
        # gets no button rather than one that refuses when pressed.
        'supported': kind in UPDATABLE and not account(),
        'version': _read_version(),
        'running': running,
    })


def _read_version():
    try:
        with open(os.path.join(_REPO_ROOT, "VERSION"), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return None


@app.route('/api/update', methods=['POST'])
def api_update():
    """Start an update. The response says which shape it took, because the
    supported platforms behave differently from here:

      linux    202 + {'mode': 'script'} — poll /api/update/log, then restart.
      mac      the same, running update-mac.sh instead.
      windows  202 + {'mode': 'installer'} — the process is about to exit and
               the tray takes over; there is no log to poll.
    """
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    refusal = host_only()
    if refusal:
        return refusal

    kind = install_kind()
    if kind not in UPDATABLE:
        return jsonify({'error': _unsupported_message(kind), 'kind': kind}), 501

    if kind == "windows":
        def _exit_soon():
            time.sleep(0.7)   # let the response reach the browser first
            logger.info("Update requested via /api/update — exiting with %s so "
                        "the tray app can run the installer", UPDATE_EXIT_CODE)
            os._exit(UPDATE_EXIT_CODE)
        threading.Thread(target=_exit_soon, daemon=True).start()
        return jsonify({'ok': True, 'mode': 'installer'}), 202

    with _update_lock:
        if _update_state["running"]:
            return jsonify({'error': 'An update is already running.'}), 409
        _update_state.update(running=True, lines=[], done=False, ok=None,
                             error=None)

    threading.Thread(target=_run_update_script, args=(kind,), daemon=True,
                     name="freeclaw-update").start()
    return jsonify({'ok': True, 'mode': 'script'}), 202


def _unsupported_message(kind):
    if os.name == "nt":
        # The Windows update works by exiting and letting the tray reinstall,
        # so without the tray this button could only stop FreeClaw.
        return ("FreeClaw is running without its tray app, which is what applies "
                "an update here. Re-run the installer to update:  "
                "irm https://freeclaw.eedeb.dev/install.ps1 | iex")
    return ("This install has no update script — it is not a git checkout. "
            "Update it the same way you installed it.")


@app.route('/api/update/log', methods=['GET'])
def api_update_log():
    """Lines produced so far, from `offset` onwards.

    Polled rather than streamed: an update runs for minutes over a connection
    that a restart is going to break anyway, and an offset makes a dropped poll
    cost nothing — the next one asks for the same index again.
    """
    if not logged_in():
        return jsonify({'error': 'Unauthorized'}), 401
    try:
        offset = max(0, int(request.args.get('offset', 0)))
    except (TypeError, ValueError):
        offset = 0
    with _update_lock:
        lines = _update_state["lines"][offset:]
        return jsonify({
            'lines': lines,
            'offset': offset + len(lines),
            'running': _update_state["running"],
            'done': _update_state["done"],
            'ok': _update_state["ok"],
            'error': _update_state["error"],
        })


# ── PING SCHEDULER ───────────────────────────────────────────
#
# One daemon thread wakes every PING_POLL_SECONDS and delivers any pings
# whose time has arrived. Each user's pings live in their own ping.md (written
# by the agent's add_ping tool), one per line as "YYYY-MM-DD HH:MM - <action>",
# kept sorted soonest-first. A recurring ping carries its interval in the
# timestamp field — "YYYY-MM-DD HH:MM [daily] - <action>" — and is rescheduled
# instead of consumed. Delivering a ping runs a normal agent turn for that
# user with the action text as the prompt, then saves the conversation — so
# the exchange is already there the next time they open their chat.

PING_POLL_SECONDS = 30
_ping_scheduler_started = False
_ping_scheduler_start_lock = threading.Lock()


def _pop_due_pings(name, now):
    """Read this user's ping.md, take out every entry whose time is <= now, and
    return those due entries as (timestamp, repeat, action) triples, repeat
    being None for a one-off. Future entries —
    and any line whose timestamp genuinely can't be parsed — are written back
    untouched. A due entry carrying a repeat interval is written back at its
    next occurrence rather than dropped.

    We compare with <= (not ==) so a ping still fires if the exact minute's
    poll was missed (server busy, asleep, or only just restarted): any overdue
    ping runs on the next pass and is then removed. Timestamps are parsed with
    agent.parse_ping_time(), which accepts the off-format shapes models emit —
    a strict single-format parse here was silently skipping real pings. The
    caller holds this user's conversation lock, so this can't race add_ping
    rewriting the same file from a turn of theirs."""
    path = user_ping_path(name)
    with agent.ping_file_lock(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                lines = [ln for ln in f.read().splitlines() if ln.strip()]
        except FileNotFoundError:
            return []
        due, remaining = [], []
        for ln in lines:
            stamp, _, action = ln.partition(" - ")
            time_text, repeat = agent.split_ping_stamp(stamp)
            when = agent.parse_ping_time(time_text)
            if when is None:
                # Keep it (we can't know when it's meant to fire) but make the
                # skip visible — this is exactly the failure that hid before.
                logger.warning("Skipping unparseable ping for user=%s: %r", name, ln)
                remaining.append(ln)
            elif when <= now:
                due.append((time_text.strip(), repeat, action.strip()))
                if repeat:
                    # Rescheduled here, before delivery, so a turn that throws
                    # can't quietly end the recurrence — the next occurrence is
                    # already on disk by the time the agent runs. Missed
                    # intervals collapse into one, so a machine that was off for
                    # a week fires an hourly ping once, not 168 times.
                    nxt = agent.next_ping_time(when, repeat, now)
                    remaining.append(
                        agent.format_ping_line(nxt, repeat, action.strip()))
            else:
                remaining.append(ln)
        if due:  # only rewrite when we actually took something out
            # Sort before opening the file, not after: "w" truncates on open, so
            # anything that throws in here would take the remaining pings with it.
            remaining = agent.sort_ping_lines(remaining)
            with open(path, "w", encoding="utf-8") as f:
                f.write(("\n".join(remaining) + "\n") if remaining else "")
        return due


# A one-off ping whose delivery failed is tried once more after this long.
# Nearly every failure is every provider being rate-limited or unreachable at
# once, and both usually clear within minutes. Only once: a ping that fails
# twice is reported and dropped rather than retried forever.
PING_RETRY_DELAY = timedelta(minutes=5)
PING_RETRY_MARKER = "(retry) "


def _note_failed_ping(name, action, repeat, error):
    """Record a ping delivery that failed, where the user will see it.

    Called with the user's Session bound and its lock held (see
    _fire_due_pings). A one-off gets one retry, written back to ping.md; a
    repeating ping doesn't need one, its next occurrence is already there. The
    note goes into the conversation either way, so the reminder that didn't
    arrive is visible instead of simply absent."""
    retry_at = None
    try:
        if not repeat and not action.startswith(PING_RETRY_MARKER):
            retry_at = datetime.now() + PING_RETRY_DELAY
            path = user_ping_path(name)
            with agent.ping_file_lock(path):
                lines = agent.read_ping_lines(path)
                lines.append(agent.format_ping_line(retry_at, None, PING_RETRY_MARKER + action))
                agent.write_ping_lines(path, lines)
    except Exception:
        logger.exception("Couldn't requeue failed ping for user=%s", name)
        retry_at = None
    try:
        # The user-facing provider errors already end in a full stop.
        reason = (" ".join(str(error).split())[:300].rstrip(".")
                  or type(error).__name__)
        if retry_at:
            outcome = f"I'll try again at {retry_at.strftime('%H:%M')}."
        elif repeat:
            outcome = f"It repeats {repeat}, so the next one is still scheduled."
        else:
            outcome = "This was already a retry, so it won't be tried again."
        action_text = action[len(PING_RETRY_MARKER):] if action.startswith(PING_RETRY_MARKER) else action
        agent.get_messages().append({
            "role": "assistant",
            "content": (f"⚠️ A scheduled reminder didn't go through: \"{action_text}\" "
                        f"— {reason}. {outcome}"),
            "ts": datetime.now().strftime(agent.PING_TIME_FORMAT),
        })
        save_conversation(name, agent.get_messages())
    except Exception:
        logger.exception("Couldn't record failed ping for user=%s", name)


# How many users' scheduled tasks run at the same time. Each is a whole agent
# turn (a model, tools, perhaps a browser), so when a lot of them fall due
# together (everybody's "every morning at 8:00") they take turns rather than
# all starting at once. FC_PING_WORKERS changes it.
try:
    PING_WORKERS = max(1, int((os.getenv("FC_PING_WORKERS") or "3").strip()))
except ValueError:
    PING_WORKERS = 3
_ping_slots = threading.BoundedSemaphore(PING_WORKERS)
# Users whose due pings are being delivered right now.
_ping_delivering = set()
_ping_delivering_lock = threading.Lock()


def _fire_due_pings(wait=False):
    """One scheduler pass: take every user's due pings and hand each user's
    to a thread of its own to deliver.

    The pass itself waits on nobody. It used to deliver in line, holding each
    user's conversation lock in turn, so everything behind one user waited
    with it: a chat turn that ran for ten minutes (or sat on an approval
    card) delayed every later user's reminders by as long, and so did a
    scheduled task that took its time. Now a user who is mid-turn is passed
    over until the next pass (their ping stays in ping.md, still due), and a
    delivery runs beside the scheduler instead of inside it.

    `wait` blocks until the deliveries this pass started are done (tests)."""
    now = datetime.now()
    started = []
    for name in list_users():
        with _ping_delivering_lock:
            if name in _ping_delivering:
                continue
        if not _ping_slots.acquire(blocking=False):
            # Every worker is busy. Nothing has been taken out of ping.md for
            # the users not reached, so the next pass picks them up.
            break
        handed = False
        try:
            sess = sessions.for_user(name)
            # Their conversation lock, for the pop: it serialises this against
            # add_ping writing the same ping.md from a turn of theirs. Held by
            # a turn in progress, it would be a wait of unknown length.
            if not sess.lock.acquire(blocking=False):
                continue
            try:
                # `sessions.use()`: this thread walks every user in turn, so
                # the binding is scoped to each rather than left behind for
                # the next one to inherit.
                with sessions.use(sess):
                    due = _pop_due_pings(name, now)
            except Exception:
                logger.exception("Couldn't read pings for user=%s", name)
                continue
            finally:
                sess.lock.release()
            due = [entry for entry in due if entry[2]]
            # And what this user's watches found (src/watches.py), each a run
            # like a ping's.
            due += [(now.strftime(agent.PING_TIME_FORMAT), None, text) for text in watches.take_wakes(name)]
            if not due:
                continue
            with _ping_delivering_lock:
                _ping_delivering.add(name)
            worker = threading.Thread(target=_deliver_pings, args=(name, due),
                                      daemon=True, name=f"ping:{name}")
            worker.start()
            handed = True
            started.append(worker)
        finally:
            if not handed:
                _ping_slots.release()
    if wait:
        for worker in started:
            worker.join()


def _deliver_pings(name, due):
    """Run `name`'s due pings, one agent turn each, on this thread. They are
    already out of ping.md (_pop_due_pings)."""
    try:
        sess = sessions.for_user(name)
        # Their conversation lock across the deliveries: a chat turn of theirs
        # that started meanwhile finishes first, and none starts in the middle.
        with sess.lock, sessions.use(sess), app.app_context():
            for stamp, repeat, action in due:
                try:
                    activate_session(name)
                    # Armed for Stop, like a turn typed into the chat: a page
                    # watching this run has the same button.
                    cancellation.begin_turn(sess)
                    # Injected as a user turn, so the model acts on it and the
                    # bubble shows in the UI, and flagged ping=True so it skips
                    # the router's shortcuts (see agent._PING_SETTINGS). The
                    # header says when it was due as well as when it fired: a
                    # server that was asleep delivers late, and "your 8:00
                    # reminder" at 11:40 should say so rather than pretend.
                    # Read here, with the user bound, so a host that gives
                    # each account a clock of its own compares like with like.
                    fired = datetime.now().strftime(agent.PING_TIME_FORMAT)
                    # To the minute: one set "in 5 minutes" is kept to the second.
                    due_at = agent.parse_ping_time(stamp)
                    if due_at is not None:
                        stamp = due_at.strftime(agent.PING_TIME_FORMAT)
                    when = (f"due {stamp}, fired {fired}" if stamp != fired
                            else f"due {stamp}")
                    if repeat:
                        when += f", repeats {repeat}"
                    elif (not isinstance(action, watches.JustHappened)
                          and not agent.ping_is_fresh(user_ping_path(name),
                                                      action.removeprefix(PING_RETRY_MARKER))
                          and not action.removeprefix(PING_RETRY_MARKER).startswith("Routine: ")):
                        # Written hours or days ago, and acted on as written: "leave by
                        # 5:40", from an appointment that ends at 5:45. In the header,
                        # which the chat and Activity leave out.
                        # "everything": told only to look again, it searched the calendar for
                        # the one event it already knew about.
                        when += ("; you wrote this earlier, so first look again at whatever it depends on, and "
                                 "at everything on their calendar around now, not only what this is about: "
                                 "what they're in the middle of and when it ends")
                    # A check first (agent.run_ping_check): nothing to report
                    # means no turn, and no AI spent.
                    check, task = agent.split_ping_check(action)
                    found = ""
                    if check:
                        wake, found = agent.run_ping_check(name, check)
                        if not wake:
                            logger.info("Ping check for user=%s scheduled=%s: nothing to report", name, stamp)
                            continue
                    stamped = (f"{agent.PING_PREFIX} [{when}]: {task}"
                               + (f"\n\n{found}" if found else ""))
                    # Drained here rather than by agent.agent() so a chat page
                    # that's open can watch it happen (live_turns).
                    # And recorded for the Activity window (src/activity.py):
                    # nobody watched this turn, so what it did, and whether it
                    # wanted something only the user can give, is written down.
                    with live_turns.turn(name, stamped, "schedule") as live:
                        for _event in activity.observe(
                                live.watch(agent.agent_stream(user_input=stamped, ping=True)),
                                activity.path_for(name), "schedule", stamped, agent.get_messages,
                                server_of=functools.partial(_tool_server, name)):
                            pass
                        save_conversation(name, agent.get_messages())
                    logger.info("Delivered ping for user=%s scheduled=%s action=%r", name, stamp, action)
                except Exception as e:
                    # A failed turn must not wedge the scheduler or replay the
                    # same ping forever — it's already been removed from
                    # ping.md. But it mustn't vanish either: a reminder that
                    # silently never arrives is the fastest way to teach
                    # someone not to rely on reminders.
                    logger.exception("Ping delivery failed for user=%s scheduled=%s", name, stamp)
                    _note_failed_ping(name, action, repeat, e)
                finally:
                    cancellation.end_turn(sess)
    except Exception:
        logger.exception("Ping deliveries for user=%s ended early", name)
    finally:
        with _ping_delivering_lock:
            _ping_delivering.discard(name)
        _ping_slots.release()


# ── The Tasks window: scheduled tasks ────────────────────────
# ping.md, listed for the person: what's scheduled, when it next runs, and
# ways to add, change and remove one without asking the agent. Adding goes
# through agent.schedule_ping, the add_ping tool's own checks (a host's
# limits on it included), and every edit holds the file's lock, so the
# window can't undo the scheduler firing a ping at the same moment.

SCHEDULE_ACTION_MAX = 2000


def _schedule_entries(path):
    """ping.md as the window shows it, in file order (soonest first)."""
    out = []
    for ln in agent.read_ping_lines(path):
        stamp, sep, action = ln.partition(" - ")
        text, repeat = agent.split_ping_stamp(stamp)
        when = agent.parse_ping_time(text) if sep else None
        action = action.strip() if sep else ln.strip()
        retry = action.startswith(PING_RETRY_MARKER)
        if retry:
            action = action[len(PING_RETRY_MARKER):]
        out.append({'line': ln, 'when': when.strftime(agent.PING_TIME_FORMAT) if when else None,
                    'repeat': repeat, 'action': action, 'retry': retry})
    return out


def _schedule_fields(args):
    """(when, action, repeat) from the window's form. The action is folded
    onto one line: ping.md holds one task per line."""
    action = " ".join(str(args.get('action') or '').split())[:SCHEDULE_ACTION_MAX]
    repeat = str(args.get('repeat') or '').strip().lower() or None
    return str(args.get('when') or '').strip(), action, repeat


def _schedule_refusal(result):
    """schedule_ping's answer, as the window shows it: the first clause of
    its error, without the instructions written for the model."""
    if result.startswith("Already scheduled"):
        return "That task is already scheduled for that time."
    text = result[len("Error:"):].strip() if result.startswith("Error:") else result
    text = re.split(r"\s+[—–]\s+", text, maxsplit=1)[0].strip().rstrip(".")
    return (text[:1].upper() + text[1:] + ".") if text else "That couldn't be scheduled."


def _tool_server(user, tool_name):
    """The name of the MCP server behind `tool_name` for `user`, or None."""
    entry = agent.registry_for(user).get(tool_name)
    return (entry or {}).get("server", {}).get("name") if entry else None


# ── Activity ─────────────────────────────────────────────────
# What each agent did while nobody was watching (src/activity.py): scheduled
# tasks that ran, how each went, and anything left waiting on the user. One
# agent per request, through the same check the file and schedule routes use;
# the Tasks window asks for each agent in /api/users and shows them together.

@app.route('/activity')
def activity_page():
    """The Tasks window's Activity tab (it used to be a window of its own)."""
    args = {'tab': 'activity'}
    if request.args.get('user'):
        args['user'] = request.args['user']
    return redirect(url_for('schedule_page', **args))


@app.route('/api/activity', methods=['GET', 'DELETE'])
def api_activity():
    """GET: this agent's entries, newest first, and how many are newer than
    ?since= (a Unix time; the sidebar's badge). DELETE: clear them."""
    name, err = _files_user(request.args.get('user') or current_user() or '')
    if err:
        return err
    path = activity.path_for(name)
    if request.method == 'DELETE':
        activity.clear(path)
        return jsonify({'ok': True})
    entries = sorted(activity.read(path), key=lambda e: e.get('ts') or 0, reverse=True)
    try:
        since = float(request.args.get('since') or 0)
    except ValueError:
        since = 0.0
    return jsonify({'entries': entries[:150],
                    'new_count': sum(1 for e in entries if (e.get('ts') or 0) > since) if since else 0})


@app.route('/schedule')
def schedule_page():
    if not logged_in():
        return redirect(url_for('login'))
    asked = request.args.get('user', '')
    _name, err = _files_user(asked or current_user() or '')
    if err:
        return redirect(url_for('index'))
    # The Tasks window: Activity, Scheduled and Routines in one.
    tab = request.args.get('tab', '')
    return render_template('schedule.html', user=asked or _name, routines=routines.catalog(),
                           tab=tab if tab in ('activity', 'scheduled', 'watching', 'routines') else '')


@app.route('/api/watches', methods=['GET', 'POST', 'DELETE'])
def api_watches():
    """The pages this agent is watching (src/watches.py): GET lists them, POST
    adds one or, given an id, looks at it now, DELETE stops one."""
    args = request.args if request.method in ('GET', 'DELETE') else (request.get_json(silent=True) or {})
    name, err = _files_user(args.get('user') or '')
    if err:
        return err
    if request.method == 'POST' and args.get('id'):
        watches.due_now(name, str(args['id']))
    elif request.method == 'POST':
        with sessions.use(sessions.for_user(name)):
            made, why = watches.add(name, args.get('url'), args.get('looking_for'), args.get('name'))
        if made is None:
            return jsonify({'error': why[:1].upper() + why[1:] + '.'}), 400
    elif request.method == 'DELETE':
        watches.remove(name, str(args.get('id') or ''))
    return jsonify({'watches': [watches.public(w) for w in watches.read(name)],
                    'max': watches.limits(name)['max'], 'every': watches.limits(name)['every']})


@app.route('/api/schedule', methods=['GET', 'POST', 'PUT', 'DELETE'])
def api_schedule():
    """The window's list (GET), add (POST), change (PUT, naming the line it
    replaces) and remove (DELETE, the same). A line that's no longer there —
    it just fired, or the agent changed it — is a 409 with the list as it is
    now, which the window shows."""
    args = request.args if request.method in ('GET', 'DELETE') else (request.get_json(silent=True) or {})
    name, err = _files_user(args.get('user') or '')
    if err:
        return err
    path = user_ping_path(name)
    folder = os.path.dirname(path) + os.sep
    # Bound to this profile, so "now" is theirs, as it is in their turns (a
    # host can give each account a clock of its own).
    with sessions.use(sessions.for_user(name)):
        if request.method == 'POST':
            when, action, repeat = _schedule_fields(args)
            result = agent.schedule_ping(folder, when, action, repeat)
            if not result.startswith("Scheduled for"):
                return jsonify({'error': _schedule_refusal(result)}), 400
        elif request.method in ('PUT', 'DELETE'):
            line = str(args.get('line') or '')
            with agent.ping_file_lock(path):
                lines = agent.read_ping_lines(path)
                if line not in lines:
                    return jsonify({'error': "That task just ran or was changed, so here's the list as it is now.",
                                    'tasks': _schedule_entries(path)}), 409
                kept = list(lines)
                kept.remove(line)
                agent.write_ping_lines(path, kept)
                if request.method == 'PUT':
                    when, action, repeat = _schedule_fields(args)
                    result = agent.schedule_ping(folder, when, action, repeat)
                    if not result.startswith("Scheduled for"):
                        agent.write_ping_lines(path, lines)       # as it was
                        return jsonify({'error': _schedule_refusal(result)}), 400
        return jsonify({'now': datetime.now().strftime(agent.PING_TIME_FORMAT),
                        'repeats': list(agent.PING_REPEATS), 'tasks': _schedule_entries(path)})
# How often the background thread re-checks that nothing under static/ has
# grown an execute bit. The mount options are the enforcement on a hosted box;
# this catches the cases a mount cannot — a self-hosted install on an ordinary
# filesystem, a tree restored from a backup that kept its modes, or an agent
# that was approved to run `chmod +x` on its own working file.
EXEC_SWEEP_SECONDS = 3600
_last_exec_sweep = 0.0


def _sweep_exec_bits():
    global _last_exec_sweep
    now = time.monotonic()
    if now - _last_exec_sweep < EXEC_SWEEP_SECONDS:
        return
    _last_exec_sweep = now
    fixed = uploads.harden_tree(STATIC_DIR)
    if fixed:
        logger.warning("Removed execute/setuid bits from %d file(s) under %s",
                       fixed, STATIC_DIR)


def _ping_scheduler_loop():
    while True:
        try:
            _fire_due_pings()
        except Exception:
            logger.exception("Ping scheduler pass crashed")
        try:
            _sweep_exec_bits()
        except Exception:
            logger.exception("Execute-bit sweep crashed")
        agent.ping_wake.wait(PING_POLL_SECONDS)
        agent.ping_wake.clear()


def _watch_loop():
    """Looks at watched pages (src/watches.py), on a thread of its own: a slow
    site mustn't hold up anyone's reminders."""
    while True:
        try:
            watches.run_due(list_users(), lambda name: sessions.use(sessions.for_user(name)))
        except Exception:
            logger.exception("Watch pass crashed")
        time.sleep(PING_POLL_SECONDS)


def start_ping_scheduler():
    """Start the background ping thread exactly once per process."""
    global _ping_scheduler_started
    with _ping_scheduler_start_lock:
        if _ping_scheduler_started:
            return
        _ping_scheduler_started = True
    threading.Thread(target=_ping_scheduler_loop, daemon=True, name="ping-scheduler").start()
    threading.Thread(target=_watch_loop, daemon=True, name="watch-checker").start()
    logger.info("Ping scheduler started (polling every %ss)", PING_POLL_SECONDS)
    # Here because this is what every way of running the app calls once at
    # startup: sub-agents the last run left behind are reported and cleared.
    try:
        if subagents.recover():
            logger.info("Reported sub-agents a restart cut off")
    except Exception:
        logger.exception("Couldn't clear sub-agents left from the last run")


if __name__ == '__main__':
    # FC_DEBUG=0 turns off the reloader and the interactive debugger. Defaults
    # to on, so running this by hand during development behaves as before; every
    # supervisor sets it to 0, because the reloader forks a second process and
    # would leave the supervisor watching the wrong one.
    debug = os.getenv("FC_DEBUG", "1").strip().lower() not in ("0", "false", "no", "off")

    # debug=True runs Werkzeug's reloader, which re-execs this module in a
    # child process; only that child has WERKZEUG_RUN_MAIN set. Start the
    # scheduler there so pings aren't fired twice (once per process). With the
    # reloader off there is only ever one process and WERKZEUG_RUN_MAIN is
    # never set, so start it directly or pings would never fire at all.
    if not debug or os.environ.get("WERKZEUG_RUN_MAIN") == "true":
        start_ping_scheduler()
        # Same one-process-only guard: under the reloader this would otherwise
        # run in both the parent and the child. No-op unless FC_TELEMETRY=1.
        telemetry.maybe_send_install_ping()

    # 0.0.0.0 by default because reaching your own FreeClaw from a phone on
    # the same wifi is the point of self-hosting one — /chat?user=… is
    # documented as an ip:6767 address. That default is wrong the moment the
    # box has a public address and an nginx in front of it: the proxy talks to
    # loopback, so a 0.0.0.0 bind adds nothing except a second way in that
    # skips TLS, the rate limits and every security header. FC_BIND is how a
    # deployment says so; every unit file on a hosted box sets it.
    bind = (os.getenv("FC_BIND") or "0.0.0.0").strip()
    port = int((os.getenv("FC_PORT") or "6767").strip())
    app.run(host=bind, port=port, debug=debug)