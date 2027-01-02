"""Adaptadores Python nativos e MCP sobre JSON-RPC por stdio."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from asimovbot import config, protocol
from asimovbot.plugins import namespace, path as path_mod
from asimovbot.rpcline import RpcLine


class Provider:
    def __init__(self, client: RpcLine, runtime: dict, descriptors: list[dict], remote_names: dict | None = None) -> None:
        self.client = client
        self.runtime = runtime
        self.descriptors = sorted(descriptors, key=lambda item: item["name"])
        self.remote_names = remote_names or {}
        self.protocol_version = ""
        self.capabilities: dict = {}

    @classmethod
    def start_python(
        cls, runtime: dict, command: str, cfg: dict, plugin_config: dict, directory: Path
    ) -> "Provider":
        client = RpcLine(_build_command(command, runtime, directory), _child_env(cfg, plugin_config), cfg)
        try:
            listed = client.call(cfg["methods"]["tools_list"], {}) or {}
        except Exception as error:
            _attach_stderr(error, client, cfg)
            client.close()
            raise
        return cls(client, runtime, listed.get("tools", []))

    @classmethod
    def start_mcp(
        cls, runtime: dict, command: str, cfg: dict, plugin_config: dict, directory: Path
    ) -> "Provider":
        client = RpcLine(_build_command(command, runtime, directory), _child_env(cfg, plugin_config), cfg)
        mcp = cfg["mcp"]
        init_params = {
            "protocolVersion": mcp["protocol_version"],
            "capabilities": {"sampling": {}},
            "clientInfo": {"name": mcp["client_name"], "version": mcp["client_version"]},
        }
        try:
            init_result = client.call(cfg["methods"]["initialize"], init_params) or {}
            version = init_result.get("protocolVersion", mcp["protocol_version"])
            if version not in mcp["supported_protocol_versions"]:
                raise ValueError(f"versão MCP não suportada: {version}")
            capabilities = init_result.get("capabilities") or {}
            if capabilities.get("tools") is False:
                raise ValueError("servidor MCP não oferece tools")
            client.server_capabilities = capabilities
            client.server_request_timeout = mcp["request_timeout_seconds"]
            client.notify(cfg["methods"]["initialized_notification"], {})
            listed = client.call(cfg["methods"]["tools_list"], {}) or {}
        except Exception as error:
            _attach_stderr(error, client, cfg)
            client.close()
            raise

        used: dict[str, int] = {}
        remote_names: dict[str, str] = {}
        tools = []
        for descriptor in listed.get("tools", []):
            original = descriptor["name"]
            exposed = namespace.unique_name(namespace.mcp_tool_name(runtime["id"], original, cfg), used)
            descriptor = dict(descriptor)
            descriptor["name"] = exposed
            remote_names[exposed] = original
            tools.append(descriptor)
        instance = cls(client, runtime, tools, remote_names)
        instance.protocol_version = version
        instance.capabilities = capabilities
        return instance

    def call(self, name: str, arguments: Any, cfg: dict) -> dict:
        remote = self.remote_names.get(name, name)
        result = self.client.call(cfg["methods"]["tools_call"], {"name": remote, "arguments": arguments})
        if not result:
            return protocol.text_result("")
        if result.get("isError"):
            text = " ".join(
                item.get("text", "") for item in result.get("content", []) if isinstance(item, dict)
            )
            return protocol.error_result(text or cfg["mcp"]["tool_error_message"])
        return result

    def list_names(self, method: str, key: str) -> list[str]:
        result = self.client.call(method, {}) or {}
        items = result.get(key, [])
        names = []
        for item in items:
            if isinstance(item, str):
                names.append(item)
            elif isinstance(item, dict) and item.get("name"):
                names.append(item["name"])
        return names

    def call_contract(self, method: str, params: dict) -> Any:
        return self.client.call(method, params)

    def mcp_operations(self, cfg: dict) -> list[str]:
        """Operações MCP habilitadas pelas capabilities anunciadas pelo servidor."""
        supported = cfg["mcp"]["supported_capabilities"]
        capabilities = self.client.server_capabilities
        operations = []
        for name in cfg["contracts"]["mcp"]["operations"]:
            if name == "cancelled":
                operations.append(name)
                continue
            capability = _mcp_capability(name, supported)
            if capability is None:
                continue
            if capability != "tools" and capability not in capabilities:
                continue
            operations.append(name)
        return sorted(operations)

    def call_mcp(self, operation: str, params: dict, cfg: dict) -> Any:
        """Executa uma operação MCP opcional ou envia uma notificação de cancelamento."""
        contract = cfg["contracts"]["mcp"]
        method = contract["operations"][operation]
        if operation == "cancelled":
            request_id = params.get("requestId")
            if request_id is None:
                raise ValueError("requestId obrigatório")
            return self.client.cancel(request_id, params.get("reason", ""))
        if operation not in self.mcp_operations(cfg):
            raise KeyError(f"capacidade MCP indisponível: {operation}")
        return self.client.call(method, params, timeout=cfg["mcp"]["request_timeout_seconds"])

    def close(self) -> None:
        self.client.close()


def _mcp_capability(operation: str, supported: list[str]) -> str | None:
    for capability in supported:
        if operation == capability or operation.startswith(capability + "_"):
            return capability
    return None


def _attach_stderr(error: Exception, client: RpcLine, cfg: dict) -> None:
    """Anexa as linhas capturadas de stderr à exceção de inicialização."""
    client.drain_stderr()
    stderr = [line for line in client.stderr_log if line]
    if not stderr:
        return
    tail = stderr[-cfg["rpc"]["max_stderr_lines"] :]
    error.stderr = list(tail)  # type: ignore[attr-defined]
    if error.args and isinstance(error.args[0], str):
        error.args = (f"{error.args[0]} | stderr: {' | '.join(tail)}", *error.args[1:])


def _build_command(command: str, runtime: dict, directory: Path) -> list[str]:
    return [command, *path_mod.resolve_args(directory, runtime.get("args", []))]


def _child_env(cfg: dict, plugin_config: dict) -> dict:
    env = os.environ.copy()
    existing = env.get("PYTHONPATH", "")
    root = str(config.PROJECT_ROOT)
    env["PYTHONPATH"] = root if not existing else root + os.pathsep + existing
    env[cfg["plugin"]["config_env_var"]] = json.dumps(plugin_config, ensure_ascii=False)
    return env


def apply_metadata(
    descriptors: list[dict], openclaw: dict | None, cfg: dict, remote_names: dict | None = None
) -> list[dict]:
    """Aplica toolMetadata pelo nome original da tool (antes do namespace MCP)."""
    if openclaw is None:
        return descriptors
    policy = cfg["tool_policy"]
    metadata_map = openclaw.get("toolMetadata", {})
    names = remote_names or {}
    result = []
    for descriptor in descriptors:
        name = descriptor["name"]
        canonical = names.get(name, name)
        metadata = dict(metadata_map.get(canonical, metadata_map.get(name, {})))
        if not metadata.get("loading"):
            metadata["loading"] = policy["default_loading"]
        if canonical not in metadata_map and name not in metadata_map:
            metadata["replaySafe"] = policy["default_replay_safe"]
        result.append(protocol.new_openclaw_tool(
            name,
            descriptor.get("description", ""),
            protocol.schema(descriptor),
            metadata,
        ))
    return result
