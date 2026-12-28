import json
import tempfile
import unittest
from pathlib import Path

from asimovbot import config
from asimovbot.plugins.manager import Manager


MCP_ADAPTER = '''import json
import sys

for line in sys.stdin:
    try:
        msg = json.loads(line)
    except ValueError:
        continue
    if "id" not in msg:
        continue
    method = msg.get("method")
    if method == "initialize":
        result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}}
    elif method == "tools/list":
        result = {"tools": [{"name": "echo", "description": "MCP echo", "inputSchema": {"type": "object"}}]}
    elif method == "tools/call":
        text = msg.get("params", {}).get("arguments", {}).get("input", "")
        result = {"content": [{"type": "text", "text": text}], "isError": False}
    else:
        result = {}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}) + "\\n")
    sys.stdout.flush()
'''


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

    def test_loads_mcp_plugin_with_original_manifest_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "adapter.py").write_text(MCP_ADAPTER, encoding="utf-8")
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
                "toolMetadata": {"echo": {"replaySafe": True, "loading": "eager"}},
                "activation": {"onStartup": True},
            }), encoding="utf-8")

            cfg = config.load()
            cfg["plugin_dir"] = str(directory)
            manager = Manager(cfg)
            manager.load()
            try:
                tools = manager.tools()
                self.assertEqual([item["name"] for item in tools], ["mcp-echo__echo"])
                self.assertTrue(tools[0]["replaySafe"])
                self.assertEqual(tools[0]["loading"], "eager")
                result = manager.call("mcp-echo__echo", {"input": "oi"})
                self.assertEqual(result["content"][0]["text"], "oi")
                self.assertEqual(manager.owner("mcp-echo__echo"), "mcp-echo")
            finally:
                manager.close()


if __name__ == "__main__":
    unittest.main()
