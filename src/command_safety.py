"""Commands that run without asking: read, list, print, look. From Talon
(FreeClaw's hosted version).

FreeClaw asks before every shell command (run_bash_command, and the Developer
app's run when it asks first) that no saved rule covers (src/approvals.py).
Plenty of them can't change anything: ls, cat, grep, head, wc, find without
-delete or -exec, git status / log / diff ... Asking about those taught people
to click "allow" without reading, and held up scheduled runs, which have
nobody to ask. So approvals.check says ALLOWED for a command line made only of
them (pipes and && included, each part checked; a $(...) checked by the same
rules, and refused where its output would be the program).

Stricter than Talon's, because here the command runs on the machine itself,
not in a sandbox: anything that writes a file (a > redirection, cp, touch, sed
-i), deletes or moves (rm, mv), reaches the network (curl, ssh), runs another
command it's handed (sh -c, xargs, env, eval) or does more than read with git
still asks, as do programs not on the list (python, node...). Saved "always
allow" rules work as before; this only turns some asks into yeses, never the
other way. FC_SAFE_COMMANDS=off turns it off.
"""
import os
import re
import shlex

# Read, list, print and make: nothing here deletes, overwrites in a way that
# loses work, reaches the network or runs another command.
BASE = {
    "ls", "cd", "pwd", "cat", "echo", "printf", "head", "tail", "wc", "grep", "egrep", "fgrep",
    "find", "sort", "uniq", "cut", "tr", "diff", "cmp", "comm", "file", "stat", "du", "df",
    "which", "type", "date", "mkdir", "touch", "cp", "basename", "dirname", "realpath",
    "readlink", "tree", "true", "false", "test", "[", "seq", "md5sum", "sha1sum", "sha256sum",
    "base64", "jq", "column", "nl", "rev", "tac", "xxd", "od", "hexdump", "sed", "awk",
    "ffprobe", "whoami", "id", "uname", "sleep", "paste", "join", "fold", "expand", "strings",
}
# Never without asking, on any plan.
ASK = {
    "rm", "rmdir", "mv", "shred", "truncate", "unlink", "dd", "ln", "chmod", "chown",
    "curl", "wget", "ssh", "scp", "sftp", "rsync", "nc", "ncat", "netcat", "telnet", "ftp",
    "sudo", "su", "doas", "kill", "pkill", "killall",
    "sh", "bash", "zsh", "dash", "ksh", "fish", "eval", "exec", "source", ".", "xargs", "env",
    "nohup", "timeout", "command", "builtin", "nice", "setsid", "watch", "parallel", "crontab", "at",
}
# On the real machine these can overwrite your files.
HOST_ASK = {"cp", "touch"}
GIT_READS = {"status", "log", "diff", "show", "ls-files", "rev-parse", "blame", "describe",
             "shortlog", "ls-tree", "cat-file", "grep", "--version", "version"}
FIND_ACTIONS = {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"}
_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_OPS = {";", "&&", "||", "|", "&", "|&", ";;", "(", ")"}
_REDIRECTS = {">", ">>", "<", "&>", ">&", "<>", ">|", "2>", "2>>", "1>", "1>>"}


def _segments(line):
    """[[word, ...], ...]: each simple command in `line`, redirections and
    their targets left out. None when it can't be read with certainty."""
    # A file-descriptor number before a redirection (2>/dev/null) would read
    # as an argument once split off; which descriptor it is changes nothing here.
    line = re.sub(r"(^|\s)\d+(?=[<>])", r"\1", line)
    lex = shlex.shlex(line, posix=True, punctuation_chars=";&|<>()")
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        tokens = list(lex)
    except ValueError:                                   # unbalanced quotes
        return None
    out, cur, skip = [], [], False
    for tok in tokens:
        if skip:
            skip = False
            continue
        if tok in _OPS:
            if cur:
                out.append(cur)
            cur = []
            continue
        if re.fullmatch(r"\d?[<>&|]+", tok):
            if "<<" in tok:
                return None                              # a here-document in an odd place
            skip = True                                  # its target is a file, not a command
            continue
        cur.append(tok)
    if cur:
        out.append(cur)
    return out


def _split_heredocs(command):
    """The command's lines with here-document bodies left out (they're the
    program's input, not commands). None when they can't be told apart."""
    lines = command.split("\n")
    kept, i = [], 0
    while i < len(lines):
        line = lines[i]
        kept.append(line)
        i += 1
        marks = re.findall(r"<<(-?)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2", line)
        if line.count("<<") != len(marks) or len(marks) > 1:
            return None
        if marks:
            dash, _, word = marks[0]
            while i < len(lines) and (lines[i].strip() if dash else lines[i]) != word:
                i += 1
            if i >= len(lines):
                return None                              # never closed
            i += 1
            kept[-1] = re.sub(r"<<-?\s*(['\"]?)[A-Za-z_][A-Za-z0-9_]*\1", "", line)
    return kept


def _program(words):
    words = list(words)
    while words and _ASSIGN.match(words[0]):
        words.pop(0)
    if not words:
        return None, []
    return os.path.basename(words[0]), words[1:]


SHELLS = {"sh", "bash", "zsh", "dash"}


# `kill` aimed only at what the same command line started: its own jobs
# (%1) or a process id it kept in a variable ($!, $PID). A literal number
# could be anything of the person's.
_OWN_PROCESS = re.compile(r"^(%[0-9]*|\$!|\$\{?[A-Za-z_][A-Za-z0-9_]*\}?)$")
_SIGNAL = re.compile(r"^-([A-Z0-9]+|s|-signal)$")


def _kill_own(args):
    targets, i = [], 0
    while i < len(args):
        a = args[i]
        if a in ("-s", "--signal", "-n"):
            i += 2
            continue
        if _SIGNAL.match(a):
            i += 1
            continue
        if a.startswith("-"):
            return False                                 # -l, -9 -1 and the like
        targets.append(a)
        i += 1
    return bool(targets) and all(_OWN_PROCESS.match(t) for t in targets)


def _word_ok(prog, args, network):
    if prog in SHELLS and not network and args and not args[0].startswith("-"):
        return True                                      # a script file, like python's
    if prog == "command" and args and args[0] in ("-v", "-V"):
        return True                                      # only says where a program is
    if prog == "kill" and not network:
        return _kill_own(args)
    if prog in ASK:
        return False
    if prog == "git":
        sub = next((a for a in args if not a.startswith("-") or a in ("--version",)), "")
        return sub in GIT_READS and "--output" not in " ".join(args)
    if prog == "find":
        return not any(a in FIND_ACTIONS for a in args)
    if prog == "sed" and network:
        return not any(a.startswith("-i") or a == "--in-place" for a in args)
    if prog in BASE and not (network and prog in HOST_ASK):
        return True
    return not network


# $(...) is checked like the rest of the line: what's inside by the same
# rules, and the place it stands in the line as a plain word. Asking about
# every one held up a scheduled run whose only $(...) counted files
# (`echo frames=$(find "$DIR" -name '*.png' | wc -l)`), and a scheduled run
# has nobody to ask (2026-11-13). Where its output would be the program
# itself (`$(cat f) x`) it still asks: what runs then is whatever it prints.
_SUBST = "__fc_subst__"


def _substitutions(command):
    """(the line with each $(...) as one plain word, [what's inside each]),
    or None when they can't be told apart with certainty."""
    out, inners, i = [], [], 0
    while True:
        j = command.find("$(", i)
        if j < 0:
            out.append(command[i:])
            return "".join(out), inners
        if command.startswith("$((", j):
            return None                                  # arithmetic; rare enough to ask
        out.append(command[i:j])
        depth, k = 1, j + 2
        while k < len(command) and depth:
            depth += {"(": 1, ")": -1}.get(command[k], 0)
            k += 1
        if depth:
            return None                                  # never closed
        inner = command[j + 2:k - 1]
        if "$(" in inner or "`" in inner or "\n" in inner:
            return None                                  # nested, or more than one line
        inners.append(inner)
        out.append(_SUBST)
        i = k


# Redirections that write nothing anyone keeps.
_HARMLESS_REDIRECT = re.compile(r"\d?>>?\s*/dev/null|\d?>&\d|&>\s*/dev/null")


def auto_allowed(command, network=True):
    """Whether `command` can run without asking. `network` (always, on a
    self-hosted install) is the strict reading: only the base commands."""
    command = (command or "").strip()
    # Here it runs on the real machine, not in a sandbox: a write to a file
    # (`> ~/.bashrc`) or a copy over one still asks.
    if ">" in _HARMLESS_REDIRECT.sub("", command):
        return False
    if not command or "`" in command or "<(" in command or ">(" in command or _SUBST in command:
        return False
    if "$(" in command:
        split = _substitutions(command)
        if split is None:
            return False
        command, inners = split
        if not all(inner.strip() and auto_allowed(inner, network) for inner in inners):
            return False
    if command.startswith("git push ") and " to " in command:
        return False                                     # git_push's own line
    lines = _split_heredocs(command)
    if lines is None:
        return False
    for line in lines:
        segments = _segments(line)
        if segments is None:
            return False
        for words in segments:
            prog, args = _program(words)
            if prog is None:
                continue
            if _SUBST in words[len(words) - len(args) - 1]:
                return False                             # its output would be the program
            if not _word_ok(prog, args, network):
                return False
    return True


def enabled():
    return os.environ.get("FC_SAFE_COMMANDS", "on").strip().lower() not in ("0", "off", "false", "no")


def install(approvals):
    """approvals.check says ALLOWED for what auto_allowed passes. Idempotent."""
    import functools
    if getattr(approvals, "_fc_command_safety", False):
        return
    approvals._fc_command_safety = True
    check = approvals.check

    @functools.wraps(check)
    def check_with_safe(command, user=None):
        verdict = check(command, user)
        if verdict != approvals.NEEDS_PROMPT or not enabled():
            return verdict
        return approvals.ALLOWED if auto_allowed(command, True) else verdict
    approvals.check = check_with_safe
