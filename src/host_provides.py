"""FC_HOST_PROVIDES: features a host brings its own version of.

A host that runs FreeClaw for other people (Talon, FreeClaw's hosted version,
is one) may have its own version of a feature: wired to its billing, its plans
or its phone app. Two versions of one feature would both run: two approval
cards for one email, two Terra buttons, two "Permissions" sections in Settings.
So FC_HOST_PROVIDES names the features the host provides itself, comma
separated, and FreeClaw's own version of each isn't installed: not its code,
its routes, or its part of the pages.

    FC_HOST_PROVIDES=permissions,video_calls

  thinking        src/thinking.py        effort per turn
  premium         src/premium.py         the Terra button
  tool_universe   src/tool_universe.py   a chat's MCP servers, decided once
  turn_tools      src/turn_tools.py      tools sent every turn
  advisor         src/advisor_hide.py    hiding replaced replies; Settings → Advisor
  themes          src/themes.py          the look and the eagle; Settings → Theme
  reactions       _reactions.html        hold a message to react
  image_gen       src/image_gen.py       generate_image
  routines        src/routine_runs.py    Talon's routines and run caps
  composio        src/composio_apps.py   Connected apps (+ src/composio_helpers.py)
  permissions     src/app_permissions.py Settings → Permissions, held steps
  command_safety  src/command_safety.py  read-only commands without asking
  watch_video     src/watch_video.py     watch_video
  video_calls     src/video_calls.py     /call and take_picture

Unset (a self-hosted install): everything is FreeClaw's own.
"""
import os

ENV = "FC_HOST_PROVIDES"
KNOWN = ("thinking", "premium", "tool_universe", "turn_tools", "advisor", "themes", "reactions",
         "image_gen", "routines", "composio", "permissions", "command_safety", "watch_video", "video_calls")


def names():
    return {s.strip().lower() for s in os.environ.get(ENV, "").split(",") if s.strip()}


def provided(name):
    """Whether the host provides `name` itself (so FreeClaw's isn't installed)."""
    return name in names()
