# Arquitetura

## Visão geral

O `asimovbot` é escrito **somente em Python**, usando apenas a biblioteca padrão:

- `asimovbot/gateway.py` — servidor HTTP WSGI e ponto de entrada;
- `asimovbot/edge.py` — agente leve para Pi/VPS;
- `asimovbot/plugin_echo.py` — plugin de exemplo;
- `asimovbot/core/` — memória, skills e loop com o modelo;
- `asimovbot/plugins/` — supervisor de plugins;
- `asimovbot/config.py` e `asimovbot/defaults.json` — defaults compartilhados.

## Decisões

1. **Somente Python, sem dependências externas.** `http.server`, `urllib.request`, `json`, `subprocess`, `threading` e `unittest` cobrem tudo. Isso facilita rodar na Pi Zero 2 W e em containers mínimos.
2. **Um único lugar para defaults.** `asimovbot/defaults.json` é lido por `config.load()`. Nenhum módulo repete portas, rotas, métodos ou limites.
3. **Compatibilidade OpenClaw: control plane + adaptadores externos.** O clone usa plugins ESM carregados `in-process` e registrados via `register(api)`; não existe protocolo nativo de plugin por stdio. Aqui o `openclaw.plugin.json` é lido como *control plane* (identidade, `configSchema`, `contracts` — incluindo `tools`, `hooks`, `providers`, `channels` — `toolMetadata`, `activation`) e o `hybrid.plugin.json` diz como executar o adaptador Python, MCP ou a ponte ESM (`kind: "esm"`) como processo filho; quando ele não existe, `discovery.py` infere o descritor pelos arquivos do diretório (`plugin.infer` em `defaults.json`). `controlplane.py` valida e resume essas declarações; contratos declarados como suportados são carregados do runtime; capacidades fora de `plugin.supported_contracts` aparecem em `unsupported`.
4. **MCP mantém o transporte por stdio.** É o mesmo modelo do clone: `initialize` (com validação de `protocolVersion` e `capabilities`), notificação `notifications/initialized`, `tools/list` e `tools/call`. `RpcLine` também lida com notificações e `ping` iniciados pelo servidor e normaliza `isError`.
5. **AG-UI para o OpenBot.** O endpoint `/agui` emite eventos SSE com o resultado de `agent.run`. O clone não contém AG-UI/CopilotKit/OpenBot; essa integração é própria deste projeto.
6. **Edge por HTTP com fila persistente e TLS mútuo opcional.** O agente edge registra-se, consulta tarefas e devolve resultados; o mesmo gateway serve local ou na nuvem. `httpapi/edgequeue.py` persiste tarefas, resultados e nós em `data/edge_tasks.json` com escrita atômica e reenfileira tarefas `running` após reinício. Com as variáveis `TLS_*` definidas, `tlsconfig.py` configura `ssl.CERT_REQUIRED` no gateway e certificado de cliente no edge, ambos validando a mesma CA.

## Compatibilidade com o manifesto OpenClaw

`asimovbot/plugins/manifest.py` lê os campos que realmente importam:

- `id` e `configSchema` são obrigatórios; `configschema.py` valida a forma do schema (incluindo `oneOf`/`anyOf`/`allOf`, `$ref` local, `items`, `pattern`, limites numéricos e de tamanho, com profundidade máxima em `config_schema.max_depth`) e a `config` do `hybrid.plugin.json`, repassando o resultado ao processo filho em `plugin.config_env_var` (`ASIMOV_PLUGIN_CONFIG`);
- ids reservados pelo core são rejeitados (`plugin.reserved_ids`);
- `contracts.tools` define propriedade das tools; a lista do runtime precisa bater exatamente com ela, usando os nomes **originais** das tools (antes do namespace MCP);
- `toolMetadata` é aplicado por esses mesmos nomes originais e preserva `optional`, `sideEffecting`, `replaySafe`, `loading`, `workspaceAccess` e `policyOperations`, inclusive booleanos `false` explícitos (que não são sobrescritos pelos defaults);
- `tool_policy.deny` e `allow` filtram pelos nomes **expostos** (`<servidor>__<tool>` no MCP), que são os mesmos publicados em `/api/v1/tools`;
- `activation.onStartup` decide se o plugin sobe no startup; o omitido não sobe, a menos que o `hybrid.plugin.json` diga `onStartup: true`;
- o schema de entrada é publicado como `parameters`, nome usado pelo SDK do OpenClaw. MCP continua usando `inputSchema`, e `protocol.schema()` normaliza os dois.

Antes de expor uma tool, `asimovbot/plugins/policy.py` aplica `deny`, `allow`, `optional_allow` e a declaração do manifesto. `Manager` mantém registros separados de plugins e de tools, com `owner(nome)` para rastrear propriedade, e expõe o resumo de cada manifesto em `control_plane()` (rota `GET /api/v1/plugins`), incluindo `unsupported` para `hooks`, `providers`, `channels` e outros contratos não executados.

## Namespace MCP

Tools MCP recebem `<servidor>__<tool>`, com caracteres inválidos substituídos, prefixo limitado a 30 caracteres e nome completo a 64. Colisões ganham sufixo numérico. Os limites e o separador vêm de `mcp` em `defaults.json`.

## Fluxo de uma execução

1. Cliente chama `POST /api/v1/run` ou `POST /agui`.
2. `httpapi` valida a requisição e chama `core.Engine.run`.
3. O núcleo faz `Memory.recall` e lê o contexto de `Skills`.
4. O núcleo pede a lista de ferramentas ao supervisor de plugins.
5. O modelo é chamado. Se pedir tools, o núcleo executa cada uma e devolve o resultado ao modelo.
6. O texto final é salvo na memória.
7. A sequência de tools usadas é registrada; ao repetir `repeat_threshold` vezes, vira uma skill.

## Concorrência

`Engine` usa um `threading.Lock` em `run`. Isso serializa execuções e mantém memória e skills consistentes sem lógica complexa de concorrência. O servidor WSGI é multithread para aceitar requisições concurrentes.

## Persistência

| Arquivo | Conteúdo |
|---|---|
| `data/memory.jsonl` | Uma lembrança por linha |
| `data/skills.json` | Skills aprendidas, com contador de uso |

Os nomes dos arquivos vêm de `data_files` em `defaults.json`.

## Limitações conhecidas

- `asimovbot/plugins/json5.py` converte JSON5 completo (comentários `//` e `/* */`, vírgula trailing, chaves sem aspas e Unicode, aspas simples, números hexadecimais, `NaN`/`Infinity`, strings multilinha e escapes JSON5) para JSON antes da validação.
- Plugins nativos do OpenClaw (ESM/TypeScript) rodam como processo filho externo (ex.: Node) por meio da ponte JSON-RPC em `examples/esm/bridge.mjs`, que traduz `register(api)` para `tools/*`, `hooks/*`, `providers/*` e `channels/*`. O supervisor, o transporte e a policy continuam em Python puro.
- `hooks`, `providers` e `channels` declarados no manifesto são carregados por JSON-RPC (`hooks/list|call`, `providers/list|call`, `channels/list|send`). Hooks suportam `before_tool_call` (pode bloquear ou alterar payload) e `after_tool_call` (pode substituir resultado).

## Fora do MVP

Atropos RL, treino de modelo, sandbox gVisor, UI do OpenBot e autenticação enterprise.
