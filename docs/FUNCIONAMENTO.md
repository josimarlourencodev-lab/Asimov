# Funcionamento

Este documento explica **como o sistema roda na prática**. Para detalhes de decisões, veja `ARQUITETURA.md`; para o contrato de rotas e mensagens, veja `PROTOCOLO.md`.

## 1. Visão em um minuto

```
   Cliente (curl, OpenBot, app)
            │
            │ HTTP /api/v1/run  ou  SSE /agui
            ▼
   ┌──────────────────────────────────────┐
   │ gateway (asimovbot/gateway.py)       │
   │  ├─ httpapi: rotas, auth, fila edge  │
   │  ├─ core: memória + skills + modelo  │
   │  └─ plugins: OpenClaw / MCP / Python │
   └──────────────────────────────────────┘
            │                       │
            │ HTTPS                 │ JSON-RPC por stdio
            ▼                       ▼
   ┌────────────────┐      ┌──────────────────────┐
   │ edge (Pi/VPS)  │      │ plugin_echo / MCP    │
   └────────────────┘      └──────────────────────┘
```

Tudo é Python usando somente a biblioteca padrão. O gateway é o centro; o edge é opcional e só aparece quando há tarefas locais para executar.

## 2. Peças e responsabilidades

| Pasta / arquivo | O que faz |
|---|---|
| `asimovbot/gateway.py` | Sobe o servidor WSGI, cria o núcleo, carrega plugins e trata encerramento |
| `asimovbot/edge.py` | Registra o nó, consulta tarefas e devolve resultados |
| `asimovbot/plugin_echo.py` | Plugin de exemplo que responde `tools/list` e `tools/call` |
| `asimovbot/httpapi/server.py` | Rotas, autenticação por token e fila de tarefas edge |
| `asimovbot/core/engine.py` | Loop `recall → modelo → tools → remember` |
| `asimovbot/core/memory.py` | Memória persistente em JSONL |
| `asimovbot/core/skills.py` | Aprendizado por repetição de sequências de tools |
| `asimovbot/core/model.py` | Cliente HTTP para API OpenAI-compatible |
| `asimovbot/plugins/` | Leitura de manifestos, policy, namespace MCP e transporte |
| `asimovbot/agui/agui.py` | Eventos SSE no formato AG-UI |
| `asimovbot/config.py` e `asimovbot/defaults.json` | Única fonte de valores padrão |

## 3. Configuração

Todos os padrões vivem em `asimovbot/defaults.json`, lidos por `config.load()`. A função começa com esses valores e aplica apenas as variáveis abaixo:

| Variável | Sobrescreve | Padrão |
|---|---|---|
| `LISTEN` | `listen` | `:8080` |
| `DATA_DIR` | `data_dir` | `./data` |
| `PLUGIN_DIR` | `plugin_dir` | `./plugins` |
| `GATEWAY_URL` | `gateway_url` | `http://127.0.0.1:8080` |
| `MODEL_BASE_URL` | `model.base_url` | `https://api.openai.com/v1` |
| `MODEL_API_KEY` | `model.api_key` | vazio |
| `MODEL_NAME` | `model.name` | `gpt-4o-mini` |
| `TOKEN` | `token` | vazio |
| `TLS_CERT_FILE` | `tls.cert_file` | vazio |
| `TLS_KEY_FILE` | `tls.key_file` | vazio |
| `TLS_CA_FILE` | `tls.ca_file` | vazio |
| `TLS_CLIENT_CERT_FILE` | `tls.client_cert_file` | vazio |
| `TLS_CLIENT_KEY_FILE` | `tls.client_key_file` | vazio |
| `NODE_ID` | `node_id` | `edge-1` |
| `MAX_STEPS` | `max_steps` | `6` |
| `POLL_MS` | `poll_ms` | `1000` |
| `EDGE_ALLOWLIST` | `edge_allowlist` | `uname,hostname,uptime` |

Outros valores — rotas, métodos JSON-RPC, timeouts, limites de aprendizado, prompt, policy e namespace MCP — são alterados no JSON. Isso evita que a mesma constante apareça em dois lugares.

```bash
cp .env.example .env
# edite .env com MODEL_API_KEY e, se quiser, TOKEN
```

> O arquivo `.env` é apenas referência: `config.load()` lê variáveis de ambiente, não o arquivo. Exporte-as ou use `docker compose`, que já carrega `env_file`.

## 4. Como subir

Requisito: **Python 3.11 ou superior**, sem `pip install` obrigatório.

### Local

```bash
export MODEL_API_KEY=sua-chave
python -m asimovbot.gateway
```

O gateway usa `wsgiref.simple_server` na porta definida por `LISTEN` (`:8080` por padrão).

### Docker

```bash
docker compose -f deploy/docker-compose.yml up --build
```

O serviço `edge` está no perfil `edge`:

```bash
docker compose -f deploy/docker-compose.yml --profile edge up
```

### Edge na Pi Zero 2 W

Copie o projeto para a Pi (Python 3.11+), instale apenas a biblioteca padrão e aponte `GATEWAY_URL` para o gateway:

```bash
GATEWAY_URL=https://seu-servidor:8080 python -m asimovbot.edge
```

Em produção, use TLS mútuo (seção 9): o gateway exige certificado do agente edge e o edge valida o certificado do gateway com a mesma CA.

## 5. Fluxo de uma pergunta

Suponha:

```bash
curl -X POST http://localhost:8080/api/v1/run \
  -H 'content-type: application/json' \
  -d '{"session_id":"ana","input":"olá"}'
```

1. **Autenticação.** Se `TOKEN` estiver definido, `httpapi` exige `Authorization: Bearer <token>` em toda rota.
2. **Normalização.** `session_id` vazio vira `session_default`; `max_steps` zero vira `max_steps` do JSON.
3. **Contexto.** `core.Engine` chama `Skills.context()` e `Memory.recall("olá", memory_limit)`. O texto entra no prompt do sistema usando `prompt.system`, `prompt.memory_prefix` e `prompt.skills_header`.
4. **Ferramentas.** `plugins.Manager.tools()` devolve os descritores já filtrados pela policy. Cada descritor vira `{type:"function", function:{name,description,parameters}}` para o modelo.
5. **Modelo.** `POST {model.base_url}{model.chat_path}` com `model`, `messages`, `tools` e `tool_choice`.
6. **Se o modelo pedir tools:** cada chamada é decodificada, executada via `plugins.Manager.call()`, e o texto do resultado volta em uma mensagem `role=tool` com o mesmo `tool_call_id`. O loop repete até o modelo responder sem tool calls ou atingir `max_steps`.
7. **Persistência.** A pergunta e a resposta final são gravadas em `memory.jsonl` com a sessão informada.
8. **Aprendizado.** A sequência de tools usadas é enviada a `Skills.record()`. Se a mesma sequência aparecer `repeat_threshold` vezes, uma skill `auto_...` é criada em `skills.json`.
9. **Resposta.** O JSON final volta com `session_id`, `output`, `steps`, `tools` e `skill`.

Exemplo de retorno:

```json
{
  "session_id": "ana",
  "output": "Olá! Como posso ajudar?",
  "steps": 0,
  "tools": [],
  "skill": ""
}
```

## 6. Memória, skills e aprendizado

### Memória

`data/memory.jsonl` guarda uma linha por lembrança:

```json
{"role":"user","text":"gatos e cachorros","session":"ana","ts":1797774564}
```

`Memory.recall()` transforma a consulta e o texto em palavras normalizadas (sem acentos, sem pontuação), pontua cada item pelas palavras em comum, ordena do maior para o menor e devolve no máximo `memory_limit` itens. Se a consulta não tiver palavras utilizáveis, todos os itens recebem pontuação 1 e os mais antigos aparecem primeiro.

Rotas: `POST /api/v1/memory/remember` e `GET /api/v1/memory/recall?q=...&limit=5`.

### Skills

Uma skill é um nome mais uma sequência de tools:

```json
{"name":"auto_echo_echo","steps":["echo","echo"],"uses":3}
```

- `min_steps`: sequências menores são ignoradas.
- `repeat_threshold`: número de repetições iguais para criar a skill.
- `auto_prefix`: prefixo do nome gerado automaticamente.
- `name_separator`: separador entre os passos no nome.
- `name_max_chars`: limite do nome.
- `context_limit`: quantas skills entram no prompt.
- `step_separator`: separador usado ao descrever os passos no prompt.

Também é possível criar uma skill na mão com `POST /api/v1/skills/create` e consultar os passos gravados com `POST /api/v1/skills/apply`.

> O aprendizado é por repetição observada, não treinamento de modelo. Não há Atropos RL.

## 7. Ferramentas e plugins

### Como um plugin é descoberto

1. O gateway percorre `plugin_dir` procurando `hybrid.plugin.json` e `openclaw.plugin.json`, deduplicando diretórios.
2. Se `hybrid.plugin.json` existir, ele é o descritor de execução e `manifest.apply_defaults()` preenche `id`, `kind` e o nome do manifesto OpenClaw quando faltam. Sem ele, `plugins/discovery.py` infere o descritor a partir do `openclaw.plugin.json` e dos arquivos do diretório: com `bridge.mjs` + arquivo ESM (`plugin.mjs`, `index.mjs`, `index.js`) usa `kind: "esm"` e `plugin.infer.esm_command`; com entrada Python (`adapter.py`, `plugin.py`, `main.py`, `server.py`) usa `kind: "mcp"` e o interpretador atual; sem arquivo de entrada, a carga falha com erro explícito. As listas e o comando ficam em `plugin.infer` em `defaults.json`.
3. Se `openclaw.plugin.json` existir, ele é lido como **control plane**: `id` e `configSchema` obrigatórios, ids em `plugin.reserved_ids` rejeitados. `plugins/json5.py` converte JSON5 completo (comentários, vírgula trailing, chaves sem aspas e Unicode, hexadecimais, `NaN`/`Infinity`, strings multilinha e escapes) antes da validação JSON; `plugins/configschema.py` valida o formato do schema e `plugins/controlplane.py` valida identidade, `contracts` (`tools`, `hooks`, `providers`, `channels`, `mcp` e outros) e `activation`. O resumo fica disponível em `GET /api/v1/plugins`, com `unsupported` listando capacidades declaradas que não são executadas.
4. `activation.onStartup` decide se o plugin sobe agora. Se o manifesto não tiver `activation`, o `hybrid.plugin.json` pode liberar com `"activation":{"onStartup":true}`.
5. `plugins/path.resolve_command()` resolve o comando: com `command` vazio usa `sys.executable` (o interpretador atual); caminhos relativos são procurados na pasta do plugin e no `PATH`. `plugins/path.resolve_args()` resolve arquivos relativos em `args` na pasta do plugin, preservando flags como `-m`.
6. `configschema.validate_config()` aplica os defaults do `configSchema` à `config` do `hybrid.plugin.json` e valida `required`, tipos, `enum`, `const`, `oneOf`/`anyOf`/`allOf`, `$ref` local, `items`, `pattern`, limites numéricos/de tamanho e `additionalProperties`; uma config inválida aborta a carga antes de iniciar o filho.
7. O adaptador é iniciado como processo filho com `PYTHONPATH` apontando para a raiz do projeto e a config validada em `ASIMOV_PLUGIN_CONFIG` (JSON, nome em `plugin.config_env_var`). O gateway conversa por JSON-RPC 2.0, uma linha por mensagem, em stdin/stdout. `RpcLine` usa `select` com prazo único por chamada (`timeouts.plugin_read_seconds` ou o `timeout` informado), limita linhas de entrada/saída a `rpc.max_line_bytes` e linhas de `stderr` a `rpc.max_stderr_line_bytes` (leitura em blocos de `rpc.read_chunk_bytes`), e mantém até `rpc.max_stderr_lines` linhas em `stderr_log` para diagnóstico.

### Wrapper de exemplo

`plugins/examples/echo/hybrid.plugin.json`:

```json
{
  "id": "echo-tool",
  "kind": "python",
  "manifest": "openclaw.plugin.json",
  "command": "",
  "args": ["-m", "asimovbot.plugin_echo"]
}
```

Com `command: ""`, o gateway executa `python -m asimovbot.plugin_echo`. O manifesto OpenClaw declara `"contracts":{"tools":["echo"]}`. Na carga, o gateway compara essa lista com o que o plugin responde em `tools/list`: as duas precisam bater exatamente.

### Metadata e policy

`toolMetadata` é preservado no descritor publicado:

```json
{
  "echo": {"replaySafe": true, "loading": "always"}
}
```

Antes de expor uma tool, `tool_policy` aplica:

1. `deny` — bloqueia sempre;
2. `optional_allow` — libera tools marcadas como `optional`;
3. `allow` — se não vazio, funciona como lista branca;
4. `contracts.tools` — só passa o que foi declarado.

O descritor usa `parameters` para o JSON Schema, como o SDK do OpenClaw. MCP continua enviando `inputSchema`; `protocol.schema()` normaliza os dois para o modelo.

### MCP

Para `kind: "mcp"`, a sequência é:

```
initialize → notifications/initialized → tools/list → tools/call
```

No `initialize`, a versão negociada precisa estar em `mcp.supported_protocol_versions` e `capabilities.tools` não pode ser `false`. O cliente anuncia `sampling` e guarda as `capabilities` do servidor para habilitar operações além de `tools`: `resources` (`resources/list`, `resources/read`, `resources/templates/list`, `resources/subscribe`, `resources/unsubscribe`), `prompts` (`prompts/list`, `prompts/get`), `logging` (`logging/setLevel`) e `completion` (`completion/complete`). Elas aparecem em `GET /api/v1/mcp` e são chamadas por `POST /api/v1/mcp/call` com `{"operation":"resources_read","params":{"uri":"..."}}`, com timeout `mcp.request_timeout_seconds`. `contracts.mcp` no manifesto OpenClaw pode restringir quais operações são expostas.

Notificações enviadas pelo servidor são registradas (até `rpc.max_notifications`); `ping` do servidor é respondido com `{}`, `sampling/createMessage` recebe uma resposta do cliente (com `maxTokens` limitado por `mcp.sampling_max_tokens_limit`) e demais requisições dele recebem `-32601`. `POST /api/v1/mcp/call` com `{"operation":"cancelled","params":{"requestId":1,"reason":"..."}}` envia `notifications/cancelled` ao servidor e marca a chamada ativa como cancelada. Um `tools/call` com `isError: true` é normalizado para `protocol.error_result()`, preservando o texto de erro ou usando `mcp.tool_error_message`.

As tools recebem o namespace `<servidor>__<tool>`. Caracteres fora de `A-Za-z0-9_-` viram `invalid_replacement`, o prefixo é cortado em `prefix_max_chars` e o nome completo em `name_max_chars`. Colisões recebem sufixo numérico.

No manifesto OpenClaw de um plugin MCP, `contracts.tools` e `toolMetadata` usam os nomes **originais** (`echo`), não os nomeados (`mcp-echo__echo`). A validação e os metadados são resolvidos antes do namespace; já `tool_policy.deny`/`allow` e o registro em `Manager` usam o nome exposto.

### Plugins ESM nativos (`register(api)`)

Com `kind: "esm"` no `hybrid.plugin.json`, o gateway executa o plugin ESM do OpenClaw como processo filho externo (por exemplo `node`) por meio de uma ponte JSON-RPC, mantendo o núcleo em Python. O exemplo `examples/esm/` inclui `bridge.mjs` (importa o plugin, chama `register(api)` e responde `tools/list` e `tools/call`), `plugin.mjs` e os dois manifestos:

```json
{
  "id": "echo-esm",
  "kind": "esm",
  "manifest": "openclaw.plugin.json",
  "command": "node",
  "args": ["bridge.mjs", "plugin.mjs"],
  "config": {"prefix": ""}
}
```

A ponte repassa `ASIMOV_PLUGIN_CONFIG` em `api.config`, converte `api.registerTool()` em tools listadas e devolve resultados no formato `{content: [...], isError}`. Também expõe `registerHook()`, `registerProvider()`, `registerChannel()` e `api.on()` pelos métodos `hooks/*`, `providers/*` e `channels/*`. `contracts` e `toolMetadata` continuam no `openclaw.plugin.json` e seguem as mesmas regras de validação e policy dos adaptadores Python.

## 8. AG-UI / OpenBot

`POST /agui` recebe `threadId`, `runId` e `messages`. O último `role=user` vira `input`; `threadId` vira a sessão. A resposta é um stream SSE:

```
event: RUN_STARTED
event: TEXT_MESSAGE_START
event: TEXT_MESSAGE_CONTENT   (repetido em pedaços de chunk_size)
event: TEXT_MESSAGE_END
event: RUN_FINISHED
```

Se o núcleo falhar, o gateway emite `RUN_ERROR` e depois `RUN_FINISHED`. Esse formato é a ponte com CopilotKit/OpenBot; ele não vem do OpenClaw.

## 9. Edge (Pi Zero 2 W ou VPS)

O agente edge roda um loop simples:

1. `POST /edge/register` com `node_id`.
2. `GET /edge/tasks?node=<node_id>` para pegar a próxima tarefa `pending` (resposta `{"task": ...}` ou `{"task": null}`).
3. Executa a ferramenta do campo `payload_json`:
   - `local.info` devolve hostname, OS e arquitetura;
   - `local.exec` executa o comando em `args.command`, desde que o primeiro token esteja em `edge_allowlist`.
4. `POST /edge/tasks/{id}/result` com `ok`, `output` e `error`.
5. Dorme `poll_ms` milissegundos e recomeça.

A fila (`tasks`, `results`, `nodes` e o contador de IDs) é persistida por `httpapi/edgequeue.py` em `data/edge_tasks.json` com escrita atômica. Ao reiniciar o gateway, tarefas `pending` continuam disponíveis e tarefas `running` interrompidas voltam para `pending` para não ficarem presas.

Exemplo de tarefa:

```bash
curl -X POST http://localhost:8080/edge/tasks \
  -H 'content-type: application/json' \
  -d '{"node_id":"edge-1","kind":"exec","payload_json":"{\"tool\":\"local.exec\",\"args\":{\"command\":\"uname -a\"}}"}'
```

O resultado pode ser consultado em `GET /api/v1/results/{id}`.

### TLS mútuo no edge

Sem variáveis `TLS_*`, gateway e edge conversam em HTTP plano (adequado para desenvolvimento local). Para exigir TLS mútuo, configure uma CA própria e um par de chaves para cada lado:

```bash
# CA
openssl req -x509 -newkey rsa:2048 -nodes -days 365 -keyout ca.key -out ca.crt -subj "/CN=Asimov CA"
# Gateway (com SAN do host usado em GATEWAY_URL)
openssl req -newkey rsa:2048 -nodes -keyout server.key -out server.csr -subj "/CN=seu-servidor"
printf "subjectAltName=DNS:seu-servidor,IP:127.0.0.1\n" > server.ext
openssl x509 -req -in server.csr -CA ca.crt -CAkey ca.key -CAcreateserial -out server.crt -days 365 -extfile server.ext
# Agente edge
openssl req -newkey rsa:2048 -nodes -keyout client.key -out client.csr -subj "/CN=edge-1"
openssl x509 -req -in client.csr -CA ca.crt -CAkey ca.key -CAcreateserial -out client.crt -days 365
```

No gateway, defina `TLS_CERT_FILE`, `TLS_KEY_FILE` e `TLS_CA_FILE`; `gateway.py` envolve o socket com `ssl.CERT_REQUIRED` via `tlsconfig.server_context()`. No edge, defina `GATEWAY_URL=https://...`, `TLS_CA_FILE`, `TLS_CLIENT_CERT_FILE` e `TLS_CLIENT_KEY_FILE`; `edge.py` usa `tlsconfig.client_context()` e verifica o hostname do certificado do servidor. Configuração parcial falha na inicialização com `ValueError` listando os campos ausentes.

## 10. Persistência

| Arquivo | Conteúdo | Criado por |
|---|---|---|
| `data/memory.jsonl` | Uma lembrança por linha | `core.Memory.remember` |
| `data/skills.json` | Skills com contador de uso | `core.Skills._save` |
| `data/edge_tasks.json` | Fila edge, resultados e nós registrados | `httpapi.EdgeQueue._save` |

Os nomes vêm de `data_files` em `defaults.json`. O diretório é criado no `gateway.py` antes de subir o servidor e também ao salvar arquivos.

## 11. Verificação

```bash
bash scripts/check.sh
```

Ou diretamente:

```bash
python -m unittest discover -s tests -v
```

Smoke test rápido, sem modelo configurado:

```bash
python -m asimovbot.gateway &
curl http://localhost:8080/healthz
curl http://localhost:8080/api/v1/tools
curl -X POST http://localhost:8080/api/v1/tools/call \
  -H 'content-type: application/json' \
  -d '{"name":"echo","arguments":{"input":"oi"}}'
```

## 12. Solução de problemas

| Sintoma | Causa provável | Ação |
|---|---|---|
| `plugin encerrou durante tools/list` | `command` ou `args` incorretos no `hybrid.plugin.json` (ou entrada inferida incompatível) | Confira se o comando funciona no mesmo ambiente; o `stderr` capturado aparece na mensagem de erro, no log do gateway e em `startup_errors` em `GET /api/v1/plugins`; declare `hybrid.plugin.json` para sobrescrever a inferência |
| `sem arquivo de entrada para inferir execução` | Diretório só com `openclaw.plugin.json`, sem `adapter.py`/`plugin.py`/`bridge.mjs` | Adicione o arquivo de entrada ou crie `hybrid.plugin.json` com `command` e `args` |
| `timeout durante tools/list` / `timeout durante tools/call` | Adaptador não respondeu dentro do prazo (`timeouts.plugin_read_seconds`), mesmo enviando notificações | Ajuste o timeout em `defaults.json` ou corrija o adaptador |
| `linha JSON-RPC longa demais` / `mensagem JSON-RPC longa demais` | Linha acima de `rpc.max_line_bytes` | Aumente o limite em `defaults.json` ou reduza o payload do adaptador |
| `arquivo não encontrado` ao iniciar o plugin | Caminho relativo fora da pasta do plugin | Use `command: ""` com `args: ["-m", "asimovbot.plugin_echo"]` ou informe o caminho completo |
| Plugin não sobe | `activation.onStartup` ausente/falso | Adicione `"activation":{"onStartup":true}` no manifesto |
| Tool não aparece em `/api/v1/tools` | Policy bloqueando ou nome não declarado | Ajuste `tool_policy` ou `contracts.tools` |
| `tool declarada sem implementação` | `contracts.tools` e `tools/list` divergem | Alinhe os dois lados |
| `tool não declarada no manifesto` | Plugin respondeu uma tool extra | Declare-a ou remova do runtime |
| `versão MCP não suportada` | Servidor respondeu versão fora de `mcp.supported_protocol_versions` | Atualize a lista em `defaults.json` ou o servidor |
| `capacidade MCP não anunciada` / `operação MCP desconhecida` | `contracts.mcp` declara operação sem `capabilities` ou nome inválido | Anuncie a capacidade no `initialize` ou corrija `contracts.mcp` |
| `operação MCP não encontrada` | Servidor não anunciou a capacidade da operação | Confira `GET /api/v1/mcp` e as `capabilities` do servidor |
| `config obrigatório ausente` / `propriedade não permitida` | `config` do `hybrid.plugin.json` diverge do `configSchema` | Ajuste `config` ou o schema do manifesto |
| `contracts.* deve ser uma lista de nomes` / `activation.onStartup deve ser booleano` | Declaração de control plane malformada | Corrija `contracts` ou `activation` no manifesto |
| Modelo falha com HTTP 401 | `MODEL_API_KEY` vazio/inválido | Configure a chave e confira `auth_scheme` |
| Resposta 401 em todas as rotas | `TOKEN` definido sem header | Envie `Authorization: Bearer <token>` |
| Edge não recebe tarefas | `GATEWAY_URL` errado ou `node_id` diferente | Confira as variáveis e `GET /edge/tasks?node=...` |
| `TLS mútuo no gateway/edge requer: ...` | Variáveis `TLS_*` incompletas | Informe certificado, chave e CA de ambos os lados conforme seção 9 |
| `GATEWAY_URL https requer TLS mútuo` | URL `https://` sem `TLS_*` | Configure `TLS_CA_FILE`, `TLS_CLIENT_CERT_FILE` e `TLS_CLIENT_KEY_FILE` no edge |
| Handshake TLS recusado no edge | Certificado do cliente ausente/não assinado pela CA ou SAN do gateway não confere | Confira as datas, a CA e o `subjectAltName` do certificado do gateway |
| Manifesto OpenClaw com sintaxe JSON5 inválida | Número, escape ou string malformada | Corrija o manifesto (JSON5 completo ou JSON válido) |

## 13. Limitações

- `asimovbot/plugins/json5.py` cobre JSON5 completo; `$ref` em `configSchema` é resolvido apenas no mesmo documento (referências externas e ciclos puros de `$ref` são rejeitados).
- Plugins ESM/TypeScript do OpenClaw rodam como processo filho externo (ex.: Node) via ponte JSON-RPC (`examples/esm/`); o núcleo continua Python puro. A ponte suporta `registerTool`, `registerHook`, `registerProvider`, `registerChannel` e `on()`.
- Hooks, providers e canais declarados são carregados e executados por JSON-RPC; capacidades fora de `plugin.supported_contracts` aparecem em `unsupported` em `/api/v1/plugins`.
- `Engine.run` usa um mutex: execuções são serializadas para manter memória e skills consistentes.
