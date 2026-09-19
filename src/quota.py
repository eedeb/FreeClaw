"""How much disk one account is allowed, when several share an install.

A tenant with its own uid got this from the kernel: a fixed-size loop mount,
and a write past the end failed as ENOSPC no matter which code path made it.
Sharing one process means sharing one filesystem, so the ceiling has to be
counted instead — every account's files are ordinary files in the same tree,
and nothing stops one subscriber filling the disk for everybody but this.

`FC_ACCOUNT_QUOTA_MB` sets the ceiling; unset (every self-hosted install) means
no accounting happens at all and the checks below return "fine" without
touching the disk.

Counting is deliberately cheap rather than exact: a walk of the account's own
directories, cached for a few seconds, and compared *before* a write rather
than after. An account can therefore overshoot by one file — a megabyte or so
against a 50MB allowance — which is the right trade for not stat-ing a tree on
every token the agent writes. What it cannot do is keep overshooting: the next
write sees the new total.
"""

import os
import time

from src.logging_setup import get_logger

logger = get_logger(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.normpath(os.path.join(BASE_DIR, ".."))
STATIC_ROOT = os.path.join(REPO_ROOT, "Flask", "static")

_CACHE_TTL = 5.0
_cache = {}


def limit_bytes():
    raw = (os.environ.get("FC_ACCOUNT_QUOTA_MB") or "").strip()
    if not raw.isdigit() or int(raw) <= 0:
        return 0
    return int(raw) * 1024 * 1024


def enabled():
    return limit_bytes() > 0


def _dirs_of(account):
    """Every directory an account's bytes can land in.

    Profiles are stored namespaced (`<account>__<profile>`), so this is a
    prefix match on the directory names rather than a second registry that
    could fall out of step with the one in src/accounts.py."""
    import src.accounts as accounts
    prefix = f"{account}{accounts.SEP}"
    out = []
    for root in (STATIC_ROOT, os.path.join(REPO_ROOT, "browser-profiles")):
        try:
            entries = os.listdir(root)
        except OSError:
            continue
        out += [os.path.join(root, e) for e in entries if e.startswith(prefix)]
    return out


def _tree_bytes(path):
    total = 0
    for dirpath, _dirnames, filenames in os.walk(path):
        for name in filenames:
            try:
                total += os.path.getsize(os.path.join(dirpath, name))
            except OSError:
                pass                       # vanished mid-walk; it isn't using space
    return total


def usage_bytes(account, fresh=False):
    """Bytes this account is currently using, from a cache a few seconds old."""
    if not account:
        return 0
    now = time.monotonic()
    hit = _cache.get(account)
    if hit and not fresh and now - hit[0] < _CACHE_TTL:
        return hit[1]
    total = sum(_tree_bytes(p) for p in _dirs_of(account))
    _cache[account] = (now, total)
    return total


def invalidate(account):
    _cache.pop(account, None)


def check(account, incoming=0):
    """(ok, message). `incoming` is the size of the write about to happen.

    The message is written to be read by the model as much as by the person:
    it says what to do about it, because the agent is usually the one holding
    the file when this fires."""
    limit = limit_bytes()
    if not limit or not account:
        return True, ""
    used = usage_bytes(account)
    if used + max(incoming, 0) <= limit:
        return True, ""
    mb = limit / (1024 * 1024)
    return False, (
        f"Out of storage: this account is using {used / 1024 / 1024:.1f}MB of its "
        f"{mb:.0f}MB. Nothing was written. Delete a file or two from your files "
        "folder and try again.")


def record_write(account, size=0):
    """Fold a completed write into the cached total, so a burst of writes sees
    its own effect without re-walking the tree each time."""
    if not account or not enabled():
        return
    hit = _cache.get(account)
    if hit:
        _cache[account] = (hit[0], hit[1] + max(size, 0))
