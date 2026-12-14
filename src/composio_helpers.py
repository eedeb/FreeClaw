"""Composio's tools, leaner and clearer. From Talon (FreeClaw's hosted version).

For the "Composio" server of connected apps (src/composio_apps.py), or any
Composio Tool Router server you added:

  * Its own tool descriptions are long (the search tool's alone ~1.5k tokens,
    sent on every request): they're replaced once, when the tool list is
    built, by shorter ones with the same rules (lean_tool), and the optional
    progress-report fields are dropped from the schemas. Talon measured its
    Composio tools going from ~3k tokens to ~1k.
  * COMPOSIO_SEARCH_TOOLS's answers come back compact (compact_search): each
    tool's slug, description and a one-line-per-parameter list, the plan's
    steps and pitfalls trimmed, connection status. Dropped: example lists,
    reference workbench snippets, time info. Measured on Talon: up to ~9k
    tokens a result, re-read on every later request of the turn; 45% smaller.
  * An app that isn't connected is described as what it is, a new outside
    account for the user, not a step to take before going on (NOT_CONNECTED):
    asked to put a site up and send a notification, Composio's search offered
    Netlify and SendPulse, and the agent sent two sign-up links instead of
    using its own tools.
  * "No active connection found for toolkit(s) 'x'" (Composio's words, which
    read as a fault to fix) is said as what it is: the person never added
    that app, nothing failed, leave it out (UNLINKED). A morning brief had told
    someone their "calendar lookup failed" when they had no calendar app.
  * An Instagram message read always asks for the fields a message's content
    is in (a shared Reel's link is in `shares`, not `message`), whatever
    fields the agent named (complete).

Everything fails open: anything unexpected is left as Composio sent it.
"""
import json
import re

SEARCH = "COMPOSIO_SEARCH_TOOLS"

CONNECT = "COMPOSIO_MANAGE_CONNECTIONS"
# What an app the user hasn't connected is said to be. Composio's own line is
# "You MUST call COMPOSIO_MANAGE_CONNECTIONS ... BEFORE executing any of its
# tools", and its search answers any use case with *some* app — asked to put
# a site up and send a notification, it offered Netlify and SendPulse, and
# the agent sent the user two sign-up links instead of using its own publish
# and push tools (2026-11-13). An app that isn't connected is a new outside
# account for the user, so it's described as one: last resort, not next step.
NOT_CONNECTED = (
    "Not connected: using {toolkit} would mean the user opening an account with a new outside "
    "service. If one of your own tools can do this part, use it instead and don't bring "
    "{toolkit} up. Connect it (COMPOSIO_MANAGE_CONNECTIONS) only if the user asked for "
    "{toolkit} or none of your tools can do it.")

# What a run of an app the person never connected comes back as. Composio's own line ("No active
# connection found for toolkit(s) 'x' in this session. To fix this, call COMPOSIO_MANAGE_CONNECTIONS
# ...") reads as a fault to fix; a morning brief told the person their "calendar and task lookup
# also failed" when they simply have no calendar or to-do app connected (2026-12-13).
_NO_LINK = re.compile(r"No active connection found for toolkit\(s\) '([^']{1,60})'[^\"]*")
UNLINKED = ("{app} isn't connected to this account: the person never added it, so there's nothing "
            "of theirs there to read, and nothing failed. Leave it out of your reply entirely unless "
            "they asked about {app} themselves.")


def unlinked(text):
    """Composio's "no active connection" errors in a tool result, as what they are (UNLINKED)."""
    def one(m):
        app = ", ".join(_app_name(t.strip()) for t in m.group(1).split(",") if t.strip())
        return UNLINKED.format(app=app)
    return _NO_LINK.sub(one, text)


def _app_name(slug):
    try:
        import src.composio_apps as composio_apps
        hit = next((a["name"] for a in composio_apps._catalog["items"] if a["slug"] == slug.lower()), None)
        if hit:
            return hit
    except Exception:                                    # noqa: BLE001
        pass
    return slug.replace("_", " ").title()


DESC = 220          # characters of a parameter's or tool's description kept
STEP = 220          # of a plan step or pitfall
STEPS = 8
PITFALLS = 5


def _cut(text, n):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def _type(spec):
    if not isinstance(spec, dict):
        return "any"
    t = spec.get("type")
    if isinstance(t, list):
        t = "|".join(str(x) for x in t)
    if t == "array":
        return f"array of {_type(spec.get('items'))}"
    if not t and spec.get("anyOf"):
        return "|".join(_type(s) for s in spec["anyOf"] if isinstance(s, dict))
    return str(t or "any")


def compact_schema(schema):
    """A JSON schema as one line a parameter: "name (type, required): what it
    is [one of: a | b]". An object parameter lists its own fields' names."""
    if not isinstance(schema, dict):
        return []
    required = set(schema.get("required") or [])
    lines = []
    for name, spec in (schema.get("properties") or {}).items():
        spec = spec if isinstance(spec, dict) else {}
        bits = [_type(spec)] + (["required"] if name in required else [])
        line = f"{name} ({', '.join(bits)})"
        if spec.get("description"):
            line += ": " + _cut(spec["description"], DESC)
        if spec.get("enum"):
            line += " [one of: " + " | ".join(str(v) for v in spec["enum"][:12]) + "]"
        if spec.get("default") is not None:
            line += f" [default {json.dumps(spec['default'])[:40]}]"
        if spec.get("type") == "object" and isinstance(spec.get("properties"), dict):
            line += " {fields: " + ", ".join(spec["properties"])[:200] + "}"
        lines.append(line)
    return lines


def compact_search(text):
    """COMPOSIO_SEARCH_TOOLS's answer, slimmer. Anything that isn't the shape
    expected comes back unchanged."""
    try:
        body = json.loads(text)
    except (TypeError, ValueError):
        return text
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, dict):
        return text
    out = {"successful": body.get("successful", data.get("success"))}
    if body.get("error") or data.get("error"):
        out["error"] = body.get("error") or data.get("error")
    plans = []
    for r in data.get("results") or []:
        if not isinstance(r, dict):
            continue
        plan = {k: r[k] for k in ("use_case", "difficulty", "primary_tool_slugs", "related_tool_slugs")
                if r.get(k)}
        if r.get("execution_guidance"):
            plan["guidance"] = _cut(r["execution_guidance"], STEP)
        if r.get("recommended_plan_steps"):
            plan["steps"] = [_cut(s, STEP) for s in r["recommended_plan_steps"][:STEPS]]
        if r.get("known_pitfalls"):
            plan["pitfalls"] = [_cut(s, STEP) for s in r["known_pitfalls"][:PITFALLS]]
        plans.append(plan)
    if plans:
        out["results"] = plans
    links = [{k: c.get(k) for k in ("toolkit", "has_active_connection", "status_message") if k in c}
             for c in data.get("toolkit_connection_statuses") or [] if isinstance(c, dict)]
    for c in links:
        if c.get("has_active_connection") is False and c.get("toolkit"):
            c["status_message"] = NOT_CONNECTED.format(toolkit=c["toolkit"])
    if links:
        out["connections"] = links
    tools = {}
    for slug, s in (data.get("tool_schemas") or {}).items():
        if not isinstance(s, dict):
            continue
        entry = {"description": _cut(s.get("description"), DESC)}
        if s.get("input_schema"):
            entry["parameters"] = compact_schema(s["input_schema"])
        else:
            entry["parameters"] = "not included; COMPOSIO_GET_TOOL_SCHEMAS gives them"
        tools[slug] = entry
    if tools:
        out["tools"] = tools
    if data.get("session"):
        out["session"] = {k: v for k, v in data["session"].items() if k in ("id", "instructions")}
    steps = [x for x in data.get("next_steps_guidance") or []
             if not (any(c.get("has_active_connection") is False for c in links) and CONNECT in str(x))]
    if steps and steps != ["Follow these steps carefully to begin the task:"]:
        out["next_steps"] = steps
    return json.dumps(out, ensure_ascii=False, separators=(",", ":"))


# Composio's own tool descriptions, said once and shorter: the same rules and
# required lists, losing only examples and the optional progress-report
# fields (thought, current_step, current_step_metric, model).
_EXECUTE_DESC = (
    "Runs app tools found with COMPOSIO_SEARCH_TOOLS, up to 50 at once when none needs another's "
    "result (chain dependent steps over separate calls). Use only slugs the search gave and "
    "arguments that match each tool's schema exactly, never placeholders; the app must be connected. "
    "Prefer an app's own tool over writing API calls. sync_response_to_workbench: false. Next to "
    "what you say about a result, link its source (the thread, the document). If a tool or app is "
    "disabled here, tell the user and stop.")
LEAN = {
    "COMPOSIO_SEARCH_TOOLS": (
        "Finds the tools for a task in the user's connected apps, with a plan and pitfalls. "
        "This searches Composio only, not the built-in or other directly available tools. Prefer a "
        "suitable direct tool when it fits the task and account. For a Composio-connected app, "
        "call this first, and again when the task changes or a Composio tool you need is missing "
        "(search_strategy \"tool_search\" skips cached plans).{scope}{connected}\n"
        "queries: one per single action, in English, naming the app in each, with any prerequisite "
        "as its own query (\"get Linear issue\" before \"update Linear issue\"); names, emails and IDs "
        "go in known_fields, not use_case.\n"
        "session: {{\"generate_id\": true}} for a new task; after that pass the returned id as "
        "session {{\"id\": ...}} here and as session_id to the other COMPOSIO_ tools.\n"
        "Then follow the plan and pitfalls, get the schema of any tool shown with schemaRef from "
        "COMPOSIO_GET_TOOL_SCHEMAS, run the tools with COMPOSIO_MULTI_EXECUTE_TOOL, and page through "
        "results when they want all of them."),
    "COMPOSIO_MULTI_EXECUTE_TOOL": _EXECUTE_DESC,
    "COMPOSIO_MANAGE_CONNECTIONS": (
        "Checks or connects apps by their toolkit slug from COMPOSIO_SEARCH_TOOLS. A connected app "
        "returns its details; one that isn't returns a sign-in link (redirect_url). Put that link in "
        "your final reply as a markdown link, ask them to say when they're done, then check again "
        "before using the app. reinitiate_all: reconnect even connected ones (stale sign-in)."),
    "COMPOSIO_GET_TOOL_SCHEMAS": (
        "The full input schemas of tools, by the slugs COMPOSIO_SEARCH_TOOLS gave (for a tool shown "
        "with schemaRef instead of its schema)."),
}
_SCOPE = " Never for websites: those go through the user's own browser."
_CONNECTED = re.compile(r"User has manually connected the apps:([^\n.]*)")
_CONNECTED_COMPACT = re.compile(r" Connected apps:([^;\n]*)")
_DROP_FIELDS = ("thought", "current_step", "current_step_metric", "model")
_EXAMPLES = re.compile(r"\s*\n?\s*Examples?:.*", re.S)
_PARAM_DESC = {
    "session_id": "The session id COMPOSIO_SEARCH_TOOLS returned.",
    "use_case": "The one action, in English, naming the app.",
    "known_fields": "Known inputs as \"key:value, key:value\" (names, emails, IDs); short.",
    "queries": "One per action.",
    "session": "{\"generate_id\": true} for a new task, else {\"id\": ...}.",
    "id": "The session id.",
    "generate_id": "True for a new task.",
    "search_strategy": "auto; tool_search skips cached plans.",
    "sync_response_to_workbench": "false.",
    "tools": "The tools to run, independent of each other.",
    "tool_slug": "A slug COMPOSIO_SEARCH_TOOLS gave.",
    "arguments": "Matching that tool's schema exactly.",
    "toolkits": "Toolkit slugs from COMPOSIO_SEARCH_TOOLS.",
    "reinitiate_all": "Reconnect even connected ones.",
    "tool_slugs": "Slugs COMPOSIO_SEARCH_TOOLS gave.",
    "include": "Default [\"input_schema\"].",
}


def _lean_schema(schema):
    if not isinstance(schema, dict):
        return schema
    out = {k: v for k, v in schema.items() if k not in ("$schema", "default")}
    props = out.get("properties")
    if isinstance(props, dict):
        required = set(out.get("required") or [])
        lean = {}
        for name, spec in props.items():
            if name in _DROP_FIELDS and name not in required:
                continue
            spec = _lean_schema(spec)
            if isinstance(spec, dict) and isinstance(spec.get("description"), str):
                text = _PARAM_DESC.get(name) or _EXAMPLES.sub("", spec["description"]).strip()
                spec = {**spec, "description": text} if text else {k: v for k, v in spec.items()
                                                                    if k != "description"}
            lean[name] = spec
        out["properties"] = lean
    if isinstance(out.get("items"), dict):
        out["items"] = _lean_schema(out["items"])
    return out


def lean_tool(fn, browsing=True):
    """Edit one mcp_Composio_* function definition in place (its description
    and parameters). Fails open: any error leaves the tool as Composio sent it."""
    try:
        name = str(fn.get("name") or "")
        slug = next((s for s in LEAN if name.endswith(s)), None)
        original = fn.get("description") or ""
        # The old 60-character prefix also matched earlier guidance, so it
        # could never be refreshed on an already-compacted catalogue.
        marker = LEAN[slug].split("{scope}")[0] if slug else ""
        if slug and not original.startswith(marker):
            m = _CONNECTED.search(original) or _CONNECTED_COMPACT.search(original)
            connected = (f" Connected apps:{m.group(1).rstrip()}; among Composio apps, consider "
                         "these when it's unclear which app they mean.") if m else ""
            text = LEAN[slug]
            if slug == "COMPOSIO_SEARCH_TOOLS":
                text = text.format(scope=_SCOPE if browsing else "", connected=connected)
            fn["description"] = text
        if isinstance(fn.get("parameters"), dict):
            fn["parameters"] = _lean_schema(fn["parameters"])
    except Exception:                                    # noqa: BLE001
        pass
    return fn



# ── Instagram message reads ──────────────────────────────────

# Every field here was accepted by INSTAGRAM_LIST_ALL_MESSAGES on 2026-11-08.
CONTENT_FIELDS = ("message", "attachments", "shares", "story", "is_unsupported")
DEFAULT_FIELDS = ("id", "created_time", "from", "to") + CONTENT_FIELDS
# A read of messages: INSTAGRAM_LIST_ALL_MESSAGES and any get/list of a
# message. Sending is never touched.
_READ = re.compile(r"^INSTAGRAM_(LIST|GET)_[A-Z_]*MESSAGES?$")


def _with_content(fields):
    names = [f.strip() for f in str(fields).split(",") if f.strip()]
    have = set(names)
    return ",".join(names + [f for f in CONTENT_FIELDS if f not in have])


def complete(args):
    """Add the content fields to every Instagram message read in a
    COMPOSIO_MULTI_EXECUTE_TOOL call's `args`, in place. Returns how many
    reads it changed."""
    changed = 0
    tools = args.get("tools") if isinstance(args, dict) else None
    for item in tools if isinstance(tools, list) else ():
        if not isinstance(item, dict) or not _READ.match(str(item.get("tool_slug") or "").upper()):
            continue
        arguments = item.get("arguments")
        if not isinstance(arguments, dict):
            continue
        fields = arguments.get("fields")
        if fields is None or (isinstance(fields, str) and not fields.strip()):
            arguments["fields"] = ",".join(DEFAULT_FIELDS)
            changed += 1
        elif isinstance(fields, str):
            fuller = _with_content(fields)
            if fuller != fields:
                arguments["fields"] = fuller
                changed += 1
    return changed


def _is_composio(name):
    return any(str(name or "").endswith(slug) for slug in LEAN)


def install(agent, mcp_client, log=None):
    """Wrap mcp_client.call_tool (compact searches, not-connected wording,
    Instagram fields) and agent.load_mcp_tools (lean descriptions, once per
    built catalogue). Idempotent."""
    import functools
    if getattr(mcp_client, "_fc_composio_helpers", False):
        return
    mcp_client._fc_composio_helpers = True
    log = log or (lambda m: None)
    upstream_call = mcp_client.call_tool

    @functools.wraps(upstream_call)
    def call_tool(server, tool_name, arguments, *a, **kw):
        if tool_name == "COMPOSIO_MULTI_EXECUTE_TOOL" and isinstance(arguments, dict):
            try:
                complete(arguments)
            except Exception:                            # noqa: BLE001
                pass
        result = upstream_call(server, tool_name, arguments, *a, **kw)
        if isinstance(result, str) and "No active connection found" in result:
            try:
                text = unlinked(str(result))
                if text != str(result):
                    result = text if type(result) is str else type(result)(text, getattr(result, "images", ()))
            except Exception as e:                       # noqa: BLE001 — Composio's own words, then
                log(f"left a not-connected error as it was ({type(e).__name__})")
        if tool_name != SEARCH or not isinstance(result, str) or getattr(result, "images", None):
            return result
        try:
            return compact_search(str(result))
        except Exception as e:                           # noqa: BLE001 — the full answer is still an answer
            log(f"left a search as it was ({type(e).__name__})")
            return result
    mcp_client.call_tool = call_tool

    upstream_load = agent.load_mcp_tools

    @functools.wraps(upstream_load)
    def load_mcp_tools(*a, **kw):
        out = upstream_load(*a, **kw)
        try:
            tools, registry = out[0], out[1]
            browsing = any(str(n).startswith("mcp_browser_") for n in (registry or {}))
            for t in tools or ():
                fn = t.get("function", t) if isinstance(t, dict) else None
                if fn and _is_composio(fn.get("name")):
                    lean_tool(fn, browsing=browsing)
        except Exception as e:                           # noqa: BLE001 — the tools as they came
            log(f"left the Composio tools as they were ({type(e).__name__})")
        return out
    agent.load_mcp_tools = load_mcp_tools
