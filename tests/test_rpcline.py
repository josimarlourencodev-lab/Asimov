import json
import sys
import tempfile
import threading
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


    def test_answers_sampling_and_keeps_unknown_methods_unsupported(self):
        source = '''import json
import sys

for line in sys.stdin:
    msg = json.loads(line)
    if "method" not in msg:
        continue
    if msg["method"] == "tools/list":
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "method": "sampling/createMessage",
                          "params": {"maxTokens": 99999, "messages": [{"content": {"type": "text", "text": "oi"}}]}}), flush=True)
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"] + 100, "method": "roots/list"}), flush=True)
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {}}), flush=True)
'''
        with tempfile.TemporaryDirectory() as tmp:
            client = RpcLine(_command(Path(tmp), source), None, self.cfg)
            try:
                self.assertEqual(client.call("tools/list", {}), {})
                self.assertEqual(len(client.server_responses), 2)
                sampling = next(m for m in client.server_responses if m["id"] == 1)
                self.assertEqual(sampling["result"]["content"]["text"], "oi")
                self.assertEqual(sampling["result"]["maxTokens"], 4096)
                self.assertEqual(sampling["result"]["stopReason"], "stopSequence")
                roots = next(m for m in client.server_responses if m["id"] == 101)
                self.assertEqual(roots["error"]["code"], -32601)
            finally:
                client.close()

    def test_cancel_sends_notification_and_does_not_timeout(self):
        source = '''import json
import sys
import time

for line in sys.stdin:
    msg = json.loads(line)
    if "method" not in msg:
        continue
    if msg["method"] == "tools/call":
        time.sleep(1.5)
        continue
    print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {}}), flush=True)
'''
        with tempfile.TemporaryDirectory() as tmp:
            client = RpcLine(_command(Path(tmp), source), None, self.cfg)
            try:
                def run_call():
                    self.assertIsNone(client.call("tools/call", {}, timeout=1))

                worker = threading.Thread(target=run_call, daemon=True)
                worker.start()
                time.sleep(0.3)
                sent = client.cancel(1, "interrompido")
                worker.join(timeout=2)
                self.assertFalse(worker.is_alive())
                self.assertEqual(sent["requestId"], 1)
                registered = [m for m in client.notifications if m["method"] == "notifications/cancelled"]
                self.assertEqual(len(registered), 1)
                self.assertEqual(registered[0]["params"]["requestId"], 1)
            finally:
                client.close()


    def test_timeout_with_continuous_noise_lines(self):
        self.cfg["timeouts"]["plugin_read_seconds"] = 0.25
        self.cfg["timeouts"]["shutdown_seconds"] = 0.1
        source = '''import json
import sys
import time

while True:
    print(json.dumps({"jsonrpc": "2.0", "method": "notifications/message", "params": {}}), flush=True)
    time.sleep(0.02)
'''
        with tempfile.TemporaryDirectory() as tmp:
            client = RpcLine(_command(Path(tmp), source), None, self.cfg)
            try:
                started = time.monotonic()
                with self.assertRaises(TimeoutError):
                    client.call("tools/list", {})
                self.assertLess(time.monotonic() - started, 1)
            finally:
                client.close()

    def test_rejects_oversized_stdout_line(self):
        self.cfg["rpc"]["max_line_bytes"] = 128
        self.cfg["timeouts"]["shutdown_seconds"] = 0.1
        source = '''import sys
import time

sys.stdout.write("x" * 500)
sys.stdout.flush()
time.sleep(5)
'''
        with tempfile.TemporaryDirectory() as tmp:
            client = RpcLine(_command(Path(tmp), source), None, self.cfg)
            try:
                with self.assertRaisesRegex(ValueError, "linha JSON-RPC longa demais"):
                    client.call("tools/list", {})
            finally:
                client.close()

    def test_rejects_oversized_outgoing_message(self):
        self.cfg["rpc"]["max_line_bytes"] = 128
        self.cfg["timeouts"]["shutdown_seconds"] = 0.1
        with tempfile.TemporaryDirectory() as tmp:
            client = RpcLine(_command(Path(tmp), "import time\ntime.sleep(5)\n"), None, self.cfg)
            try:
                with self.assertRaisesRegex(ValueError, "mensagem JSON-RPC longa demais"):
                    client.call("tools/list", {"texto": "a" * 200})
            finally:
                client.close()

    def test_bounds_stderr_line_without_newline(self):
        self.cfg["rpc"]["max_stderr_line_bytes"] = 64
        self.cfg["rpc"]["max_stderr_lines"] = 3
        source = '''import json
import sys

sys.stderr.write("E" * 500)
sys.stderr.flush()
print(json.dumps({"jsonrpc": "2.0", "id": 1, "result": {}}), flush=True)
'''
        with tempfile.TemporaryDirectory() as tmp:
            client = RpcLine(_command(Path(tmp), source), None, self.cfg)
            try:
                self.assertEqual(client.call("tools/list", {}), {})
                deadline = time.monotonic() + 1
                while not client.stderr_log and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertEqual(len(client.stderr_log), 1)
                self.assertEqual(len(client.stderr_log[0]), 64)
            finally:
                client.close()


if __name__ == "__main__":
    unittest.main()
