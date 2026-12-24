"""Session Inspector: counts and timings for the focused chat's side pane.

Observers only. Nothing is blocked or rewritten, and a failure here never reaches the turn.
"""

from __future__ import annotations

import functools
import logging
import threading
import time
from collections import OrderedDict

from hermes_sdk import HookContext, Plugin, model, session, tool
from hermes_sdk.hooks import ApiReceived, ApiSending, Compacted, SessionsDeleted, ToolFinished

from .composition import add_message, measure
from .store import Store

logger = logging.getLogger(__name__)
plugin = Plugin()


class _ToolClock:
    """Wall-clock tool time: tools that ran in parallel are not counted twice."""

    def __init__(self, keep: int = 200) -> None:
        self._lock = threading.Lock()
        self._keep = keep
        self._spans: OrderedDict[str, tuple[str | None, list[tuple[float, float]]]] = OrderedDict()

    def add(self, session_id: str, turn_id: str | None, start: float, end: float) -> int:
        """Milliseconds this call adds to the turn's covered time."""
        with self._lock:
            turn, spans = self._spans.pop(session_id, (turn_id, []))
            if turn != turn_id:
                spans = []
            before = sum(b - a for a, b in spans)
            merged: list[tuple[float, float]] = []
            for a, b in sorted([*spans, (start, max(start, end))]):
                if merged and a <= merged[-1][1]:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], b))
                else:
                    merged.append((a, b))
            self._spans[session_id] = (turn_id, merged)
            while len(self._spans) > self._keep:
                self._spans.popitem(last=False)
            return round((sum(b - a for a, b in merged) - before) * 1000)


_clock = _ToolClock()


def _in_background(ctx: HookContext) -> bool:
    """Whether Hermes is running a side job (background review, side question) under the chat's session id."""
    try:
        return bool(ctx.session.fork_origin)
    except RuntimeError:  # no session bound to this call
        return False


def _observer(fn=None, *, always=False):
    if fn is None:
        return functools.partial(_observer, always=always)

    @functools.wraps(fn)
    def safe(ctx, event):
        try:
            if always or not _in_background(ctx):
                fn(ctx, event)
        except Exception:
            logger.debug("session-inspector: %s failed", fn.__name__, exc_info=True)

    return safe


def _store(ctx: HookContext) -> Store:
    return Store(ctx.services.data_dir / "stats.db")


def _announce(ctx: HookContext, session_id: str) -> None:
    ctx.services.events.emit("stats", {"session_id": session_id})


@plugin.on(model.request.started)
@_observer
def request_started(ctx: HookContext, event: ApiSending) -> None:
    if event.session_id:
        _store(ctx).begin_call(event.session_id, event.turn_id, measure(event.request_messages), event.max_tokens)
        _announce(ctx, event.session_id)


@plugin.on(model.request.finished)
@_observer
def request_finished(ctx: HookContext, event: ApiReceived) -> None:
    if not event.session_id:
        return
    usage = event.usage or {}
    output = int(usage.get("output_tokens") or 0)
    duration = max(0.0, float(event.api_duration or 0))
    wait = event.first_chunk_at - event.started_at if event.first_chunk_at else None
    streamed = wait is not None and 0 <= wait <= duration
    generating = duration - wait if streamed else duration
    timed = output > 0 and generating >= 0.05
    store = _store(ctx)
    store.add(
        event.session_id,
        calls=1,
        input_tokens=int(usage.get("input_tokens") or 0),
        output_tokens=output,
        cache_read_tokens=int(usage.get("cache_read_tokens") or 0),
        cache_write_tokens=int(usage.get("cache_write_tokens") or 0),
        model_ms=round(duration * 1000),
        gen_ms=round(generating * 1000) if timed else 0,
        gen_tokens=output if timed else 0,
        ttft_ms=round(wait * 1000) if streamed else 0,
        ttft_calls=int(streamed),
    )
    reply = measure(())
    add_message({"role": "assistant", **dict(event.assistant_message or {})}, reply)
    store.grow_composition(event.session_id, reply)
    _announce(ctx, event.session_id)


@plugin.on(tool.finished)
@_observer
def tool_finished(ctx: HookContext, event: ToolFinished) -> None:
    if not event.session_id:
        return
    now = time.monotonic()
    seconds = max(0.0, float(event.duration_ms or 0) / 1000)
    added = _clock.add(event.session_id, event.turn_id, now - seconds, now)
    _store(ctx).add(event.session_id, tool_calls=1, tool_ms=added)
    _announce(ctx, event.session_id)


@plugin.on(session.compacted)
@_observer
def compacted(ctx: HookContext, event: Compacted) -> None:
    _store(ctx).compacted(event.session_id, event.old_session_id)
    _announce(ctx, event.session_id)


@plugin.on(session.deleted)
@_observer(always=True)
def deleted(ctx: HookContext, event: SessionsDeleted) -> None:
    _store(ctx).delete({event.session_id, *(event.deleted_ids or ())})
