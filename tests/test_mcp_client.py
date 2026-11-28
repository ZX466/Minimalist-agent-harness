from __future__ import annotations

import asyncio
import ctypes
import json
import os
import re
import sys
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import asynccontextmanager
from ctypes import wintypes
from textwrap import dedent
from threading import Event, current_thread
from time import monotonic, sleep
from unittest.mock import AsyncMock, Mock

import pytest
from mcp import ClientSession
from mcp.types import (
    CallToolResult,
    EmbeddedResource,
    ImageContent,
    ListToolsResult,
    TextContent,
    TextResourceContents,
    Tool,
)

from app import mcp_client
from app.config import load_mcp_servers
from app.mcp_client import MCPError, MCPManager, ToolResult, _tool_name, _tool_result


def test_tool_name_keeps_only_allowed_characters():
    assert _tool_name("local/库-1", "read.file?", {}) == "local__-1__read_file_"


def test_long_tool_names_keep_hash_and_collision_suffix_within_limit():
    server = "s" * 60
    name = _tool_name(server, "tool-1", {})
    other = _tool_name(server, "tool-2", {})
    collision = _tool_name(server, "tool-1", {name})
    third = _tool_name(server, "tool-1", {name, collision})

    assert re.fullmatch(r"s{55}_[a-f0-9]{8}", name)
    assert other != name
    assert len(collision) == len(third) == 64
    assert collision.endswith(f"{name[-9:]}__2")
    assert third.endswith(f"{name[-9:]}__3")


def test_config_ignores_disabled_servers_and_prefers_transport(tmp_path):
    path = tmp_path / "mcp.json"
    path.write_text(
        json.dumps(
            {
                "servers": [
                    {"name": "disabled", "enabled": False},
                    {"name": "default"},
                    {"name": "legacy", "type": "sse"},
                    {"name": "explicit", "transport": "http", "type": "stdio"},
                ]
            }
        ),
        encoding="utf-8",
    )
    manager = MCPManager(load_mcp_servers(path))

    try:
        manager.start()
        statuses = manager.server_status()
        assert [(status.name, status.transport) for status in statuses] == [
            ("default", "stdio"),
            ("legacy", "sse"),
            ("explicit", "http"),
        ]
        assert all(not status.connected and status.error for status in statuses)
        assert manager.list_tools() == []
    finally:
        manager.close()


@pytest.mark.parametrize("is_error", [False, True])
def test_tool_result_text_preserves_order_and_error_flag(is_error):
    result = CallToolResult(
        content=[
            TextContent(type="text", text="first"),
            ImageContent(type="image", data="AA==", mimeType="image/png"),
            EmbeddedResource(
                type="resource",
                resource=TextResourceContents(uri="file:///resource", text="hidden"),
            ),
            TextContent(type="text", text="last"),
        ],
        isError=is_error,
    )

    assert _tool_result(result) == ToolResult(
        "first\n[image]\n[resource]\nlast", is_error
    )


@pytest.fixture(scope="module")
def stdio_config(tmp_path_factory):
    script = tmp_path_factory.mktemp("mcp") / "server.py"
    script.write_text(
        dedent('''\
        import asyncio
        import os

        from mcp.server.fastmcp import FastMCP

        server = FastMCP("test-stdio")

        @server.tool()
        def echo(text: str) -> str:
            """Return tagged text."""
            return f"{os.environ['MCP_TEST_SERVER']}:{text}"

        @server.tool()
        def pid() -> int:
            return os.getpid()

        @server.tool()
        async def slow() -> str:
            await asyncio.sleep(60)
            return "late"

        @server.tool()
        async def exit_after_reply() -> str:
            asyncio.get_running_loop().call_later(0.2, os._exit, 0)
            return "exiting"

        server.run(transport="stdio")
        '''),
        encoding="utf-8",
    )

    def config(name):
        return {
            "name": name,
            "type": "stdio",
            "command": sys.executable,
            "args": [str(script)],
            "env": {"MCP_TEST_SERVER": name},
        }

    return config


def _process_is_running(pid):
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        assert ctypes.get_last_error() == 87  # No process with this PID.
        return False
    try:
        return kernel.WaitForSingleObject(handle, 0) == 258  # WAIT_TIMEOUT
    finally:
        kernel.CloseHandle(handle)


def test_stdio_lifecycle_caches_tools_and_waits_for_process_exit(stdio_config):
    manager = MCPManager([stdio_config("local")])
    try:
        manager.start()
        (status,) = manager.server_status()
        assert (status.name, status.transport, status.connected, status.tool_count) == (
            "local",
            "stdio",
            True,
            4,
        )
        tools = {tool.name: tool for tool in manager.list_tools()}
        echo = tools["local__echo"]
        assert (echo.server, echo.original_name, echo.description) == (
            "local",
            "echo",
            "Return tagged text.",
        )
        assert echo.input_schema["properties"]["text"]["type"] == "string"
        echo.input_schema.clear()
        assert next(
            tool for tool in manager.list_tools() if tool.name == echo.name
        ).input_schema

        assert manager.call_tool(echo.name, {"text": "hello"}) == ToolResult(
            "local:hello"
        )
        pid = int(manager.call_tool("local__pid", {}).content)
        assert _process_is_running(pid)
        with pytest.raises(MCPError, match="missing"):
            manager.call_tool("missing", {})
    finally:
        manager.close()

    assert not _process_is_running(pid)
    assert manager.list_tools() == []
    manager.close()


def test_connection_failure_is_isolated_and_colliding_names_route_correctly(
    stdio_config, tmp_path
):
    bad = stdio_config("broken")
    bad["command"] = str(tmp_path / "nonexistent-command")
    manager = MCPManager([bad, stdio_config("a.b"), stdio_config("a/b")])

    try:
        manager.start()
        failed, first, second = manager.server_status()
        assert failed.name == "broken"
        assert not failed.connected and failed.tool_count == 0 and failed.error
        assert first.connected and second.connected
        assert manager.call_tool("a_b__echo", {"text": "one"}) == ToolResult("a.b:one")
        assert manager.call_tool("a_b__echo__2", {"text": "two"}) == ToolResult(
            "a/b:two"
        )
    finally:
        manager.close()


def test_tool_timeout_keeps_session_usable_across_threads(stdio_config):
    manager = MCPManager([stdio_config("local")])
    try:
        manager.start()
        with pytest.raises(MCPError, match="超时"):
            manager.call_tool("local__slow", {}, timeout=0.1)
        with ThreadPoolExecutor(max_workers=2) as pool:
            one = pool.submit(
                manager.call_tool, "local__echo", {"text": "one"}, timeout=5
            )
            two = pool.submit(
                manager.call_tool, "local__echo", {"text": "two"}, timeout=5
            )
            assert one.result(timeout=6) == ToolResult("local:one")
            assert two.result(timeout=6) == ToolResult("local:two")
    finally:
        manager.close()


def test_disconnected_stdio_server_loses_its_cached_tools(stdio_config):
    manager = MCPManager([stdio_config("local")])
    try:
        manager.start()
        assert manager.call_tool("local__exit_after_reply", {}) == ToolResult("exiting")
        deadline = monotonic() + 4
        while manager.server_status()[0].connected and monotonic() < deadline:
            sleep(0.02)
        (status,) = manager.server_status()
        assert not status.connected and status.tool_count == 0 and status.error
        assert manager.list_tools() == []
        with pytest.raises(MCPError, match="local__echo"):
            manager.call_tool("local__echo", {"text": "disconnected"})
    finally:
        manager.close()


def test_connection_timeout_publishes_status_before_slow_cleanup(monkeypatch):
    cleanup_started = Event()
    release_cleanup = Event()

    class Session:
        def __init__(self, stalled):
            self.stalled = stalled

        async def initialize(self):
            if self.stalled:
                await asyncio.Event().wait()

        async def list_tools(self):
            return ListToolsResult(tools=[])

    @asynccontextmanager
    async def transport(stalled):
        try:
            yield Session(stalled)
        finally:
            if stalled:
                cleanup_started.set()
                await asyncio.to_thread(release_cleanup.wait, 5)

    async def open_session(stack, config, *_):
        return await stack.enter_async_context(transport(config["name"] == "stalled"))

    monkeypatch.setattr(mcp_client, "_open_session", open_session)
    monkeypatch.setattr(mcp_client, "_CONNECT_TIMEOUT", 0.1)
    manager = MCPManager([{"name": "stalled"}, {"name": "ready"}])

    with ThreadPoolExecutor(max_workers=1) as pool:
        starting = pool.submit(manager.start)
        try:
            assert cleanup_started.wait(timeout=3)
            starting.result(timeout=1)
            stalled, ready = manager.server_status()
            assert not stalled.connected and "超时" in stalled.error
            assert ready.connected
        finally:
            release_cleanup.set()
            manager.close()


def test_cancel_pending_interrupts_slow_tool_and_keeps_session_usable(stdio_config):
    manager = MCPManager([stdio_config("local")])
    try:
        manager.start()
        with ThreadPoolExecutor(max_workers=1) as pool:
            slow = pool.submit(manager.call_tool, "local__slow", {}, timeout=5)
            deadline = monotonic() + 3
            while not manager._calls and monotonic() < deadline:
                sleep(0.02)
            assert manager._calls
            manager.cancel_pending()
            with pytest.raises(MCPError, match="已取消"):
                slow.result(timeout=3)
        assert manager.call_tool("local__echo", {"text": "still"}) == ToolResult(
            "local:still"
        )
    finally:
        manager.close()


def test_loop_creation_failure_reaches_start_caller(monkeypatch):
    def fail_to_create_loop():
        raise RuntimeError("event loop unavailable")

    monkeypatch.setattr(asyncio.events, "new_event_loop", fail_to_create_loop)
    ready = Future()
    mcp_client._run_loop(ready)
    with pytest.raises(RuntimeError, match="event loop unavailable"):
        ready.result(timeout=0)


def _echo_session():
    session = AsyncMock(spec=ClientSession)
    session.list_tools.return_value = ListToolsResult(
        tools=[Tool(name="echo", inputSchema={"type": "object"})]
    )
    session.call_tool.return_value = CallToolResult(
        content=[TextContent(type="text", text="ok")]
    )
    return session


@pytest.mark.parametrize(
    "block_loop", [False, True], ids=["async-cleanup", "blocked-loop"]
)
def test_close_bounds_stalled_cleanup_and_isolates_restart(monkeypatch, block_loop):
    cleanup_started = Event()
    release_cleanup = Event()
    new_session_closed = Event()
    owners = []

    @asynccontextmanager
    async def transport():
        old_session = not owners
        owners.append(current_thread())
        try:
            yield _echo_session()
        finally:
            if old_session:
                cleanup_started.set()
                if block_loop:
                    release_cleanup.wait()
                else:
                    while not release_cleanup.is_set():
                        await asyncio.sleep(0.01)
            else:
                new_session_closed.set()

    async def open_session(stack, *_):
        return await stack.enter_async_context(transport())

    monkeypatch.setattr(mcp_client, "_open_session", open_session)
    if block_loop:
        monkeypatch.setattr(mcp_client, "_CLOSE_TIMEOUT", 0.15)
        monkeypatch.setattr(mcp_client, "_JOIN_TIMEOUT", 0.15)
    manager = MCPManager([{"name": "local"}])
    manager.start()
    with ThreadPoolExecutor(max_workers=1) as pool:
        closing = pool.submit(manager.close)
        try:
            assert cleanup_started.wait(timeout=2)
            with pytest.raises(MCPError, match="清理超时") as exc:
                closing.result(timeout=6)
            if block_loop:
                assert "线程退出超时" in str(exc.value)
            else:
                assert not owners[0].is_alive()
            assert manager._runtime is None
            assert manager.list_tools() == manager.server_status() == []
            manager.close()

            pool.submit(manager.start).result(timeout=2)
            release_cleanup.set()
            owners[0].join(timeout=2)
            assert not owners[0].is_alive()
            assert manager.call_tool("local__echo", {}, timeout=1) == ToolResult("ok")
        finally:
            release_cleanup.set()
            manager.close()
    assert new_session_closed.is_set()


def test_close_can_interrupt_a_stalled_startup(monkeypatch):
    initializing = Event()
    release = Event()
    owners = []

    async def open_session(*_):
        owners.append(current_thread())
        initializing.set()
        release.wait()
        return _echo_session()

    monkeypatch.setattr(mcp_client, "_open_session", open_session)
    monkeypatch.setattr(mcp_client, "_CLOSE_TIMEOUT", 0.15)
    monkeypatch.setattr(mcp_client, "_JOIN_TIMEOUT", 0.15)
    manager = MCPManager([{"name": "starting"}])
    with ThreadPoolExecutor(max_workers=2) as pool:
        starting = pool.submit(manager.start)
        try:
            assert initializing.wait(timeout=2)
            closing = pool.submit(manager.close)
            with pytest.raises(MCPError, match="超时"):
                closing.result(timeout=2)
            starting.result(timeout=1)
            assert manager._runtime is None and manager.list_tools() == []
        finally:
            release.set()
            manager.close()
    owners[0].join(timeout=2)
    assert not owners[0].is_alive()


@pytest.mark.parametrize("queued", [True, False], ids=["queued", "executing"])
def test_worker_cancel_finishes_as_stopped_before_event_loop_resumes(
    monkeypatch, queued
):
    from PySide6.QtCore import Qt

    from app.llm import StreamOutcome, ToolCall
    from app.worker import AgentWorker

    session = _echo_session()
    loop_ready = Future()

    async def open_session(*_):
        loop_ready.set_result(asyncio.get_running_loop())
        return session

    monkeypatch.setattr(mcp_client, "_open_session", open_session)
    manager = MCPManager([{"name": "local"}])
    manager.start()
    blocked, release, submitted = Event(), Event(), Event()

    def block_loop():
        blocked.set()
        release.wait()

    async def call_tool(name, arguments):
        if not arguments:
            block_loop()
            await asyncio.Event().wait()
        return CallToolResult(content=[TextContent(type="text", text="ok")])

    session.call_tool.side_effect = call_tool
    submit = asyncio.run_coroutine_threadsafe

    def observe_submission(coro, loop):
        future = submit(coro, loop)
        submitted.set()
        return future

    monkeypatch.setattr(asyncio, "run_coroutine_threadsafe", observe_submission)
    client = Mock()
    client.stream_with_tools.side_effect = [
        StreamOutcome(
            "",
            "",
            [ToolCall("id", "local__echo", "{}")],
            "tool_calls",
        )
    ]
    worker = AgentWorker(client, [], [], manager)
    completed, failures = [], []
    worker.completed.connect(completed.append, Qt.DirectConnection)
    worker.failed.connect(failures.append, Qt.DirectConnection)

    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            if queued:
                loop_ready.result().call_soon_threadsafe(block_loop)
            running = pool.submit(worker.run)
            assert submitted.wait(timeout=2)
            assert blocked.wait(timeout=2)
            worker.cancel()
            running.result(timeout=1)
            assert failures == [] and len(completed) == 1 and completed[0].stopped
            release.set()
            assert manager.call_tool(
                "local__echo", {"after": True}, timeout=2
            ) == ToolResult("ok")
            assert session.call_tool.await_count == (1 if queued else 2)
            session.call_tool.assert_awaited_with("echo", {"after": True})
        finally:
            release.set()
            manager.close()
