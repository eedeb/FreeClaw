"""Skills: procedures the agent has learned, saved to do again the same way.

"How I make the weekly newsletter", "my invoice steps", "checking in a new
coaching client": a workflow the person walked the agent through once, or
asked it to remember. Memory (context.md) holds facts about the person; a
skill holds how to do one job, step by step.

Each is a Markdown file in the agent's folder, skills/<slug>.md, with its
name and a one-line description on top:

    ---
    name: Weekly newsletter
    description: Write and send the Friday coaching newsletter
    ---
    1. Pull this week's client wins from the Wins sheet...

Only the names and descriptions go into every request (src/agent.py
_skills_block, in the live tail, so a new skill shows up on the next request
without disturbing the cached prompt); the steps are read when the agent opens
a skill with the `skill` tool. A person can edit the files in Files too.
"""

import os
import re

DIR = "skills"
MAX_SKILLS = 50
LISTED = 30
NAME_MAX = 80
DESCRIPTION_MAX = 160
STEPS_MAX = 20000

TOOL = {
    "type": "function",
    "function": {
        "name": "skill",
        "description": ("Your saved skills: procedures you've learned for a job, to do it again the same way "
                        "(listed in your instructions). 'use' opens one's steps before you do that job; 'save' "
                        "writes one (new, or replacing one of the same name) when they teach you a workflow or "
                        "ask you to remember how to do something; 'list'; 'delete'."),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["use", "save", "list", "delete"]},
                "name": {"type": "string", "description": "The skill's name"},
                "description": {"type": "string", "description": "save: one line saying when it's used"},
                "steps": {"type": "string", "description": "save: the procedure, step by step"},
            },
            "required": ["action"],
        },
    },
}


def _dir(static_dir):
    return os.path.join(static_dir, DIR)


def slug(name):
    s = re.sub(r"[^a-z0-9]+", "-", str(name or "").lower()).strip("-")
    return s[:60] or ""


def _path(static_dir, name):
    s = slug(name)
    return os.path.join(_dir(static_dir), s + ".md") if s else None


def _one_line(text, n):
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[:n - 1] + "…"


def parse(text):
    """(name, description, steps) from a skill file."""
    name = description = ""
    steps = str(text or "")
    m = re.match(r"\s*---\s*\n(.*?)\n---\s*\n?", steps, re.S)
    if m:
        for line in m.group(1).splitlines():
            key, _, value = line.partition(":")
            if key.strip().lower() == "name":
                name = value.strip()
            elif key.strip().lower() == "description":
                description = value.strip()
        steps = steps[m.end():]
    return name, description, steps.strip()


def render(name, description, steps):
    return f"---\nname: {name}\ndescription: {description}\n---\n{steps.strip()}\n"


def all_skills(static_dir):
    """[(name, description, path)], by name."""
    d = _dir(static_dir)
    try:
        files = sorted(f for f in os.listdir(d) if f.endswith(".md"))
    except OSError:
        return []
    out = []
    for f in files[:MAX_SKILLS * 2]:
        path = os.path.join(d, f)
        try:
            with open(path, "r", encoding="utf-8") as fh:
                head = fh.read(4000)
        except OSError:
            continue
        name, description, _ = parse(head)
        out.append((name or f[:-3].replace("-", " "), description, path))
    return sorted(out, key=lambda s: s[0].lower())


def find(static_dir, name):
    """The skill called `name` (by its slug, so case and punctuation don't
    matter), or the only one whose name contains it: (name, description,
    steps, path), or None."""
    want = slug(name)
    if not want:
        return None
    skills = all_skills(static_dir)
    hit = [s for s in skills if slug(s[0]) == want or os.path.basename(s[2])[:-3] == want]
    if not hit:
        hit = [s for s in skills if want in slug(s[0])]
        if len(hit) != 1:
            return None
    try:
        with open(hit[0][2], "r", encoding="utf-8") as f:
            name_, description, steps = parse(f.read())
    except OSError:
        return None
    return name_ or hit[0][0], description, steps, hit[0][2]


def block(static_dir):
    """The skills list for the prompt, or '' when there are none."""
    skills = all_skills(static_dir)
    if not skills:
        return ""
    lines = [f"- {_one_line(n, NAME_MAX)}" + (f": {_one_line(d, DESCRIPTION_MAX)}" if d else "")
             for n, d, _ in skills[:LISTED]]
    more = len(skills) - LISTED
    if more > 0:
        lines.append(f"- ...and {more} more (skill action 'list')")
    return ("\n\nYour skills (open one with the skill tool, action 'use', before doing that job, "
            "and follow its steps):\n" + "\n".join(lines) + "\n")


def run(static_dir, args):
    """The skill tool. Returns the text the model reads."""
    args = args if isinstance(args, dict) else {}
    action = str(args.get("action") or "").strip().lower()
    name = _one_line(args.get("name"), NAME_MAX)
    if action == "list":
        skills = all_skills(static_dir)
        if not skills:
            return "No skills saved yet."
        return "\n".join(f"- {n}" + (f": {d}" if d else "") for n, d, _ in skills)
    if not name:
        return f"Not done: '{action or 'use'}' needs the skill's name."
    if action == "use":
        found = find(static_dir, name)
        if not found:
            names = ", ".join(n for n, _, _ in all_skills(static_dir)) or "none"
            return f"No skill called {name!r}. Saved skills: {names}."
        n, d, steps, _ = found
        return f"Skill: {n}\n" + (f"({d})\n" if d else "") + "\n" + (steps or "(no steps written)")
    if action == "save":
        steps = str(args.get("steps") or "").strip()
        if not steps:
            return "Not saved: give the steps."
        if len(steps) > STEPS_MAX:
            return f"Not saved: the steps are {len(steps):,} characters; keep a skill under {STEPS_MAX:,}."
        description = _one_line(args.get("description"), DESCRIPTION_MAX)
        path = _path(static_dir, name)
        if not path:
            return "Not saved: the name needs a letter or number in it."
        existed = os.path.exists(path)
        if not existed and len(all_skills(static_dir)) >= MAX_SKILLS:
            return f"Not saved: there are already {MAX_SKILLS} skills. Delete one first."
        os.makedirs(_dir(static_dir), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(render(name, description, steps))
        os.replace(tmp, path)
        return f"{'Updated' if existed else 'Saved'} the skill {name!r}."
    if action == "delete":
        found = find(static_dir, name)
        if not found:
            return f"No skill called {name!r}."
        os.remove(found[3])
        return f"Deleted the skill {found[0]!r}."
    return "Not done: action is use, save, list or delete."
