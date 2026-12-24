"""Cases a live chat rarely reaches: cache writes, a compression that changes the session id, timing, and
failures. Same run command as test_plugin.py."""

import sqlite3
import unittest
from types import SimpleNamespace
from unittest import mock

from test_plugin import SECRET, inspector, received, sending

from hermes_sdk import model, session, tool
from hermes_sdk.hooks import Compacted, ToolFinished
from hermes_sdk.testing import FakeServices, TestHost
from inspector.store import Store

LOGGER = inspector.logger.name


def ran(sid="s1", turn="t1", ms=100, **extra):
    return ToolFinished(tool_name="ls", args={}, session_id=sid, turn_id=turn, result="", duration_ms=ms, **extra)


def hook_usage(raw, api_mode):
    """The token counts Hermes hands to plugins for one raw provider response."""
    from agent.usage_pricing import normalize_usage  # Hermes internals: if this moves, only this test fails

    got = normalize_usage(raw, api_mode=api_mode)
    return {name: getattr(got, name) for name in
            ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")}


class Base(unittest.TestCase):
    def setUp(self):
        self.host = TestHost(inspector.plugin, services=FakeServices(session_id="s1"))
        self.addCleanup(self.host.dispose)
        self.store = Store(self.host.services.data_dir / "stats.db")
        clock = mock.patch.object(inspector, "_clock", inspector._ToolClock())
        clock.start()
        self.addCleanup(clock.stop)

    def call(self, sid="s1", turn="t1", **reply):
        self.host.fire_hook(model.request.started, sending(sid=sid, turn=turn))
        self.host.fire_hook(model.request.finished, received(sid=sid, **reply))

    def read(self, *ids):
        return self.store.read(ids or ["s1"])


class CacheWrites(Base):
    RAW = {
        "anthropic_messages": {"input_tokens": 10, "output_tokens": 20, "cache_read_input_tokens": 300,
                               "cache_creation_input_tokens": 4000},
        "codex_responses": {"input_tokens": 4310, "output_tokens": 20,
                            "input_tokens_details": {"cached_tokens": 300, "cache_write_tokens": 4000}},
        "chat_completions": {"prompt_tokens": 4310, "completion_tokens": 20,
                             "prompt_tokens_details": {"cached_tokens": 300, "cache_write_tokens": 4000}},
    }

    def test_every_provider_format_adds_up(self):
        for n, (mode, raw) in enumerate(self.RAW.items()):
            with self.subTest(mode):
                sid = f"cache{n}"
                self.call(sid=sid, usage=hook_usage(raw, mode))
                self.call(sid=sid, usage=hook_usage(raw, mode))
                got = self.read(sid)
                self.assertEqual((got["input_tokens"], got["output_tokens"], got["cache_read_tokens"],
                                  got["cache_write_tokens"]), (20, 40, 600, 8000))


class NewSessionId(Base):
    def test_totals_carry_across_two_compressions(self):
        usage = {"input_tokens": 1, "output_tokens": 10, "cache_read_tokens": 100, "cache_write_tokens": 1000}
        fire = self.host.fire_hook
        self.call(usage=usage)
        fire(tool.finished, ran())
        fire(session.compacted, Compacted(session_id="s2", old_session_id="s1"))
        self.call(sid="s2", usage=usage)  # the same turn goes on under the new id
        fire(tool.finished, ran(sid="s2"))
        self.call(sid="s2", turn="t2", usage=usage)
        fire(session.compacted, Compacted(session_id="s3", old_session_id="s2"))
        self.call(sid="s3", turn="t3", usage=usage)
        got = self.read("s1", "s2", "s3")
        self.assertEqual((got["turns"], got["calls"], got["tool_calls"]), (3, 4, 2))
        self.assertEqual((got["input_tokens"], got["output_tokens"], got["cache_read_tokens"],
                          got["cache_write_tokens"]), (4, 40, 400, 4000))
        self.assertEqual(self.read("s1")["calls"], 1)

    def test_same_id_keeps_its_totals(self):
        self.call(usage={"output_tokens": 10})
        self.host.fire_hook(session.compacted, Compacted(session_id="s1"))
        self.assertIsNone(self.read()["composition"])
        self.call(turn="t2", usage={"output_tokens": 10})
        got = self.read()
        self.assertEqual((got["turns"], got["calls"], got["output_tokens"]), (2, 2, 20))


class Timing(Base):
    def test_overlapping_tools_count_each_call_but_the_time_once(self):
        now = SimpleNamespace(monotonic=mock.Mock(side_effect=[10.0, 10.5, 20.0]))
        with mock.patch.object(inspector, "time", now):
            self.host.fire_hook(tool.finished, ran(ms=2000))  # 8.0 to 10.0
            self.host.fire_hook(tool.finished, ran(ms=2000))  # 8.5 to 10.5
            self.host.fire_hook(tool.finished, ran(ms=1000))  # 19.0 to 20.0
        got = self.read()
        self.assertEqual((got["tool_calls"], got["tool_ms"]), (3, 3500))

    def test_failed_tool_and_missing_duration(self):
        self.host.fire_hook(tool.finished, ran(status="error", error_type="FileNotFoundError"))
        self.host.fire_hook(tool.finished, ran(ms=None))
        got = self.read()
        self.assertEqual((got["tool_calls"], got["tool_ms"]), (2, 100))

    def test_first_chunk_outside_the_request_is_ignored(self):
        for first in (99.0, 104.0):  # the request ran from 100 to 103
            self.call(first=first, usage={"output_tokens": 30})
        got = self.read()
        self.assertEqual((got["ttft_calls"], got["ttft_ms"]), (0, 0))
        self.assertEqual((got["model_ms"], got["gen_ms"], got["gen_tokens"]), (6000, 6000, 60))


class Failures(Base):
    def test_a_locked_database_is_logged_and_counting_resumes(self):
        self.call(usage={"output_tokens": 1})
        lock = sqlite3.connect(self.store.path, isolation_level=None)
        self.addCleanup(lock.close)
        lock.execute("BEGIN IMMEDIATE")
        with self.assertLogs(LOGGER, "DEBUG") as logs:
            self.host.fire_hook(tool.finished, ran())
        lock.execute("ROLLBACK")
        self.assertIn("tool_finished failed", logs.output[0])
        self.assertIn("locked", logs.output[0])
        self.host.fire_hook(tool.finished, ran())
        self.assertEqual((self.read()["calls"], self.read()["tool_calls"]), (1, 1))

    def test_the_log_never_holds_chat_text(self):
        with mock.patch.object(Store, "begin_call", side_effect=sqlite3.OperationalError("disk full")):
            with self.assertLogs(LOGGER, "DEBUG") as logs:
                self.host.fire_hook(model.request.started, sending(messages=[{"role": "user", "content": SECRET}]))
        self.assertIn("request_started failed", logs.output[0])
        self.assertNotIn(SECRET, "".join(logs.output))


if __name__ == "__main__":
    unittest.main()
