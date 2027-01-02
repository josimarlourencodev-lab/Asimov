"""Validação de configSchema (subconjunto JSON Schema) e config de plugins."""

from __future__ import annotations

import copy
import re
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from typing import Any

from asimovbot import config
from asimovbot.collections import contains

TYPES = {"string", "integer", "number", "boolean", "array", "object", "null"}
SCALAR_CHECKS = {"string": str, "boolean": bool, "array": list, "object": dict}
COMPOSERS = ("allOf", "anyOf", "oneOf")
NUMBER_LIMITS = ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum")
SIZE_LIMITS = ("minLength", "maxLength", "minItems", "maxItems")


def validate_schema(schema: dict, cfg: dict | None = None) -> None:
    """Valida a forma do configSchema, incluindo composição, $ref e restrições."""
    cfg = cfg or config.load()
    if not isinstance(schema, dict):
        raise ValueError("configSchema deve ser um objeto")
    if schema.get("type") not in (None, "object"):
        raise ValueError("configSchema.type deve ser object")
    _validate_node(schema, schema, cfg, 0, frozenset(), frozenset())


def validate_config(values: dict, schema: dict, cfg: dict | None = None) -> dict:
    """Aplica defaults do schema e valida a config do plugin."""
    cfg = cfg or config.load()
    validate_schema(schema, cfg)
    if not isinstance(values, dict):
        raise ValueError("config do plugin deve ser um objeto")
    result = _defaults(schema, schema, cfg, frozenset())
    result.update(values)
    for key in _required(schema, schema, cfg, frozenset()):
        if key not in result:
            raise ValueError(f"config obrigatório ausente: {key}")
    result = _fill_nested_defaults(result, schema, schema, cfg, 0)
    _check_value(result, schema, schema, "", cfg, 0)
    return result


def _validate_node(
    node: Any, root: dict, cfg: dict, depth: int, stack: frozenset, refs: frozenset
) -> None:
    if depth > cfg["config_schema"]["max_depth"]:
        raise ValueError("configSchema muito profundo")
    if not isinstance(node, dict):
        raise ValueError("esquema inválido no configSchema")
    if "$ref" in node:
        ref = node["$ref"]
        if not isinstance(ref, str) or not ref.startswith("#"):
            raise ValueError(f"referência não local no configSchema: {ref}")
        if ref in refs:
            raise ValueError(f"referência circular no configSchema: {ref}")
        target = _resolve_ref(ref, root)
        if not isinstance(target, dict):
            raise ValueError(f"referência não aponta para esquema: {ref}")
        if id(target) in stack:
            return
        _validate_node(target, root, cfg, depth + 1, stack | {id(node)}, refs | {ref})
        return
    if id(node) in stack:
        return
    stack = stack | {id(node)}

    expected = node.get("type")
    if expected is not None:
        types = expected if isinstance(expected, list) else [expected]
        if not types or not all(isinstance(item, str) and item in TYPES for item in types):
            raise ValueError(f"tipo não suportado no configSchema: {expected}")

    properties = node.get("properties", {})
    if not isinstance(properties, dict):
        raise ValueError("configSchema.properties deve ser um objeto")
    required = node.get("required", [])
    if not isinstance(required, list) or not all(isinstance(key, str) for key in required):
        raise ValueError("configSchema.required deve ser uma lista de strings")
    additional = node.get("additionalProperties", True)
    if not isinstance(additional, (bool, dict)):
        raise ValueError("configSchema.additionalProperties deve ser booleano ou objeto")
    if additional is False:
        for key in required:
            if key not in properties:
                raise ValueError(f"campo obrigatório sem definição: {key}")

    for name, prop in properties.items():
        if not isinstance(prop, dict):
            raise ValueError(f"propriedade inválida no configSchema: {name}")
        _validate_node(prop, root, cfg, depth + 1, stack, frozenset())
    if isinstance(additional, dict):
        _validate_node(additional, root, cfg, depth + 1, stack, frozenset())

    if "enum" in node and not isinstance(node["enum"], list):
        raise ValueError("enum inválido no configSchema")
    if "pattern" in node:
        if not isinstance(node["pattern"], str):
            raise ValueError("pattern deve ser string no configSchema")
        try:
            _compile_pattern(node["pattern"])
        except re.error as error:
            raise ValueError(f"pattern inválido no configSchema: {error}") from error
    for key in NUMBER_LIMITS:
        if key in node and not _is_number(node[key]):
            raise ValueError(f"{key} deve ser numérico no configSchema")
    if "multipleOf" in node and (not _is_number(node["multipleOf"]) or node["multipleOf"] <= 0):
        raise ValueError("multipleOf deve ser numérico positivo no configSchema")
    for key in SIZE_LIMITS:
        if key in node and (not isinstance(node[key], int) or isinstance(node[key], bool) or node[key] < 0):
            raise ValueError(f"{key} deve ser inteiro não negativo no configSchema")
    if "minLength" in node and "maxLength" in node and node["minLength"] > node["maxLength"]:
        raise ValueError("minLength maior que maxLength no configSchema")
    if "minItems" in node and "maxItems" in node and node["minItems"] > node["maxItems"]:
        raise ValueError("minItems maior que maxItems no configSchema")
    if "uniqueItems" in node and not isinstance(node["uniqueItems"], bool):
        raise ValueError("uniqueItems deve ser booleano no configSchema")

    if "items" in node:
        items = node["items"]
        branches = items if isinstance(items, list) else [items]
        if not branches:
            raise ValueError("items inválido no configSchema")
        for branch in branches:
            _validate_node(branch, root, cfg, depth + 1, stack, frozenset())
    for key in COMPOSERS:
        if key in node:
            branches = node[key]
            if not isinstance(branches, list) or not branches:
                raise ValueError(f"{key} deve ser uma lista de esquemas")
            for branch in branches:
                _validate_node(branch, root, cfg, depth + 1, stack, frozenset())
    if "default" in node:
        _check_value(node["default"], node, root, "default", cfg, depth + 1)


def _check_value(
    value: object, node: dict, root: dict, name: str, cfg: dict, depth: int = 0
) -> None:
    if depth > cfg["config_schema"]["max_depth"]:
        raise ValueError(f"configSchema muito profundo em {name}")
    if "$ref" in node:
        _check_value(value, _resolve_ref(node["$ref"], root), root, name, cfg, depth + 1)
        return
    expected = node.get("type")
    if expected is not None:
        types = expected if isinstance(expected, list) else [expected]
        if not any(_matches_type(value, item) for item in types):
            raise ValueError(f"tipo inválido em {name}: esperado {expected}")
    if "const" in node and value != node["const"]:
        raise ValueError(f"valor constante inválido em {name}")
    if "enum" in node and not contains(node["enum"], value):
        raise ValueError(f"valor fora do enum em {name}")
    if isinstance(value, str):
        _check_string(value, node, name)
    if _is_number(value):
        _check_number(value, node, name)
    if isinstance(value, list):
        _check_array(value, node, root, name, cfg, depth)
    if isinstance(value, dict):
        _check_object(value, node, root, name, cfg, depth)
    if "allOf" in node:
        for branch in node["allOf"]:
            _check_value(value, branch, root, name, cfg, depth + 1)
    for key in ("anyOf", "oneOf"):
        if key in node:
            matches = sum(1 for branch in node[key] if _matches(value, branch, root, cfg, depth + 1))
            if (key == "anyOf" and matches == 0) or (key == "oneOf" and matches != 1):
                raise ValueError(f"valor não atende {key} em {name}")


def _matches(value: object, node: dict, root: dict, cfg: dict, depth: int) -> bool:
    try:
        _check_value(value, node, root, "config", cfg, depth)
    except ValueError:
        return False
    return True


def _check_string(value: str, node: dict, name: str) -> None:
    if "pattern" in node and not _compile_pattern(node["pattern"]).search(value):
        raise ValueError(f"valor fora do padrão em {name}")
    if "minLength" in node and len(value) < node["minLength"]:
        raise ValueError(f"string curta demais em {name}")
    if "maxLength" in node and len(value) > node["maxLength"]:
        raise ValueError(f"string longa demais em {name}")


def _check_number(value: int | float, node: dict, name: str) -> None:
    if "minimum" in node and value < node["minimum"]:
        raise ValueError(f"valor abaixo do mínimo em {name}")
    if "maximum" in node and value > node["maximum"]:
        raise ValueError(f"valor acima do máximo em {name}")
    if "exclusiveMinimum" in node and value <= node["exclusiveMinimum"]:
        raise ValueError(f"valor não superior ao mínimo em {name}")
    if "exclusiveMaximum" in node and value >= node["exclusiveMaximum"]:
        raise ValueError(f"valor não inferior ao máximo em {name}")
    if "multipleOf" in node and not _is_multiple(value, node["multipleOf"]):
        raise ValueError(f"valor não múltiplo em {name}")


def _check_array(value: list, node: dict, root: dict, name: str, cfg: dict, depth: int) -> None:
    if "minItems" in node and len(value) < node["minItems"]:
        raise ValueError(f"array curto demais em {name}")
    if "maxItems" in node and len(value) > node["maxItems"]:
        raise ValueError(f"array longo demais em {name}")
    if node.get("uniqueItems"):
        encoded = [repr(item) for item in value]
        if len(set(encoded)) != len(encoded):
            raise ValueError(f"itens duplicados em {name}")
    if "items" not in node:
        return
    items = node["items"]
    for index, item in enumerate(value):
        if isinstance(items, list):
            if index < len(items):
                _check_value(item, items[index], root, f"{name}[{index}]", cfg, depth + 1)
        else:
            _check_value(item, items, root, f"{name}[{index}]", cfg, depth + 1)


def _check_object(value: dict, node: dict, root: dict, name: str, cfg: dict, depth: int) -> None:
    properties = node.get("properties", {})
    additional = node.get("additionalProperties", True)
    for key in node.get("required", []):
        if key not in value:
            raise ValueError(f"campo obrigatório ausente em {name}: {key}")
    for key, item in value.items():
        field = key if not name else f"{name}.{key}"
        if key in properties:
            _check_value(item, properties[key], root, field, cfg, depth + 1)
        elif additional is False:
            raise ValueError(f"propriedade não permitida em {field}")
        elif isinstance(additional, dict):
            _check_value(item, additional, root, field, cfg, depth + 1)


def _defaults(node: dict, root: dict, cfg: dict, seen: frozenset) -> dict:
    if "$ref" in node:
        ref = node["$ref"]
        if ref not in seen:
            return _defaults(_resolve_ref(ref, root), root, cfg, seen | {ref})
    result: dict = {}
    for branch in node.get("allOf", []):
        result.update(_defaults(branch, root, cfg, seen))
    for key, prop in node.get("properties", {}).items():
        target = _resolve_prop(prop, root)
        if isinstance(target, dict) and "default" in target:
            result[key] = copy.deepcopy(target["default"])
    return result


def _required(node: dict, root: dict, cfg: dict, seen: frozenset) -> list[str]:
    if "$ref" in node:
        ref = node["$ref"]
        if ref not in seen:
            return _required(_resolve_ref(ref, root), root, cfg, seen | {ref})
    keys = list(node.get("required", []))
    for branch in node.get("allOf", []):
        keys.extend(_required(branch, root, cfg, seen))
    return keys


def _resolve_prop(prop: Any, root: dict) -> Any:
    seen: set[str] = set()
    while isinstance(prop, dict) and "$ref" in prop:
        ref = prop["$ref"]
        if not isinstance(ref, str) or ref in seen:
            return None
        seen.add(ref)
        prop = _resolve_ref(ref, root)
    return prop


def _fill_nested_defaults(value: Any, node: dict, root: dict, cfg: dict, depth: int) -> Any:
    if depth > cfg["config_schema"]["max_depth"]:
        return value
    if "$ref" in node:
        return _fill_nested_defaults(value, _resolve_ref(node["$ref"], root), root, cfg, depth + 1)
    properties: dict = {}
    for branch in node.get("allOf", []):
        properties.update(_effective_properties(branch, root, cfg, depth + 1))
    properties.update(node.get("properties", {}))
    if isinstance(value, dict):
        for key, default in _defaults({"properties": properties}, root, cfg, frozenset()).items():
            value.setdefault(key, copy.deepcopy(default))
        for key, item in value.items():
            if isinstance(item, (dict, list)) and key in properties:
                value[key] = _fill_nested_defaults(item, properties[key], root, cfg, depth + 1)
    elif isinstance(value, list) and isinstance(node.get("items"), dict):
        return [_fill_nested_defaults(item, node["items"], root, cfg, depth + 1) for item in value]
    return value


def _effective_properties(node: dict, root: dict, cfg: dict, depth: int) -> dict:
    if depth > cfg["config_schema"]["max_depth"]:
        return {}
    if "$ref" in node:
        return _effective_properties(_resolve_ref(node["$ref"], root), root, cfg, depth + 1)
    result: dict = {}
    for branch in node.get("allOf", []):
        result.update(_effective_properties(branch, root, cfg, depth + 1))
    result.update(node.get("properties", {}))
    return result


def _resolve_ref(ref: str, root: dict) -> Any:
    if ref == "#":
        return root
    if not ref.startswith("#/"):
        raise ValueError(f"referência não local no configSchema: {ref}")
    node: Any = root
    for raw in ref[2:].split("/"):
        token = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and token in node:
            node = node[token]
        elif isinstance(node, list) and token.isdigit() and int(token) < len(node):
            node = node[int(token)]
        else:
            raise ValueError(f"referência não encontrada no configSchema: {ref}")
    return node


def _compile_pattern(pattern: str):
    return _compile_cached(pattern)


@lru_cache(maxsize=128)
def _compile_cached(pattern: str):
    return re.compile(pattern)


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_multiple(value: int | float, divisor: int | float) -> bool:
    try:
        return Decimal(str(value)) % Decimal(str(divisor)) == 0
    except (InvalidOperation, ZeroDivisionError):
        return False


def _matches_type(value: object, expected: str) -> bool:
    if expected == "null":
        return value is None
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return _is_number(value)
    return isinstance(value, SCALAR_CHECKS[expected])
