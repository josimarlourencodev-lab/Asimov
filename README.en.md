# asimovbot

> **Idioma / Language:** [Português](README.md) | **English**

A hybrid agent written **purely in Python** (standard library only, no external dependencies), bringing together three ecosystems:

- **OpenClaw** — `openclaw.plugin.json` manifest and `contracts.tools`;
- **Hermes Agent** — persistent memory, skills learned through repetition, and a self-learning loop (no Atropos RL);
- **CopilotKit/OpenBot** — integration via **AG-UI** (SSE), with **MCP** as an additional tool protocol.

Runs locally, on a VPS, or split across environments: gateway in the cloud and lightweight agent at the edge (Pi Zero 2 W) over HTTP.

## Components

| File / folder | Responsibility |
|---|---|
| `asimovbot/gateway.py` | HTTP API (WSGI), AG-UI, OpenClaw/MCP adapter, edge task queue |
| `asimovbot/edge.py` | Lightweight agent that registers, polls, and executes local tools |
| `asimovbot/plugin_echo.py` | Example Python plugin with an OpenClaw manifest |
| `asimovbot/core/` | Memory, skills, model, and the `recall → model → tools → remember` loop |
| `asimovbot/plugins/` | Manifest loading, policy, MCP namespace, and transport |
| `asimovbot/defaults.json` | Single source of default values |

### Flow

```
OpenBot / client
        | AG-UI (SSE)
        v
  [Python gateway :8080] ---- [OpenAI-compatible model]
        |
        +--> [Python core] --> memory + skills on disk
        |
        +--> [OpenClaw / MCP / Python plugins]
        ^
        | HTTP or mutual TLS (local or cloud)
  [Python edge agent]  (Pi Zero 2 W / VPS)
```

## Project conventions

- **No scattered hardcoded values.** All defaults live in `asimovbot/defaults.json`.
- **Easy-to-read code.** Short functions, clear names, and explicit logic.
- **Reuse.** JSON-RPC, tool results, and config are shared across gateway, plugins, and edge.

> **Compatibility studied in the local clone:** in OpenClaw, native plugins are ESM modules loaded `in-process` via `register(api)` — there is no stdio plugin protocol. What this project reuses is the **manifest** (`id`, `configSchema`, `contracts` — `tools`, `hooks`, `providers`, `channels` as control-plane declarations — `toolMetadata`, `activation`) and the MCP model; non-tool declarations appear in `unsupported` at `GET /api/v1/plugins` and are not executed. Python, MCP, and ESM bridge adapters (`kind: "esm"`, example in `examples/esm/`) talk to the gateway over JSON-RPC on stdio as external child processes — an extension of this project, not an OpenClaw contract. Declared hooks, providers, and channels can be loaded over the same transport. AG-UI/CopilotKit/OpenBot also do not exist in the clone; they are the integration layer defined here.

The example manifest `plugins/examples/echo/openclaw.plugin.json` follows this format: `id` and `configSchema` are required, `contracts.tools` lists the implemented names, and `activation.onStartup` is present. Manifests accept valid JSON and full JSON5 (comments, trailing commas, unquoted Unicode keys, hexadecimal numbers, `NaN`/`Infinity`, multiline strings, and single quotes); `configSchema` supports `oneOf`/`anyOf`/`allOf`, local `$ref`, `items`, `pattern`, and numeric limits. `hybrid.plugin.json` is optional: without it, the gateway infers the execution descriptor from the OpenClaw manifest and the directory files (`adapter.py`/`plugin.py`/`main.py`/`server.py` for MCP, or `bridge.mjs` plus an ESM entry); when present, it takes precedence.

## Getting started

```bash
cp .env.example .env
# edit MODEL_BASE_URL / MODEL_API_KEY / MODEL_NAME

export MODEL_API_KEY=...
python -m asimovbot.gateway
```

Try it:

```bash
curl http://localhost:8080/healthz
curl -X POST http://localhost:8080/api/v1/run \
  -H 'content-type: application/json' \
  -d '{"session_id":"local","input":"hello"}'
```

Docker:

```bash
docker compose -f deploy/docker-compose.yml up --build
```

Edge on Pi Zero 2 W:

```bash
# copy the project to the Pi and run it with GATEWAY_URL=https://your-server:8080
python -m asimovbot.edge
```

The edge queue is persisted to `data/edge_tasks.json` (`running` tasks return to `pending` on restart). In production, enable mutual TLS with `TLS_CERT_FILE`, `TLS_KEY_FILE`, and `TLS_CA_FILE` on the gateway, and `TLS_CA_FILE`, `TLS_CLIENT_CERT_FILE`, and `TLS_CLIENT_KEY_FILE` on the edge; see `docs/FUNCIONAMENTO.md` for the step-by-step.

Tests:

```bash
python -m unittest discover -s tests -v
```

Documentation:
- `AGENTS.md` — rules for agents working in this repository
- `MEMORY.md` — persistent decisions and context
- `docs/FUNCIONAMENTO.md` — practical guide, flows, and troubleshooting
- `docs/ARQUITETURA.md` — decisions and OpenClaw compatibility
- `docs/PROTOCOLO.md` — HTTP routes, JSON-RPC, policy, and AG-UI events
