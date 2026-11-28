"""同步执行模型与工具之间的对话循环。"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from .llm import OpenAICompatibleClient, StreamOutcome, ToolCall
from .mcp_client import MCPTool, ToolResult

_MAX_RESULT_LENGTH = 20_000
_TRUNCATED = "\n[truncated]"
_STEP_LIMIT_NOTICE = "已达到工具调用上限（可在设置中调整）"


@dataclass
class AgentCallbacks:
    on_text_delta: Callable[[str], None] | None = None
    on_reasoning: Callable[[str], None] | None = None
    on_tool_start: Callable[[ToolCall], None] | None = None
    on_tool_result: Callable[[ToolCall, ToolResult], None] | None = None
    on_tool_approval: Callable[[ToolCall], bool] | None = None


@dataclass
class AgentResult:
    content: str
    reasoning: str
    messages: list[dict[str, Any]]
    stopped: bool = False
    steps: int = 0
    exhausted: bool = False


class ToolExecutor(Protocol):
    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        timeout: float = 120.0,
    ) -> ToolResult: ...


_DEFAULT_CALLBACKS = AgentCallbacks()


def mcp_tools_to_openai(tools: list[MCPTool]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.input_schema,
            },
        }
        for tool in tools
    ]


def _stream_step(
    client: OpenAICompatibleClient,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    temperature: float,
    max_tokens: int,
    cancel: threading.Event,
    callbacks: AgentCallbacks,
) -> StreamOutcome:
    text_parts: list[str] = []
    reasoning_parts: list[str] = []

    def on_delta(text: str) -> None:
        text_parts.append(text)
        if callbacks.on_text_delta is not None:
            callbacks.on_text_delta(text)

    def on_reasoning(text: str) -> None:
        reasoning_parts.append(text)
        if callbacks.on_reasoning is not None:
            callbacks.on_reasoning(text)

    try:
        return client.stream_with_tools(
            messages,
            tools=tools,
            temperature=temperature,
            max_tokens=max_tokens,
            cancel=cancel,
            on_delta=on_delta,
            on_reasoning=on_reasoning,
        )
    except Exception:
        if not cancel.is_set():
            raise
        # 流式请求因取消结束时保留已收到的分片。
        return StreamOutcome("".join(text_parts), "".join(reasoning_parts), [], "")


def _execute_tool(call: ToolCall, executor: ToolExecutor) -> ToolResult:
    try:
        arguments = json.loads(call.arguments)
    except (ValueError, RecursionError) as exc:
        return ToolResult(f"工具参数 JSON 解析失败。{exc}", is_error=True)
    if not isinstance(arguments, dict):
        return ToolResult("工具参数必须是 JSON 对象", is_error=True)

    try:
        return executor.call_tool(call.name, arguments)
    except Exception as exc:  # noqa: BLE001 - 工具异常作为结果回填给模型
        detail = str(exc) or type(exc).__name__
        return ToolResult(detail, is_error=True)


def _format_tool_result(result: ToolResult) -> ToolResult:
    content = result.content
    if result.is_error:
        content = f"工具调用失败\n{content}"
    if len(content) > _MAX_RESULT_LENGTH:
        content = content[: _MAX_RESULT_LENGTH - len(_TRUNCATED)] + _TRUNCATED
    return ToolResult(content, result.is_error)


def run_agent(
    client: OpenAICompatibleClient,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    executor: ToolExecutor,
    *,
    max_steps: int = 50,
    temperature: float = 0.7,
    max_tokens: int = 0,
    cancel: threading.Event | None = None,
    callbacks: AgentCallbacks = _DEFAULT_CALLBACKS,
) -> AgentResult:
    cancel = cancel if cancel is not None else threading.Event()
    result = AgentResult("", "", list(messages))
    reasoning: list[str] = []

    step = 0
    # max_steps <= 0 表示不限制步数；否则在达到上限时保留已有内容并停止。
    while max_steps <= 0 or step < max_steps:
        step += 1
        if cancel.is_set():
            break
        result.steps = step
        outcome = _stream_step(
            client, result.messages, tools, temperature, max_tokens, cancel, callbacks
        )
        if cancel.is_set() and not (outcome.content or outcome.reasoning):
            break

        result.content = outcome.content
        if outcome.reasoning:
            reasoning.append(outcome.reasoning)
        assistant: dict[str, Any] = {"role": "assistant", "content": outcome.content}
        result.messages.append(assistant)

        if cancel.is_set() or not outcome.tool_calls:
            break
        if outcome.finish_reason in {"length", "content_filter"}:
            break
        if max_steps > 0 and step >= max_steps:
            notice = (
                f"\n\n{_STEP_LIMIT_NOTICE}" if outcome.content else _STEP_LIMIT_NOTICE
            )
            result.content += notice
            assistant["content"] = result.content
            result.exhausted = True
            if callbacks.on_text_delta is not None:
                callbacks.on_text_delta(notice)
            break

        for call in outcome.tool_calls:
            if cancel.is_set():
                break
            if callbacks.on_tool_start is not None:
                callbacks.on_tool_start(call)
            if cancel.is_set():
                break

            approved = True
            if callbacks.on_tool_approval is not None:
                try:
                    approved = bool(callbacks.on_tool_approval(call))
                except Exception:  # noqa: BLE001 - 审批异常按拒绝处理
                    approved = False
            if cancel.is_set():
                break

            if approved:
                tool_result = _format_tool_result(_execute_tool(call, executor))
            else:
                tool_result = _format_tool_result(
                    ToolResult("用户拒绝执行该工具", is_error=True)
                )
            # 只登记有结果的调用，取消后的 transcript 也可以直接交给模型。
            assistant.setdefault("tool_calls", []).append(
                {
                    "id": call.id,
                    "type": "function",
                    "function": {"name": call.name, "arguments": call.arguments},
                }
            )
            result.messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.id,
                    "content": tool_result.content,
                }
            )
            if callbacks.on_tool_result is not None:
                callbacks.on_tool_result(call, tool_result)

    result.reasoning = "\n\n".join(reasoning)
    result.stopped = cancel.is_set()
    return result
