"""GET /api/plugins/session-inspector/stats: numbers for one conversation of the requesting profile."""

from __future__ import annotations

import importlib.util
import platform
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Query
from hermes_sdk.services import DashboardServices

# Hermes loads this file on its own, outside the plugin's package.
_spec = importlib.util.spec_from_file_location(
    "session_inspector_store", Path(__file__).resolve().parent.parent / "store.py")
_store = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_store)

USAGE = ("api_calls", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "reasoning_tokens")


def totals(sessions: Any, ids: tuple[str, ...]) -> dict[str, int] | None:
    """Hermes' own stored usage, summed over the conversation."""
    rows = [u for u in (sessions.usage(i) for i in ids) if u is not None]
    return {name: sum(getattr(u, name) for u in rows) for name in USAGE} if rows else None


class _Backend:
    def build_router(self, services: DashboardServices) -> APIRouter:
        router = APIRouter()

        @router.get("/stats")
        def stats(session_id: str = Query(min_length=1, max_length=200)) -> dict[str, Any]:
            bound = services.services
            chain = bound.sessions.lineage(session_id) or (session_id,)
            return {
                "session_id": session_id,
                "host": platform.node(),
                "tracked": _store.Store(bound.data_dir / "stats.db").read(chain),
                "stored": totals(bound.sessions, chain),
            }

        return router


dashboard_backend = _Backend()
