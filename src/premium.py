"""The Terra button: a bigger model, for every message, while it's on.

The chat composer has a button beside Send (Flask/templates/_premium.html).
While it's on, each message goes out with "premium": true, and every step of
that turn asks the premium provider for the premium model (FC_PREMIUM_MODEL,
gpt-6.1-terra after quick setup) in place of its usual one, at the same efforts
the base model would use (low, and high on a turn that's thinking hard,
src/thinking.py). Nothing else about the turn differs.

  * The button is a toggle: on, it stays on for every message until it's
    turned off, and it's kept per agent (STATE_FILE in its folder), so the
    agent's scheduled tasks run on it too, and a sub-agent follows its parent.
  * Only the agent's own steps (they carry tools) switch; a small helper request
    made during one (a title, a summary) stays on the usual model.
  * Only the premium provider's requests switch (FC_PREMIUM_PROVIDER, else the
    first one in the chain): the fallbacks after it keep their own models, so a
    turn that falls through still gets an answer.
  * The reply says which model wrote it ("· Terra" beside it).
  * No premium model set: no button, and a "premium" flag does nothing.

From Talon (FreeClaw's hosted version), where it has been the Terra button
since 2026-12-07. Each model keeps its own prompt cache, so a conversation's
first Terra step writes its prompt into Terra's cache once; later ones read it.
"""
import functools
import json
import os
import threading

from src.logging_setup import get_logger

logger = get_logger(__name__)

MODEL_ENV = "FC_PREMIUM_MODEL"
LABEL_ENV = "FC_PREMIUM_LABEL"
PROVIDER_ENV = "FC_PREMIUM_PROVIDER"
STATE_FILE = ".premium.json"
WANT_ATTR = "fc_premium_wanted"          # set on the session by /chat for the message it's sending

_lock = threading.Lock()


def model():
    return os.environ.get(MODEL_ENV, "").strip() or None


def label(name=None):
    """What the button and the reply call it: FC_PREMIUM_LABEL, else the
    model's last word ("gpt-6.1-terra" -> "Terra")."""
    explicit = os.environ.get(LABEL_ENV, "").strip()
    if explicit:
        return explicit
    name = name or model() or ""
    word = name.replace("_", "-").rsplit("-", 1)[-1]
    return word.capitalize() if word and word.isalpha() else (name or "Premium")


def provider(first=None):
    """The provider whose requests switch to the premium model."""
    return os.environ.get(PROVIDER_ENV, "").strip() or first


def _path(static_dir):
    return os.path.join(static_dir, STATE_FILE) if static_dir else None


def switched_on(static_dir):
    path = _path(static_dir)
    if not path:
        return False
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f).get("on") is True
    except (OSError, ValueError, AttributeError):
        return False


def switch(static_dir, on):
    """Turn the agent's button on or off. False if it couldn't be kept."""
    path = _path(static_dir)
    if not path:
        return False
    with _lock:
        try:
            os.makedirs(static_dir, exist_ok=True)
            if on:
                tmp = f"{path}.{os.getpid()}.tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump({"on": True}, f)
                os.replace(tmp, path)
            elif os.path.exists(path):
                os.remove(path)
        except OSError:
            return False
    return True


def swap(provider_name, first_provider, call_kwargs, sess):
    """call_kwargs with the premium model, if this turn is on it and this is
    the premium provider and one of the agent's own steps; else unchanged."""
    m = model()
    if not (m and getattr(sess, "fc_terra", False) and call_kwargs.get("tools")):
        return call_kwargs
    if provider_name != provider(first_provider):
        return call_kwargs
    tag = getattr(sess, "turn_tag", None)
    word = label(m)
    if isinstance(tag, str) and word not in tag:
        sess.turn_tag = tag + " · " + word
    return {**call_kwargs, "model": m}


def install(agent, parent_dir=None):
    """Wrap agent.agent_stream: at the start of each turn, whether it's on the
    premium model. A message from the person: the button as it was sent with
    it; a scheduled task or sub-agent: the agent's (or parent's) switch.
    `parent_dir(name)` gives a sub-agent's parent's folder. Idempotent."""
    if getattr(agent, "_fc_premium", False):
        return
    agent._fc_premium = True
    stream = agent.agent_stream

    @functools.wraps(stream)
    def agent_stream(*args, **kwargs):
        user_input = kwargs.get("user_input", args[0] if args else None)
        sess = agent._sess()
        owner = user_input is not None
        if owner:
            on = False
            if model():
                nested = getattr(sess, "depth", 0) > 0
                if not kwargs.get("ping") and not nested:
                    on = bool(getattr(sess, WANT_ATTR, False))
                else:
                    # The agent's own folder (static/<user>/), where /api/premium
                    # keeps the switch; static_dir is its files/ inside it.
                    folder = getattr(sess, "static_dir", None)
                    folder = os.path.dirname(os.path.normpath(folder)) if folder else None
                    if parent_dir is not None:
                        try:
                            folder = parent_dir(getattr(sess, "name", None)) or folder
                        except Exception:                # noqa: BLE001 — its own folder, then
                            pass
                    on = switched_on(folder)
            sess.fc_terra = on
            setattr(sess, WANT_ATTR, False)
        try:
            yield from stream(*args, **kwargs)
        finally:
            if owner:
                sess.fc_terra = False
    agent.agent_stream = agent_stream
