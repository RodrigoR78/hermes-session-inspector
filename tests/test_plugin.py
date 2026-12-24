"""Run with Hermes' Python from the plugin folder: python -m unittest discover -s tests"""

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("inspector", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
inspector = importlib.util.module_from_spec(spec)
sys.modules["inspector"] = inspector
spec.loader.exec_module(inspector)

from hermes_sdk import model, session, tool  # noqa: E402
from hermes_sdk.hooks import ApiReceived, ApiSending, Compacted, SessionsDeleted, ToolFinished  # noqa: E402
from hermes_sdk.testing import FakeServices, FakeSession, TestHost  # noqa: E402

from inspector.composition import IMAGE_CHARS, measure  # noqa: E402
from inspector.store import MAX_SESSIONS, Store  # noqa: E402

SECRET = "do-not-store-this-text"


def sending(sid="s1", turn="t1", messages=(), max_tokens=None):
    return ApiSending(session_id=sid, turn_id=turn, provider="p", api_call_count=1, started_at=100.0, user_message="",
                      conversation_history=[], retry_count=0, request_messages=list(messages), message_count=1,
                      tool_count=0, approx_input_tokens=0, request_char_count=0, max_tokens=max_tokens)


def received(sid="s1", first=101.0, duration=3.0, usage=None, reply=None):
    return ApiReceived(session_id=sid, turn_id="t1", provider="p", api_call_count=1, started_at=100.0,
                       ended_at=100.0 + duration, first_chunk_at=first, api_duration=duration, message_count=1,
                       usage=usage, assistant_message=reply or {}, assistant_content_chars=0,
                       assistant_tool_call_count=0)


class Composition(unittest.TestCase):
    def test_chat_completions(self):
        got = measure([
            {"role": "system", "content": "x" * 50},
            {"role": "user", "content": "x" * 10},
            {"role": "assistant", "content": None, "reasoning": "r" * 7, "reasoning_content": "r" * 7,
             "tool_calls": [{"id": "1", "function": {"name": "ls", "arguments": "{}"}}]},
            {"role": "tool", "content": "x" * 30},
        ])
        self.assertEqual(got, {"reasoning": 7, "tool_results": 30, "tool_calls": 4, "messages": 10})

    def test_anthropic_blocks_and_images(self):
        got = measure([
            {"role": "assistant", "content": [{"type": "thinking", "thinking": "abc"}, {"type": "text", "text": "hi"},
                                              {"type": "tool_use", "name": "ls", "input": {"a": "b"}}]},
            {"role": "user", "content": [{"type": "tool_result", "content": "12345"},
                                         {"type": "image_url", "image_url": {"url": "x" * 99_999}}]},
        ])
        self.assertEqual(got, {"reasoning": 3, "tool_results": 5, "tool_calls": 4, "messages": 2 + IMAGE_CHARS})

    def test_responses_items(self):
        got = measure([{"type": "reasoning", "encrypted_content": "abcd"},
                       {"type": "function_call", "name": "ls", "arguments": "{}"},
                       {"type": "function_call_output", "output": "ok!"}, "junk", None])
        self.assertEqual(got, {"reasoning": 4, "tool_results": 3, "tool_calls": 4, "messages": 0})


class Hooks(unittest.TestCase):
    def setUp(self):
        self.host = TestHost(inspector.plugin, services=FakeServices(session_id="s1"))
        self.addCleanup(self.host.dispose)
        self.store = Store(self.host.services.data_dir / "stats.db")

    def test_one_turn(self):
        fire = self.host.fire_hook
        for _ in range(2):
            fire(model.request.started, sending(messages=[{"role": "user", "content": SECRET}], max_tokens=900))
            fire(model.request.finished, received(
                usage={"input_tokens": 10, "output_tokens": 100, "cache_read_tokens": 90, "cache_write_tokens": 0},
                reply={"content": "ok", "reasoning": SECRET}))
        fire(model.request.started, sending(turn="t2", messages=[{"role": "user", "content": SECRET}]))
        got = self.store.read(["s1"])
        self.assertEqual((got["turns"], got["calls"]), (2, 2))
        self.assertEqual((got["input_tokens"], got["output_tokens"], got["cache_read_tokens"]), (20, 200, 180))
        self.assertEqual((got["model_ms"], got["ttft_ms"], got["ttft_calls"]), (6000, 2000, 2))
        self.assertEqual((got["gen_ms"], got["gen_tokens"]), (4000, 200))

    def test_reply_joins_the_composition_and_text_is_never_stored(self):
        self.host.fire_hook(model.request.started, sending(messages=[{"role": "user", "content": SECRET}]))
        self.host.fire_hook(model.request.finished, received(reply={"content": "ok", "reasoning": SECRET}))
        got = self.store.read(["s1"])["composition"]
        self.assertEqual((got["messages"], got["reasoning"]), (len(SECRET) + 2, len(SECRET)))
        for file in self.host.services.data_dir.iterdir():
            self.assertNotIn(SECRET.encode(), file.read_bytes())

    def test_unstreamed_and_empty_usage(self):
        self.host.fire_hook(model.request.finished, received(first=None))
        got = self.store.read(["s1"])
        self.assertEqual((got["calls"], got["ttft_calls"], got["gen_ms"], got["model_ms"]), (1, 0, 0, 3000))

    def test_tool_finished(self):
        self.host.fire_hook(tool.finished, ToolFinished(tool_name="ls", args={}, session_id="s1", turn_id="t",
                                                        result=SECRET, duration_ms=250))
        got = self.store.read(["s1"])
        self.assertEqual((got["tool_calls"], got["tool_ms"]), (1, 250))

    def test_compaction_follows_the_new_id_without_a_phantom_turn(self):
        self.host.fire_hook(model.request.started, sending())
        self.host.fire_hook(session.compacted, Compacted(session_id="s2", old_session_id="s1"))
        self.assertIsNone(self.store.read(["s1", "s2"])["composition"])
        self.host.fire_hook(model.request.started, sending(sid="s2"))
        self.assertEqual(self.store.read(["s1", "s2"])["turns"], 1)

    def test_delete(self):
        self.host.fire_hook(model.request.started, sending())
        self.host.fire_hook(session.deleted, SessionsDeleted(session_id="s1", reason="x", deleted_ids=["s1"]))
        self.assertIsNone(self.store.read(["s1"]))

    def test_background_review_is_not_the_chat(self):
        host = TestHost(inspector.plugin, services=FakeServices(session=FakeSession(fork_origin="background_review")))
        self.addCleanup(host.dispose)
        host.fire_hook(model.request.started, sending())
        host.fire_hook(model.request.finished, received(usage={"output_tokens": 5}))
        host.fire_hook(tool.finished, ToolFinished(tool_name="ls", args={}, session_id="s1", result="", duration_ms=9))
        self.assertIsNone(Store(host.services.data_dir / "stats.db").read(["s1"]))

    def test_a_failure_stays_inside(self):
        self.host.fire_hook(model.request.finished, received(usage={"output_tokens": "nonsense"}))


class Internals(unittest.TestCase):
    def test_parallel_tools_count_once(self):
        clock = inspector._ToolClock()
        self.assertEqual(clock.add("s", "t", 5, 6), 1000)
        self.assertEqual(clock.add("s", "t", 1, 10), 8000)
        self.assertEqual(clock.add("s", "t", 2, 3), 0)
        self.assertEqual(clock.add("s", "t2", 2, 3), 1000)

    def test_old_sessions_are_pruned(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "x.db")
            with_store = store._connect()
            with_store.executemany("INSERT INTO sessions (session_id, updated_at) VALUES (?, ?)",
                                   [(f"old{i}", i) for i in range(MAX_SESSIONS)])
            store.begin_call("new", "t", {}, None)
            self.assertEqual(with_store.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], MAX_SESSIONS)
            with_store.close()
            self.assertIsNone(store.read(["old0"]))
            self.assertIsNotNone(store.read(["new"]))


if __name__ == "__main__":
    unittest.main()
