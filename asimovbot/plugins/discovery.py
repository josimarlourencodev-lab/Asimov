"""Descoberta de plugins e inferência do descritor de execução ausente."""

from __future__ import annotations

from pathlib import Path

from asimovbot.plugins import manifest as manifest_mod


def directories(root: Path, cfg: dict) -> list[Path]:
    """Diretórios com manifesto OpenClaw e/ou descritor híbrido, sem duplicatas."""
    names = (cfg["plugin"]["manifest_file"], cfg["plugin"]["openclaw_manifest_file"])
    found = {path.parent for name in names for path in root.rglob(name)}
    return sorted(found)


def runtime_for(directory: Path, cfg: dict) -> dict | None:
    """Lê o descritor de execução ou infere um a partir do manifesto OpenClaw."""
    runtime = manifest_mod.load_runtime(directory, cfg)
    if runtime is not None:
        return runtime
    filename = cfg["plugin"]["openclaw_manifest_file"]
    if not (directory / filename).exists():
        return None
    openclaw = manifest_mod.load_openclaw(directory, filename, cfg)
    return infer_runtime(directory, openclaw, cfg)


def infer_runtime(directory: Path, openclaw: dict, cfg: dict) -> dict:
    """Infere `kind`, comando e argumentos pelos arquivos do diretório do plugin."""
    plugin = cfg["plugin"]
    infer = plugin["infer"]
    bridge = directory / infer["esm_bridge"]
    if bridge.exists():
        entry = _first_existing(directory, infer["esm_entries"])
        if entry is None:
            raise ValueError(f"ponte ESM sem arquivo de plugin em {directory}")
        runtime = {
            "id": openclaw["id"],
            "kind": plugin["kind_esm"],
            "manifest": plugin["openclaw_manifest_file"],
            "command": infer["esm_command"],
            "args": [bridge.name, entry],
            "activation": openclaw.get("activation", {}),
        }
    else:
        entry = _first_existing(directory, infer["python_entries"])
        if entry is None:
            raise ValueError(f"sem arquivo de entrada para inferir execução em {directory}")
        runtime = {
            "id": openclaw["id"],
            "kind": plugin["kind_mcp"],
            "manifest": plugin["openclaw_manifest_file"],
            "command": "",
            "args": [entry],
            "activation": openclaw.get("activation", {}),
        }
    manifest_mod.apply_defaults(runtime, cfg)
    return runtime


def _first_existing(directory: Path, names: list[str]) -> str | None:
    for name in names:
        if (directory / name).exists():
            return name
    return None
