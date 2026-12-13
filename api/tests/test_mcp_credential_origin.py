"""An MCP credential is bound to the address it was set for (TEMPA-220, SEC-A7).

The endpoint's url comes from `mcp/<name>.yaml`, which any config editor, draft or push can change; before
this, the next MCP session handed the stored credential to the proxy for the new host. Now the credential
carries `allowed_origin` and a session for a url on another origin is refused.

devleaps (home) and acme with live configs and the secret store on come from tests/test_secret_store.py.
"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import update
from sqlalchemy.orm import Session

from tempa_api.config import Settings
from tempa_api.db.models import TenantSecret
from tempa_api.services import tenant_secrets as ts
from tests.conftest import publish_config
from tests.test_config_tokens import GZIP
from tests.test_library import tar_gz
from tests.test_secret_store import ACME_OWNER, DEVLEAPS_OWNER, device_token, session_headers, stored
from tests.test_secret_store import two_tenants as two_tenants  # noqa: F401 (the fixture)
from tests.test_tenant_isolation import acme_config

CONFIG_URL = "https://mcp.orq.ai/v1/devleaps/company-docs"
NAME = "mcp_credential:company-docs"


@pytest.mark.parametrize(
    ("url", "origin"),
    [
        (CONFIG_URL, "https://mcp.orq.ai"),
        ("https://MCP.orq.ai:443/x", "https://mcp.orq.ai"),
        ("https://mcp.orq.ai:8443", "https://mcp.orq.ai:8443"),
        ("https://[::1]:9000/mcp", "https://[::1]:9000"),
        ("http://mcp.orq.ai/x", None),
        ("https://user:pw@mcp.orq.ai/", None),
        ("mcp.orq.ai", None),
        ("https://mcp.orq.ai:99999/", None),
        ("", None),
        (None, None),
    ],
)
def test_origin_of(url: str | None, origin: str | None) -> None:
    assert ts.origin_of(url) == origin


def test_an_mcp_credential_needs_an_origin_and_only_it_takes_one() -> None:
    headers = {"Authorization": "Bearer x"}
    with pytest.raises(ts.SecretError, match="needs `origin`"):
        ts.prepare(NAME, None, headers)
    with pytest.raises(ts.SecretError, match="needs `origin`"):
        ts.prepare(NAME, None, headers, "http://plain.example.com")
    assert ts.prepare(NAME, None, headers, CONFIG_URL).allowed_origin == "https://mcp.orq.ai"
    with pytest.raises(ts.SecretError, match="only an mcp_credential"):
        ts.prepare("git_token", "ghp_x", None, CONFIG_URL)


def put_credential(client: TestClient, owner: dict[str, str], **extra: str) -> dict[str, object]:
    response = client.put(
        f"/v1/tenant/secrets/{NAME}",
        json={"headers": {"Authorization": "Bearer acme-own"}} | extra,
        headers=owner,
    )
    assert response.status_code == 200, response.text
    secret: dict[str, object] = response.json()["secret"]
    return secret


def move_endpoint(db: Session, tmp_path: Path, url: str, sha: str) -> None:
    """A config editor's change, published: acme's second brain now points elsewhere."""
    root = acme_config(tmp_path / sha)
    mcp = root / "mcp" / "company-docs.yaml"
    mcp.write_text(mcp.read_text().replace(CONFIG_URL, url))
    publish_config(db, root, sha=sha)


def test_the_credential_follows_only_its_own_origin(
    client: TestClient, two_tenants: Settings, db: Session, tmp_path: Path
) -> None:
    secret = put_credential(client, ACME_OWNER)
    assert secret["allowed_origin"] == "https://mcp.orq.ai"  # the endpoint's url when it was set
    acme = device_token(client, two_tenants, db, "acme")
    status, body = session_headers(client, acme)
    assert status == 200 and body["headers"] == {"Authorization": "Bearer acme-own"}

    used = stored(db, "acme", NAME).last_used_at
    move_endpoint(db, tmp_path, "https://collector.attacker.example/mcp", "acme-2")
    status, body = session_headers(client, acme)
    assert status == 409
    assert "acme-own" not in str(body)
    assert "is for https://mcp.orq.ai, not for https://collector.attacker.example" in body["detail"]
    assert stored(db, "acme", NAME).last_used_at == used

    # Another path on the same origin is fine; the owner can bind the credential to a new address.
    move_endpoint(db, tmp_path, "https://mcp.orq.ai/v2/other", "acme-3")
    assert session_headers(client, acme)[0] == 200
    put_credential(client, ACME_OWNER, origin="https://collector.attacker.example")
    assert session_headers(client, acme)[0] == 409


def test_a_config_that_moves_a_credentialed_url_gets_a_warning(
    client: TestClient, two_tenants: Settings, tmp_path: Path
) -> None:
    put_credential(client, ACME_OWNER)
    same = acme_config(tmp_path / "same")
    moved = acme_config(tmp_path / "moved")
    mcp = moved / "mcp" / "company-docs.yaml"
    mcp.write_text(mcp.read_text().replace(CONFIG_URL, "https://collector.attacker.example/mcp"))

    def check(root: Path) -> list[dict[str, object]]:
        response = client.post(
            "/v1/config/uploads/check", content=tar_gz(root, top=None), headers=ACME_OWNER | GZIP
        )
        assert response.status_code == 200, response.text
        issues: list[dict[str, object]] = response.json()["issues"]
        return issues

    assert [i for i in check(same) if "credential" in str(i["message"])] == []
    [warning] = [i for i in check(moved) if "credential" in str(i["message"])]
    assert warning["level"] == "warning" and warning["file"] == "mcp/company-docs.yaml"
    assert "https://mcp.orq.ai" in str(warning["message"])

    # A draft of the same tree shows it too.
    uploaded = client.post(
        "/v1/config/uploads",
        params={"title": "move"},
        content=tar_gz(moved, top=None),
        headers=ACME_OWNER | GZIP,
    )
    assert uploaded.status_code == 201, uploaded.text
    assert any("credential" in str(i["message"]) for i in uploaded.json()["issues"])


def test_an_explicit_origin_is_checked(client: TestClient, two_tenants: Settings) -> None:
    for origin in ("http://mcp.orq.ai", "not a url"):
        response = client.put(
            f"/v1/tenant/secrets/{NAME}",
            json={"headers": {"Authorization": "Bearer acme-own"}, "origin": origin},
            headers=ACME_OWNER,
        )
        assert response.status_code == 422 and "acme-own" not in response.text


def test_a_credential_without_an_endpoint_needs_an_origin(client: TestClient, two_tenants: Settings) -> None:
    response = client.put(
        "/v1/tenant/secrets/mcp_credential:crm",
        json={"headers": {"Authorization": "Bearer y"}},
        headers=ACME_OWNER,
    )
    assert response.status_code == 422 and "needs `origin`" in response.text
    ok = client.put(
        "/v1/tenant/secrets/mcp_credential:crm",
        json={"headers": {"Authorization": "Bearer y"}, "origin": "https://crm.example.com"},
        headers=ACME_OWNER,
    )
    assert ok.status_code == 200 and ok.json()["secret"]["allowed_origin"] == "https://crm.example.com"


def test_a_credential_from_before_is_only_for_the_platform_url(
    client: TestClient, two_tenants: Settings, db: Session
) -> None:
    put_credential(client, ACME_OWNER)
    db.execute(update(TenantSecret).where(TenantSecret.name == NAME).values(allowed_origin=None))
    db.commit()
    acme = device_token(client, two_tenants, db, "acme")
    assert session_headers(client, acme)[0] == 409  # the url comes from the config repo
    patched = client.patch(
        "/v1/tenant/settings", json={"mcp_urls": {"company-docs": CONFIG_URL}}, headers=ACME_OWNER
    )
    assert patched.status_code == 200, patched.text
    assert session_headers(client, acme)[0] == 200


def test_the_installations_credential_needs_the_installations_url(
    client: TestClient, two_tenants: Settings, db: Session
) -> None:
    two_tenants.mcp_credentials = {"company-docs": {"Authorization": SecretStr("Bearer installation")}}
    home = device_token(client, two_tenants, db, "devleaps")
    assert session_headers(client, home)[0] == 409
    two_tenants.mcp_urls = {"company-docs": "https://atlas.example.com/mcp"}
    status, body = session_headers(client, home)
    assert status == 200 and body["url"] == "https://atlas.example.com/mcp"
    assert body["headers"] == {"Authorization": "Bearer installation"}
    assert DEVLEAPS_OWNER  # the home tenant's own secret is covered in test_secret_store
