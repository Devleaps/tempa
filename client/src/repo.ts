// Git remote normalisation. A port of api/tempa_api/profile/repo.py and api/tempa_config/repos.py: keep them in step.

const SCP = /^(?:[\w.-]+@)?(?<host>[\w.-]+):(?<path>[^/].*)$/;
const URL_FORM = /^[a-z][a-z0-9+.-]*:\/\/(?:[^@/]+@)?(?<host>[^/:]+)(?::\d+)?\/(?<path>.+)$/;
/** A host with a dot, then two to eight path segments (`tempa_config.repos.REPO`). */
const NORMALISED = /^[a-z0-9.-]+\.[a-z]{2,}(?:\/[A-Za-z0-9_.%-]+){2,8}$/i;
const AZURE_SSH = new Set(["ssh.dev.azure.com", "vs-ssh.visualstudio.com"]);
const VISUALSTUDIO = ".visualstudio.com";

function stripSlashes(value: string): string {
  return value.replace(/^\/+|\/+$/g, "");
}

function removeSuffix(value: string, suffix: string): string {
  return value.endsWith(suffix) ? value.slice(0, -suffix.length) : value;
}

/** `<project>/_git/<repo>` (or `_git/<repo>`, project and repo named alike) under `org`, else null. */
function azureRepo(org: string, parts: string[]): string | null {
  const [first, second] = parts;
  const full = parts.length === 2 && first?.toLowerCase() === "_git" && second ? [second, ...parts] : parts;
  if (full.length !== 3 || full[1]?.toLowerCase() !== "_git" || !org) return null;
  return ["dev.azure.com", org, full[0], "_git", full[2]].join("/");
}

function azure(host: string, parts: string[]): string | null {
  if (AZURE_SSH.has(host)) {
    const [v3, org, project, repo] = parts;
    return parts.length === 4 && v3?.toLowerCase() === "v3" && org && project && repo
      ? azureRepo(org, [project, "_git", repo])
      : null;
  }
  if (host === "dev.azure.com" && parts.length > 0) return azureRepo(parts[0] ?? "", parts.slice(1));
  if (host.endsWith(VISUALSTUDIO)) {
    const rest = parts[0]?.toLowerCase() === "defaultcollection" ? parts.slice(1) : parts;
    return azureRepo(removeSuffix(host, VISUALSTUDIO), rest);
  }
  return null;
}

/**
 * `host/path`, slashes and `.git` trimmed. Azure DevOps names one repo in several ways (SSH `v3/…`,
 * `<org>.visualstudio.com`, `_git/<repo>` for a repo named like its project); all become
 * `dev.azure.com/<org>/<project>/_git/<repo>`.
 */
function canonical(host: string, path: string): string {
  const lower = host.toLowerCase();
  const parts = removeSuffix(stripSlashes(path), ".git").split("/");
  return azure(lower, parts) ?? [lower, ...parts].join("/");
}

/**
 * `git@github.com:Org/Repo.git`, `https://github.com/Org/Repo` → `github.com/org/repo`; Azure DevOps remotes →
 * `dev.azure.com/org/project/_git/repo`. Returns null for an empty value or something that is not a remote URL.
 */
export function normalizeRemote(remote: string | null | undefined): string | null {
  if (!remote) return null;
  const value = remote.trim();
  const match = URL_FORM.exec(value) ?? SCP.exec(value);
  if (!match?.groups) {
    if (!NORMALISED.test(removeSuffix(value, ".git"))) return null;
    const slash = value.indexOf("/");
    return canonical(value.slice(0, slash), value.slice(slash + 1)).toLowerCase();
  }
  const path = removeSuffix(stripSlashes(match.groups.path ?? ""), ".git");
  if (!path) return null;
  return canonical(match.groups.host ?? "", path).toLowerCase();
}
