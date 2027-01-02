"""Runtime settings, read from TEMPA_* environment variables."""

import re
from email.utils import parseaddr
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends
from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from tempa_api import __version__
from tempa_api.profile.signing import SigningKey
from tempa_api.services import cli_versions

Mode = Literal["single", "multi"]
"""One tenant or many on an installation (TEMPA-322, `tempa_api.tenancy.mode`)."""

_MCP_ENDPOINT = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
"""An MCP endpoint name, as the config and the tenant settings know it."""
_HTTPS_URL = re.compile(r"^https://[^\s/?#]+[^\s]*$")


class PublicKey(BaseModel):
    key_id: str
    public_key: str
    """Raw 32-byte Ed25519 public key, base64url without padding."""


class EndorsementSignature(BaseModel):
    alg: Literal["Ed25519"]
    key_id: str
    value: str


class KeyEndorsement(BaseModel):
    """`{kind, key_id, public_key}` signed by an older key, like a profile (TEMPA-237)."""

    kind: Literal["tempa-key-endorsement"]
    key_id: str
    public_key: str
    signature: EndorsementSignature


class DemoUser(BaseModel):
    """A fictional developer for the demo on dev (TEMPA-040)."""

    id: str = Field(pattern=r"^[a-z][a-z0-9-]{0,31}$")
    """Short name: the login is <id>@demo.tempa.invalid."""
    name: str
    team: str
    """The node id of their (demo) team; it must be in the live config."""


LOGIN_PROVIDERS = ("google", "github")
"""Login providers tempa-api runs itself besides Entra (TEMPA-062), in display order."""

_GUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_MAILBOX = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(\.[A-Za-z0-9-]{1,63})+")


LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def issuer_allowed(issuer: str) -> bool:
    """An OIDC issuer Tempa may talk to (TEMPA-336): https with a host, no credentials, query or fragment;
    plain http only on a loopback host (a local Keycloak). Pure."""
    try:
        parts = urlsplit(issuer)
    except ValueError:
        return False
    if not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        return False
    return parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in LOOPBACK_HOSTS)


def graph_mailbox(sender: str) -> str | None:
    """The mailbox Microsoft Graph sends as (TEMPA-196): the address in `TEMPA_MAIL_FROM`, with or without a
    display name, or None when it is not a plain address (it goes into Graph's URL path). Pure."""
    address = parseaddr(sender)[1]
    return address if _MAILBOX.fullmatch(address) else None


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TEMPA_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://tempa:tempa@127.0.0.1:5432/tempa"
    public_url: str = "http://127.0.0.1:8000"
    web_url: str = "http://127.0.0.1:3100"
    otel_endpoint: str = "http://127.0.0.1:8000/v1/otlp"
    """Public OTLP/HTTP base URL handed to clients: tempa-api's own ingest path (docs/telemetry.md)."""
    signing_key_id: str = "tempa-1"
    signing_private_key: str | None = None
    """Ed25519 seed (32 bytes, base64url) that signs profiles; from the cluster secret store."""
    signing_public_keys: list[PublicKey] = []
    """Extra public keys to publish, for example the previous key during a rotation."""
    signing_key_endorsements: list[KeyEndorsement] = []
    """A new signing key signed by the previous one (`python -m tempa_api.profile.endorse`, TEMPA-237),
    published in discovery: the CLI takes a key it did not pin at login only with one of these."""
    latest_cli_version: str = "0.1.0"
    """The newest released CLI, advertised in discovery and heartbeats."""
    min_cli_version: str | None = None
    """The oldest CLI the installation supports (TEMPA-114, docs/cli-versions.md); unset: every version. A
    tenant can require a newer one (`min_cli_version` in its platform settings), never an older one."""
    version: str = __version__
    """The released version of this image (TEMPA_VERSION, set by the release build), shown in discovery."""

    tenant_id: str = "devleaps"
    """The home tenant (TEMPA-050): the tenant the installation's own Entra directory (`entra_tenant_id`),
    the env-configured config repo and the demo belong to. Requests never read it: their tenant comes from
    the caller (`tempa_api.tenancy`). On a single-tenant installation (TEMPA-322) it is the only tenant."""
    mode: Mode | None = None
    """`single` (TEMPA-322, docs/operations/dedicated.md): the installation serves its home tenant only;
    every request resolves to it, and signup, tenant creation and partner tenants are off. `multi`: many
    tenants, which needs a module with the multi-tenant lifecycle (Tempa Cloud) or tempa-api does not start.
    Unset: `multi` when such a module is active, else `single` (`tempa_api.tenancy.mode`)."""
    dedicated_tenant: str | None = Field(None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
    """Deprecated alias (TEMPA-059's dedicated installation): `TEMPA_MODE=single` with this as the home
    tenant (`tenant_id` may be left out; another value refuses to start). Drop it once no installation sets
    it."""
    licence: str | None = None
    """The licence for enterprise modules (TEMPA-323, docs/licence.md): its contents. Or `licence_file`."""
    licence_file: Path | None = None
    """A path to the licence file, read at the start and every `licence_check_hours`."""
    licence_check_hours: int = Field(24, ge=0)
    """How often the licence is read again, so a replaced file applies; 0: only at the start."""
    entra_tenant_id: str | None = None
    entra_audiences: list[str] = []
    """Accepted token audiences: the tempa-api app registration's client id and/or app id URI."""
    entra_multi_tenant: bool = False
    """Microsoft sign-in for any organisation (TEMPA-061, docs/auth.md): accept Entra tokens from every
    directory (not personal Microsoft accounts), and sign in on the device page through the `organizations`
    authority. Needs the app registration's sign-in audience `AzureADMultipleOrgs`. Off: only
    `entra_tenant_id`, exactly as before. Which tenant a directory enters: `tempa_api.tenancy`."""
    entra_mfa_auth_contexts: list[str] = []
    """Conditional Access authentication context ids (`c1`, ...) whose policy requires MFA: a token whose
    `acrs` names one proves MFA for a tenant's `require_mfa` (TEMPA-067), besides `amr` containing `mfa`."""
    github_token: str | None = None
    """Token that can read the config repo and write commit statuses on it."""
    github_webhook_secret: str | None = None

    # The GitHub App (TEMPA-080, docs/config.md "The GitHub App"): off until a person registers the app and
    # puts its id, slug, private key and webhook secret in the vault. Half a configuration refuses to start.
    github_app_id: str | None = None
    """The registered app's numeric id (the app's settings page)."""
    github_app_slug: str | None = None
    """The app's URL name: tenants install it at https://github.com/apps/<slug>/installations/new."""
    github_app_private_key: SecretStr | None = None
    """The app's private key (PEM), from the vault: it signs the app's JWTs for installation tokens."""
    github_app_webhook_secret: SecretStr | None = None
    """The app's webhook secret, from the vault: every delivery to /v1/config/github-app/webhook is
    checked."""
    github_app_client_id: str | None = None
    """The app's OAuth client id (TEMPA-228): binding an installation needs the person's proof, through
    "Request user authorization (OAuth) during installation", that they can see it on GitHub. Without the
    client id and secret the app keeps working for tenants that bound it, and binding answers 503."""
    github_app_client_secret: SecretStr | None = None
    """The app's OAuth client secret, from the vault (with `github_app_client_id`)."""
    github_oauth_url: str = "https://github.com"
    """Where the app's OAuth code is exchanged (`/login/oauth/access_token`); tests point it elsewhere."""
    config_repo: str = ""
    """The home tenant's config repo on GitHub (`owner/name`), read with `TEMPA_GITHUB_TOKEN` or the GitHub
    App. Empty: the home tenant has no config source from the environment; one can be set in the console."""
    config_branch: str = "main"
    config_overlay_repo: str | None = None
    """A repo whose nodes are added to the config repo's (docs/config.md, "Overlay"), like the demo on dev."""
    config_overlay_branch: str = "main"
    config_sync_interval_seconds: int = 300
    """Seconds between checks for a config commit no webhook delivered (also at startup); 0 turns it off."""
    config_sync_loop: bool = True
    """Run the per-tenant catch-up loop in this process (TEMPA-079: always, for every kind of source). Off in
    the test suite, which drives syncs itself."""

    entra_client_id: str | None = None
    """Confidential client used by the device verification page to sign developers in."""
    entra_client_secret: str | None = None

    token_secret: str | None = None
    """HMAC key for the CLI's device-bound access tokens, and for Tempa's own sign-in tokens (TEMPA-062)."""
    access_token_ttl_seconds: int = 3600
    refresh_token_ttl_days: int = 90
    refresh_grace_seconds: int = Field(20, ge=0, le=60)
    """How long after a refresh the token it replaced is still answered with valid tokens instead of counting
    as reuse (the CLI's and the web sign-ins' refresh tokens): two requests refreshing at once, or an answer
    that never arrived. Only the token of the last rotation; 0 turns it off."""
    device_code_ttl_seconds: int = 600
    device_stale_after_seconds: int = 3 * 86400
    """A device without a heartbeat for this long counts as stale in the fleet view."""

    # Google and GitHub sign-in (TEMPA-062, docs/auth.md "Google and GitHub"): tempa-api runs the provider's
    # login itself and issues its own user access tokens. A provider is on only when both its client id and
    # its secret are set (from the secret store); half a configuration refuses to start.
    google_client_id: str | None = None
    """OAuth client id of the Google OIDC client (Google Cloud console, "Web application")."""
    google_client_secret: SecretStr | None = None
    github_client_id: str | None = None
    """Client id of the GitHub OAuth app."""
    github_client_secret: SecretStr | None = None
    # Any OpenID Connect provider (TEMPA-336, docs/auth.md "Your own OIDC provider"): Keycloak, Authentik,
    # Okta and the like. On when the issuer, client id and secret are set; half a configuration refuses to
    # start.
    oidc_issuer: str | None = None
    """The provider's issuer URL, exactly as its ID tokens name it; its endpoints and keys come from
    `<issuer>/.well-known/openid-configuration`. https, except on a loopback host (local development)."""
    oidc_client_id: str | None = None
    """The client id of Tempa's confidential client at the provider."""
    oidc_client_secret: SecretStr | None = None
    """That client's secret, from the vault."""
    oidc_scopes: str = "openid email profile"
    """The scopes asked for, separated by spaces; `openid` is required. Add the one that releases the groups
    claim when the provider needs it (Okta: `groups`)."""
    oidc_display_name: str = Field("Single sign-on", min_length=1, max_length=40)
    """How the login pages name the provider: "Sign in with <display name>"."""
    oidc_email_claim: str = Field("email", min_length=1, max_length=64)
    """The claim holding the e-mail address. Only the standard `email` claim can count as verified (with
    `email_verified` true); an address from another claim never links, accepts invites or joins by domain."""
    oidc_name_claim: str = Field("name", min_length=1, max_length=64)
    """The claim holding the person's display name."""
    oidc_groups_claim: str | None = Field(None, min_length=1, max_length=64)
    """The claim holding the person's groups (a list of strings, Keycloak: `groups`). Set, the provider is the
    home tenant's directory: a sign-in replaces the person's group roles there (`source = config`) from the
    config's `groups` bindings, as an Entra sign-in does. Unset: roles come from Tempa only."""
    user_token_ttl_seconds: int = Field(3600, ge=60, le=86400)
    """Lifetime of a Tempa-issued user access token (a Google or GitHub sign-in)."""
    user_session_hours: int = Field(12, ge=1, le=24 * 30)
    """How long a Google or GitHub sign-in lasts: its refresh token renews access tokens until then."""

    # MCP OAuth (TEMPA-092, docs/mcp-server.md "Connecting"): tempa-api is the authorisation server of /mcp.
    mcp_access_token_ttl_seconds: int = Field(3600, ge=60, le=86400)
    """Lifetime of an MCP access token; every use also checks its grant, so a revocation applies at once."""
    mcp_session_days: int = Field(30, ge=1, le=365)
    """How long an MCP connection (its grant) lasts with `offline_access`: refresh tokens rotate within it and
    stop at its end; then the person signs in again."""
    mcp_max_clients: int = Field(10_000, ge=1)
    """Dynamically registered MCP clients kept at most; registration answers 503 beyond it (registrations
    that were never used are removed after a day)."""

    # Telemetry ingest (docs/telemetry.md). Ingest answers 503 until both secrets are set.
    telemetry_token_secret: SecretStr | None = None
    """HMAC key (HS256, at least 32 bytes) for the short-lived OTLP bearer tokens tempa-api issues."""
    telemetry_token_ttl_seconds: int = 3600
    telemetry_pseudonym_secret: SecretStr | None = None
    """Master secret the per-tenant pseudonymisation salts derive from. Rotating it breaks continuity."""
    otel_collector_url: str = "http://127.0.0.1:4318"
    """Internal OTEL Collector OTLP/HTTP base URL that ingest forwards to. Never exposed to clients."""
    otel_collector_token: SecretStr | None = None
    """Static bearer token the collector's bearertokenauth extension expects from tempa-api."""
    telemetry_ingest_per_minute: int = Field(20_000, ge=0)
    """Ingest quota: telemetry records (log records plus metric data points) per tenant per minute, per API
    replica. A tenant's `limits.ingest_per_minute` (or `telemetry.ingest_per_minute`) setting overrides it; 0
    turns the limit off."""
    telemetry_retention_events_days: int = Field(90, ge=1, le=3650)
    """Default event retention for tenants whose settings set none. The plan's `telemetry_retention_days`
    caps it (TEMPA-285, `telemetry.retention`)."""
    telemetry_retention_aggregates_days: int = Field(396, ge=1, le=3650)
    """Default aggregate retention for tenants whose settings set none (13 months); the plan caps it too."""
    telemetry_retention_purge_hours: int = Field(24, ge=0, le=7 * 24)
    """Hours between runs of the retention purge (TEMPA-285, `services.telemetry_retention`): it deletes a
    tenant's telemetry older than its retention, rows written before the retention got shorter included.
    Needs the ClickHouse reader and writer (`TEMPA_CLICKHOUSE_*`); 0 turns it off."""
    decision_trail_purge_hours: int = Field(24, ge=0, le=7 * 24)
    """Hours between runs of the decision trail purge (#678, `services.decision_trail`): it deletes a tenant's
    decision trails whose last segment is older than its `decision_trail_retention_days`, and the trails of
    sessions without a pull request after `decision_trail_unlinked_retention_days`; 0 turns it off."""
    trail_check_seconds: int = Field(60, ge=0, le=3600)
    """How often the pull requests of every connected Git host are looked at for the decision trail check
    (`services.trail_check_sync`, docs/trail-check.md); 0 turns it off for the installation."""
    decision_trail_max_upload_bytes: int = Field(8 * 1024 * 1024, ge=4 * 1024 * 1024, le=64 * 1024 * 1024)
    """The most transcript one upload of a decision trail segment, or of a session's part, may carry,
    uncompressed (#678); the CLI splits a longer transcript into segments of at most 4 MiB, so it is
    never lower. Default 8 MiB."""

    # Rate limits (TEMPA-056, docs/operations.md "Rate limits"): requests per minute, per API replica; 0 turns
    # a limit off. A tenant's `limits.<name>_per_minute` setting overrides the tenant and device limits.
    limit_decide_per_minute: int = Field(12_000, ge=0)
    """POST /v1/decide per tenant."""
    limit_decide_device_per_minute: int = Field(600, ge=0)
    """POST /v1/decide per device, so one device cannot use up its tenant's limit."""
    limit_profile_per_minute: int = Field(3_000, ge=0)
    """GET /v1/profile per tenant."""
    limit_profile_device_per_minute: int = Field(60, ge=0)
    """GET /v1/profile per device."""
    limit_heartbeat_per_minute: int = Field(3_000, ge=0)
    """POST /v1/heartbeat per tenant."""
    limit_mcp_per_minute: int = Field(600, ge=0)
    """Tool calls on the Tempa MCP server (/mcp) per tenant."""
    limit_mcp_session_per_minute: int = Field(1_200, ge=0)
    """POST /v1/mcp/session per tenant."""
    limit_config_upload_per_minute: int = Field(10, ge=0)
    """POST /v1/config/uploads per tenant (TEMPA-082): each one reads and validates a whole config tree."""
    limit_config_webhook_per_minute: int = Field(60, ge=0)
    """Verified push webhook deliveries per tenant (TEMPA-081): a verified push starts a sync. Counted after
    the signature check (TEMPA-231), so nobody without the secret can use up a tenant's bucket. The catch-up
    still syncs what a refused delivery would have."""
    limit_webhook_ip_per_minute: int = Field(300, ge=0)
    """Webhook deliveries per client address, verified or not, counted before any work (TEMPA-231): each
    one looks up the repo's tenant and decrypts its secret. Git hosts send from a few addresses for all their
    customers, hence the higher limit."""
    limit_device_code_ip_per_minute: int = Field(60, ge=0)
    """POST /v1/device/code per client address (nobody is signed in yet)."""
    limit_device_token_ip_per_minute: int = Field(600, ge=0)
    """POST /v1/device/token (polling and refresh) per client address."""
    limit_device_page_ip_per_minute: int = Field(120, ge=0)
    """The /device verification pages and their sign-in callback per client address."""
    limit_signin_ip_per_minute: int = Field(120, ge=0)
    """Google and GitHub sign-in (TEMPA-062): start, provider callback and tenant choice, per client address
    (not the providers list and the token endpoint, which tempa-web's server calls for everyone)."""
    limit_email_request_ip_per_minute: int = Field(10, ge=0)
    """E-mail sign-in (TEMPA-063): links requested per client address."""
    limit_email_request_address_per_minute: int = Field(3, ge=0)
    """E-mail sign-in: links requested for one e-mail address (whoever asks)."""
    limit_email_code_ip_per_minute: int = Field(30, ge=0)
    """E-mail sign-in: codes and links tried per client address."""
    limit_email_code_address_per_minute: int = Field(10, ge=0)
    """E-mail sign-in: codes tried for one e-mail address. Besides these, a code locks after 5 wrong tries and
    an address takes at most 20 wrong codes a day, counted in the database across replicas."""
    limit_oauth_register_ip_per_minute: int = Field(10, ge=0)
    """MCP OAuth (TEMPA-092): dynamic client registrations per client address."""
    limit_oauth_token_ip_per_minute: int = Field(120, ge=0)
    """MCP OAuth: the token and revocation endpoints per client address (code redemption and refreshes)."""
    limit_signup_ip_per_minute: int = Field(3, ge=0)
    """Self-serve signup (TEMPA-105): organisations asked for (the form's submit) per client address."""
    limit_signup_check_ip_per_minute: int = Field(60, ge=0)
    """Self-serve signup: tenant id checks (`GET /v1/signup/check`) per client address."""
    limit_funnel_ip_per_minute: int = Field(600, ge=0)
    """Funnel analytics (TEMPA-108): public page visits counted (`POST /v1/funnel/visits`) per caller.
    tempa-web's server is one caller, so this caps how many visits a minute the funnel records at all."""
    limit_contact_ip_per_minute: int = Field(3, ge=0)
    """Contact and demo requests (TEMPA-109, `POST /v1/contact`) per client address."""
    limit_github_app_bind_ip_per_minute: int = Field(10, ge=0)
    """Binding a GitHub App installation (TEMPA-228, `POST /v1/config/github-app/bind`) per client address:
    each one exchanges an OAuth code and lists the person's installations on GitHub."""
    trusted_proxy_hops: int = Field(1, ge=0)
    """Proxies in front of tempa-api that append to X-Forwarded-For (Traefik: 1). The client address for the
    per-address limits is that many hops from the right; 0 uses the peer address."""

    telemetry_store: Literal["clickhouse", "postgres", "none"] | None = None
    """Where Tempa keeps telemetry for its own screens (TEMPA-328, `tempa_api.telemetry_store`): `clickhouse`
    (written by the OTEL Collector), `postgres` (written by tempa-api into its own database, TEMPA-329) or
    `none` (forwarded to the collector for the installation's own OTEL product only; the telemetry screens say
    so, TEMPA-330). Unset: `clickhouse` when TEMPA_CLICKHOUSE_URL is set, else no store (503)."""

    clickhouse_url: str | None = None
    """ClickHouse HTTP endpoint the ClickHouse telemetry store reads, for example https://<host>:8443."""
    clickhouse_user: str = "tempa"
    clickhouse_password: SecretStr | None = None
    clickhouse_database: str = "tempa"
    clickhouse_writer_user: str | None = None
    """A ClickHouse user that may delete from the otel_* tables (`ALTER DELETE`), used only to delete a
    deleted tenant's telemetry (TEMPA-055) and telemetry older than a tenant's retention (TEMPA-285).
    Unset: the deletion stays pending and the retention purge only reports (docs/operations.md)."""
    clickhouse_writer_password: SecretStr | None = None

    mcp_urls: dict[str, str] = {}
    """The home tenant's MCP endpoint urls for this environment, as JSON `{<endpoint name>: <https url>}`, for
    example `{"company-docs": "https://docs.example.com/mcp"}`: each replaces the url the config repo gives
    that endpoint, so environments that share one config repo reach their own servers. The tenant's own
    `mcp_urls` setting (`PATCH /v1/tenant/settings`) wins over it. An installed module may add endpoints it
    does not name (docs/modules.md, interface 1.5)."""

    mcp_credentials: dict[str, dict[str, SecretStr]] = {}
    """Upstream headers per MCP endpoint name, handed to the tempa mcp proxy on request, for example
    {"company-docs": {"Authorization": "Bearer <gateway key>"}}. From the secret store; never in config."""

    # The per-tenant secret store (TEMPA-053, docs/operations.md "Tenant secrets"). Without a KEK the store
    # is off: writes answer 503 and reads find no secret; nothing is ever stored in plaintext.
    secrets_kek_provider: Literal["local"] = "local"
    """Who wraps the data keys: `local` (the key below). Scaleway Key Manager is a later provider."""
    secrets_kek: SecretStr | None = None
    """Key-encryption key: 32 random bytes, base64 (`openssl rand -base64 32`), from the vault."""
    secrets_kek_previous: SecretStr | None = None
    """The KEK before a rotation, only to unwrap data keys not yet re-wrapped (`python -m
    tempa_api.secret_store rewrap`); removed once every secret is on the new key."""

    bootstrap_admins: list[str] = []
    """E-mail addresses that are platform_owner of the home tenant before any config with Entra groups is
    live; only for an Entra sign-in through `entra_tenant_id` (`tenancy.bootstrap_applies`)."""

    mail_transport: Literal["none", "console", "smtp", "graph"] = "none"
    """How tempa-api sends e-mail such as invites and sign-in links (TEMPA-064, TEMPA-063, `tempa_api.mail`):
    `none` sends nothing and the inviting admin gets the accept link to share; `console` writes each mail to
    the API log at INFO (development); `smtp` sends through `smtp_host`; `graph` sends through Microsoft Graph
    as the mailbox in `mail_from` (TEMPA-196)."""
    mail_from: str = "Tempa <tempa@localhost>"
    """Sender of outgoing mail, for transports that send it: an address of the installation's own domain (the
    default only suits development, as in the Compose install). With `graph` it must be set and name the
    mailbox Graph sends as; a display name in it is ignored (recipients see the mailbox's own)."""
    smtp_host: str | None = None
    """SMTP relay for `mail_transport=smtp`, for example smtp.office365.com or a transactional provider's."""
    smtp_port: int = Field(587, ge=1, le=65535)
    smtp_security: Literal["starttls", "tls", "none"] = "starttls"
    """`starttls` (port 587, the default: refuses a server that does not offer STARTTLS), `tls` (implicit TLS,
    port 465) or `none` (a local relay only: never with a username)."""
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    """From the vault (`smtp`); never logged. Set both or neither."""
    smtp_timeout_seconds: float = Field(10.0, gt=0, le=60)
    """Connect and read timeout of one SMTP conversation."""
    # Microsoft Graph (TEMPA-196, docs/operations.md "Outgoing mail (Microsoft Graph)"): app-only, Mail.Send,
    # restricted to the sender mailbox by an Exchange application access policy.
    graph_tenant_id: str | None = None
    """The Entra directory (tenant) id of the mail registration, a GUID (vault `tempa-mail/sso`)."""
    graph_client_id: str | None = None
    """The client id of the app-only mail registration (`tempa-mail`, not the login registration), a GUID."""
    graph_client_secret: SecretStr | None = None
    """That registration's client secret, from the vault; never logged."""
    graph_timeout_seconds: float = Field(10.0, gt=0, le=60)
    """Connect and read timeout of each request to Entra's token endpoint and to Graph."""

    # E-mail sign-in (TEMPA-063, docs/auth.md "E-mail link and code"): a one-time link and code by mail.
    email_login: bool = True
    """Offer the e-mail sign-in when mail really goes out (`mail_transport=smtp` or `graph`); false keeps the
    mail for invites only."""
    email_login_dev: bool = False
    """Development only: also offer the e-mail sign-in with `mail_transport=console` (the link and code land
    in the API log). Refused on the production hosts, like the demo mode."""
    invitation_ttl_days: int = Field(7, ge=1, le=30)
    """How long an invite link stays valid."""
    dns_timeout_seconds: float = Field(5.0, gt=0, le=30)
    """How long one DNS lookup for a domain's verification record may take (TEMPA-065), all retries
    included. A timeout never verifies a domain."""
    dns_nameservers: list[str] = []
    """Resolvers for the domain checks (IP addresses); empty uses the system's (in the cluster: CoreDNS)."""
    domain_recheck_hours: int = Field(24, ge=0, le=24 * 30)
    """How often each verified domain's TXT record is checked again; 0 turns the periodic recheck off."""

    library_proposal_hours: int = Field(6, ge=0, le=24 * 7)
    """How often the subscribed library packs are checked for a newer version, which becomes an update
    proposal (a draft, TEMPA-118); 0 turns the periodic check off (publishing a version still proposes)."""

    audit_forward_seconds: int = Field(60, ge=0, le=3600)
    """How often the audit log of every tenant with a forwarding destination is delivered (TEMPA-133,
    docs/audit.md "Forwarding"); 0 turns the job off. Tenants without a destination send nothing."""

    # Notifications by e-mail (TEMPA-279, docs/operations.md "Notifications"): only with a mail transport.
    notification_seconds: int = Field(60, ge=0, le=3600)
    """How often the notification job runs: queued events become mails, mails go out, and the weekly digest
    and the alerts are checked; 0 turns it off. Without a mail transport it sends nothing."""
    notification_quiet_minutes: int = Field(10, ge=0, le=24 * 60)
    """How long a draft must stay unchanged before its approvers hear it awaits them, so a burst of edits
    makes one mail."""
    notification_digest_hour: int = Field(8, ge=0, le=23)
    """The hour (Europe/Amsterdam) from which the weekly digest goes out on each person's digest day."""
    notification_alert_stale_devices: int = Field(5, ge=1)
    """An alert when at least this many devices in a person's part of the tree are stale."""
    notification_alert_behind_devices: int = Field(5, ge=1)
    """An alert when at least this many devices there run an older config than the live one."""
    notification_alert_denials: int = Field(100, ge=1)
    """An alert when Tempa's policies denied at least this many tool calls there in the last 24 hours (with
    the telemetry store configured)."""
    notification_retention_days: int = Field(30, ge=1, le=365)
    """Sent and failed mails, and handled events, are deleted after this many days."""

    usage_metering_minutes: int = Field(60, ge=0, le=24 * 60)
    """How often every tenant's usage of yesterday and today is metered again (TEMPA-072, docs/metering.md);
    0 turns the periodic job off (an operator can still meter a range: `POST /v1/operator/usage/run`)."""

    # The plan catalogue, Stripe billing, the cost model, default packs for new tenants, self-serve signup and
    # the funnel are Tempa Cloud's: the cloud module's settings (modules/cloud, TEMPA-325).

    operators: list[str] = []
    """The installation's operators (TEMPA-055): e-mail addresses that may create, suspend, export and delete
    tenants (`/v1/operator/...`). Honoured only for a sign-in to the home tenant through the installation's
    own Entra directory (`entra_tenant_id`); never for device tokens or other tenants (`is_operator`)."""
    operator_mfa: bool | None = None
    """Operators must prove multi-factor authentication (TEMPA-173, docs/auth.md "Operators prove MFA"): their
    Entra token's `amr` contains `mfa`, or its `acrs` names one of `entra_mfa_auth_contexts`. Without that the
    person is no operator for the request. Unset: on for the production hosts (`production_hosts`), off
    elsewhere; true or false overrides it."""
    operator_step_up_auth_context: str | None = Field(None, pattern=r"^c([1-9]|1[0-9]|2[0-5])$")
    """An Entra Conditional Access authentication context id (`c1` to `c25`) that deleting or exporting a
    tenant also needs in the token's `acrs` (TEMPA-173): a step-up sign-in for the destructive operator
    actions. Unset: proven MFA is enough."""

    demo_users: list[DemoUser] = []
    """Non-production only (TEMPA-040, docs/demo.md): fictional users a demo orchestrator logs in as without
    Entra. Empty (the default): no demo mode, and the /v1/demo routes answer 404."""
    demo_key: SecretStr | None = None
    """The demo orchestrator's bearer token for /v1/demo; from the environment's secret store."""
    production_hosts: list[str] = []
    """The installation's production hosts (for example `["tempa.example.com"]`). On one of them tempa-api
    refuses demo mode and the console e-mail sign-in, does not start without `secrets_kek`, and requires
    proven MFA of operators unless `operator_mfa` says otherwise. Empty (the default): no host is production;
    the Helm chart, the Compose production install and the Terraform install set it to their own host."""

    readyz_details: bool = False
    """Local stacks and CI only (TEMPA-232): `/readyz` also says `rls` and `db_role`. Off, the public probe
    tells nothing about the database's roles; operators read them at `GET /v1/operator/health`."""

    status_report_url: str | None = None
    """Opt-in status reporting to Devleaps (TEMPA-346, docs/operations.md "Status report"): where the daily
    report goes, an https URL (http only on a loopback host). Off unless both this and the token are set."""
    status_report_token: SecretStr | None = None
    """The installation's own token for the status report endpoint, issued by Devleaps' operators."""

    csp_mode: Literal["report-only", "enforce"] = "report-only"
    """The Content-Security-Policy of tempa-api's HTML pages (TEMPA-175, docs/web.md): `report-only` sends it
    as `Content-Security-Policy-Report-Only` with only framing, plugins and `<base>` enforced (the first
    step); `enforce` enforces all of it. Another value does not start."""

    @field_validator("min_cli_version")
    @classmethod
    def _release_version(cls, value: str | None) -> str | None:
        return None if value is None else cli_versions.check_release(value)

    @field_validator("token_secret")
    @classmethod
    def _long_enough(cls, value: str | None) -> str | None:
        if value is not None and len(value.encode()) < 32:
            raise ValueError("TEMPA_TOKEN_SECRET must be at least 32 bytes")
        return value

    @model_validator(mode="after")
    def _whole_login_providers(self) -> Self:
        """A login provider is configured completely (client id and secret) or not at all, and needs the token
        secret its user tokens are signed with (TEMPA-062)."""
        for name in LOGIN_PROVIDERS:
            client_id = getattr(self, f"{name}_client_id")
            secret: SecretStr | None = getattr(self, f"{name}_client_secret")
            has_secret = secret is not None and bool(secret.get_secret_value())
            if bool(client_id) != has_secret:
                upper = name.upper()
                raise ValueError(
                    f"set both TEMPA_{upper}_CLIENT_ID and TEMPA_{upper}_CLIENT_SECRET, or neither"
                )
            if client_id and not self.token_secret:
                raise ValueError(f"{name} sign-in needs TEMPA_TOKEN_SECRET (it signs Tempa's user tokens)")
        self._check_oidc()
        return self

    def _check_oidc(self) -> None:
        """The OIDC provider (TEMPA-336): issuer, client id and secret together or not at all, an https issuer
        (http only on a loopback host), `openid` among the scopes, and the token secret."""
        secret = self.oidc_client_secret.get_secret_value() if self.oidc_client_secret else ""
        parts = {
            "TEMPA_OIDC_ISSUER": self.oidc_issuer,
            "TEMPA_OIDC_CLIENT_ID": self.oidc_client_id,
            "TEMPA_OIDC_CLIENT_SECRET": secret,
        }
        given = {name for name, value in parts.items() if value}
        if not given:
            return
        if given != set(parts):
            missing = ", ".join(sorted(set(parts) - given))
            raise ValueError(f"OIDC sign-in needs all of its settings: {missing} missing")
        if not issuer_allowed(self.oidc_issuer or ""):
            raise ValueError(
                "TEMPA_OIDC_ISSUER must be an https URL without credentials, query or fragment (http only "
                "for localhost)"
            )
        if "openid" not in self.oidc_scopes.split():
            raise ValueError("TEMPA_OIDC_SCOPES must include openid")
        if not self.token_secret:
            raise ValueError("OIDC sign-in needs TEMPA_TOKEN_SECRET (it signs Tempa's user tokens)")

    @model_validator(mode="after")
    def _whole_github_app(self) -> Self:
        """The GitHub App (TEMPA-080) is configured completely or not at all; its private key must be an RSA
        key in PEM, and its install state is signed with TEMPA_TOKEN_SECRET."""
        parts = {
            "TEMPA_GITHUB_APP_ID": self.github_app_id,
            "TEMPA_GITHUB_APP_SLUG": self.github_app_slug,
            "TEMPA_GITHUB_APP_PRIVATE_KEY": self.github_app_private_key,
            "TEMPA_GITHUB_APP_WEBHOOK_SECRET": self.github_app_webhook_secret,
        }
        given = {name for name, value in parts.items() if value}
        if not given:
            return self
        if given != set(parts):
            missing = ", ".join(sorted(set(parts) - given))
            raise ValueError(f"the GitHub App needs all of its settings: {missing} missing")
        if not self.token_secret:
            raise ValueError("the GitHub App needs TEMPA_TOKEN_SECRET (it signs the install state)")
        assert self.github_app_private_key is not None
        try:
            key = serialization.load_pem_private_key(
                self.github_app_private_key.get_secret_value().encode(), password=None
            )
        except ValueError:
            raise ValueError("TEMPA_GITHUB_APP_PRIVATE_KEY is not a PEM private key") from None
        if not isinstance(key, rsa.RSAPrivateKey):
            raise ValueError("TEMPA_GITHUB_APP_PRIVATE_KEY must be the app's RSA key")
        if bool(self.github_app_client_id) != bool(self.github_app_client_secret):
            raise ValueError(
                "the GitHub App's OAuth client needs both TEMPA_GITHUB_APP_CLIENT_ID and "
                "TEMPA_GITHUB_APP_CLIENT_SECRET"
            )
        return self

    @model_validator(mode="after")
    def _valid_mcp_urls(self) -> Self:
        """TEMPA_MCP_URLS names endpoints as the config does and gives each an https url, or tempa-api does
        not start."""
        for name, url in self.mcp_urls.items():
            if not _MCP_ENDPOINT.match(name):
                raise ValueError(f"TEMPA_MCP_URLS: {name!r} is not an MCP endpoint name")
            if not _HTTPS_URL.match(url):
                raise ValueError(f"TEMPA_MCP_URLS: the url of {name!r} must be an https url")
        return self

    @model_validator(mode="after")
    def _whole_telemetry_store(self) -> Self:
        """A store that is asked for is configured (TEMPA-328), or tempa-api does not start."""
        if self.telemetry_store == "clickhouse" and not self.clickhouse_url:
            raise ValueError("TEMPA_TELEMETRY_STORE=clickhouse needs TEMPA_CLICKHOUSE_URL")
        if self.telemetry_store == "none" and not self.otel_collector_url:
            raise ValueError(
                "TEMPA_TELEMETRY_STORE=none only forwards telemetry: it needs TEMPA_OTEL_COLLECTOR_URL"
            )
        return self

    @model_validator(mode="after")
    def _whole_status_report(self) -> Self:
        """The status report (TEMPA-346) is configured completely or not at all, to an https URL."""
        token = self.status_report_token.get_secret_value() if self.status_report_token else ""
        if bool(self.status_report_url) != bool(token):
            raise ValueError("set both TEMPA_STATUS_REPORT_URL and TEMPA_STATUS_REPORT_TOKEN, or neither")
        if self.status_report_url and not issuer_allowed(self.status_report_url):
            raise ValueError(
                "TEMPA_STATUS_REPORT_URL must be an https URL without credentials, query or fragment (http "
                "only for localhost)"
            )
        return self

    @property
    def telemetry_store_kind(self) -> str | None:
        """The telemetry store in use: the one set, else `clickhouse` when ClickHouse is configured."""
        if self.telemetry_store is not None:
            return self.telemetry_store
        return "clickhouse" if self.clickhouse_url else None

    def github_app_enabled(self) -> bool:
        """Whether the GitHub App is configured (TEMPA-080); its endpoints answer 503 until it is."""
        return bool(
            self.github_app_id
            and self.github_app_slug
            and self.github_app_private_key
            and self.github_app_webhook_secret
            and self.token_secret
        )

    def login_providers(self) -> list[str]:
        """The login providers besides Entra that are configured (TEMPA-062), in display order; the OIDC
        provider (TEMPA-336) last."""
        names = [name for name in LOGIN_PROVIDERS if self.login_client(name) is not None]
        return names + (["oidc"] if self.oidc_enabled() else [])

    def oidc_enabled(self) -> bool:
        """Whether the OIDC provider is configured (TEMPA-336); the validator refuses half a configuration."""
        return bool(
            self.oidc_issuer
            and self.oidc_client_id
            and self.oidc_client_secret
            and self.oidc_client_secret.get_secret_value()
        )

    def oidc_group_roles(self, tenant_id: str) -> bool:
        """Whether an OIDC sign-in in `tenant_id` carries roles from its groups (TEMPA-336): only with a
        groups claim configured, and only in the home tenant, whose directory the installation's provider
        is."""
        return self.oidc_enabled() and bool(self.oidc_groups_claim) and tenant_id == self.tenant_id

    def login_client(self, name: str) -> tuple[str, str] | None:
        """A configured provider's client id and secret, else None (also for an unknown provider)."""
        if name not in LOGIN_PROVIDERS:
            return None
        client_id: str | None = getattr(self, f"{name}_client_id")
        secret: SecretStr | None = getattr(self, f"{name}_client_secret")
        if not client_id or secret is None or not secret.get_secret_value():
            return None
        return client_id, secret.get_secret_value()

    def operator_mfa_required(self) -> bool:
        """Whether operators must prove MFA (TEMPA-173): `operator_mfa`, else on for a production host."""
        return self.on_production_host() if self.operator_mfa is None else self.operator_mfa

    def on_production_host(self) -> bool:
        host = (urlsplit(self.public_url).hostname or "").lower()
        return host in {h.lower() for h in self.production_hosts}

    @model_validator(mode="after")
    def _no_demo_in_production(self) -> Self:
        host = (urlsplit(self.public_url).hostname or "").lower()
        if self.demo_users and self.on_production_host():
            raise ValueError(f"TEMPA_DEMO_USERS must not be set on {host}: demo mode is for dev only")
        if self.email_login_dev and self.on_production_host():
            raise ValueError(
                f"TEMPA_EMAIL_LOGIN_DEV must not be set on {host}: e-mail sign-in through the console is for "
                "dev only"
            )
        kek = self.secrets_kek.get_secret_value().strip() if self.secrets_kek else ""
        if not kek and self.on_production_host():
            # Without it the secret store is silently off: tenants' secrets cannot be set or used (TEMPA-235).
            raise ValueError(f"TEMPA_SECRETS_KEK is required on {host}: the tenant secret store needs it")
        return self

    @model_validator(mode="after")
    def _whole_mail_configuration(self) -> Self:
        """SMTP needs a host, a user with a password (or neither) and never sends a password in clear; the
        e-mail sign-in needs the token secret its tokens are signed with (TEMPA-063)."""
        if self.mail_transport == "smtp":
            if not self.smtp_host:
                raise ValueError("TEMPA_MAIL_TRANSPORT=smtp needs TEMPA_SMTP_HOST")
            has_password = self.smtp_password is not None and bool(self.smtp_password.get_secret_value())
            if bool(self.smtp_username) != has_password:
                raise ValueError("set both TEMPA_SMTP_USERNAME and TEMPA_SMTP_PASSWORD, or neither")
            if self.smtp_username and self.smtp_security == "none":
                raise ValueError("TEMPA_SMTP_SECURITY=none would send the SMTP password in clear")
        if self.mail_transport == "graph":
            self._check_graph()
        if self.email_login_on() and not self.token_secret:
            raise ValueError("e-mail sign-in needs TEMPA_TOKEN_SECRET (it signs Tempa's user tokens)")
        return self

    def _check_graph(self) -> None:
        """Microsoft Graph (TEMPA-196) needs all three credentials, of the right shape, and an explicit
        sender mailbox: never the default, and never a silent fallback to another transport."""
        secret = self.graph_client_secret.get_secret_value() if self.graph_client_secret else ""
        missing = [
            name
            for name, value in (
                ("TEMPA_GRAPH_TENANT_ID", self.graph_tenant_id),
                ("TEMPA_GRAPH_CLIENT_ID", self.graph_client_id),
                ("TEMPA_GRAPH_CLIENT_SECRET", secret),
            )
            if not value
        ]
        if "mail_from" not in self.model_fields_set:
            missing.append("TEMPA_MAIL_FROM")
        if missing:
            raise ValueError(f"TEMPA_MAIL_TRANSPORT=graph needs {', '.join(missing)}")
        if not _GUID.fullmatch(self.graph_tenant_id or ""):
            raise ValueError("TEMPA_GRAPH_TENANT_ID must be the Entra directory (tenant) id, a GUID")
        if not _GUID.fullmatch(self.graph_client_id or ""):
            raise ValueError("TEMPA_GRAPH_CLIENT_ID must be the mail app registration's client id, a GUID")
        if not graph_mailbox(self.mail_from):
            raise ValueError(
                "TEMPA_MAIL_FROM must be the sender mailbox's address, such as tempa@example.com"
            )

    @model_validator(mode="after")
    def _pinned_tenant(self) -> Self:
        """The deprecated `TEMPA_DEDICATED_TENANT` (TEMPA-059) is the home tenant and means
        `TEMPA_MODE=single` (TEMPA-322). A mode left unset is decided with the modules (`tenancy.mode`).
        Signup, which a single-tenant installation refuses, is the cloud module's (its settings check)."""
        pinned = self.dedicated_tenant
        if pinned is not None and self.mode == "multi":
            raise ValueError(
                "TEMPA_MODE=multi and TEMPA_DEDICATED_TENANT contradict each other; TEMPA_DEDICATED_TENANT "
                "is deprecated: use TEMPA_MODE=single with TEMPA_TENANT_ID"
            )
        if pinned is None:
            return self
        if "tenant_id" in self.model_fields_set and self.tenant_id != pinned:
            raise ValueError(
                f"TEMPA_TENANT_ID ({self.tenant_id}) and TEMPA_DEDICATED_TENANT ({pinned}) name different "
                "tenants; leave TEMPA_DEDICATED_TENANT out and set TEMPA_MODE=single with TEMPA_TENANT_ID"
            )
        self.tenant_id = pinned
        return self

    @model_validator(mode="after")
    def _one_licence(self) -> Self:
        if self.licence is not None and self.licence_file is not None:
            raise ValueError("set TEMPA_LICENCE or TEMPA_LICENCE_FILE, not both")
        return self

    def email_login_on(self) -> bool:
        """Whether the e-mail sign-in is offered (TEMPA-063): only when mail really goes out (SMTP or Graph,
        TEMPA-196), or in development through the console with `email_login_dev`."""
        if not self.email_login:
            return False
        if self.mail_transport in ("smtp", "graph"):
            return True
        return self.mail_transport == "console" and self.email_login_dev

    def published_keys(self) -> list[PublicKey]:
        """The active signing key's public half first, then any extra keys."""
        keys = []
        if self.signing_private_key:
            active = SigningKey.from_seed(self.signing_key_id, self.signing_private_key)
            keys.append(PublicKey(key_id=active.key_id, public_key=active.public_b64url))
        return keys + [k for k in self.signing_public_keys if k.key_id != self.signing_key_id]


@lru_cache
def get_settings() -> Settings:
    return Settings()


SettingsDep = Annotated[Settings, Depends(get_settings)]
