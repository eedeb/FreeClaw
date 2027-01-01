"""Tools every routed turn gets.

(From Talon, FreeClaw's hosted version, where it has run since 2026-11-16.)

Jev routing (src/agent.py, _jev_turn_tools) sends each turn only the
tools it picks. A tool left out of a group that did send something is
*trimmed*, and load_tools can't bring it back. On 2026-11-16 a turn got
read_file and list_files but not add_ping or edit_file. The system prompt
tells the agent to add_ping a check-back for something the user is waiting
on, and to keep its memory tidy, so it spent ~44 add_context calls writing
notes about the ping and the edits it couldn't make.

So the tools the prompt relies on go out on every turn, whatever Jev picks:
  * every file tool (read, list, create, edit, delete, add_ping, cancel_ping…)
  * every memory tool (search_context, search_history; add_context already is)
  * spawn_subagent
"""
import functools

KEEP_GROUPS = ("files", "memory")
KEEP_NAMES = ("spawn_subagent",)


def keep_names(agent):
    """Names of the tools sent on every routed turn."""
    names = set(KEEP_NAMES)
    for gid, builder, _short in getattr(agent, "_JEV_BUILTIN_GROUPS", ()):
        if gid in KEEP_GROUPS:
            try:
                names |= {agent._tool_name(t) for t in getattr(agent, builder)()}
            except Exception:                               # noqa: BLE001
                pass
    return names


def keep_tools(agent):
    """Send the file, memory and sub-agent tools on every routed turn: added to
    what Jev picked, and taken out of the turn's withheld and trimmed lists, so
    load_tools doesn't offer them again and the route panel doesn't call them
    left out. False if the routing isn't there."""
    names = keep_names(agent)
    upstream = getattr(agent, "_jev_turn_tools", None)
    if upstream is None:
        return False

    @functools.wraps(upstream)
    def _jev_turn_tools(groups, picked_names, sess):
        out = upstream(groups, picked_names, sess)
        have = {agent._tool_name(t) for t in out}
        for _gid, _short, ts in groups:
            for t in ts:
                name = agent._tool_name(t)
                if name in names and name not in have:
                    out.append(t)
                    have.add(name)
        withheld = getattr(sess, "turn_withheld", None) or {}
        for gid, value in list(withheld.items()):
            short, tools = value if isinstance(value, tuple) else (None, value)
            rest = [t for t in tools if agent._tool_name(t) not in have]
            if not rest:
                withheld.pop(gid, None)
            elif len(rest) != len(tools):
                withheld[gid] = (short, rest) if short is not None else rest
        trimmed = getattr(sess, "turn_trimmed", None) or {}
        for gid in list(trimmed):
            rest = [t for t in trimmed[gid] if agent._tool_name(t) not in have]
            if rest:
                trimmed[gid] = rest
            else:
                trimmed.pop(gid, None)
        # load_tools was built from the withheld list before these were pinned.
        make_loader = getattr(agent, "_load_tools_tool", None)
        if make_loader and any(agent._tool_name(t) == "load_tools" for t in out):
            out = [t for t in out if agent._tool_name(t) != "load_tools"]
            if withheld:
                out.append(make_loader(withheld))
        return out
    agent._jev_turn_tools = _jev_turn_tools
    return True


def install(agent):
    """What couldn't be found. Idempotent."""
    if getattr(agent, "_fc_turn_tools", False):
        return []
    agent._fc_turn_tools = True
    return [] if keep_tools(agent) else ["_jev_turn_tools"]
