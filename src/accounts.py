"""Accounts: who is allowed to be which FreeClaw user.

A self-hosted FreeClaw has one password and a handful of users — phone, work, a
scratch profile — which are *profiles*, not identities: anyone who can log in
can be any of them, and that is the right design when the install is one
person's. A host running many people's FreeClaws in one process needs the other
thing: a login that binds a session to one subscriber, and a rule that stops
that session naming anybody else's data.

`FC_MULTI_USER=1` turns this on. Unset — every self-hosted install — nothing
here runs and FreeClaw behaves exactly as it always has.

Two levels of name:

    account   the subscriber. Authenticates with a password of their own.
    profile   a FreeClaw user inside that account, with its own conversation,
              context.md, pings and browser logins.

On disk a profile is stored flat as `<account>__<profile>`, which is what makes
this tractable: every per-user path FreeClaw already has — `static/<user>/`,
`browser-profiles/<user>/`, ping files, approval rules — is keyed by that one
name, so namespacing the name namespaces all of them at once, with no second
copy of the "which tenant is this" question to get wrong somewhere else.

`owns()` is the whole boundary. Every request that names a user goes through
it; nothing builds a path out of a request string without it.
"""

import fcntl
import json
import os
import re
import time

from werkzeug.security import check_password_hash, generate_password_hash

from src.logging_setup import get_logger

logger = get_logger(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.normpath(os.path.join(BASE_DIR, ".."))

# Beside browser-profiles/, not under Flask/static/: that tree is served over
# HTTP, and this file holds password hashes.
STORE_PATH = os.environ.get("FC_ACCOUNTS_FILE") or os.path.join(REPO_ROOT, "accounts.json")

SEP = "__"
# Same shape as the control plane's usernames, so an account name that exists
# up there can always exist down here too.
_ACCOUNT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{2,30}$")
# Profiles are what FreeClaw already allows, minus the separator.
_PROFILE_RE = re.compile(r"^[A-Za-z0-9_\- ]{1,40}$")

_TRUTHY = ("1", "true", "yes", "on")


def enabled():
    """Whether this install authenticates per account.

    Read from the environment on every call rather than cached: the host sets
    it on the process, and a test or a migration script wants to flip it
    without re-importing half the app."""
    return os.getenv("FC_MULTI_USER", "").strip().lower() in _TRUTHY


# ── the store ────────────────────────────────────────────────

def _read():
    try:
        with open(STORE_PATH) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(data):
    """Replace the store atomically, 0600.

    The control plane writes accounts while the app is serving requests, so a
    reader must never see half a file — hence the temp-and-rename, and the lock
    so two writers don't interleave."""
    os.makedirs(os.path.dirname(STORE_PATH), exist_ok=True)
    lock_path = STORE_PATH + ".lock"
    with open(lock_path, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        tmp = STORE_PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f, indent=2, sort_keys=True)
        os.chmod(tmp, 0o600)
        os.replace(tmp, STORE_PATH)


def valid_account(name):
    """An account name that can't be confused with any other once namespaced.

    A stored name is `<account>__<profile>`, split at the first `__`, and
    ownership is a prefix match on `<account>__`. Both are only sound if the
    account itself can't contain the separator or end in half of it:
    otherwise `abc_` + `x` and `abc` + `_x` are the same stored name, and
    account `ab` owns everything of an account called `ab__cd` — their
    conversations, files and saved browser logins alike."""
    name = (name or "").strip().lower()
    return (bool(_ACCOUNT_RE.fullmatch(name))
            and SEP not in name and not name.endswith("_"))


# The names users.py keeps for itself inside a profile directory. Duplicated
# here rather than imported because users.py pulls in agent.py and everything
# under it, and this module is imported by things that must stay cheap.
#
# Deliberately NOT enforced by `valid_profile` below. That function decides
# whether a name can be *addressed*, and a profile that already exists under
# one of these names has to stay deletable — refusing to resolve it would trap
# it on disk with no way to remove it, which is what happened when this check
# lived there. Creation is the place for a naming policy; see
# Flask/main.py: api_create_user.
RESERVED_PROFILES = frozenset({"conversations", "uploads"})


def valid_profile(name):
    """A profile name, as the person types it — before namespacing.

    Safety only: no separator (which would forge another account's namespace)
    and nothing outside the allowed characters. Whether the name is one we
    would hand out is a different question, asked at creation."""
    name = (name or "").strip()
    return bool(name) and SEP not in name and bool(_PROFILE_RE.fullmatch(name))


def exists(account):
    return (account or "").strip().lower() in _read()


def list_accounts():
    return sorted(_read())


def create(account, password):
    """Add an account. Returns None on success or a reason not to."""
    account = (account or "").strip().lower()
    if not valid_account(account):
        return "Account names are 3–31 characters: lowercase letters, numbers, - and _."
    if not password or len(password) < 8:
        return "Use a password of at least 8 characters."
    data = _read()
    if account in data:
        return "That account already exists."
    data[account] = {"password_hash": generate_password_hash(password),
                     "created_at": int(time.time())}
    _write(data)
    logger.info("Created account %r", account)
    return None


def set_password(account, password):
    account = (account or "").strip().lower()
    data = _read()
    if account not in data:
        return "No such account."
    if not password or len(password) < 8:
        return "Use a password of at least 8 characters."
    data[account]["password_hash"] = generate_password_hash(password)
    _write(data)
    return None


def delete(account):
    account = (account or "").strip().lower()
    data = _read()
    if data.pop(account, None) is None:
        return "No such account."
    _write(data)
    logger.info("Deleted account %r", account)
    return None


def verify(account, password):
    """The account name if the password is right, else None.

    The hash comparison runs even for an account that doesn't exist, so a wrong
    name and a wrong password take the same time to answer — otherwise the
    login page tells an attacker which subscribers are real."""
    account = (account or "").strip().lower()
    record = _read().get(account)
    stored = (record or {}).get("password_hash") or generate_password_hash("no-such-account")
    if check_password_hash(stored, password or "") and record is not None:
        return account
    return None


# ── the boundary ─────────────────────────────────────────────

def scoped(account, profile):
    """The stored name for `profile` inside `account`, or None if either is
    unacceptable. This is the only place a stored user name is built."""
    account = (account or "").strip().lower()
    if not valid_account(account) or not valid_profile(profile):
        return None
    return f"{account}{SEP}{profile.strip()}"


def split(name):
    """(account, profile) for a stored name, or (None, name) for a name that
    isn't namespaced — which is what every single-user install has."""
    if SEP in (name or ""):
        account, _, profile = name.partition(SEP)
        return account, profile
    return None, name


def owns(account, name):
    """Whether `account` may address the stored user `name`.

    The entire tenant boundary of a shared instance. Deliberately dull: an
    exact prefix match on a name that `scoped()` built, with no path handling,
    no normalisation and nothing clever to get wrong."""
    if not account or not name:
        return False
    return name.startswith(f"{account.strip().lower()}{SEP}")


def profiles_of(account, names):
    """`names` filtered to that account, as (stored_name, display_name)."""
    out = []
    for name in names:
        if owns(account, name):
            out.append((name, split(name)[1]))
    return out
