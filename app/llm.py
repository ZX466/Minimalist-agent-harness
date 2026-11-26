"""OpenAI 兼容的流式聊天客户端（SSE）。

不依赖 Qt，方便单测；SSE 行解析拆成纯函数。
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterable, Iterator
from typing import Any

import httpx


class ChatError(Exception):
    """请求失败的可展示错误。"""


def chat_completions_url(base_url: str) -> str:
    base = base_url.strip().rstrip("/")
    if not base:
        raise ChatError("请先在右侧设置中填写 API 地址")
    if base.endswith("/chat/completions"):
        return base
    return f"{base}/chat/completions"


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


def iter_sse_events(lines: Iterable[str]) -> Iterator[dict[str, Any]]:
    for line in lines:
        event = parse_sse_line(line)
        if event is not None:
            yield event


def extract_delta(event: dict[str, Any]) -> tuple[str, str]:
    """返回 (content, reasoning)。"""
    choices = event.get("choices")
    if not isinstance(choices, list) or not choices:
        return "", ""
    choice = choices[0]
    if not isinstance(choice, dict):
        return "", ""
    delta = choice.get("delta")
    if not isinstance(delta, dict):
        return "", ""
    content = delta.get("content") or ""
    reasoning = delta.get("reasoning_content") or delta.get("reasoning") or ""
    return str(content), str(reasoning)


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
        url = chat_completions_url(self.base_url)
        headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
        if self.api_key.strip():
            headers["Authorization"] = f"Bearer {self.api_key.strip()}"

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": True,
            "temperature": temperature,
        }
        if max_tokens > 0:
            payload["max_tokens"] = max_tokens

        collected: list[str] = []
        try:
            with (
                httpx.Client(timeout=self._timeout, transport=self._transport) as client,
                client.stream("POST", url, headers=headers, json=payload) as response,
            ):
                if response.status_code >= 400:
                    detail = response.read().decode("utf-8", "replace")[:500]
                    raise ChatError(
                        f"HTTP {response.status_code}: {detail or response.reason_phrase}"
                    )
                for event in iter_sse_events(response.iter_lines()):
                    if cancel is not None and cancel.is_set():
                        break
                    error = event.get("error")
                    if error:
                        raise ChatError(f"接口返回错误：{error}")
                    content, reasoning = extract_delta(event)
                    if reasoning and on_reasoning is not None:
                        on_reasoning(reasoning)
                    if content:
                        collected.append(content)
                        if on_delta is not None:
                            on_delta(content)
        except ChatError:
            raise
        except httpx.HTTPError as exc:
            raise ChatError(f"网络请求失败：{exc}") from exc
        return "".join(collected)
