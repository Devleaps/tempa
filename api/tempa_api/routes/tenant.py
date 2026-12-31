"""The caller's tenant settings (TEMPA-052): read them, and change the keys the platform owns.

Only `platform_owner` of the tenant (the `tenant.settings` permission on the tenant node) gets here, and only
for its own tenant: the session is bound to the caller's tenant (row-level security), and there is no tenant
in the path. Secrets are not settings and never appear here.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from tempa_api import audit, providers
from tempa_api.auth.deps import check, require_any
from tempa_api.auth.principal import Permission, Principal
from tempa_api.config import Settings, SettingsDep
from tempa_api.db import SessionDep
from tempa_api.routes.config import Clients, ClientsDep, github_client
from tempa_api.routes.operator import export_response
from tempa_api.secret_store import kek_provider
from tempa_api.services import lifecycle, tenant_settings
from tempa_api.services import retention as applied_retention
from tempa_api.services.login_policy import LoginPolicy, lockout
from tempa_api.services.sync_status import failure
from tempa_api.services.tenant_settings import (
    EDITABLE_KEYS,
    Change,
    ConfigSourceSettings,
    Effective,
    GitSourceSettings,
    NeedsOwnCredentials,
    RepoTaken,
    SettingsPatch,
)
from tempa_api.services.users import ensure_tenant
from tempa_api.telemetry.retention import beyond_cap
from tempa_api.tenancy import home_tenant

router = APIRouter(prefix="/v1/tenant", tags=["admin"])

SettingsAdmin = Annotated[Principal, Depends(require_any(Permission.TENANT_SETTINGS))]


def settings_json(
    effective: Effective, plan: dict[str, Any] | None, retention: dict[str, Any]
) -> dict[str, Any]:
    return {
        "tenant": effective.tenant_id,
        "home": effective.home,
        # Effective values: stored for the tenant, else (home tenant) the environment, else the default.
        "platform": effective.platform_json(),
        "sources": dict(effective.sources),
        "editable": list(EDITABLE_KEYS),
        # Owned by the config repo (tenant.yaml): change them there.
        "config": effective.config.model_dump(),
        # The plan, its entitlements and the usage against them (TEMPA-071), as GET /v1/tenant/plan.
        "plan": plan,
        # The telemetry retention that applies, in days, and the plan's cap (TEMPA-285; null: no cap).
        "retention": retention,
    }


def retention_json(session: Session, settings: Settings, tenant_id: str) -> dict[str, Any]:
    applied = applied_retention.telemetry_retention(session, settings, tenant_id)
    cap = providers.active().entitlements.retention_cap(session, settings, tenant_id)
    # The home tenant runs the installation: no plan caps its retention.
    exempt = tenant_id == home_tenant(settings)
    return applied.model_dump() | {"plan_days": cap.days, "plan": cap.plan, "exempt": exempt}


def _settings_answer(session: Session, settings: Settings, tenant_id: str) -> dict[str, Any]:
    answer = settings_json(
        tenant_settings.load(session, settings, tenant_id),
        # The plan (TEMPA-071); null in Community, which has no plans (TEMPA-321).
        providers.active().entitlements.plan(session, settings, tenant_id),
        retention_json(session, settings, tenant_id),
    )
    # Strict mode for unregistered repos as it applies (TEMPA-290): the stored value, else the default.
    return answer | {"strict_repos": tenant_settings.strict_repos_of(session, tenant_id)}


def _refuse_beyond_plan(session: Session, settings: Settings, tenant_id: str, body: SettingsPatch) -> None:
    """422 when the telemetry retention asked for is longer than the plan's (TEMPA-285), naming the cap."""
    if body.telemetry_retention is None:
        return
    capped = providers.active().entitlements.retention_cap(session, settings, tenant_id)
    plan_name, cap = capped.plan, capped.days
    too_long = beyond_cap(body.telemetry_retention.model_dump(), cap)
    if too_long:
        asked = ", ".join(f"{key} {days}" for key, days in sorted(too_long.items()))
        raise HTTPException(
            422,
            f"the {plan_name} plan keeps telemetry for at most {cap} days ({asked} is longer); choose {cap} "
            "days or fewer, or change the plan",
        )


def _retention_details(body: SettingsPatch, change: Change) -> dict[str, Any]:
    """The retentions' part of the audit entry: the telemetry's (TEMPA-285) and the decision trail's (#678),
    the new days, or null when cleared."""
    details: dict[str, Any] = {}
    if "telemetry_retention" in change.set and body.telemetry_retention is not None:
        details["telemetry_retention"] = body.telemetry_retention.model_dump()
    if "telemetry_retention" in change.cleared:
        details["telemetry_retention"] = None
    if "decision_trail_retention_days" in change.set:
        details["decision_trail_retention_days"] = body.decision_trail_retention_days
    if "decision_trail_retention_days" in change.cleared:
        details["decision_trail_retention_days"] = None
    if "decision_trail_unlinked_retention_days" in change.set:
        details["decision_trail_unlinked_retention_days"] = body.decision_trail_unlinked_retention_days
    if "decision_trail_unlinked_retention_days" in change.cleared:
        details["decision_trail_unlinked_retention_days"] = None
    return details


def source_change_details(body: SettingsPatch, change: Change, keys: list[str]) -> dict[str, Any]:
    """What changed about the config source, for the audit log: kind, where, branch, folder and the secret's
    name; never a value (a source holds none) and never a git URL's path beyond its host."""
    details: dict[str, Any] = {"keys": keys, "cleared": [k for k in keys if k in change.cleared]}
    source = body.config_source
    if "config_source" in change.set and source is not None:
        details["kind"] = source.kind
        details["branch"] = source.branch
        if isinstance(source, GitSourceSettings):
            details |= {"host": source.host, "path": source.path or None, "auth": source.auth.type}
            details["secret"] = source.auth.secret
        else:
            details |= {
                "repo": source.repo,
                "overlay_repo": source.overlay_repo,
                "secret": source.secret_name,
            }
    if "git_known_hosts" in change.set and body.git_known_hosts is not None:
        details["git_known_hosts"] = len(body.git_known_hosts)
    return details


def _owner(principal: Principal) -> None:
    check(principal, Permission.TENANT_SETTINGS, (principal.tenant_id,))


def _refuse_lockout(policy: LoginPolicy | None, principal: Principal, settings: Settings) -> None:
    """409 when the new login policy (TEMPA-067; None: cleared, back to the defaults) would refuse the very
    sign-in that sets it, or take Microsoft away from the home tenant (its operators sign in with it)."""
    reason = lockout(
        policy or LoginPolicy(),
        principal.login_provider,
        principal.login_mfa,
        home=principal.tenant_id == home_tenant(settings),
    )
    if reason is not None:
        raise HTTPException(409, reason)


def _policy_details(before: dict[str, Any], after: Any, change: Change) -> dict[str, Any]:
    """The login policy's part of the audit entry (TEMPA-067): which of its keys changed and their new
    values (no secrets in a policy), so the audit log shows e.g. that MFA became required."""
    if "login_policy" not in change.set and "login_policy" not in change.cleared:
        return {}
    new = LoginPolicy.model_validate(after or {}).model_dump(mode="json")
    old = LoginPolicy.model_validate(before).model_dump(mode="json")
    changed = sorted(k for k in new if new[k] != old[k])
    return {"login_policy": {"changed": changed, "now": new}}


def _publishing_details(body: SettingsPatch, change: Change) -> dict[str, Any]:
    """How publishing changed, for the audit entry: the new approvals policy and pull request settings (no
    secrets in them), and which MCP endpoints have a url override now (names only: a url may carry a path or
    query the audit log does not need)."""
    details: dict[str, Any] = {}
    if "publish_approvals" in change.set and body.publish_approvals is not None:
        details["publish_approvals"] = body.publish_approvals.model_dump()
    if "config_pull_requests" in change.set and body.config_pull_requests is not None:
        details["config_pull_requests"] = body.config_pull_requests.model_dump()
    if "mcp_urls" in change.set and body.mcp_urls is not None:
        details["mcp_urls"] = sorted(body.mcp_urls)
    return details


@router.get("/settings")
def get_tenant_settings(
    principal: SettingsAdmin, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    _owner(principal)
    return _settings_answer(session, settings, principal.tenant_id)


def _prove_access(
    session: Session, settings: Settings, clients: Clients, tenant_id: str, source: ConfigSourceSettings
) -> None:
    """A `github` source is claimed only once Tempa can read its repos with the tenant's own credentials
    (TEMPA-235): naming a repo the tenant cannot read must not block the tenant that owns it."""
    wanted = [(source.repo, source.branch)]
    if source.overlay_repo:
        wanted.append((source.overlay_repo, source.overlay_branch))
    where = f"{source.repo}@{source.branch}"
    try:
        client = github_client(session, settings, kek_provider(settings), clients, tenant_id, source)
        for repo, branch in wanted:
            where = f"{repo}@{branch}"
            client.head(repo, branch)
    except Exception as exc:  # GitHub's refusal, a missing credential, the network: all the same here
        raise HTTPException(
            422,
            f"Tempa could not read {where} with this tenant's credentials ({failure(exc)}); a config "
            "source is set only once Tempa can read it",
        ) from None


@router.patch("/settings")
def update_tenant_settings(
    body: SettingsPatch,
    principal: SettingsAdmin,
    session: SessionDep,
    settings: SettingsDep,
    clients: ClientsDep,
) -> dict[str, Any]:
    _owner(principal)
    if "login_policy" in body.model_fields_set:
        _refuse_lockout(body.login_policy, principal, settings)
    _refuse_beyond_plan(session, settings, principal.tenant_id, body)
    tenant = ensure_tenant(session, principal.tenant_id)
    source = body.config_source
    stored_source = (tenant.platform_settings or {}).get("config_source")
    changed = isinstance(source, ConfigSourceSettings) and source.model_dump(mode="json") != stored_source
    names = tenant_settings.secret_names(session, tenant.id)
    # Without credentials `update` answers 422 itself; with them, the repo must be readable (TEMPA-235).
    if (
        changed
        and isinstance(source, ConfigSourceSettings)
        and tenant_settings.may_sync(tenant.id, settings, source, names)
    ):
        _prove_access(session, settings, clients, principal.tenant_id, source)
    before = dict((tenant.platform_settings or {}).get("login_policy") or {})
    try:
        change = tenant_settings.update(session, settings, tenant, body)
    except NeedsOwnCredentials as exc:
        raise HTTPException(422, str(exc)) from exc
    except RepoTaken as exc:
        raise HTTPException(409, str(exc)) from exc
    if change:
        audit.record(
            session,
            tenant_id=principal.tenant_id,
            actor=principal.actor,
            action=audit.Action.TENANT_SETTINGS_CHANGE,
            target=principal.tenant_id,
            details={"set": list(change.set), "cleared": list(change.cleared)}
            | _policy_details(before, tenant.platform_settings.get("login_policy"), change)
            | _publishing_details(body, change)
            | _retention_details(body, change),
        )
        source_keys = {"config_source", "git_known_hosts"} & {*change.set, *change.cleared}
        if source_keys:
            # TEMPA-079: where the config comes from, and which SSH host keys it trusts, in its own entry.
            audit.record(
                session,
                tenant_id=principal.tenant_id,
                actor=principal.actor,
                action=audit.Action.CONFIG_SOURCE_CHANGE,
                target=principal.tenant_id,
                details=source_change_details(body, change, sorted(source_keys)),
            )
        session.commit()
    return _settings_answer(session, settings, principal.tenant_id)


Exporter = Annotated[Principal, Depends(require_any(Permission.TENANT_EXPORT))]


@router.get("/export")
def export_tenant(principal: Exporter, session: SessionDep, settings: SettingsDep) -> StreamingResponse:
    """All of the caller's tenant's data as JSON (TEMPA-055, GDPR): for its platform owner, audited. The same
    file the operator's export gives; secrets as metadata only, telemetry not included."""
    check(principal, Permission.TENANT_EXPORT, (principal.tenant_id,))
    lifecycle.record_export(session, settings, principal.tenant_id, principal.actor, operator=False)
    return export_response(settings, principal.tenant_id, principal.actor)
