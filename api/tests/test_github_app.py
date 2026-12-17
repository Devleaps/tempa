"""The GitHub App (TEMPA-080): off until configured; a platform owner installs it with a signed state and
binds the installation; the config is read with installation tokens (never the shared token); the app's
webhook syncs on a push and posts a commit status on a pull request to the config branch.

Nothing reaches GitHub: a fake app (installations, installation tokens) and a fake GitHub (trees per sha,
recorded statuses and tokens). acme (not the home tenant) and devleaps come from tests/test_git_source.py.
"""

import hashlib
import hmac
import json
import shutil
import time
from pathlib import Path
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.config import Settings
from tempa_api.db.models import AuditLog, ConfigSyncRun, ConfigVersion, Tenant
from tempa_api.routes.config import Clients, get_clients
from tempa_api.services import github_app
from tempa_api.services.github_app import AppError, Installation
from tests.test_config_sync import FakeGitHub
from tests.test_git_source import ACME_OWNER, DEVLEAPS_OWNER, LEAD
from tests.test_git_source import acme_owner as acme_owner  # noqa: F401 (the fixture)
from tests.test_tenant_isolation import acme_config

WEBHOOK_SECRET = "app-webhook-secret-for-tests"
REPO = "acme/tempa-config"
SHARED_TOKEN = "shared-installation-wide-token"
APP_TOKEN = "app-installation-token-77"
CODE = "oauth-code-from-github"


def private_key() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()


KEY = private_key()


class FakeApp:
    def __init__(self) -> None:
        self.installations = {77: "acme-org", 88: "other-org"}
        self.token_requests: list[int] = []

    def installation(self, installation_id: int) -> Installation | None:
        account = self.installations.get(installation_id)
        return Installation(installation_id, account) if account else None

    def installation_token(self, installation_id: int) -> str:
        self.token_requests.append(installation_id)
        return f"app-installation-token-{installation_id}"

    visible = frozenset({77, 88, 999})
    """What the person behind `CODE` sees on GitHub (999: visible to them, but gone from the app)."""

    def user_installations(self, code: str) -> frozenset[int]:
        if code != CODE:
            raise AppError(403, "GitHub did not confirm who installed the app: start the install again")
        return self.visible


@pytest.fixture
def world(
    app: FastAPI,
    settings: Settings,
    acme_owner: None,
    tmp_path: Path,  # noqa: F811
) -> tuple[FakeApp, FakeGitHub]:
    """The app configured; acme's config repo on a fake GitHub (good1, good2, bad)."""
    settings.token_secret = "test-token-secret-0123456789abcdef-xyz"
    settings.github_app_id = "12345"
    settings.github_app_slug = "acme-tempa"
    settings.github_app_private_key = SecretStr(KEY)
    settings.github_app_webhook_secret = SecretStr(WEBHOOK_SECRET)
    settings.github_app_client_id = "Iv1.testclient"
    settings.github_app_client_secret = SecretStr("client-secret-for-tests")
    settings.github_token = SHARED_TOKEN
    settings.web_url = "https://tempa.test"
    fake_app, fake = FakeApp(), FakeGitHub()
    good = acme_config(tmp_path / "good1")
    fake.trees["good1"] = good
    second = tmp_path / "good2"
    shutil.copytree(good, second)
    (second / "tenant.yaml").write_text(
        (second / "tenant.yaml").read_text().replace("name: Acme", "name: Acme 2")
    )
    fake.trees["good2"] = second
    bad = tmp_path / "bad"
    shutil.copytree(good, bad)
    (bad / "tenant.yaml").write_text("id: acme\nname: [unclosed\n")
    fake.trees["bad"] = bad
    fake.heads[f"{REPO}@main"] = "good1"
    app.dependency_overrides[get_clients] = lambda: Clients(github=fake.client, app_api=lambda s: fake_app)
    return fake_app, fake


def bound(client: TestClient, installation_id: int = 77, headers: dict[str, str] = ACME_OWNER) -> Any:
    started = client.post("/v1/config/github-app/install", headers=headers)
    assert started.status_code == 200, started.text
    state = started.json()["state"]
    return client.post(
        "/v1/config/github-app/bind",
        json={"installation_id": installation_id, "state": state, "code": CODE},
        headers=headers,
    )


def deliver(client: TestClient, event: str, payload: dict[str, Any], delivery: str = "g-1") -> Any:
    body = json.dumps(payload).encode()
    signature = "sha256=" + hmac.new(WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
    headers = {"X-GitHub-Event": event, "X-GitHub-Delivery": delivery, "X-Hub-Signature-256": signature}
    return client.post("/v1/config/github-app/webhook", content=body, headers=headers)


def use_app_source(client: TestClient) -> None:
    source = {"kind": "github", "repo": REPO, "credentials": "github_app", "sync_interval_seconds": 0}
    response = client.patch("/v1/tenant/settings", json={"config_source": source}, headers=ACME_OWNER)
    assert response.status_code == 200, response.text


def versions(db: Session) -> list[tuple[str, str]]:
    db.expire_all()
    rows = db.scalars(
        select(ConfigVersion).where(ConfigVersion.tenant_id == "acme").order_by(ConfigVersion.created_at)
    )
    # Leaves out acme's fixture version (acme-1), published before the app.
    return [(v.source_ref, v.status) for v in rows if v.source == "github" and v.source_ref != "acme-1"]


# --- off until configured ----------------------------------------------------------------------------------


def test_the_app_is_off_until_it_is_configured(client: TestClient, acme_owner: None) -> None:  # noqa: F811
    state = client.get("/v1/config/github-app", headers=ACME_OWNER)
    assert state.status_code == 200 and state.json()["enabled"] is False and state.json()["app"] is None
    assert client.post("/v1/config/github-app/install", headers=ACME_OWNER).status_code == 503
    body = {"installation_id": 1, "state": "x" * 20}
    assert client.post("/v1/config/github-app/bind", json=body, headers=ACME_OWNER).status_code == 503
    assert client.post("/v1/config/github-app/webhook", content=b"{}").status_code == 503


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"github_app_id": "1"}, "missing"),
        (
            {
                "github_app_id": "1",
                "github_app_slug": "s",
                "github_app_private_key": "not a key",
                "github_app_webhook_secret": "w",
                "token_secret": "t" * 40,
            },
            "not a PEM private key",
        ),
        (
            {
                "github_app_id": "1",
                "github_app_slug": "s",
                "github_app_private_key": KEY,
                "github_app_webhook_secret": "w",
            },
            "TEMPA_TOKEN_SECRET",
        ),
    ],
)
def test_half_a_configuration_refuses_to_start(values: dict[str, str], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        Settings(**values)  # type: ignore[arg-type]  # values from the environment are strings


# --- installing and binding -------------------------------------------------------------------------------


def test_a_platform_owner_installs_and_binds_the_app(
    client: TestClient, world: tuple[FakeApp, FakeGitHub], db: Session
) -> None:
    state = client.get("/v1/config/github-app", headers=ACME_OWNER).json()
    assert state == {"enabled": True, "app": "acme-tempa", "binding": None, "credentials": "github_app"}
    started = client.post("/v1/config/github-app/install", headers=ACME_OWNER).json()
    assert started["url"].startswith("https://github.com/apps/acme-tempa/installations/new?state=")
    response = bound(client)
    assert response.status_code == 200, response.text
    assert response.json()["binding"] == {"installation_id": 77, "account": "acme-org"}
    assert client.get("/v1/config/github-app", headers=ACME_OWNER).json()["binding"]["installation_id"] == 77
    [entry] = db.scalars(select(AuditLog).where(AuditLog.action == "github_app.bind"))
    assert (entry.tenant_id, entry.actor, entry.target) == ("acme", "owner@acme.example", "77")


def test_the_state_guards_the_binding(
    client: TestClient, world: tuple[FakeApp, FakeGitHub], settings: Settings
) -> None:
    def bind(state: str, installation_id: int = 77) -> int:
        body = {"installation_id": installation_id, "state": state, "code": CODE}
        return client.post("/v1/config/github-app/bind", json=body, headers=ACME_OWNER).status_code

    # Someone else's install, another tenant's, an expired one and a forged one: 403.
    assert bind(github_app.make_state(settings, "acme", "attacker@acme.example")) == 403
    assert bind(github_app.make_state(settings, "devleaps", "owner@acme.example")) == 403
    assert bind(github_app.make_state(settings, "acme", "owner@acme.example", now=time.time() - 3600)) == 403
    good = github_app.make_state(settings, "acme", "owner@acme.example")
    assert bind(good[:-2] + ("AA" if not good.endswith("AA") else "BB")) == 403
    assert bind("no-dot-in-this-state") == 403
    # An installation GitHub does not know: 404.
    assert bind(good, installation_id=999) == 404
    # Only platform owners.
    assert client.post("/v1/config/github-app/install", headers=LEAD).status_code == 403


def start(client: TestClient, headers: dict[str, str] = ACME_OWNER) -> str:
    started = client.post("/v1/config/github-app/install", headers=headers)
    assert started.status_code == 200, started.text
    state: str = started.json()["state"]
    return state


def bind_with(client: TestClient, **body: Any) -> Any:
    return client.post("/v1/config/github-app/bind", json=body, headers=ACME_OWNER)


def test_a_state_binds_once(client: TestClient, world: tuple[FakeApp, FakeGitHub]) -> None:
    """TEMPA-228: the state was good for 15 minutes, for any number of binds."""
    state = start(client)
    assert bind_with(client, installation_id=77, state=state, code=CODE).status_code == 200
    again = bind_with(client, installation_id=88, state=state, code=CODE)
    assert again.status_code == 403 and "already" in again.json()["detail"]


def test_binding_needs_the_persons_proof_of_the_installation(
    client: TestClient, world: tuple[FakeApp, FakeGitHub], db: Session
) -> None:
    """TEMPA-228: an installation id from the request body proves nothing; GitHub's OAuth code with the
    install must show the person can see it. The answer is the same whether it exists or is bound."""
    fake_app, _ = world
    fake_app.visible = frozenset({77})
    for body in (
        {"installation_id": 88, "code": CODE},  # exists, not theirs
        {"installation_id": 12345, "code": CODE},  # does not exist
        {"installation_id": 77},  # no code
        {"installation_id": 77, "code": "a-code-github-never-issued"},
    ):
        response = bind_with(client, state=start(client), **body)
        assert response.status_code == 403, (body, response.text)
    assert bind_with(client, installation_id=77, state=start(client), code=CODE).status_code == 200
    db.expire_all()
    tenant = db.get(Tenant, "acme")
    assert tenant is not None and tenant.platform_settings["github_app"]["installation_id"] == 77


def test_binding_needs_the_oauth_client(
    client: TestClient, world: tuple[FakeApp, FakeGitHub], settings: Settings
) -> None:
    settings.github_app_client_id = None
    settings.github_app_client_secret = None
    response = bind_with(client, installation_id=77, state=start(client), code=CODE)
    assert response.status_code == 503 and "TEMPA_GITHUB_APP_CLIENT_ID" in response.json()["detail"]


def test_bind_is_rate_limited_per_address(
    client: TestClient, world: tuple[FakeApp, FakeGitHub], settings: Settings
) -> None:
    settings.limit_github_app_bind_ip_per_minute = 2
    codes = [
        bind_with(client, installation_id=88, state=start(client), code="wrong").status_code for _ in range(3)
    ]
    assert codes == [403, 403, 429]


def test_half_an_oauth_client_refuses_to_start() -> None:
    values = {
        "github_app_id": "1",
        "github_app_slug": "s",
        "github_app_private_key": KEY,
        "github_app_webhook_secret": "w",
        "token_secret": "t" * 40,
        "github_app_client_id": "Iv1.x",
    }
    with pytest.raises(ValidationError, match="OAuth client"):
        Settings(**values)  # type: ignore[arg-type]  # values from the environment are strings


def test_the_users_installations_come_from_github(settings: Settings) -> None:
    """The real client: the code exchanged for a user token, then every page of /user/installations."""
    settings.github_app_id = "12345"
    settings.github_app_private_key = SecretStr(KEY)
    settings.github_app_client_id = "Iv1.testclient"
    settings.github_app_client_secret = SecretStr("client-secret-for-tests")
    seen: list[tuple[str, str]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.url.path == "/login/oauth/access_token":
            form = dict(x.split("=") for x in request.content.decode().split("&"))
            if form.get("code") != CODE:
                return httpx.Response(200, json={"error": "bad_verification_code"})
            return httpx.Response(200, json={"access_token": "ghu_user"})
        assert request.headers["Authorization"] == "Bearer ghu_user"
        page = int(request.url.params["page"])
        ids = list(range(1, 101)) if page == 1 else [777]
        return httpx.Response(200, json={"installations": [{"id": i} for i in ids]})

    app = github_app.GitHubApp(settings, api_url="https://api.github.test")
    app.client = httpx.Client(base_url="https://api.github.test", transport=httpx.MockTransport(answer))
    settings.github_oauth_url = "https://github.test"
    found = app.user_installations(CODE)
    assert 777 in found and len(found) == 101
    assert seen[0] == ("POST", "/login/oauth/access_token") and len(seen) == 3
    with pytest.raises(AppError) as refused:
        app.user_installations("wrong")
    assert refused.value.status == 403


def test_an_installation_belongs_to_one_tenant(client: TestClient, world: tuple[FakeApp, FakeGitHub]) -> None:
    assert bound(client, headers=DEVLEAPS_OWNER).status_code == 200
    taken = bound(client)
    assert taken.status_code == 409 and "another tenant" in taken.json()["detail"]
    assert bound(client, installation_id=88).status_code == 200


def test_the_app_jwt_is_rs256_from_the_app_id(settings: Settings) -> None:
    settings.github_app_id = "12345"
    settings.github_app_private_key = SecretStr(KEY)
    token = github_app.app_jwt(settings)
    public = serialization.load_pem_private_key(KEY.encode(), None).public_key()
    claims = jwt.decode(token, public, algorithms=["RS256"], options={"verify_exp": False})  # type: ignore[arg-type]
    assert claims["iss"] == "12345" and claims["exp"] - claims["iat"] <= 600


# --- reading the config with installation tokens ------------------------------------------------------------


def test_the_config_is_read_with_the_installation_token_never_the_shared_one(
    client: TestClient, world: tuple[FakeApp, FakeGitHub], db: Session
) -> None:
    fake_app, fake = world
    source = {"kind": "github", "repo": REPO, "credentials": "github_app"}
    refused = client.patch("/v1/tenant/settings", json={"config_source": source}, headers=ACME_OWNER)
    assert refused.status_code == 422  # not installed yet: no credentials of its own
    assert bound(client).status_code == 200
    use_app_source(client)
    assert client.post("/v1/config/sync", headers=ACME_OWNER).status_code == 202
    assert versions(db) == [("good1", "live")]
    assert fake.tokens and set(fake.tokens) == {APP_TOKEN} and SHARED_TOKEN not in fake.tokens
    assert fake_app.token_requests == [77] * len(fake_app.token_requests)
    # Unbound: the source has no credentials any more, and nothing falls back to the shared token.
    forgot = client.delete("/v1/config/github-app", headers=ACME_OWNER).json()
    assert forgot["unbound"] is True and "Uninstall" in forgot["uninstall"]
    fake.tokens.clear()
    fake.heads[f"{REPO}@main"] = "good2"
    client.post("/v1/config/sync", headers=ACME_OWNER)
    assert versions(db) == [("good1", "live")] and SHARED_TOKEN not in fake.tokens


# --- the webhook --------------------------------------------------------------------------------------------


def push(ref: str = "refs/heads/main", after: str = "good2") -> dict[str, Any]:
    return {"ref": ref, "after": after, "installation": {"id": 77}, "repository": {"full_name": REPO}}


def pull(action: str = "opened", sha: str = "good2", base: str = "main", head: str = REPO) -> dict[str, Any]:
    return {
        "action": action,
        "installation": {"id": 77},
        "repository": {"full_name": REPO},
        "pull_request": {"head": {"sha": sha, "repo": {"full_name": head}}, "base": {"ref": base}},
    }


@pytest.fixture
def installed(client: TestClient, world: tuple[FakeApp, FakeGitHub], db: Session) -> FakeGitHub:
    assert bound(client).status_code == 200
    use_app_source(client)
    client.post("/v1/config/sync", headers=ACME_OWNER)
    assert versions(db) == [("good1", "live")]
    return world[1]


def test_a_bad_signature_is_a_bare_401(client: TestClient, installed: FakeGitHub, db: Session) -> None:
    body = json.dumps(push()).encode()
    for headers in (
        {"X-GitHub-Event": "push", "X-Hub-Signature-256": "sha256=" + "0" * 64},
        {"X-GitHub-Event": "push"},
    ):
        response = client.post("/v1/config/github-app/webhook", content=body, headers=headers)
        assert response.status_code == 401 and response.json() == {"detail": "Unauthorized"}
    assert versions(db) == [("good1", "live")]


def test_a_push_to_the_config_branch_syncs_once(
    client: TestClient, installed: FakeGitHub, db: Session
) -> None:
    installed.heads[f"{REPO}@main"] = "good2"
    assert deliver(client, "ping", {"zen": "z", "installation": {"id": 77}}).json() == {"status": "pong"}
    assert deliver(client, "push", push()).json() == {"status": "accepted"}
    assert versions(db)[-1] == ("good2", "live")
    assert deliver(client, "push", push()).json() == {"status": "duplicate", "delivery": "g-1"}
    other = deliver(client, "push", push(ref="refs/heads/feature"), delivery="g-2").json()
    assert other == {"status": "ignored", "reason": "ref refs/heads/feature"}
    runs = db.scalars(select(ConfigSyncRun).where(ConfigSyncRun.trigger == "webhook")).all()
    assert sorted(r.outcome for r in runs) == ["ignored", "ingested"]
    # A push to another repo of the installation, or from an installation no tenant bound: ignored.
    elsewhere = push() | {"repository": {"full_name": "acme/website"}}
    assert deliver(client, "push", elsewhere, delivery="g-3").json()["status"] == "ignored"
    stranger = push() | {"installation": {"id": 5}}
    assert deliver(client, "push", stranger, delivery="g-4").json()["status"] == "ignored"


def test_a_pull_request_to_the_config_branch_gets_a_commit_status(
    client: TestClient, installed: FakeGitHub
) -> None:
    installed.statuses.clear()
    assert deliver(client, "pull_request", pull()).json() == {"status": "checking", "sha": "good2"}
    assert installed.statuses[0] == ("good2", "pending", "Tempa is validating the config")
    sha, state, description = installed.statuses[-1]
    assert (sha, state) == ("good2", "success")
    assert description == "valid; 1 changed, 0 added, 0 removed vs live"

    deliver(client, "pull_request", pull(action="synchronize", sha="bad"), delivery="g-5")
    sha, state, description = installed.statuses[-1]
    assert (sha, state) == ("bad", "failure") and description.startswith("1 error: tenant.yaml")

    installed.statuses.clear()
    to_dev = deliver(client, "pull_request", pull(base="develop"), delivery="g-6").json()
    assert to_dev == {"status": "ignored", "reason": "a pull request to develop"}
    closed = deliver(client, "pull_request", pull(action="closed"), delivery="g-7").json()
    assert closed["status"] == "ignored" and installed.statuses == []


def test_a_pull_request_from_a_fork_is_checked_only_when_the_tenant_opts_in(
    client: TestClient, installed: FakeGitHub
) -> None:
    """TEMPA-221: on a public config repo anyone can open a pull request; checking it downloads and validates
    their tree with the tenant's installation."""
    installed.statuses.clear()
    fork = deliver(client, "pull_request", pull(head="mallory/acme-config"), delivery="f-1").json()
    assert fork == {
        "status": "ignored",
        "reason": "a pull request from a fork (check_fork_pull_requests is off)",
    }
    no_repo = pull()
    no_repo["pull_request"]["head"].pop("repo")
    assert deliver(client, "pull_request", no_repo, delivery="f-2").json()["status"] == "ignored"
    assert installed.statuses == []

    source = {
        "kind": "github",
        "repo": REPO,
        "credentials": "github_app",
        "sync_interval_seconds": 0,
        "check_fork_pull_requests": True,
    }
    response = client.patch("/v1/tenant/settings", json={"config_source": source}, headers=ACME_OWNER)
    assert response.status_code == 200, response.text
    opted_in = deliver(client, "pull_request", pull(head="mallory/acme-config"), delivery="f-3").json()
    assert opted_in == {"status": "checking", "sha": "good2"}


def test_uninstalling_the_app_on_github_forgets_the_binding(
    client: TestClient, installed: FakeGitHub, db: Session
) -> None:
    payload = {"action": "deleted", "installation": {"id": 77}}
    assert deliver(client, "installation", payload).json() == {"status": "unbound"}
    db.expire_all()
    tenant = db.get(Tenant, "acme")
    assert tenant is not None and "github_app" not in (tenant.platform_settings or {})
    [entry] = db.scalars(select(AuditLog).where(AuditLog.action == "github_app.unbind"))
    assert entry.actor == "github:app" and "deleted" in entry.details["reason"]


def test_the_summary_fits_a_commit_status() -> None:
    issues = [{"file": "nodes/x.yaml", "line": 1, "level": "error", "message": "m" * 300}]
    state, text = github_app.check_summary({"valid": False, "errors": 3, "issues": issues, "summary": {}})
    assert state == "failure" and len(text) == 140 and text.startswith("3 errors: nodes/x.yaml")
