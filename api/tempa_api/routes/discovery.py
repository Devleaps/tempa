from typing import Any

from fastapi import APIRouter

from tempa_api.config import SettingsDep
from tempa_api.modules.loader import installed
from tempa_api.tenancy import mode

router = APIRouter(tags=["discovery"])

API_VERSION = "v1"


@router.get("/.well-known/tempa.json")
def discovery(settings: SettingsDep) -> dict[str, Any]:
    """Everything a client needs, found from one base URL."""
    base = settings.public_url.rstrip("/")
    api = f"{base}/{API_VERSION}"
    return {
        "issuer": base,
        "api_version": API_VERSION,
        "server_version": settings.version,
        "api_url": api,
        "web_url": settings.web_url.rstrip("/"),
        # One tenant or many (TEMPA-322, docs/operations/dedicated.md); `dedicated` is the older name of
        # `single` (TEMPA-059), kept for clients that read it.
        "mode": mode(settings),
        "dedicated": mode(settings) == "single",
        "mcp_url": f"{base}/mcp",
        "otel_endpoint": settings.otel_endpoint.rstrip("/"),
        "device_authorization_endpoint": f"{api}/device/code",
        "token_endpoint": f"{api}/device/token",
        "signing_keys": [
            {"key_id": k.key_id, "alg": "Ed25519", "public_key": k.public_key}
            for k in settings.published_keys()
        ],
        # A new key vouched for by the previous one (TEMPA-237): the CLI pins keys at login and takes another
        # only with an endorsement signed by a pinned key.
        "key_endorsements": [e.model_dump() for e in settings.signing_key_endorsements],
        # The installation's CLI policy (TEMPA-114, docs/cli-versions.md); a tenant's own minimum comes in
        # the X-Tempa-Cli-Update header of its profile and heartbeat responses.
        "cli": {
            "latest_version": settings.latest_cli_version,
            "min_version": settings.min_cli_version,
            "package": "@devleaps/tempa",
        },
        # The edition (community, enterprise, cloud), the active modules with their versions and the features
        # they add (TEMPA-320, docs/modules.md): clients show only what this installation has.
        **installed().edition_json(settings.version),
    }
