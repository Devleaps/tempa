/**
 * Typed tempa-api client. `API_CALLS` is the registry of every call the UI makes (tech spec §10.1): the
 * UI/MCP parity test (api/tests/test_mcp_server.py) compares it with the MCP tools so anything the UI can do
 * an agent can do too. The token never reaches the browser: server components call tempa-api directly
 * (server-api.ts), and the browser reaches only the calls marked `browser` through the BFF proxy
 * (`/api/tempa/...`, bff.ts), which adds the token on the server.
 */
import type { AskDraftRequest, AskDraftResult, AsksReport } from "./asks";
import type { Branding, BrandingChange, BrandingPreview, TenantBranding } from "./branding";
import type { DecisionTrailDetail, DecisionTrailList } from "./decision-trail";
import type { SessionTrailDetail, SessionTrailList } from "./session-trail";
import type { OpenedEntry, Timeline, TimelineQuery } from "./trail-timeline";
import type {
  DeclarationBody,
  GitConnectionBody,
  GitConnectionList,
  TrailCheckDetail,
  TrailCheckList,
} from "./trail-checks";
import type { FoundCommit } from "./trail-commits";
import type { Guardrails } from "./guardrails";
import type { TenantPrivacy } from "./privacy";
import type {
  AcceptedInvite,
  BilledTo,
  PartnerBilling,
  CheckoutLink,
  CheckoutRequest,
  InvoicePage,
  PlanChangeResult,
  TenantBilling,
  LoginProviders,
  SigninTokens,
  SignupStatus,
  AuditActors,
  AuditForwardingBody,
  AuditForwardingSecretName,
  AuditForwardingState,
  ForwardingSecretValue,
  AuditPage,
  AuditQuery,
  AuditRangeCheck,
  ConfigDraft,
  ConfigExport,
  ConfigImport,
  ConfigMode,
  ConfigModeSwitch,
  ConfigRollout,
  EngageKillSwitch,
  KillSwitch,
  RolloutOverview,
  VersionRef,
  ConfigSourceState,
  ConfigSourceSettings,
  ConfigSyncList,
  ConfigVersion,
  SourceTestResult,
  ConfigVersionList,
  VersionDiff,
  VersionFile,
  VersionFiles,
  CreatedTenant,
  GeneratedSecret,
  GitHubAppBinding,
  GitHubAppState,
  DraftDiff,
  DraftFile,
  DraftFileWrite,
  DraftList,
  DraftPreview,
  DraftPreviewRequest,
  PublishedDraft,
  RebasedDraft,
  DraftTree,
  AssetKind,
  AssetOperation,
  AssetsEdited,
  DraftAsset,
  DraftAssets,
  DraftPolicies,
  PoliciesEdited,
  PolicyFile,
  PolicyOperation,
  PolicyTestRequest,
  PolicyTestRun,
  SettingsCatalogue,
  TreeEdited,
  TreeOperation,
  DeletedTenant,
  DeviceList,
  FleetFilter,
  FunnelPage,
  FunnelReport,
  FunnelStuck,
  OperatorSearch,
  ContactRequest,
  ContactStatus,
  DomainAnswer,
  DomainCheck,
  DomainList,
  DomainPolicyPatch,
  EffectiveProfile,
  LiveExplain,
  LiveExplainRequest,
  ViewAsList,
  InstallationHealth,
  Invited,
  JoinDecision,
  JoinRequestList,
  KillList,
  KpiList,
  KpiName,
  KpiQuery,
  KpiResult,
  LibraryAssets,
  LibraryFile,
  LibraryPackList,
  LibraryPackVersion,
  ManagedTenantPlan,
  SubscriptionPreview,
  PackSubscription,
  ProposalOutcome,
  SubscribeRequest,
  SubscriptionChange,
  SubscriptionList,
  McpClientList,
  McpContext,
  TenantSignInCounts,
  McpConnection,
  McpConnectionList,
  McpSignInList,
  McpSignInStart,
  AccountLogins,
  InvitePreview,
  LoginLinkStart,
  Me,
  MyDevice,
  MyDeviceList,
  NotificationChange,
  NotificationSettings,
  MyDecisionList,
  MyExplainRequest,
  MyProfile,
  ExceptionRequest,
  ExceptionRequestInbox,
  MyTenants,
  MemberChange,
  ClientRole,
  CreatedClient,
  DirectoryRequest,
  DirectoryRequestList,
  PartnerAccessChange,
  PartnerClient,
  PartnerClientDetail,
  PartnerClientList,
  PartnerClientQuery,
  NewClient,
  PartnerPeopleList,
  PartnerPersonRevoke,
  PartnerPatch,
  PartnerPackList,
  PartnerContentSettings,
  PartnerOverview,
  PackProposalResult,
  ClientPackStatusList,
  TenantPartner,
  NodeList,
  NodeMembers,
  Onboarding,
  Overview,
  OperatorSettingsPatch,
  OperatorTenant,
  OperatorTenantDetail,
  OperatorTenantList,
  OperatorTenantQuery,
  NewOperatorTenant,
  OperatorCosts,
  OperatorUsage,
  FleetList,
  InstallationToken,
  NewInstallation,
  RevokedInstallation,
  IncidentList,
  IncidentUpdate,
  NewIncident,
  NotificationDraft,
  OperatorIncident,
  PlanCatalogue,
  PublicStatus,
  Role,
  RevokedInvite,
  TelemetryDeletionList,
  TenantSecretList,
  TenantSecretMeta,
  TenantSettings,
  TenantSettingsPatch,
  TenantSupport,
  TreeNode,
  WorkDelivered,
  WorkItemLog,
  WorkItems,
  WorkItemsQuery,
  WorkNow,
  WorkQuery,
} from "./api-types";

export type HttpMethod = "GET" | "POST" | "PUT" | "PATCH" | "DELETE";

export interface ApiCall {
  method: HttpMethod;
  /** Path template; `{name}` segments are filled from path parameters. */
  path: string;
  /** What the UI uses it for. */
  purpose: string;
  /** The browser may make this call through the BFF proxy (client components). */
  browser?: true;
  /** Query parameters the BFF proxy forwards for this call; every other one is dropped. */
  query?: readonly string[];
  /** The body is a file's bytes (a config package), not JSON; the BFF proxy caps its size. */
  upload?: true;
}

export const API_CALLS = {
  login: { method: "POST", path: "/v1/auth/login", purpose: "record the sign-in in the audit log" },
  loginProviders: {
    method: "GET",
    path: "/v1/auth/providers",
    purpose: "the logins besides Microsoft this installation offers (Google, GitHub), for the login page",
  },
  signinToken: {
    method: "POST",
    path: "/v1/auth/token",
    purpose: "redeem a Google or GitHub sign-in's login code, or renew its access token (TEMPA-062)",
  },
  signupStatus: {
    method: "GET",
    path: "/v1/signup",
    purpose: "whether self-serve signup is open and with which logins, for the signup page (TEMPA-105)",
  },
  me: { method: "GET", path: "/v1/me", purpose: "who is signed in and their roles" },
  myTenants: {
    method: "GET",
    path: "/v1/me/tenants",
    purpose: "the tenants the signed-in person belongs to, for the tenant switcher",
  },
  // Your logins (TEMPA-212): the person's own logins, added only from a signed-in session.
  myLogins: {
    method: "GET",
    path: "/v1/me/logins",
    purpose: "the signed-in person's logins and the logins they may add",
    browser: true,
  },
  removeLogin: {
    method: "DELETE",
    path: "/v1/me/logins/{id}",
    purpose: "remove one of the person's logins (never the last one)",
    browser: true,
  },
  startLoginLink: {
    method: "POST",
    path: "/v1/me/logins/start",
    purpose: "a link request for adding a login, used by /api/account/logins/add (server side)",
  },
  // Connected apps (TEMPA-099): the person's own MCP connections.
  mcpConnections: {
    method: "GET",
    path: "/v1/me/mcp-connections",
    purpose: "the MCP clients connected as the viewer in this tenant",
    browser: true,
  },
  disconnectMcpConnection: {
    method: "POST",
    path: "/v1/me/mcp-connections/{id}/revoke",
    purpose: "end one of the viewer's MCP connections",
    browser: true,
  },
  // MCP servers each person signs in to themselves (TEMPA-283): Me, MCP servers.
  mySignIns: {
    method: "GET",
    path: "/v1/me/connections",
    purpose: "the per-user MCP servers of the viewer's profile and their sign-ins, with status",
    browser: true,
  },
  startSignIn: {
    method: "POST",
    path: "/v1/me/connections/{endpoint}/start",
    purpose: "begin signing in to a per-user MCP server, used by /api/me/servers/connect (server side)",
  },
  disconnectSignIn: {
    method: "DELETE",
    path: "/v1/me/connections/{endpoint}",
    purpose: "end the viewer's sign-in to a per-user MCP server",
    browser: true,
  },
  // Every member's MCP connections, for the tenant's platform owners (Settings, Connected apps).
  tenantMcpConnections: {
    method: "GET",
    path: "/v1/tenant/mcp-connections",
    purpose: "every member's MCP connections in this tenant, with the person each acts as",
    browser: true,
  },
  disconnectTenantMcpConnection: {
    method: "POST",
    path: "/v1/tenant/mcp-connections/{id}/revoke",
    purpose: "end any member's MCP connection in this tenant",
    browser: true,
  },
  // The Context page (gap audit step 8): the live MCP endpoints, which nodes get them, and sign-in counts.
  context: {
    method: "GET",
    path: "/v1/context",
    purpose: "the live config's MCP endpoints and, per node in the viewer's scope, which endpoints and tools",
  },
  tenantSignIns: {
    method: "GET",
    path: "/v1/tenant/connections",
    purpose: "per MCP server people sign in to, how many are connected and need a reconnect (counts only)",
  },
  // My devices (TEMPA-277): the person's own devices, with revoke.
  myDevices: {
    method: "GET",
    path: "/v1/me/devices",
    purpose: "the viewer's own devices with their CLI, sync and last-seen status",
    browser: true,
  },
  revokeMyDevice: {
    method: "POST",
    path: "/v1/me/devices/{id}/revoke",
    purpose: "revoke one of the viewer's own devices",
    browser: true,
  },
  // Notifications (TEMPA-279): the person's own e-mail settings.
  myNotifications: {
    method: "GET",
    path: "/v1/me/notifications",
    purpose: "the viewer's notification settings: kinds, defaults for their roles, the digest day",
    browser: true,
  },
  setMyNotifications: {
    method: "PUT",
    path: "/v1/me/notifications",
    purpose: "turn kinds of notification mail on or off, or choose the digest day",
    browser: true,
  },
  // My decisions and exception requests (TEMPA-278).
  myDecisions: {
    method: "GET",
    path: "/v1/me/decisions",
    purpose: "the viewer's own recent denies and asks, with their exception requests",
    browser: true,
  },
  // My profile (TEMPA-258): the person's own effective profile for a repo, and explain against it.
  myProfile: {
    method: "GET",
    path: "/v1/me/profile",
    purpose: "the viewer's own effective profile for a repo, with the why per item",
  },
  explainMine: {
    method: "POST",
    path: "/v1/me/explain",
    purpose: "the decision on the viewer's own profile for a command or a tool call, with how it comes about",
    browser: true,
  },
  myExceptionRequests: {
    method: "GET",
    path: "/v1/me/exception-requests",
    purpose: "the viewer's own exception requests with status, decline reason and draft",
    browser: true,
  },
  requestException: {
    method: "POST",
    path: "/v1/exception-requests",
    purpose: "ask for an exception from one of the viewer's own decisions",
    browser: true,
  },
  withdrawExceptionRequest: {
    method: "POST",
    path: "/v1/exception-requests/{id}/withdraw",
    purpose: "take back one of the viewer's own open exception requests",
    browser: true,
  },
  exceptionRequests: {
    method: "GET",
    path: "/v1/exception-requests",
    purpose: "the exception requests the viewer may decide, and how many are open (the nav badge)",
    browser: true,
  },
  draftFromExceptionRequest: {
    method: "POST",
    path: "/v1/exception-requests/{id}/draft",
    purpose: "make a config draft with a policy exception from a request",
    browser: true,
  },
  declineExceptionRequest: {
    method: "POST",
    path: "/v1/exception-requests/{id}/decline",
    purpose: "decline an exception request with a reason",
    browser: true,
  },
  // The operator console's registered MCP clients (TEMPA-092, TEMPA-099).
  mcpClients: {
    method: "GET",
    path: "/v1/operator/mcp-clients",
    purpose: "the MCP clients that registered with Tempa's OAuth, with their connection counts",
  },
  nodes: {
    method: "GET",
    path: "/v1/nodes",
    purpose:
      "the tree within the viewer's scope, with people, devices and enrolled share per node on request",
  },
  node: { method: "GET", path: "/v1/nodes/{id}", purpose: "one node" },
  effective: {
    method: "GET",
    path: "/v1/nodes/{id}/effective",
    purpose: "a node's (or a user's) effective profile with the why and the chain per item",
  },
  // TEMPA-273: the live node page's Explain panel and its "view as" choice.
  explainNode: {
    method: "POST",
    path: "/v1/nodes/{id}/explain",
    purpose: "the live decision for a command or a tool call on a node, with how it comes about",
    browser: true,
  },
  viewAs: {
    method: "GET",
    path: "/v1/nodes/{id}/view-as",
    purpose: "the people whose view of a node's profile the viewer may open",
  },
  audit: {
    method: "GET",
    path: "/v1/audit",
    purpose: "the audit log, filtered and paged, with the total",
  },
  // TEMPA-275: the audit log for auditors, all within the viewer's audit scope.
  auditActors: {
    method: "GET",
    path: "/v1/audit/actors",
    purpose: "who acted in the viewer's audit scope (actor suggestions)",
  },
  verifyAuditRange: {
    method: "GET",
    path: "/v1/audit/verify",
    purpose: "the hash chain check of the entries a page shows",
  },
  exportAuditEntries: {
    method: "GET",
    path: "/v1/audit/export",
    purpose: "the filtered audit entries as CSV or JSON (server-side, streams through /api/audit/entries)",
  },
  // TEMPA-133: the tenant's log with its hash chain, for platform owners; streams through /api/audit/export.
  exportAudit: {
    method: "GET",
    path: "/v1/tenant/audit/export",
    purpose: "the tenant's audit log as JSONL or CSV with its hash chain (server-side, /api/audit/export)",
  },
  // TEMPA-133: where the tenant's audit log is forwarded (Settings, Audit forwarding), for platform owners.
  auditForwarding: {
    method: "GET",
    path: "/v1/tenant/audit/forwarding",
    purpose: "the audit forwarding destination, its secret's name and how far delivery got",
    browser: true,
  },
  setAuditForwarding: {
    method: "PUT",
    path: "/v1/tenant/audit/forwarding",
    purpose: "set or change where the audit log is forwarded (webhook or OTLP)",
    browser: true,
  },
  removeAuditForwarding: {
    method: "DELETE",
    path: "/v1/tenant/audit/forwarding",
    purpose: "stop forwarding the audit log and forget the destination",
    browser: true,
  },
  // The evidence report and the DPIA starter (TEMPA-134, TEMPA-293) are the evidence module's routes
  // (TEMPA-324): its pages call them with `moduleGet` and `moduleRaw`.
  // TEMPA-292: platform owners and auditors of the whole tenant; the Privacy page renders it server-side.
  privacy: {
    method: "GET",
    path: "/v1/tenant/privacy",
    purpose: "what the tenant's telemetry keeps per node, its retention and the purge",
  },
  // #678: auditors and platform owners of the whole tenant, Enterprise plan; every read is audited.
  decisionTrails: {
    method: "GET",
    path: "/v1/decision-trails",
    purpose: "the decision trails per pull request, metadata only",
  },
  decisionTrail: {
    method: "GET",
    path: "/v1/decision-trails/{id}",
    purpose: "one decision trail's metadata, segments and chain check",
  },
  trailTimeline: {
    method: "GET",
    path: "/v1/decision-trails/{id}/timeline",
    purpose: "a page of a pull request's timeline across its sessions",
  },
  trailTimelineEntry: {
    method: "GET",
    path: "/v1/decision-trails/{id}/timeline/{entry}",
    purpose: "one entry of it in full, with its original records",
  },
  trailTimelineExport: {
    method: "GET",
    path: "/v1/decision-trails/{id}/timeline/export",
    purpose: "the whole timeline as a download, streamed through /api/evidence/timeline",
  },
  commitTrail: {
    method: "GET",
    path: "/v1/decision-trails/by-commit/{sha}",
    purpose: "the sessions and pull requests of a commit",
  },
  // The decision trail check on pull requests (docs/trail-check.md); the connections before `{id}`.
  trailChecks: {
    method: "GET",
    path: "/v1/trail-checks",
    purpose: "the checked pull requests and the repos the check applies to",
  },
  gitConnections: {
    method: "GET",
    path: "/v1/trail-checks/connections",
    purpose: "the Git hosts whose pull requests are checked, and how the last look went",
    browser: true,
  },
  setGitConnection: {
    method: "PUT",
    path: "/v1/trail-checks/connections",
    purpose: "connect an organisation, pause or resume it",
    browser: true,
  },
  removeGitConnection: {
    method: "DELETE",
    path: "/v1/trail-checks/connections/{id}",
    purpose: "stop checking an organisation's pull requests",
    browser: true,
  },
  trailCheck: {
    method: "GET",
    path: "/v1/trail-checks/{id}",
    purpose: "one pull request's check: what every commit rests on",
    browser: true,
  },
  declareCommits: {
    method: "POST",
    path: "/v1/trail-checks/{id}/declarations",
    purpose: "declare commits that have no decision trail; a person only, never an agent",
    browser: true,
  },
  decisionTrailExport: {
    method: "GET",
    path: "/v1/decision-trails/{id}/content",
    purpose: "the same transcript as a JSON download, streamed through /api/evidence/decision-trail",
  },
  // The trails of whole sessions: the same readers, plan and audit.
  sessionTrails: {
    method: "GET",
    path: "/v1/session-trails",
    purpose: "the decision trails per session, metadata and completeness only",
  },
  sessionTrail: {
    method: "GET",
    path: "/v1/session-trails/{id}",
    purpose: "one session's metadata, parts, gaps, pull requests and chain check",
  },
  sessionTimeline: {
    method: "GET",
    path: "/v1/session-trails/{id}/timeline",
    purpose: "a page of one session's timeline",
  },
  sessionTimelineEntry: {
    method: "GET",
    path: "/v1/session-trails/{id}/timeline/{entry}",
    purpose: "one entry of it in full, with its original records",
  },
  sessionTrailExport: {
    method: "GET",
    path: "/v1/session-trails/{id}/content",
    purpose: "the same transcript as a JSONL download, streamed through /api/evidence/session-trail",
  },
  kpis: { method: "GET", path: "/v1/kpis", purpose: "the available KPIs" },
  kpi: { method: "GET", path: "/v1/kpis/{kpi}", purpose: "one KPI for a node and period" },
  devices: { method: "GET", path: "/v1/devices", purpose: "the fleet" },
  // The overview's attention tiles per role (TEMPA-276): server-side only.
  overview: {
    method: "GET",
    path: "/v1/overview",
    purpose: "what needs the viewer's attention per role, counted in their scope",
  },
  configVersions: { method: "GET", path: "/v1/config/versions", purpose: "config versions" },
  // One version opened on the Versions page, its files and a compare (TEMPA-271): server-side only.
  configVersion: {
    method: "GET",
    path: "/v1/config/versions/{id}",
    purpose: "one config version with its origin, author and the draft it came from",
  },
  configVersionFiles: {
    method: "GET",
    path: "/v1/config/versions/{id}/files",
    purpose: "a config version's files (path, size; never the content)",
  },
  configVersionFile: {
    method: "GET",
    path: "/v1/config/versions/{id}/files/{path}",
    purpose: "one file of a config version, read-only",
  },
  configVersionDiff: {
    method: "GET",
    path: "/v1/config/versions/{id}/diff",
    purpose: "what changed between two config versions: files and meaning",
    query: ["against"],
  },
  // The config source's syncs and webhook (TEMPA-081): platform owners.
  configSource: {
    method: "GET",
    path: "/v1/config/source",
    purpose: "the config source as it syncs: credentials (metadata), the webhook to set up, the last sync",
    browser: true,
  },
  configSyncs: {
    method: "GET",
    path: "/v1/config/source/syncs",
    purpose: "the last config syncs with their outcome and error",
    browser: true,
    query: ["limit"],
  },
  syncConfig: {
    method: "POST",
    path: "/v1/config/sync",
    purpose: "sync the config source now",
    browser: true,
  },
  // TEMPA-272: test a config source before saving it (nothing is saved).
  testConfigSource: {
    method: "POST",
    path: "/v1/config/source/test",
    purpose: "test a config source before saving it: read its branch head with its credentials",
    browser: true,
  },
  // Switching the source of truth (TEMPA-090): the download streams through /api/config/export.
  exportConfig: {
    method: "GET",
    path: "/v1/config/export",
    purpose: "the live tree as a zip (server-side, /api/config/export)",
  },
  exportConfigPush: {
    method: "POST",
    path: "/v1/config/export/push",
    purpose: "diff the config repo against live, or push live to a new branch",
    browser: true,
  },
  importConfig: {
    method: "POST",
    path: "/v1/config/import",
    purpose: "diff the config branch's head against live, or import it as the managed config",
    browser: true,
  },
  setConfigMode: {
    method: "POST",
    path: "/v1/config/mode",
    purpose: "switch the source of truth between Git and Tempa",
    browser: true,
  },
  // The GitHub App (TEMPA-080): hidden unless tempa-api says it is configured.
  githubApp: {
    method: "GET",
    path: "/v1/config/github-app",
    purpose: "whether the GitHub App is configured, and the tenant's installation",
    browser: true,
  },
  startGithubAppInstall: {
    method: "POST",
    path: "/v1/config/github-app/install",
    purpose: "the GitHub App's install URL with a signed state",
    browser: true,
  },
  bindGithubApp: {
    method: "POST",
    path: "/v1/config/github-app/bind",
    purpose: "bind the installation GitHub sent back (server-side, /api/config/github-app/setup)",
  },
  unbindGithubApp: {
    method: "DELETE",
    path: "/v1/config/github-app",
    purpose: "forget the tenant's installation of the GitHub App",
    browser: true,
  },
  generateSecret: {
    method: "POST",
    path: "/v1/tenant/secrets/{name}/generate",
    purpose: "generate the webhook secret (shown once) or a deploy key",
    browser: true,
  },
  // Connecting a Git repository (TEMPA-210): whether the secret store is on, the deploy key's public key,
  // whether a token is stored; and storing an HTTPS token (write-only).
  tenantSecrets: {
    method: "GET",
    path: "/v1/tenant/secrets",
    purpose: "the tenant's secrets (metadata only) and whether the secret store is on",
    browser: true,
  },
  setSecret: {
    method: "PUT",
    path: "/v1/tenant/secrets/{name}",
    purpose: "store the config repo's HTTPS token or an audit forwarding secret (write-only)",
    browser: true,
  },
  // Config drafts (TEMPA-084): read with config.read, changed by platform owners (config.edit, config.publish).
  drafts: {
    method: "GET",
    path: "/v1/config/drafts",
    purpose: "the tenant's config drafts and its config mode",
    browser: true,
    query: ["status"],
  },
  createDraft: {
    method: "POST",
    path: "/v1/config/drafts",
    purpose: "start a config draft from the live version",
    browser: true,
  },
  draft: {
    method: "GET",
    path: "/v1/config/drafts/{id}",
    purpose: "one draft with its files, issues and publish state",
    browser: true,
  },
  draftFile: {
    method: "GET",
    path: "/v1/config/drafts/{id}/file",
    purpose: "one file of a draft, for the editor",
    browser: true,
    query: ["path"],
  },
  putDraftFile: {
    method: "PUT",
    path: "/v1/config/drafts/{id}/file",
    purpose: "save a file in a draft (validated at once)",
    browser: true,
  },
  deleteDraftFile: {
    method: "DELETE",
    path: "/v1/config/drafts/{id}/file",
    purpose: "remove a file from a draft",
    browser: true,
    query: ["path", "revision"],
  },
  renameDraftFile: {
    method: "POST",
    path: "/v1/config/drafts/{id}/rename",
    purpose: "move a file of a draft",
    browser: true,
  },
  draftDiff: {
    method: "GET",
    path: "/v1/config/drafts/{id}/diff",
    purpose: "what a draft changes against live or its base: text and meaning",
    browser: true,
    query: ["against"],
  },
  previewDraft: {
    method: "POST",
    path: "/v1/config/drafts/{id}/preview",
    purpose: "a node's (or user's) effective profile with the draft next to live, and explain",
    browser: true,
  },
  rebaseDraft: {
    method: "POST",
    path: "/v1/config/drafts/{id}/rebase",
    purpose: "move a draft onto the live version",
    browser: true,
  },
  publishDraft: {
    method: "POST",
    path: "/v1/config/drafts/{id}/publish",
    purpose: "publish a draft as the live config (managed tenants), or stage it on canary nodes first",
    browser: true,
  },
  // Staged rollouts and kill switches (TEMPA-091).
  rollout: {
    method: "GET",
    path: "/v1/config/rollout",
    purpose: "which version every node gets, the staged rollout and the engaged kill switches",
    browser: true,
  },
  promoteRollout: {
    method: "POST",
    path: "/v1/config/rollout/promote",
    purpose: "make the staged version live on every node",
    browser: true,
  },
  abortRollout: {
    method: "POST",
    path: "/v1/config/rollout/abort",
    purpose: "end the staged rollout; the canary nodes get live again",
    browser: true,
  },
  engageKillSwitch: {
    method: "POST",
    path: "/v1/config/kill-switches",
    purpose: "fall back to the last good version or the minimal profile on the tenant or a node",
    browser: true,
  },
  releaseKillSwitch: {
    method: "POST",
    path: "/v1/config/kill-switches/release",
    purpose: "release a kill switch",
    browser: true,
  },
  discardDraft: {
    method: "POST",
    path: "/v1/config/drafts/{id}/discard",
    purpose: "close a draft without publishing it",
    browser: true,
  },
  // Approvals for managed tenants (TEMPA-088).
  approveDraft: {
    method: "POST",
    path: "/v1/config/drafts/{id}/approve",
    purpose: "approve a draft's current revision",
    browser: true,
  },
  withdrawDraftApproval: {
    method: "POST",
    path: "/v1/config/drafts/{id}/approvals/withdraw",
    purpose: "withdraw one's approval of a draft's current revision",
    browser: true,
  },
  // Git tenants: a draft becomes a pull request on the config repo (TEMPA-089).
  openDraftPullRequest: {
    method: "POST",
    path: "/v1/config/drafts/{id}/pull-request",
    purpose: "push a Git tenant's draft as a branch and open its pull request",
    browser: true,
  },
  // The tree editor on a draft (TEMPA-085): structured operations, written as YAML and validated.
  draftTree: {
    method: "GET",
    path: "/v1/config/drafts/{id}/tree",
    purpose: "a draft's tree as structured data, with the validator's issues per node",
    browser: true,
  },
  editDraftTree: {
    method: "POST",
    path: "/v1/config/drafts/{id}/tree",
    purpose: "add, change, move or delete a node, or set a setting, in a draft",
    browser: true,
  },
  settingsCatalogue: {
    method: "GET",
    path: "/v1/config/settings-catalogue",
    purpose: "every setting's shape, modes, value schema and default, for the tree editor's forms",
    browser: true,
  },
  // The asset editors on a draft (TEMPA-086): standards, skills, commands, subagents and MCP endpoints.
  draftAssets: {
    method: "GET",
    path: "/v1/config/drafts/{id}/assets",
    purpose: "a draft's assets with the nodes that use them and their issues",
    browser: true,
  },
  draftAsset: {
    method: "GET",
    path: "/v1/config/drafts/{id}/assets/{kind}/{name}",
    purpose: "one asset of a draft for its editor: frontmatter and body, a skill's files, an MCP endpoint",
    browser: true,
  },
  editDraftAssets: {
    method: "POST",
    path: "/v1/config/drafts/{id}/assets",
    purpose: "create, change, rename or delete an asset in a draft",
    browser: true,
  },
  // The policy editor on a draft (TEMPA-087): Rego bundles, their unit tests and sample events.
  draftPolicies: {
    method: "GET",
    path: "/v1/config/drafts/{id}/policies",
    purpose: "a draft's policy bundles with their files, the nodes that use them and their issues",
    browser: true,
  },
  draftPolicyFile: {
    method: "GET",
    path: "/v1/config/drafts/{id}/policies/{bundle}/files/{file}",
    purpose: "one file of a policy bundle for the editor, with its issues by line",
    browser: true,
  },
  editDraftPolicies: {
    method: "POST",
    path: "/v1/config/drafts/{id}/policies",
    purpose: "create, change, rename or delete policy bundles, their files and samples in a draft",
    browser: true,
  },
  testDraftPolicies: {
    method: "POST",
    path: "/v1/config/drafts/{id}/policies/test",
    purpose: "run a draft's Rego unit tests and sample events next to live, with a decision trace",
    browser: true,
  },
  // Config packages (TEMPA-082): a .zip or .tar.gz of the config tree becomes a draft (config.edit).
  uploadConfig: {
    method: "POST",
    path: "/v1/config/uploads",
    purpose: "upload a config package (.zip or .tar.gz); it becomes a draft on the live version",
    browser: true,
    query: ["filename", "title"],
    upload: true,
  },
  draftArchive: {
    method: "GET",
    path: "/v1/config/drafts/{id}/archive",
    purpose:
      "a draft's tree as a zip for a git tenant to commit (server-side, /api/config/drafts/{id}/archive)",
  },
  // The starter library (TEMPA-117) and pack subscriptions (TEMPA-118): the Config page's subscriptions.
  libraryPacks: {
    method: "GET",
    path: "/v1/library/packs",
    purpose: "the library packs the tenant may see: the Library page's catalogue and the subscribe picker",
    browser: true,
  },
  // The Library page (TEMPA-121): a pack's versions, its assets and a file, and a subscription's dry run.
  libraryVersion: {
    method: "GET",
    path: "/v1/library/packs/{id}/versions/{version}",
    purpose: "one pack version in full: its changelog and the default settings it suggests",
    browser: true,
  },
  libraryAssets: {
    method: "GET",
    path: "/v1/library/packs/{id}/versions/{version}/assets",
    purpose: "a pack version's assets by kind, with each MCP template's placeholders",
    browser: true,
  },
  libraryFile: {
    method: "GET",
    path: "/v1/library/packs/{id}/versions/{version}/file",
    purpose: "one file of a pack version, for its read-only preview",
    browser: true,
    query: ["path"],
  },
  previewSubscription: {
    method: "POST",
    path: "/v1/library/subscriptions/preview",
    purpose: "what subscribing a node to a pack would change, before the draft is made",
    browser: true,
  },
  subscriptions: {
    method: "GET",
    path: "/v1/library/subscriptions",
    purpose: "the tenant's pack subscriptions with their drafts and update proposals",
    browser: true,
    query: ["status"],
  },
  subscribe: {
    method: "POST",
    path: "/v1/library/subscriptions",
    purpose: "subscribe a node to a library pack: a draft to review and publish",
    browser: true,
  },
  setSubscriptionProposals: {
    method: "PATCH",
    path: "/v1/library/subscriptions/{id}",
    purpose: "whether newer versions of a pack come in as update proposals",
    browser: true,
  },
  unsubscribe: {
    method: "DELETE",
    path: "/v1/library/subscriptions/{id}",
    purpose: "end a pack subscription: a draft that removes the pack",
    browser: true,
  },
  proposePackUpdates: {
    method: "POST",
    path: "/v1/library/subscriptions/proposals",
    purpose: "look for newer versions of the subscribed packs now: update proposals as drafts",
    browser: true,
  },
  killList: { method: "GET", path: "/v1/kill-list", purpose: "assets withdrawn from every profile" },
  // The Guardrails page (gap audit 5.4 step 7), read on the server.
  guardrails: {
    method: "GET",
    path: "/v1/guardrails",
    purpose:
      "per node the policy bundles in force, the fail mode, kill switches, kill list and harness coverage",
  },
  // The asks report (#679): read on the server, drafted from the browser.
  asksReport: {
    method: "GET",
    path: "/v1/guardrails/asks",
    purpose: "the asks per rule and command shape, how developers answered them, and suggestions",
  },
  draftFromAsk: {
    method: "POST",
    path: "/v1/guardrails/asks/draft",
    purpose: "a tested config draft with an asks report suggestion's change; never published",
    browser: true,
  },
  tenantSettings: {
    method: "GET",
    path: "/v1/tenant/settings",
    purpose: "the tenant's settings and where each comes from (platform owners)",
  },
  updateTenantSettings: {
    method: "PATCH",
    path: "/v1/tenant/settings",
    purpose:
      "change the tenant's platform settings; tempa-web changes the login policy (TEMPA-067), the config source (TEMPA-210) and the publishing settings (TEMPA-272)",
    browser: true,
  },
  // The first-run checklist (TEMPA-106, TEMPA-255): platform owners; progress derived on every read.
  onboarding: {
    method: "GET",
    path: "/v1/tenant/onboarding",
    purpose:
      "the tenant's first-run checklist: six steps, each derived from devices, decisions, versions, the tree, people and the plan",
  },
  updateOnboarding: {
    method: "PATCH",
    path: "/v1/tenant/onboarding",
    purpose: "put the first-run checklist away for the tenant, or bring it back",
    browser: true,
  },
  // Billing through Stripe (TEMPA-073): platform owners; tempa-api answers 503 (and the card hides) until the
  // installation configured Stripe.
  billing: {
    method: "GET",
    path: "/v1/tenant/billing",
    purpose: "the tenant's subscription as Tempa last saw it, and the plans it can buy",
    browser: true,
  },
  syncBilling: {
    method: "POST",
    path: "/v1/tenant/billing/sync",
    purpose: "read the subscription from Stripe again after a checkout (the plan follows it)",
    browser: true,
  },
  startCheckout: {
    method: "POST",
    path: "/v1/tenant/billing/checkout",
    purpose: "a Stripe Checkout link for a plan and interval",
    browser: true,
  },
  billingPortal: {
    method: "POST",
    path: "/v1/tenant/billing/portal",
    purpose: "a Stripe customer portal link: payment details, invoices, cancellation",
    browser: true,
  },
  // Plan changes (TEMPA-074): upgrades at once, downgrades and cancellation at the period end.
  changePlan: {
    method: "POST",
    path: "/v1/tenant/billing/change",
    purpose: "move the subscription to another plan or interval",
    browser: true,
  },
  withdrawPlanChange: {
    method: "DELETE",
    path: "/v1/tenant/billing/change",
    purpose: "withdraw a downgrade that waits for the period end",
    browser: true,
  },
  cancelSubscription: {
    method: "POST",
    path: "/v1/tenant/billing/cancel",
    purpose: "cancel the subscription at the period end",
    browser: true,
  },
  resumeSubscription: {
    method: "POST",
    path: "/v1/tenant/billing/resume",
    purpose: "keep a subscription that was cancelled for the period end",
    browser: true,
  },
  invoices: {
    method: "GET",
    path: "/v1/tenant/billing/invoices",
    purpose: "the tenant's invoices, read-only from Stripe",
    browser: true,
    query: ["limit", "after"],
  },
  workNow: { method: "GET", path: "/v1/work/now", purpose: "the live work board" },
  workDelivered: { method: "GET", path: "/v1/work/delivered", purpose: "work delivered in a period" },
  workItems: { method: "GET", path: "/v1/work/items", purpose: "work items for the kanban view" },
  workItem: { method: "GET", path: "/v1/work/item", purpose: "the log of one work item" },
  members: {
    method: "GET",
    path: "/v1/nodes/{id}/members",
    purpose:
      "who has which role on a node (config or Tempa), its pending invites, the roles one may hand out",
    browser: true,
  },
  grantRole: {
    method: "POST",
    path: "/v1/nodes/{id}/members",
    purpose: "grant a role on a node, managed in Tempa",
    browser: true,
  },
  revokeRole: {
    method: "DELETE",
    path: "/v1/nodes/{id}/members/{user}/roles/{role}",
    purpose: "revoke a role granted in Tempa, or one the tenant's partner gave (source=partner)",
    browser: true,
    query: ["source"],
  },
  tenantPartner: {
    method: "GET",
    path: "/v1/tenant/partner",
    purpose: "the partner that manages this tenant and the roles its people hold here (TEMPA-168)",
  },
  invite: {
    method: "POST",
    path: "/v1/nodes/{id}/invitations",
    purpose: "invite an e-mail address to a node with a role",
    browser: true,
  },
  revokeInvite: {
    method: "POST",
    path: "/v1/invitations/{id}/revoke",
    purpose: "withdraw a pending invite",
    browser: true,
  },
  acceptInvite: {
    method: "POST",
    path: "/v1/invitations/accept",
    purpose: "accept an invite with its token, after sign-in (server-side, /api/invite/accept)",
  },
  logout: {
    method: "POST",
    path: "/v1/auth/logout",
    purpose: "end a Tempa-issued sign-in server-side when the person signs out (server-side, TEMPA-229)",
  },
  invitePreview: {
    method: "POST",
    path: "/v1/invitations/preview",
    purpose: "who invites the person to what, before they accept (server-side, the /invite page, TEMPA-222)",
  },
  // Verified domains (TEMPA-065): the tenant's platform owners; join requests: member.write holders.
  domains: {
    method: "GET",
    path: "/v1/tenant/domains",
    purpose: "the tenant's e-mail domains with their TXT record, status and join policy",
    browser: true,
  },
  addDomain: {
    method: "POST",
    path: "/v1/tenant/domains",
    purpose: "claim an e-mail domain",
    browser: true,
  },
  verifyDomain: {
    method: "POST",
    path: "/v1/tenant/domains/{domain}/verify",
    purpose: "look a domain's TXT record up now",
    browser: true,
  },
  setDomainPolicy: {
    method: "PATCH",
    path: "/v1/tenant/domains/{domain}",
    purpose: "a domain's join policy and default node",
    browser: true,
  },
  removeDomain: {
    method: "DELETE",
    path: "/v1/tenant/domains/{domain}",
    purpose: "remove a domain",
    browser: true,
  },
  joinRequests: {
    method: "GET",
    path: "/v1/join-requests",
    purpose: "pending requests to join through a verified domain that the viewer may decide",
    browser: true,
  },
  approveJoinRequest: {
    method: "POST",
    path: "/v1/join-requests/{id}/approve",
    purpose: "approve a join request: developer on its node",
    browser: true,
  },
  denyJoinRequest: {
    method: "POST",
    path: "/v1/join-requests/{id}/deny",
    purpose: "deny a join request",
    browser: true,
  },
  // The operator console (TEMPA-057): the installation's operators only; tempa-api answers 403 to others.
  operatorTenants: {
    method: "GET",
    path: "/v1/operator/tenants",
    purpose:
      "a page of the tenants with status, counts, config, rate limit refusals, plan, partner and payer, searched and counted on the server",
    browser: true,
    query: ["q", "status", "kind", "partner", "billed_to", "sort", "order", "limit", "offset"],
  },
  createTenant: {
    method: "POST",
    path: "/v1/operator/tenants",
    purpose:
      "create a tenant on a plan, optionally as a partner's client with its payer, with directories and a first platform owner",
    browser: true,
  },
  operatorTenant: {
    method: "GET",
    path: "/v1/operator/tenants/{id}",
    purpose: "one tenant with its operator settings and rate limits",
    browser: true,
  },
  suspendTenant: {
    method: "POST",
    path: "/v1/operator/tenants/{id}/suspend",
    purpose: "suspend a tenant, with the operators' reason",
    browser: true,
  },
  reactivateTenant: {
    method: "POST",
    path: "/v1/operator/tenants/{id}/reactivate",
    purpose: "reactivate a suspended tenant",
    browser: true,
  },
  exportTenant: {
    method: "POST",
    path: "/v1/operator/tenants/{id}/export",
    purpose: "download all of a tenant's data (server-side stream, /api/operator/tenants/{id}/export)",
  },
  deleteTenant: {
    method: "DELETE",
    path: "/v1/operator/tenants/{id}",
    purpose: "delete a suspended tenant, confirmed with its id",
    browser: true,
    query: ["confirm"],
  },
  operatorSettings: {
    method: "PATCH",
    path: "/v1/operator/tenants/{id}/settings",
    purpose: "a tenant's operator-only settings: Entra directories and rate limits",
    browser: true,
  },
  tenantSupport: {
    method: "GET",
    path: "/v1/operator/tenants/{id}/support",
    purpose: "the read-only support view of a tenant: tree, config, fleet, audit",
    browser: true,
  },
  tenantSupportEffective: {
    method: "GET",
    path: "/v1/operator/tenants/{id}/support/nodes/{node}/effective",
    purpose: "the effective profile of a tenant's node, read-only",
    browser: true,
  },
  telemetryDeletions: {
    method: "GET",
    path: "/v1/operator/telemetry-deletions",
    purpose: "deleted tenants' telemetry deletions, pending ones",
    browser: true,
    query: ["pending"],
  },
  runTelemetryDeletions: {
    method: "POST",
    path: "/v1/operator/telemetry-deletions/run",
    purpose: "retry the pending telemetry deletions",
    browser: true,
  },
  // Assigning a plan (TEMPA-209): limits, never billing.
  operatorTenantPlan: {
    method: "GET",
    path: "/v1/operator/tenants/{id}/plan",
    purpose: "a tenant's plan with its usage, and every plan of the catalogue it may be put on",
    browser: true,
  },
  setOperatorTenantPlan: {
    method: "PUT",
    path: "/v1/operator/tenants/{id}/plan",
    purpose: "put a tenant on a plan of the catalogue, or back on the default (null); nothing is billed",
    browser: true,
  },
  installationHealth: {
    method: "GET",
    path: "/v1/operator/health",
    purpose: "the installation's health for operators",
  },
  // The status page (TEMPA-131): public, and the operators' incidents.
  publicStatus: {
    method: "GET",
    path: "/v1/status",
    purpose: "the public status page: components, overall status, recent incidents (no sign-in)",
  },
  // The pricing page (TEMPA-102): public.
  planCatalogue: {
    method: "GET",
    path: "/v1/plans",
    purpose: "the public plan catalogue for the pricing page: plans, prices, entitlements (no sign-in)",
  },
  operatorIncidents: {
    method: "GET",
    path: "/v1/operator/incidents",
    purpose: "the newest status page incidents, for operators",
    browser: true,
  },
  createIncident: {
    method: "POST",
    path: "/v1/operator/incidents",
    purpose: "open an incident on the public status page",
    browser: true,
  },
  postIncidentUpdate: {
    method: "POST",
    path: "/v1/operator/incidents/{id}/updates",
    purpose: "post a public update on an incident (resolved closes it)",
    browser: true,
  },
  draftIncidentNotification: {
    method: "POST",
    path: "/v1/operator/incidents/{id}/notification-draft",
    purpose: "draft the customer e-mail to the tenant admins (never sent by Tempa)",
    browser: true,
  },
  // Usage metering (TEMPA-072): operators only.
  operatorUsage: {
    method: "GET",
    path: "/v1/operator/usage",
    purpose: "every tenant's metered usage per day: active developers, telemetry events, decide calls",
  },
  // Cost per tenant (TEMPA-076): operators only.
  operatorCosts: {
    method: "GET",
    path: "/v1/operator/costs",
    purpose: "every tenant's estimated infrastructure cost from the metering, next to its revenue",
  },
  // The fleet of customer installations that report to Devleaps (TEMPA-346, the cloud module): operators only.
  operatorInstallations: {
    method: "GET",
    path: "/v1/operator/installations",
    purpose: "every reporting installation with its last status report, health and whether it is stale",
    browser: true,
  },
  createInstallation: {
    method: "POST",
    path: "/v1/operator/installations",
    purpose: "add an installation that may report; its token is shown once",
    browser: true,
  },
  issueInstallationToken: {
    method: "POST",
    path: "/v1/operator/installations/{id}/token",
    purpose: "a new status report token for an installation, shown once; the old one stops working",
    browser: true,
  },
  revokeInstallation: {
    method: "POST",
    path: "/v1/operator/installations/{id}/revoke",
    purpose: "stop accepting an installation's status reports",
    browser: true,
  },
  // Funnel analytics (TEMPA-108): this app's server counts a public page view; operators read the funnel.
  recordVisit: {
    method: "POST",
    path: "/v1/funnel/visits",
    purpose: "count one view of a public page (pricing, signup) for the funnel; no cookie, no identifier",
  },
  // Contact and demo requests (TEMPA-109): the public /contact page, through this app's server.
  contactStatus: {
    method: "GET",
    path: "/v1/contact",
    purpose: "whether the contact form is on (Bridge is configured), for the public contact page",
  },
  submitContact: {
    method: "POST",
    path: "/v1/contact",
    purpose: "file a visitor's contact or demo request in Bridge as an opportunity; nothing is e-mailed",
  },
  operatorFunnel: {
    method: "GET",
    path: "/v1/operator/funnel",
    purpose: "the self-serve funnel per day and week: visits, signups, CLIs installed, first decisions",
  },
  // TEMPA-282: the tenants stuck at a funnel step, and one search across tenants (operators only).
  operatorFunnelStuck: {
    method: "GET",
    path: "/v1/operator/funnel/stuck",
    purpose: "per funnel step the tenants that reached it and not the next, with age and owner contact",
  },
  operatorSearch: {
    method: "GET",
    path: "/v1/operator/search",
    purpose: "find tenants (id, name), people (e-mail) and devices (name, id) across tenants; audited",
  },
  // Partner relationships (TEMPA-168): operators only.
  setTenantPartner: {
    method: "PATCH",
    path: "/v1/operator/tenants/{id}/partner",
    purpose: "make a tenant a partner, attach a client to a partner or detach it",
    browser: true,
  },
  directoryRequests: {
    method: "GET",
    path: "/v1/operator/directory-requests",
    purpose: "Entra directories partners asked for their clients",
    browser: true,
    query: ["status"],
  },
  approveDirectoryRequest: {
    method: "POST",
    path: "/v1/operator/directory-requests/{id}/approve",
    purpose: "assign a requested directory to the client",
    browser: true,
  },
  denyDirectoryRequest: {
    method: "POST",
    path: "/v1/operator/directory-requests/{id}/deny",
    purpose: "deny a directory request, with a reason for the partner",
    browser: true,
  },
  // A partner tenant's clients (TEMPA-168): its partner admins; tempa-api answers 403 to others.
  partnerClients: {
    method: "GET",
    path: "/v1/partner/clients",
    purpose:
      "a page of the partner's clients, searched, sorted and counted on the server, with plan and payer",
    browser: true,
    query: ["q", "status", "billed_to", "sort", "order", "limit", "offset"],
  },
  createPartnerClient: {
    method: "POST",
    path: "/v1/partner/clients",
    purpose:
      "create a client tenant on a plan and with its payer, optionally with a first platform owner and directory requests",
    browser: true,
  },
  partnerClient: {
    method: "GET",
    path: "/v1/partner/clients/{id}",
    purpose: "one client with the roles the partner's people hold in it",
    browser: true,
  },
  suspendPartnerClient: {
    method: "POST",
    path: "/v1/partner/clients/{id}/suspend",
    purpose: "suspend a client",
    browser: true,
  },
  reactivatePartnerClient: {
    method: "POST",
    path: "/v1/partner/clients/{id}/reactivate",
    purpose: "reactivate a client the partner suspended",
    browser: true,
  },
  exportPartnerClient: {
    method: "POST",
    path: "/v1/partner/clients/{id}/export",
    purpose: "download all of a client's data (server-side stream, /api/partner/clients/{id}/export)",
  },
  grantPartnerAccess: {
    method: "POST",
    path: "/v1/partner/clients/{id}/access",
    purpose: "give one of the partner's people a role in a client",
    browser: true,
  },
  revokePartnerAccess: {
    method: "DELETE",
    path: "/v1/partner/clients/{id}/access/{user}/roles/{role}",
    purpose: "take a partner role away in a client",
    browser: true,
    query: ["node"],
  },
  // A partner's people across its clients (TEMPA-291).
  partnerPeople: {
    method: "GET",
    path: "/v1/partner/people",
    purpose: "the partner's people with their roles, devices and last activity per client",
    browser: true,
  },
  revokePartnerPerson: {
    method: "POST",
    path: "/v1/partner/people/{id}/revoke",
    purpose:
      "revoke a leaver in every client: partner roles, and devices and MCP connections where none is left",
    browser: true,
  },
  requestClientDirectory: {
    method: "POST",
    path: "/v1/partner/clients/{id}/directories",
    purpose: "ask the operators for an Entra directory for a client",
    browser: true,
  },
  // Partner billing (TEMPA-170): who pays for each client; tempa-api answers 503 while billing is off.
  partnerBilling: {
    method: "GET",
    path: "/v1/partner/billing",
    purpose: "the partner's subscription and seats, and who pays for each client",
    browser: true,
  },
  setClientBilling: {
    method: "PUT",
    path: "/v1/partner/clients/{id}/billing",
    purpose: "bill a client to the partner (wholesale) or to the client",
    browser: true,
  },
  // A partner's client's plan (TEMPA-209): limits, never billing.
  partnerClientPlan: {
    method: "GET",
    path: "/v1/partner/clients/{id}/plan",
    purpose: "one client's plan with its usage (counts), and every plan of the catalogue it may be put on",
    browser: true,
  },
  setPartnerClientPlan: {
    method: "PUT",
    path: "/v1/partner/clients/{id}/plan",
    purpose: "put one client on a plan of the catalogue, or back on the default (null); nothing is billed",
    browser: true,
  },
  // A partner's client's branding (#676): set by the partner only; the client reads it.
  setClientBranding: {
    method: "PUT",
    path: "/v1/partner/clients/{id}/branding",
    purpose: "set a client's display name, logos and colours (the theme is derived with contrast checks)",
    browser: true,
  },
  removeClientBranding: {
    method: "DELETE",
    path: "/v1/partner/clients/{id}/branding",
    purpose: "remove a client's branding: it looks as Tempa does again",
    browser: true,
  },
  previewClientBranding: {
    method: "POST",
    path: "/v1/partner/clients/{id}/branding/preview",
    purpose: "the theme a client's colours would give, with the contrast adjustments; nothing saved",
    browser: true,
  },
  tenantBranding: {
    method: "GET",
    path: "/v1/tenant/branding",
    purpose: "the tenant's own branding for the console shell (null without)",
  },
  publicBranding: {
    method: "GET",
    path: "/v1/branding/{id}",
    purpose: "a tenant's branding for the sign-in, invite and choose-tenant pages, before a sign-in",
  },
  brandingAsset: {
    method: "GET",
    path: "/v1/branding/{id}/assets/{asset}",
    purpose: "one image of a tenant's branding (server-side, /api/branding/{id}/{asset})",
  },
  // Partner content (TEMPA-169): the partner's own packs and, per client, which of them it runs.
  partnerPacks: {
    method: "GET",
    path: "/v1/partner/library/packs",
    purpose: "the partner's own library packs and its default packs for new clients",
  },
  clientPackStatus: {
    method: "GET",
    path: "/v1/partner/library/clients",
    purpose: "per client, the partner's packs it subscribes to (pinned version, open proposal)",
  },
  setPartnerContentSettings: {
    method: "PUT",
    path: "/v1/partner/library/settings",
    purpose: "the default packs for new clients and whether their initial setup is published at once",
    browser: true,
  },
  proposePartnerPack: {
    method: "POST",
    path: "/v1/partner/library/packs/{id}/proposals",
    purpose: "propose a version of one of the partner's packs to several clients, a status per client",
    browser: true,
  },
  // The partner overview (TEMPA-281): health and adoption per client, numbers only.
  partnerOverview: {
    method: "GET",
    path: "/v1/partner/overview",
    purpose: "per client its plan, live config, last publish, enrolled and active share, open proposals",
    browser: true,
    query: ["needs_attention"],
  },
} as const satisfies Record<string, ApiCall>;

export type ApiCallName = keyof typeof API_CALLS;

/** A failed call. `status` 0 means tempa-api could not be reached at all. */
/** How tempa-api's answer starts when telemetry goes elsewhere (`kpis.TELEMETRY_ELSEWHERE`, TEMPA-330). */
export const TELEMETRY_ELSEWHERE = "telemetry is sent to your own OTEL product";

/**
 * A module's own read (TEMPA-324, docs/modules.md): `GET` and its path. A module's pages call their module's
 * routes, which this registry of the core's calls does not list; only server-side, never through the proxy.
 */
export type ModuleCall = `GET ${string}`;

function callLabel(call: ApiCallName | ModuleCall): string {
  if (!(call in API_CALLS)) return call;
  const { method, path } = API_CALLS[call as ApiCallName];
  return `${method} ${path}`;
}

export class ApiError extends Error {
  constructor(
    readonly call: ApiCallName | ModuleCall,
    readonly status: number,
    readonly detail: string,
  ) {
    super(`${callLabel(call)}: ${status} ${detail}`);
    this.name = "ApiError";
  }

  get unauthorized(): boolean {
    return this.status === 401;
  }

  /** The node or section lies outside the viewer's part of the tree (or they lack the role). */
  get forbidden(): boolean {
    return this.status === 403;
  }

  get notFound(): boolean {
    return this.status === 404;
  }

  /** The API answered but the feature is not configured (no live config, no telemetry store) or it is down. */
  get unavailable(): boolean {
    return this.status === 0 || this.status === 502 || this.status === 503 || this.status === 504;
  }

  /**
   * The installation sends its telemetry to its own OTEL product and keeps none in Tempa
   * (`TEMPA_TELEMETRY_STORE=none`, TEMPA-330): a telemetry screen has nothing to show, by design.
   */
  get telemetryElsewhere(): boolean {
    return this.status === 409 && this.detail.startsWith(TELEMETRY_ELSEWHERE);
  }
}

/** FastAPI's `detail`: a string, or a list of validation errors. */
export function errorDetail(body: unknown, fallback: string): string {
  if (body && typeof body === "object" && "detail" in body) {
    const detail = (body as { detail: unknown }).detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) {
      const messages = detail
        .map((d) => (d && typeof d === "object" && "msg" in d ? String((d as { msg: unknown }).msg) : ""))
        .filter(Boolean);
      if (messages.length) return messages.join("; ");
    }
  }
  return fallback;
}

type Query = Record<string, string | number | string[] | undefined | null>;

export function buildPath(call: ApiCallName, params: Record<string, string> = {}, query: Query = {}): string {
  const path = API_CALLS[call].path.replace(/\{(\w+)\}/g, (_, name: string) => {
    const value = params[name];
    if (value === undefined) throw new Error(`missing path parameter ${name} for ${call}`);
    return encodeURIComponent(value);
  });
  return withQuery(path, query);
}

/** A module's route (TEMPA-324): a fixed path under tempa-api's version 1, nothing a caller could steer elsewhere. */
const MODULE_PATH = /^\/v1(\/[a-z0-9][a-z0-9_-]*)+$/;

export function modulePath(path: string, query: Query = {}): string {
  if (!MODULE_PATH.test(path)) throw new Error(`not a module route: ${path}`);
  return withQuery(path, query);
}

function withQuery(path: string, query: Query): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined || value === null || value === "") continue;
    if (Array.isArray(value)) value.forEach((v) => search.append(key, v));
    else search.append(key, String(value));
  }
  const qs = search.toString();
  return qs ? `${path}?${qs}` : path;
}

/**
 * The registered call a request is, with its path parameters, or null. A `{name}` segment matches one
 * non-empty path segment; the BFF proxy forwards nothing that is not a registered call.
 */
export function matchCall(
  method: string,
  pathname: string,
): { name: ApiCallName; params: Record<string, string> } | null {
  const segments = pathname.split("/");
  for (const [name, call] of Object.entries(API_CALLS) as [ApiCallName, ApiCall][]) {
    if (call.method !== method) continue;
    const template = call.path.split("/");
    if (template.length !== segments.length) continue;
    const params: Record<string, string> = {};
    const matches = template.every((part, i) => {
      const segment = segments[i]!;
      const param = /^\{(\w+)\}$/.exec(part);
      if (!param) return part === segment;
      if (!segment) return false;
      let value: string;
      try {
        value = decodeURIComponent(segment);
      } catch {
        return false;
      }
      // One segment stays one segment: tempa-api decodes the path before routing.
      if (value.includes("/") || value.includes("\\") || value === "." || value === "..") return false;
      params[param[1]!] = value;
      return true;
    });
    if (matches) return { name, params };
  }
  return null;
}

/** The tenant a call works in (TEMPA-066); tempa-api checks the person belongs to it (403 otherwise). */
export const TENANT_HEADER = "x-tempa-tenant";

export interface ClientOptions {
  baseUrl: string;
  /** The bearer token. Omitted in the browser: the BFF proxy adds it on the server. */
  token?: string;
  /** The tenant chosen in the switcher; without it, the tenant the sign-in belongs to. */
  tenant?: string;
  /**
   * The visitor's X-Forwarded-For as this app received it, for tempa-api's limits per client address on
   * public calls this app's server makes for a visitor (the contact form, TEMPA-109).
   */
  forwardedFor?: string;
  fetch?: typeof fetch;
  /**
   * Where a call that tempa-api timed (its `Server-Timing` header: the telemetry screens, #674) is logged.
   * The server's log by default; nothing in the browser.
   */
  logTiming?: (line: string) => void;
}

/** One log line for a timed tempa-api call: the call, its status, this app's wait and tempa-api's timings. */
export function timingLine(call: string, status: number, ms: number, serverTiming: string): string {
  return JSON.stringify({
    event: "tempa_api_timing",
    call,
    status,
    ms: Math.round(ms),
    server_timing: serverTiming,
  });
}

const serverLog = typeof window === "undefined" ? (line: string) => console.info(line) : undefined;

export function createApiClient({
  baseUrl,
  token,
  tenant,
  forwardedFor,
  fetch: fetchImpl = fetch,
  logTiming = serverLog,
}: ClientOptions) {
  /** The call's response as it comes, for streaming it on (the export); throws ApiError like `request`. */
  async function raw(
    call: ApiCallName,
    params?: Record<string, string>,
    query?: Query,
    body?: unknown,
  ): Promise<Response> {
    return send(call, API_CALLS[call].method, buildPath(call, params, query), body);
  }

  /** A module's GET (TEMPA-324) as it comes; throws ApiError like `request`. */
  async function moduleRaw(path: string, query: Query = {}): Promise<Response> {
    return send(`GET ${path}`, "GET", modulePath(path, query));
  }

  async function send(
    call: ApiCallName | ModuleCall,
    method: HttpMethod,
    path: string,
    body?: unknown,
  ): Promise<Response> {
    const url = `${baseUrl.replace(/\/+$/, "")}${path}`;
    const headers: Record<string, string> = { accept: "application/json" };
    if (token) headers.authorization = `Bearer ${token}`;
    if (tenant) headers[TENANT_HEADER] = tenant;
    if (forwardedFor) headers["x-forwarded-for"] = forwardedFor;
    const form = body instanceof URLSearchParams;
    // A file (a config package) goes as its bytes; tempa-api tells the format from them.
    const file = body instanceof Blob;
    if (body !== undefined)
      headers["content-type"] = file
        ? "application/octet-stream"
        : form
          ? "application/x-www-form-urlencoded"
          : "application/json";
    let res: Response;
    const started = performance.now();
    try {
      res = await fetchImpl(url, {
        method,
        headers,
        body: body === undefined ? undefined : file ? body : form ? body.toString() : JSON.stringify(body),
        cache: "no-store",
      });
    } catch {
      throw new ApiError(call, 0, "tempa-api could not be reached");
    }
    const serverTiming = res.headers.get("server-timing");
    if (serverTiming && logTiming)
      logTiming(timingLine(call, res.status, performance.now() - started, serverTiming));
    if (!res.ok) {
      const body: unknown = await res.json().catch(() => null);
      throw new ApiError(call, res.status, errorDetail(body, res.statusText || "request failed"));
    }
    return res;
  }

  async function request<T>(
    call: ApiCallName,
    params?: Record<string, string>,
    query?: Query,
    body?: unknown,
  ): Promise<T> {
    return (await (await raw(call, params, query, body)).json()) as T;
  }

  const calls = {
    login: () => request<Me>("login"),
    loginProviders: () => request<LoginProviders>("loginProviders"),
    signupStatus: () => request<SignupStatus>("signupStatus"),
    contactStatus: () => request<ContactStatus>("contactStatus"),
    submitContact: (body: ContactRequest) =>
      request<{ received: boolean }>("submitContact", {}, undefined, body),
    /** Form-encoded, as OAuth token endpoints are: `authorization_code` (+ `code`, `code_verifier`) or
     * `refresh_token` (+ `refresh_token`). */
    signinToken: (fields: Record<string, string>) =>
      request<SigninTokens>("signinToken", {}, {}, new URLSearchParams(fields)),
    me: () => request<Me>("me"),
    myTenants: () => request<MyTenants>("myTenants"),
    myLogins: () => request<AccountLogins>("myLogins"),
    removeLogin: (id: string) => request<{ removed: string }>("removeLogin", { id }),
    startLoginLink: (provider: string) => request<LoginLinkStart>("startLoginLink", {}, {}, { provider }),
    mcpConnections: () => request<McpConnectionList>("mcpConnections"),
    mySignIns: () => request<McpSignInList>("mySignIns"),
    startSignIn: (endpoint: string, bindingHash: string) =>
      request<McpSignInStart>("startSignIn", { endpoint }, {}, { binding_hash: bindingHash }),
    disconnectSignIn: (endpoint: string) =>
      request<{ endpoint: string; disconnected: boolean }>("disconnectSignIn", { endpoint }),
    disconnectMcpConnection: (id: string) =>
      request<{ connection: McpConnection }>("disconnectMcpConnection", { id }, {}, {}),
    tenantMcpConnections: () => request<McpConnectionList>("tenantMcpConnections"),
    disconnectTenantMcpConnection: (id: string) =>
      request<{ connection: McpConnection }>("disconnectTenantMcpConnection", { id }, {}, {}),
    context: () => request<McpContext>("context"),
    tenantSignIns: () => request<TenantSignInCounts>("tenantSignIns"),
    myDevices: () => request<MyDeviceList>("myDevices"),
    revokeMyDevice: (id: string, logins: string[] = []) =>
      request<{ device: MyDevice }>("revokeMyDevice", { id }, {}, { logins }),
    myNotifications: () => request<NotificationSettings>("myNotifications"),
    setMyNotifications: (body: NotificationChange) =>
      request<NotificationSettings>("setMyNotifications", {}, {}, body),
    myDecisions: () => request<MyDecisionList>("myDecisions"),
    myProfile: (repo?: string) => request<MyProfile>("myProfile", {}, { repo }),
    explainMine: (body: MyExplainRequest) => request<LiveExplain>("explainMine", {}, {}, body),
    myExceptionRequests: () => request<{ requests: ExceptionRequest[] }>("myExceptionRequests"),
    requestException: (body: { decision: string; at: string; reason: string; command?: string | null }) =>
      request<{ created: boolean; request: ExceptionRequest }>("requestException", {}, {}, body),
    withdrawExceptionRequest: (id: string) =>
      request<{ request: ExceptionRequest }>("withdrawExceptionRequest", { id }, {}, {}),
    exceptionRequests: (status: "open" | "all" = "open") =>
      request<ExceptionRequestInbox>("exceptionRequests", {}, { status }),
    draftFromExceptionRequest: (
      id: string,
      body: { node?: string | null; command?: string | null; waives?: string[] | null },
    ) => request<{ request: ExceptionRequest }>("draftFromExceptionRequest", { id }, {}, body),
    declineExceptionRequest: (id: string, reason: string) =>
      request<{ request: ExceptionRequest }>("declineExceptionRequest", { id }, {}, { reason }),
    mcpClients: () => request<McpClientList>("mcpClients"),
    nodes: (q: { counts?: boolean } = {}) =>
      request<NodeList>("nodes", {}, q.counts ? { counts: "true" } : {}),
    node: (id: string) => request<TreeNode>("node", { id }),
    effective: (id: string, user?: string) => request<EffectiveProfile>("effective", { id }, { user }),
    explainNode: (id: string, body: LiveExplainRequest) =>
      request<LiveExplain>("explainNode", { id }, {}, body),
    viewAs: (id: string) => request<ViewAsList>("viewAs", { id }),
    audit: (q: AuditQuery = {}) => request<AuditPage>("audit", {}, { ...q }),
    exportAudit: (q: Query) => raw("exportAudit", {}, q),
    auditActors: () => request<AuditActors>("auditActors"),
    verifyAuditRange: (first: number, last: number) =>
      request<AuditRangeCheck>("verifyAuditRange", {}, { first, last }),
    exportAuditEntries: (q: Query) => raw("exportAuditEntries", {}, q),
    auditForwarding: () => request<AuditForwardingState>("auditForwarding"),
    setAuditForwarding: (body: AuditForwardingBody) =>
      request<AuditForwardingState>("setAuditForwarding", {}, {}, body),
    removeAuditForwarding: () => request<{ removed: boolean }>("removeAuditForwarding"),
    privacy: () => request<TenantPrivacy>("privacy"),
    decisionTrails: (
      q: { repo?: string; pr_number?: number; work_item?: string; before?: string; limit?: number } = {},
    ) => request<DecisionTrailList>("decisionTrails", {}, { ...q }),
    decisionTrail: (id: string) => request<DecisionTrailDetail>("decisionTrail", { id }),
    trailTimeline: (id: string, q: TimelineQuery = {}) =>
      request<Timeline>("trailTimeline", { id }, { ...q }),
    trailTimelineEntry: (id: string, entry: string) =>
      request<OpenedEntry>("trailTimelineEntry", { id, entry }),
    /** The whole timeline as it comes, for the download. */
    trailTimelineExport: (id: string, format: "json" | "text") =>
      raw("trailTimelineExport", { id }, { format }),
    /** Every commit whose id starts with `sha`, with its sessions and pull requests. */
    commitTrail: (sha: string) => request<{ commits: FoundCommit[] }>("commitTrail", { sha }),
    trailChecks: (q: { limit?: number } = {}) => request<TrailCheckList>("trailChecks", {}, { ...q }),
    trailCheck: (id: string) => request<TrailCheckDetail>("trailCheck", { id }),
    declareCommits: (id: string, body: DeclarationBody) =>
      request<TrailCheckDetail>("declareCommits", { id }, {}, body),
    gitConnections: () => request<GitConnectionList>("gitConnections"),
    setGitConnection: (body: GitConnectionBody) =>
      request<GitConnectionList>("setGitConnection", {}, {}, body),
    removeGitConnection: (id: string) => request<{ removed: boolean }>("removeGitConnection", { id }),
    /** The transcript as it comes, for the JSON download. */
    decisionTrailExport: (id: string) => raw("decisionTrailExport", { id }),
    sessionTrails: (
      q: { repo?: string; session_id?: string; work_item?: string; before?: string; limit?: number } = {},
    ) => request<SessionTrailList>("sessionTrails", {}, { ...q }),
    sessionTrail: (id: string) => request<SessionTrailDetail>("sessionTrail", { id }),
    sessionTimeline: (id: string, q: TimelineQuery = {}) =>
      request<Timeline>("sessionTimeline", { id }, { ...q }),
    sessionTimelineEntry: (id: string, entry: string) =>
      request<OpenedEntry>("sessionTimelineEntry", { id, entry }),
    /** The transcript as it comes, for the JSONL download. */
    sessionTrailExport: (id: string) => raw("sessionTrailExport", { id }, { format: "jsonl" }),
    kpis: () => request<KpiList>("kpis"),
    kpi: <K extends KpiName>(kpi: K, q: KpiQuery = {}) => request<KpiResult<K>>("kpi", { kpi }, { ...q }),
    devices: (q: { node?: string; filter?: FleetFilter } = {}) => request<DeviceList>("devices", {}, q),
    /** With `node`, the team hub's: that node's subtree only (403 where the viewer's roles count nothing). */
    overview: (q: { node?: string } = {}) => request<Overview>("overview", {}, q),
    configVersions: () => request<ConfigVersionList>("configVersions"),
    configVersion: (id: string) => request<ConfigVersion>("configVersion", { id }),
    configVersionFiles: (id: string) => request<VersionFiles>("configVersionFiles", { id }),
    /** A file's text; null text for a binary file (tempa-api sends it as an attachment). */
    configVersionFile: async (id: string, path: string): Promise<VersionFile> => {
      const res = await raw("configVersionFile", { id, path });
      const text = (res.headers.get("content-type") ?? "").startsWith("text/plain");
      return { path, text: text ? await res.text() : null };
    },
    configVersionDiff: (id: string, against?: string) =>
      request<VersionDiff>("configVersionDiff", { id }, { against }),
    configSource: () => request<ConfigSourceState>("configSource"),
    configSyncs: (limit = 20) => request<ConfigSyncList>("configSyncs", {}, { limit }),
    syncConfig: () => request<{ status: string; run: string | null }>("syncConfig", {}, {}, {}),
    testConfigSource: (body: { config_source: ConfigSourceSettings; token?: string }) =>
      request<SourceTestResult>("testConfigSource", {}, {}, body),
    exportConfig: () => raw("exportConfig"),
    exportConfigPush: (body: { dry_run: boolean; branch?: string }) =>
      request<ConfigExport>("exportConfigPush", {}, {}, body),
    importConfig: (dryRun: boolean) => request<ConfigImport>("importConfig", {}, {}, { dry_run: dryRun }),
    setConfigMode: (body: { mode: ConfigMode; dry_run: boolean; force?: boolean }) =>
      request<ConfigModeSwitch>("setConfigMode", {}, {}, body),
    githubApp: () => request<GitHubAppState>("githubApp"),
    startGithubAppInstall: () => request<{ url: string; state: string }>("startGithubAppInstall", {}, {}, {}),
    bindGithubApp: (body: { installation_id: number; state: string }) =>
      request<{ binding: GitHubAppBinding }>("bindGithubApp", {}, {}, body),
    unbindGithubApp: () => request<{ unbound: boolean; uninstall?: string | null }>("unbindGithubApp"),
    generateSecret: (name: "webhook_secret" | "git_ssh_key" | `git_ssh_key:${string}`) =>
      request<GeneratedSecret>("generateSecret", { name }, {}, {}),
    tenantSecrets: () => request<TenantSecretList>("tenantSecrets"),
    /**
     * Write-only: the answer is the secret's metadata, never the value. A git token is one value; an audit
     * forwarding secret is the webhook's signing secret or the OTLP endpoint's headers.
     */
    setSecret: (
      name: "git_token" | `git_token:${string}` | `pull_request_token:${string}` | AuditForwardingSecretName,
      value: string | ForwardingSecretValue,
    ) =>
      request<{ secret: TenantSecretMeta }>(
        "setSecret",
        { name },
        {},
        typeof value === "string" ? { value } : value,
      ),
    drafts: (status: "open" | "all" = "open") => request<DraftList>("drafts", {}, { status }),
    createDraft: (body: { title?: string; base?: string } = {}) =>
      request<ConfigDraft>("createDraft", {}, {}, body),
    draft: (id: string) => request<ConfigDraft>("draft", { id }),
    draftFile: (id: string, path: string) => request<DraftFile>("draftFile", { id }, { path }),
    putDraftFile: (id: string, body: DraftFileWrite) =>
      request<ConfigDraft>("putDraftFile", { id }, {}, body),
    deleteDraftFile: (id: string, path: string, revision?: number) =>
      request<ConfigDraft>("deleteDraftFile", { id }, { path, revision }),
    renameDraftFile: (id: string, body: { path: string; to: string; revision?: number }) =>
      request<ConfigDraft>("renameDraftFile", { id }, {}, body),
    draftDiff: (id: string, against: "live" | "base" = "live") =>
      request<DraftDiff>("draftDiff", { id }, { against }),
    previewDraft: (id: string, body: DraftPreviewRequest) =>
      request<DraftPreview>("previewDraft", { id }, {}, body),
    rebaseDraft: (
      id: string,
      body: { revision?: number; resolutions?: Record<string, "draft" | "live"> } = {},
    ) => request<RebasedDraft>("rebaseDraft", { id }, {}, body),
    publishDraft: (id: string, revision?: number, canary?: string[]) =>
      request<PublishedDraft>(
        "publishDraft",
        { id },
        {},
        { ...(revision === undefined ? {} : { revision }), ...(canary?.length ? { canary } : {}) },
      ),
    rollout: () => request<RolloutOverview>("rollout"),
    promoteRollout: () => request<{ rollout: ConfigRollout; live: VersionRef }>("promoteRollout", {}, {}, {}),
    abortRollout: (reason?: string) =>
      request<{ rollout: ConfigRollout }>("abortRollout", {}, {}, reason ? { reason } : {}),
    engageKillSwitch: (body: EngageKillSwitch) =>
      request<{ kill_switch: KillSwitch }>("engageKillSwitch", {}, {}, body),
    releaseKillSwitch: (node: string | null) =>
      request<{ kill_switch: KillSwitch }>("releaseKillSwitch", {}, {}, { node }),
    discardDraft: (id: string, revision?: number) =>
      request<ConfigDraft>("discardDraft", { id }, {}, revision === undefined ? {} : { revision }),
    approveDraft: (id: string, revision: number, comment?: string) =>
      request<ConfigDraft>("approveDraft", { id }, {}, { revision, ...(comment ? { comment } : {}) }),
    withdrawDraftApproval: (id: string, revision: number) =>
      request<ConfigDraft>("withdrawDraftApproval", { id }, {}, { revision }),
    openDraftPullRequest: (id: string, revision: number) =>
      request<ConfigDraft & { opened: boolean }>("openDraftPullRequest", { id }, {}, { revision }),
    draftTree: (id: string) => request<DraftTree>("draftTree", { id }),
    editDraftTree: (id: string, operations: TreeOperation[], revision?: number) =>
      request<TreeEdited>("editDraftTree", { id }, {}, { operations, revision }),
    draftAssets: (id: string) => request<DraftAssets>("draftAssets", { id }),
    draftAsset: (id: string, kind: AssetKind, name: string) =>
      request<DraftAsset>("draftAsset", { id, kind, name }),
    editDraftAssets: (id: string, operations: AssetOperation[], revision?: number) =>
      request<AssetsEdited>("editDraftAssets", { id }, {}, { operations, revision }),
    draftPolicies: (id: string) => request<DraftPolicies>("draftPolicies", { id }),
    draftPolicyFile: (id: string, bundle: string, file: string) =>
      request<PolicyFile>("draftPolicyFile", { id, bundle, file }),
    editDraftPolicies: (id: string, operations: PolicyOperation[], revision?: number) =>
      request<PoliciesEdited>("editDraftPolicies", { id }, {}, { operations, revision }),
    testDraftPolicies: (id: string, body: PolicyTestRequest) =>
      request<PolicyTestRun>("testDraftPolicies", { id }, {}, body),
    settingsCatalogue: () => request<SettingsCatalogue>("settingsCatalogue"),
    /** A config package as the body; tempa-web's page uploads with progress instead (lib/drafts.ts). */
    uploadConfig: (file: Blob, query: { filename?: string; title?: string } = {}) =>
      request<ConfigDraft>("uploadConfig", {}, { ...query }, file),
    draftArchive: (id: string) => raw("draftArchive", { id }),
    libraryPacks: () => request<LibraryPackList>("libraryPacks"),
    libraryVersion: (id: string, version = "latest") =>
      request<LibraryPackVersion>("libraryVersion", { id, version }),
    libraryAssets: (id: string, version = "latest") =>
      request<LibraryAssets>("libraryAssets", { id, version }),
    libraryFile: (id: string, version: string, path: string) =>
      request<LibraryFile>("libraryFile", { id, version }, { path }),
    previewSubscription: (body: Omit<SubscribeRequest, "proposals">) =>
      request<SubscriptionPreview>("previewSubscription", {}, {}, body),
    subscriptions: (status: "current" | "all" = "current") =>
      request<SubscriptionList>("subscriptions", {}, { status }),
    subscribe: (body: SubscribeRequest) => request<SubscriptionChange>("subscribe", {}, {}, body),
    setSubscriptionProposals: (id: string, proposals: boolean) =>
      request<PackSubscription>("setSubscriptionProposals", { id }, {}, { proposals }),
    unsubscribe: (id: string) => request<SubscriptionChange>("unsubscribe", { id }),
    proposePackUpdates: (pack?: string) =>
      request<{ proposals: ProposalOutcome[] }>("proposePackUpdates", {}, {}, pack ? { pack } : {}),
    killList: () => request<KillList>("killList"),
    guardrails: (node?: string) => request<Guardrails>("guardrails", {}, { node }),
    asksReport: (q: KpiQuery = {}) => request<AsksReport>("asksReport", {}, { ...q }),
    draftFromAsk: (body: AskDraftRequest) => request<AskDraftResult>("draftFromAsk", {}, {}, body),
    tenantSettings: () => request<TenantSettings>("tenantSettings"),
    /** tempa-web changes the login policy (TEMPA-067), the config source with its mode (TEMPA-210), the
     * pinned SSH host keys and the publishing settings (TEMPA-272). */
    updateTenantSettings: (body: TenantSettingsPatch) =>
      request<TenantSettings>("updateTenantSettings", {}, {}, body),
    onboarding: () => request<Onboarding>("onboarding"),
    updateOnboarding: (dismissed: boolean) => request<Onboarding>("updateOnboarding", {}, {}, { dismissed }),
    billing: () => request<TenantBilling>("billing"),
    syncBilling: () => request<TenantBilling>("syncBilling", {}, {}, {}),
    startCheckout: (body: CheckoutRequest) => request<CheckoutLink>("startCheckout", {}, {}, body),
    billingPortal: () => request<{ url: string }>("billingPortal", {}, {}, {}),
    invoices: (after?: string) => request<InvoicePage>("invoices", {}, { limit: 20, after }),
    changePlan: (body: CheckoutRequest) => request<PlanChangeResult>("changePlan", {}, {}, body),
    withdrawPlanChange: () => request<{ billing: TenantBilling }>("withdrawPlanChange"),
    cancelSubscription: () => request<{ billing: TenantBilling }>("cancelSubscription", {}, {}, {}),
    resumeSubscription: () => request<{ billing: TenantBilling }>("resumeSubscription", {}, {}, {}),
    workNow: (q: Pick<WorkQuery, "node"> = {}) => request<WorkNow>("workNow", {}, { ...q }),
    workDelivered: (q: WorkQuery = {}) => request<WorkDelivered>("workDelivered", {}, { ...q }),
    workItems: (q: WorkItemsQuery = {}) => request<WorkItems>("workItems", {}, { ...q }),
    workItem: (q: { key: string; node?: string }) => request<WorkItemLog>("workItem", {}, { ...q }),
    members: (id: string) => request<NodeMembers>("members", { id }),
    grantRole: (id: string, body: { email?: string; user_id?: string; role: Role }) =>
      request<MemberChange>("grantRole", { id }, {}, body),
    revokeRole: (id: string, user: string, role: Role, source: "manual" | "partner" = "manual") =>
      request<MemberChange>("revokeRole", { id, user, role }, source === "manual" ? {} : { source }),
    tenantPartner: () => request<TenantPartner>("tenantPartner"),
    invite: (id: string, body: { email: string; role: Role }) => request<Invited>("invite", { id }, {}, body),
    revokeInvite: (id: string) => request<RevokedInvite>("revokeInvite", { id }),
    /** `confirmMismatch`: the person confirmed accepting an invite sent to another address (TEMPA-222). */
    acceptInvite: (token: string, confirmMismatch = false) =>
      request<AcceptedInvite>("acceptInvite", {}, {}, { token, confirm_mismatch: confirmMismatch }),
    logout: () => request<{ revoked: boolean }>("logout", {}, {}, {}),
    invitePreview: (token: string) =>
      request<{ invitation: InvitePreview }>("invitePreview", {}, {}, { token }),
    domains: () => request<DomainList>("domains"),
    addDomain: (domain: string) => request<DomainAnswer>("addDomain", {}, {}, { domain }),
    verifyDomain: (domain: string) => request<DomainCheck>("verifyDomain", { domain }, {}, {}),
    setDomainPolicy: (domain: string, body: DomainPolicyPatch) =>
      request<DomainAnswer>("setDomainPolicy", { domain }, {}, body),
    removeDomain: (domain: string) => request<{ removed: string }>("removeDomain", { domain }),
    joinRequests: () => request<JoinRequestList>("joinRequests"),
    approveJoinRequest: (id: string) => request<JoinDecision>("approveJoinRequest", { id }, {}, {}),
    denyJoinRequest: (id: string) => request<JoinDecision>("denyJoinRequest", { id }, {}, {}),
    operatorTenants: (q: OperatorTenantQuery = {}) =>
      request<OperatorTenantList>("operatorTenants", {}, { ...q }),
    createTenant: (body: NewOperatorTenant) => request<CreatedTenant>("createTenant", {}, {}, body),
    operatorTenant: (id: string) => request<OperatorTenantDetail>("operatorTenant", { id }),
    suspendTenant: (id: string, reason?: string) =>
      request<OperatorTenant>("suspendTenant", { id }, {}, reason ? { reason } : {}),
    reactivateTenant: (id: string) => request<OperatorTenant>("reactivateTenant", { id }, {}, {}),
    exportTenant: (id: string) => raw("exportTenant", { id }),
    deleteTenant: (id: string, confirm: string) =>
      request<DeletedTenant>("deleteTenant", { id }, { confirm }),
    operatorSettings: (id: string, body: OperatorSettingsPatch) =>
      request<OperatorTenantDetail>("operatorSettings", { id }, {}, body),
    tenantSupport: (id: string) => request<TenantSupport>("tenantSupport", { id }),
    tenantSupportEffective: (id: string, node: string) =>
      request<EffectiveProfile>("tenantSupportEffective", { id, node }),
    telemetryDeletions: (pending = true) =>
      request<TelemetryDeletionList>("telemetryDeletions", {}, { pending: String(pending) }),
    runTelemetryDeletions: () => request<TelemetryDeletionList>("runTelemetryDeletions", {}, {}, {}),
    operatorTenantPlan: (id: string) => request<ManagedTenantPlan>("operatorTenantPlan", { id }),
    /** `plan: null` puts the tenant back on the catalogue's default plan. */
    setOperatorTenantPlan: (id: string, plan: string | null) =>
      request<ManagedTenantPlan>("setOperatorTenantPlan", { id }, {}, { plan }),
    installationHealth: () => request<InstallationHealth>("installationHealth"),
    publicStatus: () => request<PublicStatus>("publicStatus"),
    planCatalogue: () => request<PlanCatalogue>("planCatalogue"),
    operatorIncidents: () => request<IncidentList>("operatorIncidents"),
    createIncident: (body: NewIncident) => request<OperatorIncident>("createIncident", {}, {}, body),
    postIncidentUpdate: (id: string, body: IncidentUpdate) =>
      request<OperatorIncident>("postIncidentUpdate", { id }, {}, body),
    draftIncidentNotification: (id: string, tenants?: string[]) =>
      request<NotificationDraft>("draftIncidentNotification", { id }, {}, tenants ? { tenants } : {}),
    operatorUsage: (q: { from?: string; to?: string } = {}) =>
      request<OperatorUsage>("operatorUsage", {}, { ...q }),
    operatorCosts: (q: { from?: string; to?: string } = {}) =>
      request<OperatorCosts>("operatorCosts", {}, { ...q }),
    operatorInstallations: () => request<FleetList>("operatorInstallations"),
    createInstallation: (body: NewInstallation) =>
      request<InstallationToken>("createInstallation", {}, {}, body),
    issueInstallationToken: (key: string) =>
      request<InstallationToken>("issueInstallationToken", { id: key }, {}, {}),
    revokeInstallation: (key: string) =>
      request<RevokedInstallation>("revokeInstallation", { id: key }, {}, {}),
    /** 204 No Content: nothing to parse. */
    recordVisit: async (page: FunnelPage) => {
      await raw("recordVisit", {}, undefined, { page });
    },
    operatorFunnel: (q: { from?: string; to?: string } = {}) =>
      request<FunnelReport>("operatorFunnel", {}, { ...q }),
    operatorFunnelStuck: (q: { from?: string; to?: string } = {}) =>
      request<FunnelStuck>("operatorFunnelStuck", {}, { ...q }),
    operatorSearch: (q: string) => request<OperatorSearch>("operatorSearch", {}, { q }),
    setTenantPartner: (id: string, body: PartnerPatch) =>
      request<OperatorTenantDetail>("setTenantPartner", { id }, {}, body),
    directoryRequests: (status?: DirectoryRequest["status"]) =>
      request<DirectoryRequestList>("directoryRequests", {}, { status }),
    approveDirectoryRequest: (id: string) =>
      request<DirectoryRequest>("approveDirectoryRequest", { id }, {}, {}),
    denyDirectoryRequest: (id: string, reason?: string) =>
      request<DirectoryRequest>("denyDirectoryRequest", { id }, {}, reason ? { reason } : {}),
    partnerClients: (q: PartnerClientQuery = {}) =>
      request<PartnerClientList>("partnerClients", {}, { ...q }),
    createPartnerClient: (body: NewClient) => request<CreatedClient>("createPartnerClient", {}, {}, body),
    partnerClient: (id: string) => request<PartnerClientDetail>("partnerClient", { id }),
    suspendPartnerClient: (id: string) => request<PartnerClient>("suspendPartnerClient", { id }, {}, {}),
    reactivatePartnerClient: (id: string) =>
      request<PartnerClient>("reactivatePartnerClient", { id }, {}, {}),
    exportPartnerClient: (id: string) => raw("exportPartnerClient", { id }),
    // One of the partner's people by e-mail, or by their user id in the partner (Open in client: the viewer).
    grantPartnerAccess: (
      id: string,
      body: ({ email: string } | { user_id: string }) & { role: ClientRole; node?: string },
    ) => request<PartnerAccessChange>("grantPartnerAccess", { id }, {}, body),
    revokePartnerAccess: (id: string, user: string, role: ClientRole, node?: string) =>
      request<PartnerAccessChange>("revokePartnerAccess", { id, user, role }, { node }),
    partnerPeople: () => request<PartnerPeopleList>("partnerPeople"),
    revokePartnerPerson: (id: string) =>
      request<PartnerPersonRevoke>("revokePartnerPerson", { id }, {}, { confirm: true }),
    requestClientDirectory: (id: string, directory: string) =>
      request<DirectoryRequest>("requestClientDirectory", { id }, {}, { directory }),
    partnerPacks: () => request<PartnerPackList>("partnerPacks"),
    clientPackStatus: () => request<ClientPackStatusList>("clientPackStatus"),
    setPartnerContentSettings: (body: PartnerContentSettings) =>
      request<PartnerContentSettings>("setPartnerContentSettings", {}, {}, body),
    proposePartnerPack: (pack: string, clients: string[], version?: string) =>
      request<PackProposalResult>(
        "proposePartnerPack",
        { id: pack },
        {},
        version ? { clients, version } : { clients },
      ),
    partnerOverview: (needsAttention = false) =>
      request<PartnerOverview>(
        "partnerOverview",
        {},
        { needs_attention: needsAttention ? "true" : undefined },
      ),
    partnerBilling: () => request<PartnerBilling>("partnerBilling"),
    setClientBilling: (id: string, billedTo: BilledTo) =>
      request<{ client: string; billed_to: BilledTo; changed: boolean }>(
        "setClientBilling",
        { id },
        {},
        { billed_to: billedTo },
      ),
    partnerClientPlan: (id: string) => request<ManagedTenantPlan>("partnerClientPlan", { id }),
    /** `plan: null` puts the client back on the catalogue's default plan. */
    setClientBranding: (id: string, body: BrandingChange) =>
      request<Branding>("setClientBranding", { id }, {}, body),
    removeClientBranding: (id: string) =>
      request<{ tenant: string; removed: boolean }>("removeClientBranding", { id }),
    previewClientBranding: (id: string, body: { accent: string; accent_2: string | null }) =>
      request<BrandingPreview>("previewClientBranding", { id }, {}, body),
    tenantBranding: () => request<TenantBranding>("tenantBranding"),
    publicBranding: (tenant: string) => request<unknown>("publicBranding", { id: tenant }),
    brandingAsset: (tenant: string, asset: string) => raw("brandingAsset", { id: tenant, asset }),
    setPartnerClientPlan: (id: string, plan: string | null) =>
      request<ManagedTenantPlan>("setPartnerClientPlan", { id }, {}, { plan }),
  } satisfies Record<ApiCallName, unknown>;

  /** A module's GET route (TEMPA-324), parsed as JSON: the module's own pages name their routes. */
  async function moduleGet<T>(path: string, query: Query = {}): Promise<T> {
    return (await (await moduleRaw(path, query)).json()) as T;
  }

  return { ...calls, moduleGet, moduleRaw };
}

export type ApiClient = ReturnType<typeof createApiClient>;
