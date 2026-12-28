"""Filtro de exposição de ferramentas conforme tool_policy."""

from __future__ import annotations

from asimovbot.collections import contains


def exposed_tools(
    descriptors: list[dict], manifest: dict | None, cfg: dict, remote_names: dict | None = None
) -> list[dict]:
    return [item for item in descriptors if can_expose(item, manifest, cfg, remote_names)]


def can_expose(
    descriptor: dict, manifest: dict | None, cfg: dict, remote_names: dict | None = None
) -> bool:
    policy = cfg["tool_policy"]
    exposed = descriptor["name"]
    canonical = (remote_names or {}).get(exposed, exposed)
    if contains(policy["deny"], exposed):
        return False
    if manifest is not None:
        declared = manifest.get("contracts", {}).get("tools", [])
        if not contains(declared, canonical):
            return False
    if policy["allow"] and not contains(policy["allow"], exposed):
        return False
    if descriptor.get("optional") and not policy["optional_allow"]:
        return False
    return True
