"""Contextos de TLS mútuo para gateway e edge (somente biblioteca padrão)."""

from __future__ import annotations

import ssl


def server_context(cfg: dict) -> ssl.SSLContext | None:
    """Contexto do gateway, exigindo certificado de cliente assinado pela CA."""
    tls = cfg["tls"]
    if not any(tls.values()):
        return None
    _require(tls, ("cert_file", "key_file", "ca_file"), "gateway")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tls["cert_file"], tls["key_file"])
    context.load_verify_locations(tls["ca_file"])
    context.verify_mode = ssl.CERT_REQUIRED
    return context


def client_context(cfg: dict) -> ssl.SSLContext | None:
    """Contexto do edge com certificado próprio e verificação do servidor."""
    tls = cfg["tls"]
    if not any(tls.values()):
        return None
    _require(tls, ("ca_file", "client_cert_file", "client_key_file"), "edge")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(tls["ca_file"])
    context.load_cert_chain(tls["client_cert_file"], tls["client_key_file"])
    return context


def _require(tls: dict, fields: tuple[str, ...], side: str) -> None:
    missing = [name for name in fields if not tls.get(name)]
    if missing:
        raise ValueError(f"TLS mútuo no {side} requer: {', '.join(missing)}")
