/* Generated from schema/ by `make schema`. Do not edit. */

export type NodeKind = "tenant" | "opco" | "dept" | "team" | "project";
export type Mode = "locked" | "extendable" | "open";

/**
 * The effective profile for one developer in one repo. Signed by the control plane over its canonical JSON without the signature field.
 */
export interface Profile {
  /**
   * Config version (git sha) the profile was resolved from
   */
  version: string;
  issued_at: string;
  expires_at: string;
  tenant: TenantRef;
  node: NodeRef;
  /**
   * Normalised remote the profile was resolved for
   */
  repo?: string | null;
  /**
   * User id the profile was resolved for
   */
  user?: string | null;
  standards: Asset[];
  skills: Asset[];
  commands: Asset[];
  agents: Asset[];
  policies: Policies;
  mcp: McpEndpoint[];
  permissions: Permissions;
  /**
   * Plain settings such as sync_interval, keyed by setting name
   */
  settings: {
    [k: string]: Setting;
  };
  telemetry: Telemetry;
  offline: OfflineRules;
  steps?: Steps;
  signature?: Signature;
}
export interface TenantRef {
  id: string;
  name: string;
  /**
   * One neutral line for the session summary, when the tenant turned it on (TEMPA-075): the organisation is over a limit of its plan. Never a reason to stop
   */
  notice?: string | null;
}
export interface NodeRef {
  id: string;
  /**
   * Dotted path from the tenant, for example devleaps.opco-nl.team-platform
   */
  path: string;
  kind: NodeKind;
}
/**
 * A standard, skill, command or subagent
 */
export interface Asset {
  name: string;
  description?: string | null;
  /**
   * Markdown body (SKILL.md for skills)
   */
  content: string;
  /**
   * Extra files of a skill, keyed by path relative to the skill folder
   */
  files?: {
    [k: string]: string;
  };
  /**
   * sha256 of content and files
   */
  content_hash: string;
  why: Why;
}
/**
 * Where an item in the profile comes from
 */
export interface Why {
  /**
   * Path of the node that set it, for example devleaps.opco-nl.team-platform
   */
  node: string;
  mode: Mode;
  /**
   * Config version that set it
   */
  version: string;
}
export interface Policies {
  bundles: PolicyBundle[];
  /**
   * Decision when no policy matches
   */
  default_decision: "allow" | "deny" | "ask";
  /**
   * Let MCP servers other than the tempa proxy through to the harness's own permissions
   */
  allow_external_mcp?: boolean;
  /**
   * The config version's policy bundles compiled to one WebAssembly module, for local evaluation; null when the server has none (the CLI asks /v1/decide)
   */
  wasm?: PolicyWasm | null;
  /**
   * Policy exceptions (the policy_exceptions setting): shell commands the named policies no longer deny or ask about; null or absent when there are none
   */
  exceptions?: PolicyException[] | null;
}
export interface PolicyBundle {
  name: string;
  why: Why;
}
/**
 * A compiled policy module, fetched from GET /v1/policy/wasm/{sha256} and verified against sha256
 */
export interface PolicyWasm {
  /**
   * Hex sha256 of the module bytes
   */
  sha256: string;
  /**
   * Module size in bytes
   */
  size: number;
  /**
   * OPA WebAssembly ABI version of the module, major.minor
   */
  abi: string;
  /**
   * OPA version that compiled the module
   */
  opa: string;
  /**
   * Compiled entrypoints, <package path>/<rule>, for example universal/decisions
   */
  entrypoints: string[];
}
export interface PolicyException {
  tool: "Bash";
  /**
   * An exact command line, or <prefix>:* for the command and any arguments after it
   */
  command: string;
  /**
   * The policy ids it overrides; a call decided by any other policy stays decided
   */
  waives: string[];
  reason?: string | null;
  /**
   * The exception request it came from
   */
  request?: string | null;
  why: Why;
}
export interface McpEndpoint {
  name: string;
  description?: string | null;
  /**
   * Streamable HTTP URL, normally an Orq virtual MCP
   */
  url: string;
  /**
   * How the tempa mcp proxy authenticates: with the tenant's shared upstream credential (tempa-device), with the person's own sign-in to the server brokered by tempa-api (per-user, TEMPA-283), or not at all
   */
  auth?: "tempa-device" | "per-user" | "none";
  /**
   * Allowlist of tool names; null exposes every tool the endpoint offers
   */
  tools?: string[] | null;
  why: Why;
}
/**
 * Harness permission rules, for Claude Code rendered into settings.local.json
 */
export interface Permissions {
  allow: string[];
  ask: string[];
  deny: string[];
}
export interface Setting {
  value: unknown;
  why: Why;
  /**
   * The plan the setting needs and the tenant's plan does not include, for example Enterprise (#678): the value is then off whatever the config says
   */
  needs_plan?: string | null;
}
export interface Telemetry {
  enabled: boolean;
  /**
   * Send prompt text; off unless a node opted in
   */
  log_prompts: boolean;
  /**
   * Send tool inputs; off unless a node opted in
   */
  log_tool_details: boolean;
}
/**
 * What the CLI decides on its own when the control plane cannot be reached
 */
export interface OfflineRules {
  /**
   * Read-only tools allowed without a remote decision, for example Read, Glob, Grep
   */
  allow_tools: string[];
  default_decision: "allow" | "deny" | "ask";
}
/**
 * The SDLC step model of the tenant, for the work board (steps.yaml, or the default)
 */
export interface Steps {
  steps: Step[];
  /**
   * First match wins
   */
  rules: StepRule[];
}
export interface Step {
  id: string;
  label: string;
  sub_steps: SubStep[];
}
export interface SubStep {
  id: string;
  label: string;
}
/**
 * Infer a step from a tool call: a regex on the tool name (whole match) and on its command or file path
 */
export interface StepRule {
  /**
   * step or step.sub_step
   */
  step: string;
  tool: string;
  command?: string | null;
  path?: string | null;
}
export interface Signature {
  alg: "Ed25519";
  key_id: string;
  /**
   * base64url signature over the canonical JSON of the profile without signature
   */
  value: string;
}
