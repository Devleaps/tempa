# Generated from schema/decision.json by `make schema`. Do not edit.

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Decision(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    decision: Literal["allow", "deny", "ask", "guidance", "defer"] = Field(
        ..., description="defer: no policy has an opinion, the harness's own permission system decides"
    )
    reason: str | None = Field(None, description="Shown to the developer and the agent")
    guidance: str | None = Field(None, description="Correction for the agent; returned as additional context")
    policy_ids: list[str] = Field(
        ..., description="Ids of the policies that produced this decision, for example universal/git"
    )
    bundle_version: str = Field(..., description="Config version of the bundles that were evaluated")
