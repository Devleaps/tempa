"""Per-tenant settings (TEMPA-052): typed, stored with the tenant, with one owner per key.

A tenant's settings have three owners, each with its own place in the `tenants` row:

- **config** (`tenants.settings`): written by every publish of the tenant's config repo (`sync_tree`): the
  profile TTL, telemetry retention and default node from `tenant.yaml`. Read-only everywhere else.
- **platform** (`tenants.platform_settings`): what the tenant's config repo cannot say about itself: where
  its config comes from (`config_source`) and which source is its truth (`config_mode`, TEMPA-084), the
  Entra directories it claims, MCP endpoint url overrides, bootstrap admins, feature flags, rate limit
  overrides and its telemetry retention within the plan (TEMPA-285, which wins over tenant.yaml's). A
  tenant's `platform_owner` changes them through
  `PATCH /v1/tenant/settings`, except the Entra directories, which only the installation's operator assigns
  (claiming a directory routes its sign-ins into the tenant, so a tenant must not claim one itself), and the
  rate limits (TEMPA-056), which a tenant must not raise itself.
- **plan** (`tenants.plan`, TEMPA-071): the plan id from the plan catalogue, set by an operator or the
  tenant's partner (`services/plans.py`), never through this module.

Precedence for a platform key: the value stored for the tenant wins; when it is unset, the **home tenant**
(`TEMPA_TENANT_ID`) falls back to today's environment variables (`TEMPA_CONFIG_*`,
`TEMPA_MCP_URLS`, `TEMPA_BOOTSTRAP_ADMINS`); any other tenant falls back to the built-in default
(nothing). The installation's own Entra directory (`TEMPA_ENTRA_TENANT_ID`) always belongs to the home tenant,
in addition to stored directories.

Secrets are never settings: a config source names the tenant secret it uses (TEMPA-053), and the store holds
the value. A tenant may sync its config source when it is the home tenant (which may use the installation's
`TEMPA_GITHUB_TOKEN`) or has credentials of its own (TEMPA-079): a `git` source, or a `github` source with a
`git_token`.
"""

import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Literal, get_args

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    StrictBool,
    StrictInt,
    Tag,
    model_validator,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from tempa_api.config import Settings
from tempa_api.db.models import Tenant, TenantSecret
from tempa_api.db.rls import system_context
from tempa_api.modules import loader
from tempa_api.services import cli_versions, git_url
from tempa_api.services.login_policy import LoginPolicy, Refusal, refusal
from tempa_api.tenancy import home_tenant

log = logging.getLogger(__name__)

Source = Literal["tenant", "environment", "default"]
"""Where an effective platform value comes from (see the precedence above)."""

_REPO = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$")
_BRANCH = re.compile(r"^(?!/)(?!.*(?:\.\.|//|@\{))[A-Za-z0-9._/-]{1,200}(?<![/.])$")
_ENDPOINT = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_FLAG = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_DIRECTORY = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _matches(pattern: re.Pattern[str], what: str) -> AfterValidator:
    def check(value: str) -> str:
        if not pattern.match(value):
            raise ValueError(f"not a valid {what}: {value!r}")
        return value

    return AfterValidator(check)


def _lower(value: str) -> str:
    return value.strip().lower()


def _https(value: str) -> str:
    if not re.match(r"^https://[^\s/?#]+[^\s]*$", value):
        raise ValueError(f"must be an https url: {value!r}")
    return value


Repo = Annotated[str, _matches(_REPO, "GitHub repo (owner/name)")]
Branch = Annotated[str, _matches(_BRANCH, "branch name")]
Email = Annotated[str, AfterValidator(_lower), _matches(_EMAIL, "e-mail address")]
Directory = Annotated[str, AfterValidator(_lower), _matches(_DIRECTORY, "Entra directory id")]
EndpointName = Annotated[str, _matches(_ENDPOINT, "MCP endpoint name")]
FlagName = Annotated[str, _matches(_FLAG, "feature flag name")]
HttpsUrl = Annotated[str, AfterValidator(_https)]
CliVersion = Annotated[str, AfterValidator(cli_versions.check_release)]
_KNOWN_HOST = re.compile(
    r"^[^\s#]{1,300} (?:ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(?:256|384|521)|sk-ssh-ed25519@openssh\.com|"
    r"sk-ecdsa-sha2-nistp256@openssh\.com) [A-Za-z0-9+/]{16,4096}={0,3}$"
)
KnownHost = Annotated[
    str, AfterValidator(str.strip), _matches(_KNOWN_HOST, "known_hosts line (host type key)")
]
MAX_KNOWN_HOSTS = 50


def _secret_of(kind: str) -> AfterValidator:
    def check(value: str) -> str:
        if not re.match(rf"^{kind}(?::[a-z0-9][a-z0-9-]{{0,63}})?$", value):
            raise ValueError(f"not a {kind} secret name ({kind} or {kind}:<label>): {value!r}")
        return value

    return AfterValidator(check)


GitTokenName = Annotated[str, _secret_of("git_token")]


def _git_url(value: str) -> str:
    git_url.parse(value)  # GitUrlError is a ValueError: a 422 naming the rule
    return value


def _folder(value: str) -> str:
    folder = value.strip().strip("/")
    if folder and (
        len(folder) > 512 or any(p in ("", ".", "..") for p in folder.split("/")) or "\\" in folder
    ):
        raise ValueError(f"path is a folder in the repo, like config or teams/tempa: {value[:80]!r}")
    return folder


GitUrlStr = Annotated[str, AfterValidator(_git_url)]
Folder = Annotated[str, AfterValidator(_folder)]


class ConfigSourceSettings(BaseModel):
    """A config repo on GitHub, read through GitHub's API (tarball, commit statuses): with the tenant's own
    `git_token` (`credentials`), or for the home tenant the installation's `TEMPA_GITHUB_TOKEN`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["github"] = "github"
    repo: Repo
    branch: Branch = "main"
    overlay_repo: Repo | None = None
    """A repo whose nodes are added to the config repo's (docs/config.md, "Overlay")."""
    overlay_branch: Branch = "main"
    sync_interval_seconds: int = Field(default=300, ge=0, le=86400)
    """Seconds between catch-up checks for a commit no webhook delivered (also at startup); 0 turns it off."""
    credentials: GitTokenName | Literal["github_app"] | None = None
    """The tenant secret (a `git_token`) the GitHub client uses; `github_app`: the tenant's installation of
    the GitHub App (TEMPA-080, installation tokens); None: `git_token` when the tenant has one, else (home
    tenant only) the installation's token."""
    check_fork_pull_requests: StrictBool = False
    """Validate pull requests from forks too (TEMPA-221). Off by default: on a public config repo anyone can
    open one, and each check downloads and validates their tree with the tenant's credentials."""

    @model_validator(mode="after")
    def _overlay_is_another_repo(self) -> "ConfigSourceSettings":
        if self.overlay_repo is not None and self.overlay_repo.lower() == self.repo.lower():
            raise ValueError("overlay_repo must be another repo than repo")
        return self

    @property
    def secret_name(self) -> str:
        return self.credentials or "git_token"

    def repos(self) -> list[str]:
        """The config repo and the overlay (if any), lower-cased: what a webhook push is matched on."""
        return [r.lower() for r in (self.repo, self.overlay_repo) if r]

    def branch_of(self, repo: str) -> str | None:
        """The branch that publishes for `repo` (the config repo or the overlay), None for another repo."""
        if repo.lower() == self.repo.lower():
            return self.branch
        if self.overlay_repo is not None and repo.lower() == self.overlay_repo.lower():
            return self.overlay_branch
        return None


class GitAuth(BaseModel):
    """How Tempa authenticates to a `git` source: a deploy key, an HTTPS token, or nothing (a public repo)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: Literal["ssh_key", "https_token", "none"] = "none"
    secret: str | None = None
    """The tenant secret: a `git_ssh_key` for ssh_key (generate it: POST /v1/tenant/secrets/git_ssh_key/
    generate), a `git_token` for https_token; None for none."""
    username: Annotated[str, _matches(re.compile(r"^[A-Za-z0-9._@+-]{1,64}$"), "user name")] | None = None
    """https_token only: the user name the token is sent with (default `x-access-token`); a GitLab deploy
    token's own user name, `x-token-auth` for a Bitbucket access token."""

    @model_validator(mode="after")
    def _secret_matches(self) -> "GitAuth":
        expected = {"ssh_key": "git_ssh_key", "https_token": "git_token"}.get(self.type)
        if expected is None:
            if self.secret is not None or self.username is not None:
                raise ValueError("auth type none takes no secret or username")
            return self
        if self.secret is None:
            object.__setattr__(self, "secret", expected)
        elif not re.match(rf"^{expected}(?::[a-z0-9][a-z0-9-]{{0,63}})?$", self.secret):
            raise ValueError(
                f"auth type {self.type} takes a {expected} secret ({expected} or {expected}:<label>)"
            )
        if self.username is not None and self.type != "https_token":
            raise ValueError("username is for auth type https_token")
        return self


class GitSourceSettings(BaseModel):
    """A config repo on any Git server (TEMPA-079), read with the system git: GitLab, Bitbucket, Azure DevOps,
    a self-hosted server, or GitHub as plain Git."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["git"]
    url: GitUrlStr
    """https://host/path, ssh://user@host/path or user@host:path (`services/git_url.py` has the rules)."""
    branch: Branch = "main"
    path: Folder = ""
    """The folder in the repo that holds tenant.yaml; '' for the repo's root."""
    auth: GitAuth = GitAuth()
    sync_interval_seconds: int = Field(default=300, ge=0, le=86400)
    """Seconds between polls of the branch head (also at startup); 0 turns polling off (webhook only)."""

    @model_validator(mode="after")
    def _auth_fits_the_url(self) -> "GitSourceSettings":
        parsed = git_url.parse(self.url)
        if parsed.is_ssh and self.auth.type != "ssh_key":
            raise ValueError("an ssh URL needs auth type ssh_key (a deploy key Tempa generates)")
        if parsed.scheme == "https" and self.auth.type == "ssh_key":
            raise ValueError(
                "an https URL takes auth type https_token or none; for a deploy key use the ssh URL"
            )
        return self

    @property
    def host(self) -> str:
        return git_url.parse(self.url).host

    @property
    def secret_name(self) -> str | None:
        return self.auth.secret


def _source_kind(value: Any) -> str:
    if isinstance(value, Mapping):
        return str(value.get("kind") or "github")
    return str(getattr(value, "kind", "github"))


AnySource = Annotated[
    Annotated[ConfigSourceSettings, Tag("github")] | Annotated[GitSourceSettings, Tag("git")],
    Discriminator(_source_kind),
]
"""A tenant's config source: kind `github` (the default when a stored source names no kind) or `git`."""
AnySourceSettings = ConfigSourceSettings | GitSourceSettings


def source_location(source: AnySourceSettings | None) -> dict[str, str] | None:
    """Where a tenant's config lives in Git, for links in tempa-web: the repo, branch and folder, never its
    credentials or sync settings. None: no source (the config is managed in Tempa)."""
    if source is None:
        return None
    if isinstance(source, GitSourceSettings):
        return {"kind": "git", "url": source.url, "branch": source.branch, "path": source.path}
    return {"kind": "github", "repo": source.repo, "branch": source.branch, "path": ""}


class ConfigOwnedSettings(BaseModel):
    """The keys a publish of the tenant's config repo writes into `tenants.settings` (`sync_tree`)."""

    model_config = ConfigDict(extra="ignore")

    profile_ttl_seconds: int | None = None
    retention_days: dict[str, int] | None = None
    default_node: str | None = None


CONFIG_KEYS = frozenset(ConfigOwnedSettings.model_fields)


LimitKey = Literal[
    "decide_per_minute",
    "decide_device_per_minute",
    "profile_per_minute",
    "profile_device_per_minute",
    "heartbeat_per_minute",
    "mcp_per_minute",
    "mcp_session_per_minute",
    "ingest_per_minute",
    "config_upload_per_minute",
    "config_webhook_per_minute",
]
"""The rate limits a tenant's settings can override; the per-address limits have no override."""
LIMIT_KEYS: tuple[str, ...] = get_args(LimitKey)
LimitOverrides = dict[LimitKey, Annotated[StrictInt, Field(ge=0)]]


ConfigMode = Literal["git", "managed"]
"""The tenant's source of truth for its config (TEMPA-084): `git` (the config repo; publishing a draft is
refused, a change is a pull request) or `managed` (Tempa: drafts are published here, the Git sync stops)."""


MAX_APPROVALS = 5
ApprovalCount = Annotated[StrictInt, Field(ge=0, le=MAX_APPROVALS)]
NodeKindName = Literal["tenant", "opco", "dept", "team", "project"]


class PublishApprovals(BaseModel):
    """How many approvals a managed tenant's draft needs before it is published (TEMPA-088): `required` for
    every level, or per kind of the node the draft's changes lie under (`by_kind`, for example 2 at the
    tenant and 1 for a team). Approvers hold `config.approve` at or above that node; nobody approves a draft
    they changed."""

    model_config = ConfigDict(extra="forbid")

    required: ApprovalCount = 1
    by_kind: dict[NodeKindName, ApprovalCount] = Field(default_factory=dict)

    def needed(self, kind: str) -> int:
        counts = {str(k): v for k, v in self.by_kind.items()}
        return counts.get(kind, self.required)


_PREFIX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,40}/$")


class PullRequestSettings(BaseModel):
    """Pull requests from Tempa for a Git tenant (TEMPA-089): off until a platform owner turns them on, after
    giving the source's credentials write access. A draft becomes a branch `<branch_prefix>draft-…` pushed to
    the config repo; never the config branch."""

    model_config = ConfigDict(extra="forbid")

    enabled: StrictBool = False
    branch_prefix: Annotated[str, _matches(_PREFIX, "branch prefix like tempa/")] = "tempa/"


RetentionDays = Annotated[StrictInt, Field(ge=1, le=3650)]


class TelemetryRetention(BaseModel):
    """How long the tenant keeps its telemetry, in days (TEMPA-285, `telemetry.retention`): events (logs and
    spans) and aggregates (metrics). Wins over `retention_days` in tenant.yaml; a value left out comes from
    there, else the installation's default. Never longer than the plan's `telemetry_retention_days`: the
    PATCH refuses that (422), and the plan caps a stored value after a downgrade."""

    model_config = ConfigDict(extra="forbid")

    events_days: RetentionDays | None = None
    aggregates_days: RetentionDays | None = None

    @model_validator(mode="after")
    def _says_something(self) -> "TelemetryRetention":
        if self.events_days is None and self.aggregates_days is None:
            raise ValueError("set events_days, aggregates_days or both; null clears the setting")
        return self


DECISION_TRAIL_RETENTION_DEFAULT = 365
"""Days a decision trail is kept after its last segment when the tenant chose nothing (#678): one ISO 27001 or
SOC 2 audit period, plus the evidence for the next audit."""
DECISION_TRAIL_RETENTION_MIN = 183
"""Six months: the AI Act's floor for the logs of high-risk AI systems (Art. 19, Art. 26(6))."""
DECISION_TRAIL_RETENTION_MAX = 2555
"""Seven years: room for a contract claim (5 years under art. 3:307 BW) and for DORA and NIS2 entities that
set their own period."""
DecisionTrailRetentionDays = Annotated[
    StrictInt, Field(ge=DECISION_TRAIL_RETENTION_MIN, le=DECISION_TRAIL_RETENTION_MAX)
]

UNLINKED_RETENTION_DEFAULT = 30
"""Days the trail of a session that belongs to no pull request is kept after its last part when the tenant
chose nothing: long enough to look into something that went wrong, and no longer."""
UNLINKED_RETENTION_MIN = 7
UNLINKED_RETENTION_MAX = 365
UnlinkedRetentionDays = Annotated[StrictInt, Field(ge=UNLINKED_RETENTION_MIN, le=UNLINKED_RETENTION_MAX)]


def default_config_mode(source: object | None) -> ConfigMode:
    """Unset: `git` when the tenant has a config source, else `managed`."""
    return "git" if source is not None else "managed"


class PlatformSettings(BaseModel):
    """What is stored in `tenants.platform_settings`: every key optional, None (or absent) means unset."""

    model_config = ConfigDict(extra="ignore")

    config_source: AnySource | None = None
    git_known_hosts: list[KnownHost] | None = Field(default=None, max_length=MAX_KNOWN_HOSTS)
    """SSH host keys of the tenant's Git server (`known_hosts` lines), pinned the first time Tempa connects
    (TEMPA-079). A key that changes fails the sync until this is cleared (or set to the new key)."""
    config_mode: ConfigMode | None = None
    """The source of truth (TEMPA-084); unset: `default_config_mode`."""
    entra_tenant_ids: list[Directory] | None = None
    """Entra directories whose sign-ins belong to this tenant (`tempa_api.tenancy`). Operator-assigned."""
    mcp_urls: dict[EndpointName, HttpsUrl] | None = Field(default=None, max_length=50)
    """MCP endpoint name → url, replacing the url the config repo gives that endpoint (per environment)."""
    bootstrap_admins: list[Email] | None = Field(default=None, max_length=50)
    """E-mail addresses that are platform_owner of this tenant before a config with Entra groups is live."""
    feature_flags: dict[FlagName, StrictBool] | None = Field(default=None, max_length=100)
    limits: LimitOverrides | None = None
    """Rate limit overrides (TEMPA-056, `tempa_api.ratelimit`): `<limit>_per_minute` → requests (telemetry
    records for `ingest`) per minute per replica, 0 = no limit; unset limits keep `TEMPA_LIMIT_*`.
    Operator-assigned: a tenant does not raise its own limits."""
    login_policy: LoginPolicy | None = None
    """Allowed logins, session lifetime, device lifetime and MFA (TEMPA-067, `services.login_policy`)."""
    min_cli_version: CliVersion | None = None
    """The oldest CLI the tenant supports (TEMPA-114, `services.cli_versions`); never below the
    installation's `TEMPA_MIN_CLI_VERSION`. Older CLIs keep working and are told to update."""
    publish_approvals: PublishApprovals | None = None
    """Approvals a draft needs before it is published (TEMPA-088); unset: none."""
    config_pull_requests: PullRequestSettings | None = None
    """Drafts of a Git tenant become pull requests on its config repo (TEMPA-089); unset: off."""
    telemetry_retention: TelemetryRetention | None = None
    """How long telemetry is kept (TEMPA-285); unset: tenant.yaml, else the installation's default."""
    decision_trail_retention_days: DecisionTrailRetentionDays | None = None
    """Days a decision trail is kept after its last segment (#678), 183 to 2555; unset: 365."""
    decision_trail_unlinked_retention_days: UnlinkedRetentionDays | None = None
    """Days the trail of a session without a pull request is kept after its last part, 7 to 365; unset: 30."""
    strict_repos: StrictBool | None = None
    """Strict mode for repos no tenant registered (TEMPA-290, `strict_repos_default`); unset: on for a
    partner tenant and its clients, off for any other tenant."""


PLATFORM_KEYS = tuple(PlatformSettings.model_fields)
OPERATOR_KEYS = frozenset({"entra_tenant_ids", "limits"})
"""Platform keys a tenant cannot change itself (no PATCH); the operator assigns them (TEMPA-057/061)."""
EDITABLE_KEYS = tuple(k for k in PLATFORM_KEYS if k not in OPERATOR_KEYS)


class SettingsPatch(BaseModel):
    """`PATCH /v1/tenant/settings`: per key, absent leaves it, null clears it, a value replaces it whole."""

    model_config = ConfigDict(extra="forbid")

    config_source: AnySource | None = None
    git_known_hosts: list[KnownHost] | None = Field(default=None, max_length=MAX_KNOWN_HOSTS)
    """null resets the pinned SSH host keys (after a host key really changed); a list pins those keys."""
    config_mode: ConfigMode | None = None
    """`git` or `managed` (TEMPA-084); null: back to the default (git with a config source, else managed)."""
    mcp_urls: dict[EndpointName, HttpsUrl] | None = Field(default=None, max_length=50)
    bootstrap_admins: list[Email] | None = Field(default=None, max_length=50)
    feature_flags: dict[FlagName, StrictBool] | None = Field(default=None, max_length=100)
    login_policy: LoginPolicy | None = None
    """The whole policy (TEMPA-067); a field left out takes its default. Refused with 409 when it would lock
    out the platform owner who sends it (`login_policy.lockout`)."""
    min_cli_version: CliVersion | None = None
    """`major.minor.patch` (TEMPA-114); null: the installation's minimum."""
    publish_approvals: PublishApprovals | None = None
    """`{required, by_kind}` (TEMPA-088); null: drafts publish without approvals."""
    config_pull_requests: PullRequestSettings | None = None
    """`{enabled, branch_prefix}` (TEMPA-089); null: off."""
    telemetry_retention: TelemetryRetention | None = None
    """`{events_days, aggregates_days}` (TEMPA-285), each at most the plan's `telemetry_retention_days` (422
    when longer); null: back to tenant.yaml, else the installation's default."""
    decision_trail_retention_days: DecisionTrailRetentionDays | None = None
    """Days a decision trail is kept after its last segment (#678): at least 183 (six months), at most 2555
    (seven years), 422 otherwise; null: back to the default of 365."""
    decision_trail_unlinked_retention_days: UnlinkedRetentionDays | None = None
    """Days the trail of a session without a pull request is kept after its last part: 7 to 365, 422
    otherwise; null: back to the default of 30."""
    strict_repos: StrictBool | None = None
    """`true` or `false` (TEMPA-290); null: back to the default (on for a partner tenant and its clients)."""

    @model_validator(mode="before")
    @classmethod
    def _operator_keys(cls, data: Any) -> Any:
        if isinstance(data, Mapping):
            for key in OPERATOR_KEYS & set(data):
                raise ValueError(f"{key} is assigned by the installation's operator, not through this API")
        return data


class OperatorSettingsPatch(BaseModel):
    """`PATCH /v1/operator/tenants/{id}/settings` (TEMPA-057): the operator keys, tri-state like
    `SettingsPatch`. Directories are checked against every other tenant's (`lifecycle.refuse_claimed`)."""

    model_config = ConfigDict(extra="forbid")

    entra_tenant_ids: list[Directory] | None = Field(default=None, max_length=20)
    limits: LimitOverrides | None = None
    """Rate limit overrides by name (`decide_per_minute`, ...); an unknown name is refused."""

    @model_validator(mode="after")
    def _distinct_directories(self) -> "OperatorSettingsPatch":
        if self.entra_tenant_ids is not None:
            self.entra_tenant_ids = sorted(set(self.entra_tenant_ids))
        return self


@dataclass(frozen=True)
class Effective:
    """A tenant's settings as they apply, with where each platform value comes from."""

    tenant_id: str
    home: bool
    config_source: AnySourceSettings | None
    entra_tenant_ids: tuple[str, ...]
    mcp_urls: Mapping[str, str]
    bootstrap_admins: frozenset[str]
    feature_flags: Mapping[str, bool]
    sources: Mapping[str, Source]
    config: ConfigOwnedSettings
    limits: Mapping[str, int]
    """Rate limit overrides by key (`decide_per_minute`, ...); empty: the installation's defaults."""
    login_policy: LoginPolicy | None = None
    """The stored login policy (TEMPA-067); None: none stored (every login, the installation's lifetimes)."""
    config_mode: ConfigMode = "managed"
    """The source of truth (TEMPA-084): the stored mode, else `git` with a config source, else `managed`."""
    session_hours: int = 12
    """How long a web sign-in into the tenant lasts: the policy's, else `TEMPA_USER_SESSION_HOURS`."""
    git_known_hosts: tuple[str, ...] = ()
    """The SSH host keys pinned for the tenant's Git server (TEMPA-079)."""
    min_cli_version: str | None = None
    """The CLI minimum that applies (TEMPA-114): the higher of the tenant's and the installation's."""
    publish_approvals: PublishApprovals | None = None
    """Approvals a draft needs before it is published (TEMPA-088); None: none."""
    config_pull_requests: PullRequestSettings | None = None
    """Pull requests from drafts (TEMPA-089); None: off."""
    telemetry_retention: TelemetryRetention | None = None
    """The platform owner's telemetry retention (TEMPA-285); None: none chosen. `plans.telemetry_retention`
    has the retention that applies (with tenant.yaml, the default and the plan's cap)."""
    strict_repos: bool | None = None
    """The platform owner's strict mode for unregistered repos (TEMPA-290); None: none chosen.
    `strict_repos_of` has the value that applies (with the default for partners and their clients)."""
    decision_trail_retention_days: int = DECISION_TRAIL_RETENTION_DEFAULT
    """Days a decision trail is kept after its last segment (#678): the stored value, else 365."""
    decision_trail_unlinked_retention_days: int = UNLINKED_RETENTION_DEFAULT
    """Days the trail of a session without a pull request is kept after its last part: the stored value,
    else 30."""

    @property
    def policy(self) -> LoginPolicy:
        """The login policy that applies (the defaults when none is stored)."""
        return self.login_policy or LoginPolicy()

    def flag(self, name: str) -> bool:
        return self.feature_flags.get(name, False)

    def platform_json(self) -> dict[str, Any]:
        return {
            "config_source": self.config_source.model_dump() if self.config_source else None,
            "git_known_hosts": list(self.git_known_hosts),
            "config_mode": self.config_mode,
            "entra_tenant_ids": list(self.entra_tenant_ids),
            "mcp_urls": dict(self.mcp_urls),
            "bootstrap_admins": sorted(self.bootstrap_admins),
            "feature_flags": dict(self.feature_flags),
            "limits": dict(self.limits),
            "login_policy": self.policy.model_dump(mode="json") | {"session_hours": self.session_hours},
            "min_cli_version": self.min_cli_version,
            "publish_approvals": self.publish_approvals.model_dump() if self.publish_approvals else None,
            "config_pull_requests": self.pull_requests.model_dump(),
            "telemetry_retention": (
                self.telemetry_retention.model_dump() if self.telemetry_retention else None
            ),
            "strict_repos": self.strict_repos,
            "decision_trail_retention_days": self.decision_trail_retention_days,
            "decision_trail_unlinked_retention_days": self.decision_trail_unlinked_retention_days,
        }

    @property
    def pull_requests(self) -> PullRequestSettings:
        """The pull request settings that apply (off when none are stored)."""
        return self.config_pull_requests or PullRequestSettings()


def environment_mcp_urls(settings: Settings) -> dict[str, str]:
    """The home tenant's MCP endpoint urls from the environment: `TEMPA_MCP_URLS`, plus what the installed
    modules add for an endpoint it does not name (interface 1.5, docs/modules.md)."""
    urls = dict(settings.mcp_urls)
    for name, url in loader.module_mcp_urls().items():
        urls.setdefault(name, url)
    return urls


def environment_defaults(settings: Settings) -> PlatformSettings:
    """The home tenant's platform settings from today's environment variables (trusted, not re-validated)."""
    source = ConfigSourceSettings.model_construct(
        kind="github",
        repo=settings.config_repo,
        branch=settings.config_branch,
        overlay_repo=settings.config_overlay_repo,
        overlay_branch=settings.config_overlay_branch,
        sync_interval_seconds=settings.config_sync_interval_seconds,
    )
    return PlatformSettings.model_construct(
        config_source=source if settings.config_repo else None,
        entra_tenant_ids=[settings.entra_tenant_id.lower()] if settings.entra_tenant_id else None,
        mcp_urls=environment_mcp_urls(settings) or None,
        bootstrap_admins=[a.lower() for a in settings.bootstrap_admins] or None,
        feature_flags=None,
    )


def stored_platform(raw: Mapping[str, Any] | None) -> PlatformSettings:
    """The stored platform settings. A key that no longer validates counts as unset, never as an error: a
    request must not fail because of one bad value (PATCH validates what it writes)."""
    data = dict(raw or {})
    try:
        return PlatformSettings.model_validate(data)
    except ValueError:
        good = {}
        for key in PLATFORM_KEYS:
            try:
                PlatformSettings.model_validate({key: data.get(key)})
            except ValueError:
                continue
            good[key] = data.get(key)
        return PlatformSettings.model_validate(good)


def resolve(
    tenant_id: str,
    stored: PlatformSettings,
    config: ConfigOwnedSettings,
    settings: Settings,
) -> Effective:
    """Pure precedence: stored value, else (home tenant only) the environment, else the default."""
    home = tenant_id == home_tenant(settings)
    env = environment_defaults(settings) if home else PlatformSettings()
    sources: dict[str, Source] = {}
    values: dict[str, Any] = {}
    for key in PLATFORM_KEYS:
        mine, fallback = getattr(stored, key), getattr(env, key)
        if mine is not None:
            values[key], sources[key] = mine, "tenant"
        elif fallback is not None:
            values[key], sources[key] = fallback, "environment"
        else:
            values[key], sources[key] = None, "default"
    minimum = cli_versions.effective_minimum(settings.min_cli_version, values["min_cli_version"])
    if minimum is not None and minimum != values["min_cli_version"]:
        # The installation's minimum applies to every tenant; a lower one of the tenant's cannot undercut it.
        sources["min_cli_version"] = "environment"
    directories = list(values["entra_tenant_ids"] or [])
    if home and settings.entra_tenant_id and settings.entra_tenant_id.lower() not in directories:
        # The installation's own directory always belongs to the home tenant (the token verifier is pinned
        # to it), so stored directories add to it and can never lock the home tenant out.
        directories.insert(0, settings.entra_tenant_id.lower())
    return Effective(
        tenant_id=tenant_id,
        home=home,
        config_source=values["config_source"],
        entra_tenant_ids=tuple(directories),
        mcp_urls=dict(values["mcp_urls"] or {}),
        bootstrap_admins=frozenset(values["bootstrap_admins"] or ()),
        feature_flags=dict(values["feature_flags"] or {}),
        sources=sources,
        config=config,
        limits=dict(values["limits"] or {}),
        login_policy=values["login_policy"],
        config_mode=values["config_mode"] or default_config_mode(values["config_source"]),
        session_hours=(
            values["login_policy"].session_hours if values["login_policy"] else settings.user_session_hours
        ),
        git_known_hosts=tuple(values["git_known_hosts"] or ()),
        min_cli_version=minimum,
        publish_approvals=values["publish_approvals"],
        config_pull_requests=values["config_pull_requests"],
        telemetry_retention=values["telemetry_retention"],
        strict_repos=values["strict_repos"],
        decision_trail_retention_days=(
            values["decision_trail_retention_days"] or DECISION_TRAIL_RETENTION_DEFAULT
        ),
        decision_trail_unlinked_retention_days=(
            values["decision_trail_unlinked_retention_days"] or UNLINKED_RETENTION_DEFAULT
        ),
    )


def of_row(
    tenant_id: str, config: Mapping[str, Any] | None, platform: Mapping[str, Any] | None, settings: Settings
) -> Effective:
    """The effective settings from a tenant row's two JSON columns (None: no row yet)."""
    return resolve(
        tenant_id, stored_platform(platform), ConfigOwnedSettings.model_validate(config or {}), settings
    )


def load(session: Session, settings: Settings, tenant_id: str) -> Effective:
    """The effective settings of `tenant_id`, read in the session's context (its own tenant under RLS)."""
    row = session.get(Tenant, tenant_id)
    return of_row(tenant_id, row.settings if row else None, row.platform_settings if row else None, settings)


def strict_repos_default(kind: str, partner_id: str | None) -> bool:
    """Strict mode when the platform owner chose nothing (TEMPA-290): on for a partner and its clients, whose
    consultants work for several clients on one laptop; off for any other tenant."""
    return kind == "partner" or partner_id is not None


def strict_repos_of(session: Session, tenant_id: str) -> bool:
    """Whether the CLI applies strict mode for this tenant (TEMPA-290): a repo that none of a person's tenants
    registered, or that several registered and they did not choose, gets nothing from any of them."""
    row = session.get(Tenant, tenant_id)
    if row is None:
        return False
    chosen = stored_platform(row.platform_settings).strict_repos
    return chosen if chosen is not None else strict_repos_default(row.kind, row.partner_id)


def config_sources(session: Session, settings: Settings) -> dict[str, AnySourceSettings]:
    """Every tenant's effective config source that may be synced, by tenant: the catch-up and the webhooks
    work for them all.

    Reads every tenant's settings, and the names (never the values) of its secrets, in the system context, as
    plain rows (no other tenant's object stays in the session). The home tenant is included even before its
    row exists (a fresh database), with the environment's source. A suspended tenant, or one being deleted
    (TEMPA-055), syncs nothing.
    """
    with system_context(session, "config sources of every tenant"):
        rows = session.execute(
            select(Tenant.id, Tenant.settings, Tenant.platform_settings).where(Tenant.status == "active")
        ).all()
        secret_rows = session.execute(select(TenantSecret.tenant_id, TenantSecret.name)).all()
    secrets: dict[str, set[str]] = {}
    for tenant, name in secret_rows:
        secrets.setdefault(tenant, set()).add(name)
    for tenant, _, platform in rows:
        if app_bound(platform):
            secrets.setdefault(tenant, set()).add(GITHUB_APP)
    effective = {tenant: of_row(tenant, config, platform, settings) for tenant, config, platform in rows}
    home = home_tenant(settings)
    if home not in effective:
        effective[home] = of_row(home, None, None, settings)
    sources = {t: syncable_source(e, settings, secrets.get(t, set())) for t, e in sorted(effective.items())}
    return {t: source for t, source in sources.items() if source is not None}


NEEDS_OWN_CREDENTIALS = (
    "a github config source for this tenant needs Git credentials of its own: store a git_token secret first "
    "(PUT /v1/tenant/secrets/git_token, or name another one in credentials), or use kind git"
)


def may_use_installation_token(tenant_id: str, settings: Settings) -> bool:
    """Whether `tenant_id` may use the installation's GitHub token (`TEMPA_GITHUB_TOKEN`) and webhook secret.

    The token reads whatever the operator granted it; only the home tenant, whose source the operator
    configures, may use it. Otherwise a tenant's platform owner could make Tempa read (and set commit statuses
    on) any repo the token reaches. Every other tenant uses credentials of its own (TEMPA-053/079).
    """
    return tenant_id == home_tenant(settings)


def has_own_credentials(source: AnySourceSettings, secret_names: Iterable[str]) -> bool:
    """Whether `source` is read with the tenant's own credentials only. A `git` source always is: its auth
    names one of the tenant's secrets, or none (a public repo). A `github` source when the tenant has the
    `git_token` it names."""
    if isinstance(source, GitSourceSettings):
        return True
    return source.secret_name in set(secret_names)


def may_sync(
    tenant_id: str, settings: Settings, source: AnySourceSettings, secret_names: Iterable[str]
) -> bool:
    """TEMPA-053 follow-up 1: the home tenant, or a tenant with Git credentials of its own."""
    return may_use_installation_token(tenant_id, settings) or has_own_credentials(source, secret_names)


def syncable_source(
    effective: Effective, settings: Settings, secret_names: Iterable[str]
) -> AnySourceSettings | None:
    """The config source the webhook and the catch-up may sync for this tenant: none for a `managed` tenant
    (TEMPA-084), and none for a tenant whose `github` source has no Git credentials of its own (written with
    SQL, or its secret was deleted), with a warning."""
    source = effective.config_source
    if effective.config_mode == "managed":
        # Tempa is the tenant's source of truth (TEMPA-084): a push must not overwrite what was published
        # here. The source stays stored, for switching back.
        return None
    if source is not None and not may_sync(effective.tenant_id, settings, source, secret_names):
        log.warning(
            "tenant %s has a config source but no Git credentials of its own; not synced (TEMPA-079)",
            effective.tenant_id,
        )
        return None
    return source


def tenants_for_repo(sources: Mapping[str, AnySourceSettings], repo: str) -> list[str]:
    """The tenants whose `github` config source (config repo or overlay) is `repo`; more than one is a
    conflict."""
    wanted = repo.lower()
    return [
        tenant
        for tenant, source in sources.items()
        if isinstance(source, ConfigSourceSettings) and wanted in source.repos()
    ]


@dataclass(frozen=True)
class Change:
    set: tuple[str, ...]
    """Keys that got a new value."""
    cleared: tuple[str, ...]
    """Keys that were removed (back to the environment for the home tenant, else the default)."""

    def __bool__(self) -> bool:
        return bool(self.set or self.cleared)


class RepoTaken(Exception):
    """The config source names a repo that is another tenant's config source or overlay."""


class NeedsOwnCredentials(Exception):
    """A config source for a tenant that has no Git credentials of its own (TEMPA-053/079)."""


def apply_patch(stored: Mapping[str, Any], patch: BaseModel) -> tuple[dict[str, Any], Change]:
    """Pure tri-state update of the stored platform settings: a key absent from the patch is left alone, null
    removes it, a value replaces it whole. Keys the patch cannot name are always kept: the operator keys for
    a tenant's own `SettingsPatch`, the tenant's keys for the operator's `OperatorSettingsPatch`."""
    new = dict(stored)
    changed: list[str] = []
    cleared: list[str] = []
    values = patch.model_dump(mode="json")
    for key in sorted(patch.model_fields_set):
        value = values[key]
        if value is None:
            if key in new:
                del new[key]
                cleared.append(key)
        elif new.get(key) != value:
            new[key] = value
            changed.append(key)
    return new, Change(tuple(changed), tuple(cleared))


def update(session: Session, settings: Settings, tenant: Tenant, patch: SettingsPatch) -> Change:
    """Apply `patch` to `tenant`'s stored platform settings (not committed). Raises NeedsOwnCredentials when a
    tenant that may not use the installation's token gets a `github` source without a `git_token` of its own,
    and RepoTaken when the new config source names a repo another tenant's config source already uses."""
    source = patch.config_source
    if source is not None and not may_sync(tenant.id, settings, source, secret_names(session, tenant.id)):
        raise NeedsOwnCredentials(NEEDS_OWN_CREDENTIALS)
    new, change = apply_patch(tenant.platform_settings or {}, patch)
    if "config_source" in change.set and isinstance(source, ConfigSourceSettings):
        taken = set(source.repos()) & repos_of_other_tenants(session, settings, tenant.id)
        if taken:
            raise RepoTaken(f"{', '.join(sorted(taken))} is already the config source of another tenant")
    if change:
        tenant.platform_settings = new  # a new dict, so SQLAlchemy sees the JSONB change
        session.flush()
    return change


GITHUB_APP = "github_app"
"""The credentials of a `github` source read through the tenant's GitHub App installation (TEMPA-080), and the
platform settings key that binds the installation (`{"installation_id", "account"}`); only the GitHub App's
own endpoints write it."""


def app_bound(platform: Mapping[str, Any] | None) -> bool:
    """Whether the tenant bound an installation of the GitHub App (TEMPA-080)."""
    binding = (platform or {}).get(GITHUB_APP)
    return isinstance(binding, dict) and isinstance(binding.get("installation_id"), int)


def secret_names(session: Session, tenant_id: str) -> set[str]:
    """The names of the tenant's credentials (never a value), in the session's tenant: its secrets, and
    `github_app` when it bound an installation of the GitHub App."""
    names = set(session.scalars(select(TenantSecret.name).where(TenantSecret.tenant_id == tenant_id)))
    platform = session.scalar(select(Tenant.platform_settings).where(Tenant.id == tenant_id))
    return names | ({GITHUB_APP} if app_bound(platform) else set())


def pin_known_hosts(session: Session, tenant_id: str, known_hosts: Sequence[str]) -> bool:
    """Store the SSH host keys seen for the tenant's Git server (first-seen pinning, TEMPA-079). Not
    committed. Returns whether anything changed."""
    tenant = session.get(Tenant, tenant_id)
    if tenant is None:
        return False
    stored = dict(tenant.platform_settings or {})
    lines = sorted({line.strip() for line in known_hosts if line.strip()})[:MAX_KNOWN_HOSTS]
    if stored.get("git_known_hosts") == lines:
        return False
    stored["git_known_hosts"] = lines
    tenant.platform_settings = stored  # a new dict, so SQLAlchemy sees the JSONB change
    session.flush()
    return True


def repos_of_other_tenants(session: Session, settings: Settings, tenant_id: str) -> set[str]:
    """The config and overlay repos other tenants' `github` sources use. A repo belongs to one tenant's config
    source, or a webhook push could not be routed."""
    return {
        repo
        for tenant, source in config_sources(session, settings).items()
        if tenant != tenant_id and isinstance(source, ConfigSourceSettings)
        for repo in source.repos()
    }


def login_refusal(
    session: Session, settings: Settings, tenant_id: str, provider: str | None, mfa: bool
) -> Refusal | None:
    """Why a login of `provider` (MFA proven or not) may not enter `tenant_id` under its login policy
    (TEMPA-067); None: it may. Read in the session's context, which is bound to `tenant_id` already."""
    return refusal(load(session, settings, tenant_id).policy, provider, mfa)
