"""The asset editors on a config draft (TEMPA-086): standards, skills with their files, commands, subagents
and MCP endpoint registrations.

`GET /v1/config/drafts/{id}/assets` lists them (with the nodes that name each one),
`GET …/assets/{kind}/{name}` reads one for its editor, `POST …/assets` changes them with operations
(`tempa_config.asset_edit`) that are written into the draft's files, so the validator stays the one judge.
Reading needs `config.read`, changing `config.edit` on the tenant node, as for the draft's files
(`routes/drafts.py`). `config.edit_content` there (standards owners, TEMPA-280) changes standards, skills,
commands and subagents only: not an MCP endpoint, and not a node's settings (so no rename or forced delete of
an asset a node names).
"""

from typing import Annotated, Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from tempa_api.auth.deps import forbidden
from tempa_api.config import SettingsDep
from tempa_api.db import SessionDep
from tempa_api.routes.drafts import Author, Reader, content_only, draft_json
from tempa_api.services import drafts
from tempa_api.services.drafts import content_refusal
from tempa_config.asset_edit import CONTENT_KINDS, LABEL, MAX_OPERATIONS, AssetKind, AssetOperation

router = APIRouter(prefix="/v1/config/drafts", tags=["config"])


@router.get("/{draft_id}/assets")
def draft_assets(
    draft_id: str,
    principal: Reader,
    session: SessionDep,
    kind: Annotated[AssetKind | None, Query()] = None,
) -> dict[str, Any]:
    """The draft's assets (or those of one kind): per asset its file(s), library pack (read-only),
    description, the nodes whose settings name it (`used_by`) and the validator's issues; and per kind its
    layout and the MCP endpoint form's schema."""
    draft = drafts.get(session, principal.tenant_id, draft_id)
    return drafts.assets_of(session, draft, kind)


@router.get("/{draft_id}/assets/{kind}/{name}")
def draft_asset(
    draft_id: str, kind: AssetKind, name: str, principal: Reader, session: SessionDep
) -> dict[str, Any]:
    """One asset for its editor: frontmatter fields and body (Markdown kinds), a skill's other files, an MCP
    endpoint's registration as form fields; the raw `content` and why it does not parse (`error`)."""
    draft = drafts.get(session, principal.tenant_id, draft_id)
    return drafts.asset_of(session, draft, kind, name)


class AssetEdit(BaseModel):
    operations: list[AssetOperation] = Field(
        min_length=1,
        max_length=MAX_OPERATIONS,
        description="applied in order, as one change: put_asset, rename_asset, delete_asset",
    )
    revision: int | None = Field(default=None, description="the draft's revision the change is based on")


@router.post("/{draft_id}/assets")
def edit_draft_assets(
    draft_id: str, body: AssetEdit, principal: Author, session: SessionDep, settings: SettingsDep
) -> dict[str, Any]:
    """Change the draft's assets with operations; the answer is the draft (new revision, the validator's
    issues) with `applied` (a line per operation) and the new `assets`."""
    limited = content_only(principal)
    other = next((op.kind for op in body.operations if op.kind not in CONTENT_KINDS), None)
    if limited and other is not None:
        raise forbidden(content_refusal(f"an {LABEL[other]}"))
    draft, done = drafts.edit_assets(
        session,
        principal.tenant_id,
        draft_id,
        body.operations,
        principal.actor,
        revision=body.revision,
        content_only=limited,
    )
    return draft_json(session, settings, draft, files=True) | {
        "applied": done,
        "assets": drafts.assets_of(session, draft),
    }
