"""工具调用权限策略解析。"""

from __future__ import annotations

from typing import Any

TOOL_POLICIES = ("allow", "ask", "deny")


def resolve_tool_policy(
    tool_name: str,
    permissions: dict[str, str] | None,
    default_policy: str,
) -> str:
    """返回工具应使用的策略；显式配置优先，无效配置回退到默认策略。"""
    explicit: Any = None
    if isinstance(permissions, dict):
        explicit = permissions.get(tool_name)
    if explicit in TOOL_POLICIES:
        return str(explicit)
    return default_policy if default_policy in TOOL_POLICIES else "ask"
