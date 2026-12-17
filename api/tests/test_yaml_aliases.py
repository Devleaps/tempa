"""YAML alias expansion ("billion laughs") cannot exhaust tempa-api's memory (TEMPA-219, SEC-A8).

A 423-byte tenant.yaml with nested aliases expanded to 4.3 MB at depth 5 and about 28 GB at depth 9, through
`str()` on `sync_interval` and the echoed value in the issue. Aliases are now refused while composing, before
anything expands; `sync_interval` must be a string; issue messages are capped.
"""

import shutil
import time
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from tempa_config import load_and_validate
from tempa_config.issues import MAX_MESSAGE, Issue
from tempa_config.model import parse_settings
from tempa_config.tree_edit import EditError, read_tree
from tempa_config.yaml_lines import YamlError, load_yaml, safe_load
from tests.conftest import CONFIG_FIXTURE
from tests.test_config_tokens import GZIP, bearer, make_token
from tests.test_git_source import acme_owner as acme_owner  # noqa: F401 (the fixture)
from tests.test_library import tar_gz
from tests.test_tenant_isolation import acme_config


def laughs(depth: int = 9) -> str:
    """The classic: each level a list of ten aliases to the one before."""
    lines = ['a0: &a0 ["lol","lol","lol","lol","lol","lol","lol","lol","lol","lol"]']
    for level in range(1, depth + 1):
        refs = ",".join([f"*a{level - 1}"] * 10)
        lines.append(f"a{level}: &a{level} [{refs}]")
    return "\n".join(lines) + "\n"


def test_aliases_are_refused_before_they_expand() -> None:
    started = time.monotonic()
    with pytest.raises(yaml.YAMLError, match="aliases"):
        safe_load(laughs())
    with pytest.raises(YamlError, match="aliases"):
        load_yaml(laughs())
    assert time.monotonic() - started < 1


def test_a_merge_key_alias_is_refused_too_and_anchors_alone_load() -> None:
    with pytest.raises(yaml.YAMLError):
        safe_load("base: &b {x: 1}\nother:\n  <<: *b\n")
    assert safe_load("base: &b {x: 1}\n") == {"base": {"x": 1}}
    assert load_yaml("id: acme\nname: &n Acme\n") == {"id": "acme", "name": "Acme"}


def test_a_tenant_yaml_with_a_billion_laughs_is_an_issue(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    shutil.copytree(CONFIG_FIXTURE, repo)
    tenant = repo / "tenant.yaml"
    tenant.write_text(tenant.read_text() + laughs())
    model, issues = load_and_validate(repo)
    assert model is None
    assert any(i.file == "tenant.yaml" and "aliases" in i.message for i in issues)


@pytest.mark.parametrize("value", [["30m"], {"a": "30m"}, 30, True, None])
def test_sync_interval_must_be_a_string(value: object) -> None:
    with pytest.raises(ValueError, match="sync_interval must be a duration"):
        parse_settings({"sync_interval": {"mode": "open", "value": value}})


def test_a_bad_duration_is_quoted_shortly() -> None:
    with pytest.raises(ValueError) as caught:
        parse_settings({"sync_interval": {"mode": "open", "value": "x" * 100_000}})
    assert len(str(caught.value)) < 120


def test_issue_messages_are_capped() -> None:
    issue = Issue("tenant.yaml", 1, "y" * 100_000)
    assert len(issue.message) == MAX_MESSAGE and issue.message.endswith("…")
    assert Issue("tenant.yaml", 1, "short").message == "short"


def test_the_tree_editor_refuses_aliases_in_a_node_file(tmp_path: Path) -> None:
    files = {"tenant.yaml": f"id: acme\nname: Acme\n{laughs()}".encode()}
    with pytest.raises(EditError):
        read_tree(files)


def test_the_upload_check_answers_an_alias_bomb_with_an_issue(
    client: TestClient, acme_owner: None, tmp_path: Path
) -> None:
    root = acme_config(tmp_path / "bomb")
    tenant = root / "tenant.yaml"
    tenant.write_text(tenant.read_text() + laughs())
    token = make_token(client)["token"]
    response = client.post(
        "/v1/config/uploads/check", content=tar_gz(root, top=None), headers=bearer(token) | GZIP
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["valid"] is False
    assert any("aliases" in issue["message"] for issue in body["issues"])
    assert len(response.content) < 100_000
