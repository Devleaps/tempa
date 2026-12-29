/**
 * Response shapes of the tempa-api endpoints tempa-web reads (docs/auth.md, docs/audit.md, docs/kpis.md,
 * docs/config.md). The profile itself comes from the generated schema types.
 */
import type { Decision, Mode, NodeKind, Profile, Why } from "@/generated";
import type { Branding } from "./branding";

export type Role =
  | "platform_owner"
  | "node_admin"
  | "team_lead"
  | "standards_owner"
  | "auditor"
  | "developer"
  /** A partner tenant's client management (TEMPA-168); exists only in a partner tenant. */
  | "partner_admin";

/** The roles a partner may give its people in a client: never partner_admin (one level, TEMPA-168). */
export type ClientRole = Exclude<Role, "partner_admin">;

export interface RoleBinding {
  /** Node id the role is bound to. */
  node: string;
  /** Dotted path of that node, for example devleaps.opco-nl. */
  path: string;
  role: Role;
}

/** `GET /v1/auth/providers`: the logins besides Microsoft that are configured (TEMPA-062). */
export interface LoginProviders {
  /** `email` (TEMPA-063) asks for an address on the login page instead of a button. */
  providers: { id: "google" | "github" | "oidc" | "email"; name: string }[];
}

/** `GET /v1/signup` (TEMPA-105): whether self-serve signup is open, and with which logins. */
export interface SignupStatus {
  enabled: boolean;
  /** Empty while signup is closed. `entra` only with Microsoft for any organisation on. */
  providers: { id: "entra" | "google" | "github" | "oidc" | "email"; name: string }[];
  /** The plan a new organisation starts on (the catalogue's default plan). */
  plan: { id: string; name: string };
}

/** `POST /v1/auth/token`: Tempa-issued tokens for a Google or GitHub sign-in (TEMPA-062). */
export interface SigninTokens {
  access_token: string;
  token_type: "Bearer";
  expires_in: number;
  refresh_token: string;
  tenant: string;
  user: { id: string; email: string; name: string | null };
  /** Invites this sign-in accepted through its verified address (with an authorization code only). */
  accepted: { node: string; path: string; role: Role; granted: boolean }[];
  /** When the sign-in ends, epoch seconds: the tenant's login policy `session_hours` (TEMPA-067). */
  session_expires_at?: number;
}

export type LoginProviderName = "entra" | "google" | "github" | "oidc" | "email";

/** A tenant's login policy (TEMPA-067): `platform_settings.login_policy`. */
export interface LoginPolicy {
  /** null: every login the installation offers. */
  allowed_providers: LoginProviderName[] | null;
  /** How long a web sign-in lasts, 1 to 24. */
  session_hours: number;
  /** A CLI device logs in again after this many days (1 to 90); null: its refresh token's own lifetime. */
  device_days: number | null;
  require_mfa: boolean;
}

export interface Me {
  user_id: string;
  email: string;
  name: string | null;
  tenant: string;
  /**
   * The tenant the sign-in belongs to; differs from `tenant` after switching (TEMPA-066). Null for a login
   * whose directory belongs to no tenant (TEMPA-113): it has no tenant of its own.
   */
  signin_tenant?: string | null;
  default_node: string | null;
  roles: RoleBinding[];
  /** One of the installation's operators (TEMPA-055): the operator console is theirs (TEMPA-057). */
  operator?: boolean;
  /**
   * Why one of the installation's operators is none for this sign-in, with the fix (TEMPA-173: the sign-in did
   * not prove MFA); null or absent otherwise.
   */
  operator_refused?: string | null;
  /** How this request's login signed in (TEMPA-067); absent from an older tempa-api. */
  login?: { provider: LoginProviderName | null; mfa: boolean };
  /** How long a web sign-in into this tenant lasts (its login policy, TEMPA-067). */
  session_hours?: number;
  /** `partner`: the tenant manages client tenants (TEMPA-168); absent from an older tempa-api. */
  tenant_kind?: TenantKind;
  /** The partner that manages this tenant, if any (TEMPA-168). */
  tenant_partner?: string | null;
  /** A single-tenant installation serving this one tenant (TEMPA-322, TEMPA-059): no partner tenants, no
   * tenant creation. The older name of `mode === "single"`. */
  dedicated?: boolean;
  /** One tenant or many (TEMPA-322); absent from an older tempa-api. */
  mode?: "single" | "multi";
  /** What the installation runs (TEMPA-320); absent from an older tempa-api. */
  edition?: "community" | "enterprise" | "cloud";
  /** The active modules with their versions (TEMPA-320) and their state under the licence (TEMPA-323). */
  modules?: { id: string; version: string; licence?: ModuleLicenceState }[];
  /** The features the active modules add (TEMPA-320): hide what is not there. */
  features?: string[];
  /** The licence's state and dates (TEMPA-323); never the licence itself. */
  licence?: { state: LicenceState; expires: string | null; grace_ends: string | null };
  /** The modules' menu items this viewer sees (TEMPA-319); absent from an older tempa-api. */
  menu?: ModuleMenuItem[];
}

/**
 * A module's console menu item (TEMPA-319): the API hands over only those whose module runs under the licence,
 * whose feature the licence turns on and whose roles the viewer holds.
 */
export interface ModuleMenuItem {
  module: string;
  /** A side menu group (organisation, agents, insights, evidence, admin, me); any other goes under Modules. */
  section: string;
  label: string;
  href: string;
  icon: string;
  /** The module's licence ended: its pages only read (TEMPA-323). */
  read_only: boolean;
}

export interface TreeNode {
  id: string;
  kind: NodeKind;
  name: string;
  parent: string | null;
  path: string;
  repos: string[];
  /** The node's file in the config repo, when a config version is live. */
  source?: string | null;
  /** With `counts`: everyone whose default team is in the subtree; null where the viewer may not read KPIs. */
  counts?: NodeCounts | null;
}

export interface NodeCounts {
  people: number;
  /** Their devices that are not revoked. */
  devices: number;
  /** People with a device that sent a heartbeat within the stale window. */
  enrolled: number;
  enrolment_rate: number | null;
}

export interface NodeList {
  scopes: string[];
  nodes: TreeNode[];
}

export interface EffectiveSources {
  standards: Record<string, string>;
  skills: Record<string, string>;
  commands: Record<string, string>;
  agents: Record<string, string>;
  mcp: Record<string, string>;
  policies: Record<string, string>;
  /** Node file by dotted path. */
  nodes: Record<string, string>;
}

/** How one harness carries one profile item (TEMPA-139): its weakest capability decides. */
export type CoverageLevel = "enforced" | "degraded" | "advisory";

export interface ItemCoverage {
  level: CoverageLevel;
  /** The capability that decided the level, for example `ask` for a policy bundle on Codex. */
  capability: string;
  /** The degrade rule, when `degraded`. */
  rule: string | null;
  /** The harness mechanism, from the capability matrix. */
  how: string;
}

export interface CoverageItem {
  /** standards, skills, commands, agents, policies, mcp, permissions or telemetry. */
  section: string;
  name: string;
  capabilities: string[];
  harnesses: Record<string, ItemCoverage>;
}

export interface CoverageHarness {
  id: string;
  name: string;
  support: "supported" | "planned";
  epic: string;
  fail_mode: "closed" | "open" | "open-on-timeout";
}

export interface EffectiveCoverage {
  harnesses: CoverageHarness[];
  /** Degrade rule id → what Tempa does instead. */
  rules: Record<string, string>;
  items: CoverageItem[];
  summary: Record<string, Record<CoverageLevel, number>>;
  /** The profile's `fail_mode` and the harnesses that run a call when the hook does not answer (TEMPA-294). */
  fail_mode?: { setting: "ask" | "closed"; fails_open: string[] };
}

export interface EffectiveProfile {
  node: string;
  version: string;
  profile: Profile;
  sources?: EffectiveSources;
  /** Per harness, how every item is carried (TEMPA-139). */
  coverage?: EffectiveCoverage;
  /** Per section and item, every level on the path that touched it, removed items included (TEMPA-273).
   * Null for a kill switch's minimal profile. */
  chains?: Record<string, Record<string, ItemChain>> | null;
  /** Per allow, ask and deny rule the dotted path of the level that set it. */
  rule_sources?: RuleSources | null;
}

export type ChainAction = "added" | "overridden" | "removed" | "locked" | "kept" | "set" | "refused";

export interface ChainStep {
  /** The level's dotted path. */
  node: string;
  action: ChainAction;
  mode: Mode;
}

export interface ItemChain {
  /** Whether the item is still there after the last level. */
  present: boolean;
  steps: ChainStep[];
}

export type RuleSources = Record<"allow" | "ask" | "deny", Record<string, string>>;

/** Someone whose view of a node the viewer may open (GET /v1/nodes/{id}/view-as). */
export interface ViewAsPerson {
  user_id: string;
  email: string;
  name: string | null;
  /** The nearest level they hold a role on; null when the node is only their default team. */
  via: string | null;
  default_node: string | null;
}

export interface ViewAsList {
  node: string;
  people: ViewAsPerson[];
  truncated: boolean;
}

/** POST /v1/nodes/{id}/explain: a shell command, or a tool with its input. */
export interface LiveExplainRequest {
  command?: string;
  tool?: string;
  input?: Record<string, unknown>;
  type?: "tool.pre" | "tool.post";
  user?: string | null;
}

/** How a repo picked the node of a profile: the repo registry, the person's default team, or a fallback. */
export type MatchedBy = "repo" | "default_team" | "tenant_default" | "tenant" | (string & {});

/** The viewer's own effective profile for a repo (`GET /v1/me/profile`, TEMPA-258), as their CLI gets it. */
export interface MyProfile extends EffectiveProfile {
  /** The repo as normalised; null for no repo (the default team). */
  repo: string | null;
  matched_by: MatchedBy;
  harness: string;
  /** Repos the viewer's profile was fetched for lately, the newest first. */
  repos: string[];
}

/** Explain against the viewer's own profile (`POST /v1/me/explain`): never someone else's, so no `user`. */
export interface MyExplainRequest extends Omit<LiveExplainRequest, "user"> {
  repo?: string | null;
}

export interface LiveExplain {
  node: string;
  user: string | null;
  version: string;
  bundles: { name: string; why: Why }[];
  default_decision: string;
  decision: Decision;
  trace: DecisionTrace;
}

export interface AuditEntry {
  id: number;
  at: string;
  actor: string;
  action: string;
  target: string | null;
  /** Dotted path of the node the entry is about; null for tenant-wide entries. */
  node: string | null;
  channel: string | null;
  details: Record<string, unknown>;
  hash: string;
}

export interface AuditPage {
  entries: AuditEntry[];
  next_before: number | null;
  /** How many entries match the filters on every page together, counted on the server. */
  total: number;
}

export interface AuditActors {
  /** Who acted in the viewer's audit scope, most recently active first. */
  actors: string[];
}

/** The hash chain check of a range of entries (`GET /v1/audit/verify`). */
export interface AuditRangeCheck {
  ok: boolean;
  first: number;
  last: number;
  checked: number;
  /** The first broken entry, when the viewer may see it. */
  broken_at: number | null;
  /** The first broken entry is outside the viewer's part of the tree. */
  outside_scope: boolean;
  reason: string | null;
}

export interface AuditQuery {
  action?: string[];
  actor?: string;
  target?: string;
  node?: string;
  from?: string;
  to?: string;
  before?: number;
  limit?: number;
}

export type KpiName = "enrolment" | "account_kinds" | "active_use" | "policy_decisions" | "harness_use";

/**
 * The coding harnesses telemetry is split by (TEMPA-136), and `unknown` for telemetry no harness can be told
 * for (an older CLI, a `tempa` command in a terminal).
 */
export type HarnessId = "claude-code" | "codex" | "gemini-cli" | "copilot" | "antigravity" | "unknown";

/** The kinds of Claude account the CLI tells apart (TEMPA-132, docs/accounts.md). */
export type AccountKind = "api_key" | "cloud" | "team_or_enterprise" | "personal" | "unknown";

export interface AccountKindRow {
  team: string;
  /** `unreported`: the device's CLI predates the account check. */
  account_kind: AccountKind | "unreported";
  devices: number;
  /** Of those devices, the ones that attested model training is off. */
  attested: number;
}

export interface EnrolmentRow {
  team: string;
  developers: number;
  enrolled: number;
  in_sync: number;
  enrolment_rate: number | null;
  compliance_rate: number | null;
}

export interface ActiveUseRow {
  team: string;
  week: string;
  active_developers: number;
  developers: number;
  active_rate: number | null;
  sessions: number;
}

export type DecisionKind = "allow" | "ask" | "deny" | "guidance" | "defer";

export interface PolicyDecisionRow {
  team: string;
  policy: string;
  decision: DecisionKind | string;
  decisions: number;
}

/** One team on one harness (TEMPA-136, TEMPA-127). */
export interface HarnessUseRow {
  team: string;
  harness: HarnessId | string;
  active_developers: number;
  sessions: number;
  prompts: number;
  /** Null where Tempa's hook is the harness's only telemetry (Antigravity, `telemetry-from-hook`): no tokens. */
  tokens: number | null;
  /** Null where the harness reports no cost in USD (every harness but Claude Code): not reported, not free. */
  cost_usd: number | null;
  /** GitHub Copilot's AI units (AIU); null for every other harness, and for Copilot without an exported turn. */
  ai_units: number | null;
  policy_denials: number;
  /** Tempa's own policy decisions, per outcome (guidance counts as allow). */
  decisions: { allow: number; ask: number; deny: number };
}

export interface KpiRowByName {
  enrolment: EnrolmentRow;
  account_kinds: AccountKindRow;
  active_use: ActiveUseRow;
  policy_decisions: PolicyDecisionRow;
  harness_use: HarnessUseRow;
}

export interface KpiResult<K extends KpiName = KpiName> {
  kpi: K;
  title: string;
  node: string;
  scopes: string[];
  from: string;
  to: string;
  grain: "team";
  /** The harness the telemetry KPIs were narrowed to; null for all of them. */
  harness: HarnessId | null;
  live_version: string | null;
  rows: KpiRowByName[K][];
}

export interface KpiQuery {
  node?: string;
  from?: string;
  to?: string;
  /** Telemetry KPIs only (active_use, policy_decisions, harness_use); the API answers 422 on the others. */
  harness?: HarnessId;
}

export interface KpiList {
  kpis: { name: string; title: string }[];
}

/** One `tempa login` on a device. */
export interface DeviceLogin {
  id: string;
  created_at: string;
  last_seen_at: string | null;
  revoked_at: string | null;
  /** Not revoked, and seen within the stale window. */
  active: boolean;
  cli_version: string | null;
  harness: string | null;
  harness_version: string | null;
}

/** One installation of the CLI on a computer, for one person in one tenant; shown by its last seen login. */
export interface Device {
  /** The id of the last seen login; a revoke with it ends every login of the installation. */
  id: string;
  name: string | null;
  user: string;
  node: string;
  os: string | null;
  cli_version: string | null;
  harness: string | null;
  harness_version: string | null;
  profile_version: string | null;
  cache_age_seconds: number | null;
  last_seen_at: string | null;
  revoked_at: string | null;
  stale: boolean;
  update_available: boolean;
  /** The Claude account kind of the device's last session (TEMPA-132); null before the CLI reported one. */
  account_kind?: AccountKind | null;
  account_signal?: string | null;
  /** When the developer attested that model training is off; null when not. */
  training_attested_at?: string | null;
  /** A fictional demo user's device (dev only, TEMPA-040). */
  demo?: boolean;
  /** Whether the device runs the config it should (what `filter=behind` keeps). */
  config?: DeviceConfigState;
  /** The last seen first; absent from an older API, which lists every login as a device. */
  logins?: DeviceLogin[];
  /** Some logins are only here because of the computer's name and OS (an older CLI): a revoke has to name them. */
  grouped_by_name?: boolean;
}

/** `GET /v1/devices?filter=`: only the stale devices, or the ones behind on the config (TEMPA-276). */
export type FleetFilter = "stale" | "behind";

export interface DeviceList {
  latest_cli_version: string;
  stale_after_seconds: number;
  filter?: FleetFilter | null;
  devices: Device[];
}

/** Days, both ends included (`YYYY-MM-DD`, UTC as the dashboard's presets). */
export interface OverviewPeriod {
  from: string;
  to: string;
}

export interface OverviewDecisions extends OverviewPeriod {
  decisions: number;
  deny: number;
  deny_rate: number | null;
}

/**
 * `GET /v1/overview` (TEMPA-276): what needs the viewer's attention, counted on the server in their scope. A
 * section their roles do not act on is null.
 */
export interface Overview {
  today: string;
  /**
   * The node asked for (the team hub): every section then counts that node's subtree only, and the tenant-wide
   * ones are null. Absent from an older API.
   */
  node?: string | null;
  /** Team leads, node admins and platform owners. */
  team: {
    scopes: string[];
    teams: number;
    enrolment: { developers: number; enrolled: number; rate: number | null };
    /** Null without the telemetry store. */
    telemetry: {
      active: OverviewPeriod & { active_developers: number; developers: number; rate: number | null };
      denials: OverviewDecisions & { previous: OverviewDecisions };
    } | null;
  } | null;
  devices: { stale: number; behind: number; can_revoke: boolean } | null;
  /** Node admins and platform owners. */
  join_requests: { pending: number } | null;
  /** Approvers among the team roles: the exception requests waiting for them (TEMPA-278). Absent from an older API. */
  exception_requests?: { open: number } | null;
  /** Auditors and platform owners: the last 7 days per action, and the chain check of their range. */
  audit:
    | (OverviewPeriod & { total: number; actions: Record<string, number>; chain: AuditRangeCheck | null })
    | null;
  /**
   * Readers of the whole tenant's evidence report (TEMPA-288): its number of sections, the ones a report made
   * now could not fill (section to reason) and when it was last made and by whom. Absent from an older API.
   */
  evidence?: {
    sections: number;
    unavailable: Record<string, string>;
    last_report: { at: string; by: string } | null;
  } | null;
  /**
   * Platform owners of the whole tenant (TEMPA-323): the licence for enterprise modules, with the notice from 30
   * days before it expires. Null where nothing needs a licence; absent from an older API.
   */
  licence?: OverviewLicence | null;
}

/** The licence's state (TEMPA-323, docs/licence.md). */
export type LicenceState = "none" | "invalid" | "not_yet_valid" | "valid" | "grace" | "expired";

/** A module's state under the licence: running, running in the grace, or read-only. */
export type ModuleLicenceState = "active" | "grace" | "read_only" | "inactive";

export interface OverviewLicence {
  state: LicenceState;
  expires: string | null;
  grace_ends: string | null;
  notice: string | null;
  licence_id: string | null;
  customer: string | null;
  developers: number | null;
  modules: Record<string, ModuleLicenceState>;
}

/** Whether a device runs the config it should: the live version, or a staged rollout's (TEMPA-277). */
export type DeviceConfigState = "in_sync" | "behind" | "unknown";

/** Where a device's CLI stands against the latest release and the tenant's minimum (TEMPA-114). */
export type CliStatus = "current" | "outdated" | "unsupported" | "unknown";

/** One of the viewer's own devices (`GET /v1/me/devices`, TEMPA-277). */
export interface MyDevice extends Device {
  cli_status: CliStatus;
  config: DeviceConfigState;
}

export interface MyDeviceList {
  latest_cli_version: string;
  min_cli_version: string | null;
  stale_after_seconds: number;
  /** The live config version's ref; null while nothing is published. */
  live_version: string | null;
  devices: MyDevice[];
}

/** One of the viewer's own denies or asks from Tempa's policies (`GET /v1/me/decisions`, TEMPA-278). */
export interface MyDecision {
  /** Its id in the decision log: what an exception request names. */
  id: string;
  at: string;
  tool: string | null;
  decision: "deny" | "ask" | string;
  policy_ids: string[];
  node: string | null;
  team: string | null;
  harness: string | null;
  session: string | null;
  /** Whether a policy exception could waive it (policy bundles and the default decision only). */
  exception: boolean;
  /** Why, in words, from the policy ids (TEMPA-258). Absent from an older API. */
  reason?: string;
  /**
   * The policy's own reason as the harness showed it (TEMPA-259), as the CLI logged it: without paths, URLs or
   * quoted values, and only where the repo's profile turns on tool details. Null elsewhere and from older CLIs;
   * absent from an older API. The UI then shows `reason` alone.
   */
  policy_reason?: string | null;
  /** The viewer's request for it, if any. */
  request: { id: string; status: ExceptionRequestStatus } | null;
}

export interface MyDecisionList {
  from: string;
  to: string;
  decisions: MyDecision[];
}

export type ExceptionRequestStatus = "open" | "drafted" | "declined" | "withdrawn";

/** An exception request (TEMPA-278): the decision as the log has it (no command), and how it ended. */
export interface ExceptionRequest {
  id: string;
  status: ExceptionRequestStatus;
  /** Who asked: shown to approvers; null in the requester's own list. */
  requester: string | null;
  decision: {
    id: string;
    at: string;
    tool: string;
    decision: string;
    policy_ids: string[];
    node: string;
    team: string | null;
    harness: string | null;
  };
  reason: string;
  /** The command the requester proposes to allow (their own words). */
  command: string | null;
  decided_by: string | null;
  decline_reason: string | null;
  draft: { id: string; status: string; title: string; node: string | null } | null;
  created_at: string;
  closed_at: string | null;
}

export interface ExceptionRequestInbox {
  open: number;
  requests: ExceptionRequest[];
}

/** A kind of notification mail (TEMPA-279). */
export type NotificationKind =
  | "approval_requested"
  | "draft_decided"
  | "join_request"
  | "exception_requested"
  | "exception_decided"
  | "weekly_digest"
  | "fleet_alert";

export type Weekday = "monday" | "tuesday" | "wednesday" | "thursday" | "friday" | "saturday" | "sunday";

export interface NotificationKindSetting {
  kind: NotificationKind;
  label: string;
  description: string;
  /** The viewer's roles get this kind somewhere in the tree. */
  available: boolean;
  /** On or off by default for the viewer's roles. */
  default: boolean;
  /** Whether the viewer gets it now: their choice, or the default. */
  enabled: boolean;
  /** The viewer's own choice; null follows the default. */
  chosen: boolean | null;
}

/** The viewer's notification settings (`GET /v1/me/notifications`, TEMPA-279). */
export interface NotificationSettings {
  /** False when the installation sends no mail at all. */
  mail_configured: boolean;
  timezone: string;
  digest_day: Weekday;
  digest_day_default: boolean;
  kinds: NotificationKindSetting[];
}

/** A change: absent leaves a setting, null returns it to the default. */
export interface NotificationChange {
  kinds?: Partial<Record<NotificationKind, boolean | null>>;
  digest_day?: Weekday | null;
}

export interface ConfigIssue {
  file?: string;
  line?: number | null;
  message?: string;
  level?: string;
}

export interface ConfigVersion {
  id: string;
  /** The version key: the config repo's sha, plus "+<overlay short sha>" with an overlay. */
  sha: string;
  /** The config commit of a Git sync; null for any other source. */
  base_sha: string | null;
  overlay_sha: string | null;
  overlay_repo: string | null;
  /** Where the version came from: `github` or `git` (a commit), `ui`, `mcp` or `upload` (a draft). */
  source?: string;
  /** The version's name in its source: the commit, or the upload, draft or import id. */
  source_ref?: string;
  /** Who brought it in: the pusher as `github:<name>`, `tempa:catch-up`, a person's e-mail. */
  created_by?: string | null;
  created_at?: string | null;
  status: "pending" | "live" | "invalid" | "superseded" | string;
  live: boolean;
  errors: (ConfigIssue | string)[];
  validated_at: string | null;
  published_at: string | null;
  /** What brought it in (TEMPA-271); absent from an api before it. */
  origin?: VersionOrigin;
  /** The draft it was published from; null for a Git sync or an import. */
  draft?: VersionDraft | null;
  /** The newest rollback that made this version live again. */
  rolled_back?: { by: string; at: string } | null;
}

/**
 * `git` a Git sync, `draft` a draft published here or over MCP, `pack` a library pack's draft, `upload` an
 * uploaded package, `import` a Git head taken over into managed mode; another source as tempa-api names it.
 */
export type VersionOrigin = string;

export interface VersionDraft {
  id: string;
  title: string;
  status: string;
  /** The library pack subscription, update or unsubscribe that made the draft. */
  pack: { kind: string; pack: string; version: string } | null;
}

export interface ConfigVersionList {
  versions: ConfigVersion[];
}

/** GET /v1/config/versions/{ref}/files: the version's files, never their content. */
export interface VersionFiles {
  version: string;
  bundle_id: string;
  files: { path: string; blob: string; mode: string; size: number }[];
}

/** One file of a version: its text, or null for a binary file. */
export interface VersionFile {
  path: string;
  text: string | null;
}

/** GET /v1/config/versions/{ref}/diff: one version against another (TEMPA-271). */
export interface VersionDiff {
  version: VersionRef;
  /** Null: nothing before it, so everything in it is new. */
  against: VersionRef | null;
  summary: { added: number; removed: number; changed: number };
  files: DraftFileDiff[];
  /** Null when either version did not validate. */
  semantic: DraftSemantic | null;
}

export interface KillListEntry {
  kind: string;
  name: string;
  reason: string;
  by: string;
  at: string;
}

export interface KillList {
  entries: KillListEntry[];
}

// --- tenant settings (TEMPA-052) ---------------------------------------------------------------------------

/** Where an effective platform setting comes from: stored for the tenant, the environment (home tenant), or
 * the built-in default. */
export type SettingSource = "tenant" | "environment" | "default";

export interface GitHubSourceSettings {
  kind: "github";
  repo: string;
  branch: string;
  overlay_repo: string | null;
  overlay_branch: string;
  sync_interval_seconds: number;
  /** The tenant secret (a git_token) the GitHub client uses; null: git_token, or the installation's. */
  credentials?: string | null;
  /** Validate pull requests from forks too (TEMPA-221); off by default. */
  check_fork_pull_requests?: boolean;
}

/** A config repo on any Git server (TEMPA-079). */
export interface GitSourceSettings {
  kind: "git";
  url: string;
  branch: string;
  /** The folder holding tenant.yaml; "" for the repo's root. */
  path: string;
  auth: { type: "ssh_key" | "https_token" | "none"; secret: string | null; username: string | null };
  sync_interval_seconds: number;
}

export type ConfigSourceSettings = GitHubSourceSettings | GitSourceSettings;

export type SyncTrigger = "catch_up" | "webhook" | "manual";
export type SyncOutcome = "queued" | "ingested" | "up_to_date" | "skipped" | "ignored" | "error";

/** One config sync (TEMPA-081): a sync now, a webhook delivery or a catch-up poll that did something. */
export interface ConfigSyncRun {
  id: string;
  trigger: SyncTrigger;
  /** For a webhook: github, gitlab, bitbucket, azure or git. */
  sender: string | null;
  delivery_id: string | null;
  ref: string | null;
  outcome: SyncOutcome;
  version: string | null;
  status: string | null;
  error: string | null;
  actor: string | null;
  replica: string | null;
  created_at: string | null;
  finished_at: string | null;
}

export interface ConfigSyncList {
  syncs: ConfigSyncRun[];
}

/** GET /v1/config/source (TEMPA-079, TEMPA-081): the source as it syncs. */
export interface ConfigSourceState {
  tenant: string;
  source: ConfigSourceSettings | null;
  /** Where the source comes from: stored for the tenant, or the environment (home tenant). */
  from?: SettingSource | null;
  syncable: boolean;
  credentials: {
    secret: string | null;
    present: boolean;
    type: string;
    public_key?: string | null;
    fingerprint?: string | null;
    instructions?: string;
    installation_fallback?: boolean;
  } | null;
  webhook: {
    url: string;
    secret: string;
    secret_present: boolean;
    /** Absent from an api before TEMPA-081. */
    branches?: string[];
    /** Where each Git host takes the webhook; null for a GitHub source (the installation's webhook). */
    setup?: Record<string, string> | null;
  } | null;
  git_known_hosts: string[];
  newest_version: ConfigVersion | null;
}

// --- switching the source of truth (TEMPA-090) ----------------------------------------------------------

export interface FileChangeSummary {
  added: number;
  removed: number;
  changed: number;
}

/** A dry run or the push of the live tree to a new branch of the config repo. */
export interface ConfigExport {
  dry_run: boolean;
  live: VersionRef;
  repo: string;
  path: string;
  base: { branch: string; sha: string };
  summary: FileChangeSummary;
  files: DraftDiff["files"];
  branch: string | null;
  sha: string | null;
  /** Where to open the pull request; null for a host Tempa does not know (or a dry run). */
  compare_url: string | null;
  unchanged?: boolean;
}

/** A dry run or the import of the config branch's head as the managed config. */
export interface ConfigImport {
  dry_run: boolean;
  head: { branch: string; sha: string };
  valid: boolean;
  errors: number;
  issues: ConfigIssue[];
  summary: FileChangeSummary;
  files: DraftDiff["files"];
  version?: VersionRef;
  mode?: ConfigMode;
}

export interface ConfigModeSwitch {
  dry_run: boolean;
  mode: ConfigMode;
  previous_mode: ConfigMode;
  /** Switching to git: the branch head and whether it is what is live. */
  head?: { branch: string; sha: string };
  head_is_live?: boolean;
  summary?: FileChangeSummary;
}

/** The tenant's installation of the GitHub App (TEMPA-080). */
export interface GitHubAppBinding {
  installation_id: number;
  account: string;
}

/** GET /v1/config/github-app: `enabled` false until the installation's operators configure the app. */
export interface GitHubAppState {
  enabled: boolean;
  app: string | null;
  binding: GitHubAppBinding | null;
  /** What a github source's `credentials` names to be read with the app. */
  credentials: string;
}

/** POST /v1/tenant/secrets/{name}/generate: `value` only for a webhook secret, shown this once; a deploy key
 * answers its public key. */
export interface GeneratedSecret {
  secret: { name: string; kind: string; public_key?: string | null; fingerprint?: string | null };
  value?: string;
}

/** A tenant secret's metadata (TEMPA-053): never its value. */
export interface TenantSecretMeta {
  name: string;
  kind: string;
  has_value: boolean;
  created_by: string | null;
  created_at: string | null;
  rotated_at: string | null;
  last_used_at: string | null;
  /** A git_ssh_key's public key and fingerprint. */
  public_key?: string | null;
  fingerprint?: string | null;
}

/** GET /v1/tenant/secrets: whether the installation's secret store is on, and the tenant's secrets. */
export interface TenantSecretList {
  store: { enabled: boolean; provider: string | null; kek_id: string | null };
  secrets: TenantSecretMeta[];
  /** Home tenant: the names the installation's environment provides where the tenant has none. */
  environment_fallback: string[];
}

/** Where audit forwarding sends the log (TEMPA-133): a signed webhook or an OTLP/HTTP logs endpoint. */
export type AuditForwardingKind = "webhook" | "otlp";

/** The tenant secret each kind uses: the webhook's HMAC key, or the OTLP endpoint's headers. */
export type AuditForwardingSecretName = "audit_webhook_secret" | "audit_otlp_credential";

/** The tenant's forwarding destination and how far delivery got; never the secret's value. */
export interface AuditForwarding {
  kind: AuditForwardingKind;
  url: string;
  host: string;
  secret_name: AuditForwardingSecretName;
  /** Whether the secret is stored (only that: its value never leaves tempa-api). */
  has_secret: boolean;
  enabled: boolean;
  /** The last row the destination acknowledged. */
  cursor: number;
  /** Rows written after the cursor, still to be delivered. */
  pending: number;
  /** Failed deliveries in a row; 0 after a success or a change. */
  failures: number;
  /** A status or the refused rule, never a response body or a secret. */
  last_error: string | null;
  last_success_at: string | null;
  next_attempt_at: string | null;
  updated_by: string | null;
  updated_at: string | null;
}

/** GET, PUT /v1/tenant/audit/forwarding. */
export interface AuditForwardingState {
  forwarding: AuditForwarding | null;
  secret_names: Record<AuditForwardingKind, AuditForwardingSecretName>;
  /** How often the delivery job runs; 0 when the installation turned it off. */
  interval_seconds: number;
}

/** PUT /v1/tenant/audit/forwarding: `start` absent keeps the position (`now` for a new destination). */
export interface AuditForwardingBody {
  kind: AuditForwardingKind;
  url: string;
  enabled: boolean;
  start?: "now" | "beginning";
}

/** PUT /v1/tenant/secrets/{name} for a forwarding secret: one value, or the headers to send. */
export type ForwardingSecretValue = { value: string } | { headers: Record<string, string> };

/** PATCH /v1/tenant/settings as tempa-web sends it: per key, absent leaves it, null clears it. */
export interface TenantSettingsPatch {
  config_source?: ConfigSourceSettings | null;
  config_mode?: ConfigMode | null;
  login_policy?: LoginPolicy | null;
  /** null resets the pinned SSH host keys (after the server's key really changed). */
  git_known_hosts?: string[] | null;
  mcp_urls?: Record<string, string> | null;
  publish_approvals?: PublishApprovals | null;
  config_pull_requests?: PullRequestSettings | null;
  telemetry_retention?: TelemetryRetentionSetting | null;
}

/** Pull requests from Tempa for a Git tenant (TEMPA-089). */
export interface PullRequestSettings {
  enabled: boolean;
  /** Like tempa/: a draft's branch is <prefix>draft-…. */
  branch_prefix: string;
}

/** Why a connection test failed, so the form says what to fix. */
export type SourceTestReason = "url" | "credentials" | "host_key" | "branch" | "access" | "unreachable";

/** POST /v1/config/source/test (TEMPA-272): the branch head read with the source's credentials; nothing saved. */
export interface SourceTestResult {
  ok: boolean;
  branch: string;
  sha: string | null;
  /** SSH host keys seen for the first time: pinned by the first sync after saving. */
  host_keys: string[];
  /** git's reason (no secret in it) when the test failed. */
  error: string | null;
  reason: SourceTestReason | null;
}

export interface PlatformSettings {
  config_source: ConfigSourceSettings | null;
  /** SSH host keys pinned for the tenant's Git server (TEMPA-079); absent from an older api. */
  git_known_hosts?: string[];
  /** The source of truth (TEMPA-084); absent from an api before it. */
  config_mode?: ConfigMode;
  entra_tenant_ids: string[];
  mcp_urls: Record<string, string>;
  bootstrap_admins: string[];
  feature_flags: Record<string, boolean>;
  /** Rate limit overrides (`decide_per_minute`, ...), set by the operator (TEMPA-056); empty: the defaults. */
  limits: Record<string, number>;
  /** The login policy as it applies (defaults when none is stored); absent from an api before TEMPA-067. */
  login_policy?: LoginPolicy;
  /** The oldest supported CLI (TEMPA-114): the tenant's or the installation's, whichever is higher. */
  min_cli_version?: string | null;
  /** Approvals a draft needs before it is published (TEMPA-088); null: none. */
  publish_approvals?: PublishApprovals | null;
  /** Pull requests from Tempa for a Git tenant (TEMPA-089); absent from an api before it. */
  config_pull_requests?: PullRequestSettings;
  /** The platform owner's telemetry retention (TEMPA-285); null: none chosen. */
  telemetry_retention?: TelemetryRetentionSetting | null;
}

/** How long telemetry is kept, in days (TEMPA-285); a value left out comes from tenant.yaml or the default. */
export interface TelemetryRetentionSetting {
  events_days: number | null;
  aggregates_days: number | null;
}

/** The telemetry retention that applies (TEMPA-285), with the plan's cap. */
export interface RetentionStatus {
  events_days: number;
  aggregates_days: number;
  /** The most days the plan keeps telemetry; null: no cap (a custom retention). */
  plan_days: number | null;
  /** The plan's name. */
  plan: string;
  /** The installation's own tenant: no plan caps its retention. */
  exempt?: boolean;
}

export interface PublishApprovals {
  required: number;
  /** Per kind of the node the draft's changes lie under, instead of `required`. */
  by_kind: Partial<Record<"tenant" | "opco" | "dept" | "team" | "project", number>>;
}

/** A draft's approvals (TEMPA-088): what it needs at its level and who approved its current revision. */
export interface DraftApprovals {
  required: number;
  given: number;
  missing: number;
  /** The node the draft's changes lie under, its dotted path and kind. */
  level: string;
  level_path: string;
  level_kind: string;
  approvals: { approver: string; comment: string | null; at: string | null }[];
  /** Everyone who changed the draft: none of them may approve it. */
  authors: string[];
}

/** One harness's install commands, as `tempa setup` prints them (TEMPA-106). */
export interface HarnessSetup {
  id: string;
  name: string;
  support: string;
  commands: string[];
  /** What to do after the commands where the harness has no command for it (Codex: /plugins). */
  next: string | null;
}

/** The steps in the order tempa-api answers them (TEMPA-255): your own laptop first, then the team. */
export type OnboardingStepId =
  "install_and_login" | "first_decision" | "own_baseline" | "add_teams" | "invite_developers" | "choose_plan";

export interface OnboardingStep {
  id: OnboardingStepId;
  title: string;
  /** Derived on every read from devices, decide calls, config versions, the tree, people and the plan. */
  done: boolean;
  detail: string;
  /** install_and_login: the install commands per supported harness. */
  harnesses?: HarnessSetup[];
  /** install_and_login: `tempa setup` and `tempa setup --yes`. */
  commands?: string[];
  /** install_and_login: the login in the harness, then in a terminal for this installation and tenant. */
  login?: string[];
  /** own_baseline: the packs the tenant subscribes to. */
  packs?: string[];
  /** A tempa-web page that does the step. */
  link?: string;
  docs?: string;
}

/** GET /v1/tenant/onboarding (TEMPA-106): the tenant's first-run checklist. */
export interface Onboarding {
  tenant: string;
  /** `public` since the plugin repositories are public (TEMPA-110); an older API says `private-plugin-repos`. */
  install_path: string;
  steps: OnboardingStep[];
  done: number;
  total: number;
  complete: boolean;
  dismissed: boolean;
  dismissed_at: string | null;
  dismissed_by: string | null;
}

export interface TenantSettings {
  tenant: string;
  home: boolean;
  platform: PlatformSettings;
  sources: Record<keyof PlatformSettings, SettingSource>;
  editable: string[];
  config: {
    profile_ttl_seconds: number | null;
    retention_days: Record<string, number> | null;
    default_node: string | null;
  };
  /** The plan, its entitlements and the usage against them (TEMPA-071); null from a tempa-api before plans. */
  plan: TenantPlan | null;
  /** The telemetry retention that applies (TEMPA-285); absent from a tempa-api before it. */
  retention?: RetentionStatus;
}

// --- plans and entitlements (TEMPA-071) --------------------------------------------------------------------

export type EntitlementKind = "limit" | "flag" | "set" | "level";
/**
 * How tempa-api holds a tenant to an entitlement (TEMPA-286): `hard` refuses or applies it, `soft` gives the
 * platform owners a notice and refuses nothing, `not_applied` is stated and not checked yet, `none` is not a limit.
 */
export type EntitlementEnforcement = "hard" | "soft" | "not_applied" | "none";
/** A plan's value: a limit (null: unlimited), a flag, a level, or a set's members. */
export type EntitlementValue = number | boolean | string | string[] | null;

/** EUR excluding VAT, decimal strings; null is by agreement. */
export interface PlanPrice {
  currency: "EUR";
  per_developer_month: string | null;
  per_developer_month_billed_monthly: string | null;
  minimum_developers: number | null;
  minimum_year: string | null;
  from: boolean;
}

export interface PlanInfo {
  id: string;
  name: string;
  description: string;
  public: boolean;
  /** The plan the pricing page highlights (at most one); absent from an older tempa-api. */
  recommended?: boolean;
  /** At most five short benefits for the pricing card; absent from an older tempa-api. */
  highlights?: string[];
  price: PlanPrice;
  entitlements: Record<string, EntitlementValue>;
}

export interface TenantEntitlement {
  key: string;
  name: string;
  kind: EntitlementKind;
  unit: string | null;
  /** TEMPA-286; absent from an older tempa-api. */
  enforcement?: EntitlementEnforcement;
  value: EntitlementValue;
  /** What the tenant uses now, where it is measured; null: not measured. */
  usage: number | string | boolean | null;
  over: boolean;
}

export interface CatalogueMeta {
  version: number;
  /** `proposal` until TEMPA-070 decides the tiers. */
  status: "proposal" | "decided";
  decided_by: string | null;
  note: string;
}

export interface TenantPlan {
  tenant: string;
  /** `assigned` is false on the catalogue's default plan (nobody put the tenant on a plan). */
  plan: PlanInfo & { assigned: boolean };
  catalogue: CatalogueMeta;
  entitlements: TenantEntitlement[];
  /** The entitlement keys the tenant's usage is over. */
  over: string[];
  /** One notice per key it is over, for platform owners (TEMPA-075); absent from an older tempa-api. */
  notices?: PlanNotice[];
  /** `soft` (notices only, the default) or `hard` (new invites stop over the developer limit). */
  enforcement?: "soft" | "hard";
}

export interface PlanNotice {
  key: string;
  message: string;
}

/**
 * `GET|PUT /v1/operator/tenants/{id}/plan` (operators) and `/v1/partner/clients/{id}/plan` (the partner's
 * admins), TEMPA-209: the tenant's plan status, every plan of the catalogue it may be put on (public or not)
 * and the default plan that `plan: null` means.
 */
export interface ManagedTenantPlan extends TenantPlan {
  assignable_plans: PlanInfo[];
  default_plan: string;
  /** A PUT's answer: false when the tenant was on that plan already. */
  changed?: boolean;
}

/** One entitlement of the catalogue: what it means (TEMPA-071). */
export interface CatalogueEntitlement {
  key: string;
  kind: EntitlementKind;
  name: string;
  unit: string | null;
  description: string;
  /** A set's possible members, or a level's values from lowest to highest. */
  values: string[];
  /** The pricing page's comparison table groups its rows by this; absent from an older tempa-api. */
  group?: string;
  /** How a null limit reads ("Unlimited", or "Custom"); absent from an older tempa-api. */
  unlimited?: string;
  /** TEMPA-286; absent from an older tempa-api. */
  enforcement?: EntitlementEnforcement;
}

/** `GET /v1/plans`: the public plan catalogue, for the pricing page (TEMPA-102). */
export interface PlanCatalogue extends CatalogueMeta {
  default_plan: string;
  entitlements: CatalogueEntitlement[];
  /** The public plans, in display order. */
  plans: PlanInfo[];
}

export interface PlanRef {
  id: string;
  name: string;
  assigned: boolean;
}

// --- billing through Stripe (TEMPA-073) --------------------------------------------------------------------

export type BillingInterval = "month" | "year";

/** The subscription as tempa-api last saw it; Stripe owns it. */
export interface BillingSubscription {
  /** Stripe's status: active, trialing, past_due, unpaid, canceled, incomplete, ... */
  status: string;
  /** The catalogue plan of its price; null for a price the catalogue does not name. */
  plan: { id: string; name: string } | null;
  price: string | null;
  interval: BillingInterval | null;
  seats: number | null;
  current_period_end: string | null;
  cancel_at_period_end: boolean;
  /** TEMPA-074: when the free trial ends. */
  trial_end: string | null;
  /** A downgrade that waits for the period end. */
  pending_change: { plan: { id: string; name: string } | null; interval: BillingInterval; at: string } | null;
  /** After the subscription ended: the plan stays until then. */
  plan_until: string | null;
}

export interface PlanChangeResult {
  change: "upgrade" | "downgrade";
  /** `now`, or when a downgrade applies. */
  effective: string;
  /** What would be over the lower plan's limits (notices only). */
  over: { key: string; message: string }[];
  billing: TenantBilling;
}

export interface SoldPlan {
  id: string;
  name: string;
  description: string;
  price: PlanPrice;
  intervals: BillingInterval[];
}

export interface TenantBilling {
  tenant: string;
  enabled: boolean;
  /** Stripe Tax applies at checkout (EU VAT, reverse charge with a VAT id). */
  tax: boolean;
  plan: PlanRef;
  /** Who pays (TEMPA-170): the tenant itself, or its partner (then it buys nothing itself). */
  billed_to: BilledTo;
  /** The tenant has a Stripe customer (after its first checkout): the portal works. */
  customer: boolean;
  subscription: BillingSubscription | null;
  plans: SoldPlan[];
  /** Dunning after a failed payment (TEMPA-077). */
  dunning: BillingDunning;
}

export interface BillingNotice {
  id: string;
  kind: "payment_failed" | "final_notice" | "suspended" | "payment_recovered";
  subject: string;
  body: string;
  created_at: string | null;
}

export interface BillingDunning {
  state: "ok" | "past_due" | "final_notice" | "suspended";
  past_due_since: string | null;
  grace_ends: string | null;
  /** Whether the installation suspends a tenant after the grace period (off by default: notices only). */
  suspends: boolean;
  notices: BillingNotice[];
}

export type BilledTo = "client" | "partner";

/** A partner's billing (TEMPA-170): its own, and who pays for each client. */
export interface PartnerBilling extends TenantBilling {
  clients: {
    id: string;
    name: string;
    status: string;
    billed_to: BilledTo;
    /** This month's active developers so far, for the clients the partner pays for. */
    active_developers: number | null;
  }[];
  this_month: {
    as_of: string;
    own_active_developers: number;
    wholesale_active_developers: number;
    seats: number;
  };
}

export interface CheckoutRequest {
  plan: string;
  interval: BillingInterval;
}

export interface CheckoutLink {
  url: string;
  seats: number;
}

export interface Invoice {
  id: string;
  number: string | null;
  status: string | null;
  currency: string;
  /** Decimal strings in `currency`. */
  total: string | null;
  amount_due: string | null;
  amount_paid: string | null;
  created: string | null;
  period_start: string | null;
  period_end: string | null;
  hosted_invoice_url: string | null;
  invoice_pdf: string | null;
}

export interface InvoicePage {
  invoices: Invoice[];
  has_more: boolean;
  /** The `after` of the next page. */
  next: string | null;
}

// --- work board (TEMPA-036/037) ---------------------------------------------------------------------------

export interface WorkItem {
  key: string;
  url: string | null;
  title: string | null;
  tracker: string | null;
}

export interface WorkPerson {
  name: string;
  you: boolean;
}

export interface WorkStep {
  step: string;
  sub_step: string | null;
}

export interface WorkNowRow {
  session: string;
  team: string | null;
  node: string;
  /** Null when the node shows the team only. */
  person: WorkPerson | null;
  item: WorkItem | null;
  branch: string | null;
  step: WorkStep | null;
  step_since: string | null;
  started_at: string | null;
  last_seen_at: string | null;
  activity: { prompts: number; tool_calls: number; cost_usd: number };
  /** The session's coding harness (TEMPA-136); `unknown` when no event says. */
  harness: HarnessId | string;
}

export interface WorkNow {
  node: string;
  scopes: string[];
  own_only: boolean;
  online_within_seconds: number;
  at: string;
  rows: WorkNowRow[];
}

export interface WorkDeliveredRow {
  item: WorkItem;
  team: string | null;
  /** Names the node allows to show; everyone else is counted in `others`. */
  people: string[];
  others: number;
  first_at: string | null;
  delivered_at: string | null;
  seconds_to_deliver: number;
  steps: { step: string; seconds: number }[];
  sessions: number;
  cost_usd: number;
  tokens: number;
  /** The coding harnesses its sessions ran in (TEMPA-136), sorted. */
  harnesses: string[];
}

/** One card of the kanban view (TEMPA-047): a work item in progress or delivered in the period. */
export interface WorkItemCard {
  item: WorkItem;
  team: string | null;
  /** Names the node allows to show; everyone else is counted in `others`. */
  people: string[];
  others: number;
  you: boolean;
  /** Its latest step; `deliver` once delivered; null before any step. */
  column: string | null;
  step: WorkStep | null;
  step_since: string | null;
  first_at: string | null;
  last_at: string | null;
  delivered_at: string | null;
  /** A session on it was active within `online_within_seconds`. */
  live: boolean;
  sessions: number;
  /** The cost of its whole sessions (#675), as the delivered list counts it. */
  cost_usd: number;
  /** The coding harnesses its sessions ran in, sorted. */
  harnesses: string[];
}

export interface WorkItems {
  node: string;
  scopes: string[];
  own_only: boolean;
  from: string;
  to: string;
  /** The policy filter, null without one. */
  policy?: string | null;
  online_within_seconds: number;
  at: string;
  /** How the rows are paged (#675): per kanban column, or `all` as one list. */
  group: "column" | "all";
  /** Cards at most per column (or of the list); null for all. */
  limit: number | null;
  /** Items per column (an item without a step counts in refine), or `{ all: n }`: also those not returned. */
  totals: Record<string, number>;
  rows: WorkItemCard[];
}

/** The paging of `/v1/work/items` (#675). */
export interface WorkItemsQuery extends WorkQuery {
  /** Cards at most per column (or of the list). */
  limit?: number;
  /** `column:n`: skip the first n cards of that column. */
  offset?: string[];
  /** `column:n`: n cards at most in that column instead of `limit`. */
  column_limit?: string[];
  /** `all` pages every item as one list, live first, then the most recent. */
  group?: "column" | "all";
}

/** One event of a work item's log (TEMPA-049). Never prompt text or command lines. */
export interface WorkLogEvent {
  at: string | null;
  session: string;
  event: string;
  kind: "decision" | "tool" | "prompt" | "model" | "error" | "step" | "item" | "session" | "other";
  notable: boolean;
  person: WorkPerson | null;
  team: string | null;
  origin?: "tempa" | "claude-code";
  tool?: string | null;
  decision?: string | null;
  source?: string | null;
  policies?: string[];
  success?: boolean;
  duration_ms?: number | null;
  model?: string | null;
  cost_usd?: number | null;
  status_code?: string | null;
  step?: string | null;
  sub_step?: string | null;
  key?: string | null;
  what?: string;
}

export interface WorkLogSession {
  session: string;
  person: WorkPerson | null;
  team: string | null;
  first_at: string | null;
  last_at: string | null;
  events: number;
  cost_usd: number;
}

export interface WorkItemLog {
  node: string;
  own_only: boolean;
  at: string;
  item: WorkItem;
  team: string | null;
  people: string[];
  others: number;
  first_at: string | null;
  last_at: string | null;
  delivered_at: string | null;
  step: WorkStep | null;
  steps: { step: string; seconds: number }[];
  sessions: WorkLogSession[];
  cost_usd: number;
  truncated: boolean;
  events: WorkLogEvent[];
}

export interface WorkDelivered {
  node: string;
  scopes: string[];
  own_only: boolean;
  from: string;
  to: string;
  /** The policy filter, null without one. */
  policy?: string | null;
  rows: WorkDeliveredRow[];
}

export interface WorkQuery {
  node?: string;
  from?: string;
  to?: string;
  /** Only the work with a session in which this Tempa policy decided in the period (TEMPA-274). */
  policy?: string;
}

/**
 * Where a role comes from: an Entra group in the config repo, granted in Tempa, the dev-only demo, or the
 * tenant's partner for one of its own people (TEMPA-168).
 */
export type MemberSource = "config" | "manual" | "demo" | "partner";

export interface Member {
  user_id: string;
  email: string;
  name: string | null;
  roles: { role: Role; source: MemberSource }[];
}

export interface Invitation {
  id: string;
  email: string;
  role: Role;
  node: string;
  status: "pending" | "accepted" | "revoked" | "expired";
  invited_by: string;
  created_at: string | null;
  expires_at: string;
}

/** GET /v1/nodes/{id}/members (TEMPA-064). */
export interface NodeMembers {
  node: string;
  path: string;
  /** People with a role on exactly this node; roles on ancestors are not repeated. */
  members: Member[];
  /** Invites that can still be accepted. */
  invitations: Invitation[];
  /** The roles the viewer may grant, revoke and invite on this node. Empty: read only. */
  assignable_roles: Role[];
}

export interface MemberChange {
  member: Member;
  changed?: boolean;
  revoked?: { role: Role; source: "manual" | "partner" };
}

export interface Invited {
  invitation: Invitation;
  /** A mail transport took the invite. */
  delivered: boolean;
  /** The single-use accept link when no mail was sent: shown to the admin once, to share. */
  accept_url: string | null;
}

export interface RevokedInvite {
  invitation: Invitation;
}

/** A verified domain's state (TEMPA-065): pending until its TXT record is found, lapsed when it is gone. */
export type DomainStatus = "pending" | "verified" | "lapsed";
/** What a sign-in with a provider-verified e-mail at the domain does. */
export type JoinPolicy = "off" | "join" | "approval";

export interface TenantDomain {
  domain: string;
  status: DomainStatus;
  join_policy: JoinPolicy;
  /** The node people join (as developer); null: joining cannot be on. */
  default_node: string | null;
  /** The DNS record to publish. */
  record: { type: "TXT"; name: string; value: string };
  verified_at: string | null;
  checked_at: string | null;
  /** Why the last check did not find the record. */
  check_error: string | null;
  created_by: string;
  created_at: string | null;
}

/** GET /v1/tenant/domains. */
export interface DomainList {
  domains: TenantDomain[];
  /** How often verified domains are checked again; 0: never. */
  recheck_hours: number;
}

export interface DomainAnswer {
  domain: TenantDomain;
}

/** POST /v1/tenant/domains/{domain}/verify. */
export interface DomainCheck extends DomainAnswer {
  check: { result: "match" | "mismatch" | "missing" | "error"; detail: string };
}

export interface DomainPolicyPatch {
  join_policy?: JoinPolicy;
  /** A node id; null clears it (only with joining off). */
  default_node?: string | null;
}

export interface JoinRequest {
  id: string;
  email: string;
  node: string;
  role: Role;
  domain: string | null;
  status: "pending" | "approved" | "denied" | "joined";
  created_at: string | null;
  decided_by: string | null;
  decided_at: string | null;
}

/** GET /v1/join-requests: the pending ones the viewer may decide. */
export interface JoinRequestList {
  join_requests: JoinRequest[];
}

export interface JoinDecision {
  join_request: JoinRequest;
}

export interface AcceptedInvite {
  accepted: { node: string; path: string; role: Role; granted: boolean };
  /** The invite's tenant: the person is a member there now (TEMPA-066). */
  tenant?: string;
  /** Its name (TEMPA-222). */
  organisation?: string;
  /** Whether the invite was sent to the person's own address. */
  address_matched?: boolean;
}

/** `POST /v1/invitations/preview` (TEMPA-222): what the invite is, before the person accepts it. */
export interface InvitePreview {
  tenant: string;
  organisation: string;
  /** The inviting admin's address. */
  inviter: string;
  role: Role;
  role_label: string;
  node: string;
  /** The address the invite was sent to. */
  email: string;
  expires_at: string;
}

/** One tenant the signed-in person belongs to (TEMPA-066). */
export interface MyTenant {
  id: string;
  name: string;
  /** The distinct roles the person holds there. */
  roles: Role[];
  /** The tenant this request works in. */
  current: boolean;
  /** The tenant the sign-in itself belongs to. */
  signin: boolean;
  /** `active`, `suspended` or `deleting` (TEMPA-055): only an active tenant can be switched into. */
  status?: "active" | "suspended" | "deleting";
}

export interface MyTenants {
  current: string;
  /** Null for a login without a tenant of its own (TEMPA-113). */
  signin: string | null;
  tenants: MyTenant[];
}

// --- MCP connections (TEMPA-092, TEMPA-099) ----------------------------------------------------------------

/** One MCP client connected as the viewer with Tempa's sign-in, in the current tenant. */
export interface McpConnection {
  id: string;
  client_id: string;
  /** What the client calls itself at registration: unverified. */
  client_name: string;
  /** Where the browser went back to after the consent (host, and the port for a loopback CLI). */
  redirect_host: string;
  scopes: string[];
  /** The login the connection was made with: entra, google, github, oidc or email. */
  provider: string;
  connected_at: string;
  last_used_at: string | null;
  /** When it ends (the tenant's login policy included); then the client signs in again. */
  ends_at: string;
  status: "active" | "revoked";
  /** Who the connection acts as: only in the tenant-wide list for platform owners; null for a removed user. */
  person?: { email: string; name: string | null } | null;
}

/** `GET /v1/me/mcp-connections`. */
export interface McpConnectionList {
  tenant: string;
  connections: McpConnection[];
}

/** One of the signed-in person's logins (TEMPA-212, `GET /v1/me/logins`); no provider subjects. */
export interface AccountLogin {
  id: string;
  /** entra, google, github, oidc or email. */
  provider: string;
  email: string | null;
  email_verified: boolean;
  last_login_at: string | null;
  added_at: string | null;
}

/** `GET /v1/me/logins`: the logins, and the providers a login can be added with here. */
export interface AccountLogins {
  logins: AccountLogin[];
  addable: { id: string; name: string }[];
}

/** `POST /v1/me/logins/start`: where the browser goes to add the login (on tempa-api's public URL). */
export interface LoginLinkStart {
  provider: string;
  path: string;
}

/** Where a person stands with an MCP server they sign in to themselves (TEMPA-283). */
export type McpSignInStatus = "not_connected" | "connected" | "needs_reconnect";

/** One per-user MCP endpoint of the person (`GET /v1/me/connections`); never a token. */
export interface McpSignIn {
  endpoint: string;
  description: string | null;
  /** `https://host` of the server. */
  origin: string | null;
  status: McpSignInStatus;
  connected_at: string | null;
  last_used_at: string | null;
  failed_at: string | null;
  scope: string | null;
  /** In the person's own profile (their default team); a sign-in outside it can only be disconnected. */
  in_profile: boolean;
  connect_url: string | null;
}

export interface McpSignInList {
  connections: McpSignIn[];
}

/** `GET /v1/tenant/connections`: per endpoint people sign in to, how many did; counts only (platform owners). */
export interface TenantSignInCounts {
  endpoints: Record<string, { connected: number; needs_reconnect: number }>;
}

export type McpAuth = "tempa-device" | "per-user" | "none";

/** One MCP endpoint of the live config (`GET /v1/context`). */
export interface ContextEndpoint {
  name: string;
  description: string | null;
  /** As developers get it: the tenant's `mcp_urls` entry first. */
  url: string;
  auth: McpAuth;
  scope: string | null;
  /** The tool allowlist; null exposes every tool the endpoint offers. */
  tools: string[] | null;
  /** Its file in the config, for example `mcp/company-docs.yaml`. */
  source: string;
  /** The library pack it came with, or null for the config's own. */
  pack: string | null;
  /** On the kill list: no profile carries it. */
  withdrawn: boolean;
}

/** An endpoint as one node's effective profile carries it. */
export interface NodeEndpoint {
  name: string;
  auth: McpAuth | null;
  tools: string[] | null;
  /** The path of the node that set it. */
  from: string;
}

/** Where a node's profile comes from: a `minimal` kill switch serves no endpoint (TEMPA-091). */
export type ContextVia = "live" | "canary" | "last_good" | "minimal";

export interface ContextNode {
  node: string;
  name: string;
  kind: NodeKind;
  path: string;
  repos: string[];
  via: ContextVia;
  endpoints: NodeEndpoint[];
}

/**
 * `GET /v1/context` (gap audit step 8): the live config's MCP endpoints and the nodes in the viewer's
 * config.read scope with theirs. `version` is null before the first publish.
 */
export interface McpContext {
  version: string | null;
  /** Strict mode (TEMPA-290): a repo no node registered gets no MCP endpoint. */
  strict_repos: boolean;
  endpoints: ContextEndpoint[];
  nodes: ContextNode[];
}

/** `POST /v1/me/connections/{endpoint}/start`: where the browser goes to sign in. */
export interface McpSignInStart {
  endpoint: string;
  authorize_url: string;
}

/** `GET /v1/operator/mcp-clients`: a client that registered itself with Tempa's OAuth (no people). */
export interface McpClientInfo {
  client_id: string;
  client_name: string;
  redirect_uris: string[];
  software_id: string | null;
  software_version: string | null;
  created_at: string;
  last_used_at: string | null;
  active_connections: number;
}

export interface McpClientList {
  clients: McpClientInfo[];
}

// --- the operator console (TEMPA-057): /v1/operator, for the installation's operators only ---------------

export type TenantStatus = "active" | "suspended" | "deleting";
export type TenantKind = "standard" | "partner";

/** Counters of one tempa-api process (they reset when it restarts); `replica` is its pod. */
export interface ReplicaRefusals {
  replica: string;
  since: string;
  refusals: { limit: string; scope?: string; refused: number }[];
}

export interface SyncRunInfo {
  tenant: string;
  at: string;
  trigger: "catch_up" | "webhook";
  outcome: "ingested" | "up_to_date" | "skipped" | "error";
  version: string | null;
  status: string | null;
  error: string | null;
}

export interface ConfigSyncState {
  replica: string;
  last_run: SyncRunInfo | null;
  last_error: SyncRunInfo | null;
}

export interface OperatorTenant {
  id: string;
  name: string;
  status: TenantStatus;
  /** The operators' note on a suspension; never shown to the tenant. */
  status_reason: string | null;
  status_changed_at: string | null;
  home: boolean;
  entra_tenant_ids: string[];
  created_at: string | null;
  counts: { users: number; devices_active_30d: number; nodes: number };
  live_config: { sha: string; published_at: string | null; age_seconds: number | null } | null;
  latest_config: { sha: string; status: string; created_at: string | null; errors: number } | null;
  config_sync: ConfigSyncState | null;
  rate_limits: ReplicaRefusals;
  /** The plan that applies (TEMPA-071); null from a tempa-api before plans. */
  plan: PlanRef | null;
  /** Partner tenants (TEMPA-168); absent from an older tempa-api. */
  kind?: TenantKind;
  partner_id?: string | null;
  suspended_by?: "operator" | "partner" | null;
  /** Who pays for it (TEMPA-170, TEMPA-253); absent from an older tempa-api. */
  billed_to?: BilledTo;
  /** Whether it has a platform owner of its own (TEMPA-253, the list only): a state, never who. */
  owner?: ClientOwner;
}

/** `GET /v1/operator/tenants`: searched, filtered, sorted and paged on the server (TEMPA-253). */
export interface OperatorTenantQuery {
  q?: string;
  status?: TenantStatus;
  kind?: TenantKind;
  /** A partner's id: its clients. */
  partner?: string;
  billed_to?: BilledTo;
  sort?: ClientSort;
  order?: "asc" | "desc";
  limit?: number;
  offset?: number;
}

export interface OperatorTenantList {
  replica: string;
  tenants: OperatorTenant[];
  /** A dedicated installation (TEMPA-059): creating tenants is off; absent from an older tempa-api. */
  dedicated?: boolean;
  /** Every tenant that matches, counted on the server (TEMPA-253). */
  total: number;
  offset: number;
  limit: number;
  /** The next page's offset; null on the last page. */
  next_offset: number | null;
  /** What a new tenant can be put on, in the catalogue's order. */
  plans: { id: string; name: string }[];
  default_plan: string;
  billing_enabled: boolean;
}

export type LimitKey =
  | "decide_per_minute"
  | "decide_device_per_minute"
  | "profile_per_minute"
  | "profile_device_per_minute"
  | "heartbeat_per_minute"
  | "mcp_per_minute"
  | "mcp_session_per_minute"
  | "ingest_per_minute"
  | "config_upload_per_minute"
  | "config_webhook_per_minute";

export interface OperatorTenantDetail extends OperatorTenant {
  operator_settings: { entra_tenant_ids: string[]; limits: Partial<Record<LimitKey, number>> };
  limits: { key: LimitKey; default: number; override: number | null }[];
  /** Set on the answer to a settings change. */
  changed?: { set: string[]; cleared: string[] };
  /** The tenants this one manages as their partner (TEMPA-168). */
  clients?: string[];
  directory_requests?: DirectoryRequest[];
  /** A dedicated installation (TEMPA-059): no partner relationships; absent from an older tempa-api. */
  dedicated?: boolean;
}

/** PATCH /v1/operator/tenants/{id}/partner (TEMPA-168): absent leaves it; `partner_id: null` detaches. */
export interface PartnerPatch {
  kind?: TenantKind;
  partner_id?: string | null;
}

/** An Entra directory a partner asked for one of its clients; an operator decides (TEMPA-168). */
export interface DirectoryRequest {
  id: string;
  tenant: string;
  /** The client's name, in the operators' list. */
  tenant_name?: string;
  partner: string;
  directory: string;
  status: "pending" | "approved" | "denied";
  requested_by: string;
  created_at: string | null;
  decided_by: string | null;
  decided_at: string | null;
  /** Why an operator denied it. */
  reason: string | null;
}

export interface DirectoryRequestList {
  requests: DirectoryRequest[];
}

// --- partner tenants (TEMPA-168): /v1/partner, for a partner's partner admins ------------------------------

export interface PartnerAccess {
  /** The person's user in the client. */
  user_id: string;
  email: string;
  name: string | null;
  roles: { node: string | null; path: string; role: ClientRole }[];
}

export interface PartnerClient {
  id: string;
  name: string;
  status: TenantStatus;
  suspended_by: "operator" | "partner" | null;
  status_changed_at: string | null;
  created_at: string | null;
  partner_id: string;
  /** Who pays for it (TEMPA-170); absent from an older tempa-api. */
  billed_to?: BilledTo;
  entra_tenant_ids: string[];
  counts: { users: number; nodes: number; devices_active_30d: number; partner_people: number };
  directory_requests: DirectoryRequest[];
}

/** Whether a client has a platform owner of its own (TEMPA-253): a state, never who. */
export type ClientOwner = "joined" | "invited" | "expired" | "none";

/** A row of the client list (TEMPA-253): the client's facts plus its plan, payer and owner. */
export interface PartnerClientRow extends PartnerClient {
  billed_to: BilledTo;
  plan: PlanRef;
  owner: ClientOwner;
}

export type ClientSort = "name" | "id" | "created_at" | "status";

/** `GET /v1/partner/clients`: searched, filtered, sorted and paged on the server (TEMPA-253). */
export interface PartnerClientQuery {
  q?: string;
  status?: TenantStatus;
  billed_to?: BilledTo;
  sort?: ClientSort;
  order?: "asc" | "desc";
  limit?: number;
  offset?: number;
}

export interface PartnerClientList {
  partner: string;
  clients: PartnerClientRow[];
  /** Every client that matches, counted on the server. */
  total: number;
  offset: number;
  limit: number;
  /** The next page's offset; null on the last page. */
  next_offset: number | null;
  /** What a new client can be put on, in the catalogue's order. */
  plans: { id: string; name: string }[];
  default_plan: string;
  billing_enabled: boolean;
}

export interface PartnerClientDetail extends PartnerClient {
  root_node: string;
  access: PartnerAccess[];
  assignable_roles: ClientRole[];
  /** The partner's packs the client subscribes to (TEMPA-169); absent from an older tempa-api. */
  packs?: ClientPackStatus[];
  /** The client's nodes in tree order, where a role can be given (TEMPA-253); absent from an older tempa-api. */
  nodes?: ClientNode[];
  /** The client's branding as the partner set it (#676); null without, absent from an older tempa-api. */
  branding?: Branding | null;
}

/** A node of a client's tree, for the grant's node picker (TEMPA-253): structure only. */
export interface ClientNode {
  key: string;
  name: string;
  kind: string;
  /** Node keys from the tenant down, joined with dots. */
  path: string;
}

export interface CreatedClient extends PartnerClient {
  platform_owner_invite: CreatedTenant["platform_owner_invite"];
  /** The roles the partner's own people got at create (TEMPA-253); absent from an older tempa-api. */
  colleagues?: PartnerAccess[];
}

export interface PartnerAccessChange {
  client: string;
  access: PartnerAccess | null;
  changed?: boolean;
  revoked?: { role: ClientRole };
}

/** One client of a partner person (TEMPA-291): the roles the partner gave there, and counts. */
export interface PartnerPersonClient {
  id: string;
  name: string;
  status: TenantStatus;
  /** The person's user in the client. */
  user_id: string;
  roles: PartnerAccess["roles"];
  /** The client gave the person a role itself (which one is the client's): revoking keeps it, and their
   * devices and MCP connections there. */
  client_roles: boolean;
  /** Device logins not revoked. */
  devices: number;
  /** Live MCP connections to Tempa in the client. */
  mcp_connections: number;
  last_active_at: string | null;
}

/** One of the partner's people across its clients (TEMPA-291); `person` is their account id. */
export interface PartnerPerson {
  person: string;
  email: string;
  name: string | null;
  last_active_at: string | null;
  devices: number;
  mcp_connections: number;
  clients: PartnerPersonClient[];
}

/** GET /v1/partner/people. */
export interface PartnerPeopleList {
  partner: string;
  people: PartnerPerson[];
}

/** POST /v1/partner/people/{person}/revoke: what ended in each client; `changed` false when nothing was left. */
export interface PartnerPersonRevoke {
  person: string;
  email: string | null;
  changed: boolean;
  clients: {
    client: string;
    name: string;
    user_id: string;
    roles: PartnerAccess["roles"];
    devices_revoked: number;
    mcp_connections_revoked: number;
    /** The client gave the person a role itself: that role, their devices and connections there stay. */
    kept_client_roles: boolean;
  }[];
}

/** GET /v1/tenant/partner: who manages this tenant and the roles its people hold here. */
export interface TenantPartner {
  tenant: string;
  partner: { id: string; name: string } | null;
  access: PartnerAccess[];
}

/** PATCH /v1/operator/tenants/{id}/settings: absent leaves a key, null clears it, a value replaces it. */
export interface OperatorSettingsPatch {
  entra_tenant_ids?: string[] | null;
  limits?: Partial<Record<LimitKey, number>> | null;
}

export interface NewTenant {
  id: string;
  name: string;
  entra_tenant_ids?: string[];
  platform_owner?: string;
}

/** `POST /v1/partner/clients` (TEMPA-253): a tenant on a plan (absent: the default) and with its payer. */
export interface NewClient extends NewTenant {
  plan?: string;
  billed_to?: BilledTo;
  /** The partner's own people who get a role on the client's tenant node (TEMPA-253). */
  colleagues?: { email: string; role: ClientRole }[];
}

/** `POST /v1/operator/tenants` (TEMPA-253): a tenant on a plan, as a partner's client, with its payer. */
export interface NewOperatorTenant extends NewTenant {
  plan?: string;
  partner_id?: string;
  /** `partner` only with a `partner_id`. */
  billed_to?: BilledTo;
}

export interface CreatedTenant extends OperatorTenant {
  platform_owner_invite: {
    id: string;
    email: string;
    role: Role;
    expires_at: string;
    delivered: boolean;
    accept_url: string | null;
  } | null;
  /** The installation's default packs (TEMPA-120, the free tier's baseline) published as the tenant's first
   * config; null when none are configured; absent from an older tempa-api. */
  initial_setup?: TenantInitialSetup | null;
}

export interface TenantInitialSetup {
  draft: { id: string; title: string } | null;
  packs: { pack: string; version: string; node: string }[];
  skipped: { pack: string; reason: string }[];
  published: { version: string } | null;
  publish_refused: string | null;
}

export interface DeletedTenant {
  tenant: string;
  deleted: Record<string, number>;
  telemetry: "deleted" | "pending";
  telemetry_job: string;
  /** The audit log and the tenant row go with the daily purge job (TEMPA-227); absent from older APIs. */
  audit_log?: "pending";
}

export interface TelemetryDeletion {
  id: string;
  tenant: string;
  requested_by: string;
  requested_at: string | null;
  attempts: number;
  last_error: string | null;
  completed_at: string | null;
  status: "deleted" | "pending";
}

export interface TelemetryDeletionList {
  deletions: TelemetryDeletion[];
}

export interface FleetSummary {
  devices: number;
  revoked: number;
  active_30d: number;
  stale: number;
  cli_versions: Record<string, number>;
  harnesses: Record<string, number>;
  latest_cli_version: string;
}

/** GET /v1/operator/tenants/{id}/support: read-only, recorded in the tenant's audit log. */
export interface TenantSupport {
  tenant: { id: string; name: string; status: TenantStatus };
  tree: TreeNode[];
  config_versions: {
    sha: string;
    status: string;
    errors: ConfigIssue[];
    created_at: string | null;
    published_at: string | null;
  }[];
  fleet: FleetSummary;
  audit: AuditEntry[];
}

export interface SyncedTenant {
  tenant: string;
  repo: string | null;
  interval_seconds: number | null;
  last_run: SyncRunInfo | null;
  last_error: SyncRunInfo | null;
}

export interface InstallationHealth {
  version: string;
  replica: string;
  database: {
    rls: "enforced" | "bypassed" | "unknown";
    migration: { current: string | null; expected: string | null; up_to_date: boolean };
  };
  clickhouse: { configured: boolean; reachable: boolean | null; error: string | null };
  config_sync: { replica: string; enabled: boolean; tenants: SyncedTenant[] };
  mail: { transport: string; configured: boolean };
  /** `kek_configured` is null until the secret store (TEMPA-053) exists. */
  secret_store: { kek_configured: boolean | null; note?: string };
  telemetry: { ingest_configured: boolean; deletion_writer_configured: boolean; pending_deletions: number };
  operators: number;
  rate_limits: ReplicaRefusals;
}

// --- the status page and incidents (TEMPA-131) -----------------------------------------------------------

export type ComponentStatus = "operational" | "degraded" | "outage";
export type IncidentSeverity = "sev1" | "sev2" | "sev3" | "sev4";
export type IncidentStatus = "investigating" | "identified" | "monitoring" | "resolved";

export interface IncidentUpdateEntry {
  at: string;
  status: IncidentStatus;
  message: string;
}

/** An incident as the public status page shows it: what operators wrote for customers, never who. */
export interface PublicIncident {
  id: string;
  title: string;
  severity: IncidentSeverity;
  status: IncidentStatus;
  components: string[];
  started_at: string;
  resolved_at: string | null;
  /** Newest first. */
  updates: IncidentUpdateEntry[];
}

export interface PublicStatus {
  status: ComponentStatus;
  components: { id: string; name: string; status: ComponentStatus }[];
  incidents: PublicIncident[];
  updated_at: string;
}

export interface OperatorIncident extends PublicIncident {
  created_by: string;
}

/** One installation in the fleet view (TEMPA-346): its last status report, or nulls before the first. */
export interface FleetInstallation {
  key: string;
  name: string;
  created_at: string;
  token_issued_at: string;
  revoked: boolean;
  last_report_at: string | null;
  /** No report for `stale_after_hours`. */
  stale: boolean;
  installation_id: string | null;
  version: string | null;
  edition: string | null;
  /** Each module's licence state (TEMPA-323): active, grace, read_only or inactive. */
  modules: { id: string; version: string; licence?: string | null }[];
  /** The licence file's state and dates; null before the first report or from an older installation. */
  licence: { state: string; expires: string | null; grace_ends: string | null } | null;
  health: Record<string, boolean>;
  /** Every `/readyz` check passed and the migrations match the image; null before the first report. */
  healthy: boolean | null;
  migrations: { current: string | null; expected: string | null; up_to_date: boolean } | null;
  telemetry_store: string | null;
  developers_30d: number | null;
}

export interface FleetList {
  installations: FleetInstallation[];
  stale_after_hours: number;
}

export interface NewInstallation {
  key: string;
  name: string;
}

/** A status report token, shown once. */
export interface InstallationToken {
  key: string;
  name?: string;
  token: string;
}

export interface RevokedInstallation {
  key: string;
  revoked: boolean;
}

export interface IncidentList {
  incidents: OperatorIncident[];
  /** Component id → name: what an incident can name. */
  components: Record<string, string>;
}

export interface NewIncident {
  title: string;
  severity: IncidentSeverity;
  components: string[];
  message: string;
  status?: IncidentStatus;
}

export interface IncidentUpdate {
  message: string;
  status?: IncidentStatus;
  severity?: IncidentSeverity;
  components?: string[];
}

/** The customer e-mail tempa-api drafts; it never sends it (`sent` is always false). */
export interface NotificationDraft {
  sent: false;
  subject: string;
  to: string[];
  bcc: string[];
  body: string;
  note: string;
}

// --- usage metering (TEMPA-072) --------------------------------------------------------------------------

/** One metered day (UTC); a metric is null when the job wrote no row for it. */
export interface UsageDay {
  day: string;
  active_developers: number | null;
  /** Distinct active developers from the 1st of the day's month up to this day. */
  active_developers_month: number | null;
  telemetry_events: number | null;
  decide_calls: number | null;
  computed_at: string | null;
}

/** A calendar month's distinct active developers from its 1st up to its last metered day in the range. */
export interface UsageMonth {
  month: string;
  active_developers: number | null;
  since: string;
  through: string;
}

export interface UsagePeriod {
  from: string;
  to: string;
  timezone: "UTC";
  days: UsageDay[];
  totals: {
    telemetry_events: number;
    decide_calls: number;
    active_developers_peak: number;
    metered_days: number;
  };
  months: UsageMonth[];
}

export interface TenantUsage extends UsagePeriod {
  tenant: string;
  name: string;
  status: TenantStatus;
}

export interface OperatorUsage {
  from: string;
  to: string;
  timezone: "UTC";
  tenants: TenantUsage[];
}

// --- cost per tenant (TEMPA-076) -------------------------------------------------------------------------

/** Money as tempa-api sends it: a decimal string in `currency`, rounded to cents. */
export type Money = string;

export interface CostModel {
  currency: string;
  tenant_month: Money;
  active_developer_month: Money;
  million_telemetry_events: Money;
  million_decide_calls: Money;
}

export interface CostEstimate {
  currency: string;
  total: Money;
  breakdown: { base: Money; developers: Money; telemetry: Money; decide: Money };
}

export interface TenantCost {
  tenant: string;
  name: string;
  status: TenantStatus;
  usage: Pick<UsagePeriod, "totals" | "months">;
  cost: CostEstimate;
  /** Null until billing exists (TEMPA-073). */
  revenue: Money | null;
  margin: Money | null;
}

// --- contact and demo requests (TEMPA-109) --------------------------------------------------------------

export type ContactKind = "demo" | "enterprise" | "question";
export type TeamSize = "1-10" | "11-50" | "51-200" | "201-1000" | "1000+";

/** `GET /v1/contact`: whether the form is on (Bridge configured). */
export interface ContactStatus {
  enabled: boolean;
}

/** `POST /v1/contact`, as `api/tempa_api/services/contact.py` `ContactRequest` takes it. */
export interface ContactRequest {
  request_id: string;
  kind: ContactKind;
  name: string;
  email: string;
  company: string;
  role: string;
  team_size: TeamSize | null;
  message: string;
  /** The honeypot: people leave it empty. */
  website: string;
}

// --- funnel analytics (TEMPA-108) -----------------------------------------------------------------------

/** A public page whose views count for the funnel. */
export type FunnelPage = "home" | "pricing" | "signup";

export type FunnelStep =
  | "visit_home"
  | "visit_pricing"
  | "visit_signup"
  | "signup_started"
  | "signup_completed"
  | "cli_installed"
  | "first_decision";

/** `GET /v1/operator/funnel`: counts per step, per day (UTC) and per ISO week. */
export interface FunnelReport {
  from: string;
  to: string;
  /** In funnel order. */
  steps: FunnelStep[];
  days: { day: string; steps: Record<FunnelStep, number> }[];
  weeks: { week: string; steps: Record<FunnelStep, number> }[];
  totals: Record<FunnelStep, number>;
}

/** A tenant that reached a funnel step and not the next one (TEMPA-282). */
export interface StuckTenant {
  tenant: string;
  name: string;
  status: TenantStatus;
  reached_at: string;
  age_days: number;
  /** The first platform owner, else the account that signed it up; null when there is neither. */
  owner: { email: string; name: string | null } | null;
}

/** `GET /v1/operator/funnel/stuck`: per tenant step, who reached it in the range and not the next. */
export interface FunnelStuck {
  from: string;
  to: string;
  steps: {
    step: FunnelStep;
    next: FunnelStep;
    /** Tenants that reached the step in the range: the funnel's total for it. */
    reached: number;
    stuck_total: number;
    /** Longest stuck first, at most 200. */
    stuck: StuckTenant[];
  }[];
}

/** `GET /v1/operator/search?q=` (TEMPA-282): at most `limit` per kind, each with its tenant. */
export interface OperatorSearch {
  query: string;
  tenants: { id: string; name: string; status: TenantStatus }[];
  people: { user_id: string; email: string; name: string | null; tenant: string; tenant_name: string }[];
  devices: {
    id: string;
    name: string | null;
    owner: string;
    tenant: string;
    tenant_name: string;
    last_seen_at: string | null;
    revoked: boolean;
  }[];
  limit: number;
  truncated: boolean;
}

export interface OperatorCosts {
  from: string;
  to: string;
  timezone: "UTC";
  currency: string;
  cost_model: CostModel;
  revenue_note: string | null;
  tenants: TenantCost[];
  totals: { cost: Money; revenue: Money | null; margin: Money | null };
}

// --- config drafts (TEMPA-084) ---------------------------------------------------------------------------

/** The tenant's source of truth: the config repo (a change is a pull request) or Tempa (drafts publish). */
export type ConfigMode = "git" | "managed";

export interface VersionRef {
  id: string;
  /** The version's name in its source: a git key, an upload id, a draft id. */
  ref: string;
  source: string;
  status: string;
}

export interface DraftFileEntry {
  path: string;
  blob: string;
  mode: string;
  size: number;
}

/** What stands between a draft and a publish: rebase onto live, fix errors, a pull request (git mode). */
export type DraftAction = "rebase" | "fix" | "pull_request" | "rollout" | "approval" | "none";

export interface ConfigDraft {
  id: string;
  title: string;
  status: "open" | "published" | "discarded";
  /** Bumped by every change; send it back so a change on top of an older state is refused. */
  revision: number;
  bundle_id: string;
  base: VersionRef | null;
  base_is_live: boolean;
  valid: boolean;
  errors: number;
  warnings: number;
  issues: ConfigIssue[];
  mode: ConfigMode;
  publish: { allowed: boolean; action: DraftAction | null; reason: string | null };
  published_version: string | null;
  /** Its approvals (TEMPA-088); absent from an api before it. */
  approvals?: DraftApprovals;
  /** A Git tenant with pull requests from Tempa turned on (TEMPA-089); absent from an api before it. */
  pull_requests?: boolean;
  /** The draft's newest pull request (TEMPA-089). */
  pull_request?: DraftPullRequest | null;
  /** The uploaded package (TEMPA-082) or pack subscription (TEMPA-118) the draft was made from; null for a
   * draft started from a version. */
  origin: AnyDraftOrigin | null;
  /** What the draft is for beyond its title, such as a pack update's changelog (TEMPA-118). */
  description?: string | null;
  created_by: string | null;
  updated_by: string | null;
  created_at: string | null;
  updated_at: string | null;
  /** On a single draft: its files; null when its tree was garbage collected (a discarded draft). */
  files?: DraftFileEntry[] | null;
}

/** A draft pushed as a branch of the config repo, with its pull request (TEMPA-089). */
export interface DraftPullRequest {
  branch: string;
  sha: string;
  /** Opened through the GitHub App: its page and number. */
  url: string | null;
  number: number | null;
  /** Without the app: the host's page to open it (null for a host Tempa does not know). */
  compare_url: string | null;
  revision: number;
  base: string;
  error: string | null;
  at: string;
  by: string;
}

/** How a draft's tree was made: an uploaded package (TEMPA-082) or a library pack subscription (TEMPA-118). */
export type AnyDraftOrigin = DraftOrigin | PackDraftOrigin | PartnerDraftOrigin | InstallationDraftOrigin;

/** A new tenant's initial setup with the installation's default packs (TEMPA-120, the free tier's baseline). */
export interface InstallationDraftOrigin {
  source: "installation";
  kind: "initial";
  packs: { pack: string; version: string }[];
}

/** A new client's initial setup with its partner's default packs (TEMPA-169): one draft for all of them. */
export interface PartnerDraftOrigin {
  source: "partner";
  kind: "initial";
  partner: string;
  packs: { pack: string; version: string }[];
}

/** A library pack subscription's draft (TEMPA-118): subscribing, an update proposal, or unsubscribing. */
export interface PackDraftOrigin {
  source: "pack";
  kind: "subscribe" | "update" | "unsubscribe";
  pack: string;
  version: string;
}

/** A config package (TEMPA-082): publishing its draft records an `upload` version. */
export interface DraftOrigin {
  source: "upload";
  filename: string;
  /** `sha256:<hex>` of the archive. */
  sha256: string;
  size: number;
  format: "zip" | "tar.gz";
  /** The top-level folder that was stripped, if any. */
  stripped: string | null;
  /** Entries left out (macOS metadata, `.git`). */
  skipped: number;
}

/** Where a tenant's config lives in Git, for links: never its credentials (the drafts list, config.read). */
export type ConfigSourceLocation =
  | { kind: "github"; repo: string; branch: string; path: string }
  | { kind: "git"; url: string; branch: string; path: string };

export interface DraftList {
  mode: ConfigMode;
  /** Why drafts cannot be published here (git mode), or null. */
  refusal: string | null;
  live: VersionRef | null;
  drafts: ConfigDraft[];
  /** The tenant's config source, null without one; absent from an older tempa-api. */
  source?: ConfigSourceLocation | null;
  /** Where the source comes from: the tenant's own, the installation's (home tenant), or none. */
  source_from?: "tenant" | "environment" | "default";
}

export interface DraftFile extends DraftFileEntry {
  revision: number;
  binary: boolean;
  content: string | null;
  content_base64: string | null;
}

export interface DraftFileWrite {
  path: string;
  content?: string;
  content_base64?: string;
  executable?: boolean;
  revision?: number;
}

export interface DraftFileDiff {
  path: string;
  status: "added" | "removed" | "changed";
  old: { blob: string; mode: string; size: number } | null;
  new: { blob: string; mode: string; size: number } | null;
  binary: boolean;
  truncated: boolean;
  /** A unified diff for text files; null for binary, too large, or a mode change only. */
  diff: string | null;
}

export interface DraftSemantic {
  nodes: {
    added: string[];
    removed: string[];
    changed: {
      node: string;
      path: string;
      fields: string[];
      settings: { added: string[]; removed: string[]; changed: string[] };
    }[];
  };
  tenant: string[];
  assets: Record<string, { added: string[]; removed: string[]; changed: string[] }>;
  steps_changed: boolean;
  /** Library packs the config subscribes to (TEMPA-118); absent from an api before it. */
  packs?: { added: string[]; removed: string[]; changed: { pack: string; from: string; to: string }[] };
}

// --- library packs and subscriptions (TEMPA-117, TEMPA-118) --------------------------------------------

export interface LibraryPackVersionSummary {
  version: string;
  published_at: string;
  installable: boolean;
  yanked: { at: string; reason: string } | null;
  changes: string[];
}

export interface LibraryPackSummary {
  id: string;
  name: string;
  description: string;
  publisher: string;
  /** The partner that manages the tenant, when it published the pack (TEMPA-169). */
  from_partner?: PartnerRef | null;
  visibility: "public" | "partner_clients" | "private";
  /** The newest installable version, or null. */
  latest: string | null;
  /** The newest installable version's asset names by kind (TEMPA-121); absent from an older tempa-api. */
  contents?: PackContents;
  updated_at: string;
  versions: LibraryPackVersionSummary[];
}

/** A pack's asset kinds, by their settings key. */
export type PackKind = "standards" | "skills" | "commands" | "agents" | "policies" | "mcp";

export type PackContents = Partial<Record<PackKind, string[]>>;

/** One library pack version in full (`GET /v1/library/packs/{id}/versions/{v}`). */
export interface LibraryPackVersion extends LibraryPackVersionSummary {
  pack: string;
  name: string;
  description: string;
  publisher: string;
  bundle_id: string;
  file_count: number;
  total_size: number;
  requires: { tempa: string | null };
  contents: PackContents;
  /** Settings a subscriber can adopt, as in a node.yaml. */
  defaults: { settings?: Record<string, unknown> } | null;
  /** Newest first. */
  changelog: { version: string; date?: string | null; changes: string[] }[];
}

/** One asset of a pack version (TEMPA-121): the file that describes it and all its files. */
export interface LibraryAsset {
  name: string;
  description: string | null;
  /** The file to preview first: its Markdown, a skill's SKILL.md, a bundle's first Rego file. */
  path: string | null;
  files: string[];
  format: "markdown" | "rego" | "yaml";
}

export interface McpPlaceholder {
  name: string;
  description: string;
  example: string | null;
  /** A filled template needs every placeholder of its URL. */
  required: boolean;
}

/** An MCP template: an endpoint whose URL the subscriber fills in. */
export interface LibraryMcpTemplate extends LibraryAsset {
  url: string | null;
  auth: string;
  tools: string[] | null;
  placeholders: McpPlaceholder[];
  /** What to store as the tenant secret `mcp_credential:<name>`, if anything. */
  credential: { description: string | null } | null;
}

export interface LibraryAssets {
  pack: string;
  version: string;
  assets: Record<Exclude<PackKind, "mcp">, LibraryAsset[]> & { mcp: LibraryMcpTemplate[] };
  /** The MCP templates the pack's default settings use: adopting them needs their values. */
  default_mcp: string[];
}

/** One file of a pack version, for a read-only preview. */
export interface LibraryFile {
  pack: string;
  version: string;
  path: string;
  blob: string;
  mode: string;
  size: number;
  binary: boolean;
  content: string | null;
}

/** What subscribing would change (`POST /v1/library/subscriptions/preview`), before any draft. */
export interface SubscriptionPreview {
  pack: string;
  version: string;
  node: string;
  node_file: string;
  settings: { before: Record<string, unknown>; after: Record<string, unknown> };
  /** Default settings taken for keys the node does not set yet. */
  adopted: string[];
  /** Default settings the node sets already: its own stays. */
  kept: string[];
  /** The settings keys whose value changes. */
  changed: string[];
  /** The pack's assets the node's settings add. */
  assets: Record<PackKind, string[]>;
  /** MCP templates left out: no values given. */
  skipped_mcp: string[];
  files: { changed: string[]; removed: string[] };
}

export interface LibraryPackList {
  packs: LibraryPackSummary[];
  partner?: PartnerRef | null;
}

export interface PartnerRef {
  id: string;
  name: string;
}

export interface DraftRef {
  id: string;
  title: string;
  status: "open" | "published" | "discarded";
}

export interface PackSubscription {
  id: string;
  pack: string;
  node: string;
  /** The pinned version. */
  version: string;
  /** pending until its draft (or, in git mode, the commit of its files) is live. */
  status: "pending" | "active" | "unsubscribing" | "ended";
  proposals: boolean;
  /** The draft that subscribes (pending) or unsubscribes (unsubscribing). */
  draft: DraftRef | null;
  /** The open update proposal. */
  proposal: { version: string; draft: DraftRef | null } | null;
  created_by: string;
  created_at: string;
  updated_at: string;
  name: string | null;
  publisher: string | null;
  /** The partner that manages the tenant, when the pack is its (TEMPA-169): "from <partner>". */
  from_partner?: PartnerRef | null;
  latest: string | null;
  update_available: boolean;
  yanked: { at: string; reason: string } | null;
  warning: string | null;
}

export interface SubscriptionList {
  subscriptions: PackSubscription[];
  /** Packs in the live config without a subscription (files committed by hand). */
  untracked: string[];
  partner?: PartnerRef | null;
}

// --- partner content (TEMPA-169): /v1/partner/library, for a partner's partner admins ----------------------

export interface DefaultClientPack {
  pack: string;
  version: string;
  /** "tenant" (the client's tenant node) or a node key. */
  node: string;
  adopt_defaults: boolean;
}

export interface PartnerContentSettings {
  default_client_packs: DefaultClientPack[];
  /** Publish a brand-new client's initial setup at once (never anything later). */
  auto_publish_initial: boolean;
  forbid: string[];
}

export interface PartnerPackVersion extends LibraryPackVersionSummary {
  published_by: string;
}

export interface PartnerPack extends LibraryPackSummary {
  versions: PartnerPackVersion[];
}

export interface PartnerPackList {
  partner: string;
  packs: PartnerPack[];
  settings: PartnerContentSettings;
}

/** One of the partner's packs in a client: facts only, nothing of the client's own config. */
export interface ClientPackStatus {
  pack: string;
  /** The pinned version. */
  version: string;
  status: PackSubscription["status"];
  /** An open update proposal in the client. */
  proposal: { version: string } | null;
  latest: string | null;
  update_available: boolean;
}

export interface ClientPackStatusList {
  partner: string;
  packs: { id: string; name: string; visibility: string; latest: string | null; clients: number }[];
  clients: { id: string; name: string; status: TenantStatus; packs: ClientPackStatus[] }[];
}

// --- the partner overview (TEMPA-281): /v1/partner/overview and proposing to several clients ---------------

export type ClientAttention =
  | "suspended"
  | "no_live_config"
  | "config_invalid"
  | "low_enrolment"
  | "low_active_use"
  | "update_not_proposed";

/** One client in the partner's overview: numbers only, per team added up per client. */
export interface PartnerOverviewClient {
  id: string;
  name: string;
  status: TenantStatus;
  plan: PlanRef;
  config: {
    /** `invalid`: the newest version failed validation (the live one, if any, still serves). */
    state: "valid" | "invalid" | "none";
    live_version: string | null;
    last_published_at: string | null;
    invalid_since: string | null;
  };
  adoption: {
    teams: number;
    developers: number;
    enrolled: number;
    enrolment_rate: number | null;
    /** Developers with a harness session in the last `active_days`; null without a telemetry store. */
    active: number | null;
    active_rate: number | null;
    active_days: number;
    telemetry: "ok" | "not_configured" | "unavailable";
  };
  packs: { subscribed: number; proposals_open: number; updates_not_proposed: number };
  attention: ClientAttention[];
}

export interface PartnerOverview {
  partner: string;
  /** Below this share enrolled (or of enrolled active) a client needs attention. */
  low_share: number;
  totals: { clients: number; needs_attention: number };
  clients: PartnerOverviewClient[];
}

export type ProposalStatus = "proposed" | "draft_open" | "published" | "failed";

export interface PackProposalResult {
  pack: string;
  version: string;
  clients: { client: string; status: ProposalStatus; reason: string | null; version: string | null }[];
}

export interface SubscribeRequest {
  pack: string;
  node: string;
  version?: string;
  adopt_defaults?: boolean;
  proposals?: boolean;
  mcp_values?: Record<string, Record<string, string>>;
}

export interface SubscriptionChange {
  subscription: PackSubscription;
  draft: ConfigDraft | null;
  /** A git tenant: commit the draft's files instead of publishing it. */
  git: {
    message: string;
    refusal: string;
    archive: string;
    changed: string[];
    removed: string[];
  } | null;
}

export interface ProposalOutcome {
  subscription: string;
  pack: string;
  outcome: string;
  version: string | null;
  draft: string | null;
}

export interface DraftDiff {
  draft: string;
  revision: number;
  against: "base" | "live";
  version: VersionRef | null;
  summary: { added: number; removed: number; changed: number };
  files: DraftFileDiff[];
  valid: boolean;
  errors: number;
  /** Null while the draft has errors. */
  semantic: DraftSemantic | null;
}

export interface DraftPreviewRequest {
  node: string;
  user?: string;
  tool?: string;
  input?: Record<string, unknown>;
}

export interface DraftPreview {
  draft_id: string;
  revision: number;
  node: string;
  user: string | null;
  draft_errors: number;
  /** Null when the node is not in the draft (or the draft has errors). */
  draft: EffectiveProfile | null;
  /** Null when the node is not live (new in the draft) or nothing is live yet. */
  live: EffectiveProfile | null;
  changed: boolean;
  explain: { draft: Decision | null; live: Decision | null } | null;
}

export interface PublishedDraft extends ConfigDraft {
  version: VersionRef;
  /** The staged rollout, when the draft was published to canary nodes first (TEMPA-091). */
  rollout?: ConfigRollout | null;
}

// --- staged rollouts and kill switches (TEMPA-091) ------------------------------------------------------

export interface ConfigRollout {
  id: string;
  status: "active" | "promoted" | "aborted";
  version: VersionRef | null;
  /** The live version when it started. */
  base: VersionRef | null;
  /** The canary nodes; each gets the staged version with its subtree. */
  nodes: string[];
  created_by: string;
  created_at: string | null;
  ended_at: string | null;
  ended_by: string | null;
  end_reason: string | null;
}

export type KillSwitchMode = "last_good" | "minimal";

export interface KillSwitch {
  id: string;
  /** Null: the whole tenant. */
  node: string | null;
  mode: KillSwitchMode;
  fallback: VersionRef | null;
  reason: string;
  created_by: string;
  created_at: string | null;
  released_at: string | null;
  released_by: string | null;
}

/** Where a node's profile comes from. */
export type RolloutVia = "live" | "canary" | "last_good" | "minimal";

export interface RolloutNode {
  node: string;
  name: string;
  kind: NodeKindName;
  path: string;
  via: RolloutVia;
  /** The version ref its profile names (`kill-switch:<id>` for the minimal profile). */
  version: string;
  version_id: string | null;
  switch: string | null;
}

export interface RolloutOverview {
  live: VersionRef | null;
  rollout: ConfigRollout | null;
  kill_switches: KillSwitch[];
  /** What a `last_good` switch falls back to by default: the version live before the current one. */
  last_good: VersionRef | null;
  nodes: RolloutNode[];
  recent: ConfigRollout[];
}

export interface EngageKillSwitch {
  node: string | null;
  mode: KillSwitchMode;
  version?: string;
  reason: string;
}

export interface RebasedDraft extends ConfigDraft {
  rebased: boolean;
}

// --- the tree editor (TEMPA-085) ------------------------------------------------------------------------

export type SettingMode = "locked" | "extendable" | "open";
export type NodeKindName = "tenant" | "opco" | "dept" | "team" | "project";

/** One setting in the settings catalogue (`GET /v1/config/settings-catalogue`). */
export interface SettingSpec {
  key: string;
  label: string;
  /** list: asset names with add/remove; object: allow/ask/deny rule lists; entries: objects in add (policy
   * exceptions); value: a single value. */
  shape: "list" | "object" | "entries" | "value";
  description: string;
  modes: SettingMode[];
  default_mode: SettingMode;
  widget: "assets" | "rules" | "duration" | "select" | "toggle" | "json";
  /** list: the asset kind its items name (standard, skill, command, agent, mcp, bundle). */
  item_kind: string | null;
  fields: string[];
  /** JSON Schema: of one item (list), of each rule list (object), of the value (value). */
  value_schema: Record<string, unknown>;
  default: unknown;
  /** Per mode of the level above: what a lower level may still do. */
  inheritance: Partial<Record<SettingMode, string>>;
  docs: string;
}

export interface SettingsCatalogue {
  modes: Record<SettingMode, string>;
  kinds: NodeKindName[];
  roles: Role[];
  settings: SettingSpec[];
}

/** A setting as a node's file writes it. */
export interface RawSetting {
  mode?: SettingMode;
  add?: string[];
  remove?: string[];
  allow?: string[];
  ask?: string[];
  deny?: string[];
  value?: unknown;
}

export interface GroupBindingEntry {
  id: string;
  role: Role;
  default?: boolean;
}

export interface DraftTreeNode {
  id: string;
  kind: NodeKindName;
  name: string;
  parent: string | null;
  /** Node ids from the tenant down to this node. */
  path: string[];
  file: string;
  repos: string[];
  groups: GroupBindingEntry[];
  /** What this node's own file sets, not resolved. */
  settings: Record<string, RawSetting>;
  children: string[];
  issues: ConfigIssue[];
}

export interface DraftTree {
  draft: string;
  revision: number;
  valid: boolean;
  tenant: string;
  default_node: string | null;
  nodes: DraftTreeNode[];
  /** Node files that do not load: fix them in the file editor. */
  broken: { file: string; message: string }[];
  /** Issues outside the node files. */
  issues: ConfigIssue[];
  /** Asset names per kind (standard, skill, command, agent, mcp, bundle). */
  assets: Record<string, string[]>;
}

export type TreeOperation =
  | { op: "add_node"; id: string; kind: Exclude<NodeKindName, "tenant">; parent: string; name?: string }
  | { op: "update_node"; node: string; name?: string; repos?: string[]; groups?: GroupBindingEntry[] }
  | { op: "move_node"; node: string; parent: string }
  | { op: "delete_node"; node: string; force?: boolean }
  | ({ op: "set_setting"; node: string; key: string; unset?: boolean } & RawSetting)
  /** A setting of shape `entries` (policy_exceptions, TEMPA-278): `add` holds objects, checked by the server. */
  | { op: "set_setting"; node: string; key: string; mode?: SettingMode; add: Record<string, unknown>[] };

export interface TreeEdited extends ConfigDraft {
  applied: string[];
  tree: DraftTree;
}

// --- the asset editors (TEMPA-086) ----------------------------------------------------------------------

export type AssetKind = "standard" | "skill" | "command" | "agent" | "mcp";

/** What the editors need to know per asset kind (`kinds` of `GET /v1/config/drafts/{id}/assets`). */
export interface AssetKindInfo {
  kind: AssetKind;
  label: string;
  /** Where its file goes, for example `skills/<name>/SKILL.md`. */
  layout: string;
  /** The node setting whose add/remove lists name it. */
  setting: string;
  format: "markdown" | "yaml";
  /** Frontmatter fields it must have (Agent Skills, subagents: name and description). */
  required: string[];
  /** A skill has other files in its folder. */
  files: boolean;
  /** mcp: the endpoint form's JSON Schema. */
  schema?: Record<string, unknown>;
}

export interface AssetReference {
  node: string;
  list: "add" | "remove";
}

export interface AssetSummary {
  kind: AssetKind;
  name: string;
  /** Its main file. */
  path: string;
  /** A skill's folder. */
  folder: string | null;
  /** The library pack it comes from (read-only), or null for the config's own. */
  pack: string | null;
  read_only: boolean;
  description: string | null;
  /** A skill's other files, relative to its folder. */
  files: { path: string; size: number; content?: string | null }[];
  /** The nodes whose settings add or remove it. */
  used_by: AssetReference[];
  issues: ConfigIssue[];
}

export interface DraftAssets {
  draft: string;
  revision: number;
  valid: boolean;
  /** False when tenant.yaml does not load: then `used_by` is unknown. */
  references: boolean;
  kinds: AssetKindInfo[];
  assets: AssetSummary[];
}

export interface McpEndpointForm {
  url: string;
  /** per-user (TEMPA-283): each person signs in to the server themselves, through Tempa. */
  auth: "tempa-device" | "per-user" | "none";
  /** per-user only: the OAuth scope (absent: read). */
  scope?: string | null;
  /** null: every tool the server offers. */
  tools: string[] | null;
  description: string | null;
}

export interface DraftAsset extends AssetSummary {
  revision: number;
  /** The main file's text; null when it is not UTF-8 or too large. */
  content: string | null;
  /** Why it does not parse, or null. */
  error: string | null;
  /** Markdown kinds: the frontmatter's fields (null when they do not parse) and the body. */
  frontmatter?: Record<string, unknown> | null;
  body?: string | null;
  /** mcp: the registration as the form's fields. */
  endpoint?: McpEndpointForm | null;
}

export type AssetOperation =
  | {
      op: "put_asset";
      kind: AssetKind;
      name: string;
      create?: boolean;
      frontmatter?: Record<string, unknown>;
      body?: string;
      endpoint?: McpEndpointForm;
      /** A skill's other files: path in its folder → text, or null to remove it. */
      files?: Record<string, string | null>;
    }
  | { op: "rename_asset"; kind: AssetKind; name: string; to: string }
  | { op: "delete_asset"; kind: AssetKind; name: string; force?: boolean };

export interface AssetsEdited extends ConfigDraft {
  applied: string[];
  assets: DraftAssets;
}

// --- the policy editor (TEMPA-087) ----------------------------------------------------------------------

export type PolicyFileKind = "rule" | "test" | "samples" | "other";

export interface PolicyBundleFile {
  /** Relative to the bundle's folder. */
  file: string;
  path: string;
  kind: PolicyFileKind;
  size: number;
}

export interface PolicyReference {
  node: string;
  /** `bundles` is the same as `add` for policies. */
  list: "add" | "bundles" | "remove";
}

export interface PolicyBundleSummary {
  name: string;
  /** `policies/<name>`, or `packs/<pack>/policies/<name>`. */
  folder: string;
  pack: string | null;
  read_only: boolean;
  files: PolicyBundleFile[];
  rules: number;
  tests: number;
  /** How many samples its samples.yaml has; null without one (or when it is not valid). */
  samples: number | null;
  used_by: PolicyReference[];
  issues: ConfigIssue[];
}

export interface DraftPolicies {
  draft: string;
  revision: number;
  valid: boolean;
  /** False when tenant.yaml does not load: then `used_by` is unknown. */
  references: boolean;
  bundles: PolicyBundleSummary[];
  /** Issues about the bundles together (they do not compile together). */
  issues: ConfigIssue[];
}

export interface PolicyFile {
  bundle: string;
  file: string;
  path: string;
  kind: PolicyFileKind;
  pack: string | null;
  read_only: boolean;
  size: number;
  /** Null when it is not UTF-8 or too large to edit here. */
  content: string | null;
  revision: number;
  issues: ConfigIssue[];
}

export type SampleExpect = "allow" | "ask" | "deny" | "guidance" | "defer";

/** A sample event, as samples.yaml holds it: a shell `command`, or a `tool` with its input. */
export interface PolicySample {
  name: string;
  command?: string;
  tool?: string;
  kind?: string;
  type?: "tool.pre" | "tool.post";
  input?: Record<string, unknown>;
  node?: string;
  expect?: SampleExpect;
  reason?: string;
  guidance?: string;
  policy_ids?: string[];
}

export type PolicyOperation =
  | { op: "create_bundle"; name: string }
  | { op: "put_policy_file"; bundle: string; file: string; content?: string | null; create?: boolean }
  | { op: "rename_policy_file"; bundle: string; file: string; to: string }
  | { op: "delete_policy_file"; bundle: string; file: string }
  | { op: "rename_bundle"; name: string; to: string }
  | { op: "delete_bundle"; name: string; force?: boolean }
  | { op: "put_sample"; bundle: string; sample: PolicySample }
  | { op: "delete_sample"; bundle: string; name: string };

export interface PoliciesEdited extends ConfigDraft {
  applied: string[];
  policies: DraftPolicies;
}

export interface PolicyTestRequest {
  bundle?: string | null;
  node?: string | null;
  samples?: PolicySample[];
  unit_tests?: boolean;
  saved_samples?: boolean;
  trace?: boolean;
}

export interface RegoTestResult {
  file: string;
  line: number | null;
  package: string;
  name: string;
  outcome: "passed" | "failed" | "error" | "skipped";
  message: string | null;
  duration_ms: number;
}

export interface UnitTestRun {
  /** none: no test files; skipped: no opa on the server; error: the modules do not load. */
  status: "passed" | "failed" | "error" | "skipped" | "none";
  reason: string | null;
  opa: string | null;
  files: string[];
  results: RegoTestResult[];
  issues: ConfigIssue[];
  passed: number;
  failed: number;
}

export interface TraceDecision {
  action: "allow" | "ask" | "deny";
  reason: string | null;
}

/** How a decision came about (POST …/policies/test with `trace`). */
export interface DecisionTrace {
  kind: string | null;
  mcp?: { server: string; endpoint: string | null; tool: string } | null;
  /** Which part of the engine decides: shell_rules, mcp_allowlist, read_only, fetch_allowlist, ... */
  path: string;
  default_decision?: string;
  bundles: { name: string; decisions: TraceDecision[]; guidances: string[] }[];
  /** A shell line's commands, each with every bundle's decisions; null for other tools. */
  segments:
    { command: string; executable: string; decisions: (TraceDecision & { bundle: string })[] }[] | null;
}

export type SampleDecision =
  | (Decision & {
      node: string;
      bundles: string[];
      /** The bundle under test, when the node's profile did not have it and the run added it. */
      added: string | null;
      trace?: DecisionTrace;
      error?: undefined;
    })
  | { error: string; node?: string };

export interface SampleResult {
  name: string;
  bundle: string | null;
  /** `request`, or the samples.yaml it is in. */
  source: string;
  line: number | null;
  label: string;
  sample: PolicySample;
  node: string;
  draft: SampleDecision;
  live: SampleDecision | null;
  /** passed or failed against its expectations; ran when it expects nothing; error when it cannot run. */
  status: "passed" | "failed" | "ran" | "error";
  failures: string[];
  /** The draft decides differently from live. */
  changed: boolean;
}

export interface PolicyTestRun {
  draft: string;
  revision: number;
  bundle: string | null;
  valid: boolean;
  live: VersionRef | null;
  unit_tests: UnitTestRun | null;
  samples: SampleResult[];
  summary: {
    unit_tests: { status: UnitTestRun["status"]; passed: number; failed: number } | null;
    samples: { passed: number; failed: number; ran: number; error: number; changed: number };
  };
  /** Problems of samples.yaml files that are not valid. */
  issues: ConfigIssue[];
}
