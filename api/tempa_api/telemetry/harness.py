"""Which coding harness an OTLP resource comes from (TEMPA-136). Pure.

Each harness exports its own telemetry under its own `service.name`; ingest stamps the harness id from the
event schema's `Harness` enum as `tempa.harness` on the resource, so the ClickHouse views can split everything
per harness. The tempa CLI's own events (`tempa-cli`) serve every harness from one telemetry token, so they
name their harness per record instead (a `harness` attribute the hook adds) and get no stamp here.

The service names are from the vendors' docs (read 2026-11-01), see docs/telemetry.md#harnesses; the ones
marked unverified there are a guess until each harness's telemetry story checks a real export.
"""

TEMPA_CLI = "tempa-cli"

# service.name → harness. A name starting with one of these keys maps too (claude-code-vscode, …).
SERVICE_HARNESS: dict[str, str] = {
    "claude-code": "claude-code",
    "codex_cli_rs": "codex",
    "codex": "codex",
    "gemini-cli": "gemini-cli",
    "github-copilot": "copilot",
    "copilot": "copilot",
}


def harness_of(service_name: str) -> str | None:
    """The harness id for a resource's service name; None for the tempa CLI and anything unknown."""
    name = service_name.strip().lower()
    if not name or name == TEMPA_CLI:
        return None
    for prefix, harness in SERVICE_HARNESS.items():
        if name == prefix or name.startswith(f"{prefix}-") or name.startswith(f"{prefix}_"):
            return harness
    return None
