"""The client setups in docs/mcp-clients.md (TEMPA-099) are the shapes their clients document, and Tempa's
OAuth takes every redirect URI those clients register.

No client runs here: each snippet is parsed (JSON, TOML, a shell command line) and checked against a JSON
Schema of the client's own configuration format, written from its documentation.
"""

import json
import re
import shlex
import tomllib
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from fastapi.testclient import TestClient

from tests.test_mcp_oauth import authorize, fakes, https, new_client

__all__ = ["fakes", "https"]  # fixtures

DOC = Path(__file__).parents[2] / "docs" / "mcp-clients.md"
MCP_URL = "https://tempa.example.com/mcp"
SNIPPET = re.compile(r"<!-- snippet: ([\w-]+) -->\n```(\w+)\n(.*?)```", re.DOTALL)


def snippets() -> dict[str, tuple[str, str]]:
    """Each `<!-- snippet: name -->` code block of the page: its language and its text."""
    return {name: (lang, body) for name, lang, body in SNIPPET.findall(DOC.read_text())}


def _object(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


HEADERS = {"type": "object", "additionalProperties": {"type": "string"}}
URL = {"const": MCP_URL}


def _servers(key: str, server: dict[str, Any]) -> dict[str, Any]:
    """`{key: {<name>: server}}`, one server, names as the clients allow them."""
    return _object(
        {
            key: {
                "type": "object",
                "minProperties": 1,
                "propertyNames": {"pattern": "^[A-Za-z0-9_-]+$"},
                "additionalProperties": server,
            }
        },
        [key],
    )


# Claude Code `.mcp.json`: mcpServers.<name> with type http, url, optional headers.
CLAUDE_CODE = _servers(
    "mcpServers", _object({"type": {"const": "http"}, "url": URL, "headers": HEADERS}, ["type", "url"])
)
# Codex `config.toml`: [mcp_servers.<name>] with url (streamable HTTP), bearer_token_env_var, http_headers.
CODEX = _servers(
    "mcp_servers",
    _object(
        {
            "url": URL,
            "bearer_token_env_var": {"type": "string", "pattern": "^[A-Z_][A-Z0-9_]*$"},
            "http_headers": HEADERS,
        },
        ["url"],
    ),
)
# Gemini CLI `settings.json`: mcpServers.<name> with httpUrl (streamable HTTP; `url` would be SSE), headers.
GEMINI = _servers("mcpServers", _object({"httpUrl": URL, "headers": HEADERS}, ["httpUrl"]))
# Copilot CLI `~/.copilot/mcp-config.json`: mcpServers.<name> with type http, url, tools, optional headers.
COPILOT_CLI = _servers(
    "mcpServers",
    _object(
        {
            "type": {"const": "http"},
            "url": URL,
            "headers": HEADERS,
            "tools": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        },
        ["type", "url", "tools"],
    ),
)
# VS Code `.vscode/mcp.json`: servers.<name> with type http, url, headers; inputs for prompted secrets.
VSCODE = _object(
    {
        "servers": _servers(
            "servers", _object({"type": {"const": "http"}, "url": URL, "headers": HEADERS}, ["type", "url"])
        )["properties"]["servers"],
        "inputs": {
            "type": "array",
            "items": _object(
                {
                    "type": {"const": "promptString"},
                    "id": {"type": "string"},
                    "description": {"type": "string"},
                    "password": {"const": True},
                },
                ["type", "id", "description", "password"],
            ),
        },
    },
    ["servers"],
)

CONFIGS: dict[str, tuple[str, dict[str, Any]]] = {
    "claude-code-project": ("json", CLAUDE_CODE),
    "codex-oauth": ("toml", CODEX),
    "codex-token": ("toml", CODEX),
    "gemini-oauth": ("json", GEMINI),
    "gemini-token": ("json", GEMINI),
    "copilot-cli-oauth": ("json", COPILOT_CLI),
    "copilot-cli-token": ("json", COPILOT_CLI),
    "vscode-oauth": ("json", VSCODE),
    "vscode-token": ("json", VSCODE),
}
COMMANDS = {
    "claude-code-oauth": ["claude", "mcp", "add", "--transport", "http", "tempa-admin", MCP_URL],
    "claude-code-token": [
        "claude",
        "mcp",
        "add",
        "--transport",
        "http",
        "tempa-admin",
        MCP_URL,
        "--header",
        "Authorization: Bearer ${TEMPA_TOKEN}",
    ],
    "codex-login": ["codex", "mcp", "login", "tempa-admin"],
}
TOKEN_SETUPS = {"claude-code-token", "codex-token", "gemini-token", "copilot-cli-token", "vscode-token"}
"""Each sends a token, by reference only: an environment variable or a prompted input."""
REFERENCES = re.compile(r"Bearer (\$\{TEMPA_TOKEN\}|\$TEMPA_TOKEN|\$\{input:[a-z-]+\})$")


def parsed(name: str) -> Any:
    lang, body = snippets()[name]
    return tomllib.loads(body) if lang == "toml" else json.loads(body)


def test_every_snippet_has_a_check() -> None:
    assert set(snippets()) == set(CONFIGS) | set(COMMANDS)


@pytest.mark.parametrize("name", sorted(CONFIGS))
def test_a_config_snippet_matches_its_clients_format(name: str) -> None:
    lang, schema = CONFIGS[name]
    assert snippets()[name][0] == lang
    jsonschema.validate(parsed(name), schema)


@pytest.mark.parametrize("name", sorted(COMMANDS))
def test_a_command_snippet_is_the_documented_command(name: str) -> None:
    lang, body = snippets()[name]
    assert lang == "sh" and len(body.strip().splitlines()) == 1
    assert shlex.split(body) == COMMANDS[name]


@pytest.mark.parametrize("name", sorted(TOKEN_SETUPS))
def test_a_token_setup_references_the_token_and_never_holds_one(name: str) -> None:
    lang, body = snippets()[name]
    if name == "codex-token":
        assert parsed(name)["mcp_servers"]["tempa-admin"]["bearer_token_env_var"] == "TEMPA_TOKEN"
        return
    header = shlex.split(body)[-1].split(": ", 1)[1] if lang == "sh" else _authorization(parsed(name))
    assert REFERENCES.match(header), header
    assert not re.search(r"ey[A-Za-z0-9_-]{10,}|tdat_|tmrt_", body)  # no JWT or Tempa token in a doc


def _authorization(config: dict[str, Any]) -> str:
    servers = config.get("mcpServers") or config["servers"]
    value: str = servers["tempa-admin"]["headers"]["Authorization"]
    return value


def test_a_schema_refuses_what_its_client_would_not_take() -> None:
    """The schemas have teeth: the common mistakes fail."""
    wrong = [
        (CLAUDE_CODE, {"mcpServers": {"t": {"type": "sse", "url": MCP_URL}}}),
        (GEMINI, {"mcpServers": {"t": {"url": MCP_URL}}}),  # SSE, not streamable HTTP
        (CODEX, {"mcp_servers": {"t": {"url": "https://tempa.devleaps.nl/mcp/"}}}),
        (COPILOT_CLI, {"mcpServers": {"t": {"type": "http", "url": MCP_URL}}}),  # no tools
        (VSCODE, {"mcpServers": {"t": {"type": "http", "url": MCP_URL}}}),  # VS Code says servers
    ]
    for schema, config in wrong:
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(config, schema)


REDIRECTS = {
    "claude.ai": "https://claude.ai/api/mcp/auth_callback",
    "Claude Code": "http://localhost:54121/callback",
    "Codex": "http://127.0.0.1:1455/callback",
    "Gemini CLI": "http://localhost:7777/oauth/callback",
    "Copilot CLI": "http://127.0.0.1:42813/",
    "VS Code": "http://127.0.0.1:33418/",
    "VS Code (web)": "https://vscode.dev/redirect",
}


def test_the_redirect_table_lists_what_is_tested() -> None:
    text = DOC.read_text()
    for uri in REDIRECTS.values():
        documented = re.sub(r":\d+/", ":<port>/", uri) if "33418" not in uri and "7777" not in uri else uri
        assert f"`{documented}`" in text, documented


@pytest.mark.parametrize("client_name", sorted(REDIRECTS))
def test_each_clients_redirect_uri_registers_and_reaches_the_sign_in(
    https: TestClient, fakes: Any, client_name: str
) -> None:
    uri = REDIRECTS[client_name]
    app = new_client(https, uri, client_name=client_name)
    page = authorize(https, app)
    assert page.status_code == 200 and "wants to connect to Tempa" in page.text, page.text
    if uri.startswith("http://"):  # a CLI listens on whatever port is free (RFC 8252)
        other = re.sub(r":\d+/", ":61000/", uri)
        assert authorize(https, app, redirect_uri=other).status_code == 200
