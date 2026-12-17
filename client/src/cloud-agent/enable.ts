// `tempa copilot cloud-agent enable` (TEMPA-163): opt a repo in to Tempa's guardrails in the Copilot cloud agent by
// opening a pull request that adds `.github/hooks/tempa.json` and the offline bundle. The commit is built with
// git plumbing on a temporary index, so the developer's working tree, index and current branch are never touched;
// the branch is pushed and the PR opened with `gh` when it is there, else the compare URL is printed. Tempa never
// merges it: a person with write access to the repo does, after reading it.
import { execFileSync, spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { authedRequest } from "../auth.js";
import type { Context } from "../context.js";
import type { SigningKey } from "../discovery.js";
import { getDiscovery } from "../discovery.js";
import { HttpError } from "../http.js";
import { ensureModule, readModule } from "../policy/modules.js";
import { repoContext, syncProfile } from "../sync.js";
import { loginForRepo } from "../tenants.js";
import { VERSION } from "../version.js";
import type { CloudAgentBundle } from "./bundle.js";
import {
  BUNDLE_FILE,
  CLI_FILE,
  HOOKS_FILE,
  MODULE_FILE,
  README_FILE,
  hooksFile,
  parseBundle,
  readme,
  verifyBundle,
} from "./bundle.js";

export class CloudAgentError extends Error {}

export interface EnableOptions {
  repoDir: string;
  /** The branch the PR targets; default the remote's default branch. */
  base?: string;
  /** The PR's branch; default tempa/copilot-cloud-agent-<config version>. */
  branch?: string;
  /** The bundled CLI to commit (dist/tempa.js, or a plugin's bin/tempa.mjs). */
  cliPath: string;
  /** Build the branch only; no fetch, push or PR. */
  push: boolean;
}

/** Opens the PR; undefined when `gh` is not there or fails (the compare URL is printed instead). */
export type PullRequestOpener = (slug: string, args: string[]) => string | undefined;

const ghOpener: PullRequestOpener = (slug, args) => {
  const out = spawnSync("gh", ["pr", "create", "--repo", slug, ...args], {
    encoding: "utf8",
    timeout: 60_000,
  });
  return out.status === 0 ? out.stdout.trim().split("\n").pop() : undefined;
};

export interface EnableResult {
  slug: string;
  base: string;
  branch: string;
  commit: string;
  files: string[];
  bundle: CloudAgentBundle;
  pushed: boolean;
  pullRequest?: string;
  compareUrl: string;
}

function gitIn(dir: string, env?: Record<string, string>) {
  return (args: string[], input?: Uint8Array | string): string => {
    try {
      return execFileSync("git", ["-C", dir, ...args], {
        encoding: "utf8",
        stdio: ["pipe", "pipe", "pipe"],
        ...(input !== undefined ? { input } : {}),
        env: { ...process.env, ...env },
      }).trim();
    } catch (err) {
      const stderr = String((err as { stderr?: unknown }).stderr ?? "").trim();
      throw new CloudAgentError(`git ${args[0]} failed${stderr ? `: ${stderr}` : ""}`);
    }
  };
}

/** `github.com/owner/name` → `owner/name`; the cloud agent is GitHub's, so other hosts are refused. */
export function githubSlug(repo: string | null): string {
  const m = repo ? /^github\.com\/([^/]+\/[^/]+)$/.exec(repo) : null;
  if (!m)
    throw new CloudAgentError(
      `The Copilot cloud agent runs on GitHub repos; this repo's remote is ${repo ?? "none"}.`,
    );
  return m[1] as string;
}

const EMBEDDED_MARKER = "EMBEDDED_WASM = { bash: ";

function bundledCli(path: string): Uint8Array {
  let bytes: Buffer;
  try {
    bytes = readFileSync(path);
  } catch {
    throw new CloudAgentError(`No CLI at ${path}; pass --cli with the bundled CLI (client/dist/tempa.js).`);
  }
  // The sources (or a bundle from before TEMPA-123b) cannot evaluate policies without node_modules
  if (!bytes.includes(EMBEDDED_MARKER))
    throw new CloudAgentError(
      `${path} is not the bundled tempa CLI with the bash grammar; pass --cli client/dist/tempa.js.`,
    );
  return new Uint8Array(bytes);
}

export function pullRequestBody(bundle: CloudAgentBundle): string {
  return `This pull request was opened by \`tempa copilot cloud-agent enable\` (Tempa ${bundle.cli_version}). Merging it opts this repo in to ${bundle.tenant.name}'s Tempa guardrails in the **GitHub Copilot cloud agent**. Nothing changes until a person with write access merges it.

## What it adds

- \`${HOOKS_FILE}\`: a \`preToolUse\` hook. The cloud agent reads only hooks committed in the repo.
- \`${CLI_FILE}\`: the Tempa CLI, one file, no dependencies (needs Node 20 or newer on the agent's runner).
- \`${MODULE_FILE}\`: the policies compiled to WebAssembly (sha256 \`${bundle.policies.wasm.sha256}\`).
- \`${BUNDLE_FILE}\`: bundles ${bundle.policies.bundles.map((b) => `\`${b}\``).join(", ")}, default decision \`${bundle.policies.default_decision}\`, offline rules; config version \`${bundle.profile_version}\`. No user, no MCP endpoints, nothing personal.
- \`${README_FILE}\`: what these files are, how to update and how to stop.

## What it does

Every shell command the cloud agent runs is checked against the policies before it runs, the same way as on developers' laptops. A deny blocks the command; an ask blocks it too, since the cloud agent turns ask into deny. Read-only tools are allowed, other tools are left to Copilot${bundle.policies.allow_external_mcp ? "" : ", and MCP tools are denied (the profile allows only Tempa's proxy, which does not run in the cloud agent)"}.

## Firewall

The hook needs **no network**: no host has to be allowlisted in the cloud agent's firewall, and nothing is reported to Tempa from the agent.

## To review

- The files are generated; \`policy.wasm\` and \`tempa.mjs\` are binary-ish. Their source is ${bundle.tenant.name}'s Tempa config (version \`${bundle.profile_version}\`) and the Tempa CLI ${bundle.cli_version}.
- Updating the policies means running the command again, which opens a new pull request. To stop, delete \`${HOOKS_FILE}\` and \`.github/tempa/\`.
`;
}

/**
 * The control plane's bundle for the repo (TEMPA-226), committed as it comes: signed with the profile key, which
 * the hooks file then pins. Checked here against the endpoint's published key first, so a bad answer is never
 * committed.
 */
async function signedBundle(
  ctx: Context,
  remote: string,
  endpoint: string,
  tenant: string | undefined,
): Promise<{ bundle: CloudAgentBundle; key: SigningKey }> {
  const query = new URLSearchParams({ repo: remote, cli_version: VERSION });
  let body: unknown;
  try {
    ({ body } = await authedRequest<unknown>(ctx, `/cloud-agent/bundle?${query}`, {
      timeoutMs: 10_000,
      endpoint,
      ...(tenant ? { tenant } : {}),
    }));
  } catch (err) {
    if (err instanceof HttpError && err.status === 404)
      throw new CloudAgentError(
        "This Tempa control plane cannot sign cloud agent bundles yet (GET /v1/cloud-agent/bundle); update it first.",
      );
    if (err instanceof HttpError && err.status === 409) throw new CloudAgentError(err.message);
    throw err;
  }
  const bundle = parseBundle(JSON.stringify(body));
  const keyId = bundle.signature.key_id;
  const discovery = await getDiscovery(ctx, endpoint, { timeoutMs: 10_000 });
  const key = discovery.signing_keys.find((k) => k.key_id === keyId);
  if (!key)
    throw new CloudAgentError(
      `The bundle is signed with key ${keyId}, which the control plane does not publish.`,
    );
  verifyBundle(bundle, key);
  return { bundle, key };
}

export async function enableCloudAgent(
  ctx: Context,
  options: EnableOptions,
  openPullRequest: PullRequestOpener = ghOpener,
): Promise<EnableResult> {
  const repo = repoContext(options.repoDir);
  if (!repo.git) throw new CloudAgentError(`${options.repoDir} is not a git repo.`);
  const slug = githubSlug(repo.repo);
  const remote = repo.git.remoteName ?? "origin";
  const cli = bundledCli(options.cliPath);

  const synced = await syncProfile(ctx, repo, { timeoutMs: 10_000 });
  if (synced.remoteError)
    throw new CloudAgentError(
      `The control plane cannot be reached (${synced.remoteError.message}); try again online.`,
    );
  const login = loginForRepo(ctx, repo.key);
  const { bundle, key } = await signedBundle(ctx, repo.remote ?? "", synced.meta.endpoint, login?.tenant);
  await ensureModule(ctx, synced.profile, login, 10_000);
  const module = readModule(ctx, bundle.policies.wasm);
  if (!module) throw new CloudAgentError("The policy module could not be downloaded and verified.");

  const git = gitIn(repo.git.root);
  const base = options.base ?? defaultBranch(git, remote);
  if (options.push) git(["fetch", remote, base]);
  const baseRef = `refs/remotes/${remote}/${base}`;
  const parent = git(["rev-parse", "--verify", `${baseRef}^{commit}`]);
  const branch = options.branch ?? `tempa/copilot-cloud-agent-${bundle.profile_version.slice(0, 12)}`;

  const files: [string, Uint8Array | string][] = [
    [HOOKS_FILE, hooksFile(key)],
    [CLI_FILE, cli],
    [MODULE_FILE, module],
    [BUNDLE_FILE, `${JSON.stringify(bundle, null, 2)}\n`],
    [README_FILE, readme(bundle)],
  ];
  const commit = commitOnTemporaryIndex(repo.git.root, parent, files, bundle);
  // Create only: an existing branch of that name is never moved
  git(["update-ref", `refs/heads/${branch}`, commit, "0".repeat(parent.length)]);

  const compareUrl = `https://github.com/${slug}/compare/${base}...${encodeURIComponent(branch).replace(/%2F/g, "/")}?expand=1`;
  const result: EnableResult = {
    slug,
    base,
    branch,
    commit,
    files: files.map(([path]) => path),
    bundle,
    pushed: false,
    compareUrl,
  };
  if (!options.push) return result;
  git(["push", remote, `refs/heads/${branch}:refs/heads/${branch}`]);
  result.pushed = true;
  const title = `Tempa guardrails for the Copilot cloud agent (${bundle.tenant.name}, config ${bundle.profile_version.slice(0, 12)})`;
  const url = openPullRequest(slug, [
    "--base",
    base,
    "--head",
    branch,
    "--title",
    title,
    "--body",
    pullRequestBody(bundle),
  ]);
  if (url) result.pullRequest = url;
  return result;
}

function defaultBranch(git: (args: string[]) => string, remote: string): string {
  try {
    return git(["symbolic-ref", "--short", `refs/remotes/${remote}/HEAD`]).replace(`${remote}/`, "");
  } catch {
    return "main";
  }
}

/** The base tree plus the files, committed without touching the working tree, the index or HEAD. */
function commitOnTemporaryIndex(
  root: string,
  parent: string,
  files: [string, Uint8Array | string][],
  bundle: CloudAgentBundle,
): string {
  const dir = mkdtempSync(join(tmpdir(), "tempa-cloud-agent-"));
  try {
    const git = gitIn(root, { GIT_INDEX_FILE: join(dir, "index") });
    git(["read-tree", parent]);
    for (const [path, content] of files) {
      const blob = git(["hash-object", "-w", "--stdin"], content);
      git(["update-index", "--add", "--cacheinfo", `100644,${blob},${path}`]);
    }
    const tree = git(["write-tree"]);
    const message = [
      "chore: add Tempa guardrails for the Copilot cloud agent",
      "",
      `Opt-in from tempa copilot cloud-agent enable: ${bundle.tenant.name}'s policies (config ${bundle.profile_version}) checked offline in the cloud agent's preToolUse hook.`,
    ].join("\n");
    return git(["commit-tree", tree, "-p", parent, "-m", message]);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}
