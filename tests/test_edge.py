import unittest
from unittest import mock

from asimovbot import config
from asimovbot.edge import Edge


class EdgeTests(unittest.TestCase):
    def setUp(self):
        self.cfg = config.load()
        self.agent = Edge(self.cfg)

    def test_local_info(self):
        payload = '{"tool": "local.info", "args": {}}'
        answer = self.agent.execute({"payload_json": payload})
        self.assertTrue(answer["ok"])
        self.assertIn("hostname=", answer["output"])
        self.assertIn("os=", answer["output"])

    def test_local_exec_respects_allowlist(self):
        allowed = '{"tool": "local.exec", "args": {"command": "hostname"}}'
        answer = self.agent.execute({"payload_json": allowed})
        self.assertTrue(answer["ok"])
        self.assertTrue(answer["output"].strip())

        blocked = '{"tool": "local.exec", "args": {"command": "comando_inexistente"}}'
        answer = self.agent.execute({"payload_json": blocked})
        self.assertFalse(answer["ok"])
        self.assertEqual(answer["error"], "comando não permitido")

    def test_invalid_payload(self):
        answer = self.agent.execute({"payload_json": "{"})
        self.assertFalse(answer["ok"])
        self.assertTrue(answer["error"])

    def test_sends_token_header(self):
        self.cfg["token"] = "segredo"
        agent = Edge(self.cfg)
        with mock.patch("urllib.request.urlopen") as urlopen:
            urlopen.return_value.__enter__.return_value.read.return_value = b'{"ok": true}'
            self.assertEqual(agent.post("/edge/register", {"node_id": "edge-1"}), {"ok": True})
            request = urlopen.call_args[0][0]
            self.assertEqual(request.get_header("Authorization"), "Bearer segredo")


if __name__ == "__main__":
    unittest.main()
