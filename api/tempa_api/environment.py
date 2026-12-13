"""tempa-api's settings leave the process's environment while it serves (threat model T-POL-6).

Tenants' Rego is evaluated in this process by regopy, whose `opa.runtime()` reads the live environment when a
rule runs. The validator and the engine refuse a module that uses it (`tempa_config.rego`); this is the layer
under those: should a builtin slip through, the database URL, the token secret and the secret store's KEK are
not there to read. `Settings` is loaded once (`get_settings` is cached) and nothing reads a setting from the
environment afterwards; subprocesses (git, opa) get an environment built for them. The settings of tempa-api's
modules (TEMPA-318) are loaded at the start too and leave the environment with the core's.
"""

import os
from collections.abc import Iterable, Iterator
from contextlib import contextmanager

from pydantic_settings import BaseSettings

from tempa_api.config import Settings


def setting_names(settings: type[BaseSettings]) -> set[str]:
    """The environment variables a settings class reads, lowercase: pydantic-settings reads `<PREFIX><FIELD>`
    in any case."""
    prefix = str(settings.model_config.get("env_prefix") or "").lower()
    return {prefix + name.lower() for name in settings.model_fields}


@contextmanager
def settings_out_of_environment(modules: Iterable[type[BaseSettings]] = ()) -> Iterator[None]:
    """Inside the block `os.environ` has none of the variables that are a field of `Settings` or of a module's
    settings class: all of them, so a new secret is covered without a list to keep. They come back at the end,
    for a process that starts the app again (tests)."""
    classes: list[type[BaseSettings]] = [Settings, *modules]
    names = set().union(*(setting_names(cls) for cls in classes))
    taken = {name: os.environ.pop(name) for name in list(os.environ) if name.lower() in names}
    try:
        yield
    finally:
        os.environ.update(taken)
