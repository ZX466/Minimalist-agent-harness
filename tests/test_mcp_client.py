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
from threading import Event
from time import monotonic, sleep

import pytest
from mcp.types import (
    CallToolResult,
    EmbeddedResource,
    ImageContent,
    ListToolsResult,
    TextContent,
    TextResourceContents,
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


def test_loop_creation_failure_reaches_start_caller(monkeypatch):
    def fail_to_create_loop():
        raise RuntimeError("event loop unavailable")

    monkeypatch.setattr(asyncio.events, "new_event_loop", fail_to_create_loop)
    ready = Future()
    mcp_client._run_loop(ready)
    with pytest.raises(RuntimeError, match="event loop unavailable"):
        ready.result(timeout=0)
