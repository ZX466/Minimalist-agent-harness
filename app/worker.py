"""QThread 流式请求 worker，通过信号把增量送回 UI 线程。"""

from __future__ import annotations

import threading

from PySide6.QtCore import QThread, Signal

from .llm import ChatError, OpenAICompatibleClient


class StreamWorker(QThread):
    delta = Signal(str)
    reasoning = Signal(str)
    completed = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        client: OpenAICompatibleClient,
        messages: list[dict[str, str]],
        *,
        temperature: float,
        max_tokens: int,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._client = client
        self._messages = messages
        self._temperature = temperature
        self._max_tokens = max_tokens
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def run(self) -> None:
        try:
            text = self._client.stream_chat(
                self._messages,
                temperature=self._temperature,
                max_tokens=self._max_tokens,
                cancel=self._cancel,
                on_delta=self.delta.emit,
                on_reasoning=self.reasoning.emit,
            )
        except ChatError as exc:
            if self._cancel.is_set():
                self.completed.emit("")
            else:
                self.failed.emit(str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - 兜底避免线程静默崩溃
            if self._cancel.is_set():
                self.completed.emit("")
            else:
                self.failed.emit(f"请求异常：{exc}")
            return
        self.completed.emit(text)
