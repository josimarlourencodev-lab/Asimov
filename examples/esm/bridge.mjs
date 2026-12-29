// Ponte externa: importa um plugin ESM do OpenClaw e expoe register(api) via JSON-RPC.
import { createInterface } from "node:readline";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

const pluginPath = process.argv[2];
if (!pluginPath) {
  throw new Error("informe o caminho do plugin ESM");
}

const tools = new Map();
const config = JSON.parse(process.env.ASIMOV_PLUGIN_CONFIG || "{}");
const api = {
  config,
  registerTool(tool, handler) {
    const item = typeof tool === "string"
      ? { name: tool, execute: handler }
      : tool;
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

  if (msg.method === "tools/list") {
    const listed = [...tools.values()].map(({ execute, ...descriptor }) => descriptor);
    send({ jsonrpc: "2.0", id: msg.id, result: { tools: listed } });
    continue;
  }
  if (msg.method === "tools/call") {
    const name = msg.params?.name;
    const tool = tools.get(name);
    if (!tool) {
      sendError(msg.id, `tool nao encontrada: ${name}`);
      continue;
    }
    try {
      const output = await tool.execute(msg.params?.arguments || {});
      const result = output && typeof output === "object" && "content" in output
        ? output
        : {
            content: [{ type: "text", text: typeof output === "string" ? output : JSON.stringify(output) }],
            isError: false,
          };
      send({ jsonrpc: "2.0", id: msg.id, result });
    } catch (error) {
      send({
        jsonrpc: "2.0",
        id: msg.id,
        result: { content: [{ type: "text", text: String(error?.message || error) }], isError: true },
      });
    }
    continue;
  }
  if (msg.method === "initialize") {
    send({
      jsonrpc: "2.0",
      id: msg.id,
      result: { protocolVersion: "2025-06-18", capabilities: { tools: {} } },
    });
    continue;
  }
  sendError(msg.id, `metodo nao suportado: ${msg.method}`);
}
