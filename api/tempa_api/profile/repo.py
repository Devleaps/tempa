"""Git remote normalisation, shared by the resolver and the API (the CLI does the same in TypeScript)."""

import re

from tempa_config.repos import canonical, is_repo

_SCP = re.compile(r"^(?:[\w.-]+@)?(?P<host>[\w.-]+):(?P<path>[^/].*)$")
_URL = re.compile(r"^[a-z][a-z0-9+.-]*://(?:[^@/]+@)?(?P<host>[^/:]+)(?::\d+)?/(?P<path>.+)$")


def normalize_remote(remote: str | None) -> str | None:
    """`git@github.com:Org/Repo.git`, `https://github.com/Org/Repo` → `github.com/org/repo`; Azure DevOps
    remotes → `dev.azure.com/org/project/_git/repo` (`tempa_config.repos.canonical`).

    Returns None for an empty value or something that is not a remote URL.
    """
    if not remote:
        return None
    value = remote.strip()
    match = _URL.match(value) or _SCP.match(value)
    if match is None:
        # Already normalised (host/org/repo, or deeper)?
        if is_repo(value.removesuffix(".git")):
            host, _, path = value.partition("/")
            return canonical(host, path).lower()
        return None
    path = match.group("path").strip("/").removesuffix(".git")
    if not path:
        return None
    return canonical(match.group("host"), path).lower()
