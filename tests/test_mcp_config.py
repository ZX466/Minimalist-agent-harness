from app.mcp_config import parse_args, parse_key_values, validate_mcp_server


def test_parse_args_uses_shell_like_splitting():
    assert parse_args("") == []
    assert parse_args("--root '/tmp/a b' --verbose") == ["--root", "/tmp/a b", "--verbose"]
    assert parse_args(r'E:\workspace "E:\My Files"') == [
        r"E:\workspace",
        r"E:\My Files",
    ]


def test_parse_key_values_skips_blanks_comments_and_splits_once():
    assert parse_key_values("") == {}
    assert parse_key_values("A=1\nB=x=y\n\n# comment\nC = three ") == {
        "A": "1",
        "B": "x=y",
        "C": "three",
    }


def test_validate_mcp_server_accepts_stdio_and_http():
    assert validate_mcp_server(
        {"name": "fs", "transport": "stdio", "command": "npx"}
    ) == ""
    assert validate_mcp_server(
        {"name": "web", "transport": "http", "url": "https://example.com/mcp"}
    ) == ""


def test_validate_mcp_server_rejects_missing_fields():
    assert "名称" in validate_mcp_server({"transport": "stdio", "command": "npx"})
    assert "命令" in validate_mcp_server({"name": "fs", "transport": "stdio"})
    assert "URL" in validate_mcp_server({"name": "web", "transport": "http"})
    assert "传输方式" in validate_mcp_server(
        {"name": "x", "transport": "websocket", "url": "https://example.com"}
    )
