"""The decision trail check on pull requests (docs/trail-check.md), against real Postgres and a fake Azure
DevOps that answers over HTTP like the real one."""

import json
import re
import uuid
from base64 import b64decode, b64encode
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tempa_api.config import Settings
from tempa_api.db.models import (
    GitConnection,
    TrailCheckPull,
    TrailCheckRepo,
    TrailCheckResult,
    TrailDeclaration,
)
from tempa_api.secret_store import kek_provider
from tempa_api.services import decision_trail, git_hosts, session_trail
from tempa_api.services import trail_check_sync as sync
from tempa_api.services.git_hosts import AzureDevOps, HostError
from tempa_api.services.trail_check import GRACE, Outcome, outcome, verdict
from tempa_api.services.trail_check_sync import look_everywhere
from tests.auth_helpers import auth
from tests.conftest import publish_config
from tests.test_decision_trail import (
    AUDITOR,
    DATA_DEV,
    DEV,
    LEAD,
    OWNER,
    actions,
    device,
    post,
    upload,
    with_trail_on,
)
from tests.test_mcp_server import call
from tests.test_repo_node_scope import signing as signing  # noqa: F401 (the signing key and token secret)
from tests.test_session_trail import marker, part, send
from tests.test_trail_commits import add_links, link, report, sha

CHECKS = "/v1/trail-checks"
REPO = "dev.azure.com/example/web%20shop/_git/shop"
REMOTE = "git@ssh.dev.azure.com:v3/example/Web%20Shop/shop"
TOKEN = "zz" + "t0k3n" * 10
NODE = "devleaps.opco-nl.dept-delivery.team-platform"


def seed_trail_check(db: Session, tenant: str, user_id: uuid.UUID | None) -> TrailCheckPull:
    """One row in every table of the check, written directly (for the lifecycle and isolation tests)."""
    repo = f"dev.azure.com/{tenant}/app/_git/app"
    connection = GitConnection(
        id=uuid.uuid4(), tenant_id=tenant, kind="azure_devops", organization=tenant, updated_by="seed"
    )
    db.add(connection)
    db.flush()
    seen = {"tenant_id": tenant, "connection_id": connection.id, "repo": repo, "node": "team-platform"}
    db.add(TrailCheckRepo(**seen, host_id="1", value="warn"))
    pull = TrailCheckPull(
        id=uuid.uuid4(), **seen, host_repo={}, number=1, url="https://example.com/1", status="open"
    )
    db.add(pull)
    db.flush()
    said = {"head_sha": sha("a"), "iteration": 1, "state": "passed", "description": "d", "value": "warn"}
    db.add(TrailCheckResult(tenant_id=tenant, pull_id=pull.id, **said, commits={}))
    db.add(
        TrailDeclaration(
            id=uuid.uuid4(),
            tenant_id=tenant,
            repo=repo,
            number=1,
            kind="no_agent",
            reason="seed",
            commits=[sha("a")],
            user_id=user_id,
            created_by="seed",
        )
    )
    db.flush()
    return pull


# --- the rules ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("commit", "block", "warn"),
    [
        ("trail", "passed", "passed"),
        ("declared", "passed", "passed"),
        ("arriving", "pending", "passed"),
        ("incomplete", "failed", "passed"),
        ("missing", "failed", "passed"),
    ],
)
def test_what_each_value_makes_of_a_commit(commit: Outcome, block: str, warn: str) -> None:
    commits: dict[str, Outcome] = {sha("a"): "trail", sha("b"): commit}
    assert verdict("block", commits).state == block
    assert verdict("warn", commits).state == warn
    assert verdict("off", commits).state == "off"
    named = commit in ("arriving", "incomplete", "missing")
    for value in ("block", "warn"):
        assert (sha("b")[:8] in verdict(value, commits).description) is named


def test_a_gap_counts_before_a_trail_that_is_still_coming_and_too_many_commits_never_pass() -> None:
    assert verdict("block", {sha("a"): "arriving", sha("b"): "missing"}).state == "failed"
    assert verdict("block", {sha("a"): "trail"}, truncated=True).state == "failed"
    many: dict[str, Outcome] = {f"{n:040x}": "missing" for n in range(300)}
    assert len(verdict("block", many).description) < 120


def test_the_best_link_counts_and_a_declaration_only_without_a_complete_trail() -> None:
    assert outcome(["incomplete", "trail"], declared=True, fresh=False) == "trail"
    assert outcome(["incomplete"], declared=True, fresh=False) == "declared"
    assert outcome(["incomplete", "arriving"], declared=False, fresh=False) == "arriving"
    assert outcome(["incomplete"], declared=False, fresh=True) == "incomplete"
    assert outcome([], declared=False, fresh=True) == "arriving"
    assert outcome([], declared=False, fresh=False) == "missing"


# --- a fake Azure DevOps ------------------------------------------------------------------------------------


class Azure:
    """One organisation with one repo, which answers the calls the check makes."""

    def __init__(self) -> None:
        self.pulls: dict[int, dict[str, Any]] = {}
        self.policies: list[dict[str, Any]] = []
        self.posted: list[dict[str, Any]] = []
        self.calls: list[str] = []
        self.answer: Callable[[httpx.Request], httpx.Response | None] = lambda request: None
        self.page = 250

    def push(self, number: int, *commits: str) -> None:
        """Commits on a pull request's branch: a new iteration, with the newest commit first."""
        pull = self.pulls.setdefault(number, {"status": "active", "iterations": [], "extra": {}})
        pull["iterations"].append(list(commits))

    def close(self, number: int, status: str = "completed", **options: Any) -> None:
        self.pulls[number] |= {
            "status": status,
            "extra": {"closedDate": "2026-12-30T10:00:00.1234567Z", "completionOptions": options},
        }

    def _json(self, number: int) -> dict[str, Any]:
        pull = self.pulls[number]
        return {
            "pullRequestId": number,
            "status": pull["status"],
            "repository": {"id": "r1", "name": "shop", "project": {"name": "Web Shop"}},
            "targetRefName": "refs/heads/main",
            "lastMergeSourceCommit": {"commitId": pull["iterations"][-1][-1]},
            "title": "Secret plans of Robin Example",
        } | pull["extra"]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = unquote(request.url.path)
        self.calls.append(f"{request.method} {path}")
        assert request.url.host == "dev.azure.com"
        scheme, _, given = request.headers["authorization"].partition(" ")
        assert (scheme, b64decode(given).decode()) == ("Basic", f":{TOKEN}")
        special = self.answer(request)
        if special is not None:
            return special
        if path == "/example/_apis/git/repositories":
            repos = [
                {
                    "id": "r1",
                    "name": "shop",
                    "project": {"name": "Web Shop"},
                    "defaultBranch": "refs/heads/main",
                },
                {"id": "r2", "name": "private", "project": {"name": "Web Shop"}},
            ]
            return httpx.Response(200, json={"value": repos})
        if path == "/example/Web Shop/_apis/git/pullrequests":
            first = int(request.url.params["$skip"])
            listed = [self._json(n) for n, pull in self.pulls.items() if pull["status"] == "active"]
            return httpx.Response(
                200, json={"value": listed[first : first + int(request.url.params["$top"])]}
            )
        if path == "/example/Web Shop/_apis/git/policy/configurations":
            return httpx.Response(200, json={"value": self.policies})
        found = re.fullmatch(r"/example/Web Shop/_apis/git/repositories/r1/pullRequests/(\d+)(/.*)?", path)
        if found is None or int(found[1]) not in self.pulls:
            return httpx.Response(404)
        return self._one(int(found[1]), found[2] or "", request)

    def _one(self, number: int, rest: str, request: httpx.Request) -> httpx.Response:
        iterations = self.pulls[number]["iterations"]
        if request.method == "POST":
            body = json.loads(request.content)
            self.posted.append({"number": number, "iteration": int(rest.split("/")[2])} | body)
            return httpx.Response(200, json={})
        if rest == "/iterations":
            listed = [{"id": n, "sourceRefCommit": {"commitId": c[-1]}} for n, c in enumerate(iterations, 1)]
            return httpx.Response(200, json={"value": listed})
        if rest == "/commits":
            start = int(request.url.params.get("continuationToken", 0))
            newest = list(reversed(iterations[-1]))
            headers = {}
            if start + self.page < len(newest):
                headers["x-ms-continuationtoken"] = str(start + self.page)
            value = [{"commitId": c} for c in newest[start : start + self.page]]
            return httpx.Response(200, json={"value": value}, headers=headers)
        assert rest == ""
        return httpx.Response(200, json=self._json(number))

    def states(self, number: int = 7) -> list[tuple[int, str]]:
        return [(one["iteration"], one["state"]) for one in self.posted if one["number"] == number]


class World:
    """A tenant with the trail on for the Azure repo, its connection, and a clock."""

    def __init__(self, client: TestClient, db: Session, settings: Settings, tmp_path: Path) -> None:
        self.client, self.db, self.settings = client, db, settings
        self.azure = Azure()
        self.now = datetime.now(UTC)
        self.tree = with_trail_on(tmp_path)
        self.published = 0

    def set(self, team: str | None, root: str | None = None) -> None:
        """Publish a config with the setting on the team and on the tenant, each as YAML."""
        self.published += 1
        node = self.tree / "nodes/opco-nl/dept-delivery/team-platform/node.yaml"
        lines = [line for line in node.read_text().splitlines() if "decision_trail_check" not in line]
        if team:
            lines.append(f"  decision_trail_check: {team}")
        text = "\n".join(lines) + "\n"
        if REPO not in text:
            text = text.replace("billing-api]", f"billing-api, {REPO}]")
        node.write_text(text)
        if root:
            parent = self.tree / "nodes/opco-nl/node.yaml"
            kept = [line for line in parent.read_text().splitlines() if "decision_trail_check" not in line]
            parent.write_text("\n".join([*kept, f"  decision_trail_check: {root}"]) + "\n")
        publish_config(self.db, self.tree, sha=f"check{self.published}")

    def connect(self) -> dict[str, Any]:
        name = "pull_request_token:example"
        stored = self.client.put(f"/v1/tenant/secrets/{name}", json={"value": TOKEN}, headers=auth(OWNER))
        assert stored.status_code in (200, 201), stored.text
        made = self.client.put(f"{CHECKS}/connections", json={"organization": "Example"}, headers=auth(OWNER))
        assert made.status_code == 200, made.text
        answer: dict[str, Any] = made.json()
        return answer

    def host(self, kind: str, organization: str, token: str) -> AzureDevOps:
        assert (kind, organization) == ("azure_devops", "example")
        return AzureDevOps(organization, token, httpx.MockTransport(self.azure))

    def connection(self) -> GitConnection:
        self.db.expire_all()
        return self.db.scalars(select(GitConnection)).one()

    def look(self, later: timedelta = timedelta(minutes=2)) -> str | None:
        self.now += later
        key = self.connection().id
        kek = kek_provider(self.settings)
        error = sync.look(self.db, self.settings, kek, key, self.host, lambda: self.now)
        self.db.expire_all()
        return error

    def check(self, token: str = AUDITOR) -> dict[str, Any]:
        pull = self.db.scalars(select(TrailCheckPull)).one()
        response = self.client.get(f"{CHECKS}/{pull.id}", headers=auth(token))
        assert response.status_code == 200, response.text
        answer: dict[str, Any] = response.json()
        return answer

    def declare(self, *commits: str, token: str = DEV, **fields: Any) -> Any:
        pull = self.db.scalars(select(TrailCheckPull)).one()
        body = {"kind": "no_agent", "reason": "Fixed a typo by hand", "commits": list(commits)} | fields
        return self.client.post(f"{CHECKS}/{pull.id}/declarations", json=body, headers=auth(token))


@pytest.fixture
def world(
    client: TestClient,
    db: Session,
    signing: Settings,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> World:
    signing.secrets_kek = SecretStr(b64encode(b"k" * 32).decode())
    # A request that asks for another look does not start one here: the tests look themselves.
    monkeypatch.setattr(sync, "look_everywhere", lambda settings, tenant=None: None)
    made = World(client, db, signing, tmp_path)
    made.set("{ mode: open, value: block }")
    made.connect()
    return made


@pytest.fixture
def agent(world: World) -> str:
    """A device whose session made commit a, with everything up to it uploaded."""
    token = device(world.client, world.db, world.settings)
    assert send(world.client, token, part(1, repo=REMOTE)).status_code == 201
    assert add_links(world.client, token, link(sha("a"), part_seq=1), repo=REMOTE).status_code == 201
    return token


LATER = GRACE + timedelta(minutes=1)


# --- the check on a pull request ----------------------------------------------------------------------------


def test_a_pull_request_whose_commits_have_a_trail_passes_also_while_the_session_goes_on(
    world: World, agent: str
) -> None:
    world.azure.push(7, sha("a"))
    assert world.look() is None
    [posted] = world.azure.posted
    assert (posted["state"], posted["iteration"]) == ("succeeded", 1)
    assert posted["context"] == {"genre": "tempa", "name": "decision-trail"}
    assert posted["description"] == "1 commit accounted for"
    page = posted["targetUrl"].rsplit("/", 1)
    assert page[0] == f"{world.settings.web_url}/checks"
    assert world.check()["id"] == page[1]
    world.look()
    assert len(world.azure.posted) == 1  # nothing changed


def test_block_waits_for_uploads_then_fails_and_a_late_upload_turns_it_into_passed(world: World) -> None:
    world.azure.push(7, sha("a"))
    world.look()
    world.look(LATER)
    token = device(world.client, world.db, world.settings)
    send(world.client, token, part(1, repo=REMOTE))
    add_links(world.client, token, link(sha("a"), part_seq=2), repo=REMOTE)
    world.look()  # its second part is still on its way
    send(world.client, token, part(2, repo=REMOTE))
    world.look()
    assert world.azure.states() == [(1, "pending"), (1, "failed"), (1, "pending"), (1, "succeeded")]
    assert sha("a")[:8] in world.azure.posted[1]["description"]


def test_warn_passes_and_names_the_commit_and_never_waits(world: World) -> None:
    world.set(None)
    world.azure.push(7, sha("a"))
    world.look()
    world.look(LATER)
    assert world.azure.states() == [(1, "succeeded"), (1, "succeeded")]
    assert world.azure.posted[1]["description"] == "Warning only. 1 of 1 commit not accounted for: aaaaaaaa"
    result = world.check()["result"]
    assert (result["state"], result["value"]) == ("passed", "warn")


def test_a_trail_with_a_gap_before_the_commit_does_not_count(world: World) -> None:
    token = device(world.client, world.db, world.settings)
    send(world.client, token, part(1, repo=REMOTE))
    send(world.client, token, marker(2, "gap", reason="queue_size", repo=REMOTE))
    send(world.client, token, part(3, repo=REMOTE))
    add_links(world.client, token, link(sha("a"), part_seq=1), link(sha("b"), part_seq=3), repo=REMOTE)
    world.azure.push(7, sha("a"), sha("b"))
    world.look()
    assert {c["sha"]: c["outcome"] for c in world.check()["commits"]} == {
        sha("a"): "trail",
        sha("b"): "incomplete",
    }
    assert world.azure.states() == [(1, "failed")]


def test_parts_that_never_come_fail_once_the_session_has_been_quiet_for_days(world: World) -> None:
    token = device(world.client, world.db, world.settings)
    send(world.client, token, part(1, repo=REMOTE))
    add_links(world.client, token, link(sha("a"), part_seq=2), repo=REMOTE)
    world.azure.push(7, sha("a"))
    world.look()
    world.look(timedelta(days=session_trail.QUIET_DAYS + 1))
    assert world.azure.states() == [(1, "pending"), (1, "failed")]


def test_a_push_after_a_passed_check_needs_a_new_result(world: World, agent: str) -> None:
    world.azure.push(7, sha("a"))
    world.look()
    world.azure.push(7, sha("a"), sha("b"))
    world.look()
    world.look(LATER)
    assert world.azure.states() == [(1, "succeeded"), (2, "pending"), (2, "failed")]


def test_commits_pushed_while_they_are_read_wait_for_the_next_look(world: World, agent: str) -> None:
    world.azure.push(7, sha("a"))

    def older(request: httpx.Request) -> httpx.Response | None:
        if request.url.path.endswith("/iterations"):
            return httpx.Response(200, json={"value": [{"id": 1, "sourceRefCommit": {"commitId": sha("9")}}]})
        return None

    world.azure.answer = older
    assert world.look() is None
    assert world.azure.posted == []


def test_every_commit_of_a_long_pull_request_is_read_and_one_that_is_too_long_fails(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.azure.push(7, *(f"{n:040x}" for n in range(600)))
    world.look()
    assert world.check()["commit_count"] == 600
    monkeypatch.setattr(git_hosts, "MAX_COMMITS", 500)
    world.look(LATER)
    assert world.azure.posted[-1]["state"] == "failed"
    assert "More than 500 commits" in world.azure.posted[-1]["description"]


def test_no_status_or_page_has_transcript_text_or_says_whose_session_it_was(world: World, agent: str) -> None:
    world.azure.push(7, sha("a"))
    world.look()
    shown = json.dumps([world.azure.posted, world.check(DEV)])
    for secret in ("platform@example.com", "sess-1", "Secret plans"):
        assert secret not in shown


# --- the setting --------------------------------------------------------------------------------------------


def test_the_default_warns_and_a_result_keeps_the_value_and_the_node_that_set_it(world: World) -> None:
    world.azure.push(7, sha("a"))
    world.look()
    world.set(None)
    world.look()
    world.set("{ mode: open, value: block }", root="{ mode: open, value: off }")
    world.look()
    rows = world.db.scalars(select(TrailCheckResult).order_by(TrailCheckResult.id)).all()
    assert [(row.value, row.state) for row in rows] == [
        ("block", "pending"),
        ("warn", "passed"),
        ("block", "pending"),
    ]
    assert (rows[0].set_by, rows[2].set_by) == (NODE, NODE)
    with pytest.raises(DBAPIError, match="immutable"):
        world.db.execute(text("UPDATE trail_check_results SET state = 'passed'"))
    world.db.rollback()


def test_a_lower_level_cannot_change_a_locked_value(world: World) -> None:
    world.set(None, root="{ mode: locked, value: block }")
    world.azure.push(7, sha("a"))
    world.look()
    result = world.check()["result"]
    assert (result["value"], result["set_by"]) == ("block", "devleaps.opco-nl")
    with pytest.raises(Exception, match="locked"):
        world.set("{ mode: open, value: off }", root="{ mode: locked, value: block }")


def test_turning_it_off_takes_the_status_back_and_turning_it_on_checks_again(world: World) -> None:
    world.azure.push(7, sha("a"))
    world.look()
    world.set("{ mode: open, value: off }")
    world.look()
    world.look()
    assert world.azure.states() == [(1, "pending"), (1, "notApplicable")]
    assert world.check()["status"] == "off"
    world.azure.calls.clear()
    world.look()
    assert not [one for one in world.azure.calls if "pull" in one.lower()]  # nothing to ask about
    world.set("{ mode: open, value: block }")
    world.look(LATER)
    assert world.azure.states()[-1] == (1, "failed")


def test_a_repo_that_no_node_keeps_a_trail_of_is_left_alone(world: World) -> None:
    world.azure.push(7, sha("a"))
    world.look()
    assert world.db.scalars(select(TrailCheckRepo.repo)).all() == [REPO]  # not the other repo it can read


# --- declarations -------------------------------------------------------------------------------------------


def test_a_declaration_covers_its_commits_and_no_later_ones(world: World, agent: str) -> None:
    world.azure.push(7, sha("a"), sha("b"))
    world.look()
    world.look(LATER)
    assert world.azure.states()[-1] == (1, "failed")
    made = world.declare(sha("b"))
    assert made.status_code == 201, made.text
    assert made.json()["result"]["state"] == "passed"  # at once on the page
    world.look()
    assert world.azure.posted[-1]["description"] == "2 commits accounted for, 1 by declaration"
    world.azure.push(7, sha("a"), sha("b"), sha("c"))
    world.look()
    world.look(LATER)
    assert world.azure.states()[-1] == (2, "failed")
    last = world.db.scalars(select(TrailCheckResult).order_by(TrailCheckResult.id.desc())).first()
    assert last is not None
    assert last.commits == {sha("a"): "trail", sha("b"): "declared", sha("c"): "missing"}


def test_a_declaration_is_kept_with_who_and_why_audited_and_never_changed(world: World) -> None:
    world.azure.push(7, sha("a"))
    world.look()
    world.declare(sha("a"), kind="trail_missing", reason="  The laptop was reinstalled  ")
    [shown] = world.check()["declarations"]
    assert (shown["created_by"], shown["reason"]) == ("platform@example.com", "The laptop was reinstalled")
    [entry] = actions(world.db, "decision_trail.declare")
    assert entry.actor == "platform@example.com"
    assert entry.details["commits"] == [sha("a")]
    with pytest.raises(DBAPIError, match="immutable"):
        world.db.execute(text("UPDATE trail_declarations SET reason = 'x'"))
    world.db.rollback()


def test_an_agents_logins_cannot_declare(world: World, agent: str) -> None:
    world.azure.push(7, sha("a"))
    world.look()
    refused = world.declare(sha("a"), token=agent)
    assert refused.status_code == 403
    assert "signed in" in refused.json()["detail"]
    assert world.db.scalars(select(TrailDeclaration)).all() == []


@pytest.mark.parametrize(
    ("fields", "status"),
    [
        ({"commits": [sha("c")]}, 409),
        ({"commits": ["abc"]}, 422),
        ({"commits": []}, 422),
        ({"reason": "   "}, 422),
        ({"kind": "whatever"}, 422),
    ],
)
def test_what_a_declaration_must_say(world: World, fields: dict[str, Any], status: int) -> None:
    world.azure.push(7, sha("a"))
    world.look()
    assert world.declare(sha("a"), **fields).status_code == status


def test_only_who_works_on_the_node_or_reads_the_trails_sees_a_pull_request(world: World) -> None:
    world.azure.push(7, sha("a"))
    world.look()
    for token in (DEV, AUDITOR, OWNER):
        assert world.check(token)["pr_number"] == 7
    pull = world.db.scalars(select(TrailCheckPull)).one()
    assert world.client.get(f"{CHECKS}/{pull.id}", headers=auth(DATA_DEV)).status_code == 404
    assert world.declare(sha("a"), token=DATA_DEV).status_code == 404
    assert world.client.get(f"{CHECKS}/{uuid.uuid4()}", headers=auth(DEV)).status_code == 404
    assert world.client.get(CHECKS, headers=auth(AUDITOR)).json()["total"] == 1
    for token in (DEV, LEAD):
        assert world.client.get(CHECKS, headers=auth(token)).status_code == 403


def test_the_pull_requests_trail_shows_who_declared_a_commit(world: World, agent: str) -> None:
    world.azure.push(7, sha("a"), sha("b"))
    world.look()
    world.declare(sha("b"))
    url = "https://dev.azure.com/example/Web%20Shop/_git/shop/pullrequest/7"
    assert post(world.client, agent, upload(repo=REMOTE, pr_number=7, pr_url=url)).status_code == 201
    made = report(
        world.client,
        agent,
        {"sha": sha("a")},
        {"sha": sha("b")},
        repo=REMOTE,
        pr_number=7,
    )
    assert made.status_code == 201, made.text
    listed = world.client.get("/v1/decision-trails", headers=auth(AUDITOR)).json()["trails"]
    trail = world.client.get(f"/v1/decision-trails/{listed[0]['id']}", headers=auth(AUDITOR)).json()
    found = {c["sha"]: c["declaration"] for c in trail["commits"]["commits"]}
    assert found[sha("a")] is None
    assert found[sha("b")]["created_by"] == "platform@example.com"


# --- merging ------------------------------------------------------------------------------------------------


def test_a_merge_says_in_the_audit_log_what_its_commits_rested_on(world: World, agent: str) -> None:
    world.azure.push(7, sha("a"), sha("b"))
    world.look()
    world.declare(sha("b"))
    world.azure.close(7)
    world.look()
    [entry] = actions(world.db, "decision_trail.merge")
    assert entry.details["with_trail"] == 1
    assert entry.details["declared"] == [sha("b")]
    assert (entry.details["bypassed"], entry.details["against_check"]) == (False, False)
    assert entry.details["set_by"] == NODE
    assert world.check()["status"] == "merged"
    world.look()
    assert len(actions(world.db, "decision_trail.merge")) == 1


def test_a_merge_that_bypassed_the_policy_is_recorded_with_what_was_missing(world: World) -> None:
    world.azure.push(7, sha("a"))
    world.look()
    world.azure.push(7, sha("a"), sha("b"))  # not looked at before it was merged
    world.azure.close(7, bypassPolicy=True, bypassReason="urgent")
    world.look(LATER)
    [entry] = actions(world.db, "decision_trail.merge")
    assert (entry.details["bypassed"], entry.details["against_check"]) == (True, True)
    assert sorted(entry.details["not_accounted_for"]) == [sha("a"), sha("b")]


def test_an_abandoned_or_deleted_pull_request_is_closed_without_a_merge(world: World) -> None:
    world.azure.push(7, sha("a"))
    world.look()
    del world.azure.pulls[7]
    assert world.look() is None
    assert world.check()["status"] == "abandoned"
    assert actions(world.db, "decision_trail.merge") == []


# --- does the host enforce it -------------------------------------------------------------------------------


def policy(**fields: Any) -> dict[str, Any]:
    wanted = {"statusGenre": "tempa", "statusName": "decision-trail"}
    return {"isEnabled": True, "isBlocking": True, "isDeleted": False, "settings": wanted} | fields


def test_block_without_a_required_status_is_shown_as_not_enforced(world: World) -> None:
    def repo() -> dict[str, Any]:
        found: dict[str, Any] = world.client.get(CHECKS, headers=auth(AUDITOR)).json()["repos"][0]
        return found

    world.look()
    assert (repo()["required"], repo()["not_enforced"]) == (False, True)
    for other in (policy(isBlocking=False), policy(isEnabled=False), policy(settings={"statusName": "x"})):
        world.azure.policies = [other]
        world.look(timedelta(hours=2))
        assert repo()["required"] is False
    world.azure.policies = [policy(settings={"buildDefinitionId": 5}), policy()]
    world.look(timedelta(hours=2))
    assert (repo()["required"], repo()["not_enforced"]) == (True, False)


# --- the connection -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("response", "says"),
    [
        (
            httpx.Response(302, headers={"location": "https://example.com/signin"}),
            "does not accept the token",
        ),
        (httpx.Response(203, text="<html>"), "does not accept the token"),
        (httpx.Response(401), "does not accept the token"),
        (httpx.Response(403), "Code (status)"),
        (httpx.Response(500, text="secret answer"), "answered 500"),
        (httpx.Response(200, text="<html>"), "JSON"),
        (httpx.Response(200, json={"value": [{"id": "r1"}]}), "without"),
    ],
)
def test_a_failure_is_shown_without_the_token_and_tried_again_later(
    world: World, response: httpx.Response, says: str
) -> None:
    world.azure.answer = lambda request: response
    error = world.look()
    assert error is not None
    assert says in error
    shown = world.client.get(f"{CHECKS}/connections", headers=auth(OWNER)).text
    assert says in shown
    assert TOKEN not in shown
    assert "secret answer" not in shown
    calls = len(world.azure.calls)
    world.look(timedelta(seconds=10))
    assert len(world.azure.calls) == calls  # not before its pause is over
    world.azure.answer = lambda request: None
    assert world.look() is None
    assert world.connection().failures == 0


def test_a_pull_request_the_token_may_not_post_on_does_not_hold_up_the_others(world: World) -> None:
    world.azure.push(7, sha("a"))
    world.azure.push(8, sha("b"))

    def refuse(request: httpx.Request) -> httpx.Response | None:
        here = request.method == "POST" and "/pullRequests/7/" in request.url.path
        return httpx.Response(403) if here else None

    world.azure.answer = refuse
    error = world.look()
    assert world.azure.states(8) == [(1, "pending")]
    assert error is not None
    assert error.startswith(f"{REPO}: the token may not do this")


def test_the_job_goes_on_after_a_connection_that_breaks(world: World) -> None:
    world.client.put(
        "/v1/tenant/secrets/pull_request_token:other", json={"value": TOKEN}, headers=auth(OWNER)
    )
    world.client.put(f"{CHECKS}/connections", json={"organization": "other"}, headers=auth(OWNER))
    world.azure.push(7, sha("a"))

    def make(kind: str, organization: str, token: str) -> AzureDevOps:
        if organization == "other":
            raise RuntimeError(f"broken with {token}")
        return world.host(kind, organization, token)

    look_everywhere(world.settings, make)
    world.db.expire_all()
    rows = {row.organization: row for row in world.db.scalars(select(GitConnection))}
    assert rows["other"].last_error == "the check stopped unexpectedly (RuntimeError)"
    assert rows["other"].running_until is None
    assert rows["example"].last_error is None
    assert world.azure.states() == [(1, "pending")]


def test_a_host_that_asks_to_slow_down_is_left_alone_for_as_long_as_it_says(world: World) -> None:
    world.azure.answer = lambda request: httpx.Response(429, headers={"retry-after": "600"})
    world.look()
    row = world.connection()
    assert row.next_attempt_at == world.now + timedelta(seconds=600)


def test_a_host_that_cannot_be_reached_says_so(world: World) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route to 10.0.0.1")

    with pytest.raises(HostError, match=r"cannot be reached \(ConnectError\)"):
        AzureDevOps("example", TOKEN, httpx.MockTransport(down)).repos()


def test_one_replica_at_a_time_works_on_a_connection(world: World) -> None:
    row = world.connection()
    world.db.execute(update(GitConnection).values(running_until=world.now + timedelta(hours=1)))
    world.db.commit()
    world.look()
    assert world.azure.calls == []
    assert row.last_success_at is None
    world.look(timedelta(hours=2))  # the other one died
    assert world.azure.calls


def test_only_platform_owners_connect_and_the_token_comes_first(world: World) -> None:
    url = f"{CHECKS}/connections"
    for token in (DEV, LEAD, AUDITOR, device(world.client, world.db, world.settings, OWNER)):
        assert world.client.get(url, headers=auth(token)).status_code == 403
        put = world.client.put(url, json={"organization": "example"}, headers=auth(token))
        assert put.status_code == 403
    missing = world.client.put(url, json={"organization": "other"}, headers=auth(OWNER))
    assert (missing.status_code, "pull_request_token:other" in missing.text) == (422, True)
    for bad in ("https://dev.azure.com/example", "a/b", "", "x" * 51):
        assert world.client.put(url, json={"organization": bad}, headers=auth(OWNER)).status_code == 422


def test_removing_a_connection_stops_the_check_and_keeps_the_evidence(world: World) -> None:
    world.azure.push(7, sha("a"))
    world.look()
    world.declare(sha("a"))
    key = world.connection().id
    removed = world.client.delete(f"{CHECKS}/connections/{key}", headers=auth(OWNER))
    assert removed.json() == {"removed": True}
    assert world.client.delete(f"{CHECKS}/connections/{key}", headers=auth(OWNER)).status_code == 404
    world.db.expire_all()
    assert world.db.scalars(select(TrailCheckRepo)).all() == []
    assert world.check()["declarations"]
    assert [e.details["op"] for e in actions(world.db, "git_connection.change")] == ["create", "remove"]


# --- service hooks ------------------------------------------------------------------------------------------


def hook(world: World, password: str, body: Any = None) -> Any:
    basic = b64encode(f"tempa:{password}".encode()).decode()
    url = f"{CHECKS}/webhook/devleaps"
    return world.client.post(url, json=body or {}, headers={"Authorization": f"Basic {basic}"})


def test_a_service_hook_only_makes_the_next_look_come_sooner(world: World) -> None:
    secret = "hook-" + "s" * 30
    stored = world.client.put(
        "/v1/tenant/secrets/webhook_secret", json={"value": secret}, headers=auth(OWNER)
    )
    assert stored.status_code in (200, 201)
    world.look()
    waits = world.connection().next_attempt_at
    assert waits is not None
    assert hook(world, "wrong").status_code == 401
    assert world.connection().next_attempt_at == waits
    lie = {"eventType": "git.pullrequest.merged", "resource": {"pullRequestId": 7, "status": "completed"}}
    for _ in range(2):  # repeated, and about something that did not happen
        assert hook(world, secret, lie).status_code == 202
    due = world.connection().next_attempt_at
    assert due is not None
    assert due < waits
    assert world.db.scalars(select(TrailCheckPull)).all() == []
    world.db.execute(update(GitConnection).values(failures=3, next_attempt_at=waits))
    world.db.commit()
    hook(world, secret, lie)
    assert world.connection().next_attempt_at == waits  # a pause after a failure stays


# --- retention, MCP -----------------------------------------------------------------------------------------


def test_checks_and_declarations_go_with_the_retention_of_pull_request_trails(world: World) -> None:
    world.azure.push(7, sha("a"))
    world.look()
    world.declare(sha("a"))
    decision_trail.purge_everywhere(world.settings, world.now + timedelta(days=300))
    world.db.expire_all()
    assert world.db.scalars(select(TrailCheckPull)).all()
    decision_trail.purge_everywhere(world.settings, world.now + timedelta(days=366))
    world.db.expire_all()
    for table in (TrailCheckPull, TrailCheckResult, TrailDeclaration):
        assert world.db.scalars(select(table)).all() == []
    entry = actions(world.db, "decision_trail.purge")[-1]
    assert (entry.details["checks"], entry.details["declarations"]) == (1, 1)


def test_the_mcp_tools_read_the_check_and_none_declares(world: World) -> None:
    world.azure.push(7, sha("a"))
    world.look()
    ok, listed = call(world.client, AUDITOR, "list_trail_checks")
    assert ok, listed
    ok, found = call(world.client, AUDITOR, "get_trail_check", check=listed["checks"][0]["id"])
    assert ok, found
    assert found["commits"][0]["outcome"] == "arriving"
