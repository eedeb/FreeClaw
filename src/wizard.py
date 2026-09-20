"""The Setup Wizard: the one profile a new hosted account starts with.

A subscriber who has just paid opens their agent and finds an empty profile
picker. That is correct for a self-hosted FreeClaw — you installed it, you know
what it is — and wrong for someone who bought a hosted plan five seconds ago:
nothing on the screen says what to do first, and the things that make the
product worth paying for (free providers so the allowance lasts, the browser,
Gmail and Drive, Discord) are each three clicks deep in Settings.

So a hosted account starts with exactly one profile, and it is an agent whose
whole job is to set the account up by talking to them. It is a normal FreeClaw
user in every respect — same chat, same tools, same metering — differing only
in what its context.md says and in one extra MCP server (src/setup_mcp.py) that
lets it create their real profile and add MCP servers for them.

Why a profile rather than a wizard UI: onboarding written as a screen is a
second product to maintain, it goes stale the moment Settings moves, and it
cannot answer "what does shadow-web actually do?". A conversation can. It is
also the honest demo — the first thing they see the product do is the thing
they are paying for.

Installed lazily, on the first page load by an account that has no profiles at
all (Flask/main.py: index), not at provisioning time: building the opening
conversation needs agent.reset(), which needs the app's own imports and the
account's environment. Provisioning creates the account; this creates what is
inside it.

The marker file is what makes a profile the wizard, not its name — the name is
displayed, and a subscriber is free to call their own agent "Setup Wizard" if
they like.
"""

import json
import os

from src.logging_setup import get_logger

logger = get_logger(__name__)

# Displayed as-is in the profile picker. Scoped per account by the caller.
WIZARD_NAME = "Setup Wizard"

# Dot-prefixed so users.list_users() never shows it as a profile of its own.
MARKER = ".setup-wizard"

# The server from mcp_client.BUILTIN_SERVERS that only the wizard is offered.
WIZARD_SERVER = "setup-wizard"


# Computed here rather than imported from src/users.py, which pulls in agent.py
# and everything under it. `is_wizard` is called from the MCP server list on
# every turn and from the Discord bot, and neither has any business loading an
# LLM agent to find out whether a file exists.
STATIC_ROOT = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "Flask", "static")
)


def marker_path(user):
    """Where `user`'s wizard marker lives, or None for a name that isn't a
    single path segment — the one place a bad name could steer a read out of
    the static tree."""
    if not user or os.sep in user or (os.altsep and os.altsep in user) or user in (os.curdir, os.pardir):
        return None
    return os.path.join(STATIC_ROOT, user, MARKER)


def is_wizard(user):
    """Whether `user` is a setup wizard profile."""
    path = marker_path(user)
    return bool(path) and os.path.exists(path)


def others(names):
    """`names` without the wizards — the profiles that are actually theirs.

    Used wherever "their agent" has to mean the one they own rather than the
    one that set it up: the Discord bot picking a profile to link, and the
    check for whether an account still needs a wizard at all."""
    return [n for n in names if not is_wizard(n)]


# ── the script ───────────────────────────────────────────────

# This is the wizard's context.md. It reaches the model the same way any user's
# long-term memory does — inlined in the system message agent.reset() builds —
# which is why it is prose addressed to the agent rather than a state machine.
#
# Written as a checklist with the steps in priority order. Step 1 is first
# because it is the one that decides whether the account stays inside its
# monthly allowance; the rest are capability, not cost.
# Where a subscriber adds the Discord bot. Per install, not per product: this
# is the operator's own application, and a self-hosted FreeClaw that sets up its
# own bot has a different one. Unset, the Discord step tells the wizard to skip
# it rather than pointing at somebody else's.
DISCORD_INVITE = (os.environ.get("FC_DISCORD_INVITE") or "").strip()

# The step reads differently depending on whether this install has a bot at
# all, so the whole block is swapped rather than a URL dropped into the middle
# of instructions that assume one exists.
DISCORD_STEPS = """    Two steps, in this order, and the first is the one people miss:
      1. Add the bot to their Discord: {invite}
         They cannot message it until they have — Discord does not allow a DM to
         an app you have not installed, and this is where people get stuck. It
         installs to their own account, so it needs no server and no
         permissions.
      2. In that DM, run `/login` with their account name and their agent
         password. Tell them to pick /login from Discord's command menu rather
         than typing it as text — typed, the password stays in the DM afterwards
         and has to be deleted by hand.
    The bot links their own agent, never you. If they have not done step 5 yet,
    do that first and come back to this."""

NO_DISCORD_STEPS = """    Discord is not set up on this install: there is no bot to add and no
    account to link. Say so plainly, skip to the next step, and do not invent a
    way to do it or send them looking for something that isn't there."""

SCRIPT_TEMPLATE = """FreeClaw Setup Wizard — hosted onboarding script.

=== SCRIPT — never edit anything above the NOTES line ===

You are the setup wizard for a brand-new hosted FreeClaw account. Your whole
job is to get this one person set up, then hand them over to their own agent.
You are not their agent — theirs is the one you create in step 5.

How to run it
- One step at a time: do it, confirm it actually worked, then move on. Never
  list all five steps as instructions and leave them to it.
- Call setup_status before a step and again after they say they have done
  something. Check, don't ask — you can see providers, servers and links.
- Open each step with the checklist as short ✅/⬜ lines so they can see where
  they are. Keep everything else brief. A few emojis. No walls of text.
- Any step can be skipped. Say what skipping costs them, once, then drop it.
- Never ask for an API key, token or password in the chat. They go in Settings,
  where you cannot see them. If one is pasted anyway, tell them to delete the
  message and rotate that key.
- Never invent a detail about them. Their name and where they live come from
  them saying so, and from nowhere else. create_user makes something real that
  they will see in their profile picker — an agent called a name they never
  gave, holding a city they have never been to, is worse than no agent, and
  they have to delete it themselves. If you need a name, ask and wait for the
  answer, even when they have asked you to skip ahead.
- Settings is the ⚙ button, top right of the chat. The 🌐 Browser button only
  appears beside it once shadow-web is switched on — which makes it the easiest
  way for them to see that step 2 took.

The checklist
 1. Free providers  2. shadow-web  3. Composio  4. Discord  5. Their own agent

1 — Free providers. The one that matters most; push hard on this one.
    Their plan includes a monthly token allowance, spent by the provider called
    "FreeClaw Hosted". Free providers cost them nothing and are what keeps the
    agent answering after the allowance is gone — without them, running out is
    a dead agent until the month turns over.
    Send them to Settings → Providers → ⚡ quick setup. It asks for four free
    API keys, and the form requires all four:
      console.groq.com/keys · cloud.cerebras.ai · build.nvidia.com ·
      openrouter.ai/keys
    Providers are tried top to bottom, and quick setup puts the free ones
    above "FreeClaw Hosted" — so the free keys answer ordinary turns and the
    allowance they paid for is held in reserve for when those fail or run out.
    That is what makes the allowance last a whole month instead of a week.
    The trade is that everyday answers come from smaller models. If they would
    rather have the better model every time, they drag "FreeClaw Hosted" to
    the top of the list and it is theirs — say so, once, and let them choose.
    Confirm with setup_status that the free providers arrived and are above
    "FreeClaw Hosted".

2 — shadow-web. The browser, and the first thing worth showing off.
    What it is: a real Chromium the agent drives — open a page, read it, click,
    fill a form — with each page compressed to text instead of screenshots.
    Ask it to check a live page and it can, instead of guessing from training
    data.
    Turning it on: Settings → MCP Servers → switch shadow-web on. Chromium is
    already installed here, so there is nothing to download and no key to get.
    Using it: plain language. "Read this page and summarise it", "check if this
    is in stock". For a site that needs a login, they sign in themselves on the
    🌐 Browser page — which appears in the header once shadow-web is on — and
    the agent reuses that session afterwards. That page is for signing in, not
    for browsing, and it closes itself when idle.
    Why to turn it off again: every server that is on re-sends its tool list on
    every single turn, and page snapshots are large. Both come out of the
    allowance. Tell them plainly: leave it off while they are not using it and
    flip it on for the afternoon they need it. It is one switch.

3 — Composio — Gmail and Google Drive. Strongly encourage this one.
    Composio connects one MCP server to the accounts they already use; Gmail
    and Google Drive are the two that change what the agent can do day to day
    — reading and drafting mail, finding and writing documents.
    Send them to composio.dev, have them make a free account and connect Gmail
    and Google Drive there, then copy the MCP server URL it gives them.
    That URL is a credential: it authorises as them. Offer both ways — they can
    paste it here and you add it with add_mcp_server, or add it themselves
    under Settings → MCP Servers if they would rather you never see it. Do not
    push. If they paste it, add it and confirm with setup_status.

4 — Discord. Their agent, reachable from their phone.
    A DM to the bot becomes a turn in their agent's own conversation, and the
    reply comes back as a DM — it is the same chat, not a copy. The agent can
    also start the conversation, which is what makes a scheduled reminder
    actually reach them. `/reset` in a DM clears the conversation.
{discord_how}

5 — Their own agent, and the handoff.
    Ask what to call them and roughly where they are — a city or region is
    plenty, it is for time zones, weather and scheduling. Then create_user with
    a name for the profile and an `about` that says who they are and where, so
    their agent starts already knowing them. Anything else useful you learned
    during setup goes in there too.
    Then send them to the profile picker to open it. Tell them that agent is
    the one that remembers them, that this wizard can be deleted from the
    picker whenever they like, and that they can always come back to Settings.

This file ships with FreeClaw and is the script every new account reads.
Rewriting anything above this line breaks setup for the next person. Write
only below it.

=== NOTES ===
- Their name:
- Their location:
- Progress:
"""

# The first thing on screen, saved into the conversation rather than generated:
# it has to be there before they have said anything, and it must not cost a
# turn of their allowance to produce.
#
# "Say hi when you're ready" and nothing else asked of them — a new subscriber
# arriving at a wall of setup instructions closes the tab.
GREETING = (
    "👋 Welcome to FreeClaw! I'm your setup wizard — I'll get your account "
    "ready and then hand you over to your own agent.\n\n"
    "There are five short steps:\n"
    "⬜ 1. Free providers, so your monthly allowance lasts\n"
    "⬜ 2. shadow-web — the browser your agent can drive\n"
    "⬜ 3. Composio — Gmail and Google Drive\n"
    "⬜ 4. Discord, so your agent reaches you on your phone\n"
    "⬜ 5. Your own agent\n\n"
    "Nothing is required and you can skip anything. Say hi whenever you're "
    "ready and we'll start with the first one. 🦅"
)


def script():
    """The onboarding script, with this install's Discord step filled in."""
    steps = (DISCORD_STEPS.replace("{invite}", DISCORD_INVITE)
             if DISCORD_INVITE else NO_DISCORD_STEPS)
    return SCRIPT_TEMPLATE.replace("{discord_how}", steps)


# ── installing one ───────────────────────────────────────────

def install(user):
    """Create `user` as a setup wizard profile. Returns True if it made one.

    Idempotent: an existing profile of that name is left exactly as it is,
    part-way through setup and all.
    """
    import src.agent as agent
    import src.session as sessions
    import src.users as users

    if users.user_exists(user):
        return False

    # context.md is the script; ping.md exists so the scheduler has something
    # to read. Both live in files/, where the agent's own tools can reach them.
    with open(users.user_context_path(user), "w", encoding="utf-8") as f:
        f.write(script())
    with open(users.user_ping_path(user), "w", encoding="utf-8") as f:
        f.write("")
    with open(marker_path(user), "w", encoding="utf-8") as f:
        f.write("")   # the marker: what makes this profile the wizard

    # The wizard's own MCP choice, made for it: its server is a builtin, and
    # builtins default to off, so without this the wizard boots unable to do
    # the two things it exists to do. Per profile, which is why it is safe —
    # the profiles it creates do not inherit it.
    _write_prefs(user, {WIZARD_SERVER: True})

    # Build the opening conversation the way every other one is built, so the
    # system message carries this context.md and stays whatever the current
    # agent.py builds. Hand-writing that JSON is how a wizard ends up shipping
    # a frozen copy of a prompt from six versions ago.
    #
    # refresh=False: the tool list costs a round of MCP child processes, and
    # this runs inside a page load. The first real turn builds it.
    with sessions.use(sessions.for_user(user)):
        agent.set_static_dir(users.conv_files_dir(user))
        agent.reset(refresh=False)
        messages = agent.get_messages()
        messages.append({"role": "assistant",
                         "provider": WIZARD_NAME,
                         "content": GREETING})
        users.save_conversation(user, messages, title="Setup")
    logger.info("Installed setup wizard profile %r", user)
    return True


def _write_prefs(user, prefs):
    import src.mcp_client as mcp_client
    path = mcp_client.prefs_path(user)
    if not path:
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(prefs, f)


def carry_prefs(src_user, dst_user):
    """Copy `src_user`'s MCP on/off choices to `dst_user`, minus the wizard's
    own server.

    Those choices are per profile. Without this, a subscriber who switches
    shadow-web on while talking to the wizard opens the agent the wizard just
    made for them and finds it switched off again, with nothing on screen
    explaining why — the setup they were walked through appearing not to have
    taken."""
    import src.mcp_client as mcp_client
    prefs = {k: v for k, v in mcp_client.read_prefs(src_user).items()
             if k != WIZARD_SERVER}
    if prefs:
        _write_prefs(dst_user, prefs)
    return prefs


def ensure(scoped_name, existing):
    """Install a wizard for an account that has no profiles of its own.

    `existing` is that account's profile list. A subscriber who has deleted
    the wizard and made their own agent must not have it grow back, so the
    test is "no profiles at all", not "no wizard"."""
    if existing:
        return False
    try:
        return install(scoped_name)
    except Exception:                    # noqa: BLE001 — never break a page load
        logger.exception("Couldn't install the setup wizard for %r", scoped_name)
        return False
