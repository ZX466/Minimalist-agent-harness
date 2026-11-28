"""QThread 流式请求 worker，通过信号把增量送回 UI 线程。"""

from __future__ import annotations

import threading
import time
from typing import Any

import httpx
from PySide6.QtCore import QThread, Signal

from .agent import AgentCallbacks, AgentResult, ToolExecutor, run_agent
from .llm import ChatError, OpenAICompatibleClient, ToolCall, fetch_models
from .mcp_client import MCPManager
from .permissions import resolve_tool_policy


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


class AgentWorker(QThread):
    delta = Signal(str)
    reasoning = Signal(str)
    tool_started = Signal(object)
    tool_finished = Signal(object, object)
    approval_required = Signal(object)
    completed = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        client: OpenAICompatibleClient,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        executor: ToolExecutor,
        *,
        max_steps: int = 50,
        temperature: float = 0.7,
        max_tokens: int = 0,
        require_approval: bool = False,
        tool_permissions: dict[str, str] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._client = client
        self._messages = messages
        self._tools = tools
        self._executor = executor
        self._max_steps = max_steps
        self._temperature = temperature
        self._max_tokens = max_tokens
        self._require_approval = require_approval
        self._tool_permissions = dict(tool_permissions or {})
        self._approval_event = threading.Event()
        self._approval_lock = threading.Lock()
        self._approval_granted = False
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()
        self.resolve_approval(False)
        cancel_pending = getattr(self._executor, "cancel_pending", None)
        if callable(cancel_pending):
            cancel_pending()

    def resolve_approval(self, approved: bool) -> None:
        with self._approval_lock:
            self._approval_granted = bool(approved)
            self._approval_event.set()

    def _request_approval(self, call: ToolCall) -> bool:
        policy = resolve_tool_policy(
            call.name,
            self._tool_permissions,
            "ask" if self._require_approval else "allow",
        )
        if policy == "allow":
            return True
        if policy == "deny":
            return False
        with self._approval_lock:
            if self._cancel.is_set():
                return False
            self._approval_granted = False
            self._approval_event.clear()
        self.approval_required.emit(call)
        if not self._approval_event.wait(300):
            return False
        with self._approval_lock:
            return self._approval_granted

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def run(self) -> None:
        try:
            result = run_agent(
                self._client,
                self._messages,
                self._tools,
                self._executor,
                max_steps=self._max_steps,
                temperature=self._temperature,
                max_tokens=self._max_tokens,
                cancel=self._cancel,
                callbacks=AgentCallbacks(
                    on_text_delta=self.delta.emit,
                    on_reasoning=self.reasoning.emit,
                    on_tool_start=self.tool_started.emit,
                    on_tool_result=self.tool_finished.emit,
                    on_tool_approval=self._request_approval,
                ),
            )
        except ChatError as exc:
            self._finish_error(str(exc))
        except Exception as exc:  # noqa: BLE001 - 兜底避免线程静默崩溃
            self._finish_error(f"请求异常：{exc}")
        else:
            self.completed.emit(result)

    def _finish_error(self, message: str) -> None:
        if self.cancelled:
            self.completed.emit(AgentResult("", "", list(self._messages), stopped=True))
        else:
            self.failed.emit(message)


class MCPStartWorker(QThread):
    """后台启动 MCP，并在取消后于同一 worker 中清理连接。"""

    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, manager: MCPManager, parent=None) -> None:
        super().__init__(parent)
        self._manager = manager
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:
        try:
            if self._cancel.is_set():
                return
            self._manager.start()
            if not self._cancel.is_set():
                self.completed.emit(self._manager.server_status())
                self._cancel.wait()
        except Exception as exc:  # noqa: BLE001 - 启动失败不影响普通聊天
            self.failed.emit(str(exc))
        finally:
            try:
                self._manager.close()
            except Exception as exc:  # noqa: BLE001 - 清理失败也要通知主窗口
                self.failed.emit(str(exc))


class ModelsWorker(QThread):
    """拉取模型列表。"""

    loaded = Signal(list)
    failed = Signal(str)

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout: float = 20.0,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._base_url = base_url
        self._api_key = api_key
        self._timeout = timeout

    def run(self) -> None:
        try:
            self.loaded.emit(fetch_models(self._base_url, self._api_key, timeout=self._timeout))
        except ChatError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # noqa: BLE001 - 兜底避免线程静默崩溃
            self.failed.emit(f"拉取模型失败：{exc}")


class ModelCheckWorker(QThread):
    """用最小请求验证模型是否可用。"""

    ok = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        *,
        transport: httpx.BaseTransport | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._client = OpenAICompatibleClient(
            base_url,
            api_key,
            model,
            timeout=httpx.Timeout(connect=10.0, read=30.0, write=10.0, pool=10.0),
            transport=transport,
        )

    def run(self) -> None:
        started = time.perf_counter()
        try:
            self._client.stream_chat(
                [{"role": "user", "content": "ping"}],
                temperature=0.0,
                max_tokens=1,
            )
        except ChatError as exc:
            self.failed.emit(str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - 兜底避免线程静默崩溃
            self.failed.emit(f"检测异常：{exc}")
            return
        elapsed = int((time.perf_counter() - started) * 1000)
        self.ok.emit(f"模型可用（{elapsed} ms）")
