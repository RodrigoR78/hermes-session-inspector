"""The /stats route, with fake Hermes services. Same run command as test_plugin.py."""

import importlib.util
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("inspector_api", ROOT / "dashboard" / "plugin_api.py")
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)


def usage(n):
    return SimpleNamespace(**dict.fromkeys(api.USAGE, n))


class Stats(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        chain = {"a": ("a", "b"), "b": ("a", "b")}
        rows = {"a": usage(1), "b": usage(2)}
        sessions = SimpleNamespace(lineage=lambda i: chain.get(i, ()), usage=rows.get)
        bound = SimpleNamespace(sessions=sessions, data_dir=Path(tmp.name))
        self.store = api._store.Store(Path(tmp.name) / "stats.db")
        app = FastAPI()
        app.include_router(api.dashboard_backend.build_router(SimpleNamespace(services=bound)))
        self.client = TestClient(app)

    def test_sums_a_compressed_conversation(self):
        self.store.add("a", calls=1, tool_ms=5)
        self.store.add("b", calls=2, tool_ms=7)
        body = self.client.get("/stats", params={"session_id": "b"}).json()
        self.assertEqual(body["stored"]["api_calls"], 3)
        self.assertEqual((body["tracked"]["calls"], body["tracked"]["tool_ms"]), (3, 12))

    def test_unknown_session_and_bad_input(self):
        body = self.client.get("/stats", params={"session_id": "nope' OR 1=1"}).json()
        self.assertIsNone(body["tracked"])
        self.assertIsNone(body["stored"])
        self.assertEqual(self.client.get("/stats").status_code, 422)


if __name__ == "__main__":
    unittest.main()
