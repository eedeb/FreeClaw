"""The computer the agent works on, as tools of its own.

The Developer server (src/dev_server.py) runs commands, keeps jobs going in the
background and works on code. It is started and spoken to like an MCP server, so
its tools used to reach the model as mcp_developer_run, mcp_developer_read...,
in a group of their own that a routed turn was often sent without: the agent
saw an add-on for coding rather than something it can always use, and gave up
on things a few lines of code would have done.

So they go to the model as tools like any other of its own: `run`, `start_job`,
`search_files`..., on every turn that has tools. How they run doesn't change:
the registry entry behind each name is the same server and tool, which is what
the approval gate, undo and a host's sandbox go by.

What the Developer server and FreeClaw's file tools both did (read, write, edit
and list a file) is offered once, as read_file, create_file, edit_file and
list_files. For a file in projects/ the first three hand the call to the
Developer server, whose versions suit code: numbered lines, a forgiving match,
a syntax check of what was written.

GitHub's tools (git_clone, git_push...) stay with the Developer server's
switch, which is for GitHub.

The old names still work, for a conversation saved before.
"""

# The Developer server's tool -> the name the model has for it.
NAMES = {
    "run": "run",
    "start_job": "start_job",
    "check_job": "check_job",
    "stop_job": "stop_job",
    "patch": "apply_patch",
    "search": "search_files",
    "find": "find_definition",
    "overview": "project_overview",
    "outline": "outline_code",
    "preview": "preview_site",
    "check": "test_page",
}
# Offered through FreeClaw's own file tool instead: the tool -> that one.
MERGED = {"read": "read_file", "write": "create_file", "edit": "edit_file", "ls": "list_files"}

NATIVE = frozenset(NAMES.values())
GROUP = "computer"
GROUP_SHORT = "the computer you work on: commands, code and background jobs"


def is_workspace(server):
    """Whether `server` is FreeClaw's Developer server."""
    return bool(isinstance(server, dict) and server.get("builtin") and server.get("workspace"))


def split(tools, registry):
    """The Developer server's part of a catalogue, made native.

    `tools` are the MCP tools' definitions and `registry` the map behind them.
    Returns (native tools, the rest), and adds the native names to `registry`; the MCP-style ones stay in
    it, so an old name still reaches its tool."""
    native, rest = [], []
    for t in tools:
        fn = t.get("function") or {}
        entry = registry.get(fn.get("name"))
        if not entry or not is_workspace(entry.get("server")):
            rest.append(t)
            continue
        tool = entry.get("tool")
        if tool in MERGED:
            continue
        name = NAMES.get(tool)
        if name is None:                    # GitHub's, and anything a host added
            rest.append(t)
        elif name not in registry:
            registry[name] = entry
            native.append({**t, "function": {**fn, "name": name}})
    return native, rest


def file_call(command_name, args, filename):
    """(the Developer server's tool, its arguments) for a file tool's call on
    `filename`, or None when FreeClaw's own does it: anything outside
    projects/, and a PDF, which read_file reads page by page."""
    if not filename.startswith("projects/"):
        return None
    if command_name == "read_file":
        if filename.lower().endswith(".pdf"):
            return None
        out = {"path": filename}
        out.update({k: args[k] for k in ("start", "lines") if args.get(k) not in (None, "")})
        return "read", out
    if command_name == "create_file":
        return "write", {"path": filename, "content": args.get("contents")}
    if command_name == "edit_file":
        return "edit", {"path": filename, "old": args.get("old_str"), "new": args.get("new_str"),
                        **({"all": True} if args.get("all") else {})}
    return None
