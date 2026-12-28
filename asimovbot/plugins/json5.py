"""Leitura de um subconjunto de JSON5 para manifestos de plugins."""

from __future__ import annotations

import json

LITERALS = {"true", "false", "null"}
IDENT_START = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_$")
IDENT_PART = IDENT_START | set("0123456789")
NUMBER_PART = set("0123456789+-.eExX")


def loads(text: str) -> dict:
    """Aceita comentários, vírgula trailing, chaves sem aspas e aspas simples."""
    return json.loads(to_json(text))


def to_json(text: str) -> str:
    """Converte JSON5 para JSON válido sem tocar no conteúdo das strings."""
    out: list[str] = []
    i = 0
    size = len(text)
    while i < size:
        char = text[i]
        if char in "\"'":
            token, i = _string(text, i)
            out.append(token)
            continue
        if char == "/" and text.startswith("//", i):
            i = _line_comment(text, i)
            out.append(" ")
            continue
        if char == "/" and text.startswith("/*", i):
            i = _block_comment(text, i)
            out.append(" ")
            continue
        if char == "," and _trailing(text, i + 1):
            i += 1
            out.append(" ")
            continue
        if char in IDENT_START:
            j = i + 1
            while j < size and text[j] in IDENT_PART:
                j += 1
            word = text[i:j]
            out.append(word if word in LITERALS else json.dumps(word))
            i = j
            continue
        if char in NUMBER_PART:
            j = i + 1
            while j < size and text[j] in NUMBER_PART:
                j += 1
            out.append(text[i:j])
            i = j
            continue
        out.append(char)
        i += 1
    return "".join(out)


def _string(text: str, start: int) -> tuple[str, int]:
    quote = text[start]
    out = ['"']
    i = start + 1
    size = len(text)
    while i < size:
        char = text[i]
        if char == "\\" and i + 1 < size:
            escaped = text[i + 1]
            if escaped == "'":
                out.append("'")
            elif escaped == '"':
                out.append('\\"')
            else:
                out.append("\\" + escaped)
            i += 2
            continue
        if char == quote:
            out.append('"')
            return "".join(out), i + 1
        if char == '"':
            out.append('\\"')
        elif char == "\n":
            out.append("\\n")
        elif char == "\r":
            out.append("\\r")
        else:
            out.append(char)
        i += 1
    raise ValueError("string não fechada no manifesto")


def _line_comment(text: str, start: int) -> int:
    end = text.find("\n", start + 2)
    return len(text) if end < 0 else end


def _block_comment(text: str, start: int) -> int:
    end = text.find("*/", start + 2)
    if end < 0:
        raise ValueError("comentário não fechado no manifesto")
    return end + 2


def _trailing(text: str, start: int) -> bool:
    i = start
    size = len(text)
    while i < size:
        if text[i].isspace():
            i += 1
        elif text.startswith("//", i):
            i = _line_comment(text, i)
        elif text.startswith("/*", i):
            i = _block_comment(text, i)
        else:
            return text[i] in "}]"
    return False
