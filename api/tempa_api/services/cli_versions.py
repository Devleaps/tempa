"""The CLI version compatibility policy (TEMPA-114, docs/cli-versions.md). Pure: no I/O.

Every version from the minimum up is supported. The minimum is the higher of the installation's
(`TEMPA_MIN_CLI_VERSION`) and the tenant's (`min_cli_version` in its platform settings): a tenant can require
a newer CLI, never an older one than the installation supports. Below the minimum a CLI is `unsupported`,
below the latest release `outdated`. The API never refuses a request for its CLI version: a hook keeps
working and fails safe as before, the CLI only shows a notice (`X-Tempa-Cli-Update` on its responses).
"""

import re
from typing import Literal

CLI_VERSION_HEADER = "X-Tempa-Cli-Version"
"""Sent by the CLI on every request: its own version."""
CLI_UPDATE_HEADER = "X-Tempa-Cli-Update"
"""Sent back when the CLI should update: `outdated; latest=X` or `unsupported; minimum=Y; latest=X`."""

CliStatus = Literal["current", "outdated", "unsupported", "unknown"]

SEMVER = re.compile(r"^\d{1,4}\.\d{1,4}\.\d{1,4}$")
"""A release version as the policy names it: `major.minor.patch`, no pre-release or build part."""

_LEADING = re.compile(r"^v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})(?:[-+][0-9A-Za-z.+-]{0,64})?$")


def parse(value: str | None) -> tuple[int, int, int] | None:
    """`0.2.1`, `v0.2.1` or `0.2.1-rc.1` as numbers (a pre-release counts as its release); None when it is
    not a version (`0.0.0-dev` is one: a development build)."""
    match = _LEADING.match((value or "").strip())
    if match is None:
        return None
    major, minor, patch = match.groups()
    return int(major), int(minor), int(patch)


def check_release(value: str) -> str:
    """A setting's version: `major.minor.patch` exactly."""
    if not SEMVER.match(value):
        raise ValueError(f"not a release version (major.minor.patch, like 0.2.0): {value!r}")
    return value


def effective_minimum(installation: str | None, tenant: str | None) -> str | None:
    """The higher of the two minimums; None when neither is set (every version is supported)."""
    set_ = [v for v in (installation, tenant) if parse(v) is not None]
    if not set_:
        return None
    return max(set_, key=lambda v: parse(v) or (0, 0, 0))


def is_development(version: str | None) -> bool:
    """A build from a checkout (`0.0.0-dev`): never nagged to update."""
    return (version or "").strip().startswith("0.0.0")


def status(cli: str | None, minimum: str | None, latest: str | None) -> CliStatus:
    """Where `cli` stands: unknown (no version, or a development build), unsupported (below the minimum),
    outdated (below the latest release) or current."""
    mine = parse(cli)
    if mine is None or is_development(cli):
        return "unknown"
    low = parse(minimum)
    if low is not None and mine < low:
        return "unsupported"
    newest = parse(latest)
    if newest is not None and mine < newest:
        return "outdated"
    return "current"


def update_header(cli: str | None, minimum: str | None, latest: str | None) -> str | None:
    """The `X-Tempa-Cli-Update` value for `cli`, or None when it needs nothing."""
    match status(cli, minimum, latest):
        case "unsupported":
            return f"unsupported; minimum={minimum}; latest={latest}"
        case "outdated":
            return f"outdated; latest={latest}"
        case _:
            return None
