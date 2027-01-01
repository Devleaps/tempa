"""A Git host as the decision trail check sees it (docs/trail-check.md): its repos, its pull requests
and their commits, whether it requires the check's status, and posting that status.

`GitHost` is the interface; the check knows nothing else of a host. `AzureDevOps` is the first: Azure DevOps
Services (`dev.azure.com`), with a token that may read code and write statuses. Every call goes out from
tempa-api, so an installation that nothing outside can reach works too.

What a host answers is untrusted: only the fields below are read, and a missing one is an error, not a guess.
Errors name a status or what to do, never the token or an answer's body.
"""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Protocol
from urllib.parse import quote

import httpx

from tempa_api.profile import normalize_remote

State = Literal["pending", "passed", "failed", "off"]
PullStatus = Literal["open", "merged", "abandoned"]

STATUS_GENRE = "tempa"
STATUS_NAME = "decision-trail"
MAX_COMMITS = 1000
"""The most commits of one pull request that are looked at; one with more is never fully accounted for."""
MAX_PAGES = 50


class HostError(Exception):
    """The host did not do what was asked; `retry_after` is how long it wants to be left alone (seconds)."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class NotOnHost(HostError):
    """The repo or pull request is not there (any more), or not for this token."""


class NotAllowed(HostError):
    """The token may not do this here; it may elsewhere."""


@dataclass(frozen=True)
class HostRepo:
    id: str
    project: str
    key: str
    """The repo as a developer's remote names it (`normalize_remote`)."""
    default_branch: str | None


@dataclass(frozen=True)
class HostPull:
    repo_id: str
    number: int
    url: str
    base: str | None
    head_sha: str | None
    status: PullStatus
    closed_at: datetime | None = None
    bypassed: bool = False
    """It was completed by someone who used their right to bypass the branch policies."""


@dataclass(frozen=True)
class Head:
    """The commits of a pull request at one moment. `iteration` is the host's number for that moment: a status
    for it never counts for commits that are pushed later."""

    sha: str
    iteration: int
    commits: tuple[str, ...]
    truncated: bool


@dataclass(frozen=True)
class CheckStatus:
    state: State
    description: str
    url: str


class GitHost(Protocol):
    def repos(self) -> list[HostRepo]:
        """Every repo the token can read."""

    def open_pulls(self, repos: Iterable[HostRepo]) -> Iterator[HostPull]: ...

    def pull(self, repo: HostRepo, number: int) -> HostPull: ...

    def head(self, repo: HostRepo, number: int) -> Head | None:
        """The pull request's commits now; None when they changed while they were read."""

    def required(self, repo: HostRepo, branch: str) -> bool:
        """Whether a pull request into `branch` cannot be completed without the check's status."""

    def post(self, repo: HostRepo, number: int, iteration: int, status: CheckStatus) -> None: ...


# --- Azure DevOps Services ----------------------------------------------------------------------------------

AZURE_URL = "https://dev.azure.com"
AZURE_STATES: dict[State, str] = {
    "pending": "pending",
    "passed": "succeeded",
    "failed": "failed",
    "off": "notApplicable",
}
AZURE_PULLS: dict[str, PullStatus] = {"active": "open", "completed": "merged", "abandoned": "abandoned"}
PAGE = 200


def azure_repo_key(organization: str, project: str, name: str) -> str | None:
    path = "/".join(quote(part, safe="") for part in (organization, project, "_git", name))
    return normalize_remote(f"{AZURE_URL}/{path}")


def _need(value: Any, *path: str) -> Any:
    """A field of an answer; an error when it is not there."""
    for name in path:
        value = value.get(name) if isinstance(value, dict) else None
    if value is None:
        raise HostError(f"Azure DevOps answered without {'.'.join(path)}")
    return value


def _wait(response: httpx.Response) -> float | None:
    try:
        return max(0.0, float(response.headers.get("retry-after", "")))
    except ValueError:
        return None


class AzureDevOps:
    def __init__(self, organization: str, token: str, transport: httpx.BaseTransport | None = None) -> None:
        self.organization = organization
        self.client = httpx.Client(
            base_url=f"{AZURE_URL}/{quote(organization, safe='')}",
            auth=("", token),
            timeout=20.0,
            follow_redirects=False,  # a token that is not accepted is sent to a sign-in page
            headers={"Accept": "application/json", "User-Agent": "tempa-trail-check"},
            transport=transport,
        )

    def _send(self, method: str, path: str, params: dict[str, Any], json: Any = None) -> httpx.Response:
        try:
            response = self.client.request(method, path, params={"api-version": "7.1"} | params, json=json)
        except httpx.HTTPError as exc:
            raise HostError(f"Azure DevOps cannot be reached ({type(exc).__name__})") from None
        code = response.status_code
        if code in (203, 302, 401):
            raise HostError(
                "Azure DevOps does not accept the token: it expired, or is for another organisation"
            )
        if code == 403:
            raise NotAllowed(
                "the token may not do this: it needs Code (read) and Code (status), and its owner the "
                "permission Contribute to pull requests"
            )
        if code == 404:
            raise NotOnHost("Azure DevOps does not have this, or not for this token")
        if code == 429:
            raise HostError("Azure DevOps asks to slow down", _wait(response) or 60.0)
        if not 200 <= code < 300:
            raise HostError(f"Azure DevOps answered {code}")
        return response

    def _get(self, path: str, **params: Any) -> tuple[dict[str, Any], httpx.Response]:
        response = self._send("GET", path, params)
        try:
            body = response.json()
        except ValueError:
            raise HostError("Azure DevOps did not answer with JSON") from None
        if not isinstance(body, dict):
            raise HostError("Azure DevOps answered something unexpected")
        return body, response

    def _listed(self, path: str, **params: Any) -> list[dict[str, Any]]:
        """All of a list that pages with a continuation token."""
        found: list[dict[str, Any]] = []
        for _ in range(MAX_PAGES):
            body, response = self._get(path, **params)
            found += _need(body, "value")
            token = response.headers.get("x-ms-continuationtoken")
            if not token:
                return found
            params["continuationToken"] = token
        return found

    def _git(self, repo: HostRepo, number: int | None = None) -> str:
        path = f"/{quote(repo.project, safe='')}/_apis/git/repositories/{quote(repo.id, safe='')}"
        return path if number is None else f"{path}/pullRequests/{number}"

    def repos(self) -> list[HostRepo]:
        out = []
        for one in self._listed("/_apis/git/repositories"):
            project, name = _need(one, "project", "name"), _need(one, "name")
            key = azure_repo_key(self.organization, project, name)
            if key and not one.get("isDisabled"):
                out.append(HostRepo(str(_need(one, "id")), project, key, one.get("defaultBranch")))
        return out

    def _pull(self, one: dict[str, Any]) -> HostPull:
        number = int(_need(one, "pullRequestId"))
        names = (self.organization, _need(one, "repository", "project", "name"), "_git")
        repo = _need(one, "repository", "name")
        path = "/".join(quote(part, safe="") for part in (*names, repo))
        head = (one.get("lastMergeSourceCommit") or {}).get("commitId")
        status = AZURE_PULLS.get(_need(one, "status"))
        if status is None:
            raise HostError("Azure DevOps answered an unknown pull request status")
        closed = one.get("closedDate")
        return HostPull(
            repo_id=str(_need(one, "repository", "id")),
            number=number,
            url=f"{AZURE_URL}/{path}/pullrequest/{number}",
            base=one.get("targetRefName"),
            head_sha=head.lower() if isinstance(head, str) else None,
            status=status,
            closed_at=datetime.fromisoformat(closed) if closed and status != "open" else None,
            bypassed=(one.get("completionOptions") or {}).get("bypassPolicy") is True,
        )

    def open_pulls(self, repos: Iterable[HostRepo]) -> Iterator[HostPull]:
        projects = {repo.id: repo.project for repo in repos}
        for project in sorted(set(projects.values())):
            path = f"/{quote(project, safe='')}/_apis/git/pullrequests"
            for page in range(MAX_PAGES):
                query = {"searchCriteria.status": "active", "$top": PAGE, "$skip": page * PAGE}
                body, _ = self._get(path, **query)
                listed = _need(body, "value")
                yield from (self._pull(one) for one in listed if _need(one, "repository", "id") in projects)
                if len(listed) < PAGE:
                    break

    def pull(self, repo: HostRepo, number: int) -> HostPull:
        return self._pull(self._get(self._git(repo, number))[0])

    def head(self, repo: HostRepo, number: int) -> Head | None:
        path = self._git(repo, number)
        iterations = self._listed(f"{path}/iterations")
        if not iterations:
            return None
        last = max(iterations, key=lambda one: int(_need(one, "id")))
        sha = str(_need(last, "sourceRefCommit", "commitId")).lower()
        commits: list[str] = []
        params: dict[str, Any] = {"$top": 250}
        more = None
        for _ in range(MAX_COMMITS // 250):
            body, response = self._get(f"{path}/commits", **params)
            commits += [str(_need(one, "commitId")).lower() for one in _need(body, "value")]
            more = response.headers.get("x-ms-continuationtoken")
            if not more:
                break
            params["continuationToken"] = more
        if sha not in commits:
            return None  # something was pushed between the two questions
        return Head(sha, int(last["id"]), tuple(commits), truncated=bool(more))

    def required(self, repo: HostRepo, branch: str) -> bool:
        """A status policy names the status in its settings. Microsoft's reference calls those settings
        free-form, so this is best effort: a policy of another shape reads as not required."""
        project = quote(repo.project, safe="")
        query = {"repositoryId": repo.id, "refName": branch}
        for policy in self._listed(f"/{project}/_apis/git/policy/configurations", **query):
            wanted = policy.get("settings")
            if not isinstance(wanted, dict) or policy.get("isDeleted"):
                continue
            named = (wanted.get("statusGenre"), wanted.get("statusName")) == (STATUS_GENRE, STATUS_NAME)
            if named and policy.get("isEnabled") is True and policy.get("isBlocking") is True:
                return True
        return False

    def post(self, repo: HostRepo, number: int, iteration: int, status: CheckStatus) -> None:
        body = {
            "state": AZURE_STATES[status.state],
            "description": status.description,
            "context": {"genre": STATUS_GENRE, "name": STATUS_NAME},
            "targetUrl": status.url,
        }
        self._send("POST", f"{self._git(repo, number)}/iterations/{iteration}/statuses", {}, body)
