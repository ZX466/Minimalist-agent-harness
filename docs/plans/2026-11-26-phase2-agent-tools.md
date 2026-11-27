# 极简 Agent 第二阶段：工具循环与 MCP

- 日期：2026-11-26
- 项目：project9 / Minimalist-agent-harness
- 前置：第一阶段（纯聊天 + 设置）已提交 `856710a`
- 进度：T1 `275a1ef`、T2 `f34be22`、T3 `9e55f2e`、T4 `0edb608` 均已完成；当前 79 个测试通过。T4 由 Claude 主树完成（原派 codex 已撤回）。
- 目标：接入真实 MCP 服务器，模型可自主调用工具，多步循环直到给出最终回答，全过程在 UI 可见、可停止、可持久化

## 1. 范围

**做**

- MCP 连接：stdio、streamable HTTP（SSE 作为兼容项），启动/关闭、列工具、调工具、单服务器故障隔离
- 模型工具调用：解析流式 `tool_calls`，执行后把结果回填给模型，循环直到无工具调用
- 工具过程可视化：调用卡片（工具名、参数、状态、结果折叠）、失败原因
- 对话持久化：工具调用与工具结果随会话保存，重启后可回放
- 设置：MCP 服务器真实连接状态与工具数；工具确认策略

**不做（留到后续）**

- 内置工具（文件/终端）——工具全部来自 MCP
- 多 agent、子任务编排、计划模式
- 附件、多 Tab、深色主题、打包
- 工具结果的结构化渲染（图片等非文本内容先转文本摘要）

## 2. 架构

```
MainWindow (UI 线程)
  └─ AgentWorker(QThread)
       └─ run_agent()  —— app/agent.py
            ├─ OpenAICompatibleClient.stream()  —— SSE，含 tool_calls 增量
            └─ ToolExecutor 协议
                 └─ MCPManager —— app/mcp_client.py
                      └─ 独立 asyncio 事件循环线程
                           ├─ stdio_client(server A)
                           └─ streamablehttp_client(server B)
```

- `MCPManager` 不依赖 Qt，可单测。
- 所有 MCP 异步操作通过 `asyncio.run_coroutine_threadsafe(...).result(timeout)` 转为同步调用，供 agent 线程使用。
- 每个服务器独立 `AsyncExitStack`；单个服务器连接失败只记录状态，不影响其他服务器。

## 3. 接口契约

### 3.1 MCP 层（T1）

```python
@dataclass(frozen=True)
class MCPTool:
    name: str            # 暴露给模型的名称：<server>__<tool>，已清洗
    server: str          # 服务器逻辑名
    original_name: str   # MCP 工具原始名
    description: str
    input_schema: dict[str, Any]

@dataclass(frozen=True)
class ToolResult:
    content: str         # 文本化结果
    is_error: bool = False

class MCPError(Exception): ...

class MCPManager:
    def start(self) -> None: ...                 # 建事件循环线程并连接所有启用的服务器
    def list_tools(self) -> list[MCPTool]: ...   # 只返回连接成功服务器的工具，结果缓存
    def call_tool(self, name: str, arguments: dict[str, Any], *, timeout: float = 120.0) -> ToolResult: ...
    def server_status(self) -> list[ServerStatus]: ...
    def close(self) -> None: ...                 # 关闭会话、停止事件循环线程
```

`ServerStatus`：`name, transport, connected, tool_count, error`。

配置沿用 `data/mcp.json`：

```json
{"servers": [
  {"name": "fs", "transport": "stdio", "command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "E:/tmp"], "env": {}},
  {"name": "web", "transport": "http", "url": "http://127.0.0.1:3001/mcp", "headers": {}}
]}
```

- `transport` 缺省按 `type` 兼容；支持 `stdio`、`http`（streamable HTTP）、`sse`。
- `enabled: false` 的服务器跳过；缺省 true。
- 连接超时 15s，调用超时默认 120s。
- 工具名清洗：只保留 `[A-Za-z0-9_-]`，非法字符转 `_`；`<server>__<tool>` 超过 64 字符时截断并加短哈希；重名追加 `__2`、`__3`。
- 工具结果：拼接 `content` 中的文本块；非文本块写 `[image]`/`[resource]` 占位；`isError` 原样映射。

### 3.2 模型层（T2）

`app/llm.py` 新增：

```python
@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str      # 原始 JSON 字符串

@dataclass
class StreamOutcome:
    content: str
    reasoning: str
    tool_calls: list[ToolCall]
    finish_reason: str

# 新增；保留现有 stream_chat() 签名与行为不变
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
) -> StreamOutcome: ...
```

- 流式 `delta.tool_calls[]` 按 `index` 聚合 `id/function.name/function.arguments` 片段。
- messages 需要支持 `assistant.tool_calls` 与 `role="tool"` 的 `tool_call_id/content`。

### 3.3 Agent 循环（T2）

```python
def run_agent(
    client: OpenAICompatibleClient,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    executor: ToolExecutor,
    *,
    max_steps: int = 8,
    temperature: float,
    max_tokens: int,
    cancel: threading.Event | None,
    callbacks: AgentCallbacks,
) -> AgentResult: ...
```

- 每步调用 `stream_with_tools`；无 `tool_calls` 即结束。
- 有 `tool_calls`：先追加 assistant 消息（content + tool_calls），再逐个执行，追加 `{"role": "tool", "tool_call_id": ..., "content": ...}`，进入下一步。
- 参数 JSON 解析失败、工具异常、超时、用户拒绝：都转成 `is_error=True` 的工具结果回填，让模型自行纠正，不中断整轮。
- 工具结果超过 20000 字符截断，尾部注明 `[truncated]`。
- `max_steps` 用尽：返回已有内容并在末尾追加提示「已达到工具调用上限」。
- 取消：检查 `cancel` 后立即停止，保留已生成内容与已完成工具结果。

`AgentCallbacks`：`on_text_delta`、`on_reasoning`、`on_tool_start(ToolCall)`、`on_tool_result(ToolCall, ToolResult)`。

### 3.4 UI 与持久化（T3）

- `Message` 增加：`tool_calls: list[dict]`、`tool_call_id: str`、`name: str`；`role` 允许 `user/assistant/tool`。
- 一轮 agent 运行完成后整体落盘：assistant 消息 + 每个工具结果各一条消息。
- 聊天区工具卡片：
  - 标题：工具名（可映射回原始名显示）+ 状态（运行中/成功/失败）
  - 参数 JSON 折叠
  - 结果文本折叠，等宽字体，错误红色
- 停止按钮同时取消当前流式请求与工具循环；已完成的工具卡片保留。
- 设置 → MCP：
  - 「检查连接」改为真实连接：显示每个服务器 `已连接 · N 个工具` 或错误
  - 服务器行展示 transport 与工具数；总开关关闭时全部不加载
  - 新增「工具确认」选项：`每次询问`（默认）/ `自动执行`
- `每次询问`：worker 在工具执行前发信号等待；UI 弹确认框（允许/拒绝）；拒绝作为工具错误回填。
- 启动时若 `mcp_master_enabled=false`，不连接任何服务器，工具列表为空。

## 4. 任务拆分

| 编号 | 负责 | 内容 | 依赖 |
| --- | --- | --- | --- |
| T1 | Codex | MCP 客户端基础层：`app/mcp_client.py`、配置解析、名称清洗、状态、单测 | 无 |
| T2 | Codex | 流式 tool_calls 解析、`app/agent.py` 循环、`AgentWorker`、假客户端/假执行器单测 | T1 |
| T3 | Codex | 消息模型与持久化、工具卡片、主窗口接入 AgentWorker（自动执行）、UI 联调测试 | T2 |
| T4 | Codex | 设置面板 MCP 真实状态、工具确认（每次询问 / 自动执行）、重连与开关生效 | T3 |
| T5 | Claude | 文档、集成验收、简单修复、主树提交与汇报 | T1–T4 |

T1 验收：

- `uv add "mcp>=1.0,<2"` 后 `uv run python -c "import mcp"` 正常（2.x 移除了测试所需的 FastMCP，锁定 1.30.0）
- 纯函数（配置解析、名称清洗、结果文本化）单测覆盖
- 至少一个进程内集成测试：本地 stdio MCP 服务器 → start → list_tools → call_tool → close（可用 `mcp.server.fastmcp` 起测试服务器；确实不可行时用可注入的 fake session，并在 talking 说明原因）
- 不修改 UI、`llm.py`、`agent.py`；ruff 与现有 25 个测试保持通过

T2/T3 细则在 T1 完成后再派，避免一次给太多。

## 5. 全局验收

1. `data/mcp.json` 配置一个真实 MCP 服务器，设置面板显示已连接与工具数
2. 提问触发工具调用：聊天区出现工具卡片，模型拿到结果后继续回答，多步调用正常
3. 停止生成可中断流式输出与工具循环，已生成内容保留
4. 重启后会话中的工具卡片完整回放
5. 断开/写错服务器配置时，应用不崩溃，设置面板显示错误，普通聊天仍可用
6. `QT_QPA_PLATFORM=offscreen uv run pytest -q` 全过；`uvx ruff check app tests main.py` 通过

## 6. 实现结果（2026-11-27）

- T1 `275a1ef`：MCP 客户端（stdio / Streamable HTTP / SSE），真实 FastMCP stdio 集成测试与子进程清理验证
- T2 `f34be22`：流式 tool_calls、Agent 多步循环、截断/步数上限/取消
- T3 `9e55f2e`：工具字段持久化、工具卡片、主窗口接入、MCP 后台启停
- T4 `0edb608`：MCP 真实状态、重新连接、工具确认（ask/auto）、开关热切换；由 Claude 主树完成
- 验证：`QT_QPA_PLATFORM=offscreen uv run pytest -q` 79 passed；`uvx ruff check app tests main.py`；`uv run python -m compileall app tests main.py` 均通过
- 未在真实模型 + 真实 MCP 服务器上做人工联调（需要用户 API Key 与服务器配置）；自动化测试覆盖协议层、循环、UI 与持久化

## 7. 风险与待定

- MCP Python SDK 的 stdio 子进程在 Windows 下的清理：`close()` 必须等待所有会话退出，避免僵尸进程
- npx 启动的服务器首次运行可能下载包，连接超时需给出可读提示
- 工具确认弹窗会阻塞 worker：用 `threading.Event` + 超时（默认 5 分钟）避免永久卡死
- 模型上下文膨胀：工具结果截断到 20000 字符；后续可加历史裁剪
