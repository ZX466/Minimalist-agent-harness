# 极简 Agent

一个用 **Python + PySide6** 写的极简桌面 AI 助手：三栏布局、流式对话、本地会话存储，界面参考 magpie。

## 功能

- **三栏界面**：左侧会话列表、中间聊天与输入框、右侧设置面板；顶栏可折叠侧栏和设置
- **流式对话**：兼容 OpenAI 接口（默认火山方舟 Agent 套餐），逐字输出，支持推理内容折叠展示
- **自定义接口**：可填写任意 OpenAI 兼容的 `base_url` 与 API Key，一键拉取模型列表，并检测模型是否可用
- **内置模型**：Doubao-Seed 系列、GLM-5.4、Kimi-K3.1/K2.8、DeepSeek-V4.1-Flash 等，可直接在底部下拉框切换
- **可控生成**：发送中可随时停止，保留已生成内容
- **会话管理**：本地 JSON 持久化，自动生成标题，支持重命名、删除、按更新时间排序
- **系统提示词**：内置默认提示词，可在设置中编辑或关闭
- **指令与技能**：扫描 `data/instructions/`、`data/skills/` 下的 Markdown 文件，勾选后拼入系统提示词
- **MCP 配置**：编辑 `data/mcp.json` 中的服务列表（第一阶段仅保存配置，不建立连接）
- **布局与生成参数**：聊天列 / 输入框宽度、同步宽度、温度、最大 tokens、是否展示推理

## 环境要求

- Python 3.11+（项目使用 3.12）
- [uv](https://docs.astral.sh/uv/)

## 安装与运行

```bash
uv sync
uv run python main.py
```

首次启动会自动创建 `data/` 目录，并写入示例指令、技能和空的 MCP 配置。

## 拉取与检测模型

在右侧「接口」中填写 `base_url` 和 API Key 后：

- **拉取模型**：请求 `{base_url}/models`，把返回的模型加入下拉框，并保存到 `settings.json` 的 `models` 字段。
- **检测模型**：用当前模型发一个 `max_tokens=1` 的最小请求，返回延迟即表示可用；失败原因显示在按钮下方。

接口不支持 `/models` 时，可以直接手动输入模型名，再点「检测模型」。火山方舟 Agent 套餐（`/api/plan/v3`）就不支持模型列表，且控制台里的 `Auto` 只能用于网页端调度、不能调用 `/chat/completions`。

内置模型：`Doubao-Seed-2.1-pro`、`Doubao-Seed-2.1-lite`、`Doubao-Seed-2.0-mini`、`Doubao-Seed-Evolving`、`GLM-5.4`、`Kimi-K3.1-Pro`、`Kimi-K2.8-Preview`、`DeepSeek-V4.1-Flash`、`DeepSeek-V4.1-Flash-Economy`。其中 `Kimi-K3.1-Pro` 只接受 `temperature=1`，客户端会自动兼容。

## 配置

设置保存在 `data/settings.json`，也可以直接在右侧设置面板修改：

| 字段 | 说明 |
| --- | --- |
| `base_url` | 接口地址，默认 `https://ark.cn-beijing.volces.com/api/plan/v3` |
| `api_key` | API Key（明文保存在本地，不会上传） |
| `model` | 当前模型名，默认 `DeepSeek-V4.1-Flash` |
| `models` | 「拉取模型」得到的模型列表（自动保存，供下拉框使用） |
| `system_prompt` / `use_system_prompt` | 系统提示词及开关 |
| `instruction_files` / `skill_files` | 启用的指令、技能文件名 |
| `temperature` / `max_tokens` | 生成参数，`max_tokens = 0` 表示不限制 |
| `show_reasoning` | 是否展示推理内容 |
| `chat_width_percent` / `composer_width_percent` / `sync_widths` | 布局宽度 |
| `sidebar_visible` / `settings_visible` / `window_geometry` | 窗口状态 |

会话文件存放在 `data/conversations/`，每个会话一个 JSON。

## 目录结构

```
main.py                 程序入口
app/
  config.py             配置、路径常量、默认值
  models.py             消息与会话数据模型
  storage.py            会话 JSON 读写
  prompt.py             系统提示词与消息组装
  llm.py                OpenAI 兼容客户端、SSE 解析
  worker.py             流式请求线程
  ui/
    main_window.py      主窗口与业务编排
    chat_view.py        消息气泡、Markdown 渲染
    composer.py         输入框、模型选择、发送/停止
    sidebar.py          会话列表
    settings_panel.py   设置面板
    theme.py            浅色主题样式
tests/                  核心与界面测试
docs/plans/             设计文档
```

## 测试与检查

```bash
QT_QPA_PLATFORM=offscreen uv run pytest -q
uvx ruff check app tests main.py
```

## 当前阶段

第一阶段只做纯聊天：没有工具调用、没有真正的 MCP 连接，设置面板中的「检查连接」仅校验配置格式。后续计划见 `docs/plans/2026-11-26-minimalist-agent-design.md`。
