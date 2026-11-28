"""供同步调用方使用的 MCP 会话与工具缓存。"""

from __future__ import annotations

import asyncio
import re
import threading
from collections.abc import Collection, Coroutine, Sequence
from concurrent.futures import CancelledError, Future
from contextlib import AsyncExitStack
from copy import deepcopy
from dataclasses import dataclass, field, replace
from hashlib import sha256
from typing import Any, TypeVar

import httpx
from anyio import BrokenResourceError, ClosedResourceError
from anyio.abc import ObjectReceiveStream
from mcp import ClientSession, StdioServerParameters
from mcp.client.sse import sse_client
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.message import SessionMessage
from mcp.types import CallToolResult, PaginatedRequestParams, TextContent, Tool

from .config import load_mcp_servers

_CONNECT_TIMEOUT = 15.0
_CLOSE_TIMEOUT = 3.0
_JOIN_TIMEOUT = 1.0
_MAX_TOOL_NAME = 64
_INVALID_TOOL_CHAR = re.compile(r"[^a-zA-Z0-9_-]")
_T = TypeVar("_T")


class MCPError(Exception):
    """MCP 操作失败。"""


@dataclass(frozen=True)
class MCPTool:
    name: str
    server: str
    original_name: str
    description: str
    input_schema: dict[str, Any]


@dataclass(frozen=True)
class ToolResult:
    content: str
    is_error: bool = False


@dataclass(frozen=True)
class ServerStatus:
    name: str
    transport: str
    connected: bool
    tool_count: int = 0
    error: str = ""


@dataclass
class _Connection:
    status: ServerStatus
    session: ClientSession | None = None
    tools: list[Tool] = field(default_factory=list)
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    closed: threading.Event = field(default_factory=threading.Event)

    def disconnect(self) -> None:
        self.closed.set()
        self.stop.set()


class _SessionReader(ObjectReceiveStream[SessionMessage | Exception]):
    def __init__(
        self,
        reader: ObjectReceiveStream[SessionMessage | Exception],
        connection: _Connection,
    ) -> None:
        self._reader = reader
        self._connection = connection

    async def receive(self) -> SessionMessage | Exception:
        return await self._reader.receive()

    async def aclose(self) -> None:
        try:
            await self._reader.aclose()
        finally:
            self._connection.disconnect()


def _tool_name(server: str, original_name: str, used_names: Collection[str]) -> str:
    name = _INVALID_TOOL_CHAR.sub("_", f"{server}__{original_name}")
    digest = ""
    if len(name) > _MAX_TOOL_NAME:
        digest = "_" + sha256(name.encode("ascii")).hexdigest()[:8]
    suffix = digest
    candidate = name[: _MAX_TOOL_NAME - len(suffix)] + suffix
    index = 2
    while candidate in used_names:
        suffix = f"{digest}__{index}"
        candidate = name[: _MAX_TOOL_NAME - len(suffix)] + suffix
        index += 1
    return candidate


def _tool_result(result: CallToolResult) -> ToolResult:
    parts = [
        block.text if isinstance(block, TextContent) else f"[{block.type}]"
        for block in result.content
    ]
    return ToolResult("\n".join(parts), result.isError)


def _error_text(error: BaseException) -> str:
    if isinstance(error, BaseExceptionGroup):
        return "，".join(_error_text(cause) for cause in error.exceptions)
    return str(error) or type(error).__name__


async def _bound_session_delete(request: httpx.Request) -> None:
    if request.method == "DELETE":
        request.extensions["timeout"] = httpx.Timeout(_CONNECT_TIMEOUT).as_dict()


async def _open_session(
    stack: AsyncExitStack,
    config: dict[str, Any],
    connection: _Connection,
) -> ClientSession:
    transport = connection.status.transport
    if transport == "stdio":
        parameters = StdioServerParameters(
            command=config["command"],
            args=config.get("args", []),
            env=config.get("env"),
        )
        reader, writer = await stack.enter_async_context(stdio_client(parameters))
    elif transport == "http":
        url = config["url"]
        client = await stack.enter_async_context(
            httpx.AsyncClient(
                headers=config.get("headers"),
                timeout=httpx.Timeout(_CONNECT_TIMEOUT, read=300.0),
                follow_redirects=True,
                event_hooks={"request": [_bound_session_delete]},
            )
        )
        reader, writer, _ = await stack.enter_async_context(
            streamable_http_client(url, http_client=client),
        )
    elif transport == "sse":
        reader, writer = await stack.enter_async_context(
            sse_client(
                config["url"], headers=config.get("headers"), timeout=_CONNECT_TIMEOUT
            ),
        )
    else:
        raise MCPError(f"不支持的 MCP transport {transport!r}")
    # ClientSession 在读循环结束时关闭流，用该信号失效工具并开始清理。
    return await stack.enter_async_context(
        ClientSession(_SessionReader(reader, connection), writer)
    )


async def _list_tools(session: ClientSession) -> list[Tool]:
    page = await session.list_tools()
    tools = list(page.tools)
    while page.nextCursor is not None:
        page = await session.list_tools(
            params=PaginatedRequestParams(cursor=page.nextCursor)
        )
        tools.extend(page.tools)
    return tools


async def _serve_connection(
    config: dict[str, Any],
    connection: _Connection,
    ready: asyncio.Future[_Connection],
) -> None:
    initial_status = connection.status
    try:
        # MCP 的传输和会话使用 AnyIO 取消域，必须在同一任务内进入和退出。
        async with AsyncExitStack() as stack:
            try:
                async with asyncio.timeout(_CONNECT_TIMEOUT):
                    session = await _open_session(stack, config, connection)
                    await session.initialize()
                    tools = await _list_tools(session)
            except Exception as error:  # noqa: BLE001
                message = (
                    f"连接超时（{_CONNECT_TIMEOUT:g} 秒）"
                    if isinstance(error, TimeoutError)
                    else _error_text(error)
                )
                # 清理可能还在等待远端或子进程，先发布这台服务器的启动结果。
                connection.status = replace(initial_status, error=message)
                ready.set_result(connection)
                return
            connection.session = session
            connection.tools = tools
            connection.status = replace(
                initial_status, connected=True, tool_count=len(tools)
            )
            ready.set_result(connection)
            await connection.stop.wait()
    except Exception as error:
        if ready.done():
            raise MCPError(
                f"服务器 {initial_status.name!r} 的会话结束失败。{_error_text(error)}"
            ) from error
        connection.status = replace(initial_status, error=_error_text(error))
        ready.set_result(connection)
    finally:
        connection.disconnect()
        if not ready.done():
            connection.status = replace(initial_status, error="连接已取消")
            ready.set_result(connection)


def _run_loop(ready: Future[asyncio.AbstractEventLoop]) -> None:
    try:
        with asyncio.Runner() as runner:
            loop = runner.get_loop()
            if not ready.set_running_or_notify_cancel():
                return
            ready.set_result(loop)
            loop.run_forever()
    except BaseException as error:
        if ready.cancelled():
            return
        if ready.done():
            raise
        # 把线程初始化失败交给等待 start() 的调用方。
        if ready.set_running_or_notify_cancel():
            ready.set_exception(error)


class _Runtime:
    """每次启动独占一组线程和会话任务，延迟退出的旧线程只能清理自己的资源。"""

    def __init__(self) -> None:
        self.ready: Future[asyncio.AbstractEventLoop] = Future()
        self.thread = threading.Thread(
            target=_run_loop, args=(self.ready,), name="MCPManager", daemon=True
        )
        self.startup: Future[list[_Connection]] | None = None
        self.server_tasks: dict[asyncio.Task[None], asyncio.Event] = {}

    def submit(self, coroutine: Coroutine[Any, Any, _T]) -> Future[_T]:
        try:
            return asyncio.run_coroutine_threadsafe(coroutine, self.ready.result())
        except BaseException:
            coroutine.close()
            raise

    @staticmethod
    def stop_loop(ready: Future[asyncio.AbstractEventLoop]) -> None:
        if ready.cancelled() or ready.exception() is not None:
            return
        loop = ready.result()
        try:
            loop.call_soon_threadsafe(loop.stop)
        except RuntimeError:
            if not loop.is_closed():
                raise


class MCPManager:
    """在专用事件循环线程中运行 MCP，会话可从多个同步线程调用。"""

    def __init__(self, servers: Sequence[dict[str, Any]] | None = None) -> None:
        """省略 servers 时在 start() 读取 data/mcp.json。"""
        self._servers = deepcopy(servers)
        self._start_lock = threading.Lock()
        self._lock = threading.Lock()
        self._runtime: _Runtime | None = None
        self._tools: dict[str, tuple[MCPTool, _Connection]] = {}
        self._connections: list[_Connection] = []
        self._calls: dict[Future[ToolResult], threading.Event] = {}

    def start(self) -> None:
        # 并发 start() 等同一次握手。close() 与 cancel_pending() 只取短期状态锁。
        with self._start_lock:
            with self._lock:
                if self._runtime is not None:
                    return
            servers = load_mcp_servers() if self._servers is None else self._servers
            enabled = [
                server for server in servers if server.get("enabled") is not False
            ]
            if not enabled:
                return

            runtime = _Runtime()
            with self._lock:
                runtime.thread.start()
                self._runtime = runtime
            try:
                runtime.ready.result()
                with self._lock:
                    if self._runtime is not runtime:
                        return
                    runtime.startup = runtime.submit(self._connect(enabled, runtime))
                connections = runtime.startup.result()
                tools: dict[str, tuple[MCPTool, _Connection]] = {}
                for connection in connections:
                    server = connection.status.name
                    for tool in connection.tools:
                        name = _tool_name(server, tool.name, tools)
                        tool_info = MCPTool(
                            name,
                            server,
                            tool.name,
                            tool.description or "",
                            tool.inputSchema,
                        )
                        tools[name] = tool_info, connection
                with self._lock:
                    if self._runtime is runtime:
                        self._tools = tools
                        self._connections = connections
            except CancelledError:
                self.close()
            except BaseException:
                self.close()
                raise

    def list_tools(self) -> list[MCPTool]:
        with self._lock:
            return [
                deepcopy(tool)
                for tool, connection in self._tools.values()
                if not connection.closed.is_set()
            ]

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        timeout: float = 120.0,
    ) -> ToolResult:
        with self._lock:
            entry = self._tools.get(name)
            if entry is None or self._runtime is None:
                raise MCPError(f"未知的 MCP 工具 {name!r}")
            tool, connection = entry
            if connection.closed.is_set():
                raise MCPError(
                    f"调用工具 {name!r} 失败。服务器 {tool.server!r} 的连接已关闭"
                )
            cancelled = threading.Event()
            future = self._runtime.submit(
                self._call(connection, tool.original_name, arguments, cancelled)
            )
            self._calls[future] = cancelled

        try:
            return future.result(timeout)
        except TimeoutError as error:
            cancelled.set()
            future.cancel()
            raise MCPError(f"调用工具 {name!r} 超时（{timeout:g} 秒）") from error
        except CancelledError as error:
            raise MCPError(f"调用工具 {name!r} 已取消") from error
        except Exception as error:
            raise MCPError(f"调用工具 {name!r} 失败。{_error_text(error)}") from error
        finally:
            with self._lock:
                self._calls.pop(future, None)

    def cancel_pending(self) -> None:
        """唤醒正在等待的调用方，并取消排队或执行中的工具。"""
        with self._lock:
            self._cancel_calls_locked()

    def _cancel_calls_locked(self) -> None:
        for future, cancelled in self._calls.items():
            cancelled.set()
            future.cancel()

    def server_status(self) -> list[ServerStatus]:
        with self._lock:
            return [
                replace(
                    connection.status, connected=False, tool_count=0, error="连接已关闭"
                )
                if connection.status.connected and connection.closed.is_set()
                else connection.status
                for connection in self._connections
            ]

    def close(self) -> None:
        with self._lock:
            runtime = self._runtime
            if runtime is None:
                return
            self._runtime = None
            self._tools.clear()
            self._connections.clear()
            self._cancel_calls_locked()
            self._calls.clear()

        errors: list[str] = []
        try:
            if runtime.startup is None:
                # 线程可能还在创建事件循环，此时还没有提交任何会话任务。
                runtime.ready.cancel()
            else:
                runtime.startup.cancel()
                cleanup = runtime.submit(self._disconnect(runtime))
                try:
                    cleanup.result(timeout=_CLOSE_TIMEOUT)
                except TimeoutError:
                    cleanup.cancel()
                    errors.append(f"MCP 清理超时（{_CLOSE_TIMEOUT:g} 秒）")
        except CancelledError:
            pass
        except Exception as error:  # noqa: BLE001 - 汇报清理错误前仍需停止事件循环
            errors.append(f"MCP 清理失败。{_error_text(error)}")
        finally:
            runtime.ready.add_done_callback(runtime.stop_loop)
            if runtime.thread is not threading.current_thread():
                runtime.thread.join(timeout=_JOIN_TIMEOUT)
        if runtime.thread.is_alive():
            errors.append(f"MCP 后台线程退出超时（{_JOIN_TIMEOUT:g} 秒）")
        if errors:
            raise MCPError("。".join(errors))

    async def _connect(
        self, servers: list[dict[str, Any]], runtime: _Runtime
    ) -> list[_Connection]:
        loop = asyncio.get_running_loop()
        pending: list[asyncio.Future[_Connection]] = []
        for config in servers:
            name = str(config.get("name") or "未命名")
            transport = (
                str(config.get("transport") or config.get("type") or "stdio")
                .strip()
                .lower()
            )
            connection = _Connection(ServerStatus(name, transport, False))
            ready = loop.create_future()
            task = asyncio.create_task(_serve_connection(config, connection, ready))
            runtime.server_tasks[task] = connection.stop
            pending.append(ready)
        # 取消启动等待时，由各会话任务自行发布结果并退出。
        await asyncio.wait(pending)
        return [ready.result() for ready in pending]

    @staticmethod
    async def _call(
        connection: _Connection,
        name: str,
        arguments: dict[str, Any],
        cancelled: threading.Event,
    ) -> ToolResult:
        if cancelled.is_set():
            raise asyncio.CancelledError
        session = connection.session
        assert session is not None
        try:
            return _tool_result(await session.call_tool(name, arguments))
        except (BrokenResourceError, ClosedResourceError):
            connection.disconnect()
            raise

    @staticmethod
    async def _disconnect(runtime: _Runtime) -> None:
        for task, stop in runtime.server_tasks.items():
            if runtime.startup is not None and runtime.startup.cancelled():
                task.cancel()
            else:
                stop.set()
        results = await asyncio.gather(*runtime.server_tasks, return_exceptions=True)
        runtime.server_tasks.clear()
        for result in results:
            if isinstance(result, Exception):
                raise result
