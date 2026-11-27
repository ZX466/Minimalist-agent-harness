# 极简 Agent

Python + PySide6 桌面 AI 助手：三栏界面、流式对话、会话本地保存，支持任意 OpenAI 兼容接口与 MCP 工具调用。界面参考 magpie。

## 功能

- **三栏界面**：会话列表 / 聊天与输入 / 设置面板，可折叠侧栏和设置
- **流式对话**：逐字输出，思考过程可折叠，发送中可停止
- **模型接入**：自定义 `base_url`、API Key、模型；支持拉取模型列表与最小请求检测
- **MCP 工具**：连接 stdio / Streamable HTTP / SSE 服务器，模型多步调用工具直到给出答案
- **工具卡片**：参数与结果可折叠，状态可见，整轮工具记录随会话持久化、重启可回放
- **工具确认**：默认每次调用前询问，可切换自动执行；拒绝会作为工具结果回填
- **会话与提示词**：本地 JSON 存储、自动标题、重命名/删除；系统提示词与指令、技能文件可勾选

## 运行

要求 Python 3.11+ 与 [uv](https://docs.astral.sh/uv/)：

```bash
uv sync
uv run python main.py
```

首次启动自动创建 `data/`（配置、会话、示例指令/技能、空的 MCP 配置）。

## 模型

默认火山方舟 Agent 套餐 `https://ark.cn-beijing.volces.com/api/plan/v3`，默认模型 `DeepSeek-V4.1-Flash`。右侧设置可改接口与 Key，点「拉取模型」请求 `/models`，或手动输入模型名后点「检测模型」。

内置模型包括 Doubao-Seed 系列、GLM-5.4、Kimi-K3.1/K2.8、DeepSeek-V4.1-Flash 等；Kimi-K3.1-Pro 会自动使用 `temperature=1`。火山套餐不支持 `/models`，控制台里的 `Auto` 也不能直接调用接口。

## MCP 工具

在 `data/mcp.json` 配置服务器，然后在设置中打开「使用全部 MCP 服务器」：

```json
{
  "servers": [
    {
      "name": "filesystem",
      "transport": "stdio",
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "E:/workspace"]
    }
  ]
}
```

- 支持 `stdio`、`http`（Streamable HTTP）、`sse`；`enabled: false` 可跳过服务器
- 工具结果超过 20000 字符会截断，单轮最多 8 步
- 单个服务器失败不影响其他服务器和普通聊天；设置中可查看状态并「重新连接」
- 「工具确认」可选每次询问（默认）或自动执行

## 数据

- `data/settings.json`：配置，`api_key` 明文保存在本地
- `data/conversations/*.json`：每会话一个文件
- `data/` 已在 `.gitignore` 中排除

## 项目结构

```
main.py
app/
  config.py  models.py  storage.py  prompt.py
  llm.py     agent.py   mcp_client.py  worker.py
  ui/        main_window.py  chat_view.py  composer.py
             sidebar.py  settings_panel.py  theme.py
tests/       核心与界面测试
docs/plans/  设计文档
```

## 测试

```bash
QT_QPA_PLATFORM=offscreen uv run pytest -q
uvx ruff check app tests main.py
```

## 状态

第二阶段已完成：真实 MCP 连接、工具循环、工具卡片、工具确认与会话回放。暂不提供内置文件/终端工具（由 MCP 提供），也不支持多 agent、计划模式、附件、多 Tab、深色主题与打包。详见 `docs/plans/`。
