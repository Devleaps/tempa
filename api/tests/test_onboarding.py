"""The first-run checklist (TEMPA-106, TEMPA-255): every step derived from real data, only dismissal stored.

`devleaps` is a new tenant without a config; its platform owner is a bootstrap admin (no config maps groups
yet). `acme` is another tenant whose devices, versions, people and decisions must never count for devleaps.
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api import audit
from tempa_api.auth.deps import get_entra_verifier
from tempa_api.auth.tokens import issue_access_token
from tempa_api.config import Settings, get_settings
from tempa_api.db.models import (
    AuditLog,
    ConfigDraft,
    ConfigVersion,
    DecideTally,
    Device,
    Invitation,
    Node,
    Repo,
    Tenant,
    TenantDomain,
    User,
)
from tempa_api.main import create_app
from tempa_api.modules import loader
from tempa_api.services import onboarding
from tempa_api.services.onboarding import Facts
from tests import auth_helpers
from tests import test_mcp_server as mcp
from tests.auth_helpers import auth, entra_token
from tests.test_policy_engine import event

OWNER_TOKEN = entra_token("owner@example.com", [])
OWNER = auth(OWNER_TOKEN)
NOBODY = auth(entra_token("dev@example.com", []))
TOKEN_SECRET = "zz-test-onboarding-token-secret-0123456789"

ORDER = [
    "install_and_login",
    "first_decision",
    "own_baseline",
    "add_teams",
    "invite_developers",
    "choose_plan",
]


def order() -> list[str]:
    """The steps the installation shows: "Choose a plan" only with the cloud module's plans (TEMPA-320); the
    public core's checklist has five. The plan step's own tests are the cloud module's."""
    return ORDER if "plans" in loader.installed().features() else ORDER[:-1]


@pytest.fixture
def new_tenant(settings: Settings, db: Session) -> Settings:
    settings.bootstrap_admins = ["owner@example.com"]
    db.add(Tenant(id="devleaps", name="Devleaps", settings={}))
    db.add(Tenant(id="acme", name="Acme", settings={}))
    db.commit()
    return settings


def steps(answer: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {s["id"]: s for s in answer["steps"]}


def checklist(client: TestClient) -> dict[str, Any]:
    response = client.get("/v1/tenant/onboarding", headers=OWNER)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def user(db: Session, tenant: str, email: str, *, pending: bool = False) -> User:
    found = User(
        tenant_id=tenant,
        subject=f"zz-test-onboarding-{email}",
        email=email,
        pending_since=datetime.now(UTC) if pending else None,
    )
    db.add(found)
    db.flush()
    return found


def device(db: Session, tenant: str, *, harness: str | None = None, revoked: bool = False) -> Device:
    owner = user(db, tenant, f"{uuid.uuid4().hex[:8]}@example.com")
    found = Device(
        user_id=owner.id,
        name="zz-test-onboarding-laptop",
        harness=harness,
        revoked_at=datetime.now(UTC) if revoked else None,
    )
    db.add(found)
    db.commit()
    return found


def version(db: Session, tenant: str, *, initial: bool = False) -> ConfigVersion:
    found = ConfigVersion(
        tenant_id=tenant,
        source="ui",
        source_ref=uuid.uuid4().hex,
        status="live",
        created_by="zz-test",
        published_at=datetime.now(UTC),
    )
    db.add(found)
    db.flush()
    if initial:
        origin = {"source": "installation", "kind": "initial", "packs": ["tempa-baseline"]}
        db.add(
            ConfigDraft(
                tenant_id=tenant,
                title="Initial setup",
                bundle_id="sha256:" + "0" * 64,
                status="published",
                published_version_id=found.id,
                origin=origin,
            )
        )
    db.commit()
    return found


def node(db: Session, tenant: str, key: str, kind: str, parent: Node | None = None) -> Node:
    path = f"{parent.path}.{key.replace('-', '_')}" if parent else key.replace("-", "_")
    found = Node(
        tenant_id=tenant, parent_id=parent.id if parent else None, key=key, kind=kind, name=key, path=path
    )
    db.add(found)
    db.commit()
    return found


def set_up_like_an_operator(db: Session, tenant: str) -> Node:
    """What creating a tenant leaves (TEMPA-120): the tenant node and the baseline setup published, live."""
    root = node(db, tenant, tenant, "tenant")
    live = version(db, tenant, initial=True)
    found = db.get(Tenant, tenant)
    assert found is not None
    found.live_config_version_id = live.id
    db.commit()
    return root


def invite(db: Session, tenant: str, at: Node, *, revoked: bool = False) -> None:
    db.add(
        Invitation(
            tenant_id=tenant,
            node_id=at.id,
            email=f"{uuid.uuid4().hex[:8]}@example.com",
            role="developer",
            token_hash=uuid.uuid4().hex,
            invited_by="owner@example.com",
            expires_at=datetime.now(UTC) + timedelta(days=7),
            status="revoked" if revoked else "pending",
        )
    )
    db.commit()


# --- the order and a new tenant ----------------------------------------------------------------------------


def test_a_new_tenant_shows_the_steps_in_order_with_none_done(
    client: TestClient, new_tenant: Settings, db: Session
) -> None:
    set_up_like_an_operator(db, "devleaps")
    answer = checklist(client)  # the owner's own sign-in makes them the organisation's one person
    assert answer["tenant"] == "devleaps"
    assert [s["id"] for s in answer["steps"]] == order()
    assert list(onboarding.STEPS) == ORDER
    assert [s["done"] for s in answer["steps"]] == [False] * len(order())
    assert (answer["done"], answer["total"], answer["complete"]) == (0, len(order()), False)
    assert answer["dismissed"] is False


def test_without_plans_there_is_no_plan_to_choose(
    new_tenant: Settings, db: Session, no_installed_modules: None
) -> None:
    """Community (TEMPA-320): no cloud module, so no plans, and five steps complete the checklist."""
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: new_tenant
    app.dependency_overrides[get_entra_verifier] = auth_helpers.verifier
    with TestClient(app, base_url="https://testserver") as community:
        answer = checklist(community)
    assert [s["id"] for s in answer["steps"]] == ORDER[:-1]
    assert answer["total"] == 5


def test_every_step_links_to_where_it_is_done(client: TestClient, new_tenant: Settings) -> None:
    links = {s["id"]: s["link"] for s in checklist(client)["steps"]}
    expected = {
        "install_and_login": "/get-started",
        "first_decision": "/insights",
        "own_baseline": "/catalogue/library",
        "add_teams": "/teams",
        "invite_developers": "/people",
        "choose_plan": "/settings/plan",
    }
    assert links == {step: expected[step] for step in order()}


# --- 1. install and log in ---------------------------------------------------------------------------------


def test_the_install_step_shows_tempa_setups_commands(client: TestClient, new_tenant: Settings) -> None:
    install = steps(checklist(client))["install_and_login"]
    harnesses = {h["id"]: h for h in install["harnesses"]}
    assert set(harnesses) == {"claude-code", "copilot", "codex", "gemini-cli", "antigravity"}
    assert harnesses["claude-code"]["commands"] == [
        "claude plugin marketplace add Devleaps/tempa-claude-code",
        "claude plugin install tempa@devleaps",
    ]
    # Codex installs from the command line (TEMPA-149); its hooks still need trusting in /hooks.
    assert harnesses["codex"]["commands"][-1] == "codex plugin add tempa@devleaps"
    assert "/hooks" in harnesses["codex"]["next"]
    assert install["commands"] == ["tempa setup", "tempa setup --yes"]
    # The Claude Code and Copilot plugin repositories are public since TEMPA-110.
    assert checklist(client)["install_path"] == "public"


def test_the_install_step_logs_in_to_this_installation_and_tenant(
    client: TestClient, new_tenant: Settings
) -> None:
    install = steps(checklist(client))["install_and_login"]
    assert install["login"] == ["/tempa:login", "tempa login --endpoint https://tempa.test --tenant devleaps"]


def test_a_login_without_a_harness_is_not_installed_yet(
    client: TestClient, new_tenant: Settings, db: Session
) -> None:
    device(db, "devleaps")
    install = steps(checklist(client))["install_and_login"]
    assert install["done"] is False  # no heartbeat from a harness yet
    assert install["detail"].startswith("1 device logged in; no harness has reported yet.")


def test_a_heartbeat_from_a_harness_completes_the_install(
    client: TestClient, new_tenant: Settings, db: Session
) -> None:
    device(db, "devleaps", harness="claude-code")
    device(db, "devleaps", harness="codex")
    install = steps(checklist(client))["install_and_login"]
    assert install["done"] is True
    assert install["detail"] == "Connected: Claude Code, Codex. 2 devices logged in."


def test_a_revoked_device_does_not_count(client: TestClient, new_tenant: Settings, db: Session) -> None:
    device(db, "devleaps", harness="claude-code", revoked=True)
    assert steps(checklist(client))["install_and_login"]["done"] is False


# --- 2. the first decision ---------------------------------------------------------------------------------


def test_a_decision_from_a_device_ticks_the_first_decision(
    client: TestClient, new_tenant: Settings, db: Session, published: ConfigVersion
) -> None:
    new_tenant.token_secret = TOKEN_SECRET
    laptop = device(db, "devleaps", harness="claude-code")
    owner = db.get(User, laptop.user_id)
    assert owner is not None
    assert steps(checklist(client))["first_decision"]["done"] is False
    token = issue_access_token(new_tenant, user_id=owner.id, device_id=laptop.id, tenant_id="devleaps")
    body = event("Bash", {"command": "git status"}).model_dump(mode="json")
    response = client.post("/v1/decide", json=body, headers=auth(token))
    assert response.status_code == 200, response.text
    decision = steps(checklist(client))["first_decision"]
    assert decision["done"] is True
    assert decision["detail"] == f"1 decision since {datetime.now(UTC).date().isoformat()}."


def test_the_first_decision_comes_from_the_decide_tally(
    client: TestClient, new_tenant: Settings, db: Session
) -> None:
    today = datetime.now(UTC).date()
    db.add(DecideTally(tenant_id="devleaps", day=today - timedelta(days=1), user_hash="a" * 16, calls=2))
    db.add(DecideTally(tenant_id="devleaps", day=today, user_hash="b" * 16, calls=3))
    db.commit()
    decision = steps(checklist(client))["first_decision"]
    assert decision["done"] is True
    assert decision["detail"] == f"5 decisions since {(today - timedelta(days=1)).isoformat()}."


# --- 3. make the baseline your own -------------------------------------------------------------------------


def test_the_baseline_from_setup_is_not_your_own(
    client: TestClient, new_tenant: Settings, db: Session
) -> None:
    set_up_like_an_operator(db, "devleaps")
    baseline = steps(checklist(client))["own_baseline"]
    assert baseline["done"] is False
    assert baseline["detail"].startswith("The baseline from setup is live.")
    version(db, "devleaps")
    baseline = steps(checklist(client))["own_baseline"]
    assert baseline["done"] is True
    assert baseline["detail"] == "1 config version published since setup."


def test_without_a_live_config_the_baseline_step_says_so(client: TestClient, new_tenant: Settings) -> None:
    baseline = steps(checklist(client))["own_baseline"]
    assert baseline["done"] is False
    assert baseline["detail"].startswith("No configuration published yet.")


def test_an_unpublished_version_is_not_your_own_baseline(
    client: TestClient, new_tenant: Settings, db: Session
) -> None:
    db.add(
        ConfigVersion(
            tenant_id="devleaps",
            source="upload",
            source_ref="zz-test-upload",
            status="invalid",
            created_by="zz-test",
        )
    )
    db.commit()
    assert steps(checklist(client))["own_baseline"]["done"] is False


# --- 4. add your teams -------------------------------------------------------------------------------------


def test_a_team_below_the_tenant_node_ticks_the_teams(
    client: TestClient, new_tenant: Settings, db: Session
) -> None:
    root = set_up_like_an_operator(db, "devleaps")
    assert steps(checklist(client))["add_teams"]["done"] is False
    team = node(db, "devleaps", "team-platform", "team", root)
    db.add(Repo(tenant_id="devleaps", node_id=team.id, normalized_remote="github.com/example/zz-test-api"))
    db.commit()
    teams = steps(checklist(client))["add_teams"]
    assert teams["done"] is True
    assert teams["detail"] == "Your tree has 1 team or unit and 1 repo."


# --- 5. invite your developers -----------------------------------------------------------------------------


def test_the_owner_alone_has_not_invited_anyone(
    client: TestClient, new_tenant: Settings, db: Session
) -> None:
    # The owner's own sign-in makes them the organisation's one person.
    root = set_up_like_an_operator(db, "devleaps")
    user(db, "devleaps", "waiting@example.com", pending=True)  # not admitted yet
    db.commit()
    invite(db, "devleaps", root, revoked=True)
    people = steps(checklist(client))["invite_developers"]
    assert people["done"] is False
    assert people["detail"].startswith("Invite people by e-mail")


def test_an_invite_ticks_the_people_step(client: TestClient, new_tenant: Settings, db: Session) -> None:
    root = set_up_like_an_operator(db, "devleaps")
    invite(db, "devleaps", root)
    people = steps(checklist(client))["invite_developers"]
    assert people["done"] is True
    assert people["detail"] == "1 person in your organisation; 1 invite sent."


def test_a_second_person_ticks_the_people_step(client: TestClient, new_tenant: Settings, db: Session) -> None:
    user(db, "devleaps", "dev@example.com")
    db.commit()
    people = steps(checklist(client))["invite_developers"]
    assert people["done"] is True
    assert people["detail"] == "2 people in your organisation."


def test_a_domain_people_can_join_ticks_the_people_step(
    client: TestClient, new_tenant: Settings, db: Session
) -> None:
    root = set_up_like_an_operator(db, "devleaps")
    db.add(
        TenantDomain(
            tenant_id="devleaps",
            domain="zz-test-onboarding.example.com",
            token="t",
            status="verified",
            join_policy="approval",
            default_node_id=root.id,
            created_by="owner@example.com",
        )
    )
    db.commit()
    people = steps(checklist(client))["invite_developers"]
    assert people["done"] is True
    assert people["detail"].endswith("people with your e-mail domain can join.")


# --- 6. choose a plan: the cloud module's (modules/cloud/tests/test_onboarding_plan.py) ------------------


# --- every step --------------------------------------------------------------------------------------------


def test_another_tenants_progress_never_counts(client: TestClient, new_tenant: Settings, db: Session) -> None:
    root = set_up_like_an_operator(db, "acme")
    node(db, "acme", "team-acme", "team", root)
    invite(db, "acme", root)
    user(db, "acme", "a@example.com")
    device(db, "acme", harness="claude-code")
    version(db, "acme")
    db.add(DecideTally(tenant_id="acme", day=datetime.now(UTC).date(), user_hash="c" * 16, calls=9))
    acme = db.get(Tenant, "acme")
    assert acme is not None
    acme.plan = "team"
    db.commit()
    assert checklist(client)["done"] == 0


def test_every_step_done_is_complete(client: TestClient, new_tenant: Settings, db: Session) -> None:
    root = set_up_like_an_operator(db, "devleaps")
    node(db, "devleaps", "team-platform", "team", root)
    invite(db, "devleaps", root)
    device(db, "devleaps", harness="copilot")
    version(db, "devleaps")
    db.add(DecideTally(tenant_id="devleaps", day=datetime.now(UTC).date(), user_hash="d" * 16, calls=1))
    tenant = db.get(Tenant, "devleaps")
    assert tenant is not None
    tenant.plan = "team"
    db.commit()
    answer = checklist(client)
    assert (answer["done"], answer["complete"]) == (len(order()), True)


# --- the dismissal and who may read it ---------------------------------------------------------------------


def audit_rows(db: Session) -> list[AuditLog]:
    db.expire_all()
    query = select(AuditLog).where(AuditLog.action == audit.Action.TENANT_ONBOARDING_CHANGE)
    return list(db.scalars(query.order_by(AuditLog.id)))


def test_dismissing_is_stored_per_tenant_and_audited(
    client: TestClient, new_tenant: Settings, db: Session
) -> None:
    response = client.patch("/v1/tenant/onboarding", json={"dismissed": True}, headers=OWNER)
    assert response.status_code == 200, response.text
    assert response.json()["dismissed"] is True
    assert response.json()["dismissed_by"] == "owner@example.com"
    assert checklist(client)["dismissed"] is True
    again = client.patch("/v1/tenant/onboarding", json={"dismissed": True}, headers=OWNER)
    assert again.status_code == 200
    rows = audit_rows(db)
    assert [(r.tenant_id, r.details) for r in rows] == [("devleaps", {"dismissed": True})]
    db.expire_all()
    acme = db.get(Tenant, "acme")
    assert acme is not None and acme.onboarding_dismissed_at is None
    back = client.patch("/v1/tenant/onboarding", json={"dismissed": False}, headers=OWNER)
    assert back.json()["dismissed"] is False and back.json()["dismissed_by"] is None
    assert [r.details for r in audit_rows(db)] == [{"dismissed": True}, {"dismissed": False}]


def test_the_patch_is_validated(client: TestClient, new_tenant: Settings) -> None:
    assert client.patch("/v1/tenant/onboarding", json={}, headers=OWNER).status_code == 422
    assert (
        client.patch("/v1/tenant/onboarding", json={"dismissed": "yes", "x": 1}, headers=OWNER).status_code
        == 422
    )


def test_only_platform_owners(client: TestClient, new_tenant: Settings) -> None:
    assert client.get("/v1/tenant/onboarding", headers=NOBODY).status_code == 403
    refused = client.patch("/v1/tenant/onboarding", json={"dismissed": True}, headers=NOBODY)
    assert refused.status_code == 403
    assert client.get("/v1/tenant/onboarding").status_code == 401


def test_the_mcp_tools_answer_like_the_api(client: TestClient, new_tenant: Settings, db: Session) -> None:
    device(db, "devleaps", harness="gemini-cli")
    ok, tool = mcp.call(client, OWNER_TOKEN, "get_onboarding")
    assert ok, tool
    assert tool == checklist(client)
    assert [s["id"] for s in tool["steps"]] == order()
    ok, dismissed = mcp.call(client, OWNER_TOKEN, "dismiss_onboarding")
    assert ok and dismissed["dismissed"] is True
    rows = audit_rows(db)
    assert rows[-1].channel == "mcp"
    ok, back = mcp.call(client, OWNER_TOKEN, "dismiss_onboarding", dismissed=False)
    assert ok and back["dismissed"] is False


# --- the pure part -----------------------------------------------------------------------------------------


def facts(**changes: Any) -> Facts:
    base: dict[str, Any] = {
        "devices": 0,
        "harnesses": (),
        "live": True,
        "published_versions": 0,
        "packs": (),
        "decide_calls": 0,
        "first_decision_on": None,
        "teams": 0,
        "repos": 0,
        "people": 1,
        "invites": 0,
        "domain_join": False,
        "plan_name": "Free",
        "plan_chosen": False,
        "plan_managed_by": None,
        "dismissed_at": None,
        "dismissed_by": None,
    }
    return Facts(**(base | changes))


def test_the_checklist_reads_the_facts_only() -> None:
    answer = onboarding.checklist(
        facts(
            devices=2,
            harnesses=("unknown-harness",),
            packs=("python-fastapi",),
            decide_calls=1,
            first_decision_on=date(2026, 11, 1),
            teams=3,
            repos=2,
        ),
        tenant_id="acme",
        public_url="https://tempa.example.com/",
    )
    found = steps(answer)
    assert found["install_and_login"]["detail"] == "Connected: unknown-harness. 2 devices logged in."
    assert found["own_baseline"]["packs"] == ["python-fastapi"]
    assert found["first_decision"]["detail"] == "1 decision since 2026-11-01."
    assert found["add_teams"]["detail"] == "Your tree has 3 teams or units and 2 repos."
    assert (
        "tempa login --endpoint https://tempa.example.com --tenant acme"
        in found["install_and_login"]["login"]
    )
    assert answer["done"] == 3


def test_the_people_step_names_counts_only() -> None:
    found = steps(
        onboarding.checklist(facts(people=3, invites=2, domain_join=True), tenant_id="acme", public_url="x")
    )
    assert found["invite_developers"]["detail"] == (
        "3 people in your organisation; 2 invites sent; people with your e-mail domain can join."
    )


def test_the_harness_list_follows_the_cli() -> None:
    setup = onboarding.harness_setup()
    assert [h.id for h in setup.harnesses] == ["claude-code", "copilot", "codex", "gemini-cli", "antigravity"]
    assert all(h.commands for h in setup.harnesses)
