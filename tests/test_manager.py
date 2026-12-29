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
            "capabilities": {"tools": {}},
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
                self.assertEqual(manager.providers[0].protocol_version, "2025-03-26")
                self.assertEqual(manager.providers[0].capabilities, {"tools": {}})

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
                notifications = manager.providers[0].client.notifications
                self.assertEqual(notifications[0]["method"], "notifications/message")
            finally:
                manager.close()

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
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "hybrid.plugin.json").write_text(json.dumps({
                "id": "cp-echo",
                "args": ["-m", "asimovbot.plugin_echo"],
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
                self.assertEqual(summary["unsupported"], ["hooks", "providers"])
                self.assertEqual(summary["activation"]["events"], ["ready"])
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

    def test_rejects_invalid_plugin_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            _mcp_plugin(directory, config={"desconhecido": 1})

            cfg = config.load()
            cfg["plugin_dir"] = str(directory)
            manager = Manager(cfg)
            with self.assertRaisesRegex(ValueError, "propriedade não permitida"):
                manager.load()
            self.assertEqual(manager.providers, [])


if __name__ == "__main__":
    unittest.main()
