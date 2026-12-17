"""Coverage per harness (TEMPA-139): what each harness enforces of a profile, from the capability matrices."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from tempa_api.coverage import HARNESSES_FILE, load_matrices, profile_coverage
from tempa_api.schema.profile import Profile

NOW = datetime(2026, 11, 1, 12, tzinfo=UTC)


def why(mode: str = "extendable") -> dict[str, str]:
    return {"node": "devleaps", "mode": mode, "version": "v1"}


def asset(name: str, mode: str = "extendable") -> dict[str, Any]:
    return {"name": name, "content": "x", "content_hash": "h", "why": why(mode)}


def profile(**overrides: Any) -> Profile:
    body: dict[str, Any] = {
        "version": "v1",
        "issued_at": NOW,
        "expires_at": NOW + timedelta(days=1),
        "tenant": {"id": "devleaps", "name": "Devleaps"},
        "node": {"id": "team", "path": "devleaps.team", "kind": "team"},
        "standards": [asset("security-basics", "locked"), asset("python")],
        "skills": [asset("tdd")],
        "commands": [asset("review")],
        "agents": [asset("reviewer")],
        "policies": {"bundles": [{"name": "universal", "why": why("locked")}], "default_decision": "ask"},
        "mcp": [{"name": "company-docs", "url": "https://mcp", "why": why()}],
        "permissions": {"allow": [], "ask": [], "deny": ["Bash(rm -rf:*)"]},
        "settings": {"sync_interval": {"value": 300, "why": why()}},
        "telemetry": {"enabled": True, "log_prompts": False, "log_tool_details": False},
        "offline": {"allow_tools": ["Read"], "default_decision": "ask"},
    }
    body.update(overrides)
    return Profile.model_validate(body)


def item(coverage: dict[str, Any], section: str, name: str) -> dict[str, Any]:
    found = [i for i in coverage["items"] if i["section"] == section and i["name"] == name]
    assert len(found) == 1, coverage["items"]
    return found[0]


def test_matrices_come_from_the_client_file() -> None:
    raw = json.loads(HARNESSES_FILE.read_text())
    matrices = load_matrices()
    assert [h.id for h in matrices.harnesses] == [h["id"] for h in raw["harnesses"]]
    assert {h.id for h in matrices.harnesses} == {
        "claude-code",
        "codex",
        "gemini-cli",
        "copilot",
        "antigravity",
    }
    for harness in matrices.harnesses:
        assert set(harness.capabilities) == set(matrices.capabilities)
        for support in harness.capabilities.values():
            assert (support.rule is not None) == (support.level == "degraded")
            if support.rule:
                assert support.rule in matrices.degrade_rules


def test_claude_code_enforces_everything() -> None:
    coverage = profile_coverage(profile())
    assert coverage["summary"]["claude-code"] == {
        "enforced": len(coverage["items"]),
        "degraded": 0,
        "advisory": 0,
    }


def test_every_item_maps_to_its_capabilities() -> None:
    coverage = profile_coverage(profile())
    caps = {(i["section"], i["name"]): i["capabilities"] for i in coverage["items"]}
    assert caps == {
        ("standards", "security-basics"): ["standards", "lock_down"],
        ("standards", "python"): ["standards"],
        ("skills", "tdd"): ["skills"],
        ("commands", "review"): ["commands"],
        ("agents", "reviewer"): ["subagents"],
        ("policies", "universal"): ["deny", "ask", "lock_down"],
        ("mcp", "company-docs"): ["mcp_proxy"],
        ("permissions", "deny"): ["deny"],
        ("telemetry", "telemetry"): ["telemetry"],
    }


def test_codex_degrades_ask_standards_and_commands_with_the_rule() -> None:
    coverage = profile_coverage(profile())
    assert item(coverage, "policies", "universal")["harnesses"]["codex"] == {
        "level": "degraded",
        "capability": "ask",
        "rule": "ask-as-deny",
        "how": load_matrices().harness("codex").capabilities["ask"].how,
    }
    assert item(coverage, "standards", "python")["harnesses"]["codex"]["rule"] == "standards-within-size-cap"
    assert item(coverage, "commands", "review")["harnesses"]["codex"]["rule"] == "commands-as-skills"
    assert item(coverage, "skills", "tdd")["harnesses"]["codex"]["level"] == "enforced"
    assert item(coverage, "telemetry", "telemetry")["harnesses"]["codex"]["rule"] == "telemetry-without-cost"
    assert coverage["rules"]["ask-as-deny"].startswith("The hook cannot ask")


def test_gemini_shows_locked_items_as_degraded_by_lock_down_advisory() -> None:
    coverage = profile_coverage(profile())
    locked = item(coverage, "standards", "security-basics")["harnesses"]["gemini-cli"]
    assert locked["level"] == "degraded"
    assert locked["rule"] == "lock-down-advisory"
    assert item(coverage, "standards", "python")["harnesses"]["gemini-cli"]["level"] == "enforced"


def test_copilot_asks_natively_but_decisions_only_come_from_the_hook() -> None:
    coverage = profile_coverage(profile())
    assert item(coverage, "policies", "universal")["harnesses"]["copilot"]["level"] == "enforced"
    assert item(coverage, "telemetry", "telemetry")["harnesses"]["copilot"]["rule"] == "decisions-from-hook"
    # The Copilot CLI has no command files: commands are rendered as skills (TEMPA-162).
    assert item(coverage, "commands", "review")["harnesses"]["copilot"]["rule"] == "commands-as-skills"


def test_a_capability_a_harness_lacks_is_advisory(monkeypatch: Any) -> None:
    matrices = load_matrices().model_copy(deep=True)
    codex = matrices.harness("codex")
    codex.capabilities["skills"] = codex.capabilities["skills"].model_copy(
        update={"level": "none", "how": "not possible"}
    )
    coverage = profile_coverage(profile(), matrices)
    assert item(coverage, "skills", "tdd")["harnesses"]["codex"] == {
        "level": "advisory",
        "capability": "skills",
        "rule": None,
        "how": "not possible",
    }
    assert coverage["summary"]["codex"]["advisory"] == 1


def test_harnesses_carry_their_support_and_fail_mode() -> None:
    harnesses = {h["id"]: h for h in profile_coverage(profile())["harnesses"]}
    assert harnesses["claude-code"]["support"] == "supported"
    assert harnesses["codex"]["support"] == "supported"
    assert harnesses["gemini-cli"]["support"] == "supported"
    assert harnesses["gemini-cli"]["fail_mode"] == "open"
    assert harnesses["copilot"]["fail_mode"] == "open-on-timeout"


def test_the_fail_mode_names_the_harnesses_that_still_fail_open() -> None:
    """TEMPA-294: closed holds only where the harness blocks a hook that does not answer."""
    closed = profile(
        settings={"fail_mode": {"value": "closed", "why": why("locked")}},
        offline={"allow_tools": ["Read"], "default_decision": "deny"},
    )
    assert profile_coverage(closed)["fail_mode"] == {
        "setting": "closed",
        "fails_open": ["codex", "gemini-cli", "copilot"],
    }
    # A profile from before the setting existed is ask.
    assert profile_coverage(profile())["fail_mode"]["setting"] == "ask"


def test_empty_rules_and_disabled_telemetry_add_no_items() -> None:
    coverage = profile_coverage(
        profile(
            permissions={"allow": ["Read"], "ask": [], "deny": []},
            telemetry={"enabled": False, "log_prompts": False, "log_tool_details": False},
        )
    )
    sections = {i["section"] for i in coverage["items"]}
    assert "permissions" not in sections
    assert "telemetry" not in sections
