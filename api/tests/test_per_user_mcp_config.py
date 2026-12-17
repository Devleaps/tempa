"""`auth: per-user` on an MCP endpoint (TEMPA-283): each person signs in to the server themselves."""

import pytest
from pydantic import ValidationError

from tempa_config.asset_edit import McpEndpoint, endpoint_file
from tempa_config.model import McpFile
from tempa_config.tree_edit import EditError


def test_per_user_endpoint_with_a_scope() -> None:
    parsed = McpFile.model_validate(
        {"name": "company-docs", "url": "https://atlas.example.com/mcp", "auth": "per-user", "scope": "read"}
    )
    assert (parsed.auth, parsed.scope) == ("per-user", "read")


def test_shared_and_none_stay_as_they_are() -> None:
    assert (
        McpFile.model_validate({"name": "brain", "url": "https://mcp.example.com/x"}).auth == "tempa-device"
    )
    assert (
        McpFile.model_validate({"name": "brain", "url": "http://localhost:9/x", "auth": "none"}).scope is None
    )


def test_per_user_needs_https() -> None:
    with pytest.raises(ValidationError, match="per-user needs an https url"):
        McpFile.model_validate({"name": "brain", "url": "http://atlas.example.com/mcp", "auth": "per-user"})


def test_a_scope_is_only_for_per_user() -> None:
    with pytest.raises(ValidationError, match="scope is only for auth: per-user"):
        McpFile.model_validate({"name": "brain", "url": "https://mcp.example.com/x", "scope": "read"})


@pytest.mark.parametrize("scope", ["", "read\nwrite", 'read "x"', " read"])
def test_a_scope_is_oauth_scope_tokens(scope: str) -> None:
    with pytest.raises(ValidationError):
        McpFile.model_validate(
            {"name": "brain", "url": "https://mcp.example.com/x", "auth": "per-user", "scope": scope}
        )


def test_the_asset_editor_writes_per_user_with_its_scope() -> None:
    endpoint = McpEndpoint(url="https://atlas.example.com/mcp", auth="per-user", scope="read write")
    assert endpoint_file("company-docs", endpoint) == {
        "name": "company-docs",
        "url": "https://atlas.example.com/mcp",
        "auth": "per-user",
        "scope": "read write",
    }


def test_the_asset_editor_refuses_a_scope_on_a_shared_endpoint() -> None:
    with pytest.raises(EditError, match="scope is only for auth: per-user"):
        endpoint_file("brain", McpEndpoint(url="https://mcp.example.com/x", scope="read"))
