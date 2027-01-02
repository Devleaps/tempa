import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.exceptions import RequestValidationError
from mcp.server.mcpserver import MCPServer

from tempa_api import __version__, access_log, status_report, timing
from tempa_api.config import get_settings
from tempa_api.environment import settings_out_of_environment
from tempa_api.licence.runtime import licence_loop
from tempa_api.licence.runtime import read as read_licence
from tempa_api.mcp_server import ChannelMiddleware, build_mcp, mcp_app, mcp_lifespan
from tempa_api.modules import loader
from tempa_api.modules.loader import load_modules
from tempa_api.ratelimit import RateLimiter, TenantOverrides
from tempa_api.routes import (
    asks,
    assets,
    audit,
    branding,
    config,
    config_tokens,
    context,
    decide,
    decision_trails,
    demo,
    device,
    discovery,
    domains,
    drafts,
    email_signin,
    exception_requests,
    fleet,
    github_app,
    guardrails,
    health,
    kill_list,
    kpis,
    library,
    logins,
    mcp_oauth,
    mcp_session,
    mcp_sign_in,
    members,
    nodes,
    notifications,
    onboarding,
    operator,
    overview,
    policies,
    privacy,
    profile,
    pull_requests,
    rollout,
    secrets,
    session_trails,
    signin,
    source_switch,
    status,
    tenant,
    trail_checks,
    tree,
    uploads,
    usage,
    work,
)
from tempa_api.secret_store import kek_provider
from tempa_api.security_headers import SecurityHeadersMiddleware
from tempa_api.services.approvals import ApprovalError
from tempa_api.services.audit_forwarding import forward_loop
from tempa_api.services.decision_trail import TrailError
from tempa_api.services.decision_trail import purge_loop as decision_trail_purge_loop
from tempa_api.services.domains import recheck_loop
from tempa_api.services.drafts import DraftError
from tempa_api.services.incidents import PublicStatusCache
from tempa_api.services.notification_jobs import notification_loop
from tempa_api.services.rollouts import RolloutError
from tempa_api.services.source_switch import SwitchError
from tempa_api.services.subscriptions import proposal_loop
from tempa_api.services.telemetry_retention import retention_loop
from tempa_api.services.tenant_status import StatusCache
from tempa_api.services.trail_check_sync import check_loop
from tempa_api.services.usage import metering_loop
from tempa_api.telemetry import issue as telemetry_tokens
from tempa_api.telemetry import routes as telemetry
from tempa_api.telemetry.unlisted import UnlistedAttributes
from tempa_api.tenancy import check_mode

log = logging.getLogger("tempa.api")


def create_app() -> FastAPI:
    # httpx logs every request URL at INFO; GitHub's tarball redirect carries a download token in its query.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    # uvicorn's access log prints the query string; invite and sign-in tokens travel there (access_log.py).
    access_log.install()
    # One line per ClickHouse query of the telemetry screens (#674), written even though uvicorn only
    # configures its own loggers.
    timing.install()
    public_url = get_settings().public_url
    holder: dict[str, MCPServer] = {}
    # Modules (TEMPA-318, docs/modules.md): found and checked now, so a broken one stops the start. A module
    # that needs a licence runs only with a valid one (TEMPA-323); the core never needs one.
    active = load_modules(read_licence(get_settings()), get_settings())

    # The core interfaces as the modules provide them, else Community's defaults (TEMPA-321).
    loader.install(active)
    # One tenant or many (TEMPA-322): many need a module with the multi-tenant lifecycle, or no start.
    check_mode(get_settings())

    @asynccontextmanager
    async def lifespan(served: FastAPI) -> AsyncIterator[None]:
        settings = get_settings()
        # The tenant secret store (TEMPA-053): a KEK that is set but malformed stops the start (InvalidKek,
        # naming the variable only), rather than running with the store silently off.
        kek_provider(settings)
        # Per tenant (TEMPA-052): each config source has its own interval, 0 turns its catch-up off. Always
        # on: a tenant's own credentials or a git source need no installation token (TEMPA-079).
        catch_up = asyncio.create_task(config.catch_up_loop(settings)) if settings.config_sync_loop else None
        # Verified domains (TEMPA-065): the periodic recheck of their DNS records; 0 hours turns it off.
        recheck = asyncio.create_task(recheck_loop(settings)) if settings.domain_recheck_hours > 0 else None
        # Library pack subscriptions (TEMPA-118): newer versions become update proposals; 0 turns it off.
        proposals = (
            asyncio.create_task(proposal_loop(settings)) if settings.library_proposal_hours > 0 else None
        )
        # Usage metering (TEMPA-072): yesterday and today, every tenant; idempotent, so replicas may overlap.
        metering = (
            asyncio.create_task(metering_loop(settings)) if settings.usage_metering_minutes > 0 else None
        )
        # Billing's loops (TEMPA-321): seats, dunning and plan changes with the cloud provider and Stripe;
        # none in Community.
        billing = [
            asyncio.create_task(loop, name=name) for name, loop in active.providers.billing.loops(settings)
        ]
        # Audit forwarding (TEMPA-133): only tenants that set a destination send anything; 0 turns it off.
        forward = asyncio.create_task(forward_loop(settings)) if settings.audit_forward_seconds > 0 else None
        # Notifications by e-mail (TEMPA-279): events become mails, the digest and alerts; 0 turns it off.
        notify = (
            asyncio.create_task(notification_loop(settings)) if settings.notification_seconds > 0 else None
        )
        # Retention purge (TEMPA-285): telemetry older than each tenant's retention; 0 turns it off.
        purge = (
            asyncio.create_task(retention_loop(settings))
            if settings.telemetry_retention_purge_hours > 0
            else None
        )
        # Decision trails (#678): trails older than each tenant's retention, audited; 0 turns it off.
        trails = (
            asyncio.create_task(decision_trail_purge_loop(settings))
            if settings.decision_trail_purge_hours > 0
            else None
        )
        # The decision trail check: only tenants that connected a Git host are looked at; 0 turns it off.
        checks = asyncio.create_task(check_loop(settings)) if settings.trail_check_seconds > 0 else None
        # Opt-in status reporting to Devleaps (TEMPA-346): only with a URL and a token; nothing is sent else.
        report = (
            asyncio.create_task(status_report.report_loop(settings, active), name="status_report")
            if status_report.configured(settings)
            else None
        )
        # Each module's loops (TEMPA-318), with the module's own settings, in the modules' order; not for a
        # module that its licence made read-only (TEMPA-323).
        module_loops = {
            f"{module.id}.{loop.__name__}": (
                module.id,
                asyncio.create_task(
                    loop(settings, active.settings.get(module.id)), name=f"{module.id}.{loop.__name__}"
                ),
            )
            for module in active.modules
            if active.licensing.writable(module.id)
            for loop in module.loops
        }

        def stop_read_only_loops() -> None:
            """After the daily licence read: a module that is no longer writable stops its loops."""
            for module_id, task in module_loops.values():
                if not active.licensing.writable(module_id) and not task.done():
                    log.warning("module %s is read-only under its licence: its loops stop", module_id)
                    task.cancel()

        # The licence, read again every day (TEMPA-323): a replaced file applies without a restart.
        licence_check = asyncio.create_task(
            licence_loop(settings, active.licensing, stop_read_only_loops), name="licence.check"
        )
        # The names of the loops billing, the modules and the status report started (tests read them).
        served.state.background_loops = [
            task.get_name()
            for task in (
                *billing,
                *(task for _, task in module_loops.values()),
                *([report] if report else []),
            )
        ]
        try:
            # The settings are loaded: while the app serves they are not in the environment, where a
            # tenant's Rego could read them (threat model T-POL-6, tempa_api/environment.py).
            with settings_out_of_environment(active.settings_classes()):
                async with mcp_lifespan(holder["mcp"]):
                    yield
        finally:
            for started in (*billing, *(task for _, task in module_loops.values())):
                started.cancel()
            tasks = (
                licence_check,
                catch_up,
                recheck,
                proposals,
                metering,
                forward,
                notify,
                purge,
                trails,
                checks,
                report,
            )
            for task in tasks:
                if task is not None:
                    task.cancel()

    app = FastAPI(title="tempa-api", version=__version__, lifespan=lifespan)
    app.add_middleware(ChannelMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)  # anti-framing and nosniff on every answer (TEMPA-129)
    # Server-Timing per ClickHouse query on the telemetry screens (#674).
    app.add_middleware(timing.ServerTimingMiddleware)
    app.state.rate_limiter = RateLimiter()  # telemetry ingest and the rate limits (TEMPA-054, TEMPA-056)
    app.state.tenant_overrides = TenantOverrides()
    app.state.tenant_statuses = StatusCache()  # suspended tenants, for ingest (TEMPA-055)
    app.state.unlisted_attributes = UnlistedAttributes()  # attributes ingest dropped as not listed (#648)
    app.state.public_status = PublicStatusCache()  # the public status page (TEMPA-131)
    app.include_router(health.router)
    app.include_router(status.router)  # the public status and the operators' incidents (TEMPA-131)
    app.include_router(status.operator_router)
    app.include_router(discovery.router)
    app.include_router(nodes.router)
    app.include_router(members.router)
    app.include_router(domains.router)
    app.include_router(audit.router)
    app.include_router(audit.tenant_router)  # export, verification and forwarding (TEMPA-133)
    app.include_router(kill_list.router)
    app.include_router(config.router)
    app.include_router(github_app.router)  # the GitHub App (TEMPA-080)
    app.include_router(drafts.router)  # config drafts (TEMPA-084)
    app.add_exception_handler(DraftError, drafts.draft_error)
    app.add_exception_handler(ApprovalError, drafts.approval_error)  # draft approvals (TEMPA-088)
    app.include_router(source_switch.router)  # switch the source of truth (TEMPA-090)
    app.include_router(pull_requests.router)  # Git tenants: a draft becomes a pull request (TEMPA-089)
    app.add_exception_handler(SwitchError, source_switch.switch_error)
    app.include_router(rollout.router)  # staged rollouts and kill switches (TEMPA-091)
    app.include_router(guardrails.router)  # the Guardrails page, read-only (gap audit 5.4 step 7)
    app.include_router(asks.router)  # the asks report on the Guardrails page (#679)
    app.add_exception_handler(RolloutError, rollout.rollout_error)
    app.include_router(context.router)  # the Context page: MCP endpoints per node (gap audit step 8)
    app.include_router(tree.router)  # the tree editor on drafts and the settings catalogue (TEMPA-085)
    app.include_router(assets.router)  # the asset editors on drafts (TEMPA-086)
    app.include_router(policies.router)  # the policy editor and test runner on drafts (TEMPA-087)
    app.include_router(uploads.router)  # config packages become drafts (TEMPA-082)
    app.include_router(device.router)
    app.include_router(email_signin.router)  # e-mail sign-in (TEMPA-063), before the provider routes
    app.include_router(mcp_oauth.router)  # MCP OAuth (TEMPA-092): its Entra routes before the provider routes
    app.include_router(signin.router)  # Google and GitHub sign-in (TEMPA-062)
    app.include_router(demo.router)
    app.include_router(profile.router)
    app.include_router(decide.router)
    app.include_router(fleet.router)
    app.include_router(notifications.router)  # a person's notification settings (TEMPA-279)
    app.include_router(kpis.router)
    app.include_router(work.router)
    app.include_router(exception_requests.router)  # My decisions and exception requests (TEMPA-278)
    app.include_router(tenant.router)
    app.include_router(onboarding.router)  # the first-run checklist (TEMPA-106)
    app.include_router(overview.router)  # what needs attention, per role (TEMPA-276)
    app.include_router(privacy.router)  # what the tenant's telemetry keeps (TEMPA-292)
    app.include_router(decision_trails.router)  # the agent's history per pull request (#678)
    app.include_router(session_trails.router)  # and of every session
    app.include_router(trail_checks.router)  # and whether a pull request's commits have one
    app.add_exception_handler(TrailError, decision_trails.trail_error)
    app.add_exception_handler(RequestValidationError, decision_trails.invalid_request)
    app.include_router(secrets.router)  # the tenant's encrypted secrets (TEMPA-053)
    app.include_router(config_tokens.router)  # config tokens for CI (TEMPA-083)
    app.include_router(operator.router)
    app.include_router(usage.router)  # usage metering (TEMPA-072): the tenant's own, and every tenant's
    app.include_router(usage.operator_router)
    app.include_router(branding.router)  # a tenant's branding (#676), set by its partner (the cloud module)
    app.include_router(library.router)  # the starter library (TEMPA-117)
    app.include_router(library.operator_router)
    app.include_router(mcp_session.router)
    app.include_router(mcp_sign_in.router)  # per-user sign-in to MCP servers (TEMPA-283)
    app.include_router(logins.router)  # the person's own logins, Add a login (TEMPA-212)
    app.include_router(telemetry.router)
    app.include_router(telemetry_tokens.router)
    # Each module's routes after the core's, so a core route keeps its path (TEMPA-318).
    app.state.modules = active
    for module in active.modules:
        # A module that needs a licence answers through the licence's gate (TEMPA-323): read-only after its
        # expiry and grace.
        gated = [Depends(loader.licence_gate(module.id))] if module.licence_name is not None else []
        for router in module.routers:
            app.include_router(router, dependencies=gated)
    # The Tempa MCP server at /mcp calls the routes above in-process (tech spec 10.1), the modules' tools too.
    registrations = [(m.id, m.mcp_tools) for m in active.modules if m.mcp_tools is not None]
    holder["mcp"] = build_mcp(app, public_url, registrations)
    # Every /mcp request is authenticated first (TEMPA-092): a 401 there leads clients to the OAuth metadata.
    app.router.routes.extend(mcp_app(holder["mcp"], public_url, app).routes)
    return app


app = create_app()
