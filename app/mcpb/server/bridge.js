#!/usr/bin/env node
// Zakvaska for Claude Desktop: a stdio-to-HTTP relay, nothing more.
//
// Claude Desktop starts a desktop extension as a program and speaks MCP to it
// over stdin and stdout, one JSON-RPC message per line. Zakvaska already
// speaks MCP itself, over HTTP at http://127.0.0.1:<port>/mcp, so this passes
// each line to it and each answer back. It knows nothing about baking, keeps
// nothing, and needs no packages: Node's own fetch (Node 18 and later) is
// all, and Claude Desktop brings its own Node.
//
// Arguments: the port (default 8420), then an optional access token, for a
// notebook that answers the network (ZAKVASKA_HOST=0.0.0.0). The token may
// also come as ZAKVASKA_TOKEN in the environment.
"use strict";

const readline = require("node:readline");

// An extension setting left empty may arrive as its own placeholder text.
const given = (value) => (value && !value.startsWith("${") ? value.trim() : "");
const port = Number.parseInt(given(process.argv[2]) || process.env.ZAKVASKA_PORT || "8420", 10);
const host = process.env.ZAKVASKA_MCP_HOST || "127.0.0.1";
const token = given(process.argv[3]) || given(process.env.ZAKVASKA_TOKEN);
const url = `http://${host}:${Number.isFinite(port) ? port : 8420}/mcp`;
const VERSION_META = "io.modelcontextprotocol/protocolVersion";

// The protocol version the client and Zakvaska agreed on at initialize. The
// stateless HTTP transport wants it on every later request.
let negotiated = null;

function send(message) {
  process.stdout.write(JSON.stringify(message) + "\n");
}

function fail(id, message) {
  if (id === undefined || id === null) return; // a notification gets no answer
  send({ jsonrpc: "2.0", id, error: { code: -32000, message } });
}

function versionFor(message) {
  const meta = message && message.params && message.params._meta;
  if (meta && typeof meta[VERSION_META] === "string") return meta[VERSION_META];
  return negotiated;
}

function answersIn(text, type) {
  if (!text.trim()) return [];
  if (type.includes("text/event-stream")) {
    // An answer sent as server-sent events: each event's data is a message.
    const found = [];
    for (const block of text.split(/\r?\n\r?\n/)) {
      const data = block
        .split(/\r?\n/)
        .filter((line) => line.startsWith("data:"))
        .map((line) => line.slice(5).trimStart())
        .join("\n");
      if (data) found.push(JSON.parse(data));
    }
    return found;
  }
  const parsed = JSON.parse(text);
  return Array.isArray(parsed) ? parsed : [parsed];
}

async function relay(line) {
  let message;
  try {
    message = JSON.parse(line);
  } catch {
    send({ jsonrpc: "2.0", id: null, error: { code: -32700, message: "Parse error" } });
    return;
  }
  const headers = {
    "Content-Type": "application/json",
    Accept: "application/json, text/event-stream",
  };
  const version = message.method === "initialize" ? null : versionFor(message);
  if (version) headers["MCP-Protocol-Version"] = version;
  if (token) headers.Authorization = `Bearer ${token}`;

  let response;
  try {
    response = await fetch(url, { method: "POST", headers, body: JSON.stringify(message) });
  } catch {
    fail(
      message.id,
      `Zakvaska is not answering at ${url}. Open the Zakvaska app (or start its ` +
        "server), then try again. If it runs on another port, set that port in " +
        "this extension's settings.",
    );
    return;
  }
  const text = await response.text();
  if (response.status === 202 || (!text.trim() && response.ok)) return;
  let answers;
  try {
    answers = answersIn(text, response.headers.get("content-type") || "");
  } catch {
    fail(message.id, `Zakvaska answered ${response.status} with something that is not MCP.`);
    return;
  }
  for (const answer of answers) {
    if (
      message.method === "initialize" &&
      answer.result &&
      typeof answer.result.protocolVersion === "string"
    ) {
      negotiated = answer.result.protocolVersion;
    }
    // Zakvaska's own refusals (401, 403) come back as JSON-RPC errors with
    // no id; give them the id of the request they answer.
    if (answer.error && (answer.id === null || answer.id === undefined)) {
      answer.id = message.id;
      if (answer.id === undefined) continue;
    }
    send(answer);
  }
}

// One message at a time, in order: initialize has to be answered before the
// version it settles can go on the next request.
let queue = Promise.resolve();
const input = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
input.on("line", (line) => {
  if (!line.trim()) return;
  queue = queue.then(() => relay(line)).catch((error) => {
    process.stderr.write(`zakvaska bridge: ${error && error.stack ? error.stack : error}\n`);
  });
});
input.on("close", () => {
  queue.finally(() => process.exit(0));
});
