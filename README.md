# 🦅 FreeClaw

> **An AI agent that doesn't burn your money.**

FreeClaw is a cost-efficient, tool-using AI agent that runs on your own machine. It comes with a password-protected web UI you can chat with from any browser on your network, with a live 3D eagle in the corner acting out what your agent is doing. It remembers things about you, searches the web, browses sites, runs code, connects to your apps (Gmail, Calendar, Slack, GitHub and 1,000+ more) and to any MCP server, watches videos, takes video calls, and reads and writes files — and does it all while routing as much traffic as possible to small, cheap models.

It's the same agent as [Talon](https://askmytalon.com), FreeClaw's hosted version, self-hosted: paste two keys in **Settings → Quick setup** and it runs the way Talon does.

---

## Installation

### Linux

Runs natively, supervised by systemd. Needs `git`, `python3`, and `sudo`.

```bash
curl -fsSL https://freeclaw.eedeb.dev/install.sh | bash
```

The script will:
1. Clone the repo and set up a Python virtual environment with all dependencies
2. Ask you to set a **password** for the web UI (no API keys collected here)
3. Register FreeClaw as a systemd service (`FreeClaw.service`) so it starts automatically, and install the `freeclaw` terminal client
4. Point you to the web UI, where **Settings → Providers** is where you add your AI provider(s) — FreeClaw can't answer until at least one is configured
5. Print the local URL to open in your browser

### macOS

Runs natively — no Docker Desktop, no Homebrew, no Python of your own. Needs
`git` (`xcode-select --install`), which FreeClaw's bash tool wants anyway.

```bash
curl -fsSL https://freeclaw.eedeb.dev/install-mac.sh | bash
```

It will:
1. Clone FreeClaw into `~/.freeclaw` and download a private, checksum-pinned Python 3.12 for it — no administrator rights, and it doesn't touch any Python you already have
2. Ask you to set a **password** for the web UI (no API keys collected here)
3. Add **FreeClaw** to the menu bar, where a small supervisor keeps the server running and restarts it on demand — the job systemd does on Linux
4. Build `~/Applications/FreeClaw.app`, install the `freeclaw` command, and offer to start FreeClaw at login
5. Start FreeClaw and point you at **http://127.0.0.1:6767**

**Click the menu bar icon to open FreeClaw.** The same menu has Restart, the
logs folder, *Start at Login*, and *Copy address for other devices* — the LAN
address to open on your phone.

Re-run the same line to update — your chats, files and settings are left alone,
and Python is reused, so it takes seconds. To remove it, run the uninstaller
that came with the install:

```bash
~/.freeclaw/uninstall-mac.sh
```

Your data stays unless you add `--purge`.

3.12 and not Apple's own `python3`, which is 3.9: the shipped browser MCP
server needs 3.10+, so an install built on the system Python would come up
quietly missing it. See [mac/README.md](mac/README.md) for the rest — the
supervisor's exit-code contract, the LaunchAgent, and why `PATH` is resolved
from your login shell.

> **Coming from the Docker install?** macOS used to run FreeClaw in a
> container, because there was no supervisor to be had otherwise. Run the
> one-liner, then remove the old one yourself with `docker rm -f freeclaw` —
> nothing does it for you, because that container's bind mounts are the only
> copy of your old chats. Copy them (and your `.env`) over from the old
> checkout first; [mac/README.md](mac/README.md#coming-from-the-docker-install)
> has the steps.

### Windows

Runs natively — no WSL and no Docker Desktop. In PowerShell:

```powershell
irm https://freeclaw.eedeb.dev/install.ps1 | iex
```

It clones the repo into `%LOCALAPPDATA%\FreeClaw` and puts a private Python
beside it, so it needs only [Git](https://git-scm.com/download/win)
(`winget install --id Git.Git -e`) — which FreeClaw's bash tool wants anyway.
The Python it fetches matches your machine, x64 or ARM64, so a Surface or
Snapdragon laptop runs natively rather than under emulation.
It generates your web UI password and prints it, adds the `freeclaw` command
and a Start Menu shortcut, and starts FreeClaw when it's done.

**No security warning, and that's the point.** Mark of the Web is applied by
the *browser*, so a build fetched this way never carries it and never trips
SmartScreen. Downloading the `.exe` in a browser does: because the build is
unsigned you get *"Windows protected your PC"* with **Run anyway** hidden
behind **More info**, which reads to most people as a broken download.

Re-run the same line to update — your chats, files and settings are left alone.
Updating takes seconds — the clone is refreshed and Python reused. To remove
it, run the uninstaller that came with the install:

```powershell
& "$env:LOCALAPPDATA\FreeClaw\uninstall.ps1"
```

Your data stays unless you add `-Purge`.

It will:
1. Clone FreeClaw into `%LOCALAPPDATA%\FreeClaw` and install a private Python for it — no administrator rights, no UAC prompt
2. Generate a **password** for the web UI and print it (no API keys collected here)
3. Add **FreeClaw** to the notification area — the `^` chevron at the right of the taskbar — where a small supervisor keeps the server running and restarts it on demand, the job systemd does on Linux
4. Put the `freeclaw` command on your PATH and add a Start Menu shortcut
5. Start FreeClaw and point you at **http://localhost:6767**

**Click the tray icon to open FreeClaw.** Right-click it for Restart, the logs
folder, and *Copy address for other devices* — the LAN address to open on your
phone. That address needs a firewall rule, which the install deliberately
doesn't add because it would require administrator rights; the
[Windows notes](windows/README.md#reaching-it-from-other-devices) have the
one-line command.

To chat from a terminal instead, run `freeclaw` — the same CLI the Linux and
macOS installs put on PATH.

Uninstalling leaves your chats, `context.md`, `.env` and logs alone, and
re-installing merges into your existing `.env` rather than overwriting it.

> The agent's bash tool runs commands through **Git Bash**, so install
> [Git for Windows](https://git-scm.com/download/win) if you want it — without
> it FreeClaw falls back to `cmd.exe`, where the `ls`/`grep`/`cat` the model
> reaches for don't exist. Everything else works either way. See
> [windows/README.md](windows/README.md) for the details.

---

> **Note:** each installer checks out only the files for its own platform — a Linux install has no `mac/` directory or `*-mac.sh` scripts, a macOS install has no systemd scripts, and neither carries the Windows ones. Run the wrong one and it will tell you and point at the other.

---

## Quick Setup

Open **Settings → Providers → ⚡ Quick setup → Talon setup** and paste:

| Key | What it's for |
|---|---|
| **OpenAI** *or* **Claude** API key | The models. OpenAI: `gpt-6-luna` as the agent, `gpt-6.2-sol` as the advisor, `gpt-6.1-terra` behind the Terra button. Claude: `claude-sonnet-5-5` as the agent, `claude-opus-5-5` as the advisor and behind the button (labelled Opus) |
| **[Jev](https://console.typesafe.ai/keys)** API key | Routing: which tools, history and memory each message gets, and how hard to think |
| **[Composio](https://platform.composio.dev)** API key *(optional)* | Your apps, connected from the App Store |

Each key is checked before anything is saved, and the providers you already had stay on as fallbacks. That's it: prompt caching, thinking harder only on turns that need it, the advisor and the Terra button are all on.

Want to tune it? Everything quick setup sets is an ordinary setting: the fallback providers and their order (**Settings → Providers**), the advisor and its model (**Settings → Advisor**), the Terra button's model, label and provider (**Settings → Terra button**). No Jev key means the local **Classy** classifier routes every message instead. The **Free providers** tab sets up Groq, NVIDIA and OpenRouter's free tiers.

---

## Using FreeClaw

Once installed, open the URL the installer printed — something like `http://192.168.x.x:6767`. You'll be asked for the password you set (or, on Windows, the one it generated for you), then dropped into the FreeClaw chat UI:

- Type a message and press **Enter** to send (Shift+Enter for a newline)
- Agent responses are rendered with full markdown — code blocks, lists, bold, links, etc.
- A live **token count** is shown in the top right so you can keep an eye on usage — the provider's own exact figure where available, hover it for the breakdown (see [Token Counts](#token-counts))
- Use the **attach button** to upload files, up to 10 with one message — FreeClaw can read it back, including describing images in detail
- The **Terra button** beside Send puts every message on the bigger model until you turn it off; the agent's scheduled tasks follow it
- Press and hold a message to **react** to it
- The **video call** button in the header opens a full-screen call with the eagle (see [Video Calls](#video-calls))
- Hit **Reset** to clear the conversation and start fresh

### Chat commands

You can type these directly into the chat box:

| Command | What it does |
|---|---|
| `/reset` | Clears the conversation history |
| `/startapi` | Enables the OpenAI-compatible API at `/v1/chat/completions` |
| `/stopapi` | Disables the API |

---

## Features

- **The advisor** — a second, stronger model checks the agent's work only when something looks off (a loop, failures piling up, a reply Jev flags) and gives one piece of advice; when it fixes a reply that asked your permission for no reason, the old reply is hidden
- **Thinking when it matters** — every step runs at low effort, and a turn Jev judges hard (or one where steps keep failing) thinks harder, so you pay for reasoning only where it helps
- **The Terra button** — a bigger model for the messages that need one, one tap away. Only the agent's own steps switch; titles and summaries stay on the cheap model
- **Claude as a provider** — Anthropic's API through the official SDK, with caching, adaptive thinking and effort. Pick **Claude API** when adding a provider, or the Claude choice in Quick setup
- **A chat's tools decided once** — with Jev, a conversation's first message decides which MCP servers it carries, and the list only grows after that, so the prompt cache holds. File and memory tools go out on every turn
- **Connected apps** — **App Store → Connected apps**: search Composio's 1,000+ apps and tap Connect. Each FreeClaw user is their own Composio user, so one person's Gmail is never another's. Every other MCP server works as before
- **Permissions** — **Settings → Permissions**: sending (emails, messages, posts) and changing things (events, files) in your apps are each *Allowed*, *Ask me first* or *Never*. A card or Social Security number is never sent; bank, ID and health details are always asked about. A scheduled task can't ask, so what it needs you for waits in the chat until you say **go ahead**
- **Routines** — **Tasks → Routines**: a morning briefing (only from apps you've connected, the one thing that matters today first, never what it couldn't read), midday and evening checks that speak up only when something needs you, and a nightly *Getting to know you* that keeps the agent's notes about you current
- **Watches videos** — `watch_video` takes a link (YouTube, TikTok, Reddit, X, Vimeo…) or a file you sent: its details, a transcript (the site's captions, or OpenAI on your key), frames the model can see, and how it moves. Decoding runs inside bubblewrap's walls where `bwrap` is installed
- **Exact maths and images** — `calculate` does arithmetic and table totals exactly instead of guessing; `generate_image` makes images on your OpenAI key (never from a scheduled task)
- **The look** — Talon's theme with the live 3D eagle in the chat's corner, holiday themes that dress him (Christmas, Halloween, Thanksgiving), or FreeClaw's classic look: **Settings → Theme**
- **Smart intent classification** — a local `Classy` classifier reads your message and tags its intent (greeting, search, coding, logic, banter, etc.) before any API call is made
- **Adaptive turns** — the intent tag decides how much chat history is sent, the sampling temperature, and which tools are offered: small talk gets a short verbatim window and only memory and file tools, precision work runs colder with the full toolset. Scheduled pings skip the classifier and always get every tool
- **Precise routing with Jev (optional)** — add a [Jev](https://console.typesafe.ai/keys) key in **Settings → Jev** and each message is read by TypeSafe's decision model first (~0.2s). It chooses which MCP server is the way to do the request (learning from what each has been used for), picks each tool the turn gets — built-in and MCP alike — exactly which earlier messages it sees (any of them, with the tool results behind a reply only when they're needed), which memory sections are opened, and how exact the answer must be (the temperature). Hover or tap the tag on a reply to see exactly what that turn was sent. The model can still load a withheld tool group mid-turn. Leave the key blank and the local classifier routes as before
- **Follow-through (with Jev)** — when a reply stops with work the agent could still do itself ("Let me check Best Buy next", half the questions answered), Jev spots it and the agent gets one gentle nudge to carry on in the same turn. Never when it's waiting on you, blocked, or asking you something; at most once per turn
- **Fast browser mode (with Jev)** — for the routine clicking on a site (search, sort, filter, open a product, add to cart), the agent hands a short goal to `browser_do`: the browser lists the page's controls as text, Jev picks each next move in ~0.3s, and the agent gets one screenshot at the end instead of one per click. It never pays, orders, sends, deletes or signs out, and hands back when unsure, stuck or facing a CAPTCHA
- **Turns survive a dropped connection** — if the model's connection drops after a turn has already done work, FreeClaw waits and retries (up to ~80s) instead of ending the turn and losing its progress
- **Two-tier context windowing** — the last few messages go in full, tool calls and results included; behind them, roughly the last ten exchanges go in as plain text with the tool traffic stripped (and long messages clipped), which is cheap. Anything older is summarised as a one-line-per-message digest, and `search_history` brings back exact wording from anywhere in the conversation — or from past conversations, which are archived on reset instead of deleted
- **Multi-provider fallback** — add any OpenAI-compatible endpoint from Settings → Providers (URL, API key, model); the agent tries them in the order you list them, falling through to the next if one fails or is rate-limited — including when a provider accepts the request and then drops the response stream before a single token arrives
- **Persistent memory, paged in when it outgrows the prompt** — the agent keeps durable facts about you in `context.md`, filed under `##` headers alongside your other files. The **About** and **Preferences** sections always go in full, and every other section is inlined too while it fits a ~6k-character budget; beyond that, sections are listed by name and entry count. `search_context` opens a section by name or finds entries by keyword, and `add_context` saves. A correction made with `edit_file` reaches the prompt on the very next turn
- **Web search & scraping** — queries DuckDuckGo for instant answers, news, and snippets, then scrapes and cleans the top non-JS-heavy result pages, all stitched into one capped, structured block of context for the model — no extra LLM call required
- **Bash execution, gated on your approval** — can run shell commands on the host machine, but only ones you've okayed. Commands that only read (`ls`, `cat`, `grep`, `git status`…) run without asking; anything that writes, deletes, reaches the network or runs another program asks. The prompt is raised by FreeClaw itself, not by the model: see [Bash Approvals](#bash-approvals)
- **File, page & image tools** — can create, read, edit (find/replace), delete, and list files in its sandboxed static folder; can publish a live HTML page at a public URL; can describe an uploaded image in detail using a vision model
- **Scheduled pings, one-off or recurring** — the agent can schedule a future action for itself with `add_ping`, writing it to `ping.md`, and remove one with `cancel_ping`; the upcoming ones are listed in its prompt every turn, so it always knows what's scheduled. A background thread delivers each as a turn with every tool available when its time comes (a late delivery says so), so the exchange is waiting the next time you open the chat. Times in the past are refused rather than fired immediately, and a delivery that fails is noted in the chat and retried once. Pass `repeat` as `hourly`, `daily`, or `weekly` and it reschedules itself on every fire. Nothing runs while nothing is due — there's no polling loop spending tokens on your behalf
- **MCP servers, remote or local** — connect external [Model Context Protocol](https://modelcontextprotocol.io) servers from **Settings → MCP Servers**, over HTTP *or* as a local process on stdio (which is how most published MCP servers ship). Their tools are merged into the agent's toolset automatically, no restart required
- **Prompt caching** — the system prompt is laid out stable-part-first so providers can cache it, cutting the cost of the repeated prefix every turn resends. See [Prompt Caching](#prompt-caching)
- **Password-protected UI** — the web chat sits behind a login screen so it's safe to expose on your local network
- **OpenAI-compatible API, stateful** — toggle `/v1/chat/completions` on the same port for use from other apps and scripts. Send one message and the server supplies the history; the `model` field picks which FreeClaw user you're talking to, so any OpenAI client drives the same conversation the web UI shows

---

## How It Works

```
Browser (chat UI, behind /login)
    │  POST /chat
    ▼
Flask server (Flask/main.py, port 6767)
    │
    ▼
Jev (optional) or Classy.classify()
    │   with a Jev key: Jev picks the exact tools, earlier messages, memory
    │   sections and temperature this message needs (src/jev.py)
    │   without one: the local classifier (models/data.pth) picks temperature,
    │   tools + how much history to send
    ▼
Configured provider API call ← trimmed message history + tools
    │  (falls back to the next provider in Settings → Providers on failure)
    │
    ├── Tool call? ───► bash? ──► approval gate (src/approvals.py)
    │                   │           │  saved rule → run · else ask the user and wait
    │                   │           │  refused/timed out → never runs
    │                   └──► Execute tool (search, file ops, MCP servers, vision…)
    │                           │
    │                           └──► Recursive agent turn with the tool result
    │
    └── Text response? ──► Streamed back to the browser as server-sent events
```

The search pipeline (`src/scraper.py`):
1. DuckDuckGo (via `ddgs`) supplies instant answers, news results (for news-flavored queries), and web snippets
2. Time-sensitive queries (weather, prices, scores, etc.) have stale results filtered out by date
3. The top few non-JS-heavy result pages are scraped directly with BeautifulSoup and cleaned of nav/ad/boilerplate noise
4. Everything is combined into one structured, character-capped block and handed straight to the agent as a tool result — there's no separate summarization call

---

## Project Structure

```
FreeClaw/
├── Flask/
│   ├── main.py               # Flask server — login, chat SSE endpoint, settings/provider/MCP APIs, /v1 API
│   ├── static/               # Created at first run; each user gets static/<user>/files/ holding context.md, uploads, and agent-created files,
│   │                         # static/<user>/conversation.json and history/ (conversations archived by /reset) beside it — all browsable in the Files app —
│   │                         # plus static/<user>/.bash_approvals.json — their always-allow rules, kept out of files/ so the agent can't edit it
│   └── templates/
│       ├── index.html        # Home page — pick an agent, toggle the API
│       ├── chat.html         # Chat UI (dark theme, markdown rendering, token counter, file upload)
│       ├── developer.html    # Developer app — file list, editor and Run for static/<user>/files/projects/
│       ├── settings.html     # Settings — providers, MCP servers, .env, restart
│       └── login.html        # Password login screen
├── src/
│   ├── agent.py              # Core agent loop — intent classification, provider fallback, tool dispatch
│   ├── quick_setup.py        # Settings → Quick setup: Talon's models from an OpenAI or Claude key
│   ├── thinking.py           # Effort per turn: low, or high on the turns that need it
│   ├── premium.py            # The Terra button
│   ├── anthropic_api.py      # The Claude provider (Anthropic's SDK, translated to and from FreeClaw's format)
│   ├── tool_universe.py      # A chat's MCP servers, decided on its first message
│   ├── turn_tools.py         # Tools sent on every turn; add_context limits
│   ├── composio_apps.py      # App Store → Connected apps (Composio, on your key)
│   ├── composio_helpers.py   # Composio's tools, shorter and clearer
│   ├── app_permissions.py    # Settings → Permissions (+ sensitive_data.py, held_actions.py)
│   ├── command_safety.py     # Commands that run without asking
│   ├── routine_runs.py       # Talon's routines, and how a scheduled run is kept on track
│   ├── watch_video.py        # watch_video
│   ├── video_calls.py        # /call (+ call_camera.py: take_picture)
│   ├── themes.py             # Talon's look, the holiday themes, the eagle
│   ├── approvals.py          # Bash approval gate — per-user allow rules, blocking prompts (no LLM involvement)
│   ├── cli.py                # Terminal chat client (the `freeclaw` command)
│   ├── users.py              # User/conversation storage, shared by the web app and CLI
│   ├── scraper.py            # DuckDuckGo search + page scraping + text cleaning
│   ├── mcp_client.py         # MCP client — external MCP servers over HTTP or local stdio processes
│   ├── dev_server.py         # The Developer app's coding tools (ls, read, write, edit, overview, outline, find, search, run, git_*, preview), a builtin stdio MCP server
│   ├── dev_map.py            # The project map behind overview/outline/find: symbols per file (Python parsed, other languages by pattern), cached
│   ├── dev_git.py            # Git for the Developer app: clone/status/diff/commit/push/pull/branch for GitHub repos
│   └── logging_setup.py      # Central logger — full tracebacks go to logs/freeclaw.log
├── tests/                    # Not installed — `python -m unittest discover -s tests`
├── eagle/                    # The live 3D eagle (talon-eagle.js for the chat, talon-embed.js for calls) — see eagle/README.md
├── themes/                   # Talon's theme and the holiday ones
├── models/
│   └── data.pth              # Classy intent classifier weights
├── logs/
│   └── freeclaw.log          # Created at first run; full error detail, see Debugging below
├── assets/                   # Not installed — the icon source and its generator
│   ├── eagle.png            # The FreeClaw eagle, as the website serves it
│   └── make_icons.py        # Builds the .ico, the .icns and the menu bar .png
├── mac/                      # macOS install only — see mac/README.md
│   ├── tray.py               # Menu bar app; supervises the server, playing systemd's role
│   ├── freeclaw.png          # Menu bar icon (drawn at 2x for Retina)
│   ├── freeclaw.icns         # App bundle icon (Finder, Spotlight, Login Items)
│   └── requirements-mac.txt  # pystray + pyobjc, the menu bar's own dependencies
├── windows/                  # Windows install only — see windows/README.md
│   ├── tray.py               # Notification-area app; supervises the server, playing systemd's role
│   ├── write_env.py          # Seeds .env at install time; merges, never overwrites
│   └── freeclaw.ico          # Tray and shortcut icon (nine sizes)
├── install.ps1               # One-line installer      (Windows, clones this repo)
├── uninstall.ps1             # Uninstaller             (Windows)
├── install.sh                # One-line installer      (Linux)
├── update.sh                 # Pull and apply updates  (Linux)
├── uninstall.sh              # Remove service + files  (Linux)
├── install-mac.sh            # One-line installer      (macOS, clones this repo)
├── update-mac.sh             # Pull and apply updates  (macOS)
├── uninstall-mac.sh          # Remove app + files      (macOS)
├── requirements.txt          # Python dependencies (web/agent libs)
└── .env                      # Password, providers, MCP servers, and other config (created during install)
```

Only one platform's files are checked out at install time, so you'll see one of those three sets, not all of them. The macOS and Windows installs additionally carry a `python/` directory — a private interpreter fetched at install time, standing in for the virtualenv the Linux install builds.

---

## MCP Servers

FreeClaw can connect to external [Model Context Protocol](https://modelcontextprotocol.io) (MCP) servers to gain new tools — think GitHub, web search, databases, or your own custom server. Add one from **Settings → MCP Servers**, in either of two flavours.

### App Store

The **App Store** icon on the desktop is the easier way in. It lists well-known servers (Composio, GitHub, Linear, Stripe, Supabase, Notion, Context7, Firecrawl and more) with their endpoint already filled in, where to get a key, and a link to each one's setup guide; the catalog lives in `src/mcp_catalog.py`. Its **Add custom server** tab takes any HTTP(S) or stdio server by hand. Only servers that can connect with a key are listed: FreeClaw can't complete an OAuth sign-in, so OAuth-only servers are left out.

Every installed server shows up on the desktop as an app, with its vendor's icon (or its first letter). Double-click one to switch it on or off for you; a switched-off app is greyed out, and an app glows while the agent is calling one of its tools. Deleting is done from the App Store's **Installed** tab.

The App Store can store two things Settings can't: a custom header for the key (Composio wants `x-consumer-api-key`), and environment variables handed to one stdio server only. Both go in `.env` under `MCP_EXTRAS`.

### Remote — HTTP

Enter the server's URL and (optionally) an auth token. FreeClaw connects over the Streamable HTTP transport, fetches the server's tools, and makes them available immediately — no restart required.

### Local — stdio

Enter a command instead. FreeClaw runs it as a child process and speaks JSON-RPC over its stdin/stdout. This is the transport most published MCP servers actually use, so it's what makes the wider ecosystem reachable:

```
npx -y @modelcontextprotocol/server-filesystem /srv/shared
```

Things worth knowing:

- **The runtime has to exist where FreeClaw runs.** `npx` needs Node on the machine running FreeClaw, `uvx` needs uv, and so on. FreeClaw says exactly this rather than failing vaguely when the binary is missing. On macOS the menu bar app resolves `PATH` from your login shell before starting the server, so a Homebrew `node` is found even when FreeClaw was started at login by launchd — which otherwise hands a process a `PATH` with almost nothing on it.
- **Secrets go in `.env`.** The child inherits FreeClaw's environment, so a server wanting `GITHUB_TOKEN` gets it by adding that key under **Settings → Environment**. There's no separate credential field for stdio servers.
- **Paths with spaces need double quotes** (`… "/My Files/notes"`). Single quotes would break the `.env` encoding and are rejected.
- **One process per server**, started on first use and kept alive, shut down when you remove the server or the last user switches it off, and respawned automatically if it dies mid-session.

**Adding a server is install-wide; switching it on is per user.** A server you add is there for everyone to see, with its URL and token entered once — but each FreeClaw user decides for themselves whether it's on, so one person can have Composio while another's agent never sees those tools. The **Enabled for** picker at the top of the MCP list chooses whose switches you're setting, and each user's choices are saved in `Flask/static/<user>/.mcp_enabled.json`. A user who hasn't chosen about a server inherits the install default, so a server you add is on for everybody until they say otherwise.

Either kind can be switched off without losing its saved config. Connections live in your `.env` as the parallel `MCP_NAMES`, `MCP_URLS`, `MCP_TOKENS`, `MCP_ENABLED`, `MCP_TRANSPORTS`, and `MCP_COMMANDS` lists, so you can review or edit them by hand. An entry with no transport recorded is treated as HTTP, so configs written by older versions keep working untouched.

---

## Bash Approvals

The agent can run shell commands — but not on its own initiative. Every `run_bash_command` call goes through a gate outside the conversation entirely:

- **The model is never asked and can't answer.** It can't request permission, can't grant itself any, and can't talk its way past the gate. Its tool description tells it not to ask you either; approval isn't its business.
- **You see the exact command** in the chat (or terminal) with **allow once**, **always allow**, and **deny**. The agent's turn is genuinely paused until you answer.
- **Nothing runs on a non-answer.** Ignoring the prompt, closing the tab, or Ctrl-C at the CLI all count as refusals, as does the five-minute timeout.

### Always-allow rules

"Always allow" saves a rule so the same thing isn't asked twice, **per FreeClaw user** — approving something as Elliot grants nothing to anyone else. An **exact** rule matches the command byte for byte; a **program** rule (*always allow all "ls" commands*) matches any simple command with that leading token.

The program option is only offered for a *simple* command: anything containing `;`, `&&`, `|`, `` ` ``, `$(…)`, `>` or `<` can neither create such a rule nor be matched by one, since `ls; rm -rf ~` would otherwise satisfy a rule that says `ls`.

Review and revoke under **Settings → Bash Approvals**. There's no field to type a rule in by hand, on purpose: a rule can only come from a command you were shown.

### Background runs, and what this isn't

A ping firing at 3am has nobody to ask. Those turns still honour saved rules — that's what always-allow is for — but anything needing a prompt is refused rather than left hanging.

The gate stops commands running unasked. It is **not a sandbox**: an approved command has whatever access the FreeClaw process does, including rewriting the rule file, so approving one arbitrary command is in practice approving all of them. Running FreeClaw as a user that can't touch anything you care about is still the real containment story. Rules live at `Flask/static/<user>/.bash_approvals.json`, outside the `files/` folder the agent's own file tools can reach.

---

## Developer App

A small code editor and a set of coding tools for the agent, both working in the same folder: each user's `Flask/static/<user>/files/projects/`.

**For you:** open **Developer** in the sidebar. Files are on the left (new file and new folder buttons; drag a file or folder onto another folder to move it, or onto the empty space below to move it to the top; Rename and Delete on hover), the editor in the middle (**Ctrl/Cmd+S** saves), and **▶ Run** runs the open file — `.py` with the `python3` on your PATH, `.sh` with bash — from the projects folder, streaming its output below with a **Stop** button. Running your own file asks nothing. When the agent changes the file you have open, the editor reloads it (or asks, if you have unsaved edits).

**For the agent:** a builtin MCP server, `developer` (`src/dev_server.py`), on by default and switchable per user like any other server. Its tools reach the model as `mcp_developer_<tool>`:

| Tool | What it returns |
|---|---|
| `ls` | A tree to a small depth, capped, skipping `.git`, `node_modules`, virtualenvs, caches and build folders |
| `read` | A numbered slice of a file (120 lines by default, 500 at most) and the file's total line count |
| `write` | Creates or overwrites a file, making folders; answers in one line |
| `edit` | Replaces an exact string; fails if it isn't found, or matches more than once without `all: true` |
| `overview` | A one-screen summary of a project or folder: languages, the main folders, what the README and manifests (`package.json`, `pyproject.toml`…) say, likely entry points. About 1 KB however big the project |
| `outline` | The classes, functions and headings of a file (methods under their class) or of a folder (top level), with line numbers and signatures and no bodies |
| `find` | Where a name is defined: `path:line  signature`; `partial: true` for names containing it |
| `search` | Regex across the workspace (optional glob): `path:line: text`, 50 hits at most, or with `files_only: true` just the matching files and their hit counts |
| `run` | Runs a bash command, or `python <file> <args>`, from the workspace or a folder in it (`path`, shown as `cd <folder> && …` so the approval and saved rules see it); exit code plus the head and tail of the output (3 KB each), saying how much was cut. 45 s by default, 580 s at most |
| `preview` | Serves a folder on `127.0.0.1` and returns the URL, to open with the browser tools and screenshot |

They're built to keep coding cheap: nothing returns a whole file or a whole log, and the agent is told to search first, read slices and edit by exact replacement. Every path must stay inside the workspace — absolute paths, `..` and symlinks leading out are refused.

**`run` goes through [Bash Approvals](#bash-approvals).** The card shows exactly what will run (`python app.py --port 8000`), your saved always-allow rules apply to it, and background turns (pings, the API) are refused unless a rule allows it. Like bash it is not a sandbox: an approved command has the FreeClaw process's access.

**GitHub.** Connect GitHub in the App Store (a personal access token that can read and write your repos), and the Developer app can work on your repositories. The agent gets `git_clone`, `git_status`, `git_diff`, `git_commit`, `git_push`, `git_pull` and `git_branch` (`src/dev_git.py`), and the app gets a **Git** tab beside its file list with the same actions: pick one of your GitHub repos (or paste a URL) and **Clone**; see the repo's origin, its branch and how far ahead or behind it is; **Check origin** fetches and lists the commits on GitHub that aren't here yet, and **Pull** brings them in; the changed files are listed (click one to open it), with **Commit** and **Push** under them. The agent's `git_fetch` does the same check. Only `https://github.com/` repos, and push and pull only go to a repo's GitHub `origin`. The agent's `git_push` asks you first, like `run`. The token reaches git as a header for github.com only, never a command line, a file or code you run, and a repo's own config can't make git run commands (hooks, fsmonitor, pagers and the like are forced off). Commits use your GitHub name and its private noreply address. Opening a pull request is the GitHub connector's job.

Common other names for arguments are accepted (`filename` or `file_path` for `path`, `old_string`/`new_string` for `old`/`new`, `offset`/`limit` for `start`/`lines`, `cwd` for `run`'s `path`, `path` for a git tool's `repo`), so a model that misremembers the schema doesn't lose a step to it.

**Switching it off.** `FC_DISABLE_DEVELOPER=1` (or `FC_DISABLE_BASH=1`) removes it entirely — the tools aren't offered, `/developer` and `/api/dev/*` answer 404, and the sidebar entry is gone. Self-hosted installs leave it unset.

---

## Prompt Caching

Every turn resends the system prompt, so it's the single biggest repeated cost in a conversation. Providers will serve a repeated *prefix* from cache at a large discount — but only if it's byte-identical each time.

FreeClaw's used not to be. The system message opened with a live timestamp, which meant every turn differed from byte 0 and **nothing could ever be cached**. The layout is now stable-part-first:

```
<instructions>                          ← fixed for the whole conversation, cacheable
context.md: as much as fits + header names ← snapshotted at reset, re-read after a correction
--- live context (refreshed every turn) ---
Current date/time, upcoming pings,      ← rewritten every turn
this conversation's saves, digest of
older messages
```

That alone is enough for providers that cache automatically (OpenAI, DeepSeek, Groq, Cerebras, xAI) — they need no request-side opt-in, just a stable prefix. On OpenAI's own API FreeClaw also sends a per-agent `prompt_cache_key` (so an agent's requests land where its cache is) and, for `gpt-6*` models, 24-hour cache retention, and spaces a turn's steps a moment apart so each one finds the last one's cache written. With Jev, a conversation's tool list is decided on its first message and only grows, since a tool appearing or vanishing would throw the cached prefix away.

Anthropic, Gemini and Qwen models instead need an explicit breakpoint, so FreeClaw marks the boundary above with `cache_control: ephemeral` when the model id looks like one of those. There's nothing to configure: the models that need it are the ones whose names say so, and an endpoint that objects is handled by the same retry that covers token counts (see below). A provider behind an opaque model id just misses out.

Whether it's working is visible in the token counts below — cache reads are reported alongside them, for any provider that reports usage at all.

---

## Video Calls

The camera button in the chat's header opens **/call**: the eagle fills the screen and acts out the call — listening, thinking, each tool it runs, and talking with its beak moving to its voice. Your browser turns what you say into text (Chrome, Edge or Safari); each sentence of the reply is spoken by OpenAI's `gpt-4o-mini-tts` on your OpenAI key (about 1.5¢ a minute of speech), streamed as it's made. Talk over it to cut in. Without an OpenAI provider the call uses your browser's own voice.

On a call, "what is this?" works: the agent can take a picture with your camera (`take_picture`) — only on a call, and the picture isn't saved. Pick the voice (Cedar or Marin) and whether your camera starts on in **Settings → Video calls**.

---

## Token Counts

FreeClaw asks every provider for the exact token usage of each request and shows you what comes back. Where a provider reports nothing, it falls back to a length-based estimate — and says which you're looking at:

| Display | Meaning |
|---|---|
| `2,041 tokens` (accent colour) | Exact, from the provider |
| `~362 tokens` (grey, leading `~`) | Estimated from message length |

Hover the counter for the breakdown: tokens sent, tokens received, how many came from cache, and how many requests the turn took. The CLI prints the same on its per-turn summary line:

```
2 requests · 1.4s · groq · 3,224 in / 118 out (1,024 cached)
```

**The headline number is the last request's prompt size** — what the model actually read, which is deliberately *not* the size of your whole conversation: history windowing sends only a slice. Counts are written to `logs/freeclaw.log` and ride along with the saved conversation, so they survive a reload.

Expect the exact number to disagree with the estimate: the estimate walks the saved conversation, so it counts the **whole history** rather than the windowed slice, and it can't see the **tool definitions**, which aren't part of the conversation but are resent with every request.

### How it gets the numbers

A streamed response carries no usage block unless the request asks for it, via `stream_options: {"include_usage": true}` — and not every OpenAI-compatible endpoint accepts that field. Same story for the `cache_control` breakpoint above. Since this is a fallback chain where one rejected request would cost you a provider, both are sent optimistically and share one safety net: if a provider `400`s with them attached, FreeClaw retries the identical call without them and stops sending them to that provider. An endpoint that supports neither costs one wasted request, ever — nothing to configure, and no working call lost to a field you didn't know about. The verdict resets when you edit the provider list, so reusing a name for a different endpoint doesn't inherit the old one's quirk.

---

## OpenAI-Compatible API (Optional)

FreeClaw speaks the OpenAI chat format on the same port as the web UI, so any OpenAI-compatible client can talk to your agent. Toggle it with the **API** chip on the homepage, or with `/startapi` / `/stopapi` in chat. Authenticate with your FreeClaw password as the Bearer token.

Two things work differently from a plain completions endpoint, both on purpose:

**`model` picks the FreeClaw user, not a model.** Which LLM answers is FreeClaw's business (Settings → Providers). What you're choosing is *whose* memory, conversation and approval rules the turn runs against. `GET /v1/models` returns your users, so an off-the-shelf client's model dropdown becomes a user picker for free.

**History lives on the server.** Send one message; FreeClaw supplies everything before it from that user's stored conversation and appends the turn to it. Clients that resend the whole transcript every call still work — only the last user message is acted on, the rest is ignored rather than duplicated.

```bash
curl http://localhost:6767/v1/chat/completions \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer YOUR_FC_PASSWORD" \
  -d '{"model": "Elliot", "messages": [{"role": "user", "content": "what did I say my cat was called?"}]}'
```

```python
from openai import OpenAI
client = OpenAI(base_url="http://localhost:6767/v1", api_key="YOUR_FC_PASSWORD")
client.chat.completions.create(model="Elliot", messages=[{"role": "user", "content": "Hello!"}])
```

It's a full agent turn, not a raw model call: tools run, the web search fires, memory is read and written, and the reply comes back after all of it. **It's the same thread the chat page shows** — send a message here and it's there when you open the browser, and vice versa.

Streaming (`"stream": true`) is supported and emits assistant text only; tool calls run transparently. The `usage` block carries the providers' own token counts for the whole turn, including any tool round-trips (see [Token Counts](#token-counts)).

`temperature` and `max_tokens` from the request are ignored — the intent classifier sets those per turn, which is the point of the thing.

> **Bash on an API turn:** there's nobody to answer an approval prompt, so a command runs only if it matches a saved always-allow rule for that user. Anything else is refused and the model is told, rather than the request hanging. See [Bash Approvals](#bash-approvals).

> **Changed in this version.** The endpoint used to be stateless, forwarding your `messages` array straight to the provider chain with `model` naming an LLM. Callers passing a model id (`openai/gpt-oss-120b`) now get a `404` listing the valid users.

---

## Configuration

Settings live in a `.env` file in the project root, created for you during install:

| Variable | Required | Purpose |
|---|---|---|
| `FC_PASSWORD` | Yes | Password for the web UI login screen |
| `SECRET_KEY` | Yes | Flask session secret (auto-generated at install time) |
| `PROVIDER_NAMES` / `PROVIDER_URLS` / `PROVIDER_KEYS` / `PROVIDER_MODELS` / `PROVIDER_ENABLED` | Yes | Your LLM provider(s) — managed entirely from **Settings → Providers**; the agent has nothing to call until at least one exists here |
| `JEV_API_KEY` | No | Turns on Jev routing — set it in **Settings → Jev**. Blank means the local classifier routes every message |
| `FC_TURN_STEP_LIMIT` | No | The most tool steps one message may take before the agent has to stop, say what's done and what's left, and offer to carry on. Default 150; `0` turns the limit off |
| `FC_BROWSER_WORDS` | No | How many characters of a page's visible text the browser tools send along with its screenshot. Default 2500 |
| `FC_LAST_LOOK` | No | `0` turns off the last look: before a reply that hands something over (an answer, a file, a page, a message...) goes out, the agent's own model is asked afresh to hold it against what was asked and what it came from; what it finds is fixed first. One or two small requests a turn. Read from the process environment |
| `FC_ONE_AT_A_TIME` | No | `0` turns off taking a broad request apart. With a Jev key, a message that gives an aim and not what to look for ("find where I'm losing money", "what's wrong with these books?") is answered in parts: the agent opens what it was given, the separate questions are written down from that, each is worked out on its own, and one answer is put together from them all. More steps and a few minutes on such a message; any other goes as usual. Read from the process environment |
| `FC_ADVISOR` / `FC_ADVISOR_MODEL` | No | `1` turns on the advisor: a second, stronger model that checks the agent's work only when something looks off (a loop, failures piling up, a reply Jev flags), gives one piece of advice a turn, and once a day reviews a memory file that changed. It only reads; the agent does the fixing. `FC_ADVISOR_MODEL` names its model (blank: each provider's own). Read from the process environment |
| `VISION_PROVIDER` | No | Name of the configured provider (from **Settings → Providers**) used to describe uploaded images — pick it in **Settings → Vision Model** |
| `MCP_NAMES` / `MCP_URLS` / `MCP_TOKENS` / `MCP_ENABLED` / `MCP_TRANSPORTS` / `MCP_COMMANDS` | No | Connected MCP servers — managed from **Settings → MCP Servers**. `MCP_TRANSPORTS` is `http` or `stdio` per entry (missing = `http`); `MCP_COMMANDS` holds the command line for stdio ones. `MCP_ENABLED` is the default a user inherits until they switch a server on or off for themselves |
| `CUSTOM_DOMAIN` | No | Overrides the auto-detected local IP for file/page links the agent returns. Set it from **Settings → Custom Domain** if you reach FreeClaw through a name rather than an address |
| `COMPOSIO_API_KEY` | No | Turns on **App Store → Connected apps** — set it there or in Quick setup |
| `FC_PREMIUM_MODEL` / `FC_PREMIUM_LABEL` / `FC_PREMIUM_PROVIDER` | No | The Terra button: its model (blank: no button), what it's called, and which provider switches to it — **Settings → Terra button** |
| `FC_THEME` / `FC_EAGLE` / `FC_WORDMARK` | No | The look — `talon` (default), `christmas`, `halloween`, `thanksgiving` or `classic`; the 3D eagle on or off; the name on screen — **Settings → Theme** |
| `FC_TOOL_UNIVERSE` | No | `off` sends every MCP server's tools on every turn instead of deciding a chat's on its first message |
| `FC_SAFE_COMMANDS` | No | `off` makes read-only commands ask for approval like any other |
| `FC_VIDEOS` / `FC_VIDEO_SANDBOX` / `FC_TRANSCRIBE_MODEL` | No | `watch_video` off; skip bubblewrap; the transcription model (default `gpt-4o-mini-transcribe`) |
| `FC_VOICE` / `FC_VOICE_MODEL` / `FC_VOICE_DEFAULT` | No | Video calls' AI voice off (the browser's own is used); its model (default `gpt-4o-mini-tts`); `cedar` or `marin` |
| `FC_IMAGES` | No | `off` removes `generate_image` |
| `FC_ANTHROPIC_FALLBACKS` | No | `""` stops the Claude provider asking Anthropic to retry a refused request on another model |
| `FC_DISABLE_DEVELOPER` | No | `1` switches the [Developer app](#developer-app) off entirely: no sidebar entry, no routes, no coding tools for the agent. Also off whenever `FC_DISABLE_BASH` is set. Read from the process environment, so set it where FreeClaw is started |
| `FC_DEBUG` | No | `0` turns off Werkzeug's reloader and interactive debugger. Defaults to on when you run `python -m Flask.main` yourself; every supervisor sets it to `0`, because the reloader forks a second process and would leave the supervisor watching the wrong one |
| `FC_TELEMETRY` | No | `1` sends the one-off anonymous install ping described under [Telemetry](#telemetry). Off unless you opted in during install |
| `FC_INSTALL_ID` | No | Random UUID written here after that ping is sent, so it's only ever sent once. Delete the line to reset |

---

## Telemetry

**Off by default.** The installer asks once (and never asks on Windows, where it simply stays off), the default answer is no, and if you say no nothing is ever sent.

If you say yes, FreeClaw sends **one** HTTP request, the first time it starts, containing exactly four fields:

```json
{
  "install_id": "f81d4fae-7dec-11d0-a765-00a0c91e6bf6",
  "version": "0.1.0",
  "os": "darwin",
  "install_method": "native"
}
```

That's the entire payload. Not sent, ever: your messages, prompts, provider names, URLs, API keys, file contents, file paths, hostname, or username. The receiving end ([`telemetry/`](telemetry/)) stores those four fields and a timestamp — its schema has no column for anything else — and does not log IP addresses.

It exists to answer one question: how many people actually installed this. That's it.

- **Sent once**, not on a schedule. After a successful send the `install_id` is written to your `.env` as `FC_INSTALL_ID` and never sent again.
- **Turn it off** any time in **Settings → Anonymous Install Ping**, or set `FC_TELEMETRY=0` in `.env`.
- **Turn it on** later the same way, if you didn't at install time.
- **Read the code** — it's ~100 lines in [`src/telemetry.py`](src/telemetry.py), and the log line it writes shows you the exact payload it sent.

If the endpoint is unreachable the failure is swallowed silently and start-up is unaffected — the ping runs on a background thread with a 5-second timeout, and no `install_id` is saved, so it simply tries again next time.

---

## Updating

**Settings → Update FreeClaw** does it from the browser on every platform. On
Linux and macOS it runs the updater that ships inside the install (`update.sh`
/ `update-mac.sh`), streams the output onto the page, and restarts the server
afterwards; on Windows it hands off to the notification-area app, which fetches
`install.ps1` again, because there the files being replaced are open in the
process doing the replacing. A failed update changes nothing — the server is
only restarted after the script finishes cleanly, so you keep the version that
was working.

The button is absent only on an install that is not a git checkout and has no
updater to run — FreeClaw unpacked from a tarball, say. Update that the way you
installed it.

From the command line instead, in your FreeClaw install directory — on Linux:

```bash
./update.sh
```

On macOS:

```bash
~/.freeclaw/update-mac.sh
```

Both pull the latest `src/`, `models/`, `Flask/templates/` and `Flask/main.py`
from `origin/main`, sync dependencies, and leave your `Flask/static/` data
(context, uploads, generated pages) and `.env` untouched. Re-running the
installer does the same thing and is equally safe.

One macOS-only wrinkle: a change to the menu bar app itself (`mac/tray.py`)
only takes effect the next time it starts, since it is the one process an
update can't replace underneath itself. The updater says so when that
happens — quit FreeClaw from the menu bar and open it again.

`./update.sh --no-service` is the same update without touching
`FreeClaw.service` — what the Settings button uses, since it is running inside
the very service the script would otherwise stop. The caller restarts FreeClaw
afterwards.

---

## Debugging

Every unexpected failure — a provider erroring out, a tool crashing, an MCP server going unreachable, an unhandled exception in a route — gets logged with its full traceback to `logs/freeclaw.log` at the repo root, rotated at 5MB (5 backups kept). This is separate from what you see in the chat UI or API response, which stays short on purpose; the log file is where the real cause lives.

```bash
tail -f logs/freeclaw.log
```

Warnings and errors are also mirrored to the console. On Linux that means `journalctl -u FreeClaw.service -f`. On macOS and Windows the supervisor captures them instead: `logs/server-console.log` beside `logs/freeclaw.log`, plus `logs/tray.log` for the supervisor's own account of what it started, restarted, or gave up on. The menu bar's **Open logs folder** item goes straight there.

`logs/` is never served by the app (unlike `Flask/static/`), so it's safe to keep tracebacks there even though they can include file paths and request shapes.

---

## Cost Philosophy

FreeClaw is built around one principle: **use the cheapest model that can do the job.**

- Greetings, small talk, and personal questions → a trimmed toolset and a short verbatim window
- Search, coding, logic, and everything else → tools included, context trimmed to a handful of recent messages
- Long-term facts → saved once to `context.md` under a header, sent from the cached part of the prompt, and reduced to header names only once memory outgrows its budget
- Older conversation → plain text with tool traffic stripped, then a one-line digest, then a free keyword search (`search_history`) rather than a summarising model call
- A free, no-LLM scraping pipeline does the heavy lifting for search instead of spending a model call on it
- The part of the prompt that never changes sits where a provider can cache it, so the repeated prefix is discounted instead of paid for in full every turn ([Prompt Caching](#prompt-caching))

This keeps API costs near zero for everyday use.

---

## License

MIT — do whatever you want with it.