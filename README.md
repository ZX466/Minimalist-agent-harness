# 极简 Agent

Python + PySide6 桌面 AI 助手：三栏界面、流式对话、会话本地保存，支持任意 OpenAI 兼容接口与 MCP 工具调用。界面参考 magpie。

## 功能

- **三栏界面**：会话列表 / 聊天与输入 / 设置面板，可折叠侧栏和设置
- **流式对话**：逐字输出，思考过程可折叠 / 展开 / 隐藏，发送中可停止
- **模型接入**：自定义 `base_url`、API Key、模型；支持拉取模型列表与最小请求检测；内置模型仅作火山 Agent Plan 兜底
- **MCP 工具**：连接 stdio / Streamable HTTP / SSE 服务器，模型多步调用工具直到给出答案
- **工具卡片**：参数与结果可折叠，状态可见，整轮工具记录随会话持久化、重启可回放
- **工具确认**：默认每次调用前展示完整参数并询问；可逐个工具设置允许 / 询问 / 禁止，拒绝会作为工具结果回填
- **MCP 配置**：设置面板内添加、编辑、删除服务器，可单独启用 / 停用并自动重连
- **工作文件夹**：设置面板可选择目录，写入系统提示作为模型默认工作目录；不改变 MCP 配置或权限，应用不提供内置文件工具
- **会话与提示词**：本地 JSON 存储、自动标题、重命名 / 删除；系统提示词优先，指令、技能从文件夹扫描后勾选启用（技能支持 `技能目录/SKILL.md`），可刷新或打开来源目录

## 运行

要求 Python 3.11+ 与 [uv](https://docs.astral.sh/uv/)：

```bash
uv sync
uv run python main.py
```

首次启动自动创建 `data/`（配置、会话、空的指令 / 技能目录、空的 MCP 配置），不会自动写入示例指令或技能内容。

## 模型

默认使用火山方舟 Agent 套餐：

- 地址：`https://ark.cn-beijing.volces.com/api/plan/v3`
- 默认模型：`DeepSeek-V4.1-Flash`

在右侧设置中填写 API Key，即可通过「拉取模型」请求 `/models`，也可以手动输入模型名后点「检测模型」。

模型列表来源：

- 火山 Agent Plan 地址不支持 `/models`，没有拉取结果时显示内置模型列表作为兜底；拉取失败时也使用该列表。
- 其他 `base_url` 只显示拉取到的模型；拉取失败不会混入内置模型。
- 拉取成功时，以接口返回的模型列表为准，并替换之前的内置或旧列表。

内置模型包括 Doubao-Seed 系列、GLM-5.4、Kimi-K3.1/K2.8、DeepSeek-V4.1-Flash 等；Kimi-K3.1-Pro 会自动使用 `temperature=1`。控制台里的 `Auto` 不能直接调用接口。

## 提示词与技能

- 系统提示词在设置面板中编辑，默认启用，也可以关闭。
- 指令从 `data/instructions/` 扫描，支持 `.md` 和 `.txt` 文件。
- 技能支持 `data/skills/<技能名>/SKILL.md` 目录结构，也兼容 `data/skills/` 下直接的 `.md` / `.txt` 文件。
- 在设置面板勾选后，内容按「系统提示词 → 指令 → 技能」的顺序注入；列表中会显示来源目录，可刷新或打开来源目录。

## MCP 工具

在设置面板的「MCP 服务器」中点击「添加服务器」，可以用表单填写名称、传输方式和命令 / URL，也可以切到「JSON」标签直接粘贴服务器配置；保存后自动重连。也可以直接编辑 `data/mcp.json`：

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
- 服务器行内可单独启用 / 停用、编辑、删除；连接状态和工具数量会实时显示
- 工具结果超过 20000 字符会截断；工具调用上限默认 50 步，可在设置里调整为 0–200（0 表示不限制）
- 单个服务器失败不影响其他服务器和普通聊天；设置中可查看状态并「重新连接」
- 「工具确认」默认每次询问，可切换自动执行；连接后可在「单个工具权限」中按 MCP 服务器分组，逐个设置允许 / 询问 / 禁止，禁止的工具不会暴露给模型

## 工作文件夹

设置面板的「工作文件夹」可选择或清除目录。选择后，系统提示会附带当前目录，模型处理文件任务时优先在该目录内操作。

这个目录只是给模型的上下文，不会改变 MCP 服务器的启动目录、参数或权限；应用本身也没有内置文件 / 终端工具。因此 agent 不会自行修改文件，所有文件操作只能来自你配置并启用的 MCP 服务器。

当本轮没有可用的 MCP 工具时，系统提示会明确禁止模型调用 Bash、终端或文件工具，避免它编造工具调用；有工具时也会要求只使用接口提供的工具。如需让某个 MCP 文件服务器使用这个目录，请在该服务器自己的参数里显式填写路径；应用不会自动注入。

> MCP 工具由外部服务器执行，应用只能决定是否调用，无法在进程内替外部服务器做文件系统沙箱。需要限制写入范围时，请在 MCP 服务器自身的配置中限定根目录，并保留「每次询问」或按工具设置「禁止」。

## 数据

- `data/settings.json`：配置，`api_key` 明文保存在本地
- `data/conversations/*.json`：每会话一个文件
- `data/instructions/`：指令来源目录
- `data/skills/`：技能来源目录，支持 `<技能名>/SKILL.md`
- `data/mcp.json`：MCP 服务器配置
- `data/` 已在 `.gitignore` 中排除

## 项目结构

```
main.py
app/
  config.py        配置、路径与模型预设
  models.py        会话数据模型
  storage.py       会话 JSON 存储
  prompt.py        系统提示词与指令 / 技能组装
  llm.py           OpenAI 兼容客户端与模型列表
  agent.py         工具调用循环
  mcp_client.py    MCP 连接与工具调用
  mcp_config.py    MCP 配置解析与校验
  permissions.py   工具权限解析
  worker.py        Qt 工作线程
  ui/
    main_window.py      主窗口与设置面板
    chat_view.py        消息、工具卡片与推理折叠
    composer.py         输入框、模型选择与停止
    sidebar.py          会话列表
    settings_panel.py   接口、提示词、MCP 与布局设置
    mcp_dialog.py       MCP 服务器表单 / JSON 编辑
    approval_dialog.py  工具调用确认
    theme.py            主题与样式
tests/          核心与界面测试
docs/plans/     设计文档
```

## 测试

```bash
QT_QPA_PLATFORM=offscreen uv run pytest -q
uvx ruff check app tests main.py
```

## 状态

- 已实现：真实 MCP 连接、工具循环、工具卡片、工具确认、MCP 配置管理、工作文件夹、提示词与技能加载、会话回放。
- 工具调用上限可配置，默认 50 步；单工具权限支持按 MCP 服务器分组设置为允许 / 询问 / 禁止。
- 暂不提供：内置文件 / 终端工具（由 MCP 提供）、多 agent、计划模式、附件、多 Tab、深色主题与打包。详见 `docs/plans/`。
