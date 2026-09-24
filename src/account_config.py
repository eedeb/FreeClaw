"""Each account's own providers and MCP servers.

On a single-user install both live in `.env`: one list of providers, one list
of MCP servers, the Settings page writes them, and that is correct because the
install belongs to one person.

Put several subscribers in one process and that same file becomes the leak —
their provider API keys and MCP bearer tokens in a file the Settings page hands
to whoever asks. So with `FC_MULTI_USER=1` these move here: one file per
account, read and written only for the account the request is signed in as.

The plan's provider lives here too — the metering proxy the host points every
account at. It is the same endpoint for everyone, but not the same credential:
provisioning writes each account's own token into its file, so usage can be
attributed to the subscriber that spent it. It is marked `"plan": true`, which
is what makes a provider the subscriber adds land *above* it (Flask/main.py:
_add_position): their own key answers ordinary turns and the included
allowance is held as the fallback, so a fixed monthly pot lasts a month
instead of a week. The order is theirs to change at any time.

These files are 0600, but every account shares one process and therefore one
uid: the separation here is the application reading only the caller's file, not
the operating system refusing the others. That is the trade the shared instance
makes (docs/shared-instance.md), and it is why nothing in this module takes a
path or an account name from a request — callers pass the account the session
was authenticated as.
"""

import fcntl
import json
import os

from src.logging_setup import get_logger

logger = get_logger(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.normpath(os.path.join(BASE_DIR, ".."))

# Beside accounts.json, outside Flask/static/ — these hold API keys.
CONFIG_ROOT = os.environ.get("FC_ACCOUNT_CONFIG_DIR") or os.path.join(REPO_ROOT, "accounts")

EMPTY = {"providers": [], "servers": []}


def _path(account):
    """The config file for `account`, or None if the name isn't one we will
    build a path out of. Imported here rather than at module scope because
    accounts imports the logger this module also wants."""
    import src.accounts as accounts
    account = (account or "").strip().lower()
    if not accounts.valid_account(account):
        return None
    return os.path.join(CONFIG_ROOT, f"{account}.json")


def load(account):
    path = _path(account)
    if not path:
        return dict(EMPTY)
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return dict(EMPTY)
    if not isinstance(data, dict):
        return dict(EMPTY)
    # Everything the file holds, not just the two lists this started with.
    # _save writes back whatever load returned, so dropping unknown keys here
    # silently destroyed them on the next unrelated save — which is what
    # happened to the Vision Model selection the moment a provider was added.
    out = dict(data)
    out["providers"] = data.get("providers") or []
    out["servers"] = data.get("servers") or []
    return out


def _save(account, data):
    path = _path(account)
    if not path:
        return False
    os.makedirs(CONFIG_ROOT, mode=0o700, exist_ok=True)
    lock_path = path + ".lock"
    with open(lock_path, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    return True


def save_providers(account, providers):
    data = load(account)
    data["providers"] = list(providers or [])
    return _save(account, data)


def save_servers(account, servers):
    """The account's own MCP servers. Builtins are never stored: they are
    defined in code (mcp_client.BUILTIN_SERVERS) so an entry saved by an older
    FreeClaw can't pin a stale command line, and only their on/off state is
    worth keeping."""
    import src.mcp_client as mcp_client
    data = load(account)
    data["servers"] = [s for s in (servers or []) if not mcp_client.is_builtin(s.get("name"))]
    return _save(account, data)


def vision_provider_of(account):
    """Name of the provider this account picked in Settings → Vision Model.

    Per account, like everything else in this file. The single VISION_PROVIDER
    in .env is the host's own selection and means nothing to a subscriber:
    the provider it names lives in somebody else's list."""
    return (load(account) or {}).get("vision_provider") or ""


def save_vision_provider(account, name):
    data = load(account) or {}
    data["vision_provider"] = str(name or "")
    _save(account, data)


def providers_of(account):
    return load(account)["providers"]


def servers_of(account):
    return load(account)["servers"]


def delete(account):
    path = _path(account)
    if path and os.path.exists(path):
        os.remove(path)
        logger.info("Removed account config for %r", account)
