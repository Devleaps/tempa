"""Compiled policy modules: built per set of policy sources, named in the signed profile and served by hash
(TEMPA-123)."""

import hashlib
import json
import zlib
from collections.abc import Mapping
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tempa_api.config import Settings
from tempa_api.db.models import ConfigVersion, PolicyModule, Tenant
from tempa_api.profile.signing import verify_profile
from tempa_api.services import config_store, policy_modules
from tempa_api.services.publish import Origin, publish_bundle
from tempa_config import load_and_validate, wasm
from tempa_config.model import BundleDef
from tests.auth_helpers import auth
from tests.conftest import CONFIG_FIXTURE
from tests.test_signed_profiles import DATA_DEV, PUBLIC, TEST_KEY, device_token, get

needs_opa = pytest.mark.skipif(wasm.opa_binary() is None, reason="opa is not installed (CI installs it)")


@pytest.fixture
def keyed(settings: Settings) -> Settings:
    settings.signing_private_key = TEST_KEY["private_seed"]
    settings.signing_key_id = TEST_KEY["key_id"]
    settings.token_secret = "test-token-secret-0123456789abcdef-xyz"
    return settings


def fixture_bundles() -> Mapping[str, BundleDef]:
    model, issues = load_and_validate(CONFIG_FIXTURE)
    assert model is not None, issues
    return model.policies


def modules_in(db: Session, tenant: str = "devleaps") -> list[PolicyModule]:
    return list(db.scalars(select(PolicyModule).where(PolicyModule.tenant_id == tenant)))


@needs_opa
def test_profile_names_the_module_and_the_module_is_served(
    client: TestClient, keyed: Settings, published: ConfigVersion, db: Session
) -> None:
    token = device_token(client, db, keyed, DATA_DEV)
    profile = get(client, token, repo="github.com/devleaps/shop").json()
    assert verify_profile(profile, PUBLIC)  # the module's hash is signed with the rest
    module = profile["policies"]["wasm"]
    assert set(module) == {"sha256", "size", "abi", "opa", "entrypoints"}
    assert "universal/decisions" in module["entrypoints"]
    assert module["opa"] == wasm.opa_version(wasm.opa_binary() or "opa")

    response = client.get(f"/v1/policy/wasm/{module['sha256']}", headers=auth(token))
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/wasm"
    assert "immutable" in response.headers["cache-control"]
    assert response.content[:4] == b"\0asm"
    assert len(response.content) == module["size"]
    assert hashlib.sha256(response.content).hexdigest() == module["sha256"]

    # Built once: the next profile (another repo, same version) reuses it.
    assert get(client, token).json()["policies"]["wasm"] == module
    assert len(modules_in(db)) == 1


@needs_opa
def test_unknown_or_foreign_modules_are_not_served(
    client: TestClient, keyed: Settings, published: ConfigVersion, db: Session
) -> None:
    token = device_token(client, db, keyed, DATA_DEV)
    data = b"\0asm-other-tenant"
    digest = hashlib.sha256(data).hexdigest()
    db.add(Tenant(id="acme", name="Acme"))
    db.flush()
    db.add(
        PolicyModule(
            tenant_id="acme",
            source_hash="1" * 64,
            sha256=digest,
            size=len(data),
            abi="1.3",
            opa="1.22.0",
            entrypoints=[],
            data=zlib.compress(data),
        )
    )
    db.commit()
    assert client.get(f"/v1/policy/wasm/{digest}", headers=auth(token)).status_code == 404
    assert client.get(f"/v1/policy/wasm/{'f' * 64}", headers=auth(token)).status_code == 404
    assert client.get("/v1/policy/wasm/not-a-hash", headers=auth(token)).status_code == 422
    assert client.get(f"/v1/policy/wasm/{digest}").status_code == 401


def test_without_opa_profiles_carry_no_module(
    client: TestClient,
    keyed: Settings,
    published: ConfigVersion,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv(wasm.OPA_PATH_ENV, str(tmp_path / "no-opa"))
    token = device_token(client, db, keyed, DATA_DEV)
    profile = get(client, token).json()
    assert verify_profile(profile, PUBLIC)
    assert profile["policies"]["wasm"] is None
    assert modules_in(db) == []


@needs_opa
def test_a_rejected_build_is_remembered_not_retried(
    db: Session, published: ConfigVersion, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []

    def reject(modules: object, opa: object = None) -> wasm.PolicyModule:
        calls.append(modules)
        raise wasm.WasmBuildError([wasm.BuildProblem("universal/git.rego", 3, "nope")])

    bundles = fixture_bundles()
    monkeypatch.setattr(wasm, "build", reject)
    assert policy_modules.ensure(db, "devleaps", bundles) is None
    assert policy_modules.ensure(db, "devleaps", bundles) is None
    assert len(calls) == 1
    [row] = modules_in(db)
    assert row.sha256 is None and row.error == "nope"


@needs_opa
def test_publishing_builds_the_module(db: Session, published: ConfigVersion) -> None:
    bundle = config_store.bundle_from_dir(CONFIG_FIXTURE)
    tree = {f.path: f.data for f in bundle.files}
    tree["policies/universal/extra.rego"] = (
        b"package universal\n\nimport rego.v1\n\n"
        b'decisions[decision] if {\n\tinput.parsed.executable == "tac"\n'
        b'\tdecision := {"action": "allow"}\n}\n'
    )
    result = publish_bundle(
        db, "devleaps", config_store.bundle_from_files(tree), Origin(source="upload", ref="u1", actor="test")
    )
    assert result.published, result.issues
    [row] = modules_in(db)
    assert row.sha256 is not None and row.error is None
    module = policy_modules.read(db, "devleaps", row.sha256)
    assert module is not None and hashlib.sha256(module).hexdigest() == row.sha256
    count = db.scalar(select(func.count()).select_from(PolicyModule))
    assert count == 1
    assert json.dumps(row.entrypoints)  # stored as a JSON list


@needs_opa
def test_policies_opa_rejects_publish_as_valid_with_a_warning_and_no_module(
    client: TestClient, keyed: Settings, published: ConfigVersion, db: Session
) -> None:
    """The Devleaps config repo may still carry Rego that only regopy accepts: that must never stop a publish
    (dev and prd share the repo). The version goes live with a warning; profiles carry no module, so the CLI
    keeps asking /v1/decide."""
    bundle = config_store.bundle_from_dir(CONFIG_FIXTURE)
    tree = {f.path: f.data for f in bundle.files}
    tree["policies/universal/printenv.rego"] = (
        b"package universal\n\nimport rego.v1\n\n"
        b"# METADATA\n# title: printenv\n# description: Prints the environment.\n"
        b"# custom:\n#   decision: allow\n"
        b'decisions[decision] if {\n\tinput.parsed.executable == "printenv"\n'
        b'\tevery key, value in input.parsed.options {\n\t\tvalue != "PATH"\n\t}\n'
        b'\tdecision := {"action": "allow"}\n}\n'
    )
    result = publish_bundle(
        db, "devleaps", config_store.bundle_from_files(tree), Origin(source="upload", ref="u2", actor="test")
    )
    assert result.published
    assert [(i.level, i.file) for i in result.issues] == [("warning", "policies/universal/printenv.rego")]
    assert result.version.status == "live"
    [row] = modules_in(db)
    assert row.sha256 is None and row.error is not None and "key" in row.error

    token = device_token(client, db, keyed, DATA_DEV)
    profile = get(client, token).json()
    assert profile["version"] == "u2"
    assert verify_profile(profile, PUBLIC)
    assert profile["policies"]["wasm"] is None
