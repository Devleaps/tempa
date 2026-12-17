"""The tree editor on a config draft (TEMPA-085) and the settings catalogue.

`GET /v1/config/drafts/{id}/tree` reads the draft's tree as structured data, `POST` changes it with
operations (`tempa_config.tree_edit`) that are written as YAML into the draft's files, so the validator stays
the one judge; `GET /v1/config/settings-catalogue` describes every setting for forms and tools. Reading needs
`config.read`, changing `config.edit` on the tenant node, as for the draft's files (`routes/drafts.py`).
"""

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from tempa_api.auth.principal import Permission
from tempa_api.config import SettingsDep
from tempa_api.db import SessionDep
from tempa_api.routes.drafts import Editor, Reader, _at_tenant, draft_json
from tempa_api.services import drafts
from tempa_config.catalogue import catalogue_json
from tempa_config.tree_edit import MAX_OPERATIONS, Operation

router = APIRouter(prefix="/v1/config", tags=["config"])


@router.get("/settings-catalogue")
def settings_catalogue(principal: Reader) -> dict[str, Any]:
    """Every setting with its shape (list, object or value), allowed modes, value schema, default and docs
    link, what each mode lets the levels below do, and the node kinds and roles."""
    return catalogue_json()


@router.get("/drafts/{draft_id}/tree")
def draft_tree(draft_id: str, principal: Reader, session: SessionDep) -> dict[str, Any]:
    """The draft's tree: every node with its kind, name, parent, repos, group bindings and the settings its
    file sets, the validator's issues per node, and the asset names the list settings can use."""
    draft = drafts.get(session, principal.tenant_id, draft_id)
    return drafts.tree_of(session, principal.tenant_id, draft)


class TreeEdit(BaseModel):
    operations: list[Operation] = Field(
        min_length=1,
        max_length=MAX_OPERATIONS,
        description=(
            "applied in order, as one change: add_node, update_node, move_node, delete_node, set_setting"
        ),
    )
    revision: int | None = Field(default=None, description="the draft's revision the change is based on")


@router.post("/drafts/{draft_id}/tree")
def edit_draft_tree(
    draft_id: str, body: TreeEdit, principal: Editor, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    """Change the draft's tree with operations; the answer is the draft (new revision, the validator's issues)
    with `applied` (a line per operation) and the new `tree`."""
    _at_tenant(principal, Permission.CONFIG_EDIT)
    draft, done = drafts.edit_tree(
        session, principal.tenant_id, draft_id, body.operations, principal.actor, revision=body.revision
    )
    return draft_json(session, settings, draft, files=True) | {
        "applied": done,
        "tree": drafts.tree_of(session, principal.tenant_id, draft),
    }
