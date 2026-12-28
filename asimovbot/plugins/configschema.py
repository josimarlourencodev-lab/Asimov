"""Validação mínima de configSchema e config de plugins."""

from __future__ import annotations

from asimovbot.collections import contains

TYPES = {"string", "integer", "number", "boolean", "array", "object", "null"}
SCALAR_CHECKS = {"string": str, "boolean": bool, "array": list, "object": dict}


def validate_schema(schema: dict) -> None:
    """Valida a forma do configSchema (subconjunto usado pelos manifestos)."""
    if not isinstance(schema, dict):
        raise ValueError("configSchema deve ser um objeto")
    if schema.get("type") not in (None, "object"):
        raise ValueError("configSchema.type deve ser object")
    properties = schema.get("properties", {})
    if not isinstance(properties, dict):
        raise ValueError("configSchema.properties deve ser um objeto")
    required = schema.get("required", [])
    if not isinstance(required, list) or not all(isinstance(key, str) for key in required):
        raise ValueError("configSchema.required deve ser uma lista de strings")
    additional = schema.get("additionalProperties", True)
    if not isinstance(additional, (bool, dict)):
        raise ValueError("configSchema.additionalProperties deve ser booleano ou objeto")
    for name, prop in properties.items():
        if not isinstance(prop, dict):
            raise ValueError(f"propriedade inválida no configSchema: {name}")
        if prop.get("type") not in (None, *TYPES):
            raise ValueError(f"tipo não suportado em {name}: {prop['type']}")
        if "enum" in prop and not isinstance(prop["enum"], list):
            raise ValueError(f"enum inválido em {name}")
        if "default" in prop:
            _check_value(prop["default"], prop, name)
    if additional is False:
        for key in required:
            if key not in properties:
                raise ValueError(f"campo obrigatório sem definição: {key}")


def validate_config(values: dict, schema: dict) -> dict:
    """Aplica defaults do schema e valida a config do plugin."""
    if not isinstance(values, dict):
        raise ValueError("config do plugin deve ser um objeto")
    properties = schema.get("properties", {})
    additional = schema.get("additionalProperties", True)
    result = {name: prop["default"] for name, prop in properties.items() if "default" in prop}
    result.update(values)
    for key, value in result.items():
        if key in properties:
            _check_value(value, properties[key], key)
        elif additional is False:
            raise ValueError(f"propriedade não permitida no config: {key}")
        elif isinstance(additional, dict):
            _check_value(value, additional, key)
    for key in schema.get("required", []):
        if key not in result:
            raise ValueError(f"config obrigatório ausente: {key}")
    return result


def _check_value(value: object, prop: dict, name: str) -> None:
    expected = prop.get("type")
    if expected and not _matches_type(value, expected):
        raise ValueError(f"tipo inválido em {name}: esperado {expected}")
    if "enum" in prop and not contains(prop["enum"], value):
        raise ValueError(f"valor fora do enum em {name}")


def _matches_type(value: object, expected: str) -> bool:
    if expected == "null":
        return value is None
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return isinstance(value, SCALAR_CHECKS[expected])
