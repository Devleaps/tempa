"""Switching a tenant's source of truth (TEMPA-090): pure helpers for the routes in `routes/source_switch.py`.

- Where Tempa reads and writes a tenant's config repo with the system git (`git_client`): a `git` source's own
  URL and path, or for a `github` source `https://github.com/<repo>.git` at the root, read and pushed with the
  source's token or a GitHub App installation token.
- Which branch an export pushes: never the config branch or the repo's default branch; a new branch under
  `tempa/` by default, so the change reaches the config branch through a pull request.
- The page where a person opens that pull request (`compare_url`) on GitHub, GitLab, Bitbucket and Azure
  DevOps; None for a host Tempa does not know.
"""

import re
from datetime import datetime
from urllib.parse import quote

from tempa_api.services import git_url
from tempa_api.services.git_url import GitUrl
from tempa_api.services.tenant_settings import AnySourceSettings, ConfigSourceSettings, GitSourceSettings

BRANCH_PREFIX = "tempa/"
_BRANCH = re.compile(r"^(?!/)(?!.*(?:\.\.|//|@\{|\.lock(?:/|$)))[A-Za-z0-9._/-]{1,200}(?<![/.])$")


class SwitchError(Exception):
    """A switch, import or export that cannot be done: answered `{"detail", ...extra}` with its status."""

    def __init__(self, status: int, message: str, **extra: object) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.extra = extra


def repo_url(source: AnySourceSettings) -> str:
    """The URL git reads and pushes: the `git` source's own, or GitHub's over HTTPS for a `github` one."""
    if isinstance(source, GitSourceSettings):
        return source.url
    return f"https://github.com/{source.repo}.git"


def repo_path(source: AnySourceSettings) -> str:
    """The folder that holds `tenant.yaml`: a `git` source's `path`; a `github` source's root."""
    return source.path if isinstance(source, GitSourceSettings) else ""


def refuse_overlay(source: AnySourceSettings) -> None:
    if isinstance(source, ConfigSourceSettings) and source.overlay_repo:
        raise SwitchError(
            422,
            "this config source has an overlay repo (a version is the pair): export or import the config "
            "repo and its overlay by hand",
        )


def export_branch(live_ref: str, now: datetime) -> str:
    """The default branch an export pushes: `tempa/export-<yyyymmdd-hhmm>-<live ref>`."""
    ref = re.sub(r"[^A-Za-z0-9-]", "", live_ref)[:12] or "live"
    return f"{BRANCH_PREFIX}export-{now:%Y%m%d-%H%M}-{ref}"


def check_branch(branch: str, *, config_branch: str, default_branch: str | None) -> str:
    """A branch Tempa may push to: a valid name, never the source's config branch nor the repo's default
    branch (a change reaches those through a pull request)."""
    name = branch.strip()
    if not _BRANCH.match(name) or name.startswith("-"):
        raise SwitchError(422, f"{branch!r} is not a branch name Tempa pushes to")
    if name in (config_branch, default_branch):
        raise SwitchError(
            422,
            f"Tempa never pushes to {name}, the config or default branch: push a new branch and open a pull "
            "request",
        )
    return name


def _web_base(url: GitUrl) -> tuple[str, str] | None:
    """(host, repository path without .git) for a URL whose host serves a web UI at https://host/path."""
    if not url.host:
        return None
    path = url.path.strip("/").removesuffix(".git")
    return url.host, path


def compare_url(source: AnySourceSettings, branch: str, base: str) -> str | None:
    """Where a person opens a pull request from `branch` into `base`, on the hosts Tempa knows; None
    otherwise (a self-hosted server: open it there)."""
    try:
        url = git_url.parse(repo_url(source))
    except git_url.GitUrlError:
        return None
    found = _web_base(url)
    if found is None:
        return None
    host, path = found
    head, into = quote(branch, safe="/"), quote(base, safe="/")
    if host == "github.com":
        return f"https://github.com/{path}/compare/{into}...{head}?expand=1"
    if host == "gitlab.com":
        return (
            f"https://gitlab.com/{path}/-/merge_requests/new?merge_request%5Bsource_branch%5D={head}"
            f"&merge_request%5Btarget_branch%5D={into}"
        )
    if host == "bitbucket.org":
        return f"https://bitbucket.org/{path}/pull-requests/new?source={head}&dest={into}"
    if host in ("ssh.dev.azure.com", "dev.azure.com"):
        parts = path.removeprefix("v3/").split("/")
        if host == "dev.azure.com" and len(parts) == 4 and parts[2] == "_git":
            parts = [parts[0], parts[1], parts[3]]
        if len(parts) == 3:
            org, project, repo = parts
            return (
                f"https://dev.azure.com/{org}/{project}/_git/{repo}/pullrequestcreate"
                f"?sourceRef={head}&targetRef={into}"
            )
    return None
