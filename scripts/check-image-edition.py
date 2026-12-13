"""Check what a tempa-api image reports as its edition (TEMPA-326, docs/releases.md "Images").

Runs inside the image, with the image's own Python and tempa-api, without a database or a licence:

    docker run --rm -i <image> python - community < scripts/check-image-edition.py

It creates the app as uvicorn does, prints what `/.well-known/tempa.json` reports (edition, modules,
features, licence) and the modules the image has installed with their state under the licence, and fails
when that is not what the edition promises:

- community: no module installed, edition `community`, no active module and no features;
- enterprise: the enterprise modules installed (`evidence`), each `inactive` without a licence, so the
  edition is still `community` and none of them is active;
- cloud: edition `cloud`, the `cloud` module and the enterprise modules active (the cloud module licenses
  them).
"""

import json
import sys
from datetime import UTC, datetime
from typing import Any

from tempa_api.config import get_settings
from tempa_api.main import create_app
from tempa_api.modules.loader import discover, installed
from tempa_api.routes.discovery import discovery

# The enterprise images' modules: TEMPA_MODULES of the enterprise build in .github/workflows/release.yml.
ENTERPRISE_MODULES = ["evidence"]
EDITIONS = ("community", "enterprise", "cloud")


def report() -> dict[str, Any]:
    """What the image reports: discovery's edition fields, and each installed module's licence state."""
    create_app()
    found = discovery(get_settings())
    active = installed()
    loaded = {m.id for m in active.modules}
    now = datetime.now(UTC)
    states = {m.id: active.licensing.state(m.id, now) if m.id in loaded else "inactive" for m in discover()}
    return {
        "edition": found["edition"],
        "modules": found["modules"],
        "features": found["features"],
        "licence": found["licence"],
        "installed": states,
    }


def problems(expected: str, seen: dict[str, Any]) -> list[str]:
    """Where the report differs from what the edition promises; empty when it matches."""
    active = [m["id"] for m in seen["modules"]]
    installed_ids = sorted(seen["installed"])
    found: list[str] = []
    if expected == "community":
        if installed_ids:
            found.append(f"community image has modules installed: {installed_ids}")
        if seen["edition"] != "community" or active or seen["features"]:
            found.append("community image does not report edition community without modules and features")
    elif expected == "enterprise":
        if installed_ids != sorted(ENTERPRISE_MODULES):
            found.append(f"enterprise image has {installed_ids} installed, not {ENTERPRISE_MODULES}")
        for module_id in ENTERPRISE_MODULES:
            if seen["installed"].get(module_id) != "inactive":
                found.append(f"{module_id} is not inactive without a licence")
        if seen["edition"] != "community" or active:
            found.append("enterprise image without a licence reports active modules or a higher edition")
    else:
        if seen["edition"] != "cloud":
            found.append(f"cloud image reports edition {seen['edition']}")
        for module_id in ["cloud", *ENTERPRISE_MODULES]:
            if module_id not in active:
                found.append(f"cloud image does not run {module_id}")
    return found


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[1] not in EDITIONS:
        print(f"usage: check-image-edition.py {{{'|'.join(EDITIONS)}}}", file=sys.stderr)
        return 2
    seen = report()
    print(json.dumps(seen, indent=2, sort_keys=True))
    found = problems(argv[1], seen)
    for problem in found:
        print(f"::error title=Image edition::{problem}")
    if not found:
        print(f"the {argv[1]} image reports what it should")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
