# Generated from schema/profile.json by `make schema`. Do not edit.

from __future__ import annotations

from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class Why(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    node: str = Field(
        ..., description="Path of the node that set it, for example devleaps.opco-nl.team-platform"
    )
    mode: Literal["locked", "extendable", "open"]
    version: str = Field(..., description="Config version that set it")


class TenantRef(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    id: str
    name: str
    notice: str | None = Field(
        None,
        description="One neutral line for the session summary, when the tenant turned it on (TEMPA-075): the organisation is over a limit of its plan. Never a reason to stop",
        max_length=300,
    )


class Asset(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    name: str = Field(..., pattern="^[a-z0-9][a-z0-9-]*$")
    description: str | None = None
    content: str = Field(..., description="Markdown body (SKILL.md for skills)")
    files: dict[str, str] | None = Field(
        None, description="Extra files of a skill, keyed by path relative to the skill folder"
    )
    content_hash: str = Field(..., description="sha256 of content and files")
    why: Why


class PolicyException(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    tool: Literal["Bash"]
    command: str = Field(
        ..., description="An exact command line, or <prefix>:* for the command and any arguments after it"
    )
    waives: list[str] = Field(
        ..., description="The policy ids it overrides; a call decided by any other policy stays decided"
    )
    reason: str | None = None
    request: str | None = Field(None, description="The exception request it came from")
    why: Why


class PolicyWasm(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    sha256: str = Field(..., description="Hex sha256 of the module bytes", pattern="^[0-9a-f]{64}$")
    size: int = Field(..., description="Module size in bytes", ge=0)
    abi: str = Field(..., description="OPA WebAssembly ABI version of the module, major.minor")
    opa: str = Field(..., description="OPA version that compiled the module")
    entrypoints: list[str] = Field(
        ..., description="Compiled entrypoints, <package path>/<rule>, for example universal/decisions"
    )


class PolicyBundle(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    name: str
    why: Why


class McpEndpoint(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    name: str = Field(..., pattern="^[a-z0-9][a-z0-9-]*$")
    description: str | None = None
    url: str = Field(..., description="Streamable HTTP URL, normally an Orq virtual MCP")
    auth: Literal["tempa-device", "per-user", "none"] | None = Field(
        "tempa-device",
        description="How the tempa mcp proxy authenticates: with the tenant's shared upstream credential (tempa-device), with the person's own sign-in to the server brokered by tempa-api (per-user, TEMPA-283), or not at all",
    )
    tools: list[str] | None = Field(
        None, description="Allowlist of tool names; null exposes every tool the endpoint offers"
    )
    why: Why


class Permissions(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    allow: list[str]
    ask: list[str]
    deny: list[str]


class Setting(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    value: Any
    why: Why
    needs_plan: str | None = Field(
        None,
        description="The plan the setting needs and the tenant's plan does not include, for example Enterprise (#678): the value is then off whatever the config says",
        max_length=100,
    )


class Telemetry(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    enabled: bool
    log_prompts: bool = Field(..., description="Send prompt text; off unless a node opted in")
    log_tool_details: bool = Field(..., description="Send tool inputs; off unless a node opted in")


class OfflineRules(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    allow_tools: list[str] = Field(
        ..., description="Read-only tools allowed without a remote decision, for example Read, Glob, Grep"
    )
    default_decision: Literal["allow", "deny", "ask"]


class Signature(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    alg: Literal["Ed25519"]
    key_id: str
    value: str = Field(
        ..., description="base64url signature over the canonical JSON of the profile without signature"
    )


class SubStep(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    id: str
    label: str


class StepRule(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    step: str = Field(..., description="step or step.sub_step")
    tool: str
    command: str | None = None
    path: str | None = None


class NodeRef(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    id: str
    path: str = Field(
        ..., description="Dotted path from the tenant, for example devleaps.opco-nl.team-platform"
    )
    kind: Literal["tenant", "opco", "dept", "team", "project"]


class Policies(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    bundles: list[PolicyBundle]
    default_decision: Literal["allow", "deny", "ask"] = Field(
        ..., description="Decision when no policy matches"
    )
    allow_external_mcp: bool | None = Field(
        True,
        description="Let MCP servers other than the tempa proxy through to the harness's own permissions",
    )
    wasm: PolicyWasm | None = Field(
        None,
        description="The config version's policy bundles compiled to one WebAssembly module, for local evaluation; null when the server has none (the CLI asks /v1/decide)",
    )
    exceptions: list[PolicyException] | None = Field(
        None,
        description="Policy exceptions (the policy_exceptions setting): shell commands the named policies no longer deny or ask about; null or absent when there are none",
    )


class Step(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    id: str
    label: str
    sub_steps: list[SubStep]


class Steps(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    steps: list[Step]
    rules: list[StepRule] = Field(..., description="First match wins")


class Profile(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )
    version: str = Field(..., description="Config version (git sha) the profile was resolved from")
    issued_at: AwareDatetime
    expires_at: AwareDatetime
    tenant: TenantRef
    node: NodeRef
    repo: str | None = Field(None, description="Normalised remote the profile was resolved for")
    user: str | None = Field(None, description="User id the profile was resolved for")
    standards: list[Asset]
    skills: list[Asset]
    commands: list[Asset]
    agents: list[Asset]
    policies: Policies
    mcp: list[McpEndpoint]
    permissions: Permissions
    settings: dict[str, Setting] = Field(
        ..., description="Plain settings such as sync_interval, keyed by setting name"
    )
    telemetry: Telemetry
    offline: OfflineRules
    steps: Steps | None = None
    signature: Signature | None = None
