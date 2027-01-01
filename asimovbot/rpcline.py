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
        self._buffer = ""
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
        threading.Thread(target=self._read_stderr, daemon=True).start()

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
        self.process.stdin.write(protocol.encode(message).encode("utf-8") + b"\n")
        self.process.stdin.flush()

    def _read_line(self, method: str, timeout: float) -> str:
        deadline = time.monotonic() + timeout
        while "\n" not in self._buffer:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"timeout durante {method}")
            ready, _, _ = select.select([self.process.stdout], [], [], remaining)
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

    def _read_response(self, id_: int, method: str, timeout: float | None) -> dict | None:
        if timeout is None:
            timeout = self.cfg["timeouts"]["plugin_read_seconds"]
        while True:
            try:
                message = json.loads(self._read_line(method, timeout))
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
