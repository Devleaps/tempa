"""tempa-api's module interface (TEMPA-318, docs/modules.md).

A module adds routes, background loops, MCP tools, settings, tables and console menu items to tempa-api
without a change in the core: enterprise and cloud code live in their own repositories and are found through
the Python entry point group `tempa.modules`. Each entry point names a `Module` (or a function without
arguments that returns one).

The interface is versioned with `API_VERSION` (major.minor): a module built for another major version, or for
a newer minor version than this core has, is not loaded and says so in one log line. A module that is broken
(it does not import, is not a `Module`, has an invalid id, or its settings do not validate) stops the start.
"""

from collections.abc import Callable, Coroutine, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from fastapi import APIRouter
from pydantic_settings import BaseSettings
from sqlalchemy.orm import Session

from tempa_api.config import Settings
from tempa_api.providers import BillingHooks, Entitlements, TenantExtras, TenantLifecycle

if TYPE_CHECKING:
    from tempa_api.auth.principal import Principal
    from tempa_api.mcp_server import McpTools

API_VERSION = "1.6"
"""The module interface's version: a new major version breaks modules built for the previous one; a new minor
version only adds to the interface."""

ENTRY_POINT_GROUP = "tempa.modules"

Edition = Literal["community", "enterprise", "cloud"]
"""What an installation is (TEMPA-320): `community` without modules, `enterprise` with an enterprise module,
`cloud` with the cloud module."""
CORE_VERSION = "core"
"""A module's `version` when it ships inside the core image: discovery reports the server's version."""
EDITIONS: tuple[Edition, ...] = ("community", "enterprise", "cloud")
"""In order: the installation is the highest edition one of its modules declares."""


class ModuleError(RuntimeError):
    """A module that cannot load: tempa-api does not start."""


@dataclass(frozen=True)
class MenuItem:
    """An item a module adds to the console's menu. Only data here: tempa-web shows it when the module is
    active, the licence turns `feature` on (None: always) and the person has one of `roles` (empty: anyone
    signed in)."""

    section: str
    label: str
    href: str
    icon: str
    roles: tuple[str, ...] = ()
    feature: str | None = None


Loop = Callable[[Settings, BaseSettings | None], Coroutine[Any, Any, None]]
"""A background loop, started in the app's lifespan and cancelled at its end: it gets the core settings and
the module's own settings (None without a settings class), and runs until it is cancelled."""

McpRegistration = Callable[["McpTools"], None]
"""Adds a module's tools to the Tempa MCP server, with the helpers the core tools use (`McpTools`)."""


@dataclass(frozen=True)
class OverviewContext:
    """What a module's overview section gets (interface 1.4): the request's session (bound to the caller's
    tenant), the core settings, the caller, and whether a telemetry store is configured."""

    session: Session
    settings: Settings
    principal: "Principal"
    telemetry: bool


OverviewSection = Callable[[OverviewContext], dict[str, Any] | None]
"""A module's part of the tenant-wide overview (`GET /v1/overview` under the module's id): None when the
caller may not see it. It checks the caller itself, like a route."""

SettingsCheck = Callable[[Settings, BaseSettings | None], None]
"""Checks a module's loaded settings (None without a class) against the core's (interface 1.6); raises
ValueError with what is wrong, never the value."""

McpUrls = Callable[[BaseSettings | None], Mapping[str, str]]
"""The home tenant's MCP endpoint urls a module adds to the environment's (interface 1.5), from its loaded
settings (None without a settings class): `{<endpoint name>: <url>}`."""


@dataclass(frozen=True)
class Module:
    """What a module declares. Everything but the identity is optional.

    - `id`: lowercase letters, digits and `_`, starting with a letter; unique among the active modules.
    - `version`: the module's own version, reported in discovery.
    - `api_version`: the `API_VERSION` it was built for.
    - `routers`: included after the core's routes, in this order.
    - `loops`: background loops (`Loop`).
    - `mcp_tools`: adds tools to the MCP server (`McpRegistration`); a name the core or another module has
      already taken stops the start.
    - `settings`: a pydantic-settings class with an env prefix that starts with `TEMPA_`; loaded at the start
      (an invalid value stops it) and, like the core's settings, out of the environment while the app serves.
    - `migrations`: a folder of Alembic revisions, run by `alembic upgrade head` (or `heads`) after the
      core's, in the module's own version table `alembic_version_<id>`.
    - `menu`: console menu items (`MenuItem`).
    - `entitlements`, `tenants`, `billing` (interface 1.1): the core interfaces of `tempa_api.providers`
      this module provides instead of the Community defaults; one module per interface. `extras`
      (interface 1.6): `TenantExtras`, what the operators' console and the checklist show of plans,
      billing and partners.
    - `edition` (interface 1.2): `enterprise` or `cloud` when the module makes the installation that edition
      (None: an add-on that changes nothing); discovery reports the highest.
    - `features` (interface 1.2): the features this module adds, reported in discovery so clients show only
      what is there. A module that is not active under the licence adds none.
    - `licence_feature` (interface 1.3): the name the licence file (TEMPA-323, docs/licence.md) must list in
      its `modules` for this module to run. An `enterprise` module needs a licence under its own id when this
      is None; any other module needs none (the `cloud` module is Devleaps' own service).
    - `overview` (interface 1.4): the module's section of the tenant-wide overview (`OverviewSection`), under
      its id; a key the core has already stays the core's.
    - `grants_licences` (interface 1.4): this module licenses every module that needs a licence, without a
      licence file (Tempa Cloud: its plans and entitlements decide, TEMPA-324).
    - `mcp_urls` (interface 1.5): MCP endpoint urls of the home tenant this module adds to the environment's
      (`TEMPA_MCP_URLS` wins for an endpoint it names), from the module's settings (TEMPA-325).
    - `check` (interface 1.6): checks the module's settings against the core's when the app is created (a
      ValueError stops the start, like an invalid setting).
    """

    id: str
    version: str
    api_version: str
    routers: tuple[APIRouter, ...] = ()
    loops: tuple[Loop, ...] = ()
    mcp_tools: McpRegistration | None = None
    settings: type[BaseSettings] | None = None
    migrations: Path | None = None
    menu: tuple[MenuItem, ...] = ()
    entitlements: Entitlements | None = None
    tenants: TenantLifecycle | None = None
    billing: BillingHooks | None = None
    extras: TenantExtras | None = None
    edition: Edition | None = None
    features: tuple[str, ...] = ()
    licence_feature: str | None = None
    overview: OverviewSection | None = None
    grants_licences: bool = False
    mcp_urls: McpUrls | None = None
    check: SettingsCheck | None = None

    @property
    def licence_name(self) -> str | None:
        """What the licence must list for this module to run; None: it needs no licence."""
        if self.licence_feature is not None:
            return self.licence_feature
        return self.id if self.edition == "enterprise" else None

    @property
    def version_table(self) -> str:
        """The table that holds this module's Alembic revision, next to the core's `alembic_version`."""
        return f"alembic_version_{self.id}"
