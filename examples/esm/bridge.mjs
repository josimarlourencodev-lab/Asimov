// Ponte externa: importa um plugin ESM do OpenClaw e expoe register(api) via JSON-RPC.
import { createInterface } from "node:readline";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const pluginPath = process.argv[2];
if (!pluginPath) {
  throw new Error("informe o caminho do plugin ESM");
}

const tools = new Map();
const hooks = new Map();
const providers = new Map();
const channels = new Map();
const config = JSON.parse(process.env.ASIMOV_PLUGIN_CONFIG || "{}");

function addNamed(map, item, kind, executeKey) {
  const entry = typeof item === "string" ? { name: item } : item;
  if (!entry || typeof entry.name !== "string") {
    throw new Error(`${kind} exige name`);
  }
  if (executeKey && typeof entry[executeKey] !== "function") {
    throw new Error(`${kind} ${entry.name} exige ${executeKey}`);
  }
  map.set(entry.name, entry);
}

const api = {
  config,
  registerTool(tool, handler) {
    const item = typeof tool === "string" ? { name: tool, execute: handler } : tool;
    if (!item || typeof item.name !== "string" || typeof item.execute !== "function") {
      throw new Error("registerTool exige name e execute");
    }
    tools.set(item.name, {
      name: item.name,
      description: item.description || "",
      parameters: item.parameters || item.inputSchema || { type: "object" },
      execute: item.execute,
    });
  },
  registerHook(hook, handler) {
    const item = typeof hook === "string" ? { name: hook, handle: handler } : hook;
    addNamed(hooks, item, "registerHook", "handle");
  },
  registerProvider(provider, handler) {
    const item = typeof provider === "string" ? { name: provider, call: handler } : provider;
    addNamed(providers, item, "registerProvider", "call");
  },
  registerChannel(channel, handler) {
    const item = typeof channel === "string" ? { name: channel, send: handler } : channel;
    addNamed(channels, item, "registerChannel", "send");
  },
  on(name, handler) {
    this.registerHook({ name, handle: handler });
  },
  log(...args) {
    console.error(...args);
  },
};

const module = await import(pathToFileURL(resolve(pluginPath)).href);
const register = module.register || module.default;
if (typeof register !== "function") {
  throw new Error("plugin ESM precisa exportar register(api)");
}
await register(api);

function send(message) {
  process.stdout.write(JSON.stringify(message) + "\n");
}

function sendError(id, message) {
  send({ jsonrpc: "2.0", id, error: { code: -32601, message } });
}

function toolResult(output) {
  if (output && typeof output === "object" && "content" in output) return output;
  return {
    content: [{ type: "text", text: typeof output === "string" ? output : JSON.stringify(output) }],
    isError: false,
  };
}

const lines = createInterface({ input: process.stdin, crlfDelay: Infinity });
for await (const line of lines) {
  if (!line.trim()) continue;
  let msg;
  try {
    msg = JSON.parse(line);
  } catch {
    continue;
  }
  if (!("method" in msg) || !("id" in msg)) continue;

  try {
    if (msg.method === "tools/list") {
      const listed = [...tools.values()].map(({ execute, ...descriptor }) => descriptor);
      send({ jsonrpc: "2.0", id: msg.id, result: { tools: listed } });
      continue;
    }
    if (msg.method === "tools/call") {
      const tool = tools.get(msg.params?.name);
      if (!tool) { sendError(msg.id, `tool nao encontrada: ${msg.params?.name}`); continue; }
      const output = await tool.execute(msg.params?.arguments || {});
      send({ jsonrpc: "2.0", id: msg.id, result: toolResult(output) });
      continue;
    }
    if (msg.method === "hooks/list") {
      send({ jsonrpc: "2.0", id: msg.id, result: { hooks: [...hooks.keys()] } });
      continue;
    }
    if (msg.method === "hooks/call") {
      const hook = hooks.get(msg.params?.name);
      if (!hook) { sendError(msg.id, `hook nao encontrado: ${msg.params?.name}`); continue; }
      const result = await hook.handle(msg.params?.payload || {}, api);
      send({ jsonrpc: "2.0", id: msg.id, result: result ?? {} });
      continue;
    }
    if (msg.method === "providers/list") {
      send({ jsonrpc: "2.0", id: msg.id, result: { providers: [...providers.keys()] } });
      continue;
    }
    if (msg.method === "providers/call") {
      const provider = providers.get(msg.params?.name);
      if (!provider) { sendError(msg.id, `provider nao encontrado: ${msg.params?.name}`); continue; }
      const result = await provider.call(msg.params?.payload || {}, api);
      send({ jsonrpc: "2.0", id: msg.id, result: result ?? {} });
      continue;
    }
    if (msg.method === "channels/list") {
      send({ jsonrpc: "2.0", id: msg.id, result: { channels: [...channels.keys()] } });
      continue;
    }
    if (msg.method === "channels/send") {
      const channel = channels.get(msg.params?.name);
      if (!channel) { sendError(msg.id, `canal nao encontrado: ${msg.params?.name}`); continue; }
      const result = await channel.send(msg.params?.message || {}, api);
      send({ jsonrpc: "2.0", id: msg.id, result: result ?? { ok: true } });
      continue;
    }
    if (msg.method === "initialize") {
      send({ jsonrpc: "2.0", id: msg.id, result: { protocolVersion: "2025-06-18", capabilities: { tools: {} } } });
      continue;
    }
    sendError(msg.id, `metodo nao suportado: ${msg.method}`);
  } catch (error) {
    send({
      jsonrpc: "2.0",
      id: msg.id,
      result: { content: [{ type: "text", text: String(error?.message || error) }], isError: true, error: String(error?.message || error) },
    });
  }
}
