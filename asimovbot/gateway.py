"""Entrada do gateway: sobe o servidor HTTP e carrega os plugins."""

from __future__ import annotations

import logging
import os
from wsgiref.simple_server import make_server

from asimovbot import config
from asimovbot.core.engine import Engine
from asimovbot.httpapi.server import Server
from asimovbot.plugins.manager import Manager
from asimovbot.tlsconfig import server_context


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    cfg = config.load()
    os.makedirs(cfg["data_dir"], exist_ok=True)
    manager = Manager(cfg)
    try:
        manager.load()
    except Exception:
        for item in manager.startup_errors:
            logging.error("falha ao carregar plugin %s (%s): %s", item["id"], item["directory"], item["error"])
            for line in item["stderr"]:
                logging.error("  stderr: %s", line)
        raise
    engine = Engine(cfg, manager)
    app = Server(cfg, engine, manager)

    host, _, port = cfg["listen"].rpartition(":")
    httpd = make_server(host or "0.0.0.0", int(port), app)
    context = server_context(cfg)
    if context is not None:
        httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
    logging.info("gateway Python em %s (tls=%s)", cfg["listen"], context is not None)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        manager.close()


if __name__ == "__main__":
    main()
