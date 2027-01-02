"""Leitura de JSON5 (RFC) para manifestos de plugins."""

from __future__ import annotations

import json
import unicodedata

LITERALS = {"true", "false", "null", "NaN", "Infinity"}
LINE_TERMINATORS = ("\r\n", "\n", "\r", "\u2028", "\u2029")
HEX_DIGITS = set("0123456789abcdefABCDEF")
DEC_DIGITS = set("0123456789")
ESCAPES = set("'\"\\bfnrtv0")
LINE_CONTINUATIONS = ("\r\n", "\n", "\r", "\u2028", "\u2029")


def loads(text: str) -> dict:
    """Aceita JSON5 completo (inclui NaN/Infinity, hex, Unicode e strings multilinha)."""
    return json.loads(to_json(text))


def to_json(text: str) -> str:
    """Converte JSON5 para texto aceito por json.loads sem tocar no conteúdo das strings."""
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
        if _ident_start(char):
            j = i + 1
            while j < size and _ident_part(text[j]):
                j += 1
            word = text[i:j]
            out.append(word if word in LITERALS else json.dumps(word, ensure_ascii=False))
            i = j
            continue
        if char in "+-.0123456789":
            token, i = _number(text, i)
            out.append(token)
            continue
        out.append(char)
        i += 1
    return "".join(out)


def _ident_start(char: str) -> bool:
    return char in "_$" or unicodedata.category(char) in ("Lu", "Ll", "Lt", "Lm", "Lo", "Nl")


def _ident_part(char: str) -> bool:
    return _ident_start(char) or unicodedata.category(char) in ("Mn", "Mc", "Nd", "Pc") or char in "\u200c\u200d"


def _number(text: str, start: int) -> tuple[str, int]:
    i = start
    size = len(text)
    sign = ""
    if text[i] in "+-":
        sign = text[i]
        i += 1
    if text.startswith("Infinity", i):
        return ("-" if sign == "-" else "") + "Infinity", i + len("Infinity")
    if text.startswith("NaN", i):
        if sign:
            raise ValueError("NaN não aceita sinal no manifesto")
        return "NaN", i + 3
    if text.startswith(("0x", "0X"), i):
        j = i + 2
        digits_start = j
        while j < size and text[j] in HEX_DIGITS:
            j += 1
        if j == digits_start:
            raise ValueError("número hexadecimal inválido no manifesto")
        value = int(text[digits_start:j], 16)
        token = str(value if sign != "-" else -value)
        return token, _number_end(text, j, token)

    int_start = i
    while i < size and text[i] in DEC_DIGITS:
        i += 1
    int_part = text[int_start:i]
    frac_part = ""
    if i < size and text[i] == ".":
        i += 1
        frac_start = i
        while i < size and text[i] in DEC_DIGITS:
            i += 1
        frac_part = text[frac_start:i]
    if not int_part and not frac_part:
        raise ValueError("número inválido no manifesto")
    exp_part = ""
    if i < size and text[i] in "eE":
        exp_start = i
        i += 1
        if i < size and text[i] in "+-":
            i += 1
        exp_digits_start = i
        while i < size and text[i] in DEC_DIGITS:
            i += 1
        if i == exp_digits_start:
            raise ValueError("expoente inválido no manifesto")
        exp_part = text[exp_start:i]
    if int_part:
        body = int_part + ("." + frac_part if frac_part else "")
    else:
        body = "0." + frac_part
    token = sign + body + exp_part
    if token.startswith("+"):
        token = token[1:]
    return token, _number_end(text, i, token)


def _number_end(text: str, i: int, token: str) -> int:
    if i < len(text) and _ident_start(text[i]):
        raise ValueError(f"número inválido no manifesto: {token}")
    return i


def _string(text: str, start: int) -> tuple[str, int]:
    quote = text[start]
    out = ['"']
    i = start + 1
    size = len(text)
    while i < size:
        char = text[i]
        if char == "\\" and i + 1 < size:
            escaped = text[i + 1]
            if any(text.startswith(term, i + 1) for term in LINE_CONTINUATIONS):
                for term in LINE_CONTINUATIONS:
                    if text.startswith(term, i + 1):
                        i += 1 + len(term)
                        break
                continue
            if escaped == "'":
                out.append("'")
            elif escaped == "/":
                out.append("/")
            elif escaped == '"':
                out.append('\\"')
            elif escaped == "v":
                out.append("\\u000b")
            elif escaped == "0":
                if i + 2 < size and text[i + 2] in DEC_DIGITS:
                    raise ValueError("escape octal inválido no manifesto")
                out.append("\\u0000")
            elif escaped == "x":
                digits = text[i + 2 : i + 4]
                if len(digits) != 2 or any(digit not in HEX_DIGITS for digit in digits):
                    raise ValueError("escape hexadecimal inválido no manifesto")
                out.append("\\u00" + digits.lower())
                i += 2
            elif escaped in ESCAPES:
                out.append("\\" + escaped)
            else:
                raise ValueError(f"escape inválido no manifesto: \\{escaped}")
            i += 2
            continue
        if char == quote:
            out.append('"')
            return "".join(out), i + 1
        if char == '"':
            out.append('\\"')
        elif text.startswith("\r\n", i):
            out.append("\\n")
            i += 1
        elif char in ("\n", "\r", "\u2028", "\u2029"):
            out.append("\\n")
        else:
            out.append(char)
        i += 1
    raise ValueError("string não fechada no manifesto")


def _line_comment(text: str, start: int) -> int:
    for term in LINE_TERMINATORS:
        pos = text.find(term, start + 2)
        if pos >= 0:
            return pos
    return len(text)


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
