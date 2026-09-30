# 🦅 FreeClaw

> **An AI agent that doesn't burn your money.**

FreeClaw is a cost-efficient, tool-using AI agent that runs on your own machine. It comes with a password-protected, dark-themed web UI you can chat with from any browser on your network. It remembers things about you, searches the web, runs bash commands, connects to external tools through MCP servers, reads images, and reads/writes files — and does it all while routing as much traffic as possible to small, cheap models.

---

## Installation

Install FreeClaw with a single command:

```bash
curl -fsSL https://freeclaw.eedeb.dev/install.sh | bash
```

The script will:
1. Clone the repo and set up a Python virtual environment with all dependencies
2. Ask you to set a **password** for the web UI (no API keys collected here)
3. Register FreeClaw as a systemd service (`FreeClaw.service`) so it starts automatically, plus a disabled-by-default API service (`FreeClawAPI.service`)
4. Point you to the web UI, where **Settings → Providers** is where you add your AI provider(s) — FreeClaw can't answer until at least one is configured
5. Print the local URL to open in your browser

---

## Using FreeClaw

Once installed, open the URL printed by the installer — something like `http://192.168.x.x:6767`. You'll be asked for the password you set during install, then dropped into the FreeClaw chat UI:

- Type a message and press **Enter** to send (Shift+Enter for a newline)
- Agent responses are rendered with full markdown — code blocks, lists, bold, links, etc.
- A live **token estimate** is shown in the top right so you can keep an eye on usage
- Use the **attach button** to upload a file — FreeClaw can read it back, including describing images in detail
- Hit **Reset** to clear the conversation and start fresh

### Chat commands

You can type these directly into the chat box:

| Command | What it does |
|---|---|
| `/reset` | Clears the conversation history |
| `/startapi` | Starts the FreeClaw REST API on port 8080 |
| `/stopapi` | Stops the REST API |

---

## Features

- **Smart intent classification** — a local `Classy` classifier reads your message and tags its intent (greeting, search, coding, logic, banter, etc.) before any API call is made
- **Adaptive turns** — the intent tag decides how much chat history is sent, the sampling temperature, and which tools are offered: small talk gets a short verbatim window and only memory and file tools, precision work runs colder with the full toolset. Scheduled pings skip the classifier and always get every tool
- **Two-tier context windowing** — the last few messages go in full, tool calls and results included; behind them, roughly the last ten exchanges go in as plain text with the tool traffic stripped (and long messages clipped), which is cheap. Anything older is summarised as a one-line-per-message digest, and `search_history` brings back exact wording from anywhere in the conversation — or from past conversations, which are archived on reset instead of deleted
- **Multi-provider fallback** — add any OpenAI-compatible endpoint from Settings → Providers (URL, API key, model); the agent tries them in the order you list them, falling through to the next if one fails or is rate-limited — including when a provider accepts the request and then drops the response stream before a single token arrives
- **Persistent memory, paged in when it outgrows the prompt** — the agent keeps durable facts about you in `context.md`, filed under `##` headers alongside your other files. The **About** and **Preferences** sections always go in full, and every other section is inlined too while it fits a ~6k-character budget; beyond that, sections are listed by name and entry count. `search_context` opens a section by name or finds entries by keyword, and `add_context` saves. A correction made with `edit_file` reaches the prompt on the very next turn
- **Web search & scraping** — queries DuckDuckGo for instant answers, news, and snippets, then scrapes and cleans the top non-JS-heavy result pages, all stitched into one capped, structured block of context for the model — no extra LLM call required
- **Bash execution** — can run shell commands on the host machine and return the output
- **File, page & image tools** — can create, read, edit (find/replace), delete, and list files in its sandboxed static folder; can publish a live HTML page at a public URL; can describe an uploaded image in detail using a vision model
- **Scheduled pings, one-off or recurring** — the agent can schedule a future action for itself with `add_ping`, writing it to `ping.md`, and remove one with `cancel_ping`; the upcoming ones are listed in its prompt every turn, so it always knows what's scheduled. A background thread delivers each as a turn with every tool available when its time comes (a late delivery says so), so the exchange is waiting the next time you open the chat. Times in the past are refused rather than fired immediately, and a delivery that fails is noted in the chat and retried once. Pass `repeat` as `hourly`, `daily`, or `weekly` and it reschedules itself on every fire. Nothing runs while nothing is due — there's no polling loop spending tokens on your behalf
- **MCP servers, remote or local** — connect external [Model Context Protocol](https://modelcontextprotocol.io) servers from **Settings → MCP Servers**, over HTTP *or* as a local process on stdio (which is how most published MCP servers ship). Their tools are merged into the agent's toolset automatically, no restart required
- **Password-protected UI** — the web chat sits behind a login screen so it's safe to expose on your local network
- **TTS-aware mode** — optional response formatting tuned for text-to-speech output (used automatically by the REST API)

---

## How It Works

```
Browser (chat UI, behind /login)
    │  POST /chat
    ▼
Flask server (Flask/main.py, port 6767)
    │
    ▼
Classy.classify()       ← local intent classifier using models/data.pth
    │                      picks the model + how much chat history to send
    ▼
Configured provider API call ← trimmed message history + tools
    │  (falls back to the next provider in Settings → Providers on failure)
    │
    ├── Tool call? ───► Execute tool (search, bash, file ops, MCP servers, vision…)
    │                       │
    │                       └──► Recursive agent() call with tool result
    │
    └── Text response? ──► Return to Flask → back to browser as JSON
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
│       ├── index.html         # Chat UI (dark theme, markdown rendering, token counter, file upload)
│       ├── login.html         # Password login screen
│       └── agent/             # HTML pages created by the agent's create_page tool
├── src/
│   ├── agent.py               # Core agent loop — intent classification, model routing, tool dispatch
│   ├── scraper.py             # DuckDuckGo search + page scraping + text cleaning
│   ├── api.py                 # Optional REST API (FastAPI/uvicorn, port 8080)
│   ├── mcp_client.py          # MCP client — connects to external MCP servers over HTTP
│   └── logging_setup.py       # Central logger — full tracebacks go to logs/freeclaw.log
├── models/
│   └── data.pth                # Classy intent classifier weights
├── logs/
│   └── freeclaw.log            # Created at first run; full error detail, see Debugging below
├── install.sh                  # One-line installer
├── update.sh                   # Pulls and applies the latest changes from GitHub
└── .env                         # API keys, password, MCP servers, and other config (created during install)
```

---

## MCP Servers

FreeClaw can connect to external [Model Context Protocol](https://modelcontextprotocol.io) (MCP) servers to gain new tools — think GitHub, web search, databases, or your own custom server.

Add one from the chat UI: click the **+ MCP** button in the header to open the servers sidebar, then enter the server's URL and (optionally) an auth token. FreeClaw connects over the Streamable HTTP transport, fetches the server's tools, and makes them available to the agent immediately — no restart required.

### App Store

The **App Store** icon on the desktop is the easier way in. It lists well-known servers (Composio, GitHub, Linear, Stripe, Supabase, Notion, Context7, Firecrawl and more) with their endpoint already filled in, where to get a key, and a link to each one's setup guide; the catalog lives in `src/mcp_catalog.py`. Its **Add custom server** tab takes any HTTP(S) or stdio server by hand. Only servers that can connect with a key are listed: FreeClaw can't complete an OAuth sign-in, so OAuth-only servers are left out.

Every installed server shows up on the desktop as an app, with its vendor's icon (or its first letter). Double-click one to switch it on or off for you; a switched-off app is greyed out, and an app glows while the agent is calling one of its tools. Deleting is done from the App Store's **Installed** tab.

The App Store can store two things Settings can't: a custom header for the key (Composio wants `x-consumer-api-key`), and environment variables handed to one stdio server only. Both go in `.env` under `MCP_EXTRAS`.

Connections are stored in your `.env` file as the parallel `MCP_NAMES`, `MCP_URLS`, and `MCP_TOKENS` lists, so you can also review or edit them by hand.

---

## REST API (Optional)

A separate REST API is available on port 8080 for integrating FreeClaw with other apps or scripts (it runs with TTS-aware formatting on by default). Start and stop it from the chat UI with `/startapi` and `/stopapi`, or manage it directly:

```bash
sudo systemctl start FreeClawAPI.service
sudo systemctl stop FreeClawAPI.service
```

**Endpoint:** `POST /chat`

```bash
curl -X POST http://localhost:8080/chat \
  -H "Content-Type: application/json" \
  -d '{"message": "What is the weather like today?"}'
```

Sending `{"message": "/reset"}` resets the agent's conversation state.

---

## Configuration

Settings live in a `.env` file in the project root, created for you during install:

| Variable | Required | Purpose |
|---|---|---|
| `FC_PASSWORD` | Yes | Password for the web UI login screen |
| `SECRET_KEY` | Yes | Flask session secret (auto-generated by the installer) |
| `PROVIDER_NAMES` / `PROVIDER_URLS` / `PROVIDER_KEYS` / `PROVIDER_MODELS` / `PROVIDER_ENABLED` | Yes | Your LLM provider(s) — managed entirely from **Settings → Providers**; the agent has nothing to call until at least one exists here |
| `NVIDIA_KEY` | No | NVIDIA NIM API key — only used to describe uploaded images. No Settings UI for this one; add it to `.env` by hand and restart |
| `MCP_NAMES` / `MCP_URLS` / `MCP_TOKENS` / `MCP_ENABLED` | No | Connected MCP servers — managed from **Settings → MCP Servers** |
| `CUSTOM_DOMAIN` | No | Overrides the auto-detected local IP for file/page links the agent returns |
| `FC_DISABLE_BASH` | No | `1` removes the shell tool entirely — not offered to the model, and refused if called anyway. For running FreeClaw on a machine its user doesn't own; unset on a normal install |
| `FC_DISABLE_STDIO_MCP` | No | `1` refuses to spawn local (stdio) MCP servers other than the ones FreeClaw ships. Goes with `FC_DISABLE_BASH` — a user-supplied command line is a shell by another name. HTTP MCP servers still work |

---

## Updating

From your FreeClaw install directory:

```bash
./update.sh
```

This pulls the latest `src/`, `Flask/templates/`, and `Flask/main.py` from `origin/main`, leaves your `Flask/static/` data (context, uploads, generated pages) untouched, syncs dependencies, and restarts the service.

---

## Debugging

Every unexpected failure — a provider erroring out, a tool crashing, an MCP server going unreachable, an unhandled exception in a route — gets logged with its full traceback to `logs/freeclaw.log` at the repo root, rotated at 5MB (5 backups kept). This is separate from what you see in the chat UI or API response, which stays short on purpose; the log file is where the real cause lives.

```bash
tail -f logs/freeclaw.log
```

Warnings and errors are also mirrored to the console, so they show up live under `journalctl -u FreeClaw.service -f` too if you're running as a systemd service. `logs/` is never served by the app (unlike `Flask/static/`), so it's safe to keep tracebacks there even though they can include file paths and request shapes.

---

## Cost Philosophy

FreeClaw is built around one principle: **use the cheapest model that can do the job.**

- Greetings, small talk, and personal questions → a trimmed toolset and a short verbatim window
- Search, coding, logic, and everything else → tools included, context trimmed to a handful of recent messages
- Long-term facts → saved once to `context.md` under a header, sent from the cached part of the prompt, and reduced to header names only once memory outgrows its budget
- Older conversation → plain text with tool traffic stripped, then a one-line digest, then a free keyword search (`search_history`) rather than a summarising model call
- A free, no-LLM scraping pipeline does the heavy lifting for search instead of spending a model call on it

This keeps API costs near zero for everyday use.

---

## License

MIT — do whatever you want with it.