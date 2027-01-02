import json
import shutil
import tempfile
import unittest
from pathlib import Path

from asimovbot import config
from asimovbot.plugins.manager import Manager


MCP_ADAPTER = '''import json
import os
import sys

ping_ok = False
try:
    plugin_config = json.loads(os.environ.get("ASIMOV_PLUGIN_CONFIG", "{}"))
except ValueError:
    plugin_config = {}
prefix = plugin_config.get("prefix", "")

def send(message):
    sys.stdout.write(json.dumps(message) + "\\n")
    sys.stdout.flush()

for line in sys.stdin:
    try:
        msg = json.loads(line)
    except ValueError:
        continue
    if "method" not in msg:
        if msg.get("id") == 99:
            ping_ok = True
        continue
    method = msg.get("method")
    if "id" not in msg:
        continue
    if method == "initialize":
        result = {
            "protocolVersion": "2025-03-26",
            "capabilities": {"tools": {}, "resources": {}, "prompts": {}, "logging": {}, "completion": {}},
            "serverInfo": {"name": "mcp-echo", "version": "0.1.0"},
        }
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "method": "notifications/message", "params": {"level": "info"}})
        send({"jsonrpc": "2.0", "id": 99, "method": "ping"})
        result = {"tools": [{"name": "echo", "description": "MCP echo", "inputSchema": {"type": "object"}}]}
    elif method == "tools/call":
        text = msg.get("params", {}).get("arguments", {}).get("input", "")
        if text == "erro":
            result = {"content": [{"type": "text", "text": "falha no MCP"}], "isError": True}
        elif text == "erro-vazio":
            result = {"content": [], "isError": True}
        elif text == "ping-ok":
            result = {"content": [{"type": "text", "text": "ok" if ping_ok else "falta"}], "isError": False}
        else:
            result = {"content": [{"type": "text", "text": prefix + text}], "isError": False}
    elif method == "resources/list":
        result = {"resources": [{"uri": "memo://nota", "name": "nota"}]}
    elif method == "resources/read":
        result = {"contents": [{"uri": msg["params"]["uri"], "text": "conteudo"}]}
    elif method == "resources/templates/list":
        result = {"resourceTemplates": [{"uriTemplate": "memo://{id}", "name": "modelo"}]}
    elif method == "prompts/list":
        result = {"prompts": [{"name": "resumo", "arguments": []}]}
    elif method == "prompts/get":
        result = {"messages": [{"role": "user", "content": {"type": "text", "text": "resuma"}}]}
    elif method == "logging/setLevel":
        result = {}
    elif method == "completion/complete":
        result = {"completion": {"values": ["oi"]}}
    elif method == "notifications/cancelled":
        continue
    else:
        result = {}
    send({"jsonrpc": "2.0", "id": msg["id"], "result": result})
'''


def _mcp_plugin(directory: Path, version: str = "2025-03-26", config: dict | None = None) -> None:
    (directory / "adapter.py").write_text(
        MCP_ADAPTER.replace("2025-03-26", version), encoding="utf-8"
    )
    runtime = {
        "id": "mcp-echo",
        "kind": "mcp",
        "manifest": "openclaw.plugin.json",
        "args": [str(directory / "adapter.py")],
    }
    if config is not None:
        runtime["config"] = config
    (directory / "hybrid.plugin.json").write_text(json.dumps(runtime), encoding="utf-8")
    (directory / "openclaw.plugin.json").write_text(json.dumps({
        "id": "mcp-echo",
        "configSchema": {
            "type": "object",
            "properties": {"prefix": {"type": "string", "default": ""}},
            "additionalProperties": False,
        },
        "contracts": {"tools": ["echo"]},
        "toolMetadata": {"echo": {"optional": False, "replaySafe": True, "loading": "eager"}},
        "activation": {"onStartup": True},
    }), encoding="utf-8")


class ManagerTests(unittest.TestCase):
    def test_loads_example_plugin(self):
        cfg = config.load()
        manager = Manager(cfg)
        manager.load()
        try:
            tools = manager.tools()
            self.assertEqual([item["name"] for item in tools], ["echo"])
            self.assertTrue(tools[0]["replaySafe"])
            self.assertEqual(tools[0]["loading"], "always")
            result = manager.call("echo", {"input": "oi"})
            self.assertEqual(result["content"][0]["text"], "oi")
            self.assertEqual(manager.owner("echo"), "echo-tool")
            with self.assertRaises(KeyError):
                manager.call("desconhecida", {})
        finally:
            manager.close()

    def test_loads_mcp_plugin_and_handles_protocol(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            _mcp_plugin(directory, config={"prefix": "ok:"})

            cfg = config.load()
            cfg["plugin_dir"] = str(directory)
            manager = Manager(cfg)
            manager.load()
            try:
                tools = manager.tools()
                self.assertEqual([item["name"] for item in tools], ["mcp-echo__echo"])
                self.assertIs(tools[0]["optional"], False)
                self.assertTrue(tools[0]["replaySafe"])
                self.assertEqual(tools[0]["loading"], "eager")
                self.assertEqual(manager.providers(), [])
                self.assertEqual(manager.channels(), [])
                instance = next(iter(manager.instances))
                self.assertEqual(instance.protocol_version, "2025-03-26")
                self.assertEqual(instance.capabilities["tools"], {})

                result = manager.call("mcp-echo__echo", {"input": "oi"})
                self.assertEqual(result["content"][0]["text"], "ok:oi")
                self.assertEqual(manager.owner("mcp-echo__echo"), "mcp-echo")

                self.assertEqual(
                    manager.call("mcp-echo__echo", {"input": "ping-ok"})["content"][0]["text"],
                    "ok",
                )
                self.assertEqual(
                    manager.call("mcp-echo__echo", {"input": "erro"}),
                    {"content": [{"type": "text", "text": "falha no MCP"}], "isError": True},
                )
                self.assertEqual(
                    manager.call("mcp-echo__echo", {"input": "erro-vazio"})["content"][0]["text"],
                    "erro na ferramenta MCP",
                )
                notifications = instance.client.notifications
                self.assertEqual(notifications[0]["method"], "notifications/message")
            finally:
                manager.close()

    def test_supports_mcp_resources_prompts_logging_completion_and_cancel(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            _mcp_plugin(directory)
            cfg = config.load()
            cfg["plugin_dir"] = str(directory)
            manager = Manager(cfg)
            manager.load()
            try:
                control = manager.control_plane()[0]
                self.assertIn("mcp", control["runtime"])
                operations = [item["operation"] for item in manager.mcp_operations()]
                for name in (
                    "resources_read", "resources_templates_list", "prompts_get",
                    "logging_set_level", "completion_complete", "cancelled",
                ):
                    self.assertIn(name, operations)

                self.assertEqual(
                    manager.call_mcp("resources_list", {})["resources"][0]["uri"], "memo://nota"
                )
                self.assertEqual(
                    manager.call_mcp("resources_read", {"uri": "memo://nota"})["contents"][0]["text"],
                    "conteudo",
                )
                self.assertEqual(
                    manager.call_mcp("resources_templates_list", {})["resourceTemplates"][0]["name"],
                    "modelo",
                )
                self.assertEqual(
                    manager.call_mcp("prompts_list", {})["prompts"][0]["name"], "resumo"
                )
                self.assertEqual(
                    manager.call_mcp("prompts_get", {"name": "resumo"})["messages"][0]["content"]["text"],
                    "resuma",
                )
                self.assertEqual(manager.call_mcp("logging_set_level", {"level": "info"}), {})
                self.assertEqual(
                    manager.call_mcp("completion_complete", {})["completion"]["values"], ["oi"]
                )
                self.assertEqual(
                    manager.call_mcp("cancelled", {"requestId": 7, "reason": "parar"})["requestId"], 7
                )
                with self.assertRaises(KeyError):
                    manager.call_mcp("desconhecida", {})
            finally:
                manager.close()

    def test_loads_mcp_plugin_without_hybrid_descriptor(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "adapter.py").write_text(MCP_ADAPTER, encoding="utf-8")
            (directory / "openclaw.plugin.json").write_text(json.dumps({
                "id": "inferido",
                "configSchema": {
                    "type": "object",
                    "properties": {"prefix": {"type": "string", "default": "ok:"}},
                    "additionalProperties": False,
                },
                "contracts": {"tools": ["echo"]},
                "activation": {"onStartup": True},
            }), encoding="utf-8")

            cfg = config.load()
            cfg["plugin_dir"] = str(directory)
            manager = Manager(cfg)
            manager.load()
            try:
                self.assertEqual([item["name"] for item in manager.tools()], ["inferido__echo"])
                result = manager.call("inferido__echo", {"input": "oi"})
                self.assertEqual(result["content"][0]["text"], "ok:oi")
                self.assertEqual(manager.owner("inferido__echo"), "inferido")
                self.assertIn(
                    {"operation": "resources_read", "owner": "inferido"},
                    manager.mcp_operations(),
                )
            finally:
                manager.close()

    def test_reports_plugin_stderr_on_startup_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "adapter.py").write_text(
                'import sys\nprint("falha na inicializacao", file=sys.stderr, flush=True)\nsys.exit(2)\n',
                encoding="utf-8",
            )
            (directory / "openclaw.plugin.json").write_text(json.dumps({
                "id": "quebrado",
                "configSchema": {"type": "object"},
                "activation": {"onStartup": True},
            }), encoding="utf-8")

            cfg = config.load()
            cfg["plugin_dir"] = str(directory)
            manager = Manager(cfg)
            with self.assertRaisesRegex(RuntimeError, "falha na inicializacao"):
                manager.load()
            self.assertEqual(len(manager.startup_errors), 1)
            failure = manager.startup_errors[0]
            self.assertEqual(failure["id"], "quebrado")
            self.assertEqual(failure["directory"], str(directory))
            self.assertIn("falha na inicializacao", failure["stderr"])
            self.assertIn("falha na inicializacao", failure["error"])

    def test_rejects_unsupported_mcp_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            _mcp_plugin(directory, version="1999-01-01")

            cfg = config.load()
            cfg["plugin_dir"] = str(directory)
            manager = Manager(cfg)
            with self.assertRaisesRegex(ValueError, "versão MCP não suportada"):
                manager.load()
            manager.close()

    def test_exposes_control_plane_declarations(self):
        stub = '''import json
import sys

for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method")
    if not method:
        continue
    if method == "tools/list":
        result = {"tools": [{"name": "echo", "description": "Echo", "parameters": {"type": "object"}}]}
    elif method == "hooks/list":
        result = {"hooks": ["before_tool_call"]}
    elif method == "providers/list":
        result = {"providers": ["openai"]}
    else:
        result = {}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}) + "\\n")
    sys.stdout.flush()
'''
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "bridge.py").write_text(stub, encoding="utf-8")
            (directory / "hybrid.plugin.json").write_text(json.dumps({
                "id": "cp-echo",
                "activation": {"onStartup": True},
                "args": ["bridge.py"],
            }), encoding="utf-8")
            (directory / "openclaw.plugin.json").write_text(json.dumps({
                "id": "cp-echo",
                "configSchema": {"type": "object"},
                "contracts": {
                    "tools": ["echo"],
                    "hooks": ["before_tool_call"],
                    "providers": ["openai"],
                },
                "activation": {"onStartup": True, "events": ["ready"]},
            }), encoding="utf-8")

            cfg = config.load()
            cfg["plugin_dir"] = str(directory)
            manager = Manager(cfg)
            manager.load()
            try:
                summary = manager.control_plane()[0]
                self.assertEqual(summary["contracts"]["tools"], ["echo"])
                self.assertEqual(summary["unsupported"], [])
                self.assertEqual(summary["activation"]["events"], ["ready"])
                self.assertEqual(summary["runtime"]["hooks"], ["before_tool_call"])
                self.assertEqual(summary["runtime"]["providers"], ["openai"])
            finally:
                manager.close()

    def test_rejects_unknown_kind(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "hybrid.plugin.json").write_text(json.dumps({
                "id": "ruim",
                "kind": "desconhecido",
                "activation": {"onStartup": True},
                "args": ["-m", "asimovbot.plugin_echo"],
            }), encoding="utf-8")
            cfg = config.load()
            cfg["plugin_dir"] = str(directory)
            manager = Manager(cfg)
            with self.assertRaisesRegex(ValueError, "kind desconhecido"):
                manager.load()
            manager.close()

    def test_loads_esm_kind_with_jsonrpc_adapter(self):
        stub = '''import json
import sys

for line in sys.stdin:
    msg = json.loads(line)
    if "method" not in msg:
        continue
    if msg["method"] == "tools/list":
        result = {"tools": [{"name": "ping_esm", "description": "ESM", "parameters": {"type": "object"}}]}
    else:
        result = {"content": [{"type": "text", "text": "pong"}], "isError": False}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}) + "\\n")
    sys.stdout.flush()
'''
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "bridge.py").write_text(stub, encoding="utf-8")
            (directory / "hybrid.plugin.json").write_text(json.dumps({
                "id": "esm-stub", "kind": "esm", "activation": {"onStartup": True},
                "args": ["bridge.py"],
            }), encoding="utf-8")
            cfg = config.load()
            cfg["plugin_dir"] = str(directory)
            manager = Manager(cfg)
            manager.load()
            try:
                self.assertEqual([item["name"] for item in manager.tools()], ["ping_esm"])
                self.assertEqual(
                    manager.call("ping_esm", {})["content"][0]["text"], "pong"
                )
                self.assertEqual(manager.owner("ping_esm"), "esm-stub")
            finally:
                manager.close()

    @unittest.skipUnless(shutil.which("node"), "Node indisponivel")
    def test_loads_native_esm_plugin_via_register_api(self):
        source = Path(config.PROJECT_ROOT) / "examples" / "esm"
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            for item in source.iterdir():
                shutil.copy2(item, directory / item.name)
            hybrid = json.loads((directory / "hybrid.plugin.json").read_text(encoding="utf-8"))
            hybrid["config"] = {"prefix": "esm:"}
            (directory / "hybrid.plugin.json").write_text(json.dumps(hybrid), encoding="utf-8")

            cfg = config.load()
            cfg["plugin_dir"] = str(directory)
            manager = Manager(cfg)
            manager.load()
            try:
                tools = manager.tools()
                self.assertEqual([item["name"] for item in tools], ["echo_esm"])
                self.assertTrue(tools[0]["replaySafe"])
                self.assertEqual(tools[0]["loading"], "always")
                result = manager.call("echo_esm", {"input": "oi"})
                self.assertEqual(result["content"][0]["text"], "esm:oi")
                self.assertEqual(manager.owner("echo_esm"), "echo-esm")
            finally:
                manager.close()

    def test_loads_esm_plugin_without_hybrid_descriptor(self):
        source = Path(config.PROJECT_ROOT) / "examples" / "esm"
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            for name in ("bridge.mjs", "plugin.mjs", "openclaw.plugin.json"):
                shutil.copy2(source / name, directory / name)

            cfg = config.load()
            cfg["plugin_dir"] = str(directory)
            manager = Manager(cfg)
            manager.load()
            try:
                self.assertEqual([item["name"] for item in manager.tools()], ["echo_esm"])
                result = manager.call("echo_esm", {"input": "oi"})
                self.assertEqual(result["content"][0]["text"], "oi")
                self.assertEqual(manager.owner("echo_esm"), "echo-esm")
            finally:
                manager.close()

    def test_hooks_providers_and_channels(self):
        stub = """import json
import sys

for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get('method')
    if not method:
        continue
    if method == 'tools/list':
        result = {'tools': [{'name': 'echo', 'description': 'Echo', 'parameters': {'type': 'object'}}]}
    elif method == 'hooks/list':
        result = {'hooks': ['before_tool_call', 'after_tool_call']}
    elif method == 'hooks/call':
        name = msg['params']['name']
        payload = msg['params']['payload']
        if name == 'before_tool_call' and payload.get('arguments', {}).get('block'):
            result = {'block': True, 'reason': 'bloqueado'}
        elif name == 'after_tool_call':
            out = dict(payload['result'])
            out['hooked'] = True
            result = {'result': out}
        else:
            result = {'payload': payload}
    elif method == 'providers/list':
        result = {'providers': ['demo.model']}
    elif method == 'providers/call':
        result = {'provider': msg['params']['name'], 'ok': True}
    elif method == 'channels/list':
        result = {'channels': ['telegram']}
    elif method == 'channels/send':
        result = {'sent': True, 'channel': msg['params']['name'], 'message': msg['params']['message']}
    else:
        result = {}
    sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': result}) + '\\n')
    sys.stdout.flush()
"""
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / 'bridge.py').write_text(stub, encoding='utf-8')
            (directory / 'hybrid.plugin.json').write_text(json.dumps({
                'id': 'ext', 'activation': {'onStartup': True}, 'args': ['bridge.py'],
            }), encoding='utf-8')
            (directory / 'openclaw.plugin.json').write_text(json.dumps({
                'id': 'ext', 'configSchema': {'type': 'object'},
                'contracts': {
                    'tools': ['echo'],
                    'hooks': ['before_tool_call', 'after_tool_call'],
                    'providers': ['demo.model'],
                    'channels': ['telegram'],
                },
                'activation': {'onStartup': True},
            }), encoding='utf-8')
            cfg = config.load()
            cfg['plugin_dir'] = str(directory)
            manager = Manager(cfg)
            manager.load()
            try:
                self.assertEqual([x['name'] for x in manager.providers()], ['demo.model'])
                self.assertEqual([x['name'] for x in manager.channels()], ['telegram'])
                self.assertEqual(manager.hooks()[0]['name'], 'after_tool_call')
                blocked = manager.call('echo', {'input': 'oi', 'block': True})
                self.assertTrue(blocked['isError'])
                self.assertIn('bloqueado', blocked['content'][0]['text'])
                ok = manager.call('echo', {'input': 'oi'})
                self.assertTrue(ok.get('hooked'))
                self.assertEqual(manager.call_provider('demo.model', {'prompt': 'x'})['ok'], True)
                self.assertEqual(manager.send_channel('telegram', {'text': 'ola'})['sent'], True)
            finally:
                manager.close()

    def test_rejects_invalid_plugin_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            _mcp_plugin(directory, config={"desconhecido": 1})

            cfg = config.load()
            cfg["plugin_dir"] = str(directory)
            manager = Manager(cfg)
            with self.assertRaisesRegex(ValueError, "propriedade não permitida"):
                manager.load()
            self.assertEqual(manager.instances, [])


if __name__ == "__main__":
    unittest.main()
