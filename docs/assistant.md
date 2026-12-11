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

Each write goes through the same code as the page that does it, so a feeding
logged from a chat shifts the feed plan, counts the water and settles the alerts
exactly as the Fed-it form would. Nothing can be deleted or archived from a chat,
and what an assistant writes is marked **by assistant** on the timeline and the
bake sheet. Weights and temperatures come back in your display units.

There is also one prompt, **bake_coach**, which opens a chat about the bake in
hand with what it needs to know (for a rye: no folds, no poke test, and the day
it rests before cutting).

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
