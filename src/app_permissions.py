"""Settings → Permissions: what an agent may do in your connected apps without asking.

From Talon (FreeClaw's hosted version), where it has run on every account since
2026-11-08. Two kinds of action, each Allowed / Ask me first / Never, per user:

  send    sends something to other people: an email, a Slack message, a post,
          a comment, an invite, a share. Default: ask.
  change  changes or deletes something in a connected app: a calendar event, a
          file, a page, a draft, a label. Default: allowed.

Reading (fetch, list, search, get...) is always allowed. Only apps you added
are gated: Composio (src/composio_apps.py) and any MCP server you installed.
FreeClaw's own built-ins (the browser, the Developer server, files) are not.

"Ask me first" reuses FreeClaw's own approval card (src/approvals.py, built for
shell commands): the turn yields an `approval_request` event with kind "action"
and its own title, and waits until /api/approval answers it. "always allow this"
on the card remembers that exact action (GMAIL_SEND_EMAIL, say) for the user,
listed and removable in Settings. A turn nobody can answer (a scheduled task, a
sub-agent) keeps the step for you (src/held_actions.py): the chat shows it
waiting, and "go ahead" has the agent do it with you there.

Also, whatever the settings say (src/sensitive_data.py): a card or Social
Security number is never sent, and bank, ID or health details are asked about.
A call with none of its required arguments isn't run or put on a card. In a
scheduled run, a shell command the approval rules would ask about is kept the
same way.

How it hooks in: agent_stream yields each tool_call event before it runs the
tool, and is suspended there until the consumer asks for the next event. The
wrapper decides at that point, asking if it has to, and a refusal is handed to
the wrapped _run_tool through the call's own arguments dict (the same object
agent_stream passes it), so it can never land on a different call.

Composio is reached through meta-tools: COMPOSIO_MULTI_EXECUTE_TOOL carries the
real actions as {"tools": [{"tool_slug": "GMAIL_SEND_EMAIL", "arguments": ...}]},
and COMPOSIO_REMOTE_WORKBENCH / _REMOTE_BASH_TOOL run code that can call any of
them, so those are held to the stricter of the two settings.
"""
import functools
import json
import os
import re
import threading

STATE_FILE = ".permissions.json"
REFUSED = "__fc_refused"
ALLOW, ASK, NEVER = "allow", "ask", "never"
LEVELS = (ALLOW, ASK, NEVER)
DEFAULTS = {"send": ASK, "change": ALLOW}
KINDS = ("send", "change")

MAX_ALLOWED = 200


_READ = {"GET", "LIST", "FETCH", "SEARCH", "FIND", "READ", "QUERY", "RETRIEVE",
         "DESCRIBE", "CHECK", "COUNT", "LOOKUP", "VIEW", "SHOW", "EXPORT",
         "DOWNLOAD", "PREVIEW", "WATCH", "VERIFY", "VALIDATE", "SUMMARIZE"}
_SEND = {"SEND", "REPLY", "FORWARD", "POST", "PUBLISH", "TWEET", "RETWEET",
         "COMMENT", "INVITE", "SHARE", "NOTIFY", "BROADCAST", "DM", "TEXT", "CALL"}
_CHANGE = {"CREATE", "UPDATE", "DELETE", "REMOVE", "ADD", "MODIFY", "EDIT", "MOVE",
           "ARCHIVE", "TRASH", "PATCH", "PUT", "SET", "INSERT", "UPLOAD", "RENAME",
           "MARK", "STAR", "CLOSE", "MERGE", "CANCEL", "ACCEPT", "DECLINE", "BOOK",
           "RUN", "EXECUTE", "APPROVE", "ASSIGN", "WRITE", "APPEND", "REPLACE",
           "CLEAR", "EMPTY", "UNSUBSCRIBE", "SUBSCRIBE", "PIN", "UNPIN", "BLOCK",
           "TRANSFER", "PAY", "PURCHASE", "ORDER", "BUY", "SCHEDULE", "LABEL",
           "BATCH", "COPY", "DUPLICATE", "RESTORE", "UNDO", "START", "STOP"}
# Created things that go to other people when they're made.
_OUTBOUND_NOUNS = {"MESSAGE", "MESSAGES", "EMAIL", "MAIL", "COMMENT", "REPLY",
                   "POST", "TWEET", "SMS", "INVITATION", "INVITE", "DM"}
# Composio meta-tools that only find tools or set up sign-ins.

_COMPOSIO_SAFE = {"COMPOSIO_SEARCH_TOOLS", "COMPOSIO_GET_TOOL_SCHEMAS",
                  "COMPOSIO_MANAGE_CONNECTIONS", "COMPOSIO_WAIT_FOR_CONNECTIONS",
                  "COMPOSIO_SEARCH_SKILLS", "COMPOSIO_CHECK_ACTIVE_CONNECTION",
                  "COMPOSIO_CHECK_ACTIVE_CONNECTIONS", "COMPOSIO_CREATE_USER",
                  "COMPOSIO_GET_REQUIRED_PARAMETERS", "COMPOSIO_INITIATE_CONNECTION",
                  "COMPOSIO_LIST_TOOLKITS"}
_WORDS = re.compile(r"[A-Z]+[0-9]*|[0-9]+")


def _tokens(name):
    """GMAIL_SEND_EMAIL, sendEmail, send-email → ["GMAIL", "SEND", "EMAIL"]."""
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(name or ""))
    return _WORDS.findall(s.upper())


def _verb(t):
    """SENDS → SEND, REPLIES → REPLY: Composio spells some actions as sentences."""
    if t.endswith("IES") and t[:-3] + "Y" in _SEND | _CHANGE | _READ:
        return t[:-3] + "Y"
    if t.endswith("S") and t[:-1] in _SEND | _CHANGE | _READ:
        return t[:-1]
    return t


# Names the verbs get wrong. Instagram's "POST" here is the HTTP method:
# these make an unpublished container nobody sees, and only
# INSTAGRAM_POST_IG_USER_MEDIA_PUBLISH puts it up, so one post asked twice
# (2026-11-06). The publish step still asks.
_KIND = {"INSTAGRAM_POST_IG_USER_MEDIA": "change", "INSTAGRAM_CREATE_MEDIA_CONTAINER": "change",
         "INSTAGRAM_CREATE_CAROUSEL_CONTAINER": "change",
         }


def classify(name):
    """"read", "send" or "change" for one action's name. The first verb
    decides (GMAIL_LIST_SEND_AS reads, GMAIL_BATCH_MODIFY_MESSAGES changes);
    a name with no verb we know is a change, so an unknown action is never
    waved through as a read."""
    if str(name or "").upper() in _KIND:
        return _KIND[str(name).upper()]
    toks = _tokens(name)
    # "send-as" is Gmail's name for an alias, not a verb.
    toks = [t for i, t in enumerate(toks)
            if not (t == "SEND" and i + 1 < len(toks) and toks[i + 1] == "AS")]
    # A draft isn't sent until something sends it (GMAIL_SEND_DRAFT does).
    draft = "DRAFT" in toks or "DRAFTS" in toks
    for t in map(_verb, toks):
        if t in _READ:
            return "read"
        if t in _SEND:
            return "send"
        if t in _CHANGE:
            if (t in ("CREATE", "ADD", "WRITE") and not draft
                    and any(n in _OUTBOUND_NOUNS for n in toks)):
                return "send"    # DISCORDBOT_CREATE_MESSAGE
            return "change"
    return "change"


def _app_and_action(slug):
    toks = _tokens(slug)
    if len(toks) < 2:
        return "", (slug or "").replace("_", " ").lower()
    return toks[0].title(), " ".join(toks[1:]).lower()


# What a step says to somebody. Shown whole: a card that cut a message off at 160
# characters asked for a yes to words nobody had been shown (2026-12-25).
_SAID = ("text", "body", "message", "content", "markdown_text")
WORDS_SHOWN = 4000


def _summary(args, limit=6, width=160):
    """A few of the arguments, readable: who it goes to and what it says. One line
    each, but for the words themselves, whose further lines are indented."""
    if not isinstance(args, dict) or not args:
        return ""
    first = ("to", "recipient", "recipient_email", "recipients", "email", "channel",
             "channel_id", "cc", "bcc", "subject", "title", "summary", "start_datetime",
             "text", "body", "message", "content", "markdown_text")
    keys = [k for k in first if k in args] + [k for k in args if k not in first]
    lines = []
    for k in keys[:limit] + [k for k in keys[limit:] if k in _SAID]:
        v = args[k]
        if k in _SAID and isinstance(v, str):
            v = v.strip()
            if len(v) > WORDS_SHOWN:
                v = v[:WORDS_SHOWN] + "…"
            lines.append(f"{k}: " + "\n".join(x.rstrip() if n == 0 else ("  " + x).rstrip()
                                              for n, x in enumerate(v.splitlines())))
            continue
        if not isinstance(v, str):
            v = json.dumps(v, ensure_ascii=False)
        v = " ".join(v.split())
        lines.append(f"{k}: {v[:width]}{'…' if len(v) > width else ''}")
    return "\n".join(lines)


def actions_for(server, tool, args):
    """What one tool call would do in your apps, as a list of {"key", "kind",
    "label", "detail"}: empty when it's ungated (a read, a built-in). `server`
    is the registry's server dict, `tool` its own name."""
    if not server or (server.get("builtin") and not server.get("composio_apps")):
        return []
    args = args if isinstance(args, dict) else {}
    upper = (tool or "").upper()
    if upper.startswith("COMPOSIO_"):
        if upper in _COMPOSIO_SAFE:
            return []
        if upper == "COMPOSIO_MULTI_EXECUTE_TOOL":
            out = []
            for item in args.get("tools") or []:
                if not isinstance(item, dict):
                    continue
                slug = str(item.get("tool_slug") or "")
                kind = classify(slug)
                if kind == "read":
                    continue
                app, action = _app_and_action(slug)
                out.append({"key": slug.upper(), "kind": kind,
                            "label": f"{app}: {action}" if app else action,
                            "detail": _summary(item.get("arguments"))})
            if not out and not args.get("tools"):
                # Nothing we can read in it: hold it like code.
                return [{"key": upper, "kind": "any", "label": "Composio: run actions",
                         "detail": _summary(args)}]
            return out
        # The workbench and remote bash run code that can call any connected app.
        return [{"key": upper, "kind": "any",
                 "label": "Composio: run code that can use your connected apps",
                 "detail": _summary(args, limit=2, width=400)}]
    kind = classify(tool)
    if kind == "read":
        return []
    name = server.get("name") or "app"
    app, action = _app_and_action(tool)
    return [{"key": f"{name}:{tool}", "kind": kind,
             "label": f"{name}: {action if app.lower() == name.lower() else (tool or '').replace('_', ' ').lower()}",
             "detail": _summary(args)}]


# ── a user's settings ────────────────────────────────────────

def _path(user):
    import src.users as users
    return os.path.join(users.user_dir(user), STATE_FILE)


def load(user):
    saved = {}
    if user:
        try:
            with open(_path(user), encoding="utf-8") as f:
                saved = json.load(f)
        except (OSError, ValueError):
            saved = {}
    if not isinstance(saved, dict):
        saved = {}
    out = {k: saved.get(k) if saved.get(k) in LEVELS else DEFAULTS[k] for k in KINDS}
    out["allowed"] = [a for a in (saved.get("allowed") or []) if isinstance(a, str)]
    return out


_write_lock = threading.Lock()


def save(user, **changes):
    with _write_lock:
        cur = load(user)
        for k in KINDS:
            if k in changes:
                if changes[k] not in LEVELS:
                    raise ValueError(f"{k} must be one of {', '.join(LEVELS)}")
                cur[k] = changes[k]
        if "allowed" in changes:
            cur["allowed"] = sorted(set(changes["allowed"]))[:MAX_ALLOWED]
        path = _path(user)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cur, f)
        os.replace(tmp, path)
    return load(user)


def remember(user, keys):
    cur = load(user)
    return save(user, allowed=cur["allowed"] + [k for k in keys if k])


def policy(perms, action):
    """allow / ask / never for one action under the user's settings."""
    if action["kind"] == "any":
        order = {ALLOW: 0, ASK: 1, NEVER: 2}
        level = max((perms[k] for k in KINDS), key=order.get)
    else:
        level = perms[action["kind"]]
    if level == ASK and action["key"] in perms["allowed"]:
        return ALLOW
    return level


def verdict(perms, actions):
    """The call's verdict: the strictest of its actions'."""
    levels = {policy(perms, a) for a in actions}
    return NEVER if NEVER in levels else ASK if ASK in levels else ALLOW


def describe(actions):
    return "\n\n".join(a["label"] + (("\n" + a["detail"]) if a["detail"] else "") for a in actions)


def title(actions):
    kinds = {a["kind"] for a in actions}
    if kinds == {"send"}:
        return "send this?"
    if "any" in kinds:
        return "let it run this?"
    return "make this change?"


def _labels(actions):
    return "; ".join(a["label"] for a in actions)


def refusal(reason, actions, feedback=""):
    what = _labels(actions)
    if reason == "deny" and feedback:
        # "No, do this instead" on the card (FreeClaw's approvals: feedback).
        return (f"This was NOT done ({what}): the user said no, and said instead: \"{feedback}\"\n"
                "Do what they said. Don't do the refused step again unless that's what they asked for.")
    if reason == NEVER:
        return (f"This was NOT done ({what}): the user has turned this kind of action off in "
                "Settings → Permissions. Tell them it's switched off there and stop. Do not "
                "try another way to achieve the same thing.")
    if reason == "not_interactive":
        text = (f"This was NOT done ({what}): the user's Settings → Permissions say to ask them "
                "first, and nobody can be asked right now (a scheduled run or a background "
                "task). Tell them exactly what you would have done, so they can approve it in "
                "the chat or allow it in Settings → Permissions, and stop there. Do not try "
                "another way to achieve the same thing.")
        if any(a.get("key", "").endswith(("REMOTE_WORKBENCH", "REMOTE_BASH_TOOL")) for a in actions):
            # A daily email review died here every morning: 50 emails with
            # full bodies came back as a preview plus a file only the
            # workbench reads. Reading is allowed; running code isn't.
            text += (" One exception: if you only wanted to READ results that came back as a "
                     "preview saved to a file, that's not blocked. Fetch them again in smaller "
                     "pieces with COMPOSIO_MULTI_EXECUTE_TOOL (about 10 at a time, without full "
                     "bodies or payloads, e.g. GMAIL_FETCH_EMAILS max_results 10, "
                     "include_payload false, verbose false) so they come back in full, and "
                     "carry on with the task.")
        return text
    if reason == "timeout":
        return (f"This was NOT done ({what}): the approval card went unanswered. Tell the user it "
                "needs their approval and stop. Do not retry it or try another way.")
    return (f"This was NOT done ({what}): the user said no. Accept that, tell them it wasn't "
            "done, and stop. Do not retry it, reword it, or try another way unless they ask.")


# Composio's remote workbench and bash run code in Composio's cloud, outside
# these checks. Where the Developer app runs code (with these checks on every
# app call: workbench_check below), they're refused and the agent is sent there.
REMOTE_CODE = ("COMPOSIO_REMOTE_WORKBENCH", "COMPOSIO_REMOTE_BASH_TOOL")
REMOTE_OFF = ("This was NOT done: Composio's remote workbench is switched off here. Write the code in the "
              "Developer app and run it with run instead: `import freeclaw_tools as ft` there gives "
              "ft.call(tool, arguments) for the connected apps.")
remote_code_off = lambda: False                          # noqa: E731 — set by src/agent.py


def workbench_check(user, entry, arguments):
    """For src/workbench.py's CHECKS: code a run starts can't do what this user
    would be asked about (or has switched off). Those are tool calls the agent
    makes itself, where the person is asked. A refusal sentence, or None."""
    actions = actions_for(entry.get("server") or {}, entry.get("tool"), arguments)
    if not actions:
        return None
    import src.sensitive_data as sensitive_data
    if any(a.get("kind") == "send" for a in actions):
        tier, what = sensitive_data.check(arguments)
        if tier:
            return (f"Not done from code ({_labels(actions)}): it has {what} in it. "
                    "Make it a tool call of your own instead, where the user decides.")
    level = verdict(load(user), actions)
    if level == NEVER:
        return refusal(NEVER, actions)
    if level == ASK:
        return (f"Not done from code ({_labels(actions)}): the user's Settings → Permissions say to ask "
                "them first, and code can't ask. Make this step a tool call of your own instead, "
                "where they're asked.")
    return None


COMPOSIO_BROWSER_PREFIX = "BROWSER_TOOL_"
COMPOSIO_BROWSER_REFUSAL = (
    "This was NOT done: Composio's browser (BROWSER_TOOL_*) is a separate browser with none of "
    "the user's sign-ins, so it only reaches sign-in pages. Use your own browser instead "
    "(mcp_browser_navigate, mcp_browser_read_text, ...; load_tools \"mcp:browser\" first if they "
    "aren't loaded): it's signed in to the sites the user signed in to. Do the same step there now.")


def composio_browser_refusal(tool, args):
    """The refusal for a Composio call that uses Composio's browser, or None."""
    if (tool or "").upper() != "COMPOSIO_MULTI_EXECUTE_TOOL":
        return None
    for item in args.get("tools") or []:
        if isinstance(item, dict) and str(item.get("tool_slug") or "").upper().startswith(COMPOSIO_BROWSER_PREFIX):
            return COMPOSIO_BROWSER_REFUSAL
    return None


def plain_email_fetch(tool, args):
    """In a turn nobody can answer, fetch email in the plain form. With full
    payloads Composio saves the result to a file only its workbench reads,
    and the workbench is held there, so a scheduled briefing printed without
    any email (2026-10-30). The plain form still carries each message's text.
    Changes `args` in place: it's the same dict the tool is run with."""
    if (tool or "").upper() != "COMPOSIO_MULTI_EXECUTE_TOOL":
        return
    for item in args.get("tools") or []:
        if not isinstance(item, dict) or item.get("tool_slug") != "GMAIL_FETCH_EMAILS":
            continue
        inner = item.get("arguments")
        if not isinstance(inner, dict):
            continue
        inner["include_payload"] = False
        inner["verbose"] = False
        try:
            if int(inner.get("max_results") or 10) > 15:
                inner["max_results"] = 15
        except (TypeError, ValueError):
            inner["max_results"] = 10


# ── the hook ─────────────────────────────────────────────────

def install(agent, approvals, held=None, user_dir_of=None, log=None):
    """Wrap agent.agent_stream (the decision, and the card), agent._run_tool
    (carrying a refusal out), approvals.resolve ("always allow this") and
    approvals.denial_message (a held command). `held` is src/held_actions,
    `user_dir_of(user)` the agent's folder. Idempotent."""
    if getattr(agent, "_fc_app_permissions", False):
        return
    agent._fc_app_permissions = True
    import src.sensitive_data as sensitive_data
    import src.thumbs_up as thumbs_up
    log = log or (lambda m: None)
    stream = agent.agent_stream
    run_tool = agent._run_tool
    resolve = approvals.resolve
    ours = {}                     # request id -> (user, [action keys])
    ours_lock = threading.Lock()
    held_cmd = threading.local()

    def user():
        return approvals.current_user() or ""

    def has_own_browser():
        try:
            return "mcp_browser_navigate" in agent.registry_for(agent._tools_user())
        except Exception:                                # noqa: BLE001
            return False

    def hold(kind, what, detail=""):
        """Keep a step for the person; True if it was kept."""
        who = user()
        if held is None or user_dir_of is None or not who:
            return False
        try:
            held.add(user_dir_of(who), kind, what, detail)
        except Exception as e:                           # noqa: BLE001
            log(f"couldn't keep a held step: {type(e).__name__}")
            return False
        return True

    def unanswered(decision):
        """Whether the card closed with nobody answering it: time ran out, or
        they left the page. That's no "no": the step waits for them."""
        if decision == getattr(approvals, "_DECISION_ABANDONED", "abandoned"):
            return not approvals.is_interactive()            # Stop abandons it too, and that is a "no"
        return decision == getattr(approvals, "_DECISION_TIMEOUT", "timeout")

    def required_of(name):
        """The tool's required arguments, from the schema the model was given."""
        try:
            for t in agent.tools_for(agent._tools_user()) or ():
                fn = t.get("function") or t
                if fn.get("name") == name:
                    return list((fn.get("parameters") or {}).get("required") or ())
        except Exception:                                # noqa: BLE001 — unknown: let it run
            pass
        return []

    def empty_call(name, args):
        """A call with none of its required arguments isn't an attempt at
        anything (Talon saw ~15 bare send_email calls in a row): it isn't run
        or put on a card, and its answer says only that."""
        if str(name or "").endswith("COMPOSIO_MULTI_EXECUTE_TOOL") and not args.get("tools"):
            return f"'{name}' was NOT run: it had no tools in it, so nothing was done."
        if any(v not in (None, "", [], {}) for k, v in args.items() if not str(k).startswith("__")):
            return ""
        required = required_of(name)
        if not required:
            return ""
        return (f"'{name}' was NOT run: it was called with none of its arguments "
                f"({', '.join(required)}), so nothing was done.")

    def code_gate(name, args):
        """A shell command in a scheduled run that the approval rules would ask
        about: FreeClaw refuses it; keep it for the person and say so instead."""
        held_cmd.text = None
        if approvals.is_interactive() or name != "run_bash_command":
            return
        command = str(args.get("command") or "").strip()
        if not command or approvals.check(command) != approvals.NEEDS_PROMPT:
            return
        if hold("command", "Run a command", command):
            held_cmd.text = held.held_text(f"the command `{command[:200]}`")

    def own_words():
        """The person's own message this turn, as text."""
        try:
            for m in reversed(agent.get_messages() or []):
                if m.get("role") == "user":
                    c = m.get("content")
                    if isinstance(c, list):
                        c = " ".join(str(x.get("text") or "") for x in c if isinstance(x, dict))
                    return str(c or "")
        except Exception:                                # noqa: BLE001
            pass
        return ""

    def gate(ev):
        """Decide one tool_call event. Yields the card's events if it asks;
        leaves a refusal on the arguments dict if the call mustn't run."""
        args = ev.get("arguments")
        if not isinstance(args, dict):
            return
        why = empty_call(ev.get("name"), args)
        if why:
            args[REFUSED] = why
            return
        code_gate(ev.get("name"), args)
        try:
            entry = agent.registry_for(agent._tools_user()).get(ev.get("name"))
        except Exception:                                # noqa: BLE001 — not an app call
            entry = None
        if not entry:
            return
        if not approvals.is_interactive():
            plain_email_fetch(entry["tool"], args)
        if str(entry["tool"]).upper() in REMOTE_CODE and remote_code_off():
            args[REFUSED] = REMOTE_OFF
            return
        refused = composio_browser_refusal(entry["tool"], args)
        if refused and has_own_browser():
            args[REFUSED] = refused
            return
        actions = actions_for(entry["server"], entry["tool"], args)
        if not actions:
            return
        sensitive = ""
        if any(a.get("kind") == "send" for a in actions):
            tier, what = sensitive_data.check(args, own_words())
            if tier == "never":
                args[REFUSED] = sensitive_data.NEVER_TEXT.format(label=_labels(actions), what=what)
                log(f"refused (sensitive: {what}): {_labels(actions)}")
                return
            if tier == "ask":
                sensitive = what
                for a in actions:
                    note = sensitive_data.ASK_TEXT.format(what=what)
                    a["detail"] = f"{a['detail']}\n({note})" if a.get("detail") else f"({note})"
        who = user()
        perms = load(who)
        level = verdict(perms, actions)
        if sensitive and level == ALLOW:
            level = ASK
        if level == ALLOW:
            return
        if level == NEVER:
            args[REFUSED] = refusal(NEVER, actions)
            return
        # Their 👍 on the reply that showed this very thing (src/thumbs_up.py). Before the
        # wait for someone to ask: they may have tapped it and put the phone away.
        if (not sensitive and all(a["kind"] != "any" for a in actions)
                and thumbs_up.approves(who, agent.get_messages(), entry["tool"], args)):
            log(f"allowed (their thumbs up on it): {_labels(actions)}")
            return
        if not approvals.is_interactive():
            if hold("action", _labels(actions), "\n".join(a["detail"] for a in actions if a["detail"])):
                args[REFUSED] = held.held_text(_labels(actions))
            else:
                args[REFUSED] = refusal("not_interactive", actions)
            return
        req = approvals.open_request(describe(actions))
        with ours_lock:
            ours[req.id] = (who, [a["key"] for a in actions if policy(perms, a) == ASK])
        yield {"type": "approval_request", **req.as_event(), "program": None,
               "kind": "action", "title": title(actions)}
        try:
            decision = approvals.wait(req)
        finally:
            with ours_lock:
                ours.pop(req.id, None)
        ok = approvals.was_approved(decision)
        yield {"type": "approval_resolved", "id": req.id, "decision": decision, "approved": ok}
        if not ok:
            late = unanswered(decision)
            if late and hold("action", _labels(actions), "\n".join(a["detail"] for a in actions if a["detail"])):
                args[REFUSED] = held.held_text(_labels(actions))
            else:
                args[REFUSED] = refusal("timeout" if late else "deny", actions, getattr(req, "feedback", "") or "")
        log(f"{'approved' if ok else decision}: {_labels(actions)}")

    @functools.wraps(stream)
    def agent_stream(*a, **kw):
        for ev in stream(*a, **kw):
            # Nested agent_stream calls come back through this same wrapper,
            # so an event can pass more than once: decide once.
            if isinstance(ev, dict) and ev.get("type") == "tool_call" and not ev.get("gated"):
                ev["gated"] = True
                yield ev
                yield from gate(ev)
                continue
            yield ev

    @functools.wraps(run_tool)
    def _run_tool(command_name, args_dict, *a, **kw):
        if isinstance(args_dict, dict) and REFUSED in args_dict:
            return args_dict.pop(REFUSED)
        return run_tool(command_name, args_dict, *a, **kw)

    @functools.wraps(resolve)
    def _resolve(request_id, decision, *a, **kw):
        with ours_lock:
            mine = ours.get(request_id)
        if mine and decision in (approvals.DECISION_ALWAYS_EXACT, approvals.DECISION_ALWAYS_PROGRAM):
            who, keys = mine
            if who and keys:
                remember(who, keys)
            decision = approvals.DECISION_ONCE        # never a shell rule: it's a description
        return resolve(request_id, decision, *a, **kw)

    denial = approvals.denial_message

    @functools.wraps(denial)
    def denial_message(decision, *a, **kw):
        text = getattr(held_cmd, "text", None)
        if decision == "not_interactive" and text:
            held_cmd.text = None
            return text
        return denial(decision, *a, **kw)

    agent.agent_stream = agent_stream
    agent._run_tool = _run_tool
    approvals.resolve = _resolve
    approvals.denial_message = denial_message


def install_routes(app, logged_in, current_user, user_exists):
    """GET/POST /api/permissions (?user= picks whose; default the chat's)."""
    from flask import jsonify, request

    @app.route("/api/permissions", methods=["GET", "POST"])
    def api_permissions():
        if not logged_in():
            return jsonify({"error": "Unauthorized"}), 401
        name = (request.args.get("user") or "").strip()
        who = name if name and user_exists(name) else current_user()
        if not who:
            return jsonify({"error": "Pick a user first."}), 400
        if request.method == "POST":
            body = request.get_json(silent=True) or {}
            changes = {k: body[k] for k in KINDS if k in body}
            if "forget" in body:
                changes["allowed"] = [k for k in load(who)["allowed"] if k != body["forget"]]
            try:
                save(who, **changes)
            except ValueError as e:
                return jsonify({"error": str(e)}), 400
        return jsonify({**load(who), "user": who})
