# 极简 Agent 客户端设计文档（第一阶段）

- 日期：2026-11-26
- 项目：project9 / Minimalist-agent-harness
- 目标：复刻 magpie 风格的三栏桌面聊天客户端，纯 Python 实现（Python 代码占比 ≥90%），第一阶段专注「聊天 + 设置」，第二阶段接 agent 工具循环与 MCP。

## 1. 已确认决策

| 决策点 | 结论 |
| --- | --- |
| UI 技术栈 | PySide6（Qt Widgets），QSS 内嵌于 Python，无前端代码 |
| 主题 | 浅色，复刻截图；调色板集中在 `app/ui/theme.py` |
| 模型接入 | OpenAI 兼容 `/chat/completions`，httpx SSE 流式，可配 base_url / api_key / model |
| 数据存储 | 项目内 `data/`，settings.json + 每会话一个 JSON 文件（不入 git） |
| Prompt 组装 | 系统提示词 + 勾选的指令文件 + 勾选的技能内容，全部注入 system message |
| 配置来源 | 应用自带 `data/skills`、`data/instructions`、`data/mcp.json`，界面真实读取 |
| 第一阶段边界 | 聊天、流式、思考过程、会话持久化、设置面板；不做 MCP 连接/工具调用/附件/多 Tab/深色主题/打包 |

## 2. 目录结构

```
main.py                     # 入口
pyproject.toml              # uv 项目
.python-version             # 3.12
app/
  config.py                 # 路径、Settings、首次运行种子文件
  models.py                 # Message / Conversation
  storage.py                # 会话 JSON 读写
  prompt.py                 # system prompt 组装
  llm.py                    # OpenAI 兼容客户端 + SSE 解析
  worker.py                 # QThread 流式请求
  ui/
    theme.py                # 浅色 QSS
    main_window.py          # 顶栏 + 三栏编排 + 业务逻辑
    sidebar.py              # 会话列表
    chat_view.py            # 消息列表 / 气泡 / Markdown
    composer.py             # 输入框 + 模型选择 + 发送
    settings_panel.py       # 右侧设置面板
tests/                      # storage / prompt / SSE 解析单测
```

运行时数据（gitignored）：

```
data/
  settings.json
  conversations/<id>.json
  instructions/*.md
  skills/*.md
  mcp.json
```

## 3. 数据模型

- `Message`：`id, role(user|assistant), content, reasoning, model, created_at`
- `Conversation`：`id, title, created_at, updated_at, messages[]`；标题取首条用户消息截断
- `Settings`：
  - 接口：`base_url, api_key, model`
  - Prompt：`system_prompt, use_system_prompt, instruction_files[], skill_files[]`
  - MCP：`mcp_master_enabled`
  - 生成：`temperature, max_tokens, show_reasoning`
  - 布局：`chat_width_percent, composer_width_percent, sync_widths, sidebar_visible, settings_visible`
  - 窗口：`window_geometry`
  - 版本：`version`

## 4. 流式链路

1. 主线程读取当前设置，组装 `messages`（system + 历史）。
2. `StreamWorker(QThread)` 调 `OpenAICompatibleClient.stream_chat()`。
3. httpx `stream=True` 逐行读 SSE，解析 `data:` JSON，取 `delta.content` 与 `delta.reasoning_content`。
4. 通过 Qt Signal 回主线程：`delta(str)`、`reasoning(str)`、`completed()`、`failed(str)`。
5. UI 增量渲染；完成后 Markdown 整段渲染并落盘。
6. 「停止生成」置 `threading.Event` 中断标志，保留已生成内容。

## 5. 界面布局

**顶栏**（48px）：折叠按钮、应用名、设置齿轮。

**左栏**（220px）：新对话按钮、会话列表（标题 + MM-DD）、右键重命名/删除。

**中栏**：空态为居中 logo +「开始一段对话」+ 居中输入框；有消息后输入框落底。用户消息右侧灰色气泡，助手消息左侧正文；思考过程为可折叠灰块；生成中发送按钮变「停止」。输入框支持 Enter 发送、Shift+Enter 换行。

**右栏**（320px，可折叠）：
- 接口：base_url、api_key（密码框）
- 系统提示词：多行编辑 + 使用开关
- 指令：`instructions/*.md` 勾选 + 文件大小
- 技能：`skills/*.md` 勾选
- MCP 服务器：总开关 + 列表（名称 + stdio/http 标签）+ 检查连接（仅本地配置校验）
- 布局：会话区宽度 50–100%（默认 72%）、输入框宽度 40–100%（默认 70%）、同步调整
- 生成：温度 0–2（默认 0.7）、最大 token（0 = 不限制）、显示思考过程
- 底部版本号

所有设置改动防抖 500ms 写入 `settings.json`；窗口几何在关闭时保存。

## 6. 交互规则

- 会话在首条消息发送时落盘，避免空会话。
- 每次请求读取当下温度/最大 token/模型，历史消息只带 `role + content`。
- 生成中切换会话先停止生成。
- 删除会话二次确认；当前会话被删则回到空态。
- 请求失败在气泡内展示错误并落盘，可继续发送下一条。

## 7. 验收标准

- `uv run python main.py` 打开浅色三栏窗口。
- 填入 base_url / api_key / model 后能流式对话，reasoning 正常折叠展示。
- 会话自动命名、重启后恢复、可重命名/删除。
- 勾选的指令/技能真实进入 system prompt。
- 布局滑块与开关即时生效且持久化。
- `uv run pytest` 通过；`uv run python -m compileall` 通过。
