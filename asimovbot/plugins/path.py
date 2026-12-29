"""Resolução do comando que inicia um adaptador."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path


def resolve_command(dir_path: Path, command: str) -> str:
    """Usa o interpretador atual quando command está vazio."""
    if not command:
        return sys.executable
    candidate = Path(command)
    if not candidate.is_absolute():
        local = dir_path / candidate
        if local.exists():
            candidate = local
    return shutil.which(str(candidate)) or str(candidate)


def resolve_args(dir_path: Path, args: list[str]) -> list[str]:
    """Resolve arquivos relativos na pasta do plugin; mantém flags como '-m'."""
    result = []
    for arg in args:
        candidate = Path(arg)
        local = dir_path / candidate
        result.append(str(local) if not candidate.is_absolute() and local.exists() else arg)
    return result
