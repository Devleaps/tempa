/**
 * Connecting a tenant's Git config repository from tempa-web (TEMPA-210): pure helpers for the Connect dialog on
 * the Config page and its tests. tempa-api checks everything again (`PATCH /v1/tenant/settings`,
 * docs/config.md "Git sources"); these only catch the obvious mistakes early and build the request bodies.
 */
import { ApiError } from "./api";
import type {
  ConfigMode,
  ConfigSourceSettings,
  GitHubAppState,
  SourceTestReason,
  SourceTestResult,
  TenantSecretList,
  TenantSecretMeta,
  TenantSettingsPatch,
} from "./api-types";

export type SourceKind = "git" | "github";
export type AuthType = "none" | "ssh_key" | "https_token";

/** The dialog's fields as typed; `fromForm` turns them into a config source. */
export interface SourceForm {
  kind: SourceKind;
  /** git: the repository's URL. */
  url: string;
  /** github: owner/name. */
  repo: string;
  branch: string;
  /** git: the folder that holds tenant.yaml; empty for the root. */
  path: string;
  auth: AuthType;
  /** https_token: the user name the token is sent with; empty for the default. */
  username: string;
  /** Seconds between catch-up polls, as typed. */
  interval: string;
  /** Kept from the stored source, not edited here: a labelled secret, a github source's overlay. */
  secret: string | null;
  overlayRepo: string | null;
  overlayBranch: string;
  /** A github source's `check_fork_pull_requests` (TEMPA-221), kept as stored. */
  checkForks: boolean;
}

export const DEFAULT_INTERVAL = 300;
export const MAX_INTERVAL = 86400;
export const SSH_KEY_SECRET = "git_ssh_key";
export const TOKEN_SECRET = "git_token";

export function toForm(source: ConfigSourceSettings | null): SourceForm {
  const base: SourceForm = {
    kind: "git",
    url: "",
    repo: "",
    branch: "main",
    path: "",
    auth: "none",
    username: "",
    interval: String(DEFAULT_INTERVAL),
    secret: null,
    overlayRepo: null,
    overlayBranch: "main",
    checkForks: false,
  };
  if (!source) return base;
  const interval = String(source.sync_interval_seconds);
  if (source.kind === "github") {
    return {
      ...base,
      kind: "github",
      repo: source.repo,
      branch: source.branch,
      interval,
      overlayRepo: source.overlay_repo,
      overlayBranch: source.overlay_branch,
      checkForks: source.check_fork_pull_requests ?? false,
    };
  }
  return {
    ...base,
    url: source.url,
    branch: source.branch,
    path: source.path,
    auth: source.auth.type,
    username: source.auth.username ?? "",
    interval,
    secret: source.auth.secret,
  };
}

export type UrlScheme = "https" | "ssh" | "other" | "empty";

/** How tempa-api reads a URL: https, SSH (`ssh://` or `user@host:path`), or something it refuses. */
export function urlScheme(url: string): UrlScheme {
  const value = url.trim();
  if (!value) return "empty";
  if (/^https:\/\//i.test(value)) return "https";
  if (/^ssh:\/\//i.test(value)) return "ssh";
  if (/^[A-Za-z][A-Za-z0-9+.-]*:\/\//.test(value)) return "other";
  if (/^[^@/:\s[\]]+@[^@/:\s[\]]+:.+$/.test(value)) return "ssh";
  return "other";
}

/** The auth types a URL takes: an SSH URL a deploy key; an https URL a token or nothing (public). */
export function authTypesFor(scheme: UrlScheme): AuthType[] {
  if (scheme === "ssh") return ["ssh_key"];
  if (scheme === "https") return ["none", "https_token"];
  return ["none", "ssh_key", "https_token"];
}

/** The auth type to show once a URL is typed: the one it needs, or the current one when it fits. */
export function authForUrl(url: string, current: AuthType): AuthType {
  const allowed = authTypesFor(urlScheme(url));
  return allowed.includes(current) ? current : allowed[0]!;
}

export const AUTH_LABELS: Record<AuthType, string> = {
  none: "None: a public https repository",
  ssh_key: "Deploy key: a read-only SSH key Tempa generates",
  https_token: "Token: an https access token with read access",
};

export type SshKeyName = typeof SSH_KEY_SECRET | `${typeof SSH_KEY_SECRET}:${string}`;
export type TokenName = typeof TOKEN_SECRET | `${typeof TOKEN_SECRET}:${string}`;

/** The deploy key's secret name: the stored source's labelled one (`git_ssh_key:<label>`), else the default. */
export function sshKeyName(secret: string | null): SshKeyName {
  return secret?.startsWith(`${SSH_KEY_SECRET}:`) ? (secret as SshKeyName) : SSH_KEY_SECRET;
}

/** The token's secret name: the stored source's labelled one (`git_token:<label>`), else the default. */
export function tokenName(secret: string | null): TokenName {
  return secret?.startsWith(`${TOKEN_SECRET}:`) ? (secret as TokenName) : TOKEN_SECRET;
}

/** The tenant secret an auth type uses, or null for none. */
export function secretName(form: Pick<SourceForm, "auth" | "secret">): string | null {
  if (form.auth === "ssh_key") return sshKeyName(form.secret);
  if (form.auth === "https_token") return tokenName(form.secret);
  return null;
}

/** Whether a `github` source (read through GitHub's API) can be offered, and with which credentials. */
export interface GitHubChoice {
  available: boolean;
  /** `github_app` with the tenant's bound installation; null: the tenant's git_token or the installation's. */
  credentials: string | null;
}

/**
 * A `github` source needs credentials tempa-api may use for this tenant (docs/config.md, "The GitHub App"):
 * the tenant's installation of the GitHub App, or for the home tenant the installation's token. A stored
 * github source can always be edited, keeping its credentials. Anyone else uses kind `git` with a deploy key
 * or token, which works for GitHub too.
 */
export function githubChoice(
  home: boolean,
  app: GitHubAppState | null,
  current: ConfigSourceSettings | null,
): GitHubChoice {
  if (app?.enabled && app.binding) return { available: true, credentials: app.credentials };
  const kept = current?.kind === "github" ? (current.credentials ?? null) : null;
  if (home || current?.kind === "github") return { available: true, credentials: kept };
  return { available: false, credentials: null };
}

const REPO = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;

function interval(text: string): number | null {
  const value = text.trim();
  if (!/^\d+$/.test(value)) return null;
  const n = Number(value);
  return n <= MAX_INTERVAL ? n : null;
}

/** The form as a config source, or what is wrong with it. */
export function fromForm(
  form: SourceForm,
  github: GitHubChoice,
): { source: ConfigSourceSettings } | { error: string } {
  const every = interval(form.interval);
  if (every === null)
    return { error: `The sync interval is a whole number of seconds, 0 to ${MAX_INTERVAL}.` };
  const branch = form.branch.trim() || "main";
  if (form.kind === "github") {
    if (!github.available) return { error: "This tenant cannot use a GitHub source; choose Git." };
    const repo = form.repo.trim();
    if (!REPO.test(repo)) return { error: "Enter the GitHub repository as owner/name." };
    return {
      source: {
        kind: "github",
        repo,
        branch,
        overlay_repo: form.overlayRepo,
        overlay_branch: form.overlayBranch,
        sync_interval_seconds: every,
        credentials: github.credentials,
        check_fork_pull_requests: form.checkForks,
      },
    };
  }
  const url = form.url.trim();
  const scheme = urlScheme(url);
  if (scheme === "empty") return { error: "Enter the repository's URL." };
  if (scheme === "other") {
    return { error: "Use an https:// URL or an SSH URL (ssh://git@host/path or git@host:path)." };
  }
  if (scheme === "https" && /^https:\/\/[^/]*@/i.test(url)) {
    return { error: "Leave credentials out of the URL: choose Token and enter the token in its own field." };
  }
  if (!authTypesFor(scheme).includes(form.auth)) {
    return {
      error:
        scheme === "ssh"
          ? "An SSH URL needs a deploy key."
          : "A deploy key needs the repository's SSH URL; for https choose None or Token.",
    };
  }
  const username = form.auth === "https_token" ? form.username.trim() || null : null;
  return {
    source: {
      kind: "git",
      url,
      branch,
      path: form.path.trim().replace(/^\/+|\/+$/g, ""),
      auth: { type: form.auth, secret: secretName(form), username },
      sync_interval_seconds: every,
    },
  };
}

/** What the tenant's secret store holds for the chosen auth (metadata only, never a value). */
export interface StoredCredentials {
  storeEnabled: boolean;
  /** The deploy key under the source's secret name, with its public key. */
  sshKey: TenantSecretMeta | null;
  tokenStored: boolean;
}

export function storedCredentials(
  list: TenantSecretList | undefined,
  form: Pick<SourceForm, "secret">,
): StoredCredentials {
  const named = (name: string) => list?.secrets.find((s) => s.name === name) ?? null;
  const key = named(sshKeyName(form.secret));
  return {
    storeEnabled: list?.store.enabled ?? false,
    sshKey: key?.public_key ? key : null,
    tokenStored: named(tokenName(form.secret)) !== null,
  };
}

/** Why the form cannot be saved yet because of its credentials, or null. `key`: a deploy key exists;
 * `token`: a token is stored or typed. */
export function credentialsMissing(
  auth: AuthType,
  ready: { storeEnabled: boolean; key: boolean; token: boolean },
): string | null {
  if (auth === "none") return null;
  if (!ready.storeEnabled) return STORE_OFF;
  if (auth === "ssh_key" && !ready.key) return "Generate the deploy key first and add it to the repository.";
  if (auth === "https_token" && !ready.token) return "Enter the access token.";
  return null;
}

export const STORE_OFF =
  "Private repositories need the installation's secret store, which is not set up here; ask your Tempa " +
  "operator. A public https repository needs no credentials: choose None.";

/** The PATCH that connects (or changes) the source. In managed mode the mode is stored with it, so the
 * source of truth stays Tempa: an unset mode would become `git` as soon as there is a source. */
export function connectBody(source: ConfigSourceSettings, mode: ConfigMode): TenantSettingsPatch {
  return mode === "managed" ? { config_source: source, config_mode: "managed" } : { config_source: source };
}

/** The PATCH that disconnects the repository. A Git tenant becomes managed: without a repository there is
 * nothing to sync, and Tempa keeps the live version. */
export function disconnectBody(mode: ConfigMode): TenantSettingsPatch {
  return mode === "git" ? { config_source: null, config_mode: "managed" } : { config_source: null };
}

/** What saving means for the source of truth. */
export const MODE_EFFECT: Record<ConfigMode, string> = {
  managed:
    "Tempa stays the source of truth: connecting the repository does not sync it or change what is live. " +
    "To take the repository's config, use Source of truth below: Preview the import, or switch to Git.",
  git:
    "The repository is the source of truth: the next sync publishes the branch head as the live config " +
    "when it is valid.",
};

/** Where each Git host takes a read-only deploy key (docs/config.md, "Per host"). */
export const DEPLOY_KEY_STEPS: { host: string; text: string }[] = [
  {
    host: "GitHub",
    text: "the repo's Settings → Deploy keys → Add deploy key; leave Allow write access off.",
  },
  {
    host: "GitLab",
    text: "the project's Settings → Repository → Deploy keys → Add new key; leave Grant write permissions off.",
  },
  {
    host: "Bitbucket",
    text: "Repository settings → Access keys → Add key (read-only on Bitbucket Cloud; on Data Center choose the permission Read).",
  },
  {
    host: "Azure DevOps",
    text: "no deploy keys per repository: add the key under a user with read access to the repo (best a dedicated service user) at User settings → SSH public keys, or use the https URL with a token.",
  },
];

/** Which read-only token each Git host gives, and its user name. */
export const TOKEN_STEPS: { host: string; text: string }[] = [
  {
    host: "GitHub",
    text: "a fine-grained personal access token for this repository with Contents: Read-only; leave User name empty.",
  },
  {
    host: "GitLab",
    text: "a deploy token (Settings → Repository → Deploy tokens) with read_repository; its user name goes in User name.",
  },
  {
    host: "Bitbucket",
    text: "a repository access token with Repositories: Read; User name x-token-auth.",
  },
  {
    host: "Azure DevOps",
    text: "a personal access token with Code: Read; leave User name empty.",
  },
];

/** A failed call of the dialog, in a sentence: the API's own message for 400, 409, 422; the store's for 503. */
export function sourceError(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.unauthorized) return "Your session ended. Reload the page to sign in again.";
    if (err.forbidden) return "Only a platform owner of the whole tenant changes its config source.";
    if (err.status === 503 && (err.call === "setSecret" || err.call === "generateSecret")) return STORE_OFF;
    return err.detail;
  }
  if (err instanceof Error && err.message) return err.message;
  return "Something went wrong. Try again.";
}

/** The source in a line: a GitHub repo (with its overlay), or any Git URL with its folder and credentials. */
export function sourceText(source: ConfigSourceSettings): string {
  let text: string;
  if (source.kind === "git") {
    const { type, secret } = source.auth;
    const auth = type === "none" ? "no credentials" : `${type} ${secret ?? ""}`;
    const folder = source.path ? ` (${source.path}/)` : "";
    text = `${source.url}@${source.branch}${folder}, ${auth}`;
  } else {
    const overlay = source.overlay_repo ? ` + ${source.overlay_repo}@${source.overlay_branch}` : "";
    text = `${source.repo}@${source.branch}${overlay}`;
  }
  const every = source.sync_interval_seconds;
  return `${text}${every ? `, catch-up every ${every}s` : ", no catch-up"}`;
}

// --- Test the connection (TEMPA-272) -----------------------------------------------------------------------

/** The test's request: the source, and a token typed into the form (used for the test only, never stored). */
export function testBody(
  source: ConfigSourceSettings,
  token: string,
): { config_source: ConfigSourceSettings; token?: string } {
  const typed = source.kind === "git" && source.auth.type === "https_token" && token.length > 0;
  return typed ? { config_source: source, token } : { config_source: source };
}

/** What to fix after a failed test, by its reason. */
export const TEST_FIX: Record<SourceTestReason, string> = {
  url: "Check the repository URL.",
  credentials: "Add the credentials first: generate the deploy key, or enter the token.",
  host_key:
    "The server's SSH host key is not the one Tempa pinned. Reset the pinned host keys only when you know the server's key changed.",
  branch: "Check the branch name, or push the branch to the repository first.",
  access:
    "The server refused the credentials: add the deploy key to this repository (read-only), or use a token that can read it.",
  unreachable:
    "Tempa could not reach the server: check the host name, and that it is reachable from the internet.",
};

/** The test's outcome in a few lines: connected with the head, or why not and what to fix. */
export function testText(result: SourceTestResult): { ok: boolean; lines: string[] } {
  if (result.ok) {
    const head = (result.sha ?? "").slice(0, 12);
    const lines = [`Connected: ${result.branch} is at ${head}. Nothing is saved yet.`];
    for (const key of result.host_keys) {
      lines.push(`Tempa pins this SSH host key on the first sync; compare it with your Git host's: ${key}`);
    }
    return { ok: true, lines };
  }
  const fix = result.reason ? TEST_FIX[result.reason] : null;
  const why = `The test failed: ${result.error ?? "no reason given"}.`;
  return { ok: false, lines: fix ? [why, fix] : [why] };
}
