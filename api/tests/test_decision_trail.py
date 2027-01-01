"""The decision trail (#678): the agent's complete history per pull request, stored as hash-chained segments,
read only by auditors and platform owners, purged after the tenant's retention, Enterprise only.

Against real Postgres. Every secret here is built at run time from pieces, so no scanner takes the source
for a leak.
"""

import json
import shutil
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tempa_api.auth.principal import DEVICE_WITHHELD, ROLE_PERMISSIONS, TENANT_NODE_ONLY, Permission
from tempa_api.auth.tokens import issue_access_token
from tempa_api.config import Settings
from tempa_api.db.models import (
    AuditLog,
    DecisionTrail,
    DecisionTrailPullCommits,
    DecisionTrailSegment,
    Device,
)
from tempa_api.services import decision_trail as trails
from tempa_api.services import trail_commits
from tests.auth_helpers import auth, entra_token
from tests.conftest import CONFIG_FIXTURE, publish_config
from tests.test_mcp_server import call
from tests.test_repo_node_scope import SHOP, device_token
from tests.test_repo_node_scope import signing as signing  # noqa: F401 (the signing key and token secret)
from tests.test_tenant_isolation import SIDES
from tests.test_tenant_isolation import world as world  # noqa: F401 (devleaps and acme)

OWNER = entra_token("owner@example.com", ["grp-platform-owners"])
AUDITOR = entra_token("audit@example.com", ["grp-auditors"])
LEAD = entra_token("lead@example.com", ["grp-platform-leads"])
NL_ADMIN = entra_token("nl@example.com", ["grp-nl-admins"])
DEV = entra_token("platform@example.com", ["grp-platform"])
DATA_DEV = entra_token("data@example.com", ["grp-data"])
ANALYTICS = "git@github.com:Devleaps/analytics.git"
PR_URL = "https://github.com/Devleaps/shop/pull/12"

GITHUB_TOKEN = "gh" + "p_" + "A1b2C3d4" * 5
AWS_KEY = "AKIA" + "QWERTYUIOPASDFGH"
DB_PASSWORD = "Sup3r" + "S3cretValue!"
PRIVATE_KEY = "-----BEGIN RSA " + "PRIVATE KEY-----\nMIIEow" + "IBAAKCAQEA\n-----END RSA PRIVATE KEY-----"
ENV_FILE = "STRIPE_KEY=" + "sk_live_" + "Zx9" * 8 + "\nPLAIN_VALUE=" + "looks-harmless-1234"


def seed_trail(db: Session, tenant: str, user_id: uuid.UUID | None) -> DecisionTrail:
    """One trail of `tenant` with one segment, written directly (for the lifecycle and isolation tests)."""
    trail = DecisionTrail(
        tenant_id=tenant,
        repo=f"github.com/{tenant}/app",
        pr_number=1,
        pr_url=f"https://github.com/{tenant}/app/pull/1",
        harness="claude-code",
        user_id=user_id,
        segments=1,
        size_bytes=2,
    )
    db.add(trail)
    db.flush()
    content = '{"type":"user"}\n'
    segment = DecisionTrailSegment(
        tenant_id=tenant,
        trail_id=trail.id,
        seq=1,
        trigger="pull_request",
        session_id="zz-test-trail",
        harness="claude-code",
        entries=1,
        size_bytes=len(content),
        content=trails.compress(content),
        content_sha256=trails.sha256(content.encode()),
        prev_hash=trails.GENESIS,
        created_by="seed",
        created_at=datetime.now(UTC),
    )
    segment.hash = trails.digest(segment.prev_hash, trails.chained_fields(segment))
    db.add(segment)
    commits = DecisionTrailPullCommits(
        tenant_id=tenant,
        trail_id=trail.id,
        position=1,
        kind="commits",
        head_sha="a" * 40,
        commits=[{"sha": "a" * 40, "patch_id": None, "merge": False, "committed_at": None}],
        prev_hash=trails.GENESIS,
        created_by="seed",
        created_at=datetime.now(UTC),
    )
    commits.hash = trails.digest(commits.prev_hash, trail_commits.pull_fields(commits))
    db.add(commits)
    db.flush()
    return trail


def record(kind: str, **fields: Any) -> str:
    return json.dumps({"type": kind, "sessionId": "sess-1"} | fields)


def prompt(text_: str) -> str:
    return record("user", message={"role": "user", "content": text_})


def tool_use(use_id: str, name: str, tool_input: dict[str, Any]) -> str:
    content = [{"type": "text", "text": "Let me do that."}]
    content.append({"type": "tool_use", "id": use_id, "name": name, "input": tool_input})  # type: ignore[dict-item]
    return record("assistant", message={"role": "assistant", "content": content})


def tool_result(use_id: str, output: str) -> str:
    block = {"type": "tool_result", "tool_use_id": use_id, "content": output}
    return record("user", message={"role": "user", "content": [block]}, toolUseResult={"stdout": output})


def transcript(*lines: str) -> str:
    return "".join(f"{line}\n" for line in lines)


SESSION = transcript(
    prompt("Fix devleaps/shop#45: the invoice total is off by one"),
    tool_use("toolu_1", "Bash", {"command": "uv run pytest -q"}),
    tool_result("toolu_1", "1 failed, 20 passed"),
    tool_use("toolu_2", "Bash", {"command": "gh pr create --fill"}),
    tool_result("toolu_2", PR_URL),
)


def upload(**overrides: Any) -> dict[str, Any]:
    return {
        "repo": SHOP,
        "pr_number": 12,
        "pr_url": PR_URL,
        "branch": "45-invoice-total",
        "head_sha": "abc1234",
        "work_item": "devleaps/shop#45",
        "session_id": "sess-1",
        "harness": "claude-code",
        "profile_version": "trail1",
        "trigger": "pull_request",
        "transcript": SESSION,
    } | overrides


def with_trail_on(tmp_path: Path, source: Path = CONFIG_FIXTURE) -> Path:
    """The fixture config with the decision trail on for team-platform (team-data keeps it off)."""
    repo = tmp_path / "trail-config"
    shutil.copytree(source, repo)
    node = repo / "nodes" / "opco-nl" / "dept-delivery" / "team-platform" / "node.yaml"
    node.write_text(node.read_text() + "  decision_trail: { mode: open, value: true }\n")
    return repo


@pytest.fixture
def trail_on(db: Session, tmp_path: Path, signing: Settings) -> Settings:  # noqa: F811
    publish_config(db, with_trail_on(tmp_path), sha="trail1")
    return signing


def post(client: TestClient, token: str, body: dict[str, Any]) -> Any:
    return client.post("/v1/decision-trails", json=body, headers=auth(token))


def device(client: TestClient, db: Session, settings: Settings, entra: str = DEV) -> str:
    return device_token(client, db, settings, entra)[0]


def stored_text(db: Session, segment: DecisionTrailSegment) -> str:
    data = db.scalar(select(DecisionTrailSegment.content).where(DecisionTrailSegment.id == segment.id))
    assert data is not None
    return trails.decompress(data)


def actions(db: Session, action: str) -> list[AuditLog]:
    return list(db.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id)))


# --- capture ------------------------------------------------------------------------------------------------


def test_a_pull_request_stores_one_record_linked_to_it_and_its_work_item(
    client: TestClient, db: Session, trail_on: Settings
) -> None:
    response = post(client, device(client, db, trail_on), upload())
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["created"] is True
    assert (
        body["trail"]
        | {
            "repo": "github.com/devleaps/shop",
            "pr_number": 12,
            "pr_url": PR_URL,
            "work_item": "devleaps/shop#45",
            "node": "team-platform",
            "captured_by": "platform@example.com",
            "segments": 1,
        }
        == body["trail"]
    )
    assert "transcript" not in json.dumps(body) and "content" not in body["segment"]
    assert body["segment"]["has_content"] is True and body["segment"]["entries"] == 5
    trail = db.scalars(select(DecisionTrail)).one()
    segment = db.scalars(select(DecisionTrailSegment)).one()
    assert (trail.repo, trail.pr_number, trail.work_item) == (
        "github.com/devleaps/shop",
        12,
        "devleaps/shop#45",
    )
    assert [json.loads(line) for line in stored_text(db, segment).splitlines()] == [
        json.loads(line) for line in SESSION.splitlines()
    ]
    captured = actions(db, "decision_trail.capture")
    assert len(captured) == 1 and captured[0].target == str(trail.id)
    assert captured[0].details | {"repo": trail.repo, "pr_number": 12, "seq": 1} == captured[0].details
    assert "invoice total" not in json.dumps(captured[0].details)


def test_a_secret_in_a_prompt_or_a_tool_result_does_not_reach_storage(
    client: TestClient, db: Session, trail_on: Settings
) -> None:
    leaky = transcript(
        prompt(f"Use this token {GITHUB_TOKEN} and DB_PASSWORD={DB_PASSWORD}"),
        tool_use("toolu_1", "Bash", {"command": "aws configure list"}),
        tool_result("toolu_1", f"access_key {AWS_KEY}\n{PRIVATE_KEY}"),
        tool_use("toolu_2", "Read", {"file_path": "/repo/.env"}),
        tool_result("toolu_2", ENV_FILE),
        tool_use("toolu_3", "Bash", {"command": "gh pr create --fill"}),
        tool_result("toolu_3", PR_URL),
    )
    # The CLI says it redacted nothing (an old or broken CLI): tempa-api redacts anyway.
    response = post(client, device(client, db, trail_on), upload(transcript=leaky, redactions=0))
    assert response.status_code == 201, response.text
    assert response.json()["segment"]["redactions"] >= 5
    stored = stored_text(db, db.scalars(select(DecisionTrailSegment)).one())
    for secret in (GITHUB_TOKEN, AWS_KEY, DB_PASSWORD, "MIIEowIBAAKCAQEA", "Zx9Zx9", "looks-harmless-1234"):
        assert secret not in stored
    assert "[REDACTED:github_token]" in stored and "[REDACTED:secrets_file]" in stored
    assert PR_URL in stored  # the rest stays


def test_tool_output_is_stored_in_full(client: TestClient, db: Session, trail_on: Settings) -> None:
    big = "\n".join(f"line {i}: test_invoice_total[{i}] PASSED" for i in range(60_000))  # about 2.6 MB
    response = post(
        client,
        device(client, db, trail_on),
        upload(transcript=transcript(tool_use("t", "Bash", {"command": "pytest"}), tool_result("t", big))),
    )
    assert response.status_code == 201, response.text
    records = [
        json.loads(line)
        for line in stored_text(db, db.scalars(select(DecisionTrailSegment)).one()).splitlines()
    ]
    assert records[1]["message"]["content"][0]["content"] == big
    assert records[1]["toolUseResult"]["stdout"] == big


def test_further_pushes_append_and_the_hash_chain_verifies(
    client: TestClient, db: Session, trail_on: Settings, admin_engine: Engine
) -> None:
    token = device(client, db, trail_on)
    assert post(client, token, upload()).status_code == 201
    more = transcript(prompt("Also handle credit notes"), tool_use("t9", "Bash", {"command": "git push"}))
    second = post(client, token, upload(trigger="push", transcript=more, head_sha="def5678"))
    assert second.status_code == 201, second.text
    # The same content again (a retried upload) stores nothing new.
    again = post(client, token, upload(trigger="push", transcript=more, head_sha="def5678"))
    assert again.status_code == 200 and again.json()["created"] is False
    trail = db.scalars(select(DecisionTrail)).one()
    rows = db.scalars(select(DecisionTrailSegment).order_by(DecisionTrailSegment.seq)).all()
    assert [r.seq for r in rows] == [1, 2] and trail.segments == 2
    assert rows[1].prev_hash == rows[0].hash and rows[0].prev_hash == trails.GENESIS
    detail = client.get(f"/v1/decision-trails/{trail.id}", headers=auth(AUDITOR)).json()
    assert detail["verification"] == {"ok": True, "checked": 2, "broken_at": None, "reason": None}
    assert [s["trigger"] for s in detail["segment_list"]] == ["pull_request", "push"]

    # Segments are immutable in the database, and tampering behind its back breaks the chain.
    with pytest.raises(DBAPIError, match="immutable"), admin_engine.begin() as conn:
        conn.execute(text("UPDATE decision_trail_segments SET session_id = 'x'"))
    with admin_engine.begin() as conn:
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        conn.execute(
            text("UPDATE decision_trail_segments SET content = :c WHERE seq = 1"),
            {"c": trails.compress(prompt("something else") + "\n")},
        )
    detail = client.get(f"/v1/decision-trails/{trail.id}", headers=auth(AUDITOR)).json()
    assert detail["verification"]["ok"] is False and detail["verification"]["broken_at"] == 1


def test_with_the_node_setting_off_nothing_is_captured(
    client: TestClient, db: Session, trail_on: Settings
) -> None:
    token = device(client, db, trail_on, DATA_DEV)
    response = post(
        client, token, upload(repo=ANALYTICS, pr_url="https://github.com/Devleaps/analytics/pull/3")
    )
    assert response.status_code == 409 and "off for this repo's node (team-data)" in response.json()["detail"]
    assert db.scalars(select(DecisionTrail)).all() == []
    profile = client.get("/v1/nodes/team-data/effective", headers=auth(OWNER)).json()["profile"]
    assert profile["settings"]["decision_trail"]["value"] is False
    assert client.get("/v1/nodes/team-platform/effective", headers=auth(OWNER)).json()["profile"]["settings"][
        "decision_trail"
    ] == {
        "value": True,
        "why": {"node": "devleaps.opco-nl.dept-delivery.team-platform", "mode": "open", "version": "trail1"},
        "needs_plan": None,
    }


def test_only_a_device_uploads_and_one_upload_is_capped(
    client: TestClient, db: Session, trail_on: Settings
) -> None:
    assert post(client, DEV, upload()).status_code == 403  # a browser sign-in, not the CLI
    trail_on.decision_trail_max_upload_bytes = 4 * 1024 * 1024
    big = upload(transcript=prompt("x" * (4 * 1024 * 1024)) + "\n")
    assert post(client, device(client, db, trail_on), big).status_code == 413
    bad = post(client, device(client, db, trail_on), upload(pr_url="javascript:alert(1)"))
    assert bad.status_code == 422


# --- reading ------------------------------------------------------------------------------------------------


def test_only_auditors_and_platform_owners_hold_the_permission() -> None:
    """OWASP ASVS V4: `decision_trail.read` is the platform owners' and auditors', checked on the tenant node
    only (an auditor of a subtree never reads it), and never with a device token."""
    holders = {role for role, held in ROLE_PERMISSIONS.items() if Permission.DECISION_TRAIL_READ in held}
    assert holders == {"platform_owner", "auditor"}
    assert Permission.DECISION_TRAIL_READ in DEVICE_WITHHELD
    assert Permission.DECISION_TRAIL_READ in TENANT_NODE_ONLY


def test_auditors_and_platform_owners_read_it_team_leads_and_developers_get_403_and_all_is_audited(
    client: TestClient, db: Session, trail_on: Settings
) -> None:
    assert post(client, device(client, db, trail_on), upload()).status_code == 201
    trail = db.scalars(select(DecisionTrail)).one()
    for reader in (OWNER, AUDITOR):
        listed = client.get(
            "/v1/decision-trails", params={"work_item": "devleaps/shop#45"}, headers=auth(reader)
        )
        assert listed.status_code == 200, listed.text
        assert [t["id"] for t in listed.json()["trails"]] == [str(trail.id)] and listed.json()["total"] == 1
        assert listed.json()["retention_days"] == 365
        content = client.get(f"/v1/decision-trails/{trail.id}/content", headers=auth(reader))
        assert content.status_code == 200
        assert content.json()["segment_list"][0]["records"][0]["message"]["content"].startswith(
            "Fix devleaps"
        )
        jsonl = client.get(
            f"/v1/decision-trails/{trail.id}/content", params={"format": "jsonl"}, headers=auth(reader)
        )
        assert jsonl.status_code == 200 and jsonl.headers["content-disposition"].startswith("attachment")
        assert len(jsonl.text.splitlines()) == 5
    for refused in (LEAD, DEV, NL_ADMIN):
        assert client.get("/v1/decision-trails", headers=auth(refused)).status_code == 403
        assert client.get(f"/v1/decision-trails/{trail.id}/content", headers=auth(refused)).status_code == 403
    # A device login never reads it, whatever the roles.
    owner_device = device(client, db, trail_on, OWNER)
    assert client.get(f"/v1/decision-trails/{trail.id}", headers=auth(owner_device)).status_code == 403
    reads = actions(db, "decision_trail.read")
    allowed = [(r.actor, r.details["what"]) for r in reads if not r.details.get("refused")]
    assert allowed == [
        ("owner@example.com", "list"),
        ("owner@example.com", "content"),
        ("owner@example.com", "content"),
        ("audit@example.com", "list"),
        ("audit@example.com", "content"),
        ("audit@example.com", "content"),
    ]
    refusals = {(r.actor, r.details["what"]) for r in reads if r.details.get("refused")}
    assert {
        ("lead@example.com", "list"),
        ("platform@example.com", "content"),
        ("nl@example.com", "list"),
    } <= refusals
    assert ("owner@example.com", "detail") in refusals


def test_the_mcp_tools_read_it_with_the_same_refusals(
    client: TestClient, db: Session, trail_on: Settings
) -> None:
    assert post(client, device(client, db, trail_on), upload()).status_code == 201
    ok, listed = call(client, AUDITOR, "list_decision_trails", repo="github.com/Devleaps/shop")
    assert ok and listed["total"] == 1
    ok, trail = call(client, AUDITOR, "get_decision_trail", trail_id=listed["trails"][0]["id"])
    assert ok and trail["verification"]["ok"] and len(trail["segment_list"][0]["records"]) == 5
    ok, text_ = call(client, LEAD, "list_decision_trails")
    assert not ok and "403" in text_


def test_an_unknown_trail_is_404(client: TestClient, trail_on: Settings) -> None:
    assert client.get(f"/v1/decision-trails/{uuid.uuid4()}", headers=auth(OWNER)).status_code == 404
    assert client.get("/v1/decision-trails/not-a-uuid", headers=auth(OWNER)).status_code == 404


# --- retention ----------------------------------------------------------------------------------------------


def test_retention_defaults_to_365_days_and_refuses_below_183_or_above_seven_years(
    client: TestClient, published: Any
) -> None:
    settings = client.get("/v1/tenant/settings", headers=auth(OWNER)).json()
    assert settings["platform"]["decision_trail_retention_days"] == 365
    for days in (182, 2556, 0, "365"):
        refused = client.patch(
            "/v1/tenant/settings", json={"decision_trail_retention_days": days}, headers=auth(OWNER)
        )
        assert refused.status_code == 422, days
    for days in (183, 2555):
        ok = client.patch(
            "/v1/tenant/settings", json={"decision_trail_retention_days": days}, headers=auth(OWNER)
        )
        assert ok.status_code == 200 and ok.json()["platform"]["decision_trail_retention_days"] == days
    cleared = client.patch(
        "/v1/tenant/settings", json={"decision_trail_retention_days": None}, headers=auth(OWNER)
    )
    assert cleared.json()["platform"]["decision_trail_retention_days"] == 365


def test_a_trail_past_its_retention_is_purged_and_the_purge_is_audited(
    client: TestClient, db: Session, trail_on: Settings
) -> None:
    token = device(client, db, trail_on)
    assert post(client, token, upload()).status_code == 201
    old = upload(
        pr_number=7, pr_url="https://github.com/Devleaps/shop/pull/7", transcript=prompt("old") + "\n"
    )
    assert post(client, token, old).status_code == 201
    assert (
        client.patch(
            "/v1/tenant/settings", json={"decision_trail_retention_days": 200}, headers=auth(OWNER)
        ).status_code
        == 200
    )
    now = datetime.now(UTC)
    stale = db.scalars(select(DecisionTrail).where(DecisionTrail.pr_number == 7)).one()
    stale.updated_at = now - timedelta(days=201)
    db.commit()
    gone = trails.purge_tenant(db, trail_on, "devleaps", now)
    assert gone == [{"id": str(stale.id), "repo": "github.com/devleaps/shop", "pr_number": 7}]
    assert [t.pr_number for t in db.scalars(select(DecisionTrail))] == [12]
    assert len(db.scalars(select(DecisionTrailSegment)).all()) == 1
    purged = actions(db, "decision_trail.purge")
    assert len(purged) == 1 and purged[0].channel == "job" and purged[0].actor == trails.PURGE_ACTOR
    assert purged[0].details == {"retention_days": 200, "trails": gone}
    # Nothing left to purge: no second entry.
    assert trails.purge_tenant(db, trail_on, "devleaps", now) == []
    assert len(actions(db, "decision_trail.purge")) == 1


# --- the plan -----------------------------------------------------------------------------------------------


def acme_device(client: TestClient, db: Session, settings: Settings) -> str:
    me = client.get("/v1/me", headers=auth(SIDES["acme"].token("dev", ["grp-platform"]))).json()
    laptop = Device(user_id=uuid.UUID(me["user_id"]), name="acme-trail")
    db.add(laptop)
    db.commit()
    return issue_access_token(settings, user_id=laptop.user_id, device_id=laptop.id, tenant_id="acme")
