"""Which FreeClaw users have linked a Discord account.

Read-only from inside FreeClaw. The link is made by the bot service, which
owns the gateway connection and verifies the password when somebody sends it
`/login`; all this side needs to know is whether a given user has one, so the
Discord tool can be offered to them and withheld from everybody else.

The file is a plain map, written by the bot and re-read on every call: linking
from Discord should light the tool up on the next turn, not after a restart.
"""

import json
import os

LINKS_PATH = os.environ.get("FC_DISCORD_LINKS") or ""


def _read():
    if not LINKS_PATH:
        return {}
    try:
        with open(LINKS_PATH) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def links():
    """{discord_user_id: {"user": <stored FreeClaw user>, ...}}"""
    return _read()


def linked(user):
    """Whether this FreeClaw user has a Discord account attached."""
    if not user:
        return False
    return any((entry or {}).get("user") == user for entry in _read().values())


def discord_id_for(user):
    for discord_id, entry in _read().items():
        if (entry or {}).get("user") == user:
            return discord_id
    return None
