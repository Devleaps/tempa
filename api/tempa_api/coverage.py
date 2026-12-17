"""Coverage per harness (TEMPA-139): how each coding harness carries every item of an effective profile.

The capability matrices live in the CLI (client/src/harness/matrices.ts, docs/harnesses.md); a client test
writes them to harnesses.json next to this module and fails when the committed copy differs. An item's
coverage on a harness is its weakest capability: `enforced` (native), `degraded` (with the named degrade
rule) or `advisory` (the harness cannot do it). Pure apart from reading that file once.
"""

from collections.abc import Iterator
from functools import cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from tempa_api.schema.profile import Profile

HARNESSES_FILE = Path(__file__).with_name("harnesses.json")

Coverage = Literal["enforced", "degraded", "advisory"]
COVERAGE: dict[str, Coverage] = {"native": "enforced", "degraded": "degraded", "none": "advisory"}
COVERAGE_LEVELS: tuple[Coverage, ...] = ("enforced", "degraded", "advisory")

# What each asset section needs from a harness; policies and permission rules deny and ask.
ASSET_CAPABILITIES = {
    "standards": "standards",
    "skills": "skills",
    "commands": "commands",
    "agents": "subagents",
}


class Support(BaseModel):
    level: Literal["native", "degraded", "none"]
    how: str
    rule: str | None = None


class HarnessMatrix(BaseModel):
    id: str
    name: str
    support: Literal["supported", "planned"]
    epic: str
    fail_mode: Literal["closed", "open", "open-on-timeout"]
    capabilities: dict[str, Support]


class DegradeRule(BaseModel):
    capability: str
    summary: str


class Matrices(BaseModel):
    capabilities: list[str]
    harnesses: list[HarnessMatrix]
    degrade_rules: dict[str, DegradeRule]

    def harness(self, harness_id: str) -> HarnessMatrix:
        return next(h for h in self.harnesses if h.id == harness_id)


@cache
def load_matrices() -> Matrices:
    return Matrices.model_validate_json(HARNESSES_FILE.read_text(encoding="utf-8"))


def _items(profile: Profile) -> Iterator[tuple[str, str, str | None, list[str]]]:
    """(section, name, mode, capabilities) for every item a harness has to carry."""
    for section, capability in ASSET_CAPABILITIES.items():
        for asset in getattr(profile, section):
            yield section, asset.name, asset.why.mode, [capability]
    for bundle in profile.policies.bundles:
        yield "policies", bundle.name, bundle.why.mode, ["deny", "ask"]
    for endpoint in profile.mcp:
        yield "mcp", endpoint.name, endpoint.why.mode, ["mcp_proxy"]
    for rule in ("deny", "ask"):
        if getattr(profile.permissions, rule):
            yield "permissions", rule, None, [rule]
    if profile.telemetry.enabled:
        yield "telemetry", "telemetry", None, ["telemetry"]


def _weakest(capabilities: list[str], harness: HarnessMatrix) -> dict[str, Any]:
    rank = {level: i for i, level in enumerate(COVERAGE_LEVELS)}
    weakest = max(capabilities, key=lambda c: rank[COVERAGE[harness.capabilities[c].level]])
    support = harness.capabilities[weakest]
    return {"level": COVERAGE[support.level], "capability": weakest, "rule": support.rule, "how": support.how}


def fail_mode_coverage(profile: Profile, matrices: Matrices) -> dict[str, Any]:
    """The profile's `fail_mode` (TEMPA-294) and the harnesses where `closed` does not hold: the ones that run
    a tool call when the hook process itself does not answer (a crash, or a timeout before Tempa's own
    deadline), whatever Tempa wants."""
    setting = profile.settings.get("fail_mode")
    return {
        "setting": setting.value if setting else "ask",
        "fails_open": [h.id for h in matrices.harnesses if h.fail_mode != "closed"],
    }


GUARDRAIL_CAPABILITIES = ("deny", "ask", "lock_down")
"""What a guardrail needs from a harness: a policy denies or asks, and a locked bundle needs the lock."""


def guardrail_coverage(matrices: Matrices | None = None) -> list[dict[str, Any]]:
    """Per harness how it carries a deny, an ask and a lock (enforced, degraded with the rule, or advisory),
    and what it does when the hook process does not answer (`fail_mode`). The same for every profile, so the
    Guardrails page shows it once."""
    matrices = matrices or load_matrices()
    return [
        {
            "id": h.id,
            "name": h.name,
            "support": h.support,
            "fail_mode": h.fail_mode,
            "capabilities": {
                c: _weakest([c], h) | {"rule_summary": _rule_summary(matrices, h.capabilities[c].rule)}
                for c in GUARDRAIL_CAPABILITIES
            },
        }
        for h in matrices.harnesses
    ]


def _rule_summary(matrices: Matrices, rule: str | None) -> str | None:
    found = matrices.degrade_rules.get(rule) if rule else None
    return found.summary if found else None


def profile_coverage(profile: Profile, matrices: Matrices | None = None) -> dict[str, Any]:
    """Per harness, for every item of the profile: enforced, degraded (with the rule) or advisory; and where
    the profile's fail mode does not hold."""
    matrices = matrices or load_matrices()
    items: list[dict[str, Any]] = []
    summary = {h.id: dict.fromkeys(COVERAGE_LEVELS, 0) for h in matrices.harnesses}
    for section, name, mode, capabilities in _items(profile):
        needs = [*capabilities, "lock_down"] if mode == "locked" else capabilities
        cells = {h.id: _weakest(needs, h) for h in matrices.harnesses}
        for harness_id, cell in cells.items():
            summary[harness_id][cell["level"]] += 1
        items.append({"section": section, "name": name, "capabilities": needs, "harnesses": cells})
    return {
        "harnesses": [
            {"id": h.id, "name": h.name, "support": h.support, "epic": h.epic, "fail_mode": h.fail_mode}
            for h in matrices.harnesses
        ],
        "rules": {rule_id: rule.summary for rule_id, rule in matrices.degrade_rules.items()},
        "items": items,
        "summary": summary,
        "fail_mode": fail_mode_coverage(profile, matrices),
    }
