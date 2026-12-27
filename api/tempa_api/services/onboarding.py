"""First-run onboarding for a new tenant's platform owner (TEMPA-106, TEMPA-255, docs/onboarding.md).

Six steps in the order an admin needs them, each **derived from real data**, never stored. First what pays
off fastest and needs nobody else (Tempa on your own laptop and its first decision, about ten minutes, the
baseline is live already), then what brings the team in:

- `install_and_login`: a device of the tenant is logged in (not revoked) and reported the harness it runs in
  (its heartbeat);
- `first_decision`: `POST /v1/decide` answered a call of the tenant (the decide tally, TEMPA-072), which only
  a device token makes;
- `own_baseline`: a config version was published beyond the initial setup (a starter pack subscribed, a
  standard added in the UI, an upload or a config repo push);
- `add_teams`: the tree has a node below the tenant node;
- `invite_developers`: an invite was sent (and not revoked), anyone at a verified e-mail domain may join, or
  a second person was admitted;
- `choose_plan`: a plan was put on the tenant (by billing, an operator or its partner), or someone else
  manages it: the tenant's partner pays for it, or the installation is dedicated to the tenant.

Connecting a directory (Entra) is not a step: operators assign directories today.

Only the dismissal is stored (`tenants.onboarding_dismissed_at` and `_by`, migration 0046): it is a person's
choice, not a fact Tempa can derive. The install commands per harness come from the CLI's own `tempa setup`
(`harness_setup.json`, generated from `client/src/setup.ts`), so the checklist never disagrees with it.
"""

from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tempa_api import providers
from tempa_api.config import Settings
from tempa_api.db.models import (
    ConfigDraft,
    ConfigVersion,
    DecideTally,
    Device,
    Invitation,
    LibrarySubscription,
    Node,
    Repo,
    Tenant,
    TenantDomain,
    User,
)
from tempa_api.services.devices import group_logins
from tempa_api.tenancy import pinned_tenant

SETUP_FILE = Path(__file__).parents[1] / "harness_setup.json"

STEPS = (
    "install_and_login",
    "first_decision",
    "own_baseline",
    "add_teams",
    "invite_developers",
    "choose_plan",
)


class HarnessSetup(BaseModel):
    id: str
    name: str
    support: str
    commands: list[str]
    next: str | None = None


class SetupFile(BaseModel):
    install_path: str
    harnesses: list[HarnessSetup]


@lru_cache
def harness_setup() -> SetupFile:
    """The install commands per harness, as `tempa setup` prints them (generated from the CLI)."""
    return SetupFile.model_validate_json(SETUP_FILE.read_text(encoding="utf-8"))


@dataclass(frozen=True)
class Facts:
    """What the checklist is derived from: counts and dates only, nobody's name or address."""

    devices: int
    harnesses: tuple[str, ...]
    live: bool
    """A config version is live."""
    published_versions: int
    """Published config versions other than the tenant's initial setup."""
    packs: tuple[str, ...]
    """Library packs the tenant subscribes to (pending or active)."""
    decide_calls: int
    first_decision_on: date | None
    teams: int
    """Nodes below the tenant node."""
    repos: int
    people: int
    """Admitted people (not waiting for an invite or a join approval)."""
    invites: int
    """Invites sent and not revoked."""
    domain_join: bool
    """People at a verified e-mail domain may join (or ask to)."""
    plan_name: str
    """The plan that applies (the catalogue's default when none was chosen)."""
    plan_chosen: bool
    plan_managed_by: str | None
    """`partner` (it pays for the tenant) or `installation` (dedicated to the tenant); None: the tenant."""
    dismissed_at: datetime | None
    dismissed_by: str | None


def _count(session: Session, query: Any) -> int:
    return int(session.scalar(select(func.count()).select_from(query.subquery())) or 0)


def _managed_by(settings: Settings, tenant: Tenant) -> str | None:
    if tenant.partner_id is not None and tenant.billed_to == "partner":
        return "partner"
    if pinned_tenant(settings) == tenant.id:
        return "installation"
    return None


def facts(session: Session, settings: Settings, tenant: Tenant) -> Facts:
    """Read the facts of one tenant; the session is bound to it (row-level security scopes every query)."""
    tenant_id = tenant.id
    logins = session.scalars(
        select(Device)
        .join(User, User.id == Device.user_id)
        .where(User.tenant_id == tenant_id, Device.revoked_at.is_(None))
    ).all()
    initial = select(ConfigDraft.published_version_id).where(
        ConfigDraft.tenant_id == tenant_id,
        ConfigDraft.published_version_id.is_not(None),
        ConfigDraft.origin["kind"].astext == "initial",
    )
    published = select(ConfigVersion.id).where(
        ConfigVersion.tenant_id == tenant_id,
        ConfigVersion.published_at.is_not(None),
        ConfigVersion.id.not_in(initial),
    )
    packs = session.scalars(
        select(LibrarySubscription.pack_id)
        .where(
            LibrarySubscription.tenant_id == tenant_id, LibrarySubscription.status.in_(("pending", "active"))
        )
        .order_by(LibrarySubscription.pack_id)
    ).all()
    calls, first_day = session.execute(
        select(func.coalesce(func.sum(DecideTally.calls), 0), func.min(DecideTally.day)).where(
            DecideTally.tenant_id == tenant_id
        )
    ).one()
    joinable = select(TenantDomain.id).where(
        TenantDomain.tenant_id == tenant_id,
        TenantDomain.status == "verified",
        TenantDomain.join_policy != "off",
    )
    # The plan step is the cloud module's (TEMPA-320): without plans there is none (`checklist`, `plans`).
    plan = providers.active().extras.plan_ref(settings, tenant.plan) or {"name": "", "assigned": False}
    return Facts(
        devices=len(group_logins(logins)),
        harnesses=tuple(sorted({login.harness for login in logins if login.harness})),
        live=tenant.live_config_version_id is not None,
        published_versions=_count(session, published),
        packs=tuple(packs),
        decide_calls=int(calls),
        first_decision_on=first_day,
        teams=_count(session, select(Node.id).where(Node.tenant_id == tenant_id, Node.kind != "tenant")),
        repos=_count(session, select(Repo.id).where(Repo.tenant_id == tenant_id)),
        people=_count(
            session, select(User.id).where(User.tenant_id == tenant_id, User.pending_since.is_(None))
        ),
        invites=_count(
            session,
            select(Invitation.id).where(Invitation.tenant_id == tenant_id, Invitation.status != "revoked"),
        ),
        domain_join=_count(session, joinable) > 0,
        plan_name=plan["name"],
        plan_chosen=bool(plan["assigned"]),
        plan_managed_by=_managed_by(settings, tenant),
        dismissed_at=tenant.onboarding_dismissed_at,
        dismissed_by=tenant.onboarding_dismissed_by,
    )


def _n(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def _install(found: Facts, setup: SetupFile, endpoint: str, tenant_id: str) -> dict[str, Any]:
    names = {h.id: h.name for h in setup.harnesses}
    logged_in = f"{_n(found.devices, 'device', 'devices')} logged in"
    if found.harnesses:
        detail = f"Connected: {', '.join(names.get(h, h) for h in found.harnesses)}. {logged_in}."
    elif found.devices:
        detail = f"{logged_in}; no harness has reported yet. Start a session in your harness."
    else:
        detail = (
            "Install Tempa's plugin in your coding harness and log in once; every harness uses that login."
        )
    return {
        "id": "install_and_login",
        "title": "Install Tempa and log in on your laptop",
        "done": bool(found.harnesses),
        "detail": detail,
        "harnesses": [h.model_dump() for h in setup.harnesses if h.support == "supported" and h.commands],
        "commands": ["tempa setup", "tempa setup --yes"],
        "login": ["/tempa:login", f"tempa login --endpoint {endpoint} --tenant {tenant_id}"],
        "link": "/get-started",
        "docs": "/docs/install",
    }


def _first_decision(found: Facts) -> dict[str, Any]:
    done = found.decide_calls > 0 and found.first_decision_on is not None
    return {
        "id": "first_decision",
        "title": "See your first decision",
        "done": done,
        "detail": (
            f"{_n(found.decide_calls, 'decision', 'decisions')} since {found.first_decision_on.isoformat()}."
            if done and found.first_decision_on
            else "Open a repo in your harness and let the agent run a shell command."
        ),
        "link": "/insights",
    }


def _own_baseline(found: Facts) -> dict[str, Any]:
    if found.published_versions:
        versions = _n(found.published_versions, "config version", "config versions")
        detail = f"{versions} published since setup."
    elif found.live:
        detail = (
            "The baseline from setup is live. Add a starter pack or a standard of your own, and publish it."
        )
    else:
        detail = "No configuration published yet. Add a starter pack, publish a draft, or connect a Git repo."
    return {
        "id": "own_baseline",
        "title": "Make the baseline your own",
        "done": found.published_versions > 0,
        "detail": detail,
        "packs": list(found.packs),
        "link": "/catalogue/library",
    }


def _teams(found: Facts) -> dict[str, Any]:
    return {
        "id": "add_teams",
        "title": "Add your teams",
        "done": found.teams > 0,
        "detail": (
            f"Your tree has {_n(found.teams, 'team or unit', 'teams or units')} and "
            f"{_n(found.repos, 'repo', 'repos')}."
            if found.teams
            else "Add your teams and their repos to the tree, so each repo gets its team's setup."
        ),
        "link": "/teams",
    }


def _people(found: Facts) -> dict[str, Any]:
    done = found.invites > 0 or found.domain_join or found.people > 1
    parts = [f"{_n(found.people, 'person', 'people')} in your organisation"]
    if found.invites:
        parts.append(f"{_n(found.invites, 'invite', 'invites')} sent")
    if found.domain_join:
        parts.append("people with your e-mail domain can join")
    return {
        "id": "invite_developers",
        "title": "Invite your developers",
        "done": done,
        "detail": (
            "; ".join(parts) + "."
            if done
            else "Invite people by e-mail, or let people with your verified e-mail domain join."
        ),
        "link": "/people",
    }


def _plan(found: Facts) -> dict[str, Any]:
    if found.plan_managed_by == "partner":
        detail = "Your partner pays for your plan."
    elif found.plan_managed_by == "installation":
        detail = "This installation is dedicated to your organisation: your plan is part of your contract."
    elif found.plan_chosen:
        detail = f"On the {found.plan_name} plan."
    else:
        detail = f"On the {found.plan_name} plan until you choose one. Compare the plans and their limits."
    return {
        "id": "choose_plan",
        "title": "Choose a plan",
        "done": found.plan_chosen or found.plan_managed_by is not None,
        "detail": detail,
        "link": "/settings/plan",
    }


def checklist(
    found: Facts, *, tenant_id: str, public_url: str, setup: SetupFile | None = None, plans: bool = True
) -> dict[str, Any]:
    """The checklist from the facts (pure): every step with whether it is done, why, and where to do it.
    Without plans on the installation (`plans` False: Community, TEMPA-320) there is no plan to choose."""
    setup = setup or harness_setup()
    steps = [
        _install(found, setup, public_url.rstrip("/"), tenant_id),
        _first_decision(found),
        _own_baseline(found),
        _teams(found),
        _people(found),
        *([_plan(found)] if plans else []),
    ]
    done = sum(1 for s in steps if s["done"])
    return {
        "tenant": tenant_id,
        "install_path": setup.install_path,
        "steps": steps,
        "done": done,
        "total": len(steps),
        "complete": done == len(steps),
        "dismissed": found.dismissed_at is not None,
        "dismissed_at": found.dismissed_at.isoformat() if found.dismissed_at else None,
        "dismissed_by": found.dismissed_by,
    }
