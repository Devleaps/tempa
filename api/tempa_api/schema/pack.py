# Generated from schema/pack.json by `make schema`. Do not edit.

from __future__ import annotations

from datetime import date as date_aliased
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, RootModel


class Semver(RootModel[str]):
    root: str = Field(
        ...,
        description="A semantic version without build metadata, for example 1.2.0 or 2.0.0-rc.1",
        max_length=64,
        pattern="^(0|[1-9]\\d*)\\.(0|[1-9]\\d*)\\.(0|[1-9]\\d*)(-[0-9A-Za-z-]+(\\.[0-9A-Za-z-]+)*)?$",
    )


class Change(RootModel[str]):
    root: str = Field(..., max_length=2000, min_length=1)


class ChangelogEntry(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    version: str = Field(
        ...,
        description="A semantic version without build metadata, for example 1.2.0 or 2.0.0-rc.1",
        max_length=64,
        pattern="^(0|[1-9]\\d*)\\.(0|[1-9]\\d*)\\.(0|[1-9]\\d*)(-[0-9A-Za-z-]+(\\.[0-9A-Za-z-]+)*)?$",
    )
    date: date_aliased | None = None
    changes: list[Change] = Field(..., min_length=1)


class PackRequires(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    tempa: Semver | None = Field(None, description="The oldest Tempa version the pack works with")


class AssetName(RootModel[str]):
    root: str = Field(..., pattern="^[a-z0-9][a-z0-9-]*$")


class Policy(RootModel[str]):
    root: str = Field(..., pattern="^[a-z0-9][a-z0-9_-]*$")


class PackContents(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    standards: list[AssetName] | None = None
    skills: list[AssetName] | None = None
    commands: list[AssetName] | None = None
    agents: list[AssetName] | None = None
    policies: list[Policy] | None = Field(
        None, description="Policy bundles: Rego packages, so underscores are allowed"
    )
    mcp: list[AssetName] | None = None


class PackDefaults(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    settings: dict[str, dict[str, Any]] | None = Field(
        None,
        description="Settings with modes, as in a node.yaml, that a subscriber can adopt; they name only the pack's assets",
    )


class Pack(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    id: str = Field(
        ...,
        description="The pack's slug, unique on the installation, for example python-fastapi",
        pattern="^[a-z0-9][a-z0-9-]{0,62}[a-z0-9]$",
    )
    name: str = Field(..., max_length=200, min_length=1)
    description: str | None = Field("", max_length=2000)
    publisher: str | None = Field(
        "tempa",
        description="tempa for the installation's own packs, else the publishing tenant's id",
        pattern="^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$",
    )
    version: str = Field(
        ...,
        description="A semantic version without build metadata, for example 1.2.0 or 2.0.0-rc.1",
        max_length=64,
        pattern="^(0|[1-9]\\d*)\\.(0|[1-9]\\d*)\\.(0|[1-9]\\d*)(-[0-9A-Za-z-]+(\\.[0-9A-Za-z-]+)*)?$",
    )
    changelog: list[ChangelogEntry] = Field(
        ..., description="Newest first; the first entry is this version", min_length=1
    )
    requires: PackRequires | None = None
    contents: PackContents | None = None
    defaults: PackDefaults | None = None
