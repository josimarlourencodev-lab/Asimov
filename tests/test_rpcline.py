import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

from asimovbot import config
from asimovbot.rpcline import RpcLine


def _command(directory: Path, source: str) -> list[str]:
    path = directory / "adapter.py"
    path.write_text(source, encoding="utf-8")
    return [sys.executable, str(path)]


class RpcLineTests(unittest.TestCase):
    def setUp(self):
        self.cfg = config.load()

    def test_records_notifications_and_stderr(self):
        source = '''import json
import sys

print("aviso de diagnostico", file=sys.stderr, flush=True)
for line in sys.stdin:
    msg = json.loads(line)
    if "method" not in msg:
        continue
    if msg["method"] == "tools/list":
        print(json.dumps({"jsonrpc": "2.0", "method": "notifications/message", "params": {"level": "info"}}), flush=True)
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"ok": True}}), flush=True)
'''
        with tempfile.TemporaryDirectory() as tmp:
            client = RpcLine(_command(Path(tmp), source), None, self.cfg)
            try:
                self.assertEqual(client.call("tools/list", {}), {"ok": True})
                self.assertEqual(client.notifications[0]["method"], "notifications/message")
                deadline = time.monotonic() + 1
                while not client.stderr_log and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertIn("aviso de diagnostico", client.stderr_log)
            finally:
                client.close()

    def test_timeout_when_plugin_does_not_answer(self):
        self.cfg["timeouts"]["plugin_read_seconds"] = 0.2
        self.cfg["timeouts"]["shutdown_seconds"] = 0.2
        with tempfile.TemporaryDirectory() as tmp:
            client = RpcLine(_command(Path(tmp), "import time\ntime.sleep(10)\n"), None, self.cfg)
            try:
                with self.assertRaises(TimeoutError):
                    client.call("tools/list", {})
            finally:
                client.close()

    def test_stderr_log_is_bounded(self):
        self.cfg["rpc"]["max_stderr_lines"] = 5
        source = '''import json
import sys

for i in range(60):
    print(f"linha {i}", file=sys.stderr, flush=True)
print(json.dumps({"jsonrpc": "2.0", "id": 1, "result": {}}), flush=True)
'''
        with tempfile.TemporaryDirectory() as tmp:
            client = RpcLine(_command(Path(tmp), source), None, self.cfg)
            try:
                client.call("tools/list", {})
                deadline = time.monotonic() + 1
                while len(client.stderr_log) < 5 and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertEqual(len(client.stderr_log), 5)
                self.assertEqual(client.stderr_log[-1], "linha 59")
            finally:
                client.close()


if __name__ == "__main__":
    unittest.main()
