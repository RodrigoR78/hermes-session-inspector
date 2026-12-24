"""Measure what a model request is made of. Returns character counts only, never text."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

KINDS = ("reasoning", "tool_results", "tool_calls", "messages")
# Images are priced per picture, not by the length of their base64.
IMAGE_CHARS = 6_000


def _size(value: Any) -> int:
    """Characters of text inside a JSON value, keys included."""
    if value is None:
        return 0
    if isinstance(value, str):
        return len(value)
    if isinstance(value, Mapping):
        if "image" in str(value.get("type", "")):
            return IMAGE_CHARS
        return sum(len(str(k)) + _size(v) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return sum(_size(item) for item in value)
    return len(str(value))


def _content(value: Any, into: dict[str, int], default: str) -> None:
    if not isinstance(value, (list, tuple)):
        into[default] += _size(value)
        return
    for block in value:
        kind = str(block.get("type", "")) if isinstance(block, Mapping) else ""
        if kind in {"thinking", "redacted_thinking", "reasoning"}:
            into["reasoning"] += _size(block.get("thinking") or block.get("text") or block.get("data"))
        elif kind == "tool_use":
            into["tool_calls"] += _size(block.get("name")) + _size(block.get("input"))
        elif kind == "tool_result":
            into["tool_results"] += _size(block.get("content"))
        elif "text" in kind and isinstance(block, Mapping):
            into[default] += _size(block.get("text"))
        else:
            into[default] += _size(block)


def add_message(message: Any, into: dict[str, int]) -> None:
    if not isinstance(message, Mapping):
        return
    role, kind = message.get("role"), message.get("type")
    # OpenAI Responses items carry a type instead of a role.
    if kind == "reasoning":
        into["reasoning"] += _size(message.get("summary")) + _size(message.get("encrypted_content"))
        return
    if kind in {"function_call", "custom_tool_call"}:
        into["tool_calls"] += _size(message.get("name")) + _size(message.get("arguments") or message.get("input"))
        return
    if kind in {"function_call_output", "custom_tool_call_output"}:
        into["tool_results"] += _size(message.get("output"))
        return
    if role in {"system", "developer"}:
        return  # Hermes already reports the system prompt as its own category.
    if role == "tool":
        into["tool_results"] += _size(message.get("content"))
        return
    _content(message.get("content"), into, "messages")
    # Providers spell the same thinking several ways on one message: count it once.
    plain = max(_size(message.get("reasoning")), _size(message.get("reasoning_content")))
    into["reasoning"] += plain or _size(message.get("reasoning_details"))
    for call in message.get("tool_calls") or ():
        function = call.get("function") if isinstance(call, Mapping) else None
        if isinstance(function, Mapping):
            into["tool_calls"] += _size(function.get("name")) + _size(function.get("arguments"))


def measure(messages: Iterable[Any]) -> dict[str, int]:
    counts = dict.fromkeys(KINDS, 0)
    for message in messages or ():
        add_message(message, counts)
    return counts
