import json
import tempfile
import unittest
from pathlib import Path

from asimovbot import config
from asimovbot.httpapi.edgequeue import EdgeQueue


class EdgeQueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = config.load()
        self.cfg["data_dir"] = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_pending_tasks_survive_restart(self):
        queue = EdgeQueue(self.cfg)
        first = queue.enqueue({"node_id": "edge-1", "payload_json": '{"tool":"local.info"}'})
        second = queue.enqueue({"node_id": "edge-2", "payload_json": '{"tool":"local.exec"}'})
        queue.register("edge-1")

        restarted = EdgeQueue(self.cfg)
        self.assertEqual(restarted.next_task("edge-1")["id"], first["id"])
        self.assertEqual(restarted.next_task("edge-2")["id"], second["id"])
        self.assertIsNone(restarted.next_task("edge-1"))
        self.assertEqual(restarted.nodes(), ["edge-1"])
        self.assertEqual((Path(self.tmp.name) / self.cfg["data_files"]["edge_tasks"]).exists(), True)

    def test_running_task_is_requeued_on_restart(self):
        queue = EdgeQueue(self.cfg)
        task = queue.enqueue({"node_id": "edge-1", "payload_json": "{}"})
        self.assertEqual(queue.next_task("edge-1")["status"], "running")

        restarted = EdgeQueue(self.cfg)
        recovered = restarted.next_task("edge-1")
        self.assertEqual(recovered["id"], task["id"])
        self.assertEqual(recovered["status"], "running")

    def test_results_and_status_survive_restart(self):
        queue = EdgeQueue(self.cfg)
        task = queue.enqueue({"node_id": "edge-1", "payload_json": "{}"})
        queue.next_task("edge-1")
        queue.report(task["id"], {"node_id": "edge-1", "ok": True, "output": "pronto"})

        restarted = EdgeQueue(self.cfg)
        self.assertEqual(restarted.result(task["id"])["output"], "pronto")
        self.assertIsNone(restarted.next_task("edge-1"))
        new_task = restarted.enqueue({"node_id": "edge-1", "payload_json": "{}"})
        self.assertEqual(new_task["id"], "task-2")

    def test_recovers_from_corrupt_file(self):
        path = Path(self.tmp.name) / self.cfg["data_files"]["edge_tasks"]
        path.write_text("{invalido", encoding="utf-8")
        queue = EdgeQueue(self.cfg)
        self.assertEqual(queue.enqueue({"node_id": "edge-1"})["id"], "task-1")
        self.assertEqual(EdgeQueue(self.cfg).next_task("edge-1")["id"], "task-1")

    def test_state_file_is_valid_json(self):
        queue = EdgeQueue(self.cfg)
        queue.enqueue({"node_id": "edge-1", "payload_json": "{}"})
        path = Path(self.tmp.name) / self.cfg["data_files"]["edge_tasks"]
        state = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(state["seq"], 1)
        self.assertEqual(state["tasks"]["task-1"]["status"], "pending")


if __name__ == "__main__":
    unittest.main()
