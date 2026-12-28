import json
import tempfile
import unittest
from pathlib import Path

from asimovbot import config
from asimovbot.plugins.manager import Manager


MCP_ADAPTER = '''import json
import sys

ping_ok = False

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
            result = {"content": [{"type": "text", "text": text}], "isError": False}
    else:
        result = {}
    send({"jsonrpc": "2.0", "id": msg["id"], "result": result})
'''


def _mcp_plugin(directory: Path, version: str = "2025-03-26") -> None:
    (directory / "adapter.py").write_text(
        MCP_ADAPTER.replace("2025-03-26", version), encoding="utf-8"
    )
    (directory / "hybrid.plugin.json").write_text(json.dumps({
        "id": "mcp-echo",
        "kind": "mcp",
        "manifest": "openclaw.plugin.json",
        "args": [str(directory / "adapter.py")],
    }), encoding="utf-8")
    (directory / "openclaw.plugin.json").write_text(json.dumps({
        "id": "mcp-echo",
        "configSchema": {"type": "object", "properties": {}},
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
            _mcp_plugin(directory)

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
                self.assertEqual(result["content"][0]["text"], "oi")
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


if __name__ == "__main__":
    unittest.main()
