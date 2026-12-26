# The AI assistant

Since 1.17.0 Zakvaska speaks the [Model Context Protocol](https://modelcontextprotocol.io)
(MCP), so Claude, or any other assistant that speaks it, can read the notebook and
log for you from a chat: "what's due?", "I just fed the rye jar 20/40/40",
"start the bulk", "plan a Borodinsky for Saturday morning".

Everything happens on your computer. The assistant's app talks to Zakvaska at
`http://127.0.0.1:<port>/mcp`; nothing in the notebook goes anywhere unless your
assistant sends it to its own model as part of the chat, as it does with anything
you tell it.

## Connecting one

**Settings → AI assistant** has everything below with your real port filled in,
and shows whether an assistant has connected.

- **Claude Desktop**: press **Add to Claude**. That downloads `zakvaska.mcpb`, a
  desktop extension; open it and Claude Desktop asks to install it. The same file
  is attached to each release. It is a small relay (`app/mcpb/server/bridge.js`)
  that Claude Desktop runs with its own Node; it passes each message to
  Zakvaska's `/mcp` and keeps nothing.
- **Claude Code**: run once:

  ```bash
  claude mcp add --transport http zakvaska http://127.0.0.1:8420/mcp
  ```

- **Cursor and VS Code**: the page shows the JSON for Cursor
  (`.cursor/mcp.json`) and VS Code (`.vscode/mcp.json`).
- **Gemini CLI**: `gemini mcp add --transport http --scope user zakvaska
  http://127.0.0.1:8420/mcp`, or `httpUrl` in `~/.gemini/settings.json`
  (a plain `url` there means the older SSE transport).
  [Its docs](https://geminicli.com/docs/tools/mcp-server/).
- **Codex** (the CLI, the IDE extension and the ChatGPT desktop app share one
  setting): `codex mcp add zakvaska --url http://127.0.0.1:8420/mcp`, or
  `[mcp_servers.zakvaska]` with `url` in `~/.codex/config.toml`.
  [Its docs](https://learn.chatgpt.com/docs/extend/mcp?surface=cli).
- **Windsurf, now Devin Desktop**: `devin mcp add -s user zakvaska
  http://127.0.0.1:8420/mcp`, or `url` with `"transport": "http"` in
  `~/.config/devin/mcp_config.json`. [Its docs](https://docs.devin.ai/desktop/cascade/mcp).
- **Zed**: `context_servers` → `zakvaska` → `url` in its `settings.json`, or
  Settings → AI → MCP Servers → Add Remote Server. [Its docs](https://zed.dev/docs/ai/mcp).
- **LM Studio** (0.3.17 or later): `mcpServers` → `zakvaska` → `url` in
  `mcp.json` (Program tab → Install → Edit mcp.json).
  [Its docs](https://lmstudio.ai/docs/app/mcp).
- **Any other** client that speaks MCP over HTTP ("streamable HTTP") on this
  computer takes the address.
- **ChatGPT, Gemini and Claude on the web**: not yet. A web app reaches its
  connectors from the internet over a public `https` address, and this
  notebook never leaves your computer.

Each of these connects straight to `/mcp` over HTTP; only Claude Desktop uses
the relay. With a token (below), the page's snippets carry the header for you.
The commands and files were checked against each app's own documentation on
2026-12-10; apps change, and the links on the page are the final word.

Zakvaska has to be running while you chat. Start a new chat after connecting:
one that was already open does not see the tools.

## What it can do

| Tool | Reads or writes | |
|---|---|---|
| `whats_happening` | reads | What is due and under way right now: start here |
| `list_jars`, `get_jar` | reads | Jars, their last feeds and readiness |
| `list_bakes`, `get_bake` | reads | Bakes and their steps |
| `get_brew` | reads | A brew of kvas: amounts, steps, checks and how it is doing |
| `get_cheese` | reads | A cheese or a kefir: milk, steps, checks, curd and yield, salt |
| `list_recipes`, `get_recipe` | reads | Recipes, scaled to a flour or dough weight |
| `plan_timing` | reads | A bake's times, worked out and not saved |
| `box_readings` | reads | The proofing box's temperatures and rise |
| `hints_for_step` | reads | The notebook's own tips for a step |
| `plan_bake` | writes | Write a bake plan down |
| `log_feeding` | writes | Log a feeding, as the Fed-it form does |
| `start_step`, `finish_step` | writes | Move a bake along |
| `answer_peak` | writes | Say whether the levain was at its peak |
| `replan_bake` | writes | Re-plan the rest of a bake from now |
| `add_note` | writes | A note on a jar or a bake step |
| `snooze_alert`, `dismiss_alert` | writes | Alerts |
| `edit_feeding` | writes | Correct a feed: time, amounts, flour, temperatures, notes |
| `edit_note` | writes | Correct a note on a jar |
| `edit_step` | writes | Correct when a bake step started or finished, or its notes |
| `edit_bake_result` | writes | Write or correct how a bake turned out, as its result form does |
| `edit_jar` | writes | Change a jar's details, as its Edit page does |
| `edit_recipe` | writes | Edit a recipe: a new version, as its Edit page makes |

Each write goes through the same code as the page that does it, so a feeding
logged from a chat shifts the feed plan, counts the water and settles the alerts
exactly as the Fed-it form would. Nothing can be deleted or archived from a chat,
and what an assistant writes is marked **by assistant** on the timeline and the
bake sheet. A correction changes only the fields it names, with the same
checks as the page's form: a feed or a note it corrected keeps how it was first
written and says **edited by assistant**, and a recipe edit is a new version,
with every earlier one kept. In the panel each correction is a line such as
"Changed feed 85 (Old Rye): flour type bread flour → whole rye" with an Undo. Weights and temperatures come back in your display units.

There is also one prompt, **bake_coach**, which opens a chat about the bake in
hand with what it needs to know (for a rye: no folds, no poke test, and the day
it rests before cutting).

## Use in Zakvaska: the assistant panel

Since 1.18.0 you can also chat with an assistant inside Zakvaska, with your own
account at a model provider. **Settings → AI assistant → Use in Zakvaska**:

1. Pick a provider and, if you want, a model (blank takes the default).
2. Paste an API key. The box is always empty afterwards; the page shows only
   the key's last four characters. **Forget the saved key** removes it.
3. Tick **Show the assistant in Zakvaska**, **Save**, then **Check it**, which
   sends one tiny request and says what came back, or what went wrong.

An **Ask** button then sits in the corner of the home page and of a bake's page.
It opens a drawer, above counter mode too, with one conversation for each bake
and one general one; **New conversation** puts the old one away (it is kept,
never deleted). Enter sends, Shift+Enter is a new line, Escape closes it.

The panel uses the same tools as an assistant connected through MCP. Each thing
it writes shows as a line ("Logged a feed for Old Rye at 19:32") with an
**Undo**, which takes back a feed (and the schedule it moved), a note on a jar,
or a bake step it started, finished, noted on or answered the peak for, as long
as nothing has been done on top of it since. Re-planning, snoozing and
dismissing show as lines without an Undo: the bake page and the banner put
those right in one tap.

| Provider | API | Default model | Others offered |
|---|---|---|---|
| Anthropic | Messages, `api.anthropic.com/v1/messages` | `claude-sonnet-5-5` | `claude-opus-5-5`, `claude-haiku-5-5` |
| OpenAI | Responses, `api.openai.com/v1/responses` | `gpt-6.2-sol` | `gpt-6.2-astra`, `gpt-6.1-terra`, `gpt-6-luna` |
| Google Gemini | `generateContent`, `generativelanguage.googleapis.com/v1beta` | `gemini-3.8-flash` | `gemini-4-hydrogen`, `gemini-3.6-flash`, `gemini-3.5-flash-lite` |
| OpenAI-compatible | Chat Completions at the address you give | (you name it) | OpenRouter `https://openrouter.ai/api/v1`, Ollama `http://localhost:11434/v1`, LM Studio `http://localhost:1234/v1` (no key) |

Any other model id can be typed. The ids come from each provider's own model
list ([Anthropic](https://platform.claude.com/docs/en/about-claude/models/overview),
[OpenAI](https://developers.openai.com/api/docs/models),
[Gemini](https://aistudio.google.com/docs/models.md)); a local model must support
tool calling for the panel to log anything.

What it costs: the provider bills your account for every request. A question
that needs a couple of lookups is two or three requests, each carrying the
conversation so far and the tools' descriptions (a few thousand tokens). The
settings card shows this month's requests and tokens.

What leaves this computer: while the panel is switched on, what you type and
what the notebook's tools answer for it go to the provider you picked, and
nothing else. Nothing is sent while it is off. The key is kept in the notebook's
settings on this computer and is never put in a backup export.

### Nudges

Tick **Add a line from the assistant to feed and bake alerts** on the same card
and a feed or a bake step gets one short line from the model, such as "Turn it
out onto a wet board now; back at 14:10 to shape." It is asked for about ten
minutes before the alert is due, on its own thread with a 20-second limit, so
it is ready when the alert fires; it then sits under the alert in the ntfy
push and appears in the panel (the bake's conversation, or the general one for
a jar). The alert itself never waits for it: if the line has not come, the
model failed, or the day's limit is used (20 by default, up to 200), the push
goes out as it always has. Supplies running low get no line.

The card shows this month's requests and tokens and, for the models whose
price is known, roughly what they cost so far and at this rate by the month's
end, at the provider's list prices. The bill itself is the provider's.

When something goes wrong the panel says what: the key was refused, too many
requests (wait a minute), the account is out of credit, the model or address is
unknown, or the server could not be reached.

## Who is let in

- Only this computer. The endpoint refuses any other address, any `Host` or
  `Origin` that is not this computer's, and a phone paired over Wi-Fi.
- With `ZAKVASKA_HOST=0.0.0.0` (or Docker) the whole notebook answers the
  network, so the endpoint wants an access token as well, from everyone. It is
  on **Settings → AI assistant**, already in the snippets there, and **Make a new
  token** shuts out every assistant that had the old one. For Claude Desktop,
  paste it into the extension's settings. It is never exported.

## For developers

- The tools: `app/services/assistant/tools.py` (one registry; each tool calls
  the services the routes use). The prompt: `prompts.py`. The protocol:
  `server.py`, on the official `mcp` SDK, low-level server, stateless, JSON
  answers; it answers both the 2025-11-25 handshake and 2026-07-28.
- The gate: `app/routes/mcp.py`. The extension: `bundle.py` builds it on
  request; `scripts/build_mcpb.py` writes it for a release.
- Try it by hand: `npx @modelcontextprotocol/inspector` and point it at
  `http://127.0.0.1:8420/mcp`, or validate the extension with
  `npx @anthropic-ai/mcpb validate manifest.json` inside the unzipped file.
