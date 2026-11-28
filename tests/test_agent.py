from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest

from app.agent import AgentCallbacks, AgentResult, mcp_tools_to_openai, run_agent
from app.llm import ChatError, StreamOutcome, ToolCall
from app.mcp_client import MCPError, MCPTool, ToolResult
from app.worker import AgentWorker


class FakeClient:
    def __init__(self, *outcomes):
        self.outcomes = iter(outcomes)
        self.requests = []

    def stream_with_tools(
        self,
        messages,
        *,
        tools,
        temperature,
        max_tokens,
        cancel,
        on_delta,
        on_reasoning,
    ):
        self.requests.append(
            (deepcopy(messages), tools, temperature, max_tokens, cancel)
        )
        outcome = next(self.outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        if outcome.reasoning and on_reasoning is not None:
            on_reasoning(outcome.reasoning)
        if outcome.content and on_delta is not None:
            on_delta(outcome.content)
        return outcome


class FakeExecutor:
    def __init__(self, *results):
        self.results = iter(results)
        self.calls = []

    def call_tool(self, name, arguments, *, timeout=120.0):
        self.calls.append((name, arguments, timeout))
        result = next(self.results)
        if isinstance(result, Exception):
            raise result
        return result


def test_cancel_before_approval_wait_does_not_reopen_the_prompt():
    from PySide6.QtCore import Qt

    worker = AgentWorker(FakeClient(), [], [], FakeExecutor(), require_approval=True)
    prompts = []
    worker.approval_required.connect(prompts.append, Qt.DirectConnection)
    worker.cancel()
    with ThreadPoolExecutor(max_workers=1) as pool:
        approval = pool.submit(worker._request_approval, ToolCall("id", "lookup", "{}"))
        try:
            assert approval.result(timeout=1) is False
        finally:
            worker.resolve_approval(False)
    assert prompts == []


def test_agent_returns_last_text_and_keeps_transcript_and_callbacks_in_order():
    call = ToolCall("call_one", "math__double", '{"n":3}')
    tool_result = ToolResult("6")
    client = FakeClient(
        StreamOutcome("Checking", "use the tool", [call], "tool_calls"),
        StreamOutcome("It is 6", "use the result", [], "stop"),
    )
    executor = FakeExecutor(tool_result)
    messages = [
        {"role": "system", "content": "Be concise"},
        {"role": "user", "content": "Double 3"},
    ]
    schema = {
        "type": "object",
        "properties": {"n": {"type": "integer"}},
        "required": ["n"],
    }
    tools = mcp_tools_to_openai(
        [MCPTool("math__double", "math", "double", "Double a value", schema)]
    )
    assert tools == [
        {
            "type": "function",
            "function": {
                "name": "math__double",
                "description": "Double a value",
                "parameters": schema,
            },
        }
    ]
    events = []
    cancel = threading.Event()

    result = run_agent(
        client,
        messages,
        tools,
        executor,
        temperature=0.25,
        max_tokens=100,
        cancel=cancel,
        callbacks=AgentCallbacks(
            on_text_delta=lambda text: events.append(("text", text)),
            on_reasoning=lambda text: events.append(("reasoning", text)),
            on_tool_start=lambda tool_call: events.append(("start", tool_call)),
            on_tool_result=lambda tool_call, output: events.append(
                ("result", tool_call, output)
            ),
        ),
    )

    assert executor.calls == [("math__double", {"n": 3}, 120.0)]
    assert events == [
        ("reasoning", "use the tool"),
        ("text", "Checking"),
        ("start", call),
        ("result", call, tool_result),
        ("reasoning", "use the result"),
        ("text", "It is 6"),
    ]
    with_tool_result = [
        *messages,
        {
            "role": "assistant",
            "content": "Checking",
            "tool_calls": [
                {
                    "id": "call_one",
                    "type": "function",
                    "function": {"name": "math__double", "arguments": '{"n":3}'},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_one", "content": "6"},
    ]
    assert result == AgentResult(
        "It is 6",
        "use the tool\n\nuse the result",
        [
            *with_tool_result,
            {
                "role": "assistant",
                "content": "It is 6",
            },
        ],
        steps=2,
    )
    assert len(messages) == 2
    assert client.requests == [
        (messages, tools, 0.25, 100, cancel),
        (with_tool_result, tools, 0.25, 100, cancel),
    ]


def test_agent_runs_multiple_tools_in_order_across_steps():
    calls = [
        ToolCall("a", "first", "{}"),
        ToolCall("b", "second", "{}"),
        ToolCall("c", "third", "{}"),
    ]
    client = FakeClient(
        StreamOutcome("", "start", calls[:2], "tool_calls"),
        StreamOutcome("", "", calls[2:], "tool_calls"),
        StreamOutcome("done", "finish", [], "stop"),
    )
    executor = FakeExecutor(ToolResult("one"), ToolResult("two"), ToolResult("three"))

    result = run_agent(client, [], [], executor)

    assert [name for name, _, _ in executor.calls] == ["first", "second", "third"]
    assert result.steps == 3
    assert result.reasoning == "start\n\nfinish"
    assert [
        msg["tool_call_id"] for msg in result.messages if msg["role"] == "tool"
    ] == ["a", "b", "c"]


@pytest.mark.parametrize("arguments", ['{"n":', "[]"])
def test_agent_feeds_invalid_json_or_non_object_arguments_back(arguments):
    call = ToolCall("bad", "lookup", arguments)
    client = FakeClient(
        StreamOutcome("", "", [call], "tool_calls"),
        StreamOutcome("fixed", "", [], "stop"),
    )
    executor = FakeExecutor()
    outputs = []

    result = run_agent(
        client,
        [],
        [],
        executor,
        callbacks=AgentCallbacks(
            on_tool_result=lambda _, output: outputs.append(output),
        ),
    )

    assert executor.calls == []
    (output,) = outputs
    assert output.is_error and "JSON" in output.content
    assert client.requests[1][0][-1] == {
        "role": "tool",
        "tool_call_id": "bad",
        "content": output.content,
    }
    assert result.content == "fixed"


@pytest.mark.parametrize(
    "error", [RuntimeError("broken"), MCPError("offline"), TimeoutError()]
)
def test_agent_feeds_executor_exceptions_back_and_continues(error):
    client = FakeClient(
        StreamOutcome("", "", [ToolCall("failed", "lookup", "{}")], "tool_calls"),
        StreamOutcome("recovered", "", [], "stop"),
    )
    executor = FakeExecutor(error)
    outputs = []

    result = run_agent(
        client,
        [],
        [],
        executor,
        callbacks=AgentCallbacks(
            on_tool_result=lambda _, output: outputs.append(output),
        ),
    )

    (output,) = outputs
    assert output.is_error and (str(error) or type(error).__name__) in output.content
    assert result.content == "recovered"
    assert client.requests[1][0][-1] == {
        "role": "tool",
        "tool_call_id": "failed",
        "content": output.content,
    }


def test_agent_bounds_large_tool_results_with_a_truncation_marker():
    client = FakeClient(
        StreamOutcome("", "", [ToolCall("large", "lookup", "{}")], "tool_calls"),
        StreamOutcome("done", "", [], "stop"),
    )
    captured = []

    run_agent(
        client,
        [],
        [],
        FakeExecutor(ToolResult("字" * 20_001, True)),
        callbacks=AgentCallbacks(
            on_tool_result=lambda _, output: captured.append(output),
        ),
    )

    (output,) = captured
    assert output.is_error
    assert output.content == "工具调用失败\n" + "字" * 19_981 + "\n[truncated]"
    assert client.requests[1][0][-1]["content"] == output.content


def test_agent_does_not_execute_calls_at_the_step_limit():
    client = FakeClient(
        StreamOutcome("", "", [ToolCall("one", "first", "{}")], "tool_calls"),
        StreamOutcome(
            "Partial answer", "", [ToolCall("two", "second", "{}")], "tool_calls"
        ),
    )
    executor = FakeExecutor(ToolResult("ok"))

    result = run_agent(client, [], [], executor, max_steps=2)

    assert executor.calls == [("first", {}, 120.0)]
    assert result.steps == 2 and result.exhausted and not result.stopped
    assert result.content == "Partial answer\n\n已达到工具调用上限（可在设置中调整）"
    assert result.messages[-1] == {"role": "assistant", "content": result.content}


def test_agent_zero_max_steps_means_no_tool_limit():
    client = FakeClient(
        StreamOutcome("", "", [ToolCall("one", "first", "{}")], "tool_calls"),
        StreamOutcome("", "", [ToolCall("two", "second", "{}")], "tool_calls"),
        StreamOutcome("done", "", [], "stop"),
    )
    executor = FakeExecutor(ToolResult("one"), ToolResult("two"))

    result = run_agent(client, [], [], executor, max_steps=0)

    assert executor.calls == [("first", {}, 120.0), ("second", {}, 120.0)]
    assert result.steps == 3
    assert result.content == "done"
    assert not result.exhausted


def test_cancel_during_stream_retains_partial_text_without_calling_tools():
    cancel = threading.Event()
    client = FakeClient(
        StreamOutcome("partial", "reason", [ToolCall("a", "lookup", "{}")], "")
    )
    executor = FakeExecutor()

    result = run_agent(
        client,
        [],
        [],
        executor,
        cancel=cancel,
        callbacks=AgentCallbacks(
            on_text_delta=lambda _: cancel.set(),
        ),
    )

    assert executor.calls == []
    assert result == AgentResult(
        "partial",
        "reason",
        [
            {"role": "assistant", "content": "partial"},
        ],
        stopped=True,
        steps=1,
    )


def test_cancel_after_first_tool_keeps_only_completed_calls_and_results():
    cancel = threading.Event()
    client = FakeClient(
        StreamOutcome(
            "",
            "",
            [ToolCall("a", "first", "{}"), ToolCall("b", "second", "{}")],
            "tool_calls",
        )
    )

    class CancellingExecutor(FakeExecutor):
        def call_tool(self, name, arguments, *, timeout=120.0):
            result = super().call_tool(name, arguments, timeout=timeout)
            cancel.set()
            return result

    executor = CancellingExecutor(ToolResult("done"))
    tool_results = []

    result = run_agent(
        client,
        [],
        [],
        executor,
        cancel=cancel,
        callbacks=AgentCallbacks(
            on_tool_result=lambda call, output: tool_results.append((call.id, output)),
        ),
    )

    assert result.stopped and result.steps == 1 and not result.exhausted
    assert len(client.requests) == 1
    assert executor.calls == [("first", {}, 120.0)]
    assert tool_results == [("a", ToolResult("done"))]
    assert result.messages == [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "a",
                    "type": "function",
                    "function": {"name": "first", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "a", "content": "done"},
    ]


def test_agent_worker_emits_tool_signals_and_completes_with_result():
    call = ToolCall("a", "lookup", "{}")
    client = FakeClient(
        StreamOutcome("", "why", [call], "tool_calls"),
        StreamOutcome("done", "", [], "stop"),
    )
    output = ToolResult("ok")
    worker = AgentWorker(client, [], [], FakeExecutor(output))
    started = []
    finished = []
    completed = []
    worker.tool_started.connect(started.append)
    worker.tool_finished.connect(lambda *args: finished.append(args))
    worker.completed.connect(completed.append)

    worker.run()

    assert started == [call]
    assert finished == [(call, output)]
    (result,) = completed
    assert isinstance(result, AgentResult) and result.content == "done"


@pytest.mark.parametrize(
    "error, detail",
    [
        (ChatError("request failed"), "request failed"),
        (RuntimeError("unexpected"), "请求异常：unexpected"),
    ],
)
def test_agent_worker_reports_errors_like_stream_worker(error, detail):
    worker = AgentWorker(FakeClient(error), [], [], FakeExecutor())
    failures = []
    worker.failed.connect(failures.append)

    worker.run()

    assert failures == [detail]


def test_agent_worker_cancelled_before_run_emits_stopped_result():
    client = FakeClient()
    messages = [{"role": "user", "content": "hello"}]
    worker = AgentWorker(client, messages, [], FakeExecutor())
    completed = []
    worker.completed.connect(completed.append)
    worker.cancel()

    worker.run()

    assert client.requests == []
    assert completed == [AgentResult("", "", messages, stopped=True)]


@pytest.mark.parametrize("finish_reason", ["length", "content_filter"])
def test_incomplete_outcome_does_not_execute_even_valid_tool_arguments(finish_reason):
    client = FakeClient(
        StreamOutcome(
            "Partial response", "", [ToolCall("a", "lookup", "{}")], finish_reason
        ),
        StreamOutcome("unexpected next step", "", [], "stop"),
    )
    executor = FakeExecutor(ToolResult("should not execute"))

    result = run_agent(client, [], [], executor)

    assert executor.calls == []
    assert result.steps == 1
    assert result.messages == [{"role": "assistant", "content": "Partial response"}]


def test_returned_tool_error_is_visible_to_the_model():
    calls = [ToolCall("a", "first", "{}"), ToolCall("b", "second", "{}")]
    client = FakeClient(
        StreamOutcome("", "", calls, "tool_calls"),
        StreamOutcome("done", "", [], "stop"),
    )
    executor = FakeExecutor(ToolResult("0", is_error=True), ToolResult("0"))

    run_agent(client, [], [], executor)

    assert client.requests[1][0][-2:] == [
        {"role": "tool", "tool_call_id": "a", "content": "工具调用失败\n0"},
        {"role": "tool", "tool_call_id": "b", "content": "0"},
    ]


def test_agent_denied_tool_is_not_executed_and_transcript_stays_valid():
    call = ToolCall("deny", "fs__write", '{"path":"x"}')
    client = FakeClient(
        StreamOutcome("", "", [call], "tool_calls"),
        StreamOutcome("ok", "", [], "stop"),
    )
    executor = FakeExecutor()
    results = []

    result = run_agent(
        client,
        [{"role": "user", "content": "write"}],
        [],
        executor,
        callbacks=AgentCallbacks(
            on_tool_approval=lambda _call: False,
            on_tool_result=lambda _call, output: results.append(output),
        ),
    )

    assert executor.calls == []
    assert result.messages[1]["tool_calls"] == [
        {
            "id": "deny",
            "type": "function",
            "function": {"name": "fs__write", "arguments": '{"path":"x"}'},
        }
    ]
    assert result.messages[2]["role"] == "tool"
    assert "拒绝" in result.messages[2]["content"]
    assert results and results[0].is_error
    assert client.requests[1][0][-1] == result.messages[2]


def test_agent_approved_tool_runs_after_callback():
    call = ToolCall("allow", "fs__read", '{"path":"x"}')
    client = FakeClient(
        StreamOutcome("", "", [call], "tool_calls"),
        StreamOutcome("done", "", [], "stop"),
    )
    executor = FakeExecutor(ToolResult("content"))
    approved = []

    result = run_agent(
        client,
        [],
        [],
        executor,
        callbacks=AgentCallbacks(
            on_tool_approval=lambda tool_call: approved.append(tool_call.name) or True
        ),
    )

    assert approved == ["fs__read"]
    assert executor.calls == [("fs__read", {"path": "x"}, 120.0)]
    assert result.content == "done"


def test_agent_worker_preserves_partial_result_when_cancelled_stream_raises():
    class InterruptedClient(FakeClient):
        def stream_with_tools(self, messages, **options):
            if self.requests:
                options["on_delta"]("partial")
                options["cancel"].set()
                raise RuntimeError("stream interrupted")
            return super().stream_with_tools(messages, **options)

    client = InterruptedClient(
        StreamOutcome(
            "",
            "",
            [ToolCall("a", "lookup", "{}")],
            "tool_calls",
        )
    )
    worker = AgentWorker(client, [], [], FakeExecutor(ToolResult("found")))
    completed = []
    worker.completed.connect(completed.append)

    worker.run()

    (result,) = completed
    assert result.stopped and result.steps == 2 and result.content == "partial"
    assert result.messages[-2:] == [
        {"role": "tool", "tool_call_id": "a", "content": "found"},
        {"role": "assistant", "content": "partial"},
    ]
