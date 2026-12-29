"""Cliente JSON-RPC sobre stdio, uma linha por mensagem."""

from __future__ import annotations

import json
import os
import select
import subprocess
import threading
from typing import Any

from asimovbot import protocol


class RpcLine:
    def __init__(self, command: list[str], env: dict | None, cfg: dict) -> None:
        self.cfg = cfg
        self.notifications: list[dict] = []
        self.stderr_log: list[str] = []
        self._buffer = ""
        self.process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        self._lock = threading.Lock()
        self._next_id = 0
        threading.Thread(target=self._read_stderr, daemon=True).start()

    def call(self, method: str, params: Any = None) -> dict | None:
        with self._lock:
            self._next_id += 1
            id_ = self._next_id
            self._write(protocol.new_request(id_, method, params))
            return self._read_response(id_, method)

    def notify(self, method: str, params: Any = None) -> None:
        with self._lock:
            self._write(protocol.new_notification(method, params))

    def _write(self, message: dict) -> None:
        self.process.stdin.write(protocol.encode(message).encode("utf-8") + b"\n")
        self.process.stdin.flush()

    def _read_line(self, method: str) -> str:
        timeout = self.cfg["timeouts"]["plugin_read_seconds"]
        while "\n" not in self._buffer:
            ready, _, _ = select.select([self.process.stdout], [], [], timeout)
            if not ready:
                raise TimeoutError(f"timeout durante {method}")
            chunk = os.read(self.process.stdout.fileno(), 4096)
            if not chunk:
                if self._buffer:
                    line, self._buffer = self._buffer, ""
                    return line
                raise RuntimeError(f"plugin encerrou durante {method}")
            self._buffer += chunk.decode("utf-8", errors="replace")
        line, self._buffer = self._buffer.split("\n", 1)
        return line

    def _read_response(self, id_: int, method: str) -> dict | None:
        while True:
            try:
                message = json.loads(self._read_line(method))
            except json.JSONDecodeError:
                continue
            if "method" in message:
                self._handle_server_message(message)
                continue
            if message.get("id") != id_:
                continue
            error = message.get("error")
            if error:
                raise RuntimeError(f"rpc {method}: {error.get('message', error)}")
            return message.get("result")

    def _handle_server_message(self, message: dict) -> None:
        """Registra notificações e responde a requisições iniciadas pelo plugin."""
        if "id" not in message:
            limit = self.cfg["rpc"]["max_notifications"]
            self.notifications.append(message)
            if len(self.notifications) > limit:
                del self.notifications[:-limit]
            return
        rpc = self.cfg["rpc"]
        if message["method"] == self.cfg["methods"]["ping"]:
            self._write(protocol.new_response(message["id"]))
            return
        self._write(protocol.new_error_response(
            message["id"], rpc["method_not_found_code"], rpc["method_not_found_message"]
        ))

    def _read_stderr(self) -> None:
        limit = self.cfg["rpc"]["max_stderr_lines"]
        try:
            for raw in self.process.stderr:
                self.stderr_log.append(raw.decode("utf-8", errors="replace").rstrip())
                if len(self.stderr_log) > limit:
                    del self.stderr_log[:-limit]
        except (OSError, ValueError):
            return

    def close(self) -> None:
        with self._lock:
            try:
                self.process.stdin.close()
            except OSError:
                pass
            try:
                self.process.wait(timeout=self.cfg["timeouts"]["shutdown_seconds"])
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=self.cfg["timeouts"]["shutdown_seconds"])
            for stream in (self.process.stdout, self.process.stderr):
                try:
                    stream.close()
                except OSError:
                    pass
