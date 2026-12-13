"""Repo names in a config tree: `host/path`, with the several forms Azure DevOps gives one repo made one.

The API (`tempa_api/profile/repo.py`) and the CLI (`client/src/repo.ts`) normalise a developer's git remote
with the same rules, so a clone matches the node that lists its repo whatever URL it was cloned with.
"""

import re

REPO = r"^[a-z0-9.-]+\.[a-z]{2,}(?:/[A-Za-z0-9_.%-]+){2,8}$"
"""A host with a dot, then two to eight path segments: `github.com/org/name`, `gitlab.com/group/sub/name`,
`dev.azure.com/org/project/_git/name` (`%` for an Azure project name with a space, `My%20Project`)."""

_AZURE_SSH = ("ssh.dev.azure.com", "vs-ssh.visualstudio.com")
_VISUALSTUDIO = ".visualstudio.com"


def canonical(host: str, path: str) -> str:
    """`host/path`, the host lowercased and slashes and `.git` trimmed from the path (its case is kept).

    Azure DevOps names one repo in several ways; all become `dev.azure.com/<org>/<project>/_git/<repo>`, the
    form its web pages and HTTPS clone URL show:

    - `git@ssh.dev.azure.com:v3/<org>/<project>/<repo>` (and the older `vs-ssh.visualstudio.com`)
    - `https://<org>.visualstudio.com/[DefaultCollection/]<project>/_git/<repo>`
    - `https://dev.azure.com/<org>/_git/<repo>`, a repo named like its project
    """
    host = host.lower()
    parts = path.strip("/").removesuffix(".git").split("/")
    azure = _azure(host, parts)
    return azure or "/".join([host, *parts])


def repo_key(repo: str) -> str:
    """The key two spellings of one repo share (`host/path`, any case): for duplicate checks."""
    host, _, path = repo.strip().partition("/")
    return canonical(host, path).lower()


def _azure(host: str, parts: list[str]) -> str | None:
    if host in _AZURE_SSH:
        if len(parts) == 4 and parts[0].lower() == "v3":
            return _azure_repo(parts[1], [parts[2], "_git", parts[3]])
        return None
    if host == "dev.azure.com" and parts:
        return _azure_repo(parts[0], parts[1:])
    if host.endswith(_VISUALSTUDIO):
        rest = parts[1:] if parts and parts[0].lower() == "defaultcollection" else parts
        return _azure_repo(host.removesuffix(_VISUALSTUDIO), rest)
    return None


def _azure_repo(org: str, parts: list[str]) -> str | None:
    """`<project>/_git/<repo>` (or `_git/<repo>`, project and repo named alike) under `org`, else None."""
    if len(parts) == 2 and parts[0].lower() == "_git":
        parts = [parts[1], *parts]
    if len(parts) != 3 or parts[1].lower() != "_git" or not org:
        return None
    return "/".join(["dev.azure.com", org, parts[0], "_git", parts[2]])


def is_repo(value: str) -> bool:
    return re.fullmatch(REPO, value, flags=re.I) is not None
