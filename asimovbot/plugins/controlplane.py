"""Validação das declarações de control plane do manifesto OpenClaw."""

from __future__ import annotations

IDENTITY_STRINGS = ("name", "description", "version")


def inspect(manifest: dict, cfg: dict) -> dict:
    """Valida identidade, contracts e activation sem executar o plugin."""
    contracts = _contracts(manifest)
    activation = _activation(manifest)
    supported = cfg["plugin"]["supported_contracts"]
    summary = {
        "id": manifest["id"],
        "contracts": contracts,
        "activation": activation,
        "unsupported": [key for key in sorted(contracts) if key not in supported and contracts[key]],
    }
    for field in IDENTITY_STRINGS:
        value = manifest.get(field)
        if value is not None and not isinstance(value, str):
            raise ValueError(f"{field} deve ser string no manifesto OpenClaw")
        summary[field] = value or ""
    categories = manifest.get("categories", [])
    if not isinstance(categories, list) or not all(isinstance(item, str) for item in categories):
        raise ValueError("categories deve ser uma lista de strings")
    summary["categories"] = categories
    return summary


def _contracts(manifest: dict) -> dict:
    raw = manifest.get("contracts", {})
    if not isinstance(raw, dict):
        raise ValueError("contracts deve ser um objeto")
    result = {}
    for key, items in raw.items():
        if not isinstance(items, list) or not all(isinstance(item, str) and item.strip() for item in items):
            raise ValueError(f"contracts.{key} deve ser uma lista de nomes")
        if len(set(items)) != len(items):
            raise ValueError(f"nomes duplicados em contracts.{key}")
        result[key] = list(items)
    return result


def _activation(manifest: dict) -> dict:
    raw = manifest.get("activation", {})
    if not isinstance(raw, dict):
        raise ValueError("activation deve ser um objeto")
    on_startup = raw.get("onStartup", False)
    if not isinstance(on_startup, bool):
        raise ValueError("activation.onStartup deve ser booleano")
    events = raw.get("events", [])
    if not isinstance(events, list) or not all(isinstance(item, str) for item in events):
        raise ValueError("activation.events deve ser uma lista de strings")
    return {"onStartup": on_startup, "events": list(events)}
