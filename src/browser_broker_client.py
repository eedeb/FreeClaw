"""MCP server that borrows a browser instead of launching one.

FreeClaw normally runs shadow-web's MCP server in a child process that starts
its own Chromium (src/browser_mcp_shim.py). That is right for a self-hosted
install, where the browser is yours alone. On a multi-tenant host it means a
whole browser — browser, gpu, network and zygote processes, ~164MB before a
page is open — per tenant who switches the server on.

When `FC_BROWSER_BROKER` names a broker socket, this module takes that child's
place. It speaks MCP to FreeClaw exactly as shadow-web would, and forwards each
tool call over a unix socket to a broker that holds one shared Chromium and
gives this tenant its own BrowserContext inside it. Nothing here imports
playwright or shadow-web, so the child itself costs a few MB rather than 51.

**The cookies stay ours.** The broker keeps no store and is told no paths: this
process reads the storage_state out of its own profile directory, sends it when
its session is created, and writes back whatever the broker returns when the
cookies change. Which tenant a session belongs to is decided by the kernel
(SO_PEERCRED on the socket), not by anything sent over it, so one tenant cannot
ask for another's session.

Nothing here may write to stdout: that's the JSON-RPC channel to FreeClaw.
Diagnostics go to stderr.
"""

import json
import os
import socket
import sys
import tempfile

PROTOCOL_VERSION = "2025-06-18"
SERVER_INFO = {"name": "shadow-web (shared browser)", "version": "1.0"}
CONNECT_TIMEOUT = 10


def _log(message):
    print(f"[browser-broker-client] {message}", file=sys.stderr, flush=True)


def _state_path():
    return (os.environ.get("FC_BROWSER_STORAGE_STATE") or "").strip() or None


def _profile():
    """The FreeClaw user this child browses as.

    Taken from the profile directory's name, which src/browser_profiles.py
    derives from the user — so two users of one tenant get two contexts in the
    shared browser, the same separation they get from two child processes
    today. The broker validates it and resolves it only within this uid."""
    path = _state_path()
    if not path:
        return "default"
    return os.path.basename(os.path.dirname(path)) or "default"


def _load_state():
    path = _state_path()
    if not path or not os.path.exists(path) or os.path.getsize(path) == 0:
        return None
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        _log(f"ignoring unreadable storage state at {path}: {e}")
        return None


def _save_state(state):
    """Persist cookies the browsing session picked up, returning the file's
    new mtime so the caller can tell its own write apart from somebody else's.

    Atomic replace, because the human sign-in flow (src/browser_takeover.py)
    writes the same file: a half-written auth.json is a signed-out user."""
    path = _state_path()
    if not path:
        return None
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".auth-")
        with os.fdopen(fd, "w") as f:
            json.dump(state, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        return os.path.getmtime(path)
    except OSError as e:
        _log(f"couldn't save cookies to {path}: {e}")
        return None


class Broker:
    """The socket, reconnected on demand."""

    def __init__(self, path):
        self.path = path
        self._sock = None
        self._file = None
        self._state_stamp = None

    def _connect(self):
        if self._sock is not None:
            return
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(CONNECT_TIMEOUT)
        sock.connect(self.path)
        sock.settimeout(None)      # calls are bounded by FreeClaw's own timeout
        self._sock = sock
        self._file = sock.makefile("rwb")

    def close(self):
        try:
            if self._file is not None:
                self._file.close()
            if self._sock is not None:
                self._sock.close()
        except OSError:
            pass
        self._sock = self._file = None

    def request(self, payload, retry=True):
        """One round trip. Reconnects once if the broker was restarted under
        us, which otherwise turns a service restart into a dead tool for the
        rest of the conversation."""
        try:
            self._connect()
            self._file.write((json.dumps(payload) + "\n").encode())
            self._file.flush()
            line = self._file.readline()
        except (OSError, ValueError) as e:
            self.close()
            if retry:
                return self.request(payload, retry=False)
            raise RuntimeError(f"browser service unreachable: {e}") from None
        if not line:
            self.close()
            if retry:
                return self.request(payload, retry=False)
            raise RuntimeError("browser service closed the connection")
        return json.loads(line)

    def call(self, tool, args):
        """A tool call, sending our cookies if the broker has no session yet."""
        self._drop_if_signed_in_since()
        req = {"op": "call", "tool": tool, "args": args or {}, "profile": _profile()}
        reply = self.request(req)
        if not reply.get("ok") and reply.get("need_state"):
            req["state"] = _load_state()
            reply = self.request(req)
        if not reply.get("ok"):
            raise RuntimeError(reply.get("error") or "browser service refused the call")
        if reply.get("state") is not None:
            # Remember the mtime of our *own* write. Without this the watcher
            # below sees the file change after every call that picked up a
            # cookie — which on any real site is every call — decides the
            # human must have signed in behind us, and releases the session.
            # The page goes with it, so the next tool call lands on a fresh
            # context and fails with "No page loaded. Call navigate(url)
            # first." The session lived about fifteen seconds, which is one
            # call, and browsing never got past the first page.
            stamp = _save_state(reply["state"])
            if stamp is not None:
                self._state_stamp = stamp
        return reply.get("content") or []

    def _drop_if_signed_in_since(self):
        """Start a fresh context when the human has signed in behind our back.

        src/browser_takeover.py writes the same auth.json from a headful
        browser while this session may already be open, and a context that was
        built from the old file keeps browsing signed out — which reads to the
        user as "the sign-in didn't take". Cheap to watch: one stat() per call
        against a file we already know the path of."""
        path = _state_path()
        try:
            stamp = os.path.getmtime(path) if path else None
        except OSError:
            stamp = None
        if stamp is not None and self._state_stamp is not None and stamp != self._state_stamp:
            _log("saved logins changed on disk — restarting the browser session")
            try:
                self.request({"op": "release", "profile": _profile()})
            except RuntimeError:
                pass          # the next call recreates it anyway
        self._state_stamp = stamp

    def tools(self):
        reply = self.request({"op": "tools"})
        if not reply.get("ok"):
            raise RuntimeError(reply.get("error") or "browser service refused tools/list")
        return reply.get("tools") or []


def _send(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def _result(request_id, result):
    _send({"jsonrpc": "2.0", "id": request_id, "result": result})


def _error(request_id, code, message):
    _send({"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}})


def main():
    path = (os.environ.get("FC_BROWSER_BROKER") or "").strip()
    if not path:
        raise SystemExit("FC_BROWSER_BROKER is not set")
    broker = Broker(path)
    _log(f"proxying shadow-web to {path} as profile {_profile()!r}")

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        method = msg.get("method")
        request_id = msg.get("id")
        if request_id is None:
            continue           # a notification: nothing to answer

        if method == "initialize":
            _result(request_id, {"protocolVersion": PROTOCOL_VERSION,
                                 "capabilities": {"tools": {}},
                                 "serverInfo": SERVER_INFO})
        elif method == "tools/list":
            try:
                _result(request_id, {"tools": broker.tools()})
            except Exception as e:                       # noqa: BLE001
                _error(request_id, -32603, str(e))
        elif method == "tools/call":
            params = msg.get("params") or {}
            try:
                content = broker.call(params.get("name") or "",
                                      params.get("arguments") or {})
                _result(request_id, {"content": content, "isError": False})
            except Exception as e:                       # noqa: BLE001
                # Answered, not raised: the model gets a sentence it can act on
                # and the turn continues, which is what every other tool failure
                # does here.
                _result(request_id, {"content": [{"type": "text", "text": str(e)}],
                                     "isError": True})
        elif method == "ping":
            _result(request_id, {})
        else:
            _error(request_id, -32601, f"method not found: {method}")


if __name__ == "__main__":
    main()
