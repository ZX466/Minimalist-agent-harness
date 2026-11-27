"""OpenAI 兼容的流式聊天客户端（SSE）。

不依赖 Qt，方便单测；SSE 行解析拆成纯函数。
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

import httpx


class ChatError(Exception):
    """请求失败的可展示错误。"""


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str


@dataclass
class StreamOutcome:
    content: str
    reasoning: str
    tool_calls: list[ToolCall]
    finish_reason: str


def chat_completions_url(base_url: str) -> str:
    base = base_url.strip().rstrip("/")
    if not base:
        raise ChatError("请先在右侧设置中填写 API 地址")
    if base.endswith("/chat/completions"):
        return base
    return f"{base}/chat/completions"


# 部分模型只接受固定温度（Kimi-K3.1-Pro 传其他值会返回 400）。
MODEL_TEMPERATURE_LOCKS: dict[str, float] = {"kimi-k3.1-pro": 1.0}


def effective_temperature(model: str, temperature: float) -> float:
    locked = MODEL_TEMPERATURE_LOCKS.get(model.strip().lower())
    return locked if locked is not None else temperature


def models_url(base_url: str) -> str:
    base = base_url.strip().rstrip("/")
    if not base:
        raise ChatError("请先在右侧设置中填写 API 地址")
    if base.endswith("/models"):
        return base
    return f"{base}/models"


def parse_model_ids(payload: Any) -> list[str]:
    """兼容 OpenAI / 方舟等常见模型列表格式，返回去重后的模型名。"""
    items: list[Any] = []
    if isinstance(payload, dict):
        for key in ("data", "models"):
            value = payload.get(key)
            if isinstance(value, list):
                items = value
                break
    elif isinstance(payload, list):
        items = payload

    result: list[str] = []
    for item in items:
        if isinstance(item, str):
            candidate = item
        elif isinstance(item, dict):
            candidate = item.get("id") or item.get("name") or item.get("model") or ""
        else:
            candidate = ""
        name = str(candidate).strip()
        if name and name not in result:
            result.append(name)
    return result


def fetch_models(
    base_url: str,
    api_key: str,
    *,
    timeout: float = 20.0,
    transport: httpx.BaseTransport | None = None,
) -> list[str]:
    """GET {base_url}/models，返回模型名列表。"""
    url = models_url(base_url)
    headers = {"Accept": "application/json"}
    if api_key.strip():
        headers["Authorization"] = f"Bearer {api_key.strip()}"
    try:
        with httpx.Client(timeout=timeout, transport=transport) as client:
            response = client.get(url, headers=headers)
    except httpx.HTTPError as exc:
        raise ChatError(f"网络请求失败：{exc}") from exc
    if response.status_code >= 400:
        detail = response.text[:500]
        raise ChatError(f"HTTP {response.status_code}: {detail or response.reason_phrase}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise ChatError(f"接口返回的不是 JSON：{response.text[:200]}") from exc
    models = parse_model_ids(payload)
    if not models:
        raise ChatError("接口未返回任何模型")
    return models


def parse_sse_line(line: str) -> dict[str, Any] | None:
    stripped = line.strip()
    if not stripped.startswith("data:"):
        return None
    data = stripped[5:].strip()
    if not data or data == "[DONE]":
        return None
    try:
        parsed = json.loads(data)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def iter_sse_events(
    lines: Iterable[str],
    *,
    cancel: threading.Event | None = None,
) -> Iterator[dict[str, Any]]:
    for line in lines:
        if cancel is not None and cancel.is_set():
            break
        prefix, _, data = line.partition(":")
        if prefix.strip() == "data" and data.strip() == "[DONE]":
            break
        event = parse_sse_line(line)
        if event is not None:
            yield event


def _choice_and_delta(event: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    choices = event.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return {}, {}
    choice = choices[0]
    delta = choice.get("delta")
    return choice, delta if isinstance(delta, dict) else {}


def _delta_text(delta: dict[str, Any]) -> tuple[str, str]:
    content = delta.get("content") or ""
    reasoning = delta.get("reasoning_content") or delta.get("reasoning") or ""
    return str(content), str(reasoning)


def extract_delta(event: dict[str, Any]) -> tuple[str, str]:
    """返回 (content, reasoning)。"""
    _, delta = _choice_and_delta(event)
    return _delta_text(delta)


@dataclass
class _ToolCallParts:
    ids: list[str] = field(default_factory=list)
    names: list[str] = field(default_factory=list)
    arguments: list[str] = field(default_factory=list)

    def append(self, chunk: dict[str, Any]) -> None:
        call_id = chunk.get("id")
        if isinstance(call_id, str):
            self.ids.append(call_id)
        function = chunk.get("function")
        if isinstance(function, dict):
            for field_name, parts in (
                ("name", self.names),
                ("arguments", self.arguments),
            ):
                value = function.get(field_name)
                if isinstance(value, str):
                    parts.append(value)

    def assemble(self, index: int) -> ToolCall:
        return ToolCall(
            "".join(self.ids) or f"call_{index}",
            "".join(self.names),
            "".join(self.arguments),
        )


def _collect_tool_calls(chunks: Any, pending: dict[int, _ToolCallParts]) -> None:
    if not isinstance(chunks, list):
        return
    for chunk in chunks:
        if not isinstance(chunk, dict):
            continue
        index = chunk.get("index")
        if not isinstance(index, int) or isinstance(index, bool) or index < 0:
            continue
        parts = pending.get(index)
        if parts is None:
            pending[index] = parts = _ToolCallParts()
        parts.append(chunk)


class OpenAICompatibleClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        *,
        timeout: httpx.Timeout | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url
        self.api_key = api_key
        self.model = model
        self._timeout = timeout or httpx.Timeout(connect=15.0, read=300.0, write=30.0, pool=15.0)
        self._transport = transport

    def stream_chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.7,
        max_tokens: int = 0,
        cancel: threading.Event | None = None,
        on_delta: Callable[[str], None] | None = None,
        on_reasoning: Callable[[str], None] | None = None,
    ) -> str:
        return self.stream_with_tools(
            messages,
            tools=None,
            temperature=temperature,
            max_tokens=max_tokens,
            cancel=cancel,
            on_delta=on_delta,
            on_reasoning=on_reasoning,
        ).content

    def stream_with_tools(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 0,
        cancel: threading.Event | None = None,
        on_delta: Callable[[str], None] | None = None,
        on_reasoning: Callable[[str], None] | None = None,
    ) -> StreamOutcome:
        url = chat_completions_url(self.base_url)
        headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
        if self.api_key.strip():
            headers["Authorization"] = f"Bearer {self.api_key.strip()}"

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": True,
            "temperature": effective_temperature(self.model, temperature),
        }
        if max_tokens > 0:
            payload["max_tokens"] = max_tokens
        if tools:
            payload["tools"] = tools

        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        pending_calls: dict[int, _ToolCallParts] = {}
        finish_reason = ""
        try:
            with (
                httpx.Client(
                    timeout=self._timeout, transport=self._transport
                ) as client,
                client.stream("POST", url, headers=headers, json=payload) as response,
            ):
                if response.status_code >= 400:
                    detail = response.read().decode("utf-8", "replace")[:500]
                    raise ChatError(
                        f"HTTP {response.status_code}: {detail or response.reason_phrase}"
                    )
                for event in iter_sse_events(response.iter_lines(), cancel=cancel):
                    if cancel is not None and cancel.is_set():
                        break
                    error = event.get("error")
                    if error:
                        raise ChatError(f"接口返回错误：{error}")
                    choice, delta = _choice_and_delta(event)
                    content, reasoning = _delta_text(delta)
                    if reasoning:
                        reasoning_parts.append(reasoning)
                        if on_reasoning is not None:
                            on_reasoning(reasoning)
                    if content:
                        content_parts.append(content)
                        if on_delta is not None:
                            on_delta(content)
                    _collect_tool_calls(delta.get("tool_calls"), pending_calls)
                    reason = choice.get("finish_reason")
                    if isinstance(reason, str):
                        finish_reason = reason
                    if cancel is not None and cancel.is_set():
                        break
        except httpx.HTTPError as exc:
            raise ChatError(f"网络请求失败：{exc}") from exc
        return StreamOutcome(
            "".join(content_parts),
            "".join(reasoning_parts),
            [parts.assemble(index) for index, parts in sorted(pending_calls.items())],
            finish_reason,
        )
