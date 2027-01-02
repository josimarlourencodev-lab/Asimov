"""Carrega plugins, aplica policy e despacha chamadas de tools."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from asimovbot import protocol
from asimovbot.plugins import configschema, controlplane, discovery, manifest as manifest_mod
from asimovbot.plugins import path as path_mod
from asimovbot.plugins import policy, provider


class Manager:
    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg
        self.instances: list[provider.Provider] = []
        self.registry: dict[str, provider.Provider] = {}
        self.owners: dict[str, str] = {}
        self.descriptors: list[dict] = []
        self.control: dict[str, dict] = {}
        self.hook_owners: dict[str, list[str]] = {}
        self.provider_registry: dict[str, provider.Provider] = {}
        self.provider_owners: dict[str, str] = {}
        self.provider_descriptors: list[dict] = []
        self.channel_registry: dict[str, provider.Provider] = {}
        self.channel_owners: dict[str, str] = {}
        self.channel_descriptors: list[dict] = []
        self.mcp_registry: dict[str, provider.Provider] = {}
        self.mcp_owners: dict[str, str] = {}
        self.startup_errors: list[dict] = []

    def load(self) -> None:
        root = Path(self.cfg["plugin_dir"])
        if not root.exists():
            return
        for directory in discovery.directories(root, self.cfg):
            self._load_one(directory)

        self.descriptors.sort(key=lambda item: item["name"])

    def _load_one(self, directory: Path) -> None:
        runtime = discovery.runtime_for(directory, self.cfg)
        if runtime is None:
            return
        plugin_id = runtime["id"]
        openclaw = manifest_mod.load_openclaw(directory, runtime["manifest"], self.cfg)
        if not _on_startup(runtime, openclaw):
            return
        if openclaw:
            self.control[plugin_id] = controlplane.inspect(openclaw, self.cfg)

        schema = openclaw["configSchema"] if openclaw else {"type": "object"}
        plugin_config = configschema.validate_config(runtime.get("config", {}), schema)

        command = path_mod.resolve_command(directory, runtime.get("command", ""))
        plugin = self.cfg["plugin"]
        try:
            if runtime["kind"] == plugin["kind_mcp"]:
                instance = provider.Provider.start_mcp(runtime, command, self.cfg, plugin_config, directory)
            elif runtime["kind"] in (plugin["kind_python"], plugin["kind_esm"]):
                instance = provider.Provider.start_python(runtime, command, self.cfg, plugin_config, directory)
            else:
                raise ValueError(f"kind desconhecido no hybrid.plugin.json: {runtime['kind']}")
        except Exception as error:
            self.startup_errors.append({
                "id": plugin_id,
                "directory": str(directory),
                "error": str(error),
                "stderr": list(getattr(error, "stderr", [])),
            })
            raise

        instance.descriptors = provider.apply_metadata(
            instance.descriptors, openclaw, self.cfg, instance.remote_names
        )
        runtime_names = manifest_mod.tool_names(instance.descriptors, instance.remote_names)
        try:
            manifest_mod.validate_declared(runtime_names, openclaw, "tools")
            hooks = self._register_contract(instance, plugin_id, openclaw, "hooks")
            providers = self._register_contract(instance, plugin_id, openclaw, "providers")
            channels = self._register_contract(instance, plugin_id, openclaw, "channels")
        except ValueError:
            instance.close()
            raise

        self.instances.append(instance)
        for descriptor in policy.exposed_tools(
            instance.descriptors, openclaw, self.cfg, instance.remote_names
        ):
            name = descriptor["name"]
            if name in self.registry:
                continue
            self.registry[name] = instance
            self.owners[name] = plugin_id
            self.descriptors.append(descriptor)
        for name in hooks:
            self.hook_owners.setdefault(name, []).append(plugin_id)
        for name in providers:
            self._add_contract_item(self.provider_registry, self.provider_owners, self.provider_descriptors, name, plugin_id, instance)
        for name in channels:
            self._add_contract_item(self.channel_registry, self.channel_owners, self.channel_descriptors, name, plugin_id, instance)
        mcp_operations = self._register_mcp(instance, openclaw, plugin_id)
        if openclaw and plugin_id in self.control:
            self.control[plugin_id]["runtime"] = {
                "tools": runtime_names,
                "hooks": hooks,
                "providers": providers,
                "channels": channels,
                "mcp": mcp_operations,
            }

    def tools(self) -> list[dict]:
        return list(self.descriptors)

    def control_plane(self) -> list[dict]:
        return [self.control[key] for key in sorted(self.control)]

    def providers(self) -> list[dict]:
        return list(self.provider_descriptors)

    def channels(self) -> list[dict]:
        return list(self.channel_descriptors)

    def hooks(self) -> list[dict]:
        return [{"name": name, "owners": owners} for name, owners in sorted(self.hook_owners.items())]

    def call(self, name: str, arguments: Any) -> dict:
        hooks = self.cfg["contracts"]["hooks"]
        payload = {"tool": name, "arguments": arguments}
        payload, blocked = self.run_hook(hooks["before_tool_call"], payload)
        if isinstance(blocked, dict) and blocked.get(hooks["block_field"]):
            reason = blocked.get(hooks["reason_field"]) or f"bloqueado pelo hook: {name}"
            return protocol.error_result(reason)
        arguments = payload.get("arguments", arguments)
        result = self._call_tool(name, arguments)
        _, after = self.run_hook(
            hooks["after_tool_call"],
            {"tool": name, "arguments": arguments, "result": result},
        )
        if isinstance(after, dict) and after.get("result") is not None:
            return after["result"]
        return result

    def _call_tool(self, name: str, arguments: Any) -> dict:
        instance = self.registry.get(name)
        if instance is None:
            raise KeyError(f"tool não encontrada: {name}")
        return instance.call(name, arguments, self.cfg)

    def run_hook(self, name: str, payload: dict) -> tuple[dict, dict | None]:
        hooks = self.cfg["contracts"]["hooks"]
        last = None
        for plugin_id in self.hook_owners.get(name, []):
            instance = self._instance_by_plugin_id(plugin_id)
            if instance is None:
                continue
            result = instance.call_contract(hooks["call_method"], {"name": name, "payload": payload})
            if result is None:
                continue
            last = result
            if isinstance(result, dict) and result.get(hooks["block_field"]):
                return payload, result
            if isinstance(result, dict) and "payload" in result and isinstance(result["payload"], dict):
                payload = result["payload"]
        return payload, last

    def call_provider(self, name: str, payload: dict) -> Any:
        providers = self.cfg["contracts"]["providers"]
        instance = self.provider_registry.get(name)
        if instance is None:
            raise KeyError(f"provider não encontrado: {name}")
        result = instance.call_contract(providers["call_method"], {"name": name, "payload": payload})
        return protocol.text_result("") if result is None else result

    def send_channel(self, name: str, message: dict) -> Any:
        channels = self.cfg["contracts"]["channels"]
        instance = self.channel_registry.get(name)
        if instance is None:
            raise KeyError(f"canal não encontrado: {name}")
        result = instance.call_contract(channels["send_method"], {"name": name, "message": message})
        return {"ok": True} if result is None else result

    def owner(self, name: str) -> str:
        return self.owners.get(name, "")

    def _register_contract(self, instance: provider.Provider, plugin_id: str, openclaw: dict | None, contract: str) -> list[str]:
        declared = [] if openclaw is None else openclaw.get("contracts", {}).get(contract, [])
        if not declared:
            return []
        cfg = self.cfg["contracts"][contract]
        names = instance.list_names(cfg["list_method"], cfg["list_key"])
        manifest_mod.validate_declared(names, openclaw, contract)
        return names

    def _register_mcp(
        self, instance: provider.Provider, openclaw: dict | None, plugin_id: str,
    ) -> list[str]:
        declared = [] if openclaw is None else openclaw.get("contracts", {}).get("mcp", [])
        contract = self.cfg["contracts"]["mcp"]
        available = instance.mcp_operations(self.cfg)
        if declared:
            unknown = [name for name in declared if name not in contract["operations"]]
            if unknown:
                raise ValueError(f"operação MCP desconhecida: {unknown[0]}")
            unavailable = [name for name in declared if name not in available and name != "cancelled"]
            if unavailable:
                raise ValueError(f"capacidade MCP não anunciada: {unavailable[0]}")
            operations = list(declared)
        else:
            operations = available
        for name in operations:
            self.mcp_registry.setdefault(name, instance)
            self.mcp_owners.setdefault(name, plugin_id)
        return operations

    def mcp_operations(self) -> list[dict]:
        return [{"operation": name, "owner": self.mcp_owners[name]} for name in sorted(self.mcp_registry)]

    def call_mcp(self, operation: str, params: dict | None = None) -> Any:
        contract = self.cfg["contracts"]["mcp"]
        if operation not in contract["operations"]:
            raise KeyError(f"operação MCP desconhecida: {operation}")
        instance = self.mcp_registry.get(operation)
        if instance is None:
            raise KeyError(f"operação MCP não encontrada: {operation}")
        return instance.call_mcp(operation, params or {}, self.cfg)

    def _add_contract_item(self, registry: dict, owners: dict, descriptors: list[dict], name: str, plugin_id: str, instance: provider.Provider) -> None:
        if name in registry:
            return
        registry[name] = instance
        owners[name] = plugin_id
        descriptors.append({"name": name, "owner": plugin_id})

    def _instance_by_plugin_id(self, plugin_id: str) -> provider.Provider | None:
        for instance in self.instances:
            if instance.runtime.get("id") == plugin_id:
                return instance
        return None

    def close(self) -> None:
        for instance in self.instances:
            instance.close()


def _on_startup(runtime: dict, openclaw: dict | None) -> bool:
    if runtime.get("activation", {}).get("onStartup"):
        return True
    return bool(openclaw and openclaw.get("activation", {}).get("onStartup"))
