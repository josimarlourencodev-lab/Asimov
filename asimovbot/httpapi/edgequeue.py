"""Fila de tarefas edge persistente em disco."""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path


class EdgeQueue:
    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg
        self.path = Path(cfg["data_dir"]) / cfg["data_files"]["edge_tasks"]
        self._lock = threading.Lock()
        state = self._load()
        self._seq = int(state.get("seq", 0))
        self._tasks: dict[str, dict] = state.get("tasks") or {}
        self._results: dict[str, dict] = state.get("results") or {}
        self._nodes: list[str] = list(state.get("nodes") or [])
        self._recover()

    def _load(self) -> dict:
        if not self.path.exists():
            return {}
        try:
            state = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return state if isinstance(state, dict) else {}

    def _recover(self) -> None:
        """Reenfileira tarefas interrompidas por uma reinicialização."""
        running = self.cfg["tasks"]["running"]
        pending = self.cfg["tasks"]["pending"]
        if any(task.get("status") == running for task in self._tasks.values()):
            for task in self._tasks.values():
                if task.get("status") == running:
                    task["status"] = pending
            self._save()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        state = {
            "seq": self._seq,
            "tasks": self._tasks,
            "results": self._results,
            "nodes": self._nodes,
        }
        descriptor, temp_path = tempfile.mkstemp(prefix=".edge_tasks-", dir=self.path.parent)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as file:
                json.dump(state, file, ensure_ascii=False, indent=2)
                file.write("\n")
            os.replace(temp_path, self.path)
        except BaseException:
            try:
                os.unlink(temp_path)
            except OSError:
                pass
            raise

    def register(self, node_id: str | None) -> dict:
        node = node_id or self.cfg["node_id"]
        with self._lock:
            if node not in self._nodes:
                self._nodes.append(node)
                self._save()
        return {"node_id": node, "ok": True}

    def enqueue(self, request: dict) -> dict:
        with self._lock:
            self._seq += 1
            task = {
                "id": f"{self.cfg['task_id_prefix']}{self._seq}",
                "node_id": request.get("node_id") or self.cfg["node_id"],
                "kind": request.get("kind") or self.cfg["tasks"]["default_kind"],
                "payload_json": request.get("payload_json", ""),
                "status": self.cfg["tasks"]["pending"],
            }
            self._tasks[task["id"]] = task
            self._save()
        return dict(task)

    def next_task(self, node: str) -> dict | None:
        with self._lock:
            for task in self._tasks.values():
                if task["status"] != self.cfg["tasks"]["pending"]:
                    continue
                if node and task["node_id"] != node:
                    continue
                task["status"] = self.cfg["tasks"]["running"]
                self._save()
                return dict(task)
        return None

    def report(self, task_id: str, request: dict) -> dict:
        record = {
            "task_id": task_id,
            "node_id": request.get("node_id", ""),
            "ok": bool(request.get("ok", False)),
        }
        if request.get("output"):
            record["output"] = request["output"]
        if request.get("error"):
            record["error"] = request["error"]
        with self._lock:
            self._results[task_id] = record
            if task_id in self._tasks:
                status = self.cfg["tasks"]["done"] if record["ok"] else self.cfg["tasks"]["failed"]
                self._tasks[task_id]["status"] = status
            self._save()
        return dict(record)

    def result(self, task_id: str) -> dict | None:
        with self._lock:
            record = self._results.get(task_id)
            return dict(record) if record is not None else None

    def nodes(self) -> list[str]:
        with self._lock:
            return list(self._nodes)
