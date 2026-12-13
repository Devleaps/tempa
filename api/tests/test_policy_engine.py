"""Policy engine and POST /v1/decide (TEMPA-012)."""

import statistics
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from policy.server.models import PolicyDecision, PolicyGuidance
from tempa_api.auth.tokens import issue_access_token
from tempa_api.config import Settings
from tempa_api.db.models import ConfigVersion, Device, User
from tempa_api.policy_engine import _combine, _Outcome, decide
from tempa_api.schema.event import TempaEvent
from tempa_api.schema.profile import Profile
from tempa_config.loader import content_hash
from tempa_config.model import BundleDef
from tests.auth_helpers import auth, entra_token

BUNDLE_DIR = Path(__file__).parents[1] / "policy" / "bundles"
NOW = datetime(2026, 10, 17, tzinfo=UTC)


def bundle(name: str) -> BundleDef:
    files = {
        p.relative_to(BUNDLE_DIR / name).as_posix(): p.read_text()
        for p in (BUNDLE_DIR / name).rglob("*.rego")
    }
    return BundleDef(name=name, files=files, content_hash=content_hash("", files))


BUNDLES = {n: bundle(n) for n in ("universal", "python_uv", "python_pip", "helpers")}


def profile(bundles: list[str], default: str = "ask", mcp: list[dict[str, Any]] | None = None) -> Profile:
    why = {"node": "devleaps", "mode": "locked", "version": "v1"}
    return Profile.model_validate(
        {
            "version": "v1",
            "issued_at": NOW,
            "expires_at": NOW + timedelta(days=1),
            "tenant": {"id": "devleaps", "name": "Devleaps"},
            "node": {"id": "team", "path": "devleaps.team", "kind": "team"},
            "standards": [],
            "skills": [],
            "commands": [],
            "agents": [],
            "policies": {
                "bundles": [{"name": b, "why": why} for b in bundles],
                "default_decision": default,
                "allow_external_mcp": False,
            },
            "mcp": [{"url": "https://mcp", "why": why, **m} for m in (mcp or [])],
            "permissions": {"allow": [], "ask": [], "deny": []},
            "settings": {},
            "telemetry": {"enabled": True, "log_prompts": False, "log_tool_details": False},
            "offline": {"allow_tools": ["Read"], "default_decision": "ask"},
        }
    )


def event(tool: str, tool_input: dict[str, Any], type_: str = "tool.pre", response: Any = None) -> TempaEvent:
    return TempaEvent.model_validate(
        {
            "type": type_,
            "harness": "claude-code",
            "harness_version": "2.1.0",
            "session_id": "s1",
            "cwd": "/workspace",
            "repo": "github.com/devleaps/shop",
            "tool": {"name": tool, "input": tool_input, "response": response},
        }
    )


def bash(command: str, bundles: list[str] | None = None, default: str = "ask"):  # type: ignore[no-untyped-def]
    return decide(event("Bash", {"command": command}), profile(bundles or ["universal"], default), BUNDLES)


# --- decisions from the ported bundles ---------------------------------------------------------------------


def test_allowed_command() -> None:
    d = bash("git status")
    assert (d.decision, d.policy_ids, d.bundle_version) == ("allow", ["universal"], "v1")


def test_denied_command_with_reason() -> None:
    d = bash("git push --force origin main")
    assert d.decision == "deny"
    assert d.reason and "force" in d.reason.lower()
    assert d.policy_ids == ["universal"]


@pytest.mark.parametrize(("default", "expected"), [("ask", "ask"), ("allow", "allow"), ("deny", "deny")])
def test_no_match_falls_back_to_default_decision(default: str, expected: str) -> None:
    d = bash("frobnicate --hard", default=default)
    assert d.decision == expected
    assert d.policy_ids == ["tempa/default-decision"]
    assert d.reason and "default" in d.reason


def test_bundle_specific_deny_is_attributed() -> None:
    d = bash("pip install requests", ["universal", "python_uv"])
    assert d.decision == "deny"
    assert d.policy_ids == ["python_uv"]


def test_strictest_wins_across_chained_commands_and_bundles() -> None:
    d = bash("git status && pip install requests", ["universal", "python_uv"])
    assert d.decision == "deny"
    assert "python_uv" in d.policy_ids


def test_quoted_heredoc_is_denied() -> None:
    assert bash("cat << 'EOF'\nx\nEOF").decision == "deny"


# --- combining ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("decisions", "guidances", "expected"),
    [
        (["allow", "ask", "deny"], [], "deny"),
        (["allow", "ask"], ["g"], "ask"),
        (["allow"], ["g"], "guidance"),
        (["allow"], [], "allow"),
        ([], ["g"], "defer"),
        ([], [], "defer"),
    ],
)
def test_combine_strictest_wins(decisions: list[str], guidances: list[str], expected: str) -> None:
    outcome = _Outcome(
        [PolicyDecision(action=a, reason=a) for a in decisions],  # type: ignore[arg-type]
        [PolicyGuidance(content=g) for g in guidances],
    )
    assert _combine(outcome)[0] == expected


# --- other tools ----------------------------------------------------------------------------------------


def test_read_only_tools_are_allowed() -> None:
    assert decide(event("Grep", {"pattern": "x"}), profile(["universal"]), BUNDLES).decision == "allow"


def test_edit_without_opinion_is_deferred_to_the_harness() -> None:
    d = decide(event("Edit", {"file_path": "/workspace/a.txt"}), profile(["universal"]), BUNDLES)
    assert (d.decision, d.policy_ids) == ("defer", [])


def test_webfetch_allowlist() -> None:
    docs = decide(event("WebFetch", {"url": "https://docs.anthropic.com/x"}), profile(["universal"]), BUNDLES)
    other = decide(event("WebFetch", {"url": "https://example.org"}), profile(["universal"]), BUNDLES)
    assert (docs.decision, other.decision) == ("allow", "defer")


@pytest.mark.parametrize(
    ("tool", "expected", "words"),
    [
        ("mcp__github__create_issue", "deny", "not part of your Tempa profile"),
        ("mcp__tempa__company-docs__search", "allow", "in your Tempa profile"),
        ("mcp__plugin_tempa_tempa__company-docs__search", "allow", "in your Tempa profile"),
        ("mcp__plugin_other_tempa__company-docs__search", "deny", "not part of your Tempa profile"),
        ("mcp__tempa__company-docs__delete", "deny", "not on the allowlist"),
        ("mcp__tempa__crm__search", "deny", "not in your profile"),
        ("mcp__tempa__x", "deny", "does not name"),
        ("mcp__tempa__work_item", "allow", "Tempa's own tool"),
        ("mcp__tempa__work_step", "allow", "Tempa's own tool"),
    ],
)
def test_mcp_allowlist(tool: str, expected: str, words: str) -> None:
    p = profile(["universal"], mcp=[{"name": "company-docs", "tools": ["search", "fetch"]}])
    d = decide(event(tool, {}), p, BUNDLES)
    assert d.decision == expected
    assert d.reason and words in d.reason
    assert d.policy_ids == ["tempa/mcp-allowlist"]


def test_allow_external_mcp_defers_other_servers() -> None:
    p = profile(["universal"], mcp=[{"name": "company-docs", "tools": ["search"]}])
    p.policies.allow_external_mcp = True
    other = decide(event("mcp__github__create_issue", {}), p, BUNDLES)
    proxied = decide(event("mcp__tempa__company-docs__delete", {}), p, BUNDLES)
    assert (other.decision, other.policy_ids) == ("defer", [])
    assert (proxied.decision, proxied.policy_ids) == ("deny", ["tempa/mcp-allowlist"])


def test_guidance_after_a_python_edit() -> None:
    lines = [
        "+# set x",
        "+x = 1",
        "+# set y",
        "+y = 2",
        "+# set z",
        "+z = 3",
        "+# return",
        "+print(x + y + z)",
    ]
    response = {
        "structuredPatch": [{"oldStart": 1, "oldLines": 0, "newStart": 1, "newLines": 8, "lines": lines}]
    }
    d = decide(
        event("Edit", {"file_path": "/workspace/app.py"}, "tool.post", response),
        profile(["universal"]),
        BUNDLES,
    )
    assert d.decision == "guidance"
    assert d.guidance
    assert d.policy_ids == ["universal"]


def test_prompt_events_are_deferred() -> None:
    e = TempaEvent.model_validate(
        {
            "type": "prompt.submit",
            "harness": "claude-code",
            "harness_version": "2",
            "session_id": "s",
            "cwd": "/w",
        }
    )
    assert decide(e, profile(["universal"]), BUNDLES).decision == "defer"


# --- latency ------------------------------------------------------------------------------------------------


TYPICAL = [
    "git status",
    "git diff --stat",
    "git log --oneline -5",
    "ls -la",
    "uv run pytest -q",
    "uv run ruff check .",
    "pnpm test",
    "git push --force",
    "rm -rf build",
    "cat README.md | grep tempa",
    "cd api && uv run mypy tempa_api",
    "frobnicate",
]


def test_p95_under_50ms() -> None:
    p = profile(["universal", "python_uv"])
    bash("git status", ["universal", "python_uv"])  # compile once
    timings = []
    for _ in range(10):
        for command in TYPICAL:
            started = time.perf_counter()
            decide(event("Bash", {"command": command}), p, BUNDLES)
            timings.append((time.perf_counter() - started) * 1000)
    p95 = statistics.quantiles(timings, n=20)[18]
    assert p95 < 50, f"p95 {p95:.1f} ms"


# --- POST /v1/decide ---------------------------------------------------------------------------------------


@pytest.fixture
def device(client: TestClient, settings: Settings, db: Session, published: ConfigVersion) -> str:
    settings.token_secret = "test-token-secret-0123456789abcdef-xyz"
    # A developer of both teams, so each repo gets its own team's profile (TEMPA-215).
    me = client.get(
        "/v1/me", headers=auth(entra_token("dev@example.com", ["grp-platform", "grp-data"]))
    ).json()
    user = db.get(User, uuid.UUID(me["user_id"]))
    assert user is not None
    d = Device(user_id=user.id, login_provider="entra")  # Entra-group roles need an Entra login (TEMPA-212)
    db.add(d)
    db.commit()
    return issue_access_token(settings, user_id=user.id, device_id=d.id, tenant_id="devleaps")


def post(
    client: TestClient, token: str, command: str, repo: str = "github.com/devleaps/shop"
) -> dict[str, Any]:
    body = event("Bash", {"command": command}).model_dump(mode="json") | {"repo": repo}
    response = client.post("/v1/decide", json=body, headers=auth(token))
    assert response.status_code == 200, response.text
    assert response.headers["Server-Timing"].startswith("decide;dur=")
    return response.json()


def test_decide_uses_the_profile_of_the_events_repo(client: TestClient, device: str) -> None:
    # The fixture config: team-platform (shop) has universal + python_uv, team-data only universal.
    assert post(client, device, "pip install x") == {
        "decision": "deny",
        "reason": "Use uv instead of pip",
        "guidance": None,
        "policy_ids": ["python_uv"],
        "bundle_version": "fixture1",
    }
    assert post(client, device, "pip install x", repo="github.com/devleaps/analytics")["decision"] == "ask"
    assert post(client, device, "git push --force")["reason"] == "Force push is not allowed"
    assert post(client, device, "git status")["decision"] == "allow"


def test_decide_needs_auth_and_a_valid_event(client: TestClient, device: str) -> None:
    body = event("Bash", {"command": "ls"}).model_dump(mode="json")
    assert client.post("/v1/decide", json=body).status_code == 401
    assert client.post("/v1/decide", json={"type": "nope"}, headers=auth(device)).status_code == 422
