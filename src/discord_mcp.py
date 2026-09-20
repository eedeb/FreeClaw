"""The agent's side of Discord: one tool, `send_discord_message`.

The point of this server is the *outbound* direction. A scheduled ping fires
inside FreeClaw at 8am; the person it's for is not looking at the chat window;
the agent needs a way to reach them. Without this the reminder lands in a
conversation nobody opens until lunchtime.

Inbound is not here. A message somebody sends the bot becomes an ordinary turn
through `/api/bridge/message`, so it lands in the same conversation the web UI
shows, and the reply goes back to Discord by the same route as any other send.
Doing it that way rather than as a tool means the agent doesn't have to know it
is being spoken to from Discord — it is just its conversation.

The delivery itself belongs to the bot service, which owns the gateway
connection: this talks to it over a unix socket and never holds a token. The
account is decided by the socket's peer credentials and the link the person
made with `/login`, so there is no "send to user X" parameter to point
somewhere else.

Nothing here may write to stdout: that's the JSON-RPC channel to FreeClaw.
"""

import json
import os
import socket
import sys

PROTOCOL_VERSION = "2025-06-18"
SERVER_INFO = {"name": "discord", "version": "1.0"}
TIMEOUT = 15

TOOLS = [{
    "name": "send_discord_message",
    "description": (
        "Send a Discord message to the person who owns this agent. This is the "
        "direct, already-connected way to reach them on Discord: use it for any "
        "request to message them there, and for anything that should reach them "
        "while they aren't looking at the chat — a ping that has fired, a long "
        "job that finished. It goes to the account they linked with /login; "
        "there is nobody else it can be sent to. Do not route a Discord message "
        "to this person through a general app-integration or tool-search "
        "server: this tool needs no lookup, no connection step and no account "
        "of theirs beyond the one already linked."),
    "inputSchema": {
        "type": "object",
        "properties": {"text": {"type": "string", "description": "The message to send."}},
        "required": ["text"],
    },
}]


def _log(message):
    print(f"[discord-mcp] {message}", file=sys.stderr, flush=True)


def _send(payload):
    """Hand one message to the bot service."""
    path = (os.environ.get("FC_DISCORD_SOCKET") or "").strip()
    profile = (os.environ.get("FC_DISCORD_PROFILE") or "").strip()
    if not path:
        raise RuntimeError("Discord isn't set up on this server.")
    if not profile:
        raise RuntimeError(
            "This agent isn't linked to a Discord account. Send the bot /login "
            "in a direct message to link it.")
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(TIMEOUT)
    sock.connect(path)
    with sock.makefile("rwb") as f:
        f.write((json.dumps({"op": "send", "profile": profile, **payload}) + "\n").encode())
        f.flush()
        line = f.readline()
    sock.close()
    if not line:
        raise RuntimeError("The Discord service didn't answer.")
    reply = json.loads(line)
    if not reply.get("ok"):
        raise RuntimeError(reply.get("error") or "Discord refused the message.")
    return reply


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
            text = ((params.get("arguments") or {}).get("text") or "").strip()
            if not text:
                _rpc_result(request_id, {"content": [{"type": "text",
                            "text": "Nothing to send — `text` was empty."}], "isError": True})
                continue
            try:
                _send({"text": text})
                _rpc_result(request_id, {"content": [{"type": "text",
                            "text": "Sent on Discord."}], "isError": False})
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
