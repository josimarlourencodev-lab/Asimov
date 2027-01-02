# Protocolo

## HTTP (gateway)

As rotas abaixo vêm de `routes` em `asimovbot/defaults.json`.

| Método | Rota | Uso |
|---|---|---|
| GET | `/healthz` | Health check e contagem de tools |
| POST | `/api/v1/run` | Executa `agent.run` |
| POST | `/api/v1/webhook` | Webhook para n8n/automação (`chatInput`/`sessionId` → `output`) |
| GET | `/api/v1/tools` | Lista ferramentas |
| POST | `/api/v1/tools/call` | Chama uma ferramenta |
| GET | `/api/v1/plugins` | Resumo de control plane dos plugins (`contracts`, `activation`, `unsupported`, `runtime`) e `startup_errors` com `stderr` capturado |
| POST | `/api/v1/hooks/call` | Executa um hook (`name`, `payload`) |
| GET | `/api/v1/providers` | Lista providers carregados |
| POST | `/api/v1/providers/call` | Chama um provider (`name`, `payload`) |
| GET | `/api/v1/channels` | Lista canais carregados |
| POST | `/api/v1/channels/send` | Envia mensagem por canal (`name`, `message`) |
| POST | `/api/v1/channels/inbound` | Recebe mensagem de canal, roda o agente e opcionalmente responde |
| GET | `/api/v1/mcp` | Lista operações MCP disponíveis (`operation`, `owner`) |
| POST | `/api/v1/mcp/call` | Executa uma operação MCP (`operation`, `params`) |
| POST | `/api/v1/memory/remember` | Salva lembrança |
| GET | `/api/v1/memory/recall?q=...&limit=5` | Busca lembranças |
| GET | `/api/v1/skills` | Lista skills |
| POST | `/api/v1/skills/create` | Cria skill manualmente |
| POST | `/api/v1/skills/apply` | Aplica uma skill |
| POST | `/agui` | SSE no formato AG-UI |
| POST | `/edge/register` | Registro do agente edge |
| GET | `/edge/tasks?node=...` | Próxima tarefa (`{"task": ...}` ou `{"task": null}`), marcada como `running` |
| POST | `/edge/tasks` | Enfileira tarefa |
| POST | `/edge/tasks/{id}/result` | Resultado da tarefa |
| GET | `/api/v1/results/{id}` | Consulta resultado |

Quando `TOKEN` está definido, todas as rotas exigem `Authorization: Bearer <token>`. O esquema vem de `model.auth_scheme`.

A fila edge é persistida em `data_files.edge_tasks` dentro de `data_dir` (escrita atômica); tarefas `running` voltam para `pending` ao reiniciar o gateway. Com `tls.*` configurado, o gateway usa `ssl.CERT_REQUIRED` e o edge apresenta certificado de cliente assinado pela mesma CA (`tlsconfig.py`); URLs `https://` sem TLS mútuo são rejeitadas pelo edge.

### Exemplo de run

```bash
curl -X POST http://localhost:8080/api/v1/run \
  -H 'content-type: application/json' \
  -d '{"session_id":"local","input":"olá"}'
```

Resposta:

```json
{
  "session_id": "local",
  "output": "Olá! Como posso ajudar?",
  "steps": 0,
  "tools": [],
  "skill": ""
}
```

## JSON-RPC sobre stdio (plugins)

Uma linha por mensagem. Os métodos vêm de `methods` em `defaults.json`.

```json
{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}
{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"echo","arguments":{"input":"oi"}}}
```

Resposta de `tools/call`:

```json
{
  "jsonrpc": "2.0",
  "id": 2,
  "result": {
    "content": [{"type": "text", "text": "oi"}],
    "isError": false
  }
}
```

Para MCP, o supervisor envia `initialize`, valida `protocolVersion` contra `mcp.supported_protocol_versions` e `capabilities`, envia a notificação `notifications/initialized`, e então usa `tools/list` e `tools/call`. Tools MCP são expostas como `<servidor>__<tool>`.

No `initialize`, o cliente anuncia `capabilities.sampling` e registra as `capabilities` devolvidas pelo servidor. Além de `tools`, o supervisor suporta as capacidades listadas em `mcp.supported_capabilities` (`resources`, `prompts`, `logging`, `completion`) e os métodos em `contracts.mcp.operations`: `resources/list`, `resources/read`, `resources/templates/list`, `resources/subscribe`, `resources/unsubscribe`, `prompts/list`, `prompts/get`, `logging/setLevel` e `completion/complete`. Cada operação é executada por `/api/v1/mcp/call` com timeout `mcp.request_timeout_seconds`, apenas se o servidor anunciou a capacidade correspondente.

Durante a conversa, notificações do servidor são registradas em `RpcLine.notifications` (limite `rpc.max_notifications`); requisições `ping` recebem `{}` e `sampling/createMessage` devolve uma resposta com `role`, `content`, `model`, `stopReason` e `maxTokens` (limitado por `mcp.sampling_max_tokens_limit`). Outros métodos iniciados pelo servidor recebem erro `-32601` (`rpc.method_not_found_code`). `notifications/cancelled` é enviada ao plugin por `/api/v1/mcp/call` com `{"operation":"cancelled","params":{"requestId":...,"reason":...}}`, marca a requisição ativa como cancelada e faz uma espera expirada devolver `null` em vez de `TimeoutError`. Se `tools/call` devolver `isError: true`, o texto de `content` é normalizado com `protocol.error_result()`; sem texto, usa `mcp.tool_error_message`.

### Formato do descritor de tool

O descritor publicado em `/api/v1/tools` usa `parameters` para o JSON Schema, como o SDK do OpenClaw. MCP continua enviando `inputSchema`; `protocol.schema()` normaliza os dois.

```json
{
  "name": "echo",
  "description": "Tool echo (OpenClaw)",
  "parameters": {"type": "object"},
  "replaySafe": true,
  "loading": "always"
}
```

Campos adicionais preservados de `toolMetadata`: `optional`, `sideEffecting`, `workspaceAccess` e `policyOperations`. Booleanos explícitos (`optional: false`, `replaySafe: false`, `sideEffecting: false`) são mantidos no descritor e têm precedência sobre `default_loading` e `default_replay_safe`.

### Policy

`tool_policy` em `defaults.json` controla a exposição:

- `deny` bloqueia sempre;
- `optional_allow` libera tools marcadas como `optional`;
- `allow`, quando não vazio, funciona como lista branca;
- `default_loading` e `default_replay_safe` definem metadados quando ausentes;
- `configSchema` valida `config` do `hybrid.plugin.json` (defaults, `required`, tipos, `enum`, `const`, `oneOf`/`anyOf`/`allOf`, `$ref` local, `items`, `pattern`, limites numéricos/de tamanho e `additionalProperties`, com profundidade limitada por `config_schema.max_depth`) e o JSON validado é enviado ao adaptador em `ASIMOV_PLUGIN_CONFIG` (`plugin.config_env_var`);
- tools declaradas em `contracts.tools` precisam existir no runtime, e o runtime não pode inventar tools não declaradas (comparação feita pelos nomes originais, antes do namespace MCP; `deny`/`allow` usam os nomes expostos).
- `contracts.hooks`, `contracts.providers` e `contracts.channels` seguem a mesma validação: se declarados, o runtime precisa listar os mesmos nomes (`hooks/list`, `providers/list`, `channels/list`).
- `contracts.mcp` pode declarar operações MCP (por exemplo `["resources_list", "prompts_get"]`); nomes desconhecidos ou capacidades não anunciadas pelo servidor abortam a carga. Sem declaração, todas as operações habilitadas pelas `capabilities` são registradas.
- `hybrid.plugin.json` aceita `kind`: `python`, `mcp` ou `esm` (ponte externa para `register(api)`); `args` relativos são resolvidos na pasta do plugin. Na ausência do descritor, `plugins/discovery.py` infere `kind`, `command` e `args` de `openclaw.plugin.json` + arquivos do diretório conforme `plugin.infer`.
- `RpcLine` aplica um prazo único de leitura por chamada (`timeouts.plugin_read_seconds` ou `timeout` explícito) via `select`, rejeita linhas acima de `rpc.max_line_bytes` (entrada e saída) e limita cada linha de `stderr` a `rpc.max_stderr_line_bytes`, registrando até `rpc.max_stderr_lines` linhas; os blocos de leitura usam `rpc.read_chunk_bytes`. Em falha de inicialização, `RpcLine.drain_stderr()` aguarda até `rpc.stderr_drain_seconds` pela drenagem, `Provider` anexa as linhas de `stderr` à exceção, `Manager.startup_errors` guarda o diagnóstico por plugin e `gateway.py` registra essas linhas no log.

## Eventos AG-UI

Sequência emitida em `/agui`:

```
RUN_STARTED
TEXT_MESSAGE_START
TEXT_MESSAGE_CONTENT  (repetido)
TEXT_MESSAGE_END
RUN_FINISHED
```

Em caso de erro: `RUN_ERROR` seguido de `RUN_FINISHED`.
