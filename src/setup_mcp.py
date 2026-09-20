"""The setup wizard's own tools: look at the account, create their agent, add
an MCP server.

Offered to one profile — the one with the wizard marker (src/wizard.py) — and
to nobody else. It is the difference between onboarding that reads instructions
aloud and onboarding that does the work: the wizard can see that four providers
arrived, add the Composio URL they pasted, and create the agent it then hands
them over to.

Nothing here touches the account's files directly. It asks the FreeClaw process
that spawned it, over loopback, because that process already holds the code
that knows what a valid profile name is, which account owns what, and how a
server list is written safely — and duplicating any of that here is how the two
copies drift into disagreeing about who owns a file.

Which account it acts on is not a parameter. It comes from the environment the
app set when it spawned this child (mcp_client.for_user), so a model that
invents an account name in a tool call cannot reach one.

Nothing may write to stdout: that's the JSON-RPC channel to FreeClaw.
"""

import json
import os
import sys
import urllib.error
import urllib.request

PROTOCOL_VERSION = "2025-06-18"
SERVER_INFO = {"name": "setup-wizard", "version": "1.0"}
TIMEOUT = 20

TOOLS = [
    {
        "name": "setup_status",
        "description": (
            "What this account has configured so far: its LLM providers in the "
            "order they are tried, which MCP servers exist and which are on, "
            "whether Discord is linked, and which agents exist. Check this "
            "before and after each setup step instead of asking them whether "
            "something worked."),
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "create_user",
        "description": (
            "Create the person's own agent — the profile they use after setup "
            "is done. `about` is written into its long-term memory before its "
            "first turn, so put their name, roughly where they are, and "
            "anything else worth knowing in it. One call; if they want a "
            "second profile later they can make it from the picker. "
            "Only call this with details the person has actually given you in "
            "this conversation: it creates something they will see and have to "
            "delete themselves, so a guessed name or an assumed city is worse "
            "than asking. If you do not know what to call them, ask first."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string",
                         "description": "What to call the agent, e.g. their first name."},
                "about": {"type": "string",
                          "description": "What it should already know about them."},
            },
            "required": ["name"],
        },
    },
    {
        "name": "add_mcp_server",
        "description": (
            "Add an MCP server to this account and switch it on — for a URL "
            "the person pastes, such as the one Composio gives them. It "
            "applies to every agent on the account. Only http(s) servers; the "
            "built-in ones are switched on in Settings, not added here."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "A short label, e.g. 'composio'."},
                "url": {"type": "string", "description": "The server's https URL."},
                "token": {"type": "string",
                          "description": "Bearer token, only if the server needs one "
                                         "separately from the URL."},
            },
            "required": ["name", "url"],
        },
    },
]


def _log(message):
    print(f"[setup-mcp] {message}", file=sys.stderr, flush=True)


def _ask(op, payload=None):
    """One request to the app that spawned us."""
    secret = (os.environ.get("FC_BRIDGE_SECRET") or "").strip()
    account = (os.environ.get("FC_WIZARD_ACCOUNT") or "").strip()
    profile = (os.environ.get("FC_WIZARD_PROFILE") or "").strip()
    port = (os.environ.get("FC_PORT") or "5000").strip()
    if not secret:
        raise RuntimeError(
            "Setup tools aren't available on this install — walk them through "
            "Settings by hand instead.")
    body = json.dumps({"op": op, "account": account, "profile": profile,
                       **(payload or {})}).encode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/wizard",
        data=body,
        headers={"Content-Type": "application/json", "X-FC-Bridge": secret},
        method="POST")
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return json.loads(response.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = (json.loads(e.read().decode() or "{}") or {}).get("error", "")
        except ValueError:
            pass
        raise RuntimeError(detail or f"Setup request failed ({e.code}).") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"Couldn't reach FreeClaw: {e.reason}") from None


def _status_text(data):
    """The status as something a model reads, not a JSON blob it has to parse.

    Spelled out rather than summarised into "step 1 done": what counts as done
    is the script's judgement, and a tool that decides it for the model is a
    second place the checklist lives."""
    lines = []
    providers = data.get("providers") or []
    if providers:
        lines.append("Providers, in the order they are tried:")
        for i, p in enumerate(providers, 1):
            state = "on" if p.get("enabled") else "off"
            lines.append(f"  {i}. {p.get('name')} ({state})")
    else:
        lines.append("Providers: none configured.")

    servers = data.get("servers") or []
    if servers:
        lines.append("MCP servers:")
        for s in servers:
            kind = "built-in" if s.get("builtin") else "added"
            lines.append(f"  - {s.get('name')} — {kind}, "
                         f"{'on' if s.get('enabled') else 'off'}")
    else:
        lines.append("MCP servers: none.")

    agents = data.get("agents") or []
    lines.append("Their agents: " + (", ".join(agents) if agents else
                                     "none yet — they still only have you."))
    lines.append("Discord: " + ("linked." if data.get("discord_linked")
                                else "not linked."))
    return "\n".join(lines)


def _call(name, arguments):
    """Run one tool. Returns the text to hand back."""
    if name == "setup_status":
        return _status_text(_ask("status"))

    if name == "create_user":
        profile = (arguments.get("name") or "").strip()
        about = (arguments.get("about") or "").strip()
        if not profile:
            raise RuntimeError("`name` was empty — what should the agent be called?")
        data = _ask("create_user", {"name": profile, "about": about})
        return (f"Created their agent, \"{data.get('name', profile)}\". It is in "
                "the profile picker now, and it already knows what you put in "
                "`about`. Your MCP choices were copied to it.")

    if name == "add_mcp_server":
        server = (arguments.get("name") or "").strip()
        url = (arguments.get("url") or "").strip()
        token = (arguments.get("token") or "").strip()
        if not server or not url:
            raise RuntimeError("Both `name` and `url` are needed.")
        _ask("add_mcp_server", {"name": server, "url": url, "token": token})
        return (f"Added \"{server}\" and switched it on for every agent on this "
                "account. Its tools appear on the next turn.")

    raise RuntimeError(f"No such tool: {name}")


def _rpc_result(request_id, result):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": request_id, "result": result}) + "\n")
    sys.stdout.flush()


def main():
    _log("ready")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue
        method, request_id = message.get("method"), message.get("id")
        if request_id is None:
            continue                       # a notification: nothing to answer

        if method == "initialize":
            _rpc_result(request_id, {"protocolVersion": PROTOCOL_VERSION,
                                     "capabilities": {"tools": {}},
                                     "serverInfo": SERVER_INFO})
        elif method == "tools/list":
            _rpc_result(request_id, {"tools": TOOLS})
        elif method == "tools/call":
            params = message.get("params") or {}
            try:
                text = _call(params.get("name") or "", params.get("arguments") or {})
                _rpc_result(request_id, {"content": [{"type": "text", "text": text}],
                                         "isError": False})
            except Exception as e:         # noqa: BLE001 — answered, not raised
                _rpc_result(request_id, {"content": [{"type": "text", "text": str(e)}],
                                         "isError": True})
        elif method == "ping":
            _rpc_result(request_id, {})
        else:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": request_id,
                                         "error": {"code": -32601,
                                                   "message": f"method not found: {method}"}}) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
