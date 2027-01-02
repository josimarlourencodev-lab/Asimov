import json
import os
import shutil
import ssl
import subprocess
import tempfile
import threading
import unittest
from unittest import mock
import urllib.error
import urllib.request
from pathlib import Path
from wsgiref.simple_server import make_server

from asimovbot import config, tlsconfig
from asimovbot.edge import Edge


def _openssl(*args: str) -> None:
    subprocess.run(["openssl", *args], check=True, capture_output=True)


def _certificates(directory: Path) -> dict[str, str]:
    ca_key = directory / "ca.key"
    ca_crt = directory / "ca.crt"
    _openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
             "-keyout", str(ca_key), "-out", str(ca_crt), "-subj", "/CN=Test CA")

    def sign(name: str, extfile: Path | None = None) -> tuple[Path, Path]:
        key = directory / f"{name}.key"
        csr = directory / f"{name}.csr"
        crt = directory / f"{name}.crt"
        _openssl("req", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key),
                 "-out", str(csr), "-subj", f"/CN={name}")
        command = ["x509", "-req", "-in", str(csr), "-CA", str(ca_crt),
                   "-CAkey", str(ca_key), "-CAcreateserial", "-out", str(crt), "-days", "1"]
        if extfile is not None:
            command.extend(["-extfile", str(extfile)])
        _openssl(*command)
        return crt, key

    server_ext = directory / "server.ext"
    server_ext.write_text("subjectAltName=DNS:localhost,IP:127.0.0.1\n", encoding="utf-8")
    server_crt, server_key = sign("localhost", server_ext)
    client_crt, client_key = sign("edge-1")
    return {
        "cert_file": str(server_crt),
        "key_file": str(server_key),
        "ca_file": str(ca_crt),
        "client_cert_file": str(client_crt),
        "client_key_file": str(client_key),
    }


class TlsConfigTests(unittest.TestCase):
    def setUp(self):
        self.cfg = config.load()

    def test_disabled_by_default(self):
        self.assertIsNone(tlsconfig.server_context(self.cfg))
        self.assertIsNone(tlsconfig.client_context(self.cfg))
        self.assertIsNone(Edge(self.cfg).context)

    def test_server_requires_ca_to_verify_clients(self):
        self.cfg["tls"]["cert_file"] = "server.crt"
        self.cfg["tls"]["key_file"] = "server.key"
        with self.assertRaisesRegex(ValueError, "ca_file"):
            tlsconfig.server_context(self.cfg)

    def test_client_requires_own_certificate(self):
        self.cfg["tls"]["ca_file"] = "ca.crt"
        with self.assertRaisesRegex(ValueError, "client_cert_file"):
            tlsconfig.client_context(self.cfg)

    def test_https_url_requires_mutual_tls(self):
        self.cfg["gateway_url"] = "https://localhost:8443"
        with self.assertRaisesRegex(ValueError, "TLS mútuo"):
            Edge(self.cfg)

    def test_env_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "ca.crt")
            with mock.patch.dict(os.environ, {"TLS_CA_FILE": path}):
                cfg = config.load()
            self.assertEqual(cfg["tls"]["ca_file"], path)


@unittest.skipUnless(shutil.which("openssl"), "openssl indisponível")
class TlsIntegrationTests(unittest.TestCase):
    def test_mutual_tls_allows_authorized_edge_and_rejects_client_without_cert(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = _certificates(Path(tmp))
            cfg = config.load()
            cfg["tls"].update(paths)
            server_ctx = tlsconfig.server_context(cfg)
            self.assertEqual(server_ctx.verify_mode, ssl.CERT_REQUIRED)

            def app(environ, start_response):
                body = json.dumps({"ok": True}).encode("utf-8")
                start_response("200 OK", [("Content-Type", "application/json"), ("Content-Length", str(len(body)))])
                return [body]

            httpd = make_server("127.0.0.1", 0, app)
            httpd.socket = server_ctx.wrap_socket(httpd.socket, server_side=True)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                port = httpd.server_address[1]
                edge_cfg = config.load()
                edge_cfg["tls"].update(paths)
                edge_cfg["gateway_url"] = f"https://127.0.0.1:{port}"
                agent = Edge(edge_cfg)
                self.assertEqual(agent.post("/healthz", {}), {"ok": True})

                client_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                client_ctx.load_verify_locations(paths["ca_file"])
                with self.assertRaises((urllib.error.URLError, ssl.SSLError)):
                    urllib.request.urlopen(f"https://127.0.0.1:{port}/healthz", context=client_ctx)
            finally:
                httpd.shutdown()
                httpd.server_close()
                thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
