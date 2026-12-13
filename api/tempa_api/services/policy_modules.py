"""Policy modules (TEMPA-123): a config version's policy bundles compiled to one WebAssembly module, which the
CLI downloads by hash and evaluates locally (docs/policies.md, "Local evaluation").

Built with `opa build -t wasm` (`tempa_config.wasm`) when a version is published and, for versions published
before or without `opa`, on first use; cached per tenant in `policy_modules`, keyed by the sha256 of the
sources, the OPA version and the build format, so versions with the same policies share one module. A build
OPA rejects is kept with its error and not retried: the version is still valid and live (the validator only
warns), its profiles carry `policies.wasm: null` and the CLI asks `/v1/decide`. Without `opa`, nothing is
built, with the same effect.
"""

import hashlib
import logging
import subprocess
import zlib
from collections.abc import Mapping
from functools import lru_cache

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, undefer

from tempa_api.db.models import PolicyModule
from tempa_api.schema.profile import PolicyWasm
from tempa_config import wasm
from tempa_config.model import BundleDef

log = logging.getLogger(__name__)

MAX_ERROR = 4000


def modules_of(bundles: Mapping[str, BundleDef]) -> dict[str, str]:
    """The Rego modules of a config's bundles, by path under `policies/`: what the Python engine loads too."""
    return {f"{b.name}/{name}": source for b in bundles.values() for name, source in b.files.items()}


@lru_cache(maxsize=4)
def _version(binary: str) -> str:
    return wasm.opa_version(binary)


@lru_cache(maxsize=1)
def _warn_no_opa() -> None:
    log.warning("policy modules: no opa binary (%s), profiles carry no module", wasm.OPA_PATH_ENV)


def ensure(session: Session, tenant_id: str, bundles: Mapping[str, BundleDef]) -> PolicyModule | None:
    """The built module of `bundles`, building and storing it when this tenant has none yet (flushed, the
    caller commits). None without bundles, without `opa`, or when OPA rejected them."""
    if not bundles:
        return None
    binary = wasm.opa_binary()
    if binary is None:
        _warn_no_opa()
        return None
    try:
        version = _version(binary)
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("policy modules: cannot run %s: %s", binary, exc)
        return None
    modules = modules_of(bundles)
    key = wasm.source_hash(modules, version)
    row = session.get(PolicyModule, (tenant_id, key))
    if row is None:
        row = _build(session, tenant_id, key, modules, binary, version)
    return row if row is not None and row.sha256 else None


def _build(
    session: Session, tenant_id: str, key: str, modules: dict[str, str], binary: str, version: str
) -> PolicyModule | None:
    values: dict[str, object]
    try:
        built = wasm.build(modules, binary)
    except wasm.WasmBuildError as exc:
        log.warning("policy modules: %s's policies do not build to WebAssembly: %s", tenant_id, exc)
        values = {"error": str(exc)[:MAX_ERROR] or "opa build failed", "entrypoints": []}
    except (OSError, subprocess.SubprocessError) as exc:
        # Not the sources' fault (a timeout, a broken binary): try again next time.
        log.warning("policy modules: opa build failed for %s: %s", tenant_id, exc)
        return None
    else:
        values = {
            "sha256": built.sha256,
            "size": len(built.wasm),
            "abi": built.abi,
            "entrypoints": list(built.entrypoints),
            "data": zlib.compress(built.wasm, 6),
        }
        log.info("policy modules: built %s for %s (%d bytes)", built.sha256[:12], tenant_id, len(built.wasm))
    session.execute(
        insert(PolicyModule)
        .values(tenant_id=tenant_id, source_hash=key, opa=version, **values)
        .on_conflict_do_nothing()
    )
    session.flush()
    return session.get(PolicyModule, (tenant_id, key))


def descriptor(row: PolicyModule) -> PolicyWasm:
    """What the signed profile says about the module (`policies.wasm`)."""
    assert row.sha256 is not None and row.size is not None
    return PolicyWasm(
        sha256=row.sha256, size=row.size, abi=row.abi or "unknown", opa=row.opa, entrypoints=row.entrypoints
    )


def read(session: Session, tenant_id: str, sha256: str) -> bytes | None:
    """The module with this hash, of this tenant (the session's row-level security agrees), verified."""
    row = session.scalar(
        select(PolicyModule)
        .options(undefer(PolicyModule.data))
        .where(PolicyModule.tenant_id == tenant_id, PolicyModule.sha256 == sha256)
        .limit(1)
    )
    if row is None or row.data is None:
        return None
    data = zlib.decompress(row.data)
    if hashlib.sha256(data).hexdigest() != sha256:
        raise ValueError(f"policy module {sha256} does not match its content")
    return data
