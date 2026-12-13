"""The Copilot cloud agent's offline bundle (TEMPA-163), built and signed by the control plane (TEMPA-226).

An opted-in repo commits what the cloud agent's hook needs in `.github/tempa/`. The bundle is a stripped-down
profile with the policies only: nothing personal, no standards, skills, MCP endpoints or permissions, since
the files are readable by everyone who can read the repo. The control plane builds it from the signed profile
and signs it with the profile signing key, so the CLI in the repo can tell when the bundle was edited (for
example to `offline.default_decision: allow`). `kind` keeps a bundle from ever passing as a profile, and the
other way round. Pure: no I/O.
"""

from datetime import datetime
from typing import Any

BUNDLE_KIND = "tempa-cloud-agent-bundle"


class NoPolicyModule(Exception):
    """The profile has no compiled policy module, so the cloud agent would have no policies to run."""


def cloud_agent_bundle(profile: dict[str, Any], cli_version: str, now: datetime) -> dict[str, Any]:
    """The bundle for a signed profile's policies, as the CLI's `CloudAgentBundle` reads it (format 1)."""
    policies = profile["policies"]
    wasm = policies.get("wasm")
    if not wasm:
        raise NoPolicyModule(
            "This repo's profile has no compiled policy module (policies.wasm is null), so the cloud agent "
            "would have no policies to run. Check the config's policies with tempa config validate."
        )
    return {
        "kind": BUNDLE_KIND,
        "format": 1,
        "generated_at": now.isoformat().replace("+00:00", "Z"),
        "cli_version": cli_version,
        "tenant": {"id": profile["tenant"]["id"], "name": profile["tenant"]["name"]},
        "node": profile["node"]["path"],
        "repo": profile.get("repo"),
        "profile_version": profile["version"],
        "policies": {
            "bundles": [b["name"] for b in policies["bundles"]],
            "default_decision": policies["default_decision"],
            "allow_external_mcp": policies.get("allow_external_mcp", True),
            "wasm": wasm,
        },
        "offline": profile["offline"],
    }
