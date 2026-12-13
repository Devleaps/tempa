"""Each MCP server's tools reuse the argument models built once per process, yet call their own app."""

from typing import Any

from tempa_api.mcp_server import build_mcp


async def app_one(scope: Any, receive: Any, send: Any) -> None:
    raise AssertionError("not called")


async def app_two(scope: Any, receive: Any, send: Any) -> None:
    raise AssertionError("not called")


def test_a_second_server_reuses_the_tool_schemas_with_its_own_functions() -> None:
    first = build_mcp(app_one, "https://tempa.test")
    second = build_mcp(app_two, "https://tempa.test")

    first_tools = {tool.name: tool for tool in first._tool_manager.list_tools()}
    second_tools = {tool.name: tool for tool in second._tool_manager.list_tools()}
    assert first_tools.keys() == second_tools.keys()
    assert len(first_tools) > 100

    for name, tool in first_tools.items():
        other = second_tools[name]
        assert other.fn is not tool.fn, name  # a closure over its own app
        assert other.fn.__code__ is tool.fn.__code__, name
        assert other.fn_metadata is tool.fn_metadata, name  # the pydantic work, done once
        assert other.parameters == tool.parameters, name
        assert other.description == tool.description, name
        assert other.annotations == tool.annotations, name
