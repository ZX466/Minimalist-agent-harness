"""MCP 配置文本解析与校验。"""

from __future__ import annotations

import shlex
from typing import Any

MCP_TRANSPORTS = ("stdio", "http", "sse")


def parse_args(text: str) -> list[str]:
    """按 shell 风格拆分参数；引号内的空格保留。"""
    if not text.strip():
        return []
    try:
        parts = shlex.split(text, posix=False)
    except ValueError:
        return text.split()
    return [
        part[1:-1]
        if len(part) >= 2 and part[0] == part[-1] and part[0] in "'\""
        else part
        for part in parts
    ]


def parse_key_values(text: str) -> dict[str, str]:
    """解析每行一个 KEY=VALUE 的配置；忽略空行、注释和无等号的行。"""
    values: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key:
            values[key] = value.strip()
    return values


def validate_mcp_server(server: dict[str, Any]) -> str:
    """返回第一条错误信息；配置有效时返回空字符串。"""
    if not isinstance(server, dict):
        return "服务器配置必须是对象"
    if not str(server.get("name") or "").strip():
        return "名称不能为空"
    transport = (
        str(server.get("transport") or server.get("type") or "stdio").strip().lower()
    )
    if transport not in MCP_TRANSPORTS:
        return f"不支持的传输方式：{transport}"
    if transport == "stdio" and not str(server.get("command") or "").strip():
        return "stdio 服务器需要填写命令"
    if transport in ("http", "sse") and not str(server.get("url") or "").strip():
        return f"{transport.upper()} 服务器需要填写 URL"
    return ""
