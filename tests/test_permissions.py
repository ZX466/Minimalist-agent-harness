from app.permissions import resolve_tool_policy


def test_explicit_tool_permission_overrides_default():
    assert resolve_tool_policy("notes__find", {"notes__find": "ask"}, "allow") == "ask"
    assert resolve_tool_policy("notes__find", {"notes__find": "deny"}, "ask") == "deny"
    assert resolve_tool_policy("notes__find", {"notes__find": "allow"}, "ask") == "allow"


def test_unknown_tool_uses_default_policy():
    assert resolve_tool_policy("notes__find", {}, "ask") == "ask"
    assert resolve_tool_policy("notes__find", {}, "allow") == "allow"


def test_invalid_permissions_fall_back_to_default():
    assert resolve_tool_policy("a", {"a": "bogus"}, "allow") == "allow"
    assert resolve_tool_policy("a", {"a": None}, "ask") == "ask"
    assert resolve_tool_policy("a", {}, "bogus") == "ask"
