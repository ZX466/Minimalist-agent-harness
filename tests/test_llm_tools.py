from __future__ import annotations

import json
import threading

import httpx

from app.llm import OpenAICompatibleClient, StreamOutcome, ToolCall


class FragmentedStream(httpx.SyncByteStream):
    def __init__(self, body: bytes) -> None:
        self.body = body

    def __iter__(self):
        for offset in range(0, len(self.body), 7):
            yield self.body[offset : offset + 7]


def _sse_event(delta, *, finish_reason=None):
    event = {"choices": [{"delta": delta, "finish_reason": finish_reason}]}
    return ("data: " + json.dumps(event, ensure_ascii=False) + "\r\n\r\n").encode(
        "utf-8"
    )


def _client(stream, requests):
    def handle(request):
        requests.append(json.loads(request.content))
        return httpx.Response(
            200,
            stream=stream,
            headers={"Content-Type": "text/event-stream"},
        )

    return OpenAICompatibleClient(
        "https://example.invalid/v1",
        "",
        "test-model",
        transport=httpx.MockTransport(handle),
    )


def test_stream_merges_tool_fragments_by_index_and_sends_tool_history():
    stream = FragmentedStream(
        b"".join(
            [
                _sse_event(
                    {
                        "reasoning_content": "先查",
                        "tool_calls": [
                            {
                                "index": 3,
                                "id": "call_",
                                "function": {"name": "lo", "arguments": '{"q":'},
                            },
                            {
                                "index": 0,
                                "id": "first",
                                "function": {"name": "sum", "arguments": "{"},
                            },
                        ],
                    }
                ),
                _sse_event(
                    {
                        "content": "查询中",
                        "reasoning": "再算",
                        "tool_calls": [
                            {"index": 0, "function": {"arguments": '"n":2}'}},
                            {
                                "index": 3,
                                "id": "lookup",
                                "function": {"name": "okup", "arguments": '"雨"}'},
                            },
                        ],
                    }
                ),
                _sse_event({}, finish_reason="tool_calls"),
                b"data: [DONE]\r\n\r\n",
            ]
        )
    )
    requests = []
    messages = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "previous",
                    "type": "function",
                    "function": {"name": "lookup", "arguments": "{}"},
                },
            ],
        },
        {"role": "tool", "tool_call_id": "previous", "content": "prior result"},
    ]
    tools = [
        {
            "type": "function",
            "function": {"name": "lookup", "parameters": {"type": "object"}},
        }
    ]
    reasoning = []
    content = []

    outcome = _client(stream, requests).stream_with_tools(
        messages,
        tools=tools,
        temperature=0.2,
        max_tokens=30,
        on_delta=content.append,
        on_reasoning=reasoning.append,
    )

    assert outcome == StreamOutcome(
        "查询中",
        "先查再算",
        [
            ToolCall("first", "sum", '{"n":2}'),
            ToolCall("call_lookup", "lookup", '{"q":"雨"}'),
        ],
        "tool_calls",
    )
    assert content == ["查询中"]
    assert reasoning == ["先查", "再算"]
    assert requests == [
        {
            "model": "test-model",
            "stream": True,
            "messages": messages,
            "tools": tools,
            "temperature": 0.2,
            "max_tokens": 30,
        }
    ]


def test_missing_tool_id_uses_its_index():
    stream = FragmentedStream(
        _sse_event(
            {
                "tool_calls": [
                    {"index": 7, "function": {"name": "lookup", "arguments": "{}"}},
                ]
            },
            finish_reason="tool_calls",
        )
    )

    outcome = _client(stream, []).stream_with_tools([{"role": "user", "content": "go"}])

    assert outcome.tool_calls == [ToolCall("call_7", "lookup", "{}")]


def test_stream_chat_keeps_plain_text_return_and_callback_order():
    requests = []
    seen = []
    stream = FragmentedStream(
        b"".join(
            [
                _sse_event({"reasoning_content": "why", "content": "你"}),
                _sse_event({"content": "好"}),
                _sse_event({}, finish_reason="stop"),
            ]
        )
    )

    result = _client(stream, requests).stream_chat(
        [{"role": "user", "content": "Hi"}],
        on_delta=lambda value: seen.append(("text", value)),
        on_reasoning=lambda value: seen.append(("reason", value)),
    )

    assert result == "你好"
    assert seen == [("reason", "why"), ("text", "你"), ("text", "好")]
    assert "tools" not in requests[0]


def test_stream_stops_reading_after_a_callback_cancels():
    cancel = threading.Event()

    class CancellableStream(httpx.SyncByteStream):
        def __iter__(self):
            yield _sse_event({"content": "partial", "reasoning_content": "reason"})
            raise AssertionError("read after cancellation")

    outcome = _client(CancellableStream(), []).stream_with_tools(
        [],
        cancel=cancel,
        on_delta=lambda _: cancel.set(),
    )

    assert outcome == StreamOutcome("partial", "reason", [], "")


def test_stream_stops_at_done_without_waiting_for_the_connection_to_close():
    class OpenStream(httpx.SyncByteStream):
        def __iter__(self):
            yield (
                _sse_event({"content": "done"}, finish_reason="stop")
                + b"data: [DONE]\n\n"
            )
            raise AssertionError("read after DONE")

    outcome = _client(OpenStream(), []).stream_with_tools([])

    assert outcome == StreamOutcome("done", "", [], "stop")


def test_cancel_while_reading_keepalives_stops_the_stream():
    cancel = threading.Event()

    class KeepaliveStream(httpx.SyncByteStream):
        def __iter__(self):
            yield _sse_event({"content": "already received"})
            cancel.set()
            yield b": keepalive\n\n"
            raise AssertionError("read another chunk after cancellation")

    outcome = _client(KeepaliveStream(), []).stream_with_tools([], cancel=cancel)

    assert outcome.content == "already received"
