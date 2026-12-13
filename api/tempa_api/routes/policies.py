"""The policy editor on a config draft (TEMPA-087): Rego bundles, their unit tests and sample events.

`GET /v1/config/drafts/{id}/policies` lists the bundles (with the nodes that use each one and the issues in
its folder), `GET …/policies/{bundle}/files/{file}` reads one file for the editor, `POST …/policies` changes
them with operations (`tempa_config.policy_edit`) written into the draft's files, so the validator stays the
one judge, and `POST …/policies/test` runs the test runner (`services/policy_tests`): the bundles' Rego unit
tests with `opa test`, and sample events on the draft next to live, with a decision trace on request.
Reading and testing need `config.read` (and `profile.read` on the nodes the samples run against, as for a
preview); changing needs `config.edit` on the tenant node, as for the draft's files (`routes/drafts.py`).
"""

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from tempa_api.auth.deps import check
from tempa_api.auth.principal import Permission, Principal
from tempa_api.config import SettingsDep
from tempa_api.db import SessionDep
from tempa_api.db.models import ConfigDraft
from tempa_api.routes.drafts import Editor, Reader, _at_tenant, draft_json
from tempa_api.services import drafts, policy_tests
from tempa_api.services.config import live_model
from tempa_config.policy_edit import MAX_NAME, MAX_OPERATIONS, PolicyOperation
from tempa_config.samples import Sample

router = APIRouter(prefix="/v1/config/drafts", tags=["config"])


@router.get("/{draft_id}/policies")
def draft_policies(draft_id: str, principal: Reader, session: SessionDep) -> dict[str, Any]:
    """The draft's policy bundles: per bundle its files (rule, test, samples), library pack (read-only), the
    nodes whose `policies` setting names it (`used_by`) and the issues in its folder."""
    draft = drafts.get(session, principal.tenant_id, draft_id)
    return drafts.policies_of(session, draft)


@router.get("/{draft_id}/policies/{bundle}/files/{file:path}")
def draft_policy_file(
    draft_id: str, bundle: str, file: str, principal: Reader, session: SessionDep
) -> dict[str, Any]:
    """One file of a bundle for the editor: its text (`content`, null when it is not UTF-8 or too large),
    kind, whether it is read-only, and the issues on it by line."""
    draft = drafts.get(session, principal.tenant_id, draft_id)
    return drafts.policy_file_of(session, draft, bundle, file)


class PolicyEdit(BaseModel):
    operations: list[PolicyOperation] = Field(
        min_length=1,
        max_length=MAX_OPERATIONS,
        description=(
            "applied in order, as one change: create_bundle, put_policy_file, rename_policy_file, "
            "delete_policy_file, rename_bundle, delete_bundle, put_sample, delete_sample"
        ),
    )
    revision: int | None = Field(default=None, description="the draft's revision the change is based on")


@router.post("/{draft_id}/policies")
def edit_draft_policies(
    draft_id: str, body: PolicyEdit, principal: Editor, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    """Change the draft's policy bundles with operations; the answer is the draft (new revision, the
    validator's issues, the samples' regressions) with `applied` (a line per operation) and the new
    `policies`."""
    _at_tenant(principal, Permission.CONFIG_EDIT)
    draft, done = drafts.edit_policies(
        session, principal.tenant_id, draft_id, body.operations, principal.actor, revision=body.revision
    )
    return draft_json(session, settings, draft, files=True) | {
        "applied": done,
        "policies": drafts.policies_of(session, draft),
    }


class PolicyTest(BaseModel):
    bundle: str | None = Field(
        default=None, max_length=MAX_NAME, description="the bundle under test; null: every bundle"
    )
    node: str | None = Field(
        default=None,
        max_length=64,
        description="the node whose profile samples run against; default per sample (docs/policies.md)",
    )
    samples: list[Sample] = Field(
        default_factory=list,
        max_length=policy_tests.MAX_REQUEST_SAMPLES,
        description="sample events to try (samples.yaml's format)",
    )
    unit_tests: bool = Field(default=True, description="run the Rego unit tests (*_test.rego) with opa")
    saved_samples: bool = Field(default=True, description="run the bundle's samples.yaml too")
    trace: bool = Field(default=False, description="explain each decision: kind, path, bundles, commands")


@router.post("/{draft_id}/policies/test")
def test_draft_policies(
    draft_id: str, body: PolicyTest, principal: Reader, session: SessionDep
) -> dict[str, Any]:
    """Run the policy tests of a draft: Rego unit tests through `opa test` (skipped without opa), and sample
    events with the real engine against a node's profile, on the draft next to live (`passed`, `failed`,
    `ran`, `error`; `changed` when the draft decides differently). Read-only."""
    draft = drafts.get(session, principal.tenant_id, draft_id)
    answer = drafts.run_policy_tests(
        session,
        principal.tenant_id,
        draft,
        bundle=body.bundle,
        node=body.node,
        samples=body.samples,
        unit_tests=body.unit_tests,
        saved=body.saved_samples,
        trace=body.trace,
    )
    _check_nodes(principal, session, draft, answer["samples"])
    return answer


def _check_nodes(
    principal: Principal, session: Session, draft: ConfigDraft, results: list[dict[str, Any]]
) -> None:
    """`profile.read` on every node a sample ran against (its path in the draft, else live), as a preview
    needs. A node neither has gave no profile (the sample's result says so)."""
    model, _ = drafts.validate(principal.tenant_id, drafts.working_bundle(session, draft))
    live = live_model(session, principal.tenant_id)
    for node in sorted({r["node"] for r in results}):
        source = next((m for m in (model, live[1] if live else None) if m and node in m.nodes), None)
        if source is not None:
            check(principal, Permission.PROFILE_READ, tuple(source.nodes[node].path))
