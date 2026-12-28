"""Minimal Model Context Protocol (MCP) client for FreeClaw.

Speaks two transports, both JSON-RPC 2.0 and both without an external MCP SDK:

  * **http** — Streamable HTTP: one POST per message, the response arriving
    either as a JSON body or an SSE `text/event-stream`. Leans only on
    `requests`, which FreeClaw already depends on.
  * **stdio** — a locally spawned child process, newline-delimited JSON on its
    stdin/stdout. This is how most of the MCP ecosystem actually ships
    (`npx …`, `uvx …`), so it's what makes the published servers reachable.
    Children inherit FreeClaw's environment, already populated from `.env` by
    `load_dotenv()`, so a server wanting e.g. `GITHUB_TOKEN` is configured by
    putting that key in `.env` rather than through a second mechanism here.

Server definitions live in `.env` as parallel JSON lists (MCP_NAMES, _URLS,
_TOKENS, _ENABLED, _TRANSPORTS, _COMMANDS, _EXTRAS) so they're editable by hand
or from the web UI. `read_servers()` parses those into
`{"name","url","token","enabled","transport","command",...}` dicts and
`servers_to_env()` reverses it. MCP_EXTRAS holds one object per server for the
optional fields — see EXTRA_FIELDS. Entries saved before a field existed keep the
old behaviour — no MCP_ENABLED means enabled, no MCP_TRANSPORTS means http —
so an existing install is untouched.

Which of those servers is switched *on* is a per-FreeClaw-user choice stored
outside `.env` — see "per-user selection" below, and pass `read_servers(user)`
to get one person's view of the list.

`list_tools()` / `call_tool()` dispatch on the transport, so callers never have
to care which kind of server they're holding.
"""

import atexit
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import uuid

import requests

import src.dev_server as dev_server
import src.shell as shell
from src.logging_setup import get_logger

logger = get_logger(__name__)


# `.env` lives at the repo root (one level up from this src/ folder), the same
# place Flask/main.py reads and writes it.
ENV_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"
)

# The parallel lists we persist under.
NAMES_KEY = "MCP_NAMES"
URLS_KEY = "MCP_URLS"
TOKENS_KEY = "MCP_TOKENS"
ENABLED_KEY = "MCP_ENABLED"
TRANSPORTS_KEY = "MCP_TRANSPORTS"
COMMANDS_KEY = "MCP_COMMANDS"
EXTRAS_KEY = "MCP_EXTRAS"

# The optional per-server fields, stored together in one MCP_EXTRAS object
# rather than as a parallel list each, since most servers have none of them:
#   header  — send the token in this header instead of `Authorization: Bearer`
#             (Composio wants `x-consumer-api-key`, Context7 `CONTEXT7_API_KEY`)
#   env     — {VAR: value} set for a stdio child only, so a key one server
#             needs doesn't have to go in the environment every process sees
#   site    — the vendor's website, where the desktop gets the app's icon
#   catalog — which App Store entry it was installed from, if any
EXTRA_FIELDS = ("header", "env", "site", "catalog")

HTTP = "http"
STDIO = "stdio"
TRANSPORTS = (HTTP, STDIO)


# ── servers that ship with FreeClaw ──────────────────────────
#
# A builtin is an ordinary stdio server the user never has to add: it's always
# in the MCP list, and the only thing `.env` stores for it is whether it's
# switched on. The command, the environment and the tools we hold back are
# defined here rather than persisted, so an entry saved by an older FreeClaw
# can't pin a stale command line across an update.
#
# They ship disabled. A browser is a large dependency and a wide new path for
# the agent to reach the network through, so switching it on is the user's
# decision, not a side effect of installing FreeClaw.

BUILTIN_SERVERS = [
    {
        "name": "browser",
        "can": "use a real web browser: open sites, read them, fill forms, sign in, add to carts",
        "transport": STDIO,
        # `-m` against sys.executable rather than a console script: on Linux
        # FreeClaw runs out of a venv whose bin/ isn't necessarily on the
        # child's PATH, while sys.executable always points at the interpreter
        # that has playwright installed. The server is FreeClaw's own
        # (src/browser_server.py): screenshots the model points at, and a live
        # view of it in the Browser app.
        "command": f'"{sys.executable}" -m src.browser_server',
        "description": "A web browser the agent drives by screenshot. Watch it live in the "
                       "Browser app.",
        # Tools don't work until `playwright install chromium` has run; see
        # src/browser_setup.py, which the enable path drives.
        "needs_browser": True,
        "builtin": True,
        # Internal to FreeClaw's fast loop (agent.browser_do), never offered.
        "exclude_tools": ["fast_step", "warm", "look"],
    },
    {
        "name": "discord",
        "transport": STDIO,
        "command": f'"{sys.executable}" -m src.discord_mcp',
        "description": "Message the person on Discord — for pings that should reach them.",
        # Offered only to a FreeClaw user whose account has been linked from
        # Discord (`for_user` below adds the profile the bot recorded). Without
        # a link there is nobody to send to, and a tool that can only fail is
        # worse than no tool: the model tries it, reads the error and tries
        # again.
        "needs_discord": True,
        "builtin": True,
    },
    {
        "name": "setup-wizard",
        "transport": STDIO,
        "command": f'"{sys.executable}" -m src.setup_mcp',
        "description": "Set this account up: check what is configured, create "
                       "their agent, add an MCP server.",
        # Offered to the setup wizard profile alone (`_visible_builtins`). Its
        # tools create profiles and change account-wide configuration, which is
        # the wizard's job for the length of one onboarding and nobody else's
        # afterwards — and a tool the model can see is a tool it will reach for.
        "needs_wizard": True,
        "builtin": True,
    },
    {
        "name": "developer",
        "can": "write and run code: build apps, games, websites and tools, and publish them with a link",
        "transport": STDIO,
        # FreeClaw's own (src/dev_server.py): files, search and a run tool in
        # each user's projects folder, the same one the Developer app edits.
        "command": f'"{sys.executable}" -m src.dev_server',
        "description": "GitHub repos: clone, commit, push and open pull requests. Writing and "
                       "running code is built in and always on; this switch is for GitHub.",
        # for_user() hands each user their own workspace.
        "workspace": True,
        "builtin": True,
        # Unlike the browser, on unless someone switches it off: there's
        # nothing to download, and `run` asks before anything runs, exactly
        # like the bash tool. An install that doesn't want it at all sets
        # FC_DISABLE_DEVELOPER (dev_server.disabled), which takes it out of
        # the list entirely — see _merge_builtins.
        "default_enabled": True,
    },
]

# Builtins that shipped under another name. A stored entry or a user's on/off
# choice under the old name carries over to the new one, so an update doesn't
# switch anyone's browser off; the old entry itself is then dropped, since its
# saved command runs a module that no longer exists.
LEGACY_BUILTIN_NAMES = {"shadow-web": "browser"}

BUILTIN_NAMES = frozenset(s["name"] for s in BUILTIN_SERVERS)


def is_builtin(name):
    """Whether `name` is one of the servers FreeClaw ships with. Those can be
    toggled but not deleted or overwritten."""
    return name in BUILTIN_NAMES


def stdio_disabled():
    """Whether this install refuses to spawn stdio MCP servers it didn't ship.

    A stdio server is a command line the user supplies and FreeClaw runs, which
    is a shell by another name: an install that has switched the bash tool off
    (shell.bash_disabled) but still spawns arbitrary stdio servers has switched
    nothing off. `FC_DISABLE_STDIO_MCP=1` is what a multi-tenant host sets
    alongside it. The servers FreeClaw ships are exempt — their command lines
    come from BUILTIN_SERVERS, not from anyone using the product.

    Process environment only, so a `.env` inside the instance cannot lift it."""
    return os.getenv("FC_DISABLE_STDIO_MCP", "").strip().lower() in ("1", "true", "yes", "on")


def for_user(server, user):
    """`server` with this FreeClaw user's browser logins bound to it.

    Only does anything for a server that drives a browser; everything else is
    returned untouched, so callers can apply it blindly.

    The mechanism is `_sig()` below: a stdio server's identity includes its
    overridden environment, so handing two users two different
    FC_BROWSER_STORAGE_STATE paths gets them two separate child processes
    holding two separate cookie jars — without a per-user process registry
    existing anywhere. That isolation is the whole reason this is applied at
    call time rather than baked into BUILTIN_SERVERS: a storage_state is a live
    credential, and one shared child would mean every FreeClaw user browsing as
    whoever signed in last.

    The path is passed whether or not the file exists yet (the child loads
    nothing from a missing one). It used to be left out until there were
    logins, but then the first save changed the child's `_sig` — and the
    person who had just signed in, in the agent's own browser, had it torn
    down under them and a fresh one started on the next tool call."""

    if server.get("needs_discord"):
        # The link is per FreeClaw user and lives with the Discord bot, not
        # here — this only passes along which profile is asking. Unlinked, the
        # server is dropped from the list entirely.
        import src.discord_link as discord_link
        if not discord_link.linked(user):
            return None
        out = dict(server)
        out["env"] = {**(server.get("env") or {}), "FC_DISCORD_PROFILE": user}
        return out

    if server.get("needs_wizard"):
        # Which account the wizard may act on, decided here and passed in the
        # environment — so it is the app that says whose account this is and
        # not the model, which can put anything it likes in a tool call.
        import src.accounts as accounts
        import src.wizard as wizard
        if not wizard.is_wizard(user):
            return None
        out = dict(server)
        out["env"] = {**(server.get("env") or {}),
                      "FC_WIZARD_PROFILE": user,
                      "FC_WIZARD_ACCOUNT": accounts.split(user)[0] or ""}
        return out

    if server.get("workspace"):
        return _with_workspace(server, user)

    if not server.get("needs_browser"):
        return server
    # Imported here rather than at module scope: browser_profiles imports the
    # logger, and mcp_client is imported by agent.py during startup before that
    # is necessarily configured.
    import src.browser_profiles as browser_profiles

    path = browser_profiles.state_path(user)
    if not path:
        return server
    # The user's name always, so every user has a browser of their own: it's
    # what the Browser app's live view of the agent is filed under
    # (src/browser_live.py), and one browser shared by everyone signed out
    # would show each of them the others' browsing.
    env = {**(server.get("env") or {}), "FC_BROWSER_USER": user.strip(),
           "FC_BROWSER_STORAGE_STATE": path}
    # Where its download tool saves: this user's own files (the folder their file tools read).
    files = _browser_downloads(user)
    if files:
        env["FC_BROWSER_DOWNLOAD_DIR"] = files
    return {**server, "env": env}


def _browser_downloads(user):
    """`user`'s files folder, or "" for a name that isn't one path segment."""
    user = (user or "").strip()
    if not prefs_path(user):
        return ""
    # A sub-agent's files are its main agent's (the same folder as its Developer one).
    return os.path.join(STATIC_ROOT, _workspace_owner(user), "files")


def _workspace_owner(user):
    """Whose projects folder `user` works in: a sub-agent's is its main
    agent's (src/subagents.py), the same folder its file tools use, so the
    projects it was started to look at are there. Anyone else's is their own."""
    try:
        import src.subagents as subagents
        parent = ((subagents.info(user) or {}).get("parent") or "").strip()
    except Exception:                                    # noqa: BLE001 — its own, when unsure
        return user
    # And only a parent its name was made from (subagents._child_name), so a
    # marker can never lend one agent another's folder.
    m = re.match(r"^(.+?)-subagent-\d+$", user)
    if not (parent and m and parent != user and parent.startswith(m.group(1).rstrip())
            and prefs_path(parent)):
        return user
    return parent


def _with_workspace(server, user):
    """The Developer server bound to `user`'s projects folder,
    static/<user>/files/projects/. A child per user for the same reason as the
    browser's (`_sig` keys on the environment): one shared child would let
    one user's agent read and run another's code. No user, or a name that
    isn't a single path segment, gets no workspace, and its tools say so."""
    user = (user or "").strip()
    if not prefs_path(user):
        return server
    path = os.path.join(STATIC_ROOT, _workspace_owner(user), "files", "projects")
    import src.workbench as workbench
    # FC_DEV_USER and FC_DEV_TOOLS_SOCKET: so a run can use this user's
    # connected apps through src/workbench.py, as this user and no other
    # (dev_server.RunTools stamps every request with it).
    env = {**(server.get("env") or {}), "FC_DEV_WORKSPACE": path, "FC_DEV_USER": user,
           "FC_DEV_TOOLS_SOCKET": workbench.socket_path()}
    token = github_token(user)
    if token:
        # For the Developer server's git tools only (src/dev_git.py); it
        # never reaches code the user runs (dev_server.spawn drops it).
        env["FC_DEV_GITHUB_TOKEN"] = token
    return {**server, "env": env}


GITHUB_MCP_HOST = "api.githubcopilot.com"


def github_token(user):
    """The token from `user`'s GitHub connection (App Store → GitHub), or "".
    Off or on, it's the token they gave FreeClaw for their repos."""
    try:
        servers = read_servers(user)
    except Exception:                                    # noqa: BLE001 — no git, then
        return ""
    for s in servers:
        url = (s.get("url") or "").lower()
        if s.get("catalog") == "github" or GITHUB_MCP_HOST in url:
            token = (s.get("token") or "").strip()
            if token:
                return token
    return ""


def developer_projects(user, limit=20):
    """The project folders in `user`'s Developer workspace (its top-level
    folders), so a request that names one — "my minecraft game" — can be told
    apart from one about the real thing. Doesn't create the workspace."""
    server = _with_workspace({"workspace": True}, user)
    path = (server.get("env") or {}).get("FC_DEV_WORKSPACE")
    try:
        names = sorted((n for n in os.listdir(path)
                        if not n.startswith(".") and os.path.isdir(os.path.join(path, n))
                        and not os.path.islink(os.path.join(path, n))), key=str.lower)
    except (OSError, TypeError):
        return []
    return names[:limit]


def developer_workspace(user):
    """`user`'s Developer workspace, or None for a bad name. Created on the
    way, so the app's file list never comes up without it."""
    server = _with_workspace({"workspace": True}, user)
    path = (server.get("env") or {}).get("FC_DEV_WORKSPACE")
    if path:
        os.makedirs(path, exist_ok=True)
    return path

PROTOCOL_VERSION = "2025-06-18"
CLIENT_INFO = {"name": "FreeClaw", "version": "1.0"}

# Ceiling on one image's base64, ~7MB — comfortably above a full-screen
# screenshot (a 1280px-wide JPEG is around 90KB) and below the request size a
# provider will take.
MAX_IMAGE_B64 = 7_000_000


class ToolText(str):
    """A tool result's text, with any images the tool returned carried
    alongside it as `data:` URLs.

    A `str` subclass rather than a (text, images) pair because a tool result is
    a string everywhere else in FreeClaw: it's returned through the thirty-odd
    exits of agent._run_tool, streamed to the page as a `tool_result` event,
    and stored as a message's `content`. Subclassing leaves every one of those
    working unchanged and lets the one place that cares —
    agent._append_tool_response — pick the images up. Anything that builds a
    new string from it (an f-string, a slice) drops them, which is the right
    default: the text no longer describes the same result."""

    # Class-level default so the attribute is always there, including on an
    # instance str machinery built without going through __new__.
    images = ()

    def __new__(cls, text, images=()):
        obj = super().__new__(cls, text)
        obj.images = tuple(images)
        return obj


# tools/list results cached by _sig(server) so rebuilding the agent's tool
# list (which can happen on every conversation reset) doesn't re-hit every
# server each time. Cleared with clear_cache() when the server list changes.
_tool_cache = {}

# MCP session ids cached by _sig(server) so we don't pay a full
# initialize + notifications/initialized round trip before every single
# tools/call. Reused until the server rejects it (see _call_with_session).
_session_cache = {}

# Shared connection pool across all requests to all MCP servers, so repeat
# calls to the same server reuse an existing TCP/TLS connection instead of
# renegotiating one every time.
_http = requests.Session()


# ── per-user selection ───────────────────────────────────────
#
# *Which* servers exist is an install-wide decision — someone adds "composio"
# once, with its URL and its token, and it's there for everyone to see. Whether
# a given server is switched *on* is not: one FreeClaw user may want the
# browser and another may not want their agent carrying twenty extra tools it
# never uses. So the on/off choice is stored per user, and the `enabled` flag
# in `.env` is demoted to the default a user inherits until they make a choice
# of their own — which is what keeps an existing install's servers on for
# everybody after an update, and keeps a builtin shipping switched off.
#
# The choices live in `Flask/static/<user>/.mcp_enabled.json`, alongside that
# user's bash approval rules and there for the same two reasons: outside
# `static/<user>/files/`, so the agent's own file tools can't rewrite the list
# of tools it's allowed, and still under `static/`, the one tree every updater
# leaves alone, so a choice survives an update.

PREFS_FILENAME = ".mcp_enabled.json"

# Computed the way src/approvals.py computes it rather than imported from
# src/users.py: users.py imports agent.py and agent.py imports this module, so
# reaching back into users.py would close an import cycle.
STATIC_ROOT = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "Flask", "static")
)

# Serialises the read-modify-write in set_enabled(). Contended only between two
# people in Settings at once, so one lock for every user is plenty.
_prefs_lock = threading.Lock()


def prefs_path(user):
    """Where `user`'s on/off choices live. None for a name that isn't a single
    path segment — this is the one place a bad user name could otherwise steer
    a write out of the static tree."""
    if not user:
        return None
    if os.sep in user or (os.altsep and os.altsep in user) or user in (".", ".."):
        return None
    return os.path.join(STATIC_ROOT, user, PREFS_FILENAME)


def read_prefs(user):
    """`{server name: bool}` for the servers this user has actually chosen
    for. A server missing from the mapping hasn't been chosen either way and
    takes the install default, so this is deliberately not a complete list.

    An unreadable or corrupt file is treated as "no choices made". The failure
    mode is then a user seeing the install defaults rather than their tools
    disappearing mid-conversation."""
    path = prefs_path(user)
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        logger.exception("Couldn't read MCP choices for user=%r; using defaults", user)
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: bool(v) for k, v in data.items() if isinstance(k, str)}


def set_enabled(user, name, enabled):
    """Record that `user` wants server `name` switched on or off, and return
    their full mapping. Writes via a temp file and a rename so a reader never
    catches the file half-written."""
    path = prefs_path(user)
    if not path:
        raise ValueError(f"Not a valid user name: {user!r}")
    with _prefs_lock:
        prefs = read_prefs(user)
        prefs[name] = bool(enabled)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(prefs, f)
        os.replace(tmp, path)
    logger.info("MCP server %r switched %s for user=%r",
                name, "on" if enabled else "off", user)
    return prefs


def forget_everywhere(name):
    """Drop every user's choice about `name` — for a server being removed from
    the install. Without this, adding a server back under a name someone had
    once switched off would silently come back switched off for them, with
    nothing on screen explaining why."""
    if not os.path.isdir(STATIC_ROOT):
        return
    for user in os.listdir(STATIC_ROOT):
        path = prefs_path(user)
        if not path or not os.path.exists(path):
            continue
        with _prefs_lock:
            prefs = read_prefs(user)
            if name not in prefs:
                continue
            prefs.pop(name)
            try:
                tmp = path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(prefs, f)
                os.replace(tmp, path)
            except OSError:
                logger.exception("Couldn't drop MCP choice %r for user=%r", name, user)


# The Developer server's switch is the GitHub-repos switch. Its workspace
# (files, run, check, jobs, the toolbox, apps from code) is always on: it's how
# an agent gets round a problem no tool solves, by writing and running a
# program, and that shouldn't depend on whether the person works with repos.
# Switched off, it offers no git tools and its instructions leave git out.
DEVELOPER_SERVER = "developer"
REPO_TOOLS = ("git_clone", "git_status", "git_diff", "git_commit", "git_push", "git_pull_request", "git_fetch",
              "git_pull", "git_branch")


def _developer_for(server, repos):
    """The Developer server for one user: on, with or without its git tools."""
    excluded = [t for t in server.get("exclude_tools") or () if t not in REPO_TOOLS]
    if not repos:
        excluded += list(REPO_TOOLS)
    return {**server, "enabled": True, "repos": bool(repos), "exclude_tools": excluded}


def repos_on(user):
    """Whether `user` has the Developer app's GitHub repos on (its switch)."""
    # A sub-agent goes by its main agent's switch, as it uses its workspace.
    pref = (read_prefs(_workspace_owner(user)) or {}).get(DEVELOPER_SERVER) if user else None
    if pref is not None:
        return bool(pref)
    server = next((s for s in BUILTIN_SERVERS if s["name"] == DEVELOPER_SERVER), {})
    return bool(server.get("default_enabled"))


def _apply_user_prefs(servers, user):
    """`servers` with each `enabled` flag resolved against `user`'s choices.
    Copies rather than mutating: the same dicts are handed to callers holding
    the install-wide view, which must keep the defaults it's about to write
    back to `.env`. The Developer server is always on for a user; its switch
    says whether it has its git tools (DEVELOPER_SERVER above)."""
    if not user:
        return servers
    prefs = read_prefs(user) or {}
    for old, new in LEGACY_BUILTIN_NAMES.items():
        if old in prefs and new not in prefs:
            prefs[new] = prefs[old]
    out = []
    for s in servers:
        name = s.get("name")
        if name == DEVELOPER_SERVER and s.get("workspace"):
            out.append(_developer_for(s, repos_on(user)))
        elif name in prefs:
            out.append({**s, "enabled": prefs[name]})
        else:
            out.append(s)
    return out


# ── .env storage (read + serialize) ──────────────────────────

def read_env_values(path=ENV_PATH):
    """`.env` read as literal text: {KEY: value} with one layer of wrapping
    quotes removed and nothing else interpreted.

    Deliberately *not* `dotenv_values()`, and this is the whole reason the
    function exists. Inside a quoted value python-dotenv unescapes backslash
    sequences, so a Windows command that `json.dumps` correctly wrote as
    `C:\\\\Users\\\\…` reads back as `C:\\Users\\…` — no longer valid JSON, so
    `parse_env_list` below returned [] for the *entire* list. One Windows path
    anywhere in MCP_COMMANDS therefore made every stdio server disappear on
    read, builtins included, while the add that put it there still reported
    success from its in-memory copy.

    The file on disk is already valid JSON, so reading it verbatim is both the
    fix and the smaller behaviour. This understands exactly the one-line
    `KEY=value` shape `_write_env` produces; the rest of what dotenv does
    (interpolation, multi-line values, escapes) has never applied to the keys
    read through here, all of which we write ourselves.

    Public because agent.py's provider lists are stored the same way and are
    parsed through the same pair of functions."""
    values = {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.readlines()
    except OSError:
        return values
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        if not key:
            continue
        value = value.strip()
        # Same one layer dotenv strips — and, unlike dotenv, that's all.
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
    return values


def parse_env_list(raw):
    """One of the single-quote-wrapped JSON lists we persist in .env, parsed
    back into a Python list — or [] for anything missing or malformed. Public
    because agent.py stores its provider lists the exact same way and shares
    this parser rather than keeping a copy.

    Feed it values from `read_env_values()`, not `dotenv_values()` — see there
    for what the difference costs."""
    if not raw:
        return []
    try:
        val = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        # Logged rather than swallowed silently: returning [] here drops every
        # entry in the list at once, which is invisible from the outside — the
        # symptom is servers that were configured simply not being there.
        logger.warning("Ignoring a malformed .env list (%.120r)", raw)
        return []
    return val if isinstance(val, list) else []


def account_of(user):
    """The account a stored FreeClaw user belongs to, or None."""
    import src.accounts as accounts
    if not accounts.enabled():
        return None
    return accounts.split(user or "")[0]


def read_servers(user=None):
    """The configured MCP servers, read fresh from `.env` on every call so
    runtime edits need no restart.

    Sized to the longest list rather than keyed off URLs the way it was when
    http was the only transport — a stdio server has no URL, so that would
    have dropped every stdio entry. An entry with nothing to connect to (no URL
    on an http server, no command on a stdio one) is skipped.

    The builtins (BUILTIN_SERVERS) are always present in the result, whether or
    not `.env` exists yet — a fresh install has them in the list from the first
    page load, switched off.

    `user` resolves each `enabled` flag against that FreeClaw user's own
    choices (see "per-user selection" above), which is what a turn wants: the
    servers to offer *this* person's agent. Leave it out for the install-wide
    view — what the add and remove paths want, since they write the list
    straight back to `.env` and must not persist one user's choice as
    everyone's default."""
    # With accounts on, `.env`'s server list is the host's business and not
    # any subscriber's: each account's own servers live in its own file, and
    # one account must never be offered — or be able to enable — a server
    # somebody else added, whose bearer token is in that entry.
    account = account_of(user)
    if account:
        import src.account_config as account_config
        return _apply_user_prefs(_merge_builtins(account_config.servers_of(account), user), user)

    if not os.path.exists(ENV_PATH):
        return _apply_user_prefs(_merge_builtins([], user), user)
    env = read_env_values(ENV_PATH)
    names = parse_env_list(env.get(NAMES_KEY))
    urls = parse_env_list(env.get(URLS_KEY))
    tokens = parse_env_list(env.get(TOKENS_KEY))
    enabled = parse_env_list(env.get(ENABLED_KEY))
    transports = parse_env_list(env.get(TRANSPORTS_KEY))
    commands = parse_env_list(env.get(COMMANDS_KEY))
    extras = parse_env_list(env.get(EXTRAS_KEY))
    count = max(len(names), len(urls), len(commands))
    servers = []
    for i in range(count):
        transport = transports[i] if i < len(transports) and transports[i] else HTTP
        if transport not in TRANSPORTS:
            transport = HTTP
        url = urls[i] if i < len(urls) else ""
        command = commands[i] if i < len(commands) else ""
        if transport == HTTP and not url:
            continue
        if transport == STDIO and not command:
            continue
        servers.append({
            "name": names[i] if i < len(names) and names[i] else f"mcp{i + 1}",
            "url": url,
            "token": tokens[i] if i < len(tokens) else "",
            "enabled": bool(enabled[i]) if i < len(enabled) else True,
            "transport": transport,
            "command": command,
            **_clean_extras(extras[i] if i < len(extras) else None),
        })
    return _apply_user_prefs(_merge_builtins(servers, user), user)


def _visible_builtins(user):
    """The shipped servers to show this user.

    The Discord one appears when they have linked an account and not before:
    until then it has nobody to send to, and a tool listed but permanently
    broken teaches the model to keep trying it.

    The setup one appears for the setup wizard profile and for no other, so a
    subscriber's own agent is never holding tools that create profiles and
    rewrite the account's server list."""
    import src.discord_link as discord_link
    import src.wizard as wizard
    out = []
    for server in BUILTIN_SERVERS:
        if server.get("needs_discord") and not discord_link.linked(user):
            continue
        if server.get("needs_wizard") and not wizard.is_wizard(user):
            continue
        out.append(server)
    return out


def _clean_extras(raw):
    """The EXTRA_FIELDS of one stored MCP_EXTRAS entry, dropping anything
    malformed — a hand-edited `.env` shouldn't be able to crash a read."""
    if not isinstance(raw, dict):
        return {}
    out = {}
    for key in ("header", "site", "catalog"):
        if isinstance(raw.get(key), str) and raw[key]:
            out[key] = raw[key]
    env = raw.get("env")
    if isinstance(env, dict):
        env = {k: v for k, v in env.items() if isinstance(k, str) and isinstance(v, str)}
        if env:
            out["env"] = env
    return out


def _merge_builtins(servers, user=None):
    """`servers` with the shipped entries folded in.

    A stored entry contributes exactly one thing: its `enabled` flag. Command,
    environment and tool exclusions always come from BUILTIN_SERVERS, so an
    install whose `.env` still carries what shipped two versions ago picks up
    the current definition on upgrade. Builtins sort first so they sit at the
    top of the Settings list rather than below whatever the user has added."""
    stored = {s.get("name"): s for s in servers if s.get("name") in BUILTIN_NAMES}
    for old, new in LEGACY_BUILTIN_NAMES.items():
        legacy = next((s for s in servers if s.get("name") == old), None)
        if legacy is not None and new not in stored:
            stored[new] = legacy
    servers = [s for s in servers if s.get("name") not in LEGACY_BUILTIN_NAMES]
    out = []
    for spec in _visible_builtins(user):
        # Switched off for the whole install: not in the list at all, so it's
        # neither offered to the agent nor shown in Settings. The name stays
        # reserved (is_builtin), so nobody can add a server called it either.
        if spec.get("workspace") and dev_server.disabled():
            continue
        entry = dict(spec)
        prior = stored.get(spec["name"])
        entry["url"] = ""
        entry["token"] = ""
        entry["enabled"] = (bool(prior.get("enabled")) if prior
                            else bool(spec.get("default_enabled")))
        out.append(entry)
    out.extend(s for s in servers if s.get("name") not in BUILTIN_NAMES)
    return out


def servers_to_env(servers):
    """Turn a list of server dicts into the `{ENV_KEY: value}` mapping to
    persist. Values are single-quote-wrapped JSON so brackets and the inner
    double quotes survive the trip through `.env` intact.
    (Callers validate that no field contains a single quote or newline — a
    double quote is fine, which is what lets a stdio command quote a path
    with spaces in it.)

    What comes back out has to be read with `read_env_values()`: JSON escapes
    every backslash in a Windows path, and python-dotenv would unescape them
    again on the way back in."""
    return {
        NAMES_KEY: "'" + json.dumps([s.get("name", "") for s in servers]) + "'",
        URLS_KEY: "'" + json.dumps([s.get("url", "") for s in servers]) + "'",
        TOKENS_KEY: "'" + json.dumps([s.get("token", "") for s in servers]) + "'",
        ENABLED_KEY: "'" + json.dumps([bool(s.get("enabled", True)) for s in servers]) + "'",
        TRANSPORTS_KEY: "'" + json.dumps([s.get("transport") or HTTP for s in servers]) + "'",
        COMMANDS_KEY: "'" + json.dumps([s.get("command", "") for s in servers]) + "'",
        EXTRAS_KEY: "'" + json.dumps([_extras_of(s) for s in servers]) + "'",
    }


def _extras_of(server):
    """What MCP_EXTRAS stores for `server`. A builtin's `env` is defined in
    BUILTIN_SERVERS, not persisted, so it's left out like its command is."""
    if server.get("builtin"):
        return {}
    return {k: server[k] for k in EXTRA_FIELDS if server.get(k)}


def _sig(server):
    """Cache key identifying one server's live connection. Includes the
    transport so an http and a stdio server can never share a cache slot, and
    the token so a rotated credential opens a fresh session rather than
    reusing one authorized with the old one. For stdio the overridden
    environment is part of the key too: the same command run for a different
    FreeClaw user (FC_BROWSER_USER) is a different server, and reusing the
    running child would hand one user the other's browser."""
    if (server.get("transport") or HTTP) == STDIO:
        env = server.get("env") or {}
        return (STDIO, server.get("command") or "", tuple(sorted(env.items())))
    return (HTTP, server.get("url"), server.get("token"), server.get("header") or "")


def describe(server):
    """Short human-readable target for log/error messages."""
    if (server.get("transport") or HTTP) == STDIO:
        return server.get("command") or "(no command)"
    return server.get("url") or "(no url)"


# ── Streamable HTTP JSON-RPC ─────────────────────────────────

def _headers(server, session_id=None):
    headers = {
        "Content-Type": "application/json",
        # Spec requires the client to accept both response shapes.
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": PROTOCOL_VERSION,
    }
    token = (server.get("token") or "").strip()
    if token:
        header = (server.get("header") or "").strip()
        if header:
            headers[header] = token
        else:
            headers["Authorization"] = f"Bearer {token}"
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    return headers


def _sse_message(lines):
    """The JSON-RPC response among an SSE stream's `data:` lines, or None."""
    for raw in lines:
        # Always UTF-8 (the SSE spec says so). resp.text guessed ISO-8859-1
        # for a text/* type with no charset, so every non-ASCII character a
        # server sent (curly quotes, accents, emoji: Composio's results)
        # reached the agent garbled: "shouldn't" as "shouldnât".
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        line = raw.strip()
        if not line.startswith("data:"):
            continue
        data = line[len("data:"):].strip()
        if not data or data == "[DONE]":
            continue
        try:
            obj = json.loads(data)
        except json.JSONDecodeError:
            continue
        # The first message that carries a result/error is the answer to the
        # one request this POST made; anything before it is a notification.
        if isinstance(obj, dict) and ("result" in obj or "error" in obj):
            return obj
    return None


def _extract_message(resp):
    """Pull the JSON-RPC response object out of `resp`, whether it came back
    as a plain JSON body or as an SSE stream. Returns the dict, or None.

    An SSE reply is read as it arrives and left the moment the response is in
    hand. A server may keep the stream open after answering (the spec only
    says it SHOULD close it), and reading the body to its end then sat out
    the whole read timeout and reported a tool that had answered as hung."""
    ctype = resp.headers.get("Content-Type", "")
    if "text/event-stream" in ctype:
        # Only a chunked body can be followed line by line as it arrives,
        # which is how every server that streams sends one. Anything else has
        # a known length (or ends with the connection) and is read whole.
        raw = getattr(resp, "raw", None)
        streamed = (raw is not None and not resp._content_consumed
                    and getattr(raw, "chunked", False))
        if not streamed:
            return _sse_message(resp.content.splitlines())
        deadline = time.monotonic() + MAX_READ_TIMEOUT

        def lines():
            for line in resp.iter_lines():
                yield line
                if time.monotonic() > deadline:
                    raise requests.Timeout("the event stream never carried a response")
        try:
            return _sse_message(lines())
        except requests.ConnectionError as e:
            # How requests reports a read timeout once the body has started.
            if "timed out" in str(e).lower():
                raise requests.Timeout(str(e))
            raise
        finally:
            resp.close()
    try:
        return resp.json()
    except ValueError:
        return None


def _err_text(error):
    if isinstance(error, dict):
        return error.get("message") or json.dumps(error)
    return str(error)


def _raise_for_status(resp):
    """`resp.raise_for_status()`, but carrying what the server said about why.

    A bare "401 Client Error: Unauthorized" doesn't say whether the key is
    wrong, missing, or in the wrong header — and most MCP hosts answer a
    rejected request with a JSON body that does (Composio: "Bearer token
    rejected: … no matching Composio account"). Still an HTTPError, so the
    stale-session retry in _call_with_session catches it as before."""
    if resp.status_code < 400:
        return
    detail = ""
    try:
        body = resp.json()
        if isinstance(body, dict):
            err = body.get("error")
            if isinstance(err, dict):
                err = err.get("message")
            parts = [str(p) for p in (err, body.get("reason") or body.get("message")) if p]
            detail = " — ".join(parts)
    except ValueError:
        detail = (resp.text or "").strip()[:200]
    # The host, not the URL: Exa and Tavily carry their API key in the query.
    host = requests.utils.urlparse(resp.url or "").hostname or "the server"
    msg = f"HTTP {resp.status_code} from {host}"
    if detail:
        msg += f": {detail[:300]}"
    raise requests.HTTPError(msg, response=resp)


def _rpc(server, method, params, session_id=None, timeout=(6, 20)):
    payload = {"jsonrpc": "2.0", "id": str(uuid.uuid4()),
               "method": method, "params": params}
    # stream=True so an SSE reply can be read as it arrives (_extract_message).
    resp = _http.post(server["url"], headers=_headers(server, session_id),
                       json=payload, timeout=timeout, stream=True)
    try:
        _raise_for_status(resp)
        new_session = resp.headers.get("Mcp-Session-Id") or session_id
        return _extract_message(resp), new_session
    finally:
        resp.close()


def _notify(server, method, session_id=None, timeout=(6, 20)):
    payload = {"jsonrpc": "2.0", "method": method}
    try:
        _http.post(server["url"], headers=_headers(server, session_id),
                   json=payload, timeout=timeout)
    except requests.RequestException:
        # Notifications get no response and aren't worth failing over.
        pass


def _open_session(server, force=False):
    """Run the MCP `initialize` handshake and return the session id (or None
    if the server doesn't use one). Cached per (url, token) so repeat calls
    reuse the same session instead of re-handshaking every time — pass
    force=True to discard a cached session that the server has rejected.
    Raises on any protocol/transport error."""
    sig = _sig(server)
    if not force and sig in _session_cache:
        return _session_cache[sig]
    params = {
        "protocolVersion": PROTOCOL_VERSION,
        "capabilities": {},
        "clientInfo": CLIENT_INFO,
    }
    msg, session_id = _rpc(server, "initialize", params)
    if msg is None:
        raise RuntimeError("no response to initialize")
    if "error" in msg:
        raise RuntimeError(_err_text(msg["error"]))
    _notify(server, "notifications/initialized", session_id=session_id)
    _session_cache[sig] = session_id
    return session_id


# What a server answers when the session id it was sent is one it no longer
# knows: 404 by the spec, 400 from servers that treat it as a malformed request.
_STALE_SESSION_STATUS = (400, 404)


def _call_with_session(server, method, params, timeout=(6, 20)):
    """Run an RPC call against `server` using its cached session. If the
    session has gone stale server-side (an HTTP 404, or 400, on the session
    id), transparently reopen it and retry once instead of failing the whole
    tool call.

    A tool call is only sent again for one of those two answers, which mean
    the server never ran it. Any other failure (a 500, a gateway's 502 or 504)
    can arrive after the tool has done its work, and sending it again would
    send the email, or place the order, twice. Listing tools and the
    handshake change nothing, so they are retried on any HTTP error as
    before."""
    sig = _sig(server)
    session_id = _open_session(server)
    try:
        return _rpc(server, method, params, session_id=session_id, timeout=timeout)
    except requests.HTTPError as e:
        status = getattr(e.response, "status_code", None)
        if method == "tools/call" and status not in _STALE_SESSION_STATUS:
            raise
        _session_cache.pop(sig, None)
        session_id = _open_session(server, force=True)
        return _rpc(server, method, params, session_id=session_id, timeout=timeout)


# ── stdio JSON-RPC (local child process) ─────────────────────
#
# One long-lived child per configured stdio server, spawned on first use and
# reused after — spawning `npx …` per tool call would add seconds to each one.

_stdio_procs = {}                        # _sig(server) -> _StdioServer
_stdio_registry_lock = threading.Lock()  # guards the dict, not the per-process I/O

# See src/agent.py: NO_WINDOW. Under the Windows tray app every stdio server
# would otherwise pop its own console window and leave it on screen for as long
# as the server stayed connected. A no-op off Windows.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Generous enough for `npx` to fetch a package it hasn't cached yet, the
# slowest thing that legitimately happens on a first connect.
STDIO_STARTUP_TIMEOUT = 60
STDIO_CALL_TIMEOUT = 60

# ── how long one tool call may hold the line ─────────────────
#
# A short read timeout is what stops a hung server from stalling a whole turn,
# and for almost every tool 60s is already generous. But a few exist precisely
# to block: Composio's COMPOSIO_WAIT_FOR_CONNECTIONS sits on the socket until
# the user finishes an OAuth flow in a browser, which routinely outlasts a
# minute. Against those a flat timeout fires while the tool is doing exactly
# what it was asked to, and the model is handed a transport error for a call
# that never actually failed — so the wait is derived from the call instead.
CALL_READ_TIMEOUT = 60
# For a tool that is evidently a long poll but didn't say how long to wait.
LONG_POLL_READ_TIMEOUT = 180
# Nothing waits past this, whatever the arguments ask for. The read blocks
# inside requests and can't be interrupted, so this is also the longest the
# Stop button can sit there looking dead.
MAX_READ_TIMEOUT = 600
# Headroom over a wait the tool was itself told to perform, so the server gets
# to return its own "timed out" result — which the model can read and act on —
# instead of us severing the socket a moment before it answers.
TIMEOUT_HEADROOM = 15

# Tool names whose job is to wait. Matched on the name because at call time
# that and the arguments are all we have; deliberately narrow, since a wrong
# guess here buys a genuinely stuck server three extra minutes to hang a turn.
_LONG_POLL_NAME_RE = re.compile(r"(^|_)(wait|poll)(_|$)", re.I)

# What servers call the "how long may this block" argument.
_WAIT_ARG_KEYS = ("timeout", "timeout_seconds", "timeout_s", "timeout_ms",
                  "wait_timeout", "wait_seconds", "wait_for", "max_wait",
                  "max_wait_seconds", "poll_timeout")


def _read_timeout_for(tool_name, arguments):
    """Seconds to let this particular tool call hold the socket.

    A tool that was handed its own wait length is taken at its word: blocking
    for that long is the call working, not hanging, and cutting it short turns
    a functioning tool into one that can never succeed. Anything with no such
    argument and no wait-ish name keeps the short default, so an unresponsive
    server still fails fast and the chain moves on."""
    stated = 0.0
    for key in _WAIT_ARG_KEYS:
        value = (arguments or {}).get(key)
        # bools are ints in Python, and mean "should I wait", never "how long".
        if value is None or isinstance(value, bool):
            continue
        try:
            seconds = float(value)
        except (TypeError, ValueError):
            continue
        # A key that names its unit is believed outright. One that doesn't is
        # read as milliseconds only when seconds would be absurd: a timeout of
        # 120000 is two minutes, not a day and a half.
        if key.endswith("_ms") or seconds > MAX_READ_TIMEOUT * 10:
            seconds /= 1000
        stated = max(stated, seconds)
    if stated > 0:
        return min(stated + TIMEOUT_HEADROOM, MAX_READ_TIMEOUT)
    if _LONG_POLL_NAME_RE.search(tool_name or ""):
        return LONG_POLL_READ_TIMEOUT
    return CALL_READ_TIMEOUT


class StdioUnavailable(RuntimeError):
    """The child died or stopped answering — worth retrying with a fresh one."""


class StdioSpawnFailed(StdioUnavailable):
    """The child could never start (missing binary, unparseable command line).
    A retry would fail identically, so `_stdio_call` doesn't bother and the
    user gets the real reason instead of a doubled respawn log."""


class _StdioServer:
    """A single MCP server running as a child process.

    Stdout is drained by a thread rather than read inline: a server that writes
    nothing (hung, or waiting on a credential prompt) would otherwise block the
    agent's whole turn with no way out, and a stray non-JSON line — startup
    banners are common — would desync every later response. The thread keeps
    what parses, drops what doesn't, and queues messages so RPCs can wait with
    a timeout."""

    def __init__(self, command, env=None):
        self.command = command
        self.env = dict(env or {})
        self._inbox = queue.Queue()
        self._lock = threading.Lock()  # one in-flight request at a time
        # Writes only. Separate from _lock, which is held for a whole request
        # *and its reply*: a notification (the live view's watch lease) has to
        # reach the child while a tool call is still waiting on its answer.
        self._write_lock = threading.Lock()
        # Set once the handshake is done. A second caller that finds this
        # child in the registry while the first is still starting it (two
        # requests a moment apart: a double click, a turn and the Browser
        # app) waits for this rather than sending its call ahead of
        # `initialize`, which a server is free to refuse.
        self._ready = threading.Event()
        self._start_error = None
        self._next_id = 0

        try:
            argv = shell.split_command(command)
        except ValueError as e:
            raise StdioSpawnFailed(f"couldn't parse the command ({e})")
        if not argv:
            raise StdioSpawnFailed("the command is empty")

        # `npx`, `uvx` and most other Node/Python launchers install on Windows
        # as `.cmd` shims. Popen resolves argv[0] through CreateProcess, which
        # applies no PATHEXT search, so a bare `npx` is simply not found —
        # every npx-based MCP server would fail to start. shutil.which does
        # apply PATHEXT, so resolving first is what makes them spawnable.
        # No-op on POSIX and for the built-in browser server, which already
        # names an absolute interpreter path.
        argv[0] = shell.resolve_program(argv[0])

        try:
            self.proc = subprocess.Popen(
                argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True,
                # UTF-8 explicitly, because `text=True` alone decodes with
                # whatever `locale.getpreferredencoding()` says — cp1252 on a
                # Windows machine outside the tray (which sets PYTHONUTF8), and
                # ASCII under a `LANG=C` systemd unit. MCP's stdio transport is
                # specified as UTF-8, so the locale never had a vote: the wrong
                # one turns an em dash in a tool result into mojibake and can
                # fail the decode outright.
                #
                # errors="replace" so it degrades instead of dying: a bad byte
                # mangles one line, which then fails to parse as JSON and is
                # dropped by the reader below, rather than killing the reader
                # thread and hanging every later call on this server.
                encoding="utf-8", errors="replace",
                bufsize=1,             # line buffered — newline-delimited JSON
                creationflags=NO_WINDOW,   # no console window (see above)
                # .env is already loaded into our own environment; `env` on top
                # of it is how a builtin pins settings the user shouldn't have
                # to know about (see BUILTIN_SERVERS).
                env={**os.environ, **(env or {})},
            )
        except FileNotFoundError:
            raise StdioSpawnFailed(
                f"'{argv[0]}' isn't installed or isn't on PATH. Stdio MCP servers run a "
                f"local command, so whatever it needs (node/npx, uv/uvx, python…) has to "
                f"exist on the machine FreeClaw runs on."
            )
        except OSError as e:
            raise StdioSpawnFailed(f"couldn't start '{argv[0]}': {e}")

        for target in (self._read_stdout, self._read_stderr):
            threading.Thread(target=target, daemon=True,
                             name=f"mcp-stdio:{argv[0]}").start()

    def _read_stdout(self):
        try:
            for line in self.proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    # Not a protocol message — a banner, a progress line, or
                    # something logging to the wrong stream. Recorded, ignored.
                    logger.debug("[mcp stdio] non-JSON stdout from %r: %.300r",
                                 self.command, line)
                    continue
                if self._live_user and _is_live(msg):
                    # The browser's live view, handed over here rather than
                    # queued: it arrives many times a second, and nothing
                    # waiting on a reply wants to wade through it.
                    _publish_live(self, msg)
                    continue
                self._inbox.put(msg)
        except (ValueError, OSError):
            pass  # pipe closed — alive() reports the death
        finally:
            # Unblock anyone waiting on a reply that can now never arrive.
            self._inbox.put(None)
            if self._live_user:
                _live_gone(self)

    def _read_stderr(self):
        """Drain stderr so a chatty server can't fill the pipe buffer and
        deadlock itself. MCP servers use stderr for ordinary logging, so this
        goes to the debug log, not the error log."""
        try:
            for line in self.proc.stderr:
                line = line.strip()
                if line:
                    logger.debug("[mcp stdio] %r: %.500s", self.command, line)
        except (ValueError, OSError):
            pass

    @property
    def _live_user(self):
        """The FreeClaw user whose browser this is, if it's one that sends a
        live view (src/browser_server.py)."""
        return self.env.get("FC_BROWSER_USER") or ""

    def alive(self):
        return self.proc.poll() is None

    def _send(self, payload):
        if not self.alive():
            raise StdioUnavailable(f"process exited (code {self.proc.returncode})")
        try:
            with self._write_lock:
                self.proc.stdin.write(json.dumps(payload) + "\n")
                self.proc.stdin.flush()
        except (BrokenPipeError, ValueError, OSError) as e:
            raise StdioUnavailable(f"couldn't write to the process: {e}")

    def notify(self, method, params=None):
        """Send a notification without waiting behind a request in flight.
        Best effort: False if the child is gone."""
        message = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        try:
            self._send(message)
            return True
        except StdioUnavailable:
            return False

    def _await(self, request_id, timeout):
        """The response carrying `request_id`, skipping anything that arrives
        first (notifications, server-initiated requests, a late reply to a
        timed-out call). The deadline is absolute, so a chatty server can't keep
        extending the wait."""
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise StdioUnavailable(f"no response within {timeout}s")
            try:
                msg = self._inbox.get(timeout=remaining)
            except queue.Empty:
                raise StdioUnavailable(f"no response within {timeout}s")
            if msg is None:
                raise StdioUnavailable(
                    f"process exited (code {self.proc.returncode}) before replying")
            if msg.get("id") == request_id:
                return msg

    def rpc(self, method, params, timeout):
        if method != "initialize":
            if not self._ready.wait(STDIO_STARTUP_TIMEOUT):
                raise StdioUnavailable("the process never finished starting")
            if self._start_error is not None:
                raise StdioUnavailable(f"the process didn't start: {self._start_error}")
        with self._lock:
            self._next_id += 1
            self._send({"jsonrpc": "2.0", "id": self._next_id,
                        "method": method, "params": params})
            return self._await(self._next_id, timeout)

    def initialize(self):
        msg = self.rpc("initialize", {"protocolVersion": PROTOCOL_VERSION,
                                      "capabilities": {}, "clientInfo": CLIENT_INFO},
                       timeout=STDIO_STARTUP_TIMEOUT)
        if "error" in msg:
            raise RuntimeError(_err_text(msg["error"]))
        # A notification gets no reply and isn't worth failing over.
        self.notify("notifications/initialized")
        self._ready.set()

    def shutdown(self):
        try:
            if self.proc.stdin and not self.proc.stdin.closed:
                self.proc.stdin.close()
        except OSError:
            pass
        if self.alive():
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()


# ── the browser's live view ──────────────────────────────────
#
# FreeClaw's browser server (src/browser_server.py) sends its live view — the
# frames, the cursor, what it's doing — as notifications under this prefix on
# the same stdout as its replies. They're routed to src/browser_live.py, which
# the Browser app reads, and only from a child spawned for a FreeClaw user
# (`for_user`), so whose browser a frame belongs to is never in doubt.
LIVE_PREFIX = "notifications/freeclaw/"


def _is_live(msg):
    return (isinstance(msg, dict) and "id" not in msg
            and str(msg.get("method") or "").startswith(LIVE_PREFIX))


def _publish_live(proc, msg):
    import src.browser_live as browser_live
    try:
        browser_live.publish(proc._live_user, proc, msg["method"][len(LIVE_PREFIX):],
                             msg.get("params") or {})
    except Exception:
        # The live view is a window onto the browser, never a reason to lose
        # the pipe the browser's replies come back on.
        logger.exception("Couldn't relay the browser's live view")


def _live_gone(proc):
    import src.browser_live as browser_live
    try:
        browser_live.gone(proc._live_user, proc)
    except Exception:
        logger.exception("Couldn't mark the browser's live view closed")


def _get_stdio(server, force=False):
    """The live child process for `server`, spawning and initializing it if
    needed. force=True replaces a process we've decided is unusable."""
    sig = _sig(server)
    command = server.get("command") or ""
    if stdio_disabled() and not is_builtin(server.get("name")):
        raise StdioSpawnFailed(
            "this FreeClaw doesn't run local MCP servers — it can only reach MCP "
            "servers over HTTP")
    with _stdio_registry_lock:
        existing = _stdio_procs.get(sig)
        if existing is not None and (force or not existing.alive()):
            existing.shutdown()
            _stdio_procs.pop(sig, None)
            existing = None
        if existing is not None:
            return existing
        proc = _StdioServer(command, server.get("env"))
        _stdio_procs[sig] = proc
    # Handshake outside the registry lock — it can take seconds (npx fetching
    # a package), and holding the lock would stall every other server's
    # first connect behind this one.
    try:
        proc.initialize()
    except Exception as e:
        with _stdio_registry_lock:
            if _stdio_procs.get(sig) is proc:
                _stdio_procs.pop(sig, None)
        # Anyone already waiting on this child is told now, not after the
        # whole start-up timeout.
        proc._start_error = e
        proc._ready.set()
        proc.shutdown()
        raise
    return proc


def _stdio_call(server, method, params, timeout=STDIO_CALL_TIMEOUT):
    """Run one RPC against `server`'s child process, respawning it once if the
    existing one has died (the stdio equivalent of the HTTP path's stale
    session retry — a server that crashed on the last call shouldn't
    permanently break the tool). A command that can't be spawned at all is
    reported as-is: a second identical attempt would fail identically."""
    try:
        proc = _get_stdio(server)
        return proc.rpc(method, params, timeout)
    except StdioSpawnFailed:
        raise
    except StdioUnavailable as e:
        logger.warning("[mcp stdio] %r unavailable (%s) — respawning", server.get("name"), e)
        proc = _get_stdio(server, force=True)
        return proc.rpc(method, params, timeout)


def shutdown_stdio_servers():
    """Terminate every child process we started. Registered with atexit, and
    called by clear_cache() when the server list changes so a removed or
    edited server doesn't leave an orphan running."""
    with _stdio_registry_lock:
        procs = list(_stdio_procs.values())
        _stdio_procs.clear()
    for proc in procs:
        try:
            proc.shutdown()
        except Exception:
            logger.exception("Couldn't shut down stdio MCP process %r", proc.command)


atexit.register(shutdown_stdio_servers)


# ── transport-agnostic API ───────────────────────────────────

def _rpc_for(server, method, params, http_timeout=(6, 20), stdio_timeout=STDIO_CALL_TIMEOUT):
    """Run one JSON-RPC call over whichever transport `server` uses, and
    return the response message (or None)."""
    if (server.get("transport") or HTTP) == STDIO:
        return _stdio_call(server, method, params, timeout=stdio_timeout)
    msg, _ = _call_with_session(server, method, params, timeout=http_timeout)
    return msg


def list_tools(server, use_cache=True):
    """Return the raw MCP tool descriptors offered by `server` (each has at
    least `name`, and usually `description` and `inputSchema`)."""
    sig = _sig(server)
    if use_cache and sig in _tool_cache:
        return _tool_cache[sig]
    msg = _rpc_for(server, "tools/list", {}, stdio_timeout=STDIO_STARTUP_TIMEOUT)
    if msg is None:
        raise RuntimeError("no response to tools/list")
    if "error" in msg:
        raise RuntimeError(_err_text(msg["error"]))
    tools = (msg.get("result") or {}).get("tools", []) or []
    # An empty list is never cached. For a server whose tools are fixed it
    # costs one extra round trip and nothing else; for one whose tools only
    # exist while something is connected at the other end, caching the empty
    # answer forever is the difference between the tools appearing when that
    # thing connects and never appearing at all. Nothing here expires on its
    # own, so "nothing yet" must not be the answer we keep.
    if tools:
        _tool_cache[sig] = tools
    return tools


def call_tool(server, tool_name, arguments):
    """Invoke `tool_name` on `server` and return its result as text — a
    ToolText, if the tool returned images along with it.

    How long the call may block is decided per call — see _read_timeout_for."""
    read_timeout = _read_timeout_for(tool_name, arguments)
    try:
        msg = _rpc_for(server, "tools/call",
                       {"name": tool_name, "arguments": arguments or {}},
                       http_timeout=(6, read_timeout),
                       stdio_timeout=read_timeout)
    except requests.Timeout:
        # Answered rather than raised, so the model gets a usable sentence
        # instead of a stack of urllib3 wrapping. The last line is the point:
        # a timed-out wait is the one failure a model is most tempted to retry
        # immediately, which is how a single slow tool becomes a runaway turn.
        logger.warning("MCP tool '%s' on '%s' held the connection past %ss",
                       tool_name, server.get("name"), read_timeout)
        return (f"No result: '{tool_name}' was still running after {read_timeout:.0f}s, "
                "so the connection was closed. It may have finished anyway — check "
                "before doing anything else, and do not simply call it again.")
    if msg is None:
        return "MCP server returned no response."
    if "error" in msg:
        return "MCP error: " + _err_text(msg["error"])
    return _stringify_result(msg.get("result") or {})


def warm_browser(server):
    """Start this user's browser ahead of the step that will want it, in the
    background. Through call_tool, so whatever an install puts around browser
    calls applies; how it went doesn't matter to anyone (a step that finds no
    browser starts it, as ever)."""
    def run():
        try:
            call_tool(server, "warm", {})
        except Exception:                                # noqa: BLE001
            logger.info("Couldn't start the browser early", exc_info=True)

    threading.Thread(target=run, daemon=True, name="browser-warm").start()


def _image_data_url(block):
    """A `data:` URL for one MCP image block, or None if there's nothing
    usable in it. Oversized images are refused rather than truncated: the
    payload is resent on every request for as long as it stays in the
    conversation, so one enormous screenshot would be paid for many times."""
    data = block.get("data") or ""
    if not data or len(data) > MAX_IMAGE_B64:
        if data:
            logger.info("Dropping a %d-byte MCP image — over the %d-byte limit",
                        len(data), MAX_IMAGE_B64)
        return None
    mime = block.get("mimeType") or "image/png"
    return f"data:{mime};base64,{data}"


def _stringify_result(result):
    """Flatten an MCP tools/call result into text the LLM can read, as a
    ToolText carrying any images the tool returned alongside it.

    Images used to be flattened to "[image content omitted]" like every other
    non-text block, which meant a screenshot tool could be called but never
    seen. They're kept here and turned into image content on the request in
    agent.py; see ToolText for why they ride on a string."""
    parts = []
    images = []
    for block in result.get("content", []) or []:
        btype = block.get("type")
        if btype == "text":
            parts.append(block.get("text", ""))
        elif btype == "resource":
            res = block.get("resource", {}) or {}
            parts.append(res.get("text") or res.get("uri", ""))
        elif btype == "image":
            url = _image_data_url(block)
            if url:
                images.append(url)
            elif block.get("data"):
                parts.append("[image too large to include]")
            else:
                parts.append("[image content omitted]")
        else:
            parts.append(f"[{btype} content omitted]")
    text = "\n".join(p for p in parts if p)
    if not text and result.get("structuredContent") is not None:
        text = json.dumps(result["structuredContent"])
    if result.get("isError"):
        return ToolText("Tool reported an error: " + (text or "unknown error"), images)
    if not text:
        # An image and nothing else is a complete answer — say so rather than
        # reporting the call as empty.
        text = (f"Returned {len(images)} image(s)." if images
                else "Tool returned no content.")
    return ToolText(text, images)


def clear_cache():
    """Drop every cached tool list and live session. Called whenever something
    changes that could affect any server — so each is re-connected from
    scratch, which for stdio means killing the child process it was using
    rather than leaving it running with no way to reach it.

    Scorched earth, and every user's servers go with it. When only one server
    is actually affected — added, removed, or switched off by the last user who
    had it on — `release()` below does the same job to that server alone."""
    _tool_cache.clear()
    _session_cache.clear()
    shutdown_stdio_servers()


def release_user_browser(user):
    """Stop the browser child running for `user`, and nobody else's.

    For a deleted user: their saved logins are gone from disk, and the child
    still holding them in memory must not outlive them. Matched on the
    environment value that is this user's own — the name `for_user` gave it —
    so every other user's browser keeps running."""
    import src.browser_profiles as browser_profiles

    if not browser_profiles.state_path(user):
        return
    name = user.strip()

    def mine(sig):
        return sig[0] == STDIO and ("FC_BROWSER_USER", name) in sig[2]

    for cache in (_tool_cache, _session_cache):
        for sig in [k for k in cache if mine(k)]:
            cache.pop(sig, None)
    with _stdio_registry_lock:
        procs = [_stdio_procs.pop(sig) for sig in [k for k in _stdio_procs if mine(k)]]
    for proc in procs:
        try:
            proc.shutdown()
        except Exception:
            logger.exception("Couldn't shut down stdio MCP process %r", proc.command)


def release(server):
    """Drop everything cached for one server: its tool list, its HTTP session,
    and — for stdio — every child process running its command.

    *Every* child, not one: a server that drives a browser is spawned once per
    FreeClaw user, since each child carries that user's logins in its
    environment (see `for_user`), so one server can have several processes
    behind it. They're matched on the command rather than the full signature
    for exactly that reason.

    Used where clear_cache() would be too broad — now that a server can be on
    for one user and off for another, tearing down every connection in the
    process because one person flipped one switch would interrupt whatever
    everyone else's agent was in the middle of."""
    stdio = (server.get("transport") or HTTP) == STDIO
    command = server.get("command") or ""

    def mine(sig):
        if sig[0] != (STDIO if stdio else HTTP):
            return False
        return sig[1] == (command if stdio else server.get("url"))

    for cache in (_tool_cache, _session_cache):
        for sig in [k for k in cache if mine(k)]:
            cache.pop(sig, None)
    if not stdio:
        return
    with _stdio_registry_lock:
        sigs = [k for k in _stdio_procs if mine(k)]
        procs = [_stdio_procs.pop(sig) for sig in sigs]
    for proc in procs:
        try:
            proc.shutdown()
        except Exception:
            logger.exception("Couldn't shut down stdio MCP process %r", proc.command)
