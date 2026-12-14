"""Quick setup: two keys and FreeClaw is set up the way Talon runs it.

Settings → Providers → Quick setup. Paste a Jev key and an OpenAI key and this
configures, in one step, everything Talon (FreeClaw's hosted version) uses:

  * OpenAI as the first provider, on the Responses API (tools and reasoning
    together), with the base model (Luna, gpt-6-luna);
  * the advisor on (src/advisor.py) with its own model (Sol, gpt-6.2-sol): the
    model that steps in when a turn goes wrong;
  * the bigger model behind the composer's Terra button (gpt-6.1-terra);
  * the vision model (get_image_description) on the same provider;
  * Jev routing (src/jev.py), which reads each message first and sends the model
    only the tools, history and memory it needs.

Prompt caching and reasoning effort need nothing set: FreeClaw tags each agent's
requests so OpenAI keeps its conversation cached for a day (agent._send,
CACHE_*), and thinks harder on the turns that need it (src/thinking.py).

Everything it writes is an ordinary setting, so anyone who wants more can change
it by hand: other providers as fallbacks after OpenAI, a different base, advisor
or Terra model (Settings → Models), or no Jev key at all, which leaves routing to
the built-in classifier. Running it again replaces the keys and models it set and
leaves everything else alone.

Each preset says which provider it adds and which models fill the three roles.
"""
import httpx

from src.logging_setup import get_logger

logger = get_logger(__name__)

ADVISOR_ENV = "FC_ADVISOR"
ADVISOR_MODEL_ENV = "FC_ADVISOR_MODEL"
PREMIUM_MODEL_ENV = "FC_PREMIUM_MODEL"     # the Terra button's model (src/premium.py)
PREMIUM_PROVIDER_ENV = "FC_PREMIUM_PROVIDER"   # ...and the provider it's asked of
PREMIUM_LABEL_ENV = "FC_PREMIUM_LABEL"         # ...and what the button says
PRESET_ENV = "FC_QUICK_SETUP"              # which preset was used last, for the page

PRESETS = {
    "openai": {
        "label": "OpenAI",
        "provider": {"name": "OpenAI", "url": "https://api.openai.com/v1", "api": "responses"},
        "base": "gpt-6-luna",
        "advisor": "gpt-6.2-sol",
        "premium": "gpt-6.1-terra",
        "premium_label": "Terra",
        "check": "https://api.openai.com/v1/models",
        "key_hint": "sk-",
        "get_key": "https://platform.openai.com/api-keys",
    },
    # Claude in OpenAI's place: the same three roles on Anthropic's models
    # (src/anthropic_api.py) — Sonnet as the everyday model, Opus behind the
    # Terra button and as the advisor.
    "claude": {
        "label": "Anthropic",
        "provider": {"name": "Claude", "url": "https://api.anthropic.com", "api": "anthropic"},
        "base": "claude-sonnet-5-5",
        "advisor": "claude-opus-5-5",
        "premium": "claude-opus-5-5",
        "premium_label": "Opus",
        "key_hint": "sk-ant-",
        "get_key": "https://console.anthropic.com/settings/keys",
    },
}


class SetupError(ValueError):
    """Something the person can fix: said as it is."""


def clean_key(key, what):
    key = str(key or "").strip()
    if not key:
        raise SetupError(f"Paste your {what} key.")
    if any(c in key for c in "'\"\r\n \t"):
        raise SetupError(f"That doesn't look like a {what} key.")
    return key


def check_key(preset, key, get=None):
    """(ok, message) for `key` against the preset's provider: a 401 or 403 is a
    wrong key; anything else (the network, a slow answer) lets it through,
    since the first message will say so plainly if it really doesn't work."""
    spec = PRESETS[preset]
    if spec["provider"].get("api") == "anthropic":
        import src.anthropic_api as anthropic_api
        return anthropic_api.check_key(key)
    get = get or httpx.get
    try:
        r = get(spec["check"], headers={"Authorization": f"Bearer {key}"}, timeout=10)
    except Exception as e:                       # noqa: BLE001 — unchecked, not refused
        logger.warning("Quick setup: couldn't check the %s key (%s)", spec["label"], type(e).__name__)
        return True, ""
    if r.status_code in (401, 403):
        return False, f"{spec['label']} didn't accept that key."
    return True, ""


def plan(preset, key, providers):
    """What quick setup writes for `preset` with `key`, given the providers
    already configured: (providers, env updates, vision provider name).

    The preset's provider goes first, enabled, with its key and base model. If
    one is already there (the same address), it's updated in place rather than
    added twice; every other provider stays, after it, as a fallback."""
    if preset not in PRESETS:
        raise SetupError("Pick a provider to set up.")
    spec = PRESETS[preset]
    base = dict(spec["provider"], key=key, model=spec["base"], enabled=True)
    same = lambda p: str(p.get("url", "")).rstrip("/") == base["url"].rstrip("/")   # noqa: E731
    kept = [p for p in providers if not same(p)]
    old = next((p for p in providers if same(p)), None)
    if old is not None:
        base["name"] = old.get("name") or base["name"]
    if any(p.get("name") == base["name"] for p in kept):
        base["name"] = f"{base['name']} (quick setup)"
    env = {
        ADVISOR_ENV: "on",
        ADVISOR_MODEL_ENV: spec["advisor"],
        PREMIUM_MODEL_ENV: spec["premium"],
        PREMIUM_PROVIDER_ENV: base["name"],
        PREMIUM_LABEL_ENV: spec["premium_label"],
        PRESET_ENV: preset,
    }
    return [base] + kept, env, base["name"]


def status(env, providers, jev_key):
    """What the page shows: which preset is in use and what it set."""
    preset = (env.get(PRESET_ENV) or "").strip()
    spec = PRESETS.get(preset)
    out = {"preset": preset if spec else "", "jev": bool(jev_key),
           "advisor": (env.get(ADVISOR_ENV) or "").strip().lower() in ("1", "on", "true", "yes"),
           "advisor_model": env.get(ADVISOR_MODEL_ENV) or "",
           "premium_model": env.get(PREMIUM_MODEL_ENV) or "",
           "presets": [{"id": k, "label": v["label"], "base": v["base"], "advisor": v["advisor"],
                        "premium": v["premium"], "premium_label": v["premium_label"],
                        "get_key": v["get_key"], "key_hint": v["key_hint"]} for k, v in PRESETS.items()]}
    if spec:
        url = spec["provider"]["url"].rstrip("/")
        mine = next((p for p in providers if str(p.get("url", "")).rstrip("/") == url), None)
        out["provider"] = mine.get("name") if mine else ""
        out["key_hint"] = (mine.get("key") or "")[-4:] if mine and len(mine.get("key") or "") >= 12 else ""
        out["base_model"] = mine.get("model") if mine else ""
    return out
