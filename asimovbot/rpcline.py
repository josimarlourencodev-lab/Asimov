"""Cliente JSON-RPC sobre stdio, uma linha por mensagem."""

from __future__ import annotations

import json
import os
import select
import subprocess
import threading
import time
from typing import Any

from asimovbot import protocol


class RpcLine:
    def __init__(self, command: list[str], env: dict | None, cfg: dict) -> None:
        self.cfg = cfg
        self.notifications: list[dict] = []
        self.server_responses: list[dict] = []
        self.sampling: list[dict] = []
        self.stderr_log: list[str] = []
        self.server_capabilities: dict = {}
        self.server_request_timeout: float = cfg["mcp"]["request_timeout_seconds"]
        self._buffer = b""
        self.process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        self._write_lock = threading.Lock()
        self._next_id = 0
        self._active_id: int | None = None
        self._cancel_requested = False
        self._stderr_thread = threading.Thread(target=self._read_stderr, daemon=True)
        self._stderr_thread.start()

    def call(self, method: str, params: Any = None, timeout: float | None = None) -> dict | None:
        with self._write_lock:
            self._next_id += 1
            id_ = self._next_id
            self._active_id = id_
            self._cancel_requested = False
            self._write(protocol.new_request(id_, method, params))
        try:
            return self._read_response(id_, method, timeout)
        except TimeoutError:
            if self._cancel_requested:
                return None
            raise
        finally:
            self._active_id = None

    def notify(self, method: str, params: Any = None) -> None:
        self._write(protocol.new_notification(method, params))

    def cancel(self, request_id: Any, reason: str = "") -> dict:
        """Envia notifications/cancelled ao plugin e marca a requisição ativa."""
        params = {"requestId": request_id}
        if reason:
            params["reason"] = reason
        with self._write_lock:
            self.notifications.append({"method": self.cfg["methods"]["cancelled_notification"], "params": params})
            limit = self.cfg["rpc"]["max_notifications"]
            if len(self.notifications) > limit:
                del self.notifications[:-limit]
            if self._active_id is not None and request_id == self._active_id:
                self._cancel_requested = True
            try:
                self._write(protocol.new_notification(self.cfg["methods"]["cancelled_notification"], params))
            except (OSError, ValueError):
                pass
        return params

    def _write(self, message: dict) -> None:
        payload = protocol.encode(message).encode("utf-8") + b"\n"
        limit = self.cfg["rpc"]["max_line_bytes"]
        if len(payload) > limit:
            raise ValueError(f"mensagem JSON-RPC longa demais: {len(payload)} bytes (limite {limit})")
        self.process.stdin.write(payload)
        self.process.stdin.flush()

    def _read_line(self, method: str, deadline: float) -> str:
        rpc = self.cfg["rpc"]
        limit = rpc["max_line_bytes"]
        chunk_size = rpc["read_chunk_bytes"]
        while True:
            if b"\n" in self._buffer:
                line, self._buffer = self._buffer.split(b"\n", 1)
                return line.decode("utf-8", errors="replace")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"timeout durante {method}")
            ready, _, _ = select.select([self.process.stdout], [], [], remaining)
            if not ready:
                raise TimeoutError(f"timeout durante {method}")
            chunk = os.read(self.process.stdout.fileno(), chunk_size)
            if not chunk:
                if self._buffer:
                    line, self._buffer = self._buffer, b""
                    return line.decode("utf-8", errors="replace")
                raise RuntimeError(f"plugin encerrou durante {method}")
            room = max(0, limit + 1 - len(self._buffer))
            self._buffer += chunk[:room]
            if len(self._buffer) > limit and b"\n" not in self._buffer:
                self._buffer = b""
                raise ValueError(f"linha JSON-RPC longa demais durante {method}: limite {limit} bytes")

    def _read_response(self, id_: int, method: str, timeout: float | None) -> dict | None:
        if timeout is None:
            timeout = self.cfg["timeouts"]["plugin_read_seconds"]
        deadline = time.monotonic() + timeout
        while True:
            try:
                message = json.loads(self._read_line(method, deadline))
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
        method = message["method"]
        if method == self.cfg["methods"]["ping"]:
            response = protocol.new_response(message["id"])
            self.server_responses.append(response)
        elif method == self.cfg["methods"]["sampling_create_message"]:
            result = self._sampling(message.get("params") or {})
            self.sampling.append(result)
            response = protocol.new_response(message["id"], result)
            self.server_responses.append(response)
        else:
            response = protocol.new_error_response(
                message["id"], rpc["method_not_found_code"], rpc["method_not_found_message"]
            )
            self.server_responses.append(response)
        with self._write_lock:
            self._write(response)

    def _sampling(self, params: dict) -> dict:
        mcp = self.cfg["mcp"]
        requested = params.get("maxTokens") or mcp["sampling_default_max_tokens"]
        try:
            max_tokens = min(int(requested), mcp["sampling_max_tokens_limit"])
        except (TypeError, ValueError):
            max_tokens = mcp["sampling_default_max_tokens"]
        messages = params.get("messages")
        if not isinstance(messages, list):
            messages = []
        prompt = " ".join(
            str(item.get("content", {}).get("text", ""))
            for item in messages
            if isinstance(item, dict) and isinstance(item.get("content"), dict)
        ).strip()
        stop_reason = "endTurn" if self._cancel_requested else "stopSequence"
        return {
            "role": "assistant",
            "content": {"type": "text", "text": prompt or mcp["client_name"]},
            "model": mcp["sampling_default_model"],
            "stopReason": stop_reason,
            "maxTokens": max_tokens,
        }

    def _record_stderr(self, raw: bytes) -> None:
        line = raw.decode("utf-8", errors="replace").rstrip()
        self.stderr_log.append(line)
        limit = self.cfg["rpc"]["max_stderr_lines"]
        if len(self.stderr_log) > limit:
            del self.stderr_log[:-limit]

    def _read_stderr(self) -> None:
        rpc = self.cfg["rpc"]
        limit = rpc["max_stderr_line_bytes"]
        chunk_size = rpc["read_chunk_bytes"]
        poll_timeout = self.cfg["timeouts"]["shutdown_seconds"]
        buffer = b""
        stream = self.process.stderr
        try:
            fd = stream.fileno()
            while True:
                ready, _, _ = select.select([stream], [], [], poll_timeout)
                if not ready:
                    if self.process.poll() is not None:
                        break
                    continue
                chunk = os.read(fd, chunk_size)
                if not chunk:
                    break
                buffer += chunk[: max(0, limit + 1 - len(buffer))]
                while b"\n" in buffer:
                    raw, buffer = buffer.split(b"\n", 1)
                    self._record_stderr(raw[:limit])
                if len(buffer) > limit:
                    self._record_stderr(buffer[:limit])
                    buffer = b""
            if buffer:
                self._record_stderr(buffer[:limit])
        except (OSError, ValueError):
            return

    def drain_stderr(self) -> None:
        """Aguarda brevemente a drenagem de stderr antes de ler o diagnóstico."""
        self._stderr_thread.join(timeout=self.cfg["rpc"]["stderr_drain_seconds"])

    def close(self) -> None:
        with self._write_lock:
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
