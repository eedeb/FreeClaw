"""Tools every routed turn gets, and a per-turn bound on add_context.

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

And add_context refuses, as a normal tool result:
  * a note whose words are mostly those of one already saved this turn
  * any call past ADD_CONTEXT_TURN_LIMIT in one turn (refused ones count, so
    a refusal can't become the loop)

Being bounded here, add_context is let off the same-tool run
(agent._throttle_tool_call, SAME_TOOL_RUN), which held a third different note
in a row as a loop (The Boss, 2026-11-18: three notes on three subjects, the
third held, the agent answered, then the follow-through check had it save the
note anyway). An identical call is still held.
"""
import functools
import re

ADD_CONTEXT_TURN_LIMIT = 12
# Share of a new note's words (3+ letters) found in one note saved earlier
# this turn at which it counts as the same note again.
NEAR_DUPLICATE = 0.6
KEEP_GROUPS = ("files", "memory")
KEEP_NAMES = ("spawn_subagent",)


def _words(text):
    return {w for w in re.findall(r"[a-z0-9']+", str(text or "").lower()) if len(w) > 2}


def _overlap(new, old):
    a, b = _words(new), _words(old)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a)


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


def _turn_state(sess):
    """{"calls": add_context calls this turn, refused ones too, "notes":
    [(header, note)] saved}. Keyed on the turn's tool record, which
    Session.reset_tool_run replaces with a new list at the start of a turn."""
    record = getattr(sess, "turn_tool_names", None)
    held = getattr(sess, "_fb_turn_notes", None)
    if held is None or held[0] is not record:
        held = (record, {"calls": 0, "notes": []})
        sess._fb_turn_notes = held
    return held[1]


def check_add_context(sess, args):
    """None if this add_context may run, else the refusal. Counts the call."""
    state = _turn_state(sess)
    state["calls"] += 1
    notes = state["notes"]
    if state["calls"] > ADD_CONTEXT_TURN_LIMIT:
        return (f"'add_context' was NOT run: this turn has already called it "
                f"{ADD_CONTEXT_TURN_LIMIT} times, the most one turn can. Nothing was saved.")
    entry = str((args or {}).get("string") or "")
    for header, old in notes:
        if _overlap(entry, old) >= NEAR_DUPLICATE:
            return (f"'add_context' was NOT run: a note saved earlier this turn under "
                    f"'{header}' already says much the same: \"{old}\". Nothing was saved.")
    return None


def guard_add_context(agent):
    upstream = agent._run_tool

    @functools.wraps(upstream)
    def _run_tool(command_name, args_dict, bash_approved=False):
        if command_name != "add_context":
            return upstream(command_name, args_dict, bash_approved)
        args = args_dict if isinstance(args_dict, dict) else {}
        sess = agent._sess()
        refused = check_add_context(sess, args)
        if refused:
            return refused
        result = upstream(command_name, args_dict, bash_approved)
        if isinstance(result, str) and result.startswith("Saved under"):
            _turn_state(sess)["notes"].append((str(args.get("header") or ""),
                                      " ".join(str(args.get("string") or "").split())))
        return result
    agent._run_tool = _run_tool
    return True


def free_add_context_runs(agent):
    """Let different add_context calls in a row through FreeClaw's same-tool
    run; check_add_context bounds them instead."""
    upstream = getattr(agent, "_throttle_tool_call", None)
    same_run = getattr(agent, "SAME_TOOL_RUN", None)
    if not callable(upstream) or same_run is None:
        return False

    @functools.wraps(upstream)
    def _throttle_tool_call(name, args_dict=None):
        held = upstream(name, args_dict)
        return None if (name == "add_context" and held == same_run) else held
    agent._throttle_tool_call = _throttle_tool_call
    return True


def install(agent):
    """What couldn't be found. Idempotent."""
    if getattr(agent, "_fc_turn_tools", False):
        return []
    agent._fc_turn_tools = True
    gone = []
    if not free_add_context_runs(agent):
        gone.append("_throttle_tool_call")
    if not keep_tools(agent):
        gone.append("_jev_turn_tools")
    if not all(hasattr(agent, n) for n in ("_run_tool", "_sess")):
        gone.append("_run_tool")
    else:
        guard_add_context(agent)
    return gone
