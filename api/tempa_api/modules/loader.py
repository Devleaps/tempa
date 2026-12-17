"""Finding, checking and loading modules (TEMPA-318, docs/modules.md).

Modules come from the entry point group `tempa.modules` and from `register` (modules without a distribution of
their own, such as the test suite's). The order is deterministic: by id. The monorepo's modules are packages
of their own under `modules/` (TEMPA-324, TEMPA-325): `tempa-evidence` and `tempa-cloud`.
"""

import logging
import re
from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import lru_cache
from importlib.metadata import entry_points
from typing import Any

from fastapi import HTTPException, Request, status
from pydantic import ValidationError
from pydantic_settings import BaseSettings

from tempa_api import providers
from tempa_api.config import Settings
from tempa_api.environment import setting_names
from tempa_api.licence import Check
from tempa_api.licence.runtime import Licensing
from tempa_api.modules import (
    API_VERSION,
    CORE_VERSION,
    EDITIONS,
    ENTRY_POINT_GROUP,
    Edition,
    MenuItem,
    Module,
    ModuleError,
)
from tempa_api.providers import COMMUNITY, Providers

log = logging.getLogger("tempa.modules")

MODULE_ID = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
VERSION = re.compile(r"^(\d+)\.(\d+)$")
SETTINGS_PREFIX = "tempa_"

_registered: dict[str, Module] = {}


def register(module: Module) -> None:
    """Make a module known without an entry point; it is found by the next `discover`."""
    _registered[module.id] = module


def unregister(module_id: str) -> None:
    _registered.pop(module_id, None)


@contextmanager
def registered(*modules: Module) -> Iterator[None]:
    """The modules are known inside the block only (tests)."""
    for module in modules:
        register(module)
    try:
        yield
    finally:
        for module in modules:
            unregister(module.id)


@lru_cache
def _entry_point_modules() -> tuple[Module, ...]:
    """The installed modules, read once per process: the installed distributions do not change meanwhile."""
    found = []
    for point in sorted(entry_points(group=ENTRY_POINT_GROUP), key=lambda p: p.name):
        try:
            loaded = point.load()
            module = loaded() if callable(loaded) and not isinstance(loaded, Module) else loaded
        except Exception as exc:
            raise ModuleError(
                f"module entry point {point.name} ({point.value}) does not load: {exc}"
            ) from exc
        if not isinstance(module, Module):
            raise ModuleError(f"module entry point {point.name} ({point.value}) is not a tempa_api Module")
        found.append(module)
    return tuple(found)


def compatible(module: Module) -> bool:
    """Whether a module was built for this module interface: the same major version and no newer minor one.
    One log line when it is not."""
    match = VERSION.match(module.api_version)
    if match is None:
        raise ModuleError(f"module {module.id}: api_version {module.api_version!r} is not major.minor")
    major, minor = (int(part) for part in match.groups())
    core_major, core_minor = (int(part) for part in API_VERSION.split("."))
    if major == core_major and minor <= core_minor:
        return True
    log.error(
        "module %s %s is not loaded: built for module interface %s, this tempa-api has %s",
        module.id,
        module.version,
        module.api_version,
        API_VERSION,
    )
    return False


def discover() -> tuple[Module, ...]:
    """The modules to run, by id: installed and registered, without the ones built for another interface."""
    modules: dict[str, Module] = {}
    for module in (*_entry_point_modules(), *_registered.values()):
        if not MODULE_ID.match(module.id):
            raise ModuleError(f"module id {module.id!r} must be lowercase letters, digits and _")
        if module.id in modules and modules[module.id] is not module:
            raise ModuleError(f"two modules have the id {module.id}")
        modules[module.id] = module
    return tuple(module for _, module in sorted(modules.items()) if compatible(module))


def _load_settings(module: Module, taken: set[str]) -> BaseSettings | None:
    if module.settings is None:
        return None
    prefix = str(module.settings.model_config.get("env_prefix") or "").lower()
    if not prefix.startswith(SETTINGS_PREFIX):
        raise ModuleError(f"module {module.id}: its settings' env_prefix must start with TEMPA_")
    clash = setting_names(module.settings) & taken
    if clash:
        raise ModuleError(f"module {module.id}: settings {', '.join(sorted(clash))} are taken already")
    taken |= setting_names(module.settings)
    try:
        return module.settings()
    except ValidationError as exc:
        # Locations and messages only: an input value may be a secret.
        problems = "; ".join(
            f"{'.'.join(str(p) for p in error['loc'])}: {error['msg']}"
            for error in exc.errors(include_input=False, include_url=False)
        )
        raise ModuleError(f"module {module.id}: settings are not valid: {problems}") from None


def _provided(modules: tuple[Module, ...], kind: str, default: Any) -> Any:
    """The one module's provider of `kind` (an attribute of Module), else the Community default."""
    found = [(m.id, getattr(m, kind)) for m in modules if getattr(m, kind) is not None]
    if len(found) > 1:
        raise ModuleError(f"modules {' and '.join(i for i, _ in found)} both provide {kind}")
    return found[0][1] if found else default


def resolve_providers(modules: tuple[Module, ...]) -> Providers:
    """The core interfaces as the modules provide them, Community's defaults for the rest (TEMPA-321)."""
    return Providers(
        entitlements=_provided(modules, "entitlements", COMMUNITY.entitlements),
        tenants=_provided(modules, "tenants", COMMUNITY.tenants),
        billing=_provided(modules, "billing", COMMUNITY.billing),
        extras=_provided(modules, "extras", COMMUNITY.extras),
    )


@dataclass(frozen=True)
class ActiveModules:
    """The modules this app runs, with their loaded settings and the core interfaces they provide
    (`app.state.modules`)."""

    modules: tuple[Module, ...] = ()
    settings: Mapping[str, BaseSettings] = field(default_factory=dict)
    providers: Providers = COMMUNITY
    licensing: Licensing = field(default_factory=Licensing)
    """The licence and what each module needs from it (TEMPA-323); refreshed every day."""

    def settings_of(self, module_id: str) -> BaseSettings:
        try:
            return self.settings[module_id]
        except KeyError:
            raise ModuleError(f"module {module_id} is not active or has no settings") from None

    def settings_classes(self) -> tuple[type[BaseSettings], ...]:
        return tuple(m.settings for m in self.modules if m.settings is not None)

    def menu(self) -> tuple[MenuItem, ...]:
        return tuple(item for module in self.modules for item in module.menu)

    def edition(self) -> Edition:
        """The highest edition an active module declares; `community` without one."""
        declared = [m.edition for m in self.modules if m.edition is not None]
        return max(declared, key=EDITIONS.index, default="community")

    def edition_json(self, server_version: str) -> dict[str, Any]:
        """What discovery and `GET /v1/me` report (TEMPA-320): the edition, the active modules with their
        versions (a module inside the core image has the server's) and their licence state (TEMPA-323:
        `active`, `grace` or `read_only`), the features they add, sorted, and the licence's state and
        dates."""
        now = datetime.now(UTC)
        return {
            "edition": self.edition(),
            "modules": [
                {
                    "id": m.id,
                    "version": server_version if m.version == CORE_VERSION else m.version,
                    "licence": self.licensing.state(m.id, now),
                }
                for m in self.modules
            ],
            "features": sorted(self.features(now)),
            "licence": self.licensing.public_json(now),
        }

    def running(self, now: datetime | None = None) -> tuple[Module, ...]:
        """The modules that run now: loaded, and not turned inactive by a licence the daily read found."""
        return tuple(m for m in self.modules if self.licensing.state(m.id, now) != "inactive")

    def features(self, now: datetime | None = None) -> set[str]:
        """The features the running modules add (TEMPA-320): what the licence turns on."""
        return {feature for m in self.running(now) for feature in m.features}

    def menu_json(self, roles: Collection[str], now: datetime | None = None) -> list[dict[str, Any]]:
        """The modules' console menu items this person sees (TEMPA-319), in the modules' order: the module
        runs (TEMPA-323: its licence lets it), the licence turns the item's `feature` on (it is among the
        running modules' features; None: always), and the person holds one of its `roles` (none: anyone signed
        in).
        `read_only`: the module's licence ended, its pages only read."""
        features = self.features(now)
        held = set(roles)
        shown = []
        for module in self.running(now):
            state = self.licensing.state(module.id, now)
            for item in module.menu:
                if item.feature is not None and item.feature not in features:
                    continue
                if item.roles and not held & set(item.roles):
                    continue
                shown.append(
                    {
                        "module": module.id,
                        "section": item.section,
                        "label": item.label,
                        "href": item.href,
                        "icon": item.icon,
                        "read_only": state == "read_only",
                    }
                )
        return shown


_installed: list[ActiveModules] = []


def install(active: ActiveModules) -> None:
    """The modules of the app `create_app` made last, and the core interfaces they provide."""
    _installed[:] = [active]
    providers.install(active.providers)


def installed() -> ActiveModules:
    """The modules `install` made active; an error before any app was created (no silent Community)."""
    if not _installed:
        raise RuntimeError("no modules installed: create the app (tempa_api.main.create_app) first")
    return _installed[0]


def module_mcp_urls() -> dict[str, str]:
    """The MCP endpoint urls the installed modules add to the environment's (interface 1.5), in the modules'
    order (the first to name an endpoint wins); none before an app was created."""
    if not _installed:
        return {}
    active = _installed[0]
    urls: dict[str, str] = {}
    for module in active.modules:
        if module.mcp_urls is not None:
            for name, url in module.mcp_urls(active.settings.get(module.id)).items():
                urls.setdefault(name, url)
    return urls


def tenant_lifecycle_module() -> str | None:
    """The id of the active module that provides the tenant lifecycle, which makes many tenants possible
    (TEMPA-322: Tempa Cloud's `cloud` module), else None. Without an app (a command on a pod, such as
    `python -m tempa_api.restore`) the modules it would load."""
    modules = _installed[0].modules if _installed else discover()
    return next((m.id for m in modules if m.tenants is not None), None)


def licensed(modules: tuple[Module, ...], licence: Check, now: datetime) -> tuple[Module, ...]:
    """The modules the licence lets run (TEMPA-323): every module that needs none, and the ones it lists from
    `not_before` on (read-only after expiry and grace, but loaded). Any other is left out with one log
    line."""
    running = []
    for module in modules:
        name = module.licence_name
        if name is not None and licence.module_state(name, now) == "inactive":
            log.error("module %s %s is not loaded: %s", module.id, module.version, licence.reason(name, now))
            continue
        running.append(module)
    return tuple(running)


def licence_names(modules: tuple[Module, ...]) -> dict[str, str | None]:
    """What the licence must list for each module (None: it needs none). A module that grants licences
    (`grants_licences`, Tempa Cloud) makes every other need none: its plans decide instead (TEMPA-324)."""
    if any(m.grants_licences for m in modules):
        return {m.id: None for m in modules}
    return {m.id: m.licence_name for m in modules}


def load_modules(licence: Check | None = None, settings: Settings | None = None) -> ActiveModules:
    """Discover the modules the licence lets run and load their settings; raises ModuleError for a broken
    module. Without a licence (None) the modules that need one are left out, unless a module that grants
    licences (the cloud module) is installed too. With the core's `settings`, each module's `check` runs."""
    check = licence or Check()
    found = discover()
    granted = any(m.grants_licences for m in found)
    modules = found if granted else licensed(found, check, datetime.now(UTC))
    taken = setting_names(Settings)
    loaded = {}
    for module in modules:
        value = _load_settings(module, taken)
        if value is not None:
            loaded[module.id] = value
        if settings is not None and module.check is not None:
            try:
                module.check(settings, value)
            except ValueError as exc:
                raise ModuleError(f"module {module.id}: settings are not valid: {exc}") from None
    providers = resolve_providers(modules)
    for module in modules:
        log.info("module %s %s loaded", module.id, module.version)
    licensing = Licensing(check, licence_names(modules))
    return ActiveModules(modules=modules, settings=loaded, providers=providers, licensing=licensing)


SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def licence_gate(module_id: str) -> Callable[[Request], None]:
    """A dependency on every route of a module that needs a licence (TEMPA-323): read-only after the licence
    expired and its grace ended (403 to every change, reads work), and 403 for everything when the licence
    the daily read found no longer lets it run."""

    def gate(request: Request) -> None:
        active: ActiveModules = request.app.state.modules
        state = active.licensing.state(module_id)
        if state == "inactive":
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                f"The {module_id} module has no valid licence: {active.licensing.reason(module_id)}.",
            )
        if state == "read_only" and request.method not in SAFE_METHODS:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                f"The {module_id} module is read-only: {active.licensing.reason(module_id)}. You can still "
                "read; ask your platform team to install a new Tempa licence to make changes.",
            )

    return gate


def settings_dependency(module_id: str) -> Callable[[Request], BaseSettings]:
    """A FastAPI dependency for a module's routes: the module's settings as this app loaded them."""

    def dependency(request: Request) -> BaseSettings:
        active: ActiveModules = request.app.state.modules
        return active.settings_of(module_id)

    return dependency
