"""Session trails: the transcript of every agent session in numbered parts, confirmed one by one, complete
only when the parts prove it, kept for a shorter time without a pull request.

Against real Postgres. Every secret here is built at run time from pieces, so no scanner takes the source
for a leak.
"""

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tempa_api import providers
from tempa_api.config import Settings
from tempa_api.db.models import (
    DecisionTrail,
    DecisionTrailCommit,
    DecisionTrailSession,
    DecisionTrailSessionPart,
)
from tempa_api.redaction import redact_jsonl
from tempa_api.services import decision_trail, trail_commits
from tempa_api.services import session_trail as trails
from tempa_api.services.trail_chain import GENESIS, compress, decompress, digest, sha256
from tests.auth_helpers import auth, entra_token
from tests.conftest import publish_config
from tests.test_decision_trail import (
    ANALYTICS,
    AUDITOR,
    AWS_KEY,
    DATA_DEV,
    DB_PASSWORD,
    DEV,
    ENV_FILE,
    GITHUB_TOKEN,
    LEAD,
    OWNER,
    SESSION,
    acme_device,
    actions,
    device,
    post,
    prompt,
    tool_result,
    tool_use,
    transcript,
    upload,
    with_trail_on,
)
from tests.test_decision_trail import trail_on as trail_on  # noqa: F401 (the config with the trail on)
from tests.test_mcp_server import call
from tests.test_repo_node_scope import SHOP
from tests.test_repo_node_scope import signing as signing  # noqa: F401 (the signing key and token secret)
from tests.test_tenant_isolation import world as world  # noqa: F401 (devleaps and acme)

URL = "/v1/session-trails"


def seed_session_trail(db: Session, tenant: str, user_id: uuid.UUID | None) -> DecisionTrailSession:
    """One session trail of `tenant` with one part, written directly (the lifecycle and isolation tests)."""
    content = '{"type":"user"}\n'
    trail = DecisionTrailSession(
        tenant_id=tenant,
        user_id=user_id,
        session_id="zz-test-session",
        harness="claude-code",
        last_seq=1,
        parts=1,
        size_bytes=len(content),
    )
    db.add(trail)
    db.flush()
    part = DecisionTrailSessionPart(
        tenant_id=tenant,
        trail_id=trail.id,
        position=1,
        seq=1,
        kind="content",
        harness="claude-code",
        entries=1,
        size_bytes=len(content),
        redactions=0,
        lost_bytes=0,
        content=compress(content),
        content_sha256=sha256(content.encode()),
        prev_hash=GENESIS,
        created_by="seed",
        created_at=datetime.now(UTC),
    )
    part.hash = digest(part.prev_hash, trails.chained_fields(part))
    db.add(part)
    link = DecisionTrailCommit(
        tenant_id=tenant,
        trail_id=trail.id,
        position=1,
        repo="github.com/devleaps/shop",
        sha="a" * 40,
        how="tool_call",
        prev_hash=GENESIS,
        created_by="seed",
        created_at=datetime.now(UTC),
    )
    link.hash = digest(link.prev_hash, trail_commits.link_fields(link))
    db.add(link)
    db.flush()
    return trail


def part(seq: int, **overrides: Any) -> dict[str, Any]:
    return {
        "session_id": "sess-1",
        "seq": seq,
        "harness": "claude-code",
        "repo": SHOP,
        "transcript": transcript(prompt(f"turn {seq}")),
    } | overrides


def marker(seq: int, kind: str, **overrides: Any) -> dict[str, Any]:
    body = part(seq, kind=kind) | overrides
    del body["transcript"]
    return body


def send(client: TestClient, token: str, body: dict[str, Any]) -> Any:
    return client.post(URL, json=body, headers=auth(token))


def only(db: Session) -> DecisionTrailSession:
    db.expire_all()
    return db.scalars(select(DecisionTrailSession)).one()


def detail(client: TestClient, trail: DecisionTrailSession) -> dict[str, Any]:
    response = client.get(f"{URL}/{trail.id}", headers=auth(AUDITOR))
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def stored_text(db: Session) -> str:
    return "".join(
        decompress(content)
        for content in db.scalars(
            select(DecisionTrailSessionPart.content).order_by(DecisionTrailSessionPart.seq)
        )
        if content is not None
    )


# --- capture and completeness -------------------------------------------------------------------------------


def test_a_session_without_a_pull_request_has_a_trail_and_is_complete_once_it_ended(
    client: TestClient,
    db: Session,
    trail_on: Settings,  # noqa: F811
) -> None:
    token = device(client, db, trail_on)
    first = send(client, token, part(1, transcript=SESSION, work_item="devleaps/shop#45"))
    assert first.status_code == 201, first.text
    assert first.json() == {
        "session_id": "sess-1",
        "seq": 1,
        "kind": "content",
        "created": True,
        "status": "in_progress",
        "last_seq": 1,
    }
    assert send(client, token, part(2)).json()["status"] == "in_progress"
    assert send(client, token, marker(3, "end", reason="logout")).json()["status"] == "complete"
    trail = only(db)
    body = detail(client, trail)
    assert (body["status"], body["ended"], body["missing_parts"]) == ("complete", True, [])
    assert (body["repo"], body["node"]) == ("github.com/devleaps/shop", "team-platform")
    assert (body["work_item"], body["captured_by"]) == ("devleaps/shop#45", "platform@example.com")
    assert (body["linked"], body["pull_requests"]) == (False, [])
    assert body["verification"] == {"ok": True, "checked": 3, "broken_at": None, "reason": None}
    assert db.scalars(select(DecisionTrail)).all() == []


def test_a_resumed_session_goes_on_in_the_same_trail(
    client: TestClient, db: Session, trail_on: Settings
) -> None:  # noqa: F811
    token = device(client, db, trail_on)
    send(client, token, part(1))
    assert send(client, token, marker(2, "end")).json()["status"] == "complete"
    assert send(client, token, part(3)).json()["status"] == "in_progress"
    assert send(client, token, marker(4, "end")).json()["status"] == "complete"
    assert only(db).parts == 4


def test_the_same_part_twice_is_stored_once_and_other_content_never_overwrites_it(
    client: TestClient,
    db: Session,
    trail_on: Settings,  # noqa: F811
) -> None:
    token = device(client, db, trail_on)
    assert send(client, token, part(1)).status_code == 201
    again = send(client, token, part(1))
    assert (again.status_code, again.json()["created"], again.json()["seq"]) == (200, False, 1)
    send(client, token, part(2))
    other = send(client, token, part(1, transcript=transcript(prompt("something else"))))
    assert other.status_code == 409
    assert (other.json()["code"], other.json()["last_seq"]) == ("seq_conflict", 2)
    assert "something else" not in stored_text(db)
    assert only(db).parts == 2
    # The CLI gave up on a part whose confirmation it never saw: the content is there, so it is no gap.
    gap = send(client, token, marker(2, "gap", reason="queue_age", replaces=True))
    assert (gap.status_code, gap.json()["kind"], only(db).gaps) == (200, "content", 0)
    # Any other gap under a taken number is news: the CLI lost its count.
    news = marker(2, "gap", reason="before_capture", lost_bytes=10)
    assert send(client, token, news).json()["code"] == "seq_conflict"
    assert send(client, token, news | {"seq": 3}).status_code == 201
    assert send(client, token, news | {"seq": 3}).status_code == 200


def test_parts_out_of_order_keep_the_chain_valid_and_read_in_order(
    client: TestClient,
    db: Session,
    trail_on: Settings,  # noqa: F811
) -> None:
    token = device(client, db, trail_on)
    send(client, token, part(3))
    send(client, token, marker(4, "end"))
    trail = only(db)
    late = detail(client, trail)
    assert (late["status"], late["missing"], late["missing_parts"]) == ("incomplete", 2, [[1, 2]])
    send(client, token, part(1))
    assert send(client, token, part(2)).json()["status"] == "complete"
    body = detail(client, trail)
    assert body["verification"]["ok"] is True and body["verification"]["checked"] == 4
    assert [(p["seq"], p["position"]) for p in body["part_list"]] == [(1, 3), (2, 4), (3, 1), (4, 2)]
    content = client.get(f"{URL}/{trail.id}/content", headers=auth(AUDITOR)).json()
    said = [r["message"]["content"] for p in content["part_list"] for r in p["records"]]
    assert said == ["turn 1", "turn 2", "turn 3"]


def test_a_dropped_part_makes_the_trail_incomplete(
    client: TestClient, db: Session, trail_on: Settings
) -> None:  # noqa: F811
    token = device(client, db, trail_on)
    send(client, token, part(1))
    dropped = marker(2, "gap", reason="queue_size", lost_entries=12, lost_bytes=4096)
    assert send(client, token, dropped).json()["status"] == "incomplete"
    assert send(client, token, marker(3, "end")).json()["status"] == "incomplete"
    trail = only(db)
    gap = detail(client, trail)["part_list"][1]
    assert (gap["kind"], gap["reason"], gap["entries"], gap["lost_bytes"]) == ("gap", "queue_size", 12, 4096)
    lines = client.get(f"{URL}/{trail.id}/content", params={"format": "jsonl"}, headers=auth(AUDITOR)).text
    assert json.loads(lines.split("\n")[1]) == {
        "tempa_gap": {"reason": "queue_size", "entries": 12, "bytes": 4096}
    }
    assert [a.details["kind"] for a in actions(db, "decision_trail.capture")] == ["content", "gap"]


def test_the_status_never_says_complete_without_proof() -> None:
    now = datetime.now(UTC)

    def status(last_seq: int, parts: int, gaps: int, end_seq: int | None, quiet_days: float = 0) -> str:
        return trails.completeness(
            DecisionTrailSession(
                last_seq=last_seq,
                parts=parts,
                gaps=gaps,
                end_seq=end_seq,
                updated_at=now - timedelta(days=quiet_days),
            ),
            now,
        )

    assert status(3, 3, 0, 3) == "complete"
    assert status(3, 3, 0, 3, quiet_days=90) == "complete"
    assert status(3, 3, 0, None) == "in_progress"
    assert status(3, 3, 0, 2) == "in_progress"  # it went on after an end
    assert status(3, 3, 0, None, quiet_days=8) == "incomplete"
    assert status(3, 2, 0, 3) == "incomplete"
    assert status(3, 3, 1, 3) == "incomplete"


def test_a_subagents_part_names_the_subagent(client: TestClient, db: Session, trail_on: Settings) -> None:  # noqa: F811
    token = device(client, db, trail_on)
    send(client, token, part(1))
    work = transcript(tool_use("s1", "Grep", {"pattern": "total"}), tool_result("s1", "src/invoice.ts:12"))
    assert send(client, token, part(2, agent_id="agent-7", agent_type="Explore", transcript=work)).is_success
    content = client.get(f"{URL}/{only(db).id}/content", headers=auth(AUDITOR)).json()
    sub = content["part_list"][1]
    assert (sub["agent_id"], sub["agent_type"]) == ("agent-7", "Explore")
    assert sub["records"][0]["message"]["content"][1]["name"] == "Grep"


def test_concurrent_parts_and_retries_are_each_stored_once(
    client: TestClient,
    db: Session,
    trail_on: Settings,  # noqa: F811
) -> None:
    token = device(client, db, trail_on)
    with ThreadPoolExecutor(8) as pool:
        codes = [r.status_code for r in pool.map(lambda n: send(client, token, part(n)), [*range(1, 11)] * 2)]
    assert sorted(codes) == [200] * 10 + [201] * 10
    trail = only(db)
    assert (trail.parts, trail.last_seq) == (10, 10)
    assert detail(client, trail)["verification"]["ok"] is True


def test_parts_are_immutable_and_tampering_or_removing_one_shows(
    client: TestClient,
    db: Session,
    trail_on: Settings,  # noqa: F811
    admin_engine: Engine,
) -> None:
    token = device(client, db, trail_on)
    for seq in (1, 2, 3):
        send(client, token, part(seq))
    trail = only(db)
    with pytest.raises(DBAPIError, match="immutable"), admin_engine.begin() as conn:
        conn.execute(text("UPDATE decision_trail_session_parts SET reason = 'x'"))
    with admin_engine.begin() as conn:
        conn.execute(text("DELETE FROM decision_trail_session_parts WHERE seq = 3"))
    assert detail(client, trail)["verification"]["reason"] == "parts are missing at the end"
    with admin_engine.begin() as conn:
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        conn.execute(
            text("UPDATE decision_trail_session_parts SET content = :c WHERE seq = 1"),
            {"c": compress(prompt("something else") + "\n")},
        )
    broken = detail(client, trail)["verification"]
    assert (broken["ok"], broken["broken_at"]) == (False, 1)


# --- privacy and authorization ------------------------------------------------------------------------------


def test_a_secret_the_cli_missed_does_not_reach_storage(
    client: TestClient, db: Session, trail_on: Settings
) -> None:  # noqa: F811
    leaky = transcript(
        prompt(f"Use this token {GITHUB_TOKEN} and DB_PASSWORD={DB_PASSWORD}"),
        tool_use("t1", "Read", {"file_path": "/repo/.env"}),
        tool_result("t1", f"{ENV_FILE}\n{AWS_KEY}"),
    )
    assert send(client, device(client, db, trail_on), part(1, transcript=leaky)).status_code == 201
    stored = stored_text(db)
    for secret in (GITHUB_TOKEN, AWS_KEY, DB_PASSWORD, "looks-harmless-1234"):
        assert secret not in stored
    assert "[REDACTED:secrets_file]" in stored
    assert detail(client, only(db))["part_list"][0]["redactions"] >= 3


def test_where_the_trail_is_off_nothing_is_stored_but_a_known_session_still_learns_of_a_gap(
    client: TestClient,
    db: Session,
    trail_on: Settings,  # noqa: F811
) -> None:
    other = send(client, device(client, db, trail_on, DATA_DEV), part(1, repo=ANALYTICS))
    assert (other.status_code, other.json()["code"]) == (409, "trail_off")
    gap = send(client, device(client, db, trail_on, DATA_DEV), marker(1, "gap", repo=ANALYTICS, reason="off"))
    assert gap.status_code == 409
    assert db.scalars(select(DecisionTrailSession)).all() == []
    # On first, then turned off: content is refused, the gap is taken.
    token = device(client, db, trail_on)
    assert send(client, token, part(1)).status_code == 201
    publish_config(db, sha="trail2")
    refused = send(client, token, part(2))
    assert (refused.status_code, refused.json()["code"]) == (409, "trail_off")
    assert send(client, token, marker(2, "gap", reason="turned_off")).json()["status"] == "incomplete"


def test_without_the_plan_a_part_is_refused_as_off(
    client: TestClient,
    db: Session,
    trail_on: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = device(client, db, trail_on)
    refusal = providers.FeatureAccess(allowed=False, needs_plan="enterprise", refusal="not included")
    monkeypatch.setattr(
        type(providers.active().entitlements), "decision_trail", lambda *_: refusal, raising=True
    )
    refused = send(client, token, part(1))
    assert (refused.status_code, refused.json()) == (403, {"detail": "not included", "code": "trail_off"})


def test_only_a_device_adds_to_its_own_persons_sessions(
    client: TestClient,
    db: Session,
    trail_on: Settings,  # noqa: F811
) -> None:
    assert send(client, DEV, part(1)).status_code == 403  # a browser sign-in, not the CLI
    assert send(client, device(client, db, trail_on), part(1)).status_code == 201
    # Another person with the same session id gets a trail of their own; the first is not touched.
    colleague = entra_token("colleague@example.com", ["grp-platform"])
    theirs = part(1, transcript=transcript(prompt("something else")))
    assert send(client, device(client, db, trail_on, colleague), theirs).status_code == 201
    both = db.scalars(select(DecisionTrailSession).order_by(DecisionTrailSession.created_at)).all()
    assert [(t.parts, detail(client, t)["captured_by"]) for t in both] == [
        (1, "platform@example.com"),
        (1, "colleague@example.com"),
    ]


def test_another_tenant_cannot_read_or_add_to_it(
    client: TestClient,
    db: Session,
    world: Any,  # noqa: F811
    signing: Settings,  # noqa: F811
    tmp_path: Path,
) -> None:
    publish_config(db, with_trail_on(tmp_path), sha="trail1")
    assert send(client, device(client, db, signing), part(1)).status_code == 201
    trail = only(db)
    acme = send(client, acme_device(client, db, signing), part(2))
    assert acme.status_code in (403, 409)
    db.expire_all()
    assert trail.parts == 1 and len(db.scalars(select(DecisionTrailSession)).all()) == 1


@pytest.mark.parametrize(
    "body",
    [
        part(0),
        part(1, transcript=None),
        part(1, transcript="\n"),
        part(1, surprise=True),
        marker(1, "gap"),
        part(1, kind="end"),
    ],
)
def test_a_part_that_makes_no_sense_is_refused(
    client: TestClient,
    db: Session,
    trail_on: Settings,  # noqa: F811
    body: dict[str, Any],
) -> None:
    assert send(client, device(client, db, trail_on), body).status_code == 422


def test_one_part_is_capped(client: TestClient, db: Session, trail_on: Settings) -> None:  # noqa: F811
    trail_on.decision_trail_max_upload_bytes = 4 * 1024 * 1024
    big = part(1, transcript=prompt("x" * (4 * 1024 * 1024)) + "\n")
    assert send(client, device(client, db, trail_on), big).status_code == 413


def test_only_auditors_and_platform_owners_read_it_and_every_read_is_audited(
    client: TestClient,
    db: Session,
    trail_on: Settings,  # noqa: F811
) -> None:
    send(client, device(client, db, trail_on), part(1))
    trail = only(db)
    for reader in (OWNER, AUDITOR):
        listed = client.get(URL, params={"repo": SHOP, "session_id": "sess-1"}, headers=auth(reader)).json()
        assert [s["id"] for s in listed["sessions"]] == [str(trail.id)] and listed["total"] == 1
        assert (listed["retention_days"], listed["unlinked_retention_days"]) == (365, 30)
        assert "turn 1" not in json.dumps(listed)
    for path in ("", f"/{trail.id}", f"/{trail.id}/content"):
        assert client.get(f"{URL}{path}", headers=auth(LEAD)).status_code == 403
        assert client.get(f"{URL}{path}", headers=auth(DEV)).status_code == 403
    assert client.get(f"{URL}/{uuid.uuid4()}", headers=auth(OWNER)).status_code == 404
    assert client.get(f"{URL}/nope", headers=auth(OWNER)).status_code == 404
    reads = actions(db, "decision_trail.read")
    assert [r.details["what"] for r in reads if not r.details.get("refused")] == ["session_list"] * 2
    assert {r.details["what"] for r in reads if r.details.get("refused")} == {
        "session_list",
        "session_detail",
        "session_content",
    }


def test_the_mcp_tools_read_it_and_page(
    client: TestClient,
    db: Session,
    trail_on: Settings,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = device(client, db, trail_on)
    for seq in (1, 2, 3):
        send(client, token, part(seq))
    monkeypatch.setattr(trails, "PAGE_BYTES", 10)
    ok, listed = call(client, AUDITOR, "list_session_trails", session_id="sess-1")
    assert ok and listed["sessions"][0]["status"] == "in_progress"
    key = listed["sessions"][0]["id"]
    ok, page = call(client, AUDITOR, "get_session_trail", trail_id=key)
    assert ok and [p["seq"] for p in page["part_list"]] == [1] and page["next_after"] == 1
    ok, last = call(client, AUDITOR, "get_session_trail", trail_id=key, after=2)
    assert ok and [p["seq"] for p in last["part_list"]] == [3] and last["next_after"] is None
    ok, meta = call(client, AUDITOR, "get_session_trail", trail_id=key, transcript=False)
    assert ok and meta["verification"]["ok"] and "records" not in meta["part_list"][0]
    ok, refused = call(client, LEAD, "list_session_trails")
    assert not ok and "403" in refused


# --- pull requests and retention ----------------------------------------------------------------------------


@pytest.mark.parametrize("pull_request_first", [True, False])
def test_a_session_with_a_pull_request_trail_is_linked(
    client: TestClient,
    db: Session,
    trail_on: Settings,  # noqa: F811
    pull_request_first: bool,
) -> None:
    """An older CLI only sends the pull request's segments; they keep working and link the session."""
    token = device(client, db, trail_on)
    steps = [lambda: post(client, token, upload()), lambda: send(client, token, part(1))]
    for step in steps if pull_request_first else reversed(steps):
        assert step().status_code == 201
    body = detail(client, only(db))
    assert body["linked"] is True
    assert [p["pr_number"] for p in body["pull_requests"]] == [12]


def test_another_persons_pull_request_does_not_link_the_session(
    client: TestClient,
    db: Session,
    trail_on: Settings,  # noqa: F811
) -> None:
    send(client, device(client, db, trail_on), part(1))
    trail = only(db)
    trails.link(db, "devleaps", uuid.uuid4(), "sess-1", datetime.now(UTC))
    db.commit()
    assert detail(client, trail)["linked"] is False


def test_the_shorter_retention_is_7_to_365_days_and_30_by_default(client: TestClient, published: Any) -> None:
    def patch(days: Any) -> Any:
        body = {"decision_trail_unlinked_retention_days": days}
        return client.patch("/v1/tenant/settings", json=body, headers=auth(OWNER))

    key = "decision_trail_unlinked_retention_days"
    assert client.get("/v1/tenant/settings", headers=auth(OWNER)).json()["platform"][key] == 30
    for days in (6, 366, 0, "30"):
        assert patch(days).status_code == 422, days
    for days in (7, 365):
        assert patch(days).json()["platform"][key] == days
    assert patch(None).json()["platform"][key] == 30


def test_a_session_without_a_pull_request_is_purged_sooner_than_one_with(
    client: TestClient,
    db: Session,
    trail_on: Settings,  # noqa: F811
) -> None:
    token = device(client, db, trail_on)
    now = datetime.now(UTC)
    assert post(client, token, upload(session_id="linked")).status_code == 201
    ages = {"linked": 31, "unlinked": 31, "recent": 29, "linked-old": 366}
    assert post(client, token, upload(session_id="linked-old", transcript=SESSION * 2)).status_code == 201
    for name, days in ages.items():
        assert send(client, token, part(1, session_id=name)).status_code == 201
        trail = db.scalars(select(DecisionTrailSession).where(DecisionTrailSession.session_id == name)).one()
        trail.updated_at = now - timedelta(days=days)
        db.commit()
    assert trails.purge_tenant(db, trail_on, "devleaps", now) == 2
    left = {t.session_id for t in db.scalars(select(DecisionTrailSession))}
    assert left == {"linked", "recent"}
    assert len(db.scalars(select(DecisionTrailSessionPart)).all()) == 2
    # The pull request trails keep their own, longer retention.
    assert decision_trail.purge_tenant(db, trail_on, "devleaps", now) == []
    purged = actions(db, "decision_trail.purge")
    assert len(purged) == 1 and purged[0].channel == "job"
    assert purged[0].details | {"retention_days": 365, "unlinked_retention_days": 30, "unlinked": 1} == (
        purged[0].details
    )
    assert len(purged[0].details["sessions"]) == 2
    assert trails.purge_tenant(db, trail_on, "devleaps", now) == 0
    assert decision_trail.purge_everywhere(trail_on, now + timedelta(days=2)) == {"devleaps": 1}


def test_the_privacy_page_counts_sessions_and_names_both_periods(
    client: TestClient,
    db: Session,
    trail_on: Settings,  # noqa: F811
) -> None:
    send(client, device(client, db, trail_on), part(1))
    trail = client.get("/v1/tenant/privacy", headers=auth(OWNER)).json()["decision_trail"]
    assert trail | {"retention_days": 365, "unlinked_retention_days": 30, "sessions": 1, "trails": 0} == trail


# --- text that is no valid Unicode --------------------------------------------------------------------------

CUT = "cut \ud83d"
"""Text cut in the middle of an emoji, as truncated tool output is."""


def odd_transcript() -> str:
    """As the CLI sends it: JSON.stringify escapes half a character; a line that is no JSON goes as is."""
    arguments = json.dumps({"command": ["cat", ".env"], "note": CUT})
    return transcript(
        json.dumps({"type": "user", "text": CUT, CUT: "caf\u00e9 \U0001f600"}),
        json.dumps({"type": "function_call", "name": "shell", "call_id": "c1", "arguments": arguments}),
        "no json: " + CUT + " \x00",
        '{"type":"user","score":NaN}',
        "[" * 5000 + "]" * 5000,
    )


def send_raw(client: TestClient, url: str, token: str, body: dict[str, Any]) -> Any:
    """As JavaScript sends it: escapes, never bytes that are no UTF-8."""
    headers = auth(token) | {"content-type": "application/json"}
    return client.post(url, content=json.dumps(body), headers=headers)


@pytest.mark.parametrize("url", [URL, "/v1/decision-trails"])
def test_a_transcript_with_half_an_emoji_is_stored_and_read_back(
    client: TestClient,
    db: Session,
    trail_on: Settings,  # noqa: F811
    url: str,
) -> None:
    token = device(client, db, trail_on)
    body = part(1, transcript=odd_transcript()) if url == URL else upload(transcript=odd_transcript())
    first = send_raw(client, url, token, body)
    assert first.status_code == 201, first.text
    assert send_raw(client, url, token, body).status_code == 200
    listed = client.get(url, headers=auth(AUDITOR)).json()
    trail_id = (listed.get("sessions") or listed["trails"])[0]["id"]

    content = client.get(f"{url}/{trail_id}/content", headers=auth(AUDITOR))
    assert content.status_code == 200, content.text
    assert content.json()["verification"]["ok"] is True
    records = (content.json().get("part_list") or content.json()["segment_list"])[0]["records"]
    assert records[0] == {"type": "user", "text": "cut \ufffd", "cut \ufffd": "caf\u00e9 \U0001f600"}
    assert json.loads(records[1]["arguments"])["command"] == ["cat", ".env"]
    assert records[2]["text"].startswith("no json: cut ")
    assert records[3] == {"text": '{"type":"user","score":NaN}'}

    # The download is what is stored: the half character as the escape the harness wrote.
    lines = client.get(f"{url}/{trail_id}/content?format=jsonl", headers=auth(AUDITOR)).text.split("\n")
    assert json.loads(lines[0])["text"] == CUT
    assert "caf\u00e9 \U0001f600" in lines[0]
    tool = "get_session_trail" if url == URL else "get_decision_trail"
    ok, answer = call(client, AUDITOR, tool, trail_id=trail_id)
    assert ok, answer
    assert (answer.get("part_list") or answer["segment_list"])[0]["records"] == records


def test_redaction_keeps_half_an_emoji_as_json_and_changes_nothing_else() -> None:
    assert (
        redact_jsonl('{"type":"user","text":"cut \\ud83d"}\n').text
        == '{"type":"user","text":"cut \\ud83d"}\n'
    )
    whole = '{"text":"caf\u00e9 \U0001f600 \\\\ud83d \\u0000"}\n'
    assert redact_jsonl(whole).text == whole
    # A secrets file's call is rewritten, with its arguments as JSON in a string.
    arguments = json.dumps({"path": ".env", "content": "A=1", "note": CUT})
    call_ = json.dumps({"call_id": "c1", "name": "write", "arguments": arguments})
    out = redact_jsonl(call_ + "\n").text
    out.encode()
    assert json.loads(json.loads(out)["arguments"]) == {
        "path": ".env",
        "content": "[REDACTED:secrets_file]",
        "note": CUT,
    }
    deep = "[" * 5000 + "]" * 5000
    assert redact_jsonl(deep + "\n").text == deep + "\n"


@pytest.mark.parametrize("bad", ["\x00", "\ud83d"])
@pytest.mark.parametrize("url", [URL, "/v1/decision-trails"])
def test_other_fields_with_text_postgres_cannot_hold_never_crash(
    client: TestClient,
    db: Session,
    trail_on: Settings,  # noqa: F811
    url: str,
    bad: str,
) -> None:
    token = device(client, db, trail_on)
    base = part(1) if url == URL else upload()
    fields = ["branch", "work_item", "profile_version"] + (["agent_id", "agent_type"] if url == URL else [])
    odd = send_raw(client, url, token, base | {name: f"a{bad}b" for name in fields})
    assert odd.status_code == 201, odd.text
    listed = client.get(url, headers=auth(AUDITOR)).json()
    trail = (listed.get("sessions") or listed["trails"])[0]
    assert (trail["branch"], trail["work_item"]) == ("a\ufffdb", "a\ufffdb")
    checked = client.get(f"{url}/{trail['id']}", headers=auth(AUDITOR)).json()
    assert checked["verification"]["ok"] is True
    # What names the trail is refused, not changed: the CLI could not recognise the answer.
    for name in ["session_id", "repo"] + (["pr_url"] if url != URL else []):
        refused = send_raw(client, url, token, base | {name: f"https://a{bad}b"})
        assert refused.status_code == 422, (name, refused.text)
    for name in ("repo", "work_item") + (("session_id",) if url == URL else ()):
        answer = client.get(url, params={name: "x\x00y"}, headers=auth(AUDITOR))
        assert (answer.status_code, answer.json()["total"]) == (200, 0)


def test_a_marker_with_odd_text_never_crashes(client: TestClient, db: Session, trail_on: Settings) -> None:  # noqa: F811
    token = device(client, db, trail_on)
    send(client, token, part(1))
    odd = marker(2, "gap", reason="queue_age", branch=CUT, agent_type="a\x00b")
    assert send_raw(client, URL, token, odd).status_code == 201
    assert detail(client, only(db))["verification"]["ok"] is True
