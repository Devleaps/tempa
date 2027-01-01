"""From a commit to its sessions: what links a session to a commit, which commits of a pull request have none,
and who may look that up. Against real Postgres; the commit ids are made up.
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tempa_api.config import Settings
from tempa_api.db.models import DecisionTrailCommit, DecisionTrailPullCommits, DecisionTrailSession
from tempa_api.services import session_trail, trail_commits
from tests.auth_helpers import auth, entra_token
from tests.conftest import publish_config
from tests.test_decision_trail import (
    ANALYTICS,
    AUDITOR,
    DATA_DEV,
    DEV,
    LEAD,
    acme_device,
    actions,
    device,
    post,
    upload,
    with_trail_on,
)
from tests.test_decision_trail import trail_on as trail_on  # noqa: F401 (the config with the trail on)
from tests.test_mcp_server import call
from tests.test_repo_node_scope import SHOP
from tests.test_repo_node_scope import signing as signing  # noqa: F401 (the signing key and token secret)
from tests.test_session_trail import part, send
from tests.test_tenant_isolation import world as world  # noqa: F401 (devleaps and acme)

LINKS = "/v1/session-trails/commits"
PULLS = "/v1/decision-trails/commits"


def sha(digit: str) -> str:
    return digit * 40


def link(commit: str, how: str = "tool_call", **fields: Any) -> dict[str, Any]:
    return {"sha": commit, "how": how} | fields


def add_links(
    client: TestClient, token: str, *commits: dict[str, Any], session: str = "sess-1", repo: str = SHOP
) -> Any:
    body = {"session_id": session, "harness": "claude-code", "repo": repo, "commits": list(commits)}
    return client.post(LINKS, json=body, headers=auth(token))


def report(client: TestClient, token: str, *commits: dict[str, Any], **fields: Any) -> Any:
    body = {
        "repo": SHOP,
        "pr_number": 12,
        "harness": "claude-code",
        "head_sha": commits[-1]["sha"],
        "commits": list(commits),
    } | fields
    return client.post(PULLS, json=body, headers=auth(token))


def lookup(client: TestClient, commit: str, **params: str) -> list[dict[str, Any]]:
    response = client.get(f"/v1/decision-trails/by-commit/{commit}", headers=auth(AUDITOR), params=params)
    assert response.status_code == 200, response.text
    commits: list[dict[str, Any]] = response.json()["commits"]
    return commits


def found_sessions(client: TestClient, commit: str) -> list[tuple[str, str]]:
    return [(s["session_id"], s["how"]) for one in lookup(client, commit) for s in one["sessions"]]


def pull_request(client: TestClient) -> dict[str, Any]:
    trails = client.get("/v1/decision-trails", headers=auth(AUDITOR)).json()["trails"]
    response = client.get(f"/v1/decision-trails/{trails[0]['id']}", headers=auth(AUDITOR))
    assert response.status_code == 200, response.text
    commits: dict[str, Any] = response.json()["commits"]
    return commits


@pytest.fixture
def token(client: TestClient, db: Session, trail_on: Settings) -> str:  # noqa: F811
    """A device whose person has two sessions and a pull request."""
    held = device(client, db, trail_on)
    assert send(client, held, part(1)).status_code == 201
    assert send(client, held, part(1, session_id="sess-2")).status_code == 201
    assert post(client, held, upload()).status_code == 201
    return held


# --- links --------------------------------------------------------------------------------------------------


def test_two_sessions_on_one_branch_each_lead_from_their_own_commit(client: TestClient, token: str) -> None:
    assert add_links(client, token, link(sha("a"), branch="45-invoice")).status_code == 201
    assert add_links(client, token, link(sha("b"), branch="45-invoice"), session="sess-2").status_code == 201
    assert found_sessions(client, sha("a")) == [("sess-1", "tool_call")]
    assert found_sessions(client, sha("b")) == [("sess-2", "tool_call")]


def test_one_commit_can_have_several_sessions_and_a_session_several_repos(
    client: TestClient, token: str
) -> None:
    add_links(client, token, link(sha("a")))
    counted = link(sha("a"), "content", files_matched=1, files_changed=3)
    add_links(client, token, counted, session="sess-2")
    assert found_sessions(client, sha("a")) == [("sess-1", "tool_call"), ("sess-2", "content")]
    other = "git@github.com:Devleaps/shop-api.git"
    assert add_links(client, token, link(sha("c")), repo=other).status_code == 201
    assert lookup(client, sha("c"))[0]["repo"] == "github.com/devleaps/shop-api"


def test_a_link_is_stored_once_and_never_changed(client: TestClient, db: Session, token: str) -> None:
    first = add_links(client, token, link(sha("a")), link(sha("a")))
    assert (first.status_code, first.json()["created"]) == (201, 1)
    again = add_links(client, token, link(sha("a"), branch="other"))
    assert (again.status_code, again.json()["created"]) == (200, 0)
    assert db.scalars(select(DecisionTrailCommit.branch)).all() == [None]
    with pytest.raises(DBAPIError, match="immutable"):
        db.execute(text("UPDATE decision_trail_commits SET how = 'content', files_matched = 1"))
    db.rollback()


def test_the_sessions_page_lists_its_commits_with_a_chain_that_shows_tampering(
    client: TestClient, db: Session, token: str
) -> None:
    add_links(
        client, token, link(sha("a"), committed_at="2026-12-01T10:00:00+01:00", part_seq=1), link(sha("b"))
    )
    trail = db.scalars(select(DecisionTrailSession).where(DecisionTrailSession.session_id == "sess-1")).one()
    body = client.get(f"/v1/session-trails/{trail.id}", headers=auth(AUDITOR)).json()
    assert [(c["sha"], c["how"]) for c in body["commits"]] == [
        (sha("a"), "tool_call"),
        (sha("b"), "tool_call"),
    ]
    assert body["commits"][0]["committed_at"] == "2026-12-01T09:00:00+00:00"
    assert body["commits_verification"]["ok"] is True
    rows = trail_commits.links_of(db, trail.id)
    rows[1].sha = sha("c")
    assert trail_commits.verify(rows).broken_at == 2
    assert trail_commits.verify(rows[1:]).broken_at == 2
    db.rollback()


def test_a_session_with_a_commit_is_kept_as_long_as_one_with_a_pull_request(
    client: TestClient,
    db: Session,
    trail_on: Settings,  # noqa: F811
) -> None:
    held = device(client, db, trail_on)
    send(client, held, part(1, session_id="kept"))
    send(client, held, part(1, session_id="gone"))
    add_links(client, held, link(sha("a")), session="kept")
    db.expire_all()
    linked = {t.session_id: t.linked_at is not None for t in db.scalars(select(DecisionTrailSession))}
    assert linked == {"kept": True, "gone": False}
    periods = session_trail.retention(db, trail_on, "devleaps")
    later = datetime.now(UTC) + timedelta(days=periods.unlinked + 1)
    session_trail.purge_tenant(db, trail_on, "devleaps", later)
    db.expire_all()
    assert db.scalars(select(DecisionTrailSession.session_id)).all() == ["kept"]


@pytest.mark.parametrize(
    "commit",
    [
        link("abc1234"),
        link(sha("A")),
        link(sha("a"), "guess"),
        link(sha("a"), "same_change"),
        link(sha("a"), source_sha=sha("b")),
        link(sha("a"), "content"),
        link(sha("a"), "content", files_matched=3, files_changed=2),
        link(sha("a"), message="fix the total"),
    ],
)
def test_a_link_that_does_not_say_what_it_rests_on_is_refused(
    client: TestClient, token: str, commit: dict[str, Any]
) -> None:
    assert add_links(client, token, commit).status_code == 422


# --- the same change under another id -----------------------------------------------------------------------


def test_a_rebased_commit_keeps_its_session_and_a_changed_one_does_not(
    client: TestClient, token: str
) -> None:
    add_links(client, token, link(sha("a"), patch_id=sha("1")))
    report(client, token, {"sha": sha("b"), "patch_id": sha("1")}, {"sha": sha("c"), "patch_id": sha("2")})
    same, changed = pull_request(client)["commits"]
    assert [(s["session_id"], s["how"], s["source_sha"]) for s in same["sessions"]] == [
        ("sess-1", "same_change", sha("a"))
    ]
    assert changed["sessions"] == []
    assert found_sessions(client, sha("b")) == [("sess-1", "same_change")]
    assert found_sessions(client, sha("c")) == []


def test_a_commit_without_a_patch_id_is_only_found_by_its_own_id(client: TestClient, token: str) -> None:
    add_links(client, token, link(sha("a")))
    report(client, token, {"sha": sha("b")})
    assert pull_request(client)["commits"][0]["sessions"] == []


# --- pull requests ------------------------------------------------------------------------------------------


def test_a_pull_request_lists_its_commits_and_names_the_ones_without_a_session(
    client: TestClient, token: str
) -> None:
    add_links(client, token, link(sha("a")))
    assert report(client, token, {"sha": sha("a")}, {"sha": sha("d")}, base="main").status_code == 201
    body = pull_request(client)
    assert (body["reported"], body["base"], body["unlinked"]) == (True, "main", 1)
    assert [(c["sha"], len(c["sessions"])) for c in body["commits"]] == [(sha("a"), 1), (sha("d"), 0)]
    unlinked = lookup(client, sha("d"))[0]
    assert (unlinked["linked"], unlinked["pull_requests"][0]["pr_number"]) == (False, 12)


def test_the_last_report_counts_and_the_same_report_is_stored_once(
    client: TestClient, db: Session, token: str
) -> None:
    assert pull_request(client)["reported"] is False
    assert report(client, token, {"sha": sha("a")}).status_code == 201
    assert report(client, token, {"sha": sha("a")}).status_code == 200
    assert report(client, token, {"sha": sha("b")}).status_code == 201
    body = pull_request(client)
    assert [c["sha"] for c in body["commits"]] == [sha("b")]
    assert body["verification"] == {"ok": True, "checked": 2, "broken_at": None, "reason": None}
    assert len(db.scalars(select(DecisionTrailPullCommits)).all()) == 2


def test_a_squash_merge_commit_leads_to_the_sessions_of_the_pull_request(
    client: TestClient, token: str
) -> None:
    add_links(client, token, link(sha("a")))
    add_links(client, token, link(sha("b")), session="sess-2")
    report(client, token, {"sha": sha("a")}, {"sha": sha("b")})
    merged = report(client, token, {"sha": sha("f")}, kind="merged", how="squash", head_sha=sha("b"))
    assert merged.status_code == 201, merged.text
    found = lookup(client, sha("f"))[0]
    assert sorted(s["session_id"] for s in found["sessions"]) == ["sess-1", "sess-2"]
    assert found["pull_requests"][0]["role"] == "squash"
    assert pull_request(client)["merged_as"] == [{"how": "squash", "sha": sha("f"), "source_sha": None}]


def test_a_commit_merged_by_rebase_leads_only_to_its_own_sessions(client: TestClient, token: str) -> None:
    add_links(client, token, link(sha("a")))
    add_links(client, token, link(sha("b")), session="sess-2")
    report(client, token, {"sha": sha("a")}, {"sha": sha("b")})
    merged = [{"sha": sha("e"), "source_sha": sha("a")}, {"sha": sha("f"), "source_sha": sha("b")}]
    report(client, token, *merged, kind="merged", how="rebase", head_sha=sha("b"))
    assert [s for s, _ in found_sessions(client, sha("e"))] == ["sess-1"]
    assert [s for s, _ in found_sessions(client, sha("f"))] == ["sess-2"]


@pytest.mark.parametrize(
    "fields",
    [{"kind": "merged"}, {"how": "squash"}, {"kind": "merged", "how": "rebase"}, {"head_sha": "main"}],
)
def test_a_report_that_contradicts_itself_is_refused(
    client: TestClient, token: str, fields: dict[str, Any]
) -> None:
    assert report(client, token, {"sha": sha("a")}, **fields).status_code == 422


# --- looking up ---------------------------------------------------------------------------------------------


def test_a_short_id_finds_every_commit_that_starts_with_it(client: TestClient, token: str) -> None:
    one, two = "abcdef1" + "0" * 33, "abcdef1" + "1" * 33
    add_links(client, token, link(one))
    report(client, token, {"sha": two})
    assert [c["sha"] for c in lookup(client, "ABCDEF1")] == [one, two]
    assert [c["sha"] for c in lookup(client, one[:12])] == [one]
    assert len(lookup(client, "abcdef1", repo="https://github.com/Devleaps/shop.git")) == 2
    assert lookup(client, "abcdef1", repo="https://github.com/Devleaps/other.git") == []
    assert lookup(client, "1234567") == []


@pytest.mark.parametrize("value", ["abc123", "zzzzzzz", "a" * 65, "abcdef%25"])
def test_what_is_no_commit_id_is_refused(client: TestClient, token: str, value: str) -> None:
    response = client.get(f"/v1/decision-trails/by-commit/{value}", headers=auth(AUDITOR))
    assert response.status_code == 422


def test_every_lookup_is_audited_and_a_refused_one_too(client: TestClient, db: Session, token: str) -> None:
    add_links(client, token, link(sha("a")))
    lookup(client, sha("a"))
    for refused in (DEV, LEAD):
        response = client.get(f"/v1/decision-trails/by-commit/{sha('a')}", headers=auth(refused))
        assert response.status_code == 403
    db.expire_all()
    entries = [e for e in actions(db, "decision_trail.read") if (e.details or {}).get("what") == "commit"]
    assert [
        (e.target, (e.details or {}).get("count"), (e.details or {}).get("refused")) for e in entries
    ] == [
        (sha("a"), 1, None),
        (sha("a"), None, True),
        (sha("a"), None, True),
    ]


def test_mcp_finds_a_commit_for_the_same_readers(client: TestClient, token: str) -> None:
    add_links(client, token, link(sha("a")))
    ok, found = call(client, AUDITOR, "find_commit_trail", sha=sha("a")[:10])
    assert ok and found["commits"][0]["sessions"][0]["session_id"] == "sess-1"
    ok, _ = call(client, LEAD, "find_commit_trail", sha=sha("a"))
    assert not ok


# --- who may report -----------------------------------------------------------------------------------------


def test_only_a_device_reports_and_only_about_its_persons_own_work(
    client: TestClient,
    db: Session,
    token: str,
    trail_on: Settings,  # noqa: F811
) -> None:
    assert add_links(client, DEV, link(sha("a"))).status_code == 403
    assert report(client, DEV, {"sha": sha("a")}).status_code == 403
    colleague = entra_token(oid="oid-colleague", email="colleague@example.com", groups=["grp-platform"])
    other = device(client, db, trail_on, colleague)
    for refused in (add_links(client, other, link(sha("a"))), report(client, other, {"sha": sha("a")})):
        assert refused.status_code == 409
        assert refused.json()["code"] == "unknown_trail"
    assert lookup(client, sha("a")) == []


def test_a_repo_without_the_trail_gets_no_links(
    client: TestClient,
    db: Session,
    trail_on: Settings,  # noqa: F811
) -> None:
    held = device(client, db, trail_on, DATA_DEV)
    refused = add_links(client, held, link(sha("a")), repo=ANALYTICS)
    assert (refused.status_code, refused.json()["code"]) == (409, "trail_off")


def test_another_tenant_finds_nothing(
    client: TestClient,
    db: Session,
    world: Any,  # noqa: F811
    signing: Settings,  # noqa: F811
    tmp_path: Path,
) -> None:
    publish_config(db, with_trail_on(tmp_path), sha="trail1")
    held = device(client, db, signing)
    send(client, held, part(1))
    assert add_links(client, held, link(sha("a"))).status_code == 201
    assert add_links(client, acme_device(client, db, signing), link(sha("a"))).status_code in (403, 409)
    assert trail_commits.find(db, "acme", sha("a"), None, datetime.now(UTC)) == []
    assert len(trail_commits.find(db, "devleaps", sha("a"), None, datetime.now(UTC))) == 1
